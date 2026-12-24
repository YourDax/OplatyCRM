from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


from payment_mode import PaymentMode


REQUIRED = (
    "школа", "класс", "класс_буква", "name", "orderid",
    "price", "currency", "payment status", "sent",
)
PAYMENT_EXPORT_COLUMNS = (*REQUIRED[:4], "сумма заказа", "дата оплаты")
PRODUCT_LINE = re.compile(
    r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*[xх×]\s*\d+(?: \d{3})*(?:[.,]\d+)?\s*=",
    re.IGNORECASE,
)


class ImportErrorXlsx(ValueError):
    pass


def clean(value: object) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def key(value: object) -> str:
    return clean(value).casefold()


def parse_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = clean(value)
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}(?: \d{2}:\d{2}(?::\d{2})?)?", text):
        return datetime.strptime(text.split()[0], "%d.%m.%Y").date()
    return datetime.fromisoformat(text).date()


def parse_amount(value: object) -> Decimal:
    try:
        amount = Decimal(clean(value).replace(" ", "").replace(",", "."))
        if amount.is_finite():
            return amount
    except InvalidOperation:
        pass
    raise ValueError("Некорректная сумма")


def positive_whole_amount(amount: Decimal) -> bool:
    return amount.is_finite() and amount > 0 and amount == amount.to_integral_value()


