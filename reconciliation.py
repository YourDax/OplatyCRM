from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from alias_cloud_protocol import normalize
from name_matching import (
    EDGE_MARKS, NAME_RE, match_names, matches_given_name, name_tokens, normalize_name,
    payment_tokens, split_patronymic,
)
from payment_mode import PaymentMode
from payments import DailyReport, Payment, clean


PREFIX = re.compile(r"^(?:автосделка\s*:\s*)?нг\b\s*", re.I)
AUTO_PREFIX = re.compile(r"^автосделка\s*:\s*")
DEAL_BRANCH = re.compile(r"\s*[-–—]\s*(?:сп|до)\s*\d+$", re.I)
DEBT = re.compile(r"^\s*долг\b[\s:.–—-]*", re.I)
BULLET_LINE = re.compile(r"^[-–—•●▪*]\s+")
NUMBERED = re.compile(
    r"^(?:[№#]\s*)?(?:\(\s*(\d+)\s*\)\s*|"
    r"(\d+)(?:\s*[.)：:–—-](?!\d)\s*|\s+|(?=[^\W\d_])))"
)
NOTE_EVENT = re.compile(r"\b(?:оплат\w*|предоплат\w*|добавить|заменить|добавил\w*)\b")
PHOTO_COMMENT = re.compile(r"\s+\((?:замазать|заретушировать|ретушь|убрать)\b[^()]*\)\s*$", re.I)
LATIN_LETTERS = str.maketrans("abcehkmoptxy", "авсенкмортху")
EMPTY_DEBT = {"нет", "нет долга", "нет долгов", "долгов нет", "0", "все оплатили", "все оплачено"}
CONFIRMED_MATCHES = {"Совпали имя и фамилия", "Однозначная фамилия в списке", "Подтверждено менеджером"}
RETAINED_ROWS = "Не распознано полностью, сохранено строк"
NO_ORDER_LIST = "В сделке не найден список на заказ"
HALF_PAYMENT_REASON = "Оплачена половина тарифа"
GROUP_PAYMENT_STATUS = "Групповой заказ — проверить"
SCHOOL_NAMES_KEY = "_school_names"


def class_key(label: str) -> str:
    text = normalize(label)
    text = re.sub(r'[«»"„“”\']', "", text)
    text = re.sub(r"\bкласс\b", "", text).strip()
    match = re.fullmatch(r"(\d{1,2})\s*(?:(\d{1,2})\s*)?[- ]*([a-zа-я]{1,3})(\d*)", text)
    if match and (not match[2] or match[1] == match[2]):
        return match[1] + match[3].translate(LATIN_LETTERS) + match[4]
    group = re.search(r"\b(?:группа|гр\.?|детский сад)\b", text)
    if group:
        label = re.sub(r"\b(?:группа|гр\.?|детский сад)\b[. ]*", "", text).strip()
        return f"группа {label}" if label else ""
    return ""


def payment_class(label: str) -> tuple[str, str]:
    # Keep roster_key separate so a manual binding for 3б/2 never covers all of 3б.
    base, slash, number = normalize(label).rpartition("/")
    if slash and number.strip().isdecimal() and (grade := class_key(base)) and grade[0].isdigit():
        return grade, "сп" + number.strip()
    return class_key(label), ""


def deal_branch(title: str) -> str:
    match = DEAL_BRANCH.search(normalize(title))
    return "".join(match[0].split())[1:] if match else ""


def payment_school_code(label: str, aliases: dict[str, str] | None = None) -> str:
    text = normalize(label)
    if aliases and (alias := normalize(aliases.get(text, ""))):
        return alias
    match = re.fullmatch(
        r"(?:(?:г\.?\s*|город\s+)?москва\s*[,.:–—-]?\s*)?"
        r"(?:гбоу\s+)?школа\s*(?:№|no|n)?\s*(\d+)",
        text,
    )
    return match[1] if match else ""


def has_new_year_prefix(title: str) -> bool:
    return bool(PREFIX.match(normalize(title)))


def deal_key(title: str, school_code: str = "") -> tuple[str, str]:
    tail = DEAL_BRANCH.sub("", normalize(title))
    tail = AUTO_PREFIX.sub("", PREFIX.sub("", tail, count=1), count=1).strip()
    if school_code:
        grade, separator, rest = tail.rpartition(f" {school_code}")
        return (school_code, class_key(grade)) if separator and not rest else ("", "")
    grade, separator, code = tail.rpartition(" ")
    return (code, class_key(grade)) if separator else ("", "")


def roster_key(school: str, grade: str) -> str:
    return f"{normalize(school)}|{class_key(grade) or normalize(grade)}"


def mapping_key(payment: Payment) -> str:
    return roster_key(payment.school, " ".join((payment.grade, payment.letter)).strip())


