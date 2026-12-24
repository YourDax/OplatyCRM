import os
import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

from excel_report import TARIFF_BLUE, create_workbook, save_report
from payment_mode import PaymentMode
from payments import ImportErrorXlsx, eligible, read_payments


DAY = date(2026, 11, 30)
HEADERS = ("школа", "класс", "Класс_буква", "Name", "orderid",
           "price", "Currency", "Payment status", "sent", "products")


def payment_row(order, **changes):
    values = dict(zip(HEADERS, (
        "Школа № 1", "3", "А", "Иванов Иван", order, "1400", "RUB",
        "Paid", "2026-11-30 20:34:12", "Фото - 1x1400 = 1400",
    )))
    values.update(changes)
    return [values[column] for column in HEADERS]


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def source(self, rows, headers=HEADERS):
        path = self.folder / "выгрузка.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.append(headers)
        for index, row in enumerate(rows, 2):
            sheet.append(row)
            for column, value in enumerate(row, 1):
                if isinstance(value, str) and value.startswith("="):
                    sheet.cell(index, column).data_type = "s"
        book.save(path)
        book.close()
        return path

    def test_payment_period_includes_both_dates_and_exports_the_period(self):
        data = read_payments(self.source([
            payment_row("before", sent="2026-11-30 23:59:59"),
            payment_row("start", sent="2026-12-01 00:00:00"),
            payment_row("middle", sent="2026-12-02 12:00:00"),
            payment_row("end", sent="2026-12-03 23:59:59"),
            payment_row("after", sent="2026-12-04 00:00:00"),
            payment_row(None, sent="2026-12-02"),
            payment_row(None, sent="2026-12-04"),
        ]))
        start, end = date(2026, 12, 1), date(2026, 12, 3)
        report = data.report(start, end_day=end)
        self.assertEqual((report.count, report.total), (3, 4200))
        self.assertEqual({payment.order_id for payment in report.schools[0].classes[0].payments},
                         {"start", "middle", "end"})
        self.assertEqual(len(report.review), 1)
        self.assertEqual(data.report(start).count, 1)
        with self.assertRaises(ValueError):
            data.report(end, end_day=start)
        book = create_workbook(report)
        self.addCleanup(book.close)
        self.assertEqual(book.active["A2"].value, "01.12.2026 — 03.12.2026")
        self.assertEqual(book.active["A7"].value, "Итого за период")

    def test_new_year_tariffs_accept_every_multiple_of_a_half(self):
        for tariff in (1300, 1400, 1500, 1600):
            for value in (tariff * units // 2 for units in (1, 2, 3, 4, 5, 6, 8, 54)):
                with self.subTest(value=value):
                    self.assertTrue(eligible(Decimal(value)))
        for value in ("0", "-1400", "645", "1290", "1390", "1490", "2251", "1500.50", "NaN"):
            with self.subTest(value=value):
                self.assertFalse(eligible(Decimal(value)))

    def test_vignette_multiples_and_order_conflicts_in_both_modes(self):
        mode = PaymentMode.VIGNETTES
        amounts = {tariff * units // 2 for tariff in mode.tariffs for units in (1, 2, 3, 4, 17)}
        for amount in amounts:
            self.assertTrue(eligible(Decimal(amount), mode), amount)
        for amount in (0, -645, 1300, 1400, 1500, 1600, 1290.5):
            self.assertFalse(eligible(Decimal(str(amount)), mode), amount)
        data = read_payments(self.source([
            *(payment_row(str(amount), price=amount, products="") for amount in sorted(amounts)),
            payment_row("ny", price=1400),
            payment_row("both", price=64500, products=""),
            payment_row("conflict", price=700),
            payment_row("conflict", price=695),
            payment_row(None, price=1390),
            payment_row("unpaid", price=1290, **{"Payment status": "Unpaid"}),
            payment_row("dollars", price=1290, Currency="USD"),
        ]))
        ny, vignettes = data.report(DAY), data.report(DAY, mode)
        self.assertEqual((ny.count, ny.total), (2, 65900))
        self.assertEqual((vignettes.count, vignettes.total), (len(amounts) + 1, sum(amounts) + 64500))
        self.assertCountEqual([issue.order_id for issue in ny.review], ["conflict", "conflict"])
        self.assertCountEqual([issue.order_id for issue in vignettes.review], ["conflict", "conflict", ""])
        with self.subTest("Excel"):
            for report in (ny, vignettes):
                book = create_workbook(report)
                self.addCleanup(book.close)
                self.assertIn(report.mode.label, book.active["A1"].value)
                self.assertIn(report.mode.tariff_label, book.active["A3"].value)
                cells = [cell for cell in book.worksheets[1]["B"] if isinstance(cell.value, int)]
                self.assertEqual(len(cells), report.count)
                for cell in cells:
                    self.assertEqual(cell.fill.fgColor.rgb == f"00{TARIFF_BLUE}", cell.value not in report.mode.tariffs)

    def test_price_per_position_separates_overlapping_group_totals(self):
        data = read_payments(self.source([
            payment_row("ny-single", price=1500, products="Photo - 1x1500 = 1500"),
            payment_row("vignette", price=32250, products="Photo - 25 x 1 290 = 32250"),
            payment_row("ny-group", price=32250, products="Photo - 21,5 x 1500 = 32250"),
            payment_row("unknown", price=32250, products=""),
            payment_row("partially-paid", price=32250, products="Photo - 50x1290 = 64500"),
            payment_row("half-vignette", price=645, products="Photo - 0,5x1290 = 645"),
            payment_row("half-ny", price=750, products="Photo - 1x1500 = 1500"),
        ]))
        def ids(report):
            return {p.order_id for school in report.schools for group in school.classes for p in group.payments}

        self.assertEqual(ids(data.report(DAY)), {"ny-single", "ny-group", "unknown", "half-ny"})
        self.assertEqual(ids(data.report(DAY, PaymentMode.VIGNETTES)), {"vignette", "unknown", "partially-paid", "half-vignette"})
        self.assertIn("vignette", ids(data.report(DAY, other_tariffs=(1390,))))
        self.assertNotIn("ny-group", ids(data.report(DAY, PaymentMode.VIGNETTES, other_tariffs=(1500,))))

    def test_vignettes_in_payment_date_export_without_order_metadata(self):
        headers = ("Name", "Сумма заказа", "класс", "Класс_буква", "школа", "Дата оплаты")
        data = read_payments(self.source([
            (f"Участник {index}", amount, 3, "А", "Школа № 1", DAY)
            for index, amount in enumerate((1290, 1935, 1400, 645))
        ], headers))
        self.assertEqual(data.report(DAY).total, 1400)
        report = data.report(DAY, PaymentMode.VIGNETTES)
        self.assertEqual(report.total, 3870)
        singles = {p.amount for p in report.schools[0].classes[0].payments if p.is_single_tariff(report.mode)}
        self.assertEqual(singles, {1290})

    def test_thirty_and_half_positions_import_as_one_order_in_both_modes(self):
        for mode, price, amount in ((PaymentMode.NEW_YEAR, 1300, 39650),
                                    (PaymentMode.VIGNETTES, 1290, 39345)):
            with self.subTest(mode=mode):
                path = self.source([payment_row("order-30-half", price=amount,
                                                 products=f"Фото - 30,5x{price} = {amount}")])
                report = read_payments(path).report(DAY, mode)
                self.assertEqual((report.count, report.total), (1, amount))
                payment = report.schools[0].classes[0].payments[0]
                self.assertEqual(payment.quantity, Decimal("30.5"))
                self.assertFalse(payment.is_single_tariff(mode))
                book = create_workbook(report)
                self.addCleanup(book.close)
                sheet = book.worksheets[1]
                row = next(row for row in sheet.iter_rows() if row[1].value == amount)
                self.assertEqual(row[1].fill.fgColor.rgb, f"00{TARIFF_BLUE}")
                self.assertEqual(row[2].value, Decimal("30.5"))

    def test_report_and_review(self):
        source = self.source([
            payment_row("1"),
            payment_row("1", sent=datetime(2026, 11, 30, 21, 33)),
            payment_row("2", школа=" ШКОЛА  № 1 ", Класс_буква="а", Name="Иванов Пётр", price="3 000,00",
                        products="Фото - 2x1500 = 3000"),
            payment_row("3", price=3000, products="Фото - 12x250 = 3000"),
            payment_row("4", price=1290),
            payment_row("5", **{"Payment status": "Unpaid"}),
            payment_row("6", Currency="USD"),
            payment_row("7", price=700, класс="Корпус 7", Класс_буква="Группа 2"),
            payment_row("8", sent="2026-12-01 00:00:00"),
            payment_row("9", Name=None),
            payment_row("10", price="ошибка"),
            payment_row("11", sent="вчера"),
            payment_row("12"),
            payment_row("12", price=1500),
        ])
        data = read_payments(source)
        report = data.report(DAY)
        self.assertEqual((report.count, report.total), (4, 8100))
        groups = report.schools[0].classes
        self.assertEqual([group.label for group in groups], ["3 А", "Корпус 7 Группа 2"])
        self.assertEqual([payment.surname for payment in groups[0].payments], ["Иванов"] * 3)
        self.assertCountEqual([payment.quantity for payment in groups[0].payments], [1, 2, 12])
        self.assertEqual([issue.row for issue in report.review], [11, 12, 13, 14, 15])
        self.assertEqual(data.report(date(2026, 12, 1)).count, 1)

    def test_missing_columns(self):
        with self.assertRaisesRegex(ImportErrorXlsx, "price"):
            read_payments(self.source([], headers=("школа", "sent")))

    def test_payment_date_export_without_order_metadata(self):
        headers = ("Name", "Phone", "Сумма заказа", "класс", "Класс_буква", "школа", "Дата оплаты")
        paid = ("Иванов Иван", "", 1400, 3, "А", "Школа № 1", datetime(2026, 11, 30, 18))
        source = self.source([
            paid, paid, (*paid[:-1], datetime(2026, 12, 1)),
            (*paid[:2], 645, *paid[3:]), (None, *paid[1:]),
        ], headers)
        data = read_payments(source)
        report = data.report(DAY)
        self.assertEqual((report.count, report.total), (2, 2800))
        payments = report.schools[0].classes[0].payments
        self.assertEqual(len({payment.order_id for payment in payments}), 2)
        self.assertTrue(all(payment.quantity is None for payment in payments))
        self.assertEqual([issue.row for issue in report.review], [6])
        next_day = date(2026, 12, 1)
        self.assertEqual(data.report(next_day).count, 1)
        period_report = data.report(DAY, end_day=next_day)
        self.assertCountEqual([payment.day for payment in period_report.schools[0].classes[0].payments],
                              [DAY, DAY, next_day])

    def test_workbook_navigation_formulas_and_text_cells(self):
        source = self.source([
            payment_row("1", школа="=Тест: [школа]", Name="=Фамилия Имя"),
            payment_row("2", школа="=Тест: [школа]", price=3000, products="Фото - 2x1500 = 3000"),
            payment_row("3", Name=None),
        ])
        report = read_payments(source).report(DAY)
        path = self.folder / "отчёт.xlsx"
        save_report(report, path)
        book = load_workbook(path)
        self.addCleanup(book.close)
        summary = book["Сводка"]
        school = book.worksheets[1]
        self.assertEqual(summary["A6"].value, "=Тест: [школа]")
        self.assertEqual(summary["A6"].data_type, "s")
        self.assertEqual(summary["A6"].hyperlink.location, f"'{school.title}'!A1")
        self.assertEqual(school["A4"].hyperlink.location, "'Сводка'!A1")
        self.assertEqual(school["A8"].data_type, "s")
        self.assertEqual(school["A8"].comment.text, "=Фамилия Имя")
        self.assertEqual(school["C9"].value, 2)
        self.assertEqual(school["B10"].value, "=SUM(B8:B9)")
        self.assertIn("Проверить", book.sheetnames)

        empty_path = self.folder / "пусто.xlsx"
        save_report(read_payments(source).report(date(2026, 12, 1)), empty_path)
        empty = load_workbook(empty_path)
        self.addCleanup(empty.close)
        self.assertEqual(empty.sheetnames, ["Сводка"])
        self.assertEqual(empty.active["A6"].value, "За эту дату подходящих оплат нет")

    @unittest.skipUnless(os.environ.get("OPLATI_SAMPLE"), "Set OPLATI_SAMPLE to the supplied workbook")
    def test_supplied_workbook(self):
        data = read_payments(Path(os.environ["OPLATI_SAMPLE"]))
        report = data.report(DAY)
        self.assertEqual((report.count, report.total, len(report.schools)), (105, 151850, 7))
        self.assertEqual(sum(len(school.classes) for school in report.schools), 52)
        self.assertEqual(data.report(date(2026, 12, 1)).count, 0)
        for day, expected_quantity in ((date(2026, 11, 27), 12), (DAY, 2)):
            self.assertTrue(any(
                payment.amount == 3000 and payment.quantity == expected_quantity
                for school in data.report(day).schools for group in school.classes for payment in group.payments
            ))


if __name__ == "__main__":
    unittest.main()
