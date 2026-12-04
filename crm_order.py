import re
from html import unescape
from html.parser import HTMLParser

from reconciliation import BULLET_LINE, EMPTY_DEBT, NOTE_EVENT, NUMBERED, class_key, normalize, parse_people


ORDER_TASK = re.compile(
    r"\b(?:внести|оформить)\s+заказ\b|^список\s*:?(?:$|\s+(?:на|для)\s+заказ(?:а)?\b)",
    re.I,
)
NUMBERED_MARKER = r"[.)](?:[^\S\n]+|(?=$|[a-zа-яё?…*_(\[]))"
INLINE_NUMBER = re.compile(rf"\(\s*\d+\s*\)|(?<![\w./])(?=\d{{1,3}}{NUMBERED_MARKER})", re.I)
DEBT_HEADING = re.compile(r"^[*_\"«]*(?:список\s+должников\b|должники\b|долг\b)[*_\"»]*[\s:：.–—-]*", re.I)
RESULT_HEADING = re.compile(r"^результат(?: выполнения)?\s*:?$", re.I)
CLASS_COUNT = re.compile(r"\s*\(\s*\d+\s*(?:чел(?:овек[а]?)?\.?|участник\w*)?\s*\)\s*:?$", re.I)


class TaskText(HTMLParser):
    """Keep the text and the row boundaries used by CRM task descriptions."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, _attrs):
        if tag in {"br", "li", "p", "div"}:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")

    def handle_endtag(self, tag):
        if tag in {"li", "p", "div"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def task_lines(value):
    if not isinstance(value, str):
        return []
    parser = TaskText()
    parser.feed(unescape(value).translate(str.maketrans("", "", "\u200b\u200e\u200f\ufeff")))
    parser.close()
    lines = []
    for row in "".join(parser.parts).splitlines():
        # Skip parenthesized counts, which can otherwise look like a "3)" row marker.
        boundaries = [0, *(match.start() for match in INLINE_NUMBER.finditer(row) if not match[0]), len(row)]
        parts = [part for start, end in zip(boundaries, boundaries[1:]) if (part := row[start:end].strip())]
        if parts and BULLET_LINE.match(parts[0] + " "):
            if parts[0] in "-–—•●▪*" and len(parts) > 1:
                parts.pop(0)
            elif len(parts) == 1 and parts[0] not in "-–—•●▪*":
                parts[0] = "- " + BULLET_LINE.sub("", parts[0])
        lines.extend(parts)
    return lines


def roster_blocks(value, grade="", *, initial_heading=""):
    """Split one message, note or task field into independently labelled rosters."""
    heading = initial_heading
    rows = []
    marked = False
    last_number = 0
    first_number = 0
    blocks = []

    def finish():
        plain_names = (not marked and len(rows) >= 2 and not parse_people(rows).unrecognized
                       and all(len(row.split()) >= 2 for row in rows))
        numbered_roster = marked and (first_number in (0, 1) or (
            len(rows) >= 2 and not parse_people(rows).unrecognized
        )) and not (
            len(rows) == 1 and NOTE_EVENT.search(normalize(rows[0]))
        )
        if rows and (heading or numbered_roster or plain_names):
            if heading == "Долг" and normalize("\n".join(rows)).strip(" .") in EMPTY_DEBT:
                blocks.append("Долг: нет")
            else:
                blocks.append(format_list(heading or "Список на заказ", rows))

    for line in task_lines(value):
        debt = DEBT_HEADING.match(line)
        heading_grade = class_key(CLASS_COUNT.sub("", line).rstrip(" :"))
        inline_row = ""
        if grade and heading_grade != grade:
            prefix, separator, remainder = line.partition(")")
            if separator and CLASS_COUNT.search(prefix + separator):
                heading_grade = class_key(CLASS_COUNT.sub("", prefix + separator))
                inline_row = remainder.lstrip(" :")
        class_heading = bool(grade and heading_grade == grade)
        if debt or ORDER_TASK.search(normalize(line)) or class_heading:
            finish()
            heading = "Долг" if debt else "Список на заказ"
            rows, marked, last_number, first_number = [], False, 0, 0
            line = line[debt.end():] if debt else inline_row if class_heading else ""
            if not line:
                continue
        if not rows and RESULT_HEADING.fullmatch(line):
            continue
        bullet = BULLET_LINE.match(line)
        if bullet:
            line = line[bullet.end():]
        numbered = NUMBERED.match(line)
        number = int(numbered[1] or numbered[2]) if numbered else 0
        if numbered or bullet:
            if numbered and number <= last_number and not heading:
                finish()
                rows, heading, marked = [], "", False
            elif rows and not marked:
                continues_numbering = (
                    heading and numbered and number == len(rows) + 1
                    and not parse_people(rows).unrecognized
                )
                if not continues_numbering:
                    rows = []
            if not marked:
                first_number = number
            marked = True
            last_number = number
            rows.append(line[numbered.end():].strip() if numbered else line)
        elif not marked and (heading or not parse_people([line]).unrecognized):
            rows.append(line)
        else:
            finish()
            rows, heading, marked, last_number, first_number = [], "", False, 0, 0
    finish()
    return tuple(blocks)


def parse_pasted_people(value, *, grade=None):
    """Read the rows of one manually supplied roster, keeping ambiguous entries."""
    rows = []
    for line in task_lines(value):
        if not rows:
            if debt := DEBT_HEADING.match(line):
                line = line[debt.end():]
            else:
                heading_grade = class_key(CLASS_COUNT.sub("", line).rstrip(" :"))
                if ORDER_TASK.search(normalize(line)) or (heading_grade and grade in (None, heading_grade)):
                    continue
        if line:
            rows.append(BULLET_LINE.sub("", line))
    if normalize("\n".join(rows)).strip(" .") in EMPTY_DEBT:
        rows = []
    return parse_people(rows)


def parse_pasted_rosters(value):
    lines = task_lines(value)
    headers = [index for index, line in enumerate(lines) if DEBT_HEADING.match(line)]
    if len(headers) != 1:
        raise ValueError("Добавьте одну строку «Долг:» между списком на заказ и списком должников.")
    index = headers[0]
    order = parse_pasted_people("\n".join(lines[:index]))
    if not order.people:
        raise ValueError("Добавьте участников списка на заказ перед строкой «Долг:».")
    debt_heading = DEBT_HEADING.match(lines[index])
    if index == len(lines) - 1 and not lines[index][debt_heading.end():].strip():
        raise ValueError("Укажите должников после заголовка или напишите «Долг: нет».")
    return order, "\n".join(lines[index:])


def task_roster_blocks(description, result="", grade=""):
    description_lists = roster_blocks(description, grade)
    lines = task_lines(description)
    heading = ""
    if not description_lists and lines:
        if DEBT_HEADING.fullmatch(lines[-1]):
            heading = "Долг"
        elif ORDER_TASK.search(normalize(lines[-1])):
            heading = "Список на заказ"
    return description_lists + roster_blocks(result, grade, initial_heading=heading)


def format_list(heading, lines):
    # Canonicalize numbering so the same task from the API and the card compares equally.
    clean_lines = (f"{index}. {line}" for index, line in enumerate(lines, 1))
    return "\n".join((heading, *clean_lines))