def scoped_keys(payment):
    base = mapping_key(payment)
    person = [base, normalize(payment.name)]
    # Synthetic order numbers are reused across exports. Bind these to the row contents too.
    order = [base, payment.order_id]
    if payment.payment_date_export:
        order.extend([normalize(payment.name), str(payment.day), payment.amount])
    return ("payment:" + json.dumps(order), "person:" + json.dumps(person), base)


def mapped_card(payment, mappings):
    return next((mappings[k] for k in scoped_keys(payment) if k in mappings), None)


def _read_mapping_file(path: Path) -> dict[str, object]:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def load_mappings(path: Path) -> dict[str, str]:
    return {key: value for key, value in _read_mapping_file(path).items() if isinstance(value, str)}


def load_school_aliases(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    stored = _read_mapping_file(path)
    aliases = {key: value for key, value in stored.items() if isinstance(value, str) and value.strip()}
    names = stored.get(SCHOOL_NAMES_KEY)
    if not isinstance(names, dict):
        return aliases, {}
    return aliases, {key: value for key, value in names.items()
                     if key in aliases and isinstance(value, str) and value.strip()}


def save_mappings(path: Path, mappings: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(dict(mappings), ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_school_aliases(path: Path, aliases: dict[str, str], names: dict[str, str]) -> None:
    save_mappings(path, {**aliases, SCHOOL_NAMES_KEY: names})


@dataclass(frozen=True)
class Deal:
    deal_id: str
    title: str
    school_code: str
    class_code: str
    source: str
    people: tuple[str, ...]
    list_issue: str = ""
    order_people: tuple[str, ...] = ()
    order_issue: str = ""
    debt_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DealIssue:
    deal_id: str
    title: str
    reason: str


@dataclass(frozen=True)
class CrmFile:
    deals: tuple[Deal, ...]
    issues: tuple[DealIssue, ...]


@dataclass(frozen=True)
class ReconciliationRow:
    payment: Payment
    deal: Deal | None
    matched_name: str
    status: str
    detail: str = ""
    candidates: tuple[Deal, ...] = ()


@dataclass(frozen=True)
class Reconciliation:
    rows: tuple[ReconciliationRow, ...]
    issues: tuple[DealIssue, ...]
    deal_count: int

    @cached_property
    def rows_by_order(self):
        return {row.payment.order_id: row for row in self.rows}

    @cached_property
    def rows_by_deal(self):
        groups = defaultdict(list)
        for row in self.rows:
            if row.deal and row.deal.deal_id:
                groups[row.deal.deal_id].append(row)
        return {key: tuple(rows) for key, rows in groups.items()}


@dataclass(frozen=True)
class ClassReconciliation:
    deal: Deal | None
    order_people: tuple[str, ...]
    debtors: tuple[str, ...]
    credited: tuple[str, ...]
    warnings: tuple[str, ...]
    can_copy: bool
    payment_reviews: tuple[tuple[str, str], ...] = ()

    @property
    def clipboard_text(self) -> str:
        if not self.can_copy:
            return ""
        if not self.debtors:
            return "Долг: нет"
        return "Долг:\n" + "\n".join(f"{index}. {person}" for index, person in enumerate(self.debtors, 1))


@dataclass(frozen=True)
class NoteList:
    people: tuple[str, ...]
    unrecognized: int = 0


def recognized_person(text: str) -> bool:
    name = normalize_name(text.strip(" .,;"))
    return bool(NAME_RE.fullmatch(name) and not NOTE_EVENT.search(name))


def roster_name(text: str) -> str:
    text = text.strip(EDGE_MARKS)
    name = PHOTO_COMMENT.sub("", text).strip(EDGE_MARKS)
    return name if len(name.split()) >= 2 else text


def parse_people(lines: list[str]) -> NoteList:
    people = []
    unrecognized = 0
    for line in lines:
        raw = clean(line)
        if not raw:
            continue
        body = NUMBERED.sub("", BULLET_LINE.sub("", raw)).strip()
        if all(recognized_person(part) for part in roster_name(body).split("+")):
            people.append(body.strip(" .,;"))
        else:
            people.append(body or "[Имя не указано]")
            unrecognized += 1
    return NoteList(tuple(people), unrecognized)


def order_people(note: str, grade: str) -> NoteList | None:
    lines = [line.strip() for line in note.splitlines() if line.strip()]
    if not lines or NOTE_EVENT.search(normalize(lines[0])):
        return None
    heading = re.split(r"\s+[–—-]\s+|\s*\(", lines[0], maxsplit=1)[0].strip(" :")
    if normalize(heading).startswith("список"):
        return parse_people(lines[1:])
    heading_grade = class_key(heading)
    if heading_grade:
        return parse_people(lines[1:]) if heading_grade == grade else None
    normalized = [normalize(line) for line in lines]
    if normalized and (NUMBERED.match(normalized[0]) or BULLET_LINE.match(normalized[0])):
        return parse_people(lines)
    if len(lines) >= 2:
        names = parse_people(lines)
        if not names.unrecognized and all(len(name.split()) >= 2 for name in names.people):
            return names
    return None


def select_note_list(lists: list[NoteList], source: str) -> tuple[tuple[str, ...], str]:
    unique = {(tuple(sorted(map(normalize, value.people))), value.unrecognized): value for value in lists}
    if len(unique) > 1:
        return (), "Найдено несколько разных списков"
    if unique:
        selected = next(iter(unique.values()))
        if selected.unrecognized:
            return selected.people, f"{RETAINED_ROWS} — {selected.unrecognized} ({source})"
        return selected.people, ""
    return (), "Список отсутствует в выгрузке"


def pick_lists(notes: list[str], grade: str) -> tuple[str, tuple[str, ...], str, tuple[str, ...], str]:
    debts = []
    orders = []
    for note in notes:
        if DEBT.match(note):
            body = DEBT.sub("", note, count=1).strip()
            if normalize(body).strip(" .") in EMPTY_DEBT:
                debts.append(NoteList(()))
            elif body:
                debts.append(parse_people(body.splitlines()))
            else:
                debts.append(NoteList((), 1))
        else:
            order = order_people(note, grade)
            if order is not None and (order.people or order.unrecognized):
                orders.append(order)
    order_people_list, order_issue = select_note_list(orders, "Список на заказ")
    # A lone empty heading supplies no debt roster. Keep conflicting notes for review.
    if debts and debts != [NoteList((), 1)]:
        people, issue = select_note_list(debts, "Долг")
        if not orders:
            order_issue = "Исходный список на заказ отсутствует в выгрузке"
        elif order_issue == "Найдено несколько разных списков":
            order_issue = "Найдено несколько исходных списков на заказ"
        return "Долг", people, issue, order_people_list, order_issue
    return ("Список на заказ" if orders else "", order_people_list,
            order_issue, order_people_list, order_issue)


def reconcile(report: DailyReport, crm: CrmFile, mappings: dict[str, str] | None = None,
              *, require_saved_mapping: bool = False, school_aliases: dict[str, str] | None = None,
              previous=None) -> Reconciliation:
    mappings = mappings or {}
    by_id = {deal.deal_id: deal for deal in crm.deals}
    by_school = defaultdict(lambda: defaultdict(list))
    for deal in crm.deals:
        if deal.school_code and deal.class_code:
            by_school[deal.school_code][deal.class_code].append(deal)
    rows = []
    for school in report.schools:
        code = payment_school_code(school.name, school_aliases)
        if school_aliases and school_aliases.get(normalize(school.name)) and code:
            school_deals = defaultdict(list)
            for deal in crm.deals:
                _, grade = deal_key(deal.title, code)
                if grade:
                    school_deals[grade].append(deal)
        else:
            school_deals = by_school[code]
        for group in school.classes:
            grade, branch = payment_class(group.label)
            possible = tuple(school_deals.get(grade, ())) if code and grade else ()
            if branch:
                possible = tuple(deal for deal in possible if deal_branch(deal.title) == branch)
            for payment in group.payments:
                mapped = mapped_card(payment, mappings) if mappings else None
                if mapped in by_id:
                    candidates = (by_id[mapped],)
                elif mapped and require_saved_mapping:
                    rows.append(ReconciliationRow(payment, None, "", "Сохранённая карточка недоступна",
                                                  f"Сделка {mapped}. Укажите карточку заново.", possible))
                    continue
                else:
                    candidates = possible
                cached = previous.get(payment.order_id) if previous else None
                if (cached and cached[0] == payment and cached[1] == candidates):
                    match = cached[2]
                else:
                    match = match_payment(payment, candidates)
                if previous is not None:
                    previous[payment.order_id] = (payment, candidates, match)
                rows.append(match)
    return Reconciliation(tuple(rows), crm.issues, len(crm.deals))


def select_deal(payment: Payment, candidates: tuple[Deal, ...], *, allow_surname: bool = True) -> Deal | None:
    tokens, multiple = payment_tokens(payment.name)
    if multiple or not tokens:
        return None
    payer, _ = split_patronymic(tokens)
    full_matches = []
    surname_matches = []
    for deal in candidates:
        # A child may already have been removed from the debt note.
        found_surname = False
        readable = False
        for person in dict.fromkeys(deal.order_people + deal.people):
            name = roster_name(person)
            if not recognized_person(name):
                continue
            parts, _ = split_patronymic(name_tokens(name))
            if not parts or len(parts[0]) < 2:
                continue
            readable = True
            if (len(parts) >= 2 and sorted(parts) == sorted(payer)) or matches_given_name(payer, parts):
                full_matches.append(deal)
                break
            # Rosters use surname first. Payment fields can be in either order.
            if allow_surname and parts[0] in payer:
                found_surname = True
        if not readable:
            # A genuinely empty card cannot establish a surname match.
            # A failed read or a malformed roster still needs manual review.
            if deal.people or deal.order_people or deal.list_issue not in ("", NO_ORDER_LIST) or (
                deal.order_issue not in ("", NO_ORDER_LIST)
            ):
                return None
            allow_surname = False
        if found_surname:
            surname_matches.append(deal)
    matches = full_matches or (surname_matches if allow_surname else [])
    return matches[0] if len(matches) == 1 else None


def match_payment(payment: Payment, candidates: tuple[Deal, ...]) -> ReconciliationRow:
    if not candidates:
        return ReconciliationRow(payment, None, "", "Нужно сопоставить карточку")
    deal = candidates[0] if len(candidates) == 1 else select_deal(payment, candidates)
    if deal is None:
        return ReconciliationRow(payment, None, "", "Несколько карточек класса",
                                 ", ".join(deal.deal_id for deal in candidates), candidates)
    if deal.list_issue and not deal.people:
        return ReconciliationRow(payment, deal, "", deal.list_issue)
    people = tuple(person for person in deal.people if recognized_person(roster_name(person)))
    match = match_names(payment.name, people, deal.order_people, roster_name=roster_name)
    status = match.status
    detail = match.reason
    if payment.quantity and payment.quantity > 1:
        detail = f"Групповой заказ: {payment.quantity} поз. {detail}".strip()
        status = GROUP_PAYMENT_STATUS
    return ReconciliationRow(payment, deal, match.person, status, detail)


def class_reconciliation(rows: tuple[ReconciliationRow, ...], deal: Deal | None = None,
                         *, mode: PaymentMode = PaymentMode.NEW_YEAR, tariffs=None) -> ClassReconciliation:
    if deal is None:
        deals = {row.deal.deal_id: row.deal for row in rows if row.deal}
        if len(deals) > 1:
            return ClassReconciliation(None, (), (), (), ("Выберите корпус для сверки долгов",), False)
        deal = next(iter(deals.values()), None)
    if deal is None:
        warnings = tuple(dict.fromkeys(f"{row.payment.name} — {row.status}" for row in rows))
        warnings = warnings or ("Карточка класса отсутствует",)
        reviews = tuple((row.payment.order_id, row.status) for row in rows)
        return ClassReconciliation(None, (), (), (), warnings, False, reviews)

    exceptions = ([deal.list_issue] if deal.list_issue else []) + ([deal.order_issue] if deal.order_issue else [])
    reviews = []
    safe_matches = defaultdict(list)

    def needs_review(row, reason):
        reviews.append((row.payment.order_id, reason))
        exceptions.append(f"{row.payment.name} — {reason}")

    for row in rows:
        if row.deal and row.deal.deal_id != deal.deal_id:
            continue
        if row.status not in CONFIRMED_MATCHES:
            detail = f" ({row.detail})" if row.detail else ""
            needs_review(row, f"{row.status}{detail}")
        elif not (row.payment.is_single_tariff(mode, tariffs=tariffs) or
                  row.payment.is_half_tariff(mode, tariffs=tariffs)):
            needs_review(row, "сумма или состав заказа требуют проверки")
        elif row.matched_name:
            safe_matches[normalize(row.matched_name)].append(row)
        else:
            needs_review(row, "Не найден участник списка должников")

    credited_keys = set()
    for name, matches in safe_matches.items():
        if len(matches) == 1 and sum(normalize(person) == name for person in deal.people) == 1:
            credited_keys.add(name)
            if matches[0].payment.is_half_tariff(mode, tariffs=tariffs):
                needs_review(matches[0], HALF_PAYMENT_REASON)
        else:
            exceptions.append(f"{matches[0].matched_name} — несколько строк списка или оплат")
            reviews.extend((row.payment.order_id, "Несколько строк списка или оплат для одного участника")
                           for row in matches)

    credited = tuple(person for person in deal.people if normalize(person) in credited_keys)
    debtors = tuple(person for person in deal.people if normalize(person) not in credited_keys)
    can_copy = bool(deal.source and (
        not deal.list_issue or (deal.people and deal.list_issue.startswith(RETAINED_ROWS))
    ))
    return ClassReconciliation(deal, deal.order_people, debtors, credited,
                               tuple(dict.fromkeys(exceptions)), can_copy, tuple(reviews))