def eligible(amount: Decimal, mode: PaymentMode = PaymentMode.NEW_YEAR, *, tariffs=None) -> bool:
    if not positive_whole_amount(amount):
        return False
    rubles = int(amount)
    tariffs = mode.tariffs if tariffs is None else tariffs
    return any(rubles % (tariff // 2) == 0 for tariff in tariffs)


@dataclass(frozen=True)
class Payment:
    school: str
    grade: str
    letter: str
    name: str
    amount: int
    quantity: int | Decimal | None
    order_id: str
    payment_date_export: bool = False
    day: date | None = None

    def is_single_tariff(self, mode: PaymentMode = PaymentMode.NEW_YEAR, *, tariffs=None) -> bool:
        return self.amount in (mode.tariffs if tariffs is None else tariffs) and (
            self.quantity == 1 or (self.quantity is None and self.payment_date_export)
        )

    def is_half_tariff(self, mode: PaymentMode = PaymentMode.NEW_YEAR, *, tariffs=None) -> bool:
        return self.amount * 2 in (mode.tariffs if tariffs is None else tariffs) and (
            self.quantity in (1, Decimal("0.5")) or (self.quantity is None and self.payment_date_export)
        )

    def needs_tariff_review(self, tariffs: tuple[int, ...]) -> bool:
        return self.amount not in tariffs or (self.quantity or 0) > 1

    def is_half_or_multiple(self, tariffs: tuple[int, ...]) -> bool:
        return self.needs_tariff_review(tariffs) and any(
            self.amount > 0 and self.amount * 2 % tariff == 0 for tariff in tariffs
        )

    @property
    def surname(self) -> str:
        return self.name.split()[0]


@dataclass(frozen=True)
class SourceRow:
    sheet: str
    row: int
    order_id: str
    day: date
    payment: Payment | None
    signature: tuple
    error: str = ""
    amount: Decimal | None = None
    quantity: int | Decimal | None = None

    def belongs_to(self, mode: PaymentMode, *, tariffs=None, other_tariffs=None) -> bool:
        if self.amount is None:
            return True
        tariffs = mode.tariffs if tariffs is None else tariffs
        if not eligible(self.amount, mode, tariffs=tariffs):
            return False
        if not self.quantity:
            return True
        other_mode = PaymentMode.VIGNETTES if mode is PaymentMode.NEW_YEAR else PaymentMode.NEW_YEAR
        other_tariffs = other_mode.tariffs if other_tariffs is None else other_tariffs
        allowed_prices = {price for tariff in tariffs for price in (tariff, tariff // 2)}
        other_prices = {price for tariff in other_tariffs for price in (tariff, tariff // 2)}
        unit_price = self.amount / self.quantity
        return unit_price in allowed_prices or unit_price not in other_prices


@dataclass(frozen=True)
class Review:
    sheet: str
    row: int
    order_id: str
    reason: str
    amount: Decimal | None = None


@dataclass(frozen=True)
class ClassPayments:
    label: str
    payments: tuple[Payment, ...]

    @property
    def total(self) -> int:
        return sum(payment.amount for payment in self.payments)


@dataclass(frozen=True)
class SchoolPayments:
    name: str
    classes: tuple[ClassPayments, ...]

    @property
    def count(self) -> int:
        return sum(len(group.payments) for group in self.classes)

    @property
    def total(self) -> int:
        return sum(group.total for group in self.classes)


@dataclass(frozen=True)
class PaymentPeriod:
    start: date
    end: date

    def __post_init__(self):
        if self.end < self.start:
            raise ValueError("Дата окончания должна быть не раньше даты начала.")

    def __contains__(self, day: date) -> bool:
        return self.start <= day <= self.end

    def isoformat(self) -> str:
        return self.start.isoformat() if self.start == self.end else f"{self.start}/{self.end}"

    @classmethod
    def fromisoformat(cls, value: str) -> PaymentPeriod:
        start, _, end = value.partition("/")
        return cls(date.fromisoformat(start), date.fromisoformat(end or start))

    def label(self) -> str:
        start = self.start.strftime("%d.%m.%Y")
        return start if self.start == self.end else f"{start} — {self.end:%d.%m.%Y}"

    @property
    def payment_date_format(self) -> str | None:
        if self.start == self.end:
            return None
        return "%d.%m" if self.start.year == self.end.year else "%d.%m.%y"


@dataclass(frozen=True)
class DailyReport:
    day: date
    schools: tuple[SchoolPayments, ...]
    review: tuple[Review, ...]
    mode: PaymentMode = PaymentMode.NEW_YEAR

    configured_tariffs: tuple[int, ...] | None = None
    end_day: date | None = None

    @property
    def period(self) -> PaymentPeriod:
        return PaymentPeriod(self.day, self.end_day or self.day)

    @property
    def tariffs(self):
        return self.mode.tariffs if self.configured_tariffs is None else self.configured_tariffs

    @property
    def count(self) -> int:
        return sum(school.count for school in self.schools)

    @property
    def total(self) -> int:
        return sum(school.total for school in self.schools)


@dataclass(frozen=True)
class PaymentFile:
    orders: dict[str, list[SourceRow]]
    dated_review: tuple[tuple[date | None, Review], ...]

    def report(self, day: date, mode: PaymentMode = PaymentMode.NEW_YEAR, *,
               tariffs=None, other_tariffs=None, end_day: date | None = None) -> DailyReport:
        period = PaymentPeriod(day, end_day or day)
        groups = defaultdict(lambda: defaultdict(list))
        review = [issue for row_day, issue in self.dated_review
                  if (row_day is None or row_day in period)
                  and (issue.amount is None or eligible(issue.amount, mode, tariffs=tariffs))]
        for rows in self.orders.values():
            selected = [
                row for row in rows if row.day in period and (row.payment or row.error)
                and row.belongs_to(mode, tariffs=tariffs, other_tariffs=other_tariffs)
            ]
            if not selected:
                continue
            row = selected[0]
            if any(other.signature != row.signature for other in rows):
                review.extend(
                    Review(other.sheet, other.row, other.order_id, "Заказы с этим orderid расходятся")
                    for other in rows
                )
            elif row.error:
                review.append(Review(row.sheet, row.row, row.order_id, row.error))
            else:
                payment = row.payment
                groups[key(payment.school)][key(payment.grade), key(payment.letter)].append(payment)

        schools = []
        for school_key in sorted(groups):
            classes = groups[school_key]
            name = next(iter(classes.values()))[0].school
            class_groups = []
            for class_key in sorted(classes, key=lambda pair: (natural_key(pair[0]), natural_key(pair[1]))):
                entries = classes[class_key]
                first = entries[0]
                label = " ".join(part for part in (first.grade, first.letter) if part)
                ordered = sorted(entries, key=lambda p: (key(p.surname), key(p.name), p.order_id))
                class_groups.append(ClassPayments(label, tuple(ordered)))
            schools.append(SchoolPayments(name, tuple(class_groups)))
        return DailyReport(day, tuple(schools), tuple(sorted(review, key=lambda r: (r.sheet, r.row))),
                           mode, tariffs, end_day)


def natural_key(text: str) -> tuple:
    return tuple(int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", text))


def read_payments(path: Path) -> PaymentFile:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (OSError, BadZipFile, InvalidFileException, KeyError, ValueError) as error:
        raise ImportErrorXlsx("Не удалось открыть файл Excel. Проверьте, что это исправный .xlsx.") from error

    orders = defaultdict(list)
    review = []
    matched = False
    closest = set()
    try:
        for sheet_index, sheet in enumerate(workbook.worksheets, 1):
            sheet.reset_dimensions()
            rows = iter(sheet.values)
            columns = {key(value): i for i, value in enumerate(next(rows, ())) if clean(value)}
            found = set(REQUIRED) & columns.keys()
            if len(found) > len(closest):
                closest = found
            payment_export = (
                all(name in columns for name in PAYMENT_EXPORT_COLUMNS)
                and not found.intersection(REQUIRED[4:])
            )
            if len(found) != len(REQUIRED) and not payment_export:
                continue
            matched = True
            for index, row in enumerate(rows, 2):
                if all(value is None for value in row):
                    continue
                fields = {name: row[i] for name, i in columns.items() if i < len(row)}
                if payment_export:
                    # The payment-date export has one row per payment and no order ID.
                    fields = {
                        **fields,
                        "orderid": f"xlsx-payment-{sheet_index}-{index}",
                        "price": fields.get("сумма заказа"),
                        "sent": fields.get("дата оплаты"),
                        "currency": "RUB",
                        "payment status": "Paid",
                    }
                read_row(fields, sheet.title, index, orders, review, payment_date_export=payment_export)
    except (OSError, BadZipFile, KeyError, ValueError) as error:
        raise ImportErrorXlsx("Не удалось прочитать данные из книги Excel.") from error
    finally:
        workbook.close()
    if not matched:
        missing = ", ".join(name for name in REQUIRED if name not in closest)
        raise ImportErrorXlsx(f"В первой строке листа не найдены обязательные колонки: {missing}.")
    return PaymentFile(dict(orders), tuple(review))


def read_row(fields: dict, sheet: str, index: int, orders: dict, review: list,
             *, payment_date_export: bool) -> None:
    order_id = clean(fields.get("orderid"))
    status = key(fields.get("payment status"))
    currency = key(fields.get("currency"))
    school, grade, letter, name = (clean(fields.get(column)) for column in REQUIRED[:4])
    products = clean(fields.get("products"))
    try:
        day = parse_date(fields.get("sent"))
    except ValueError:
        if status in ("paid", "") and currency in ("rub", ""):
            review.append((None, Review(sheet, index, order_id, "Не удалось прочитать дату sent")))
        return

    try:
        amount = parse_amount(fields.get("price"))
    except ValueError:
        amount = None

    error = ""
    payment = None
    quantities = PRODUCT_LINE.findall(products)
    quantity = None
    if quantities:
        total = sum(parse_amount(value) for value in quantities)
        quantity = int(total) if total == total.to_integral_value() else total
    if status in ("paid", "") and currency in ("rub", ""):
        if amount is None:
            error = "Не удалось прочитать сумму price"
        elif positive_whole_amount(amount):
            missing = [
                label for label, value in (
                    ("школа", school), ("класс", grade or letter), ("Name", name),
                    ("orderid", order_id), ("Payment status", status), ("Currency", currency),
                ) if not value
            ]
            if missing:
                error = "Не заполнены поля: " + ", ".join(missing)
            else:
                payment = Payment(school, grade, letter, name, int(amount), quantity, order_id,
                                  payment_date_export=payment_date_export, day=day)

    signature = (
        day, status, currency, amount, key(school), key(grade), key(letter), key(name), key(products),
    )
    if order_id:
        orders[order_id].append(SourceRow(sheet, index, order_id, day, payment, signature, error, amount, quantity))
    elif error:
        review.append((day, Review(sheet, index, order_id, error, amount)))
