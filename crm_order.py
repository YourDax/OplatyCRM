import re
from html import unescape
from html.parser import HTMLParser

from reconciliation import normalize, parse_people


ORDER_TASK = re.compile(
    r"\b(?:внести|оформить)\s+заказ\b|\bсписок\s+(?:на|для)\s+заказ(?:а)?\b",
    re.I,
)
NUMBERED_LINE = re.compile(r"^\s*(\d{1,3})[.)]\s*(?=[a-zа-яё])", re.I)
INLINE_NUMBER = re.compile(r"(?<![\w\d])(?=\d{1,3}[.)]\s*[a-zа-яё])", re.I)


class TaskText(HTMLParser):
    """Keep the text and the row boundaries used by CRM task descriptions."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, _attrs):
        if tag in {"br", "li", "p", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"li", "p", "div"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def task_lines(value):
    if not isinstance(value, str):
        return []
    parser = TaskText()
    parser.feed(unescape(value))
    parser.close()
    return [part.strip() for line in "".join(parser.parts).splitlines()
            for part in INLINE_NUMBER.split(line) if part.strip()]


def order_task_blocks(description, result=""):
    descriptions = task_lines(description)
    completion = task_lines(result)
    blocks = []
    for lines in (descriptions, completion):
        for index, line in enumerate(lines):
            if not ORDER_TASK.search(normalize(line)):
                continue
            body = lines[index + 1:]
            if body and parse_people(body).people:
                blocks.append(body)
            if lines is descriptions and not any(ORDER_TASK.search(normalize(text)) for text in completion):
                if completion and (NUMBERED_LINE.match(completion[0]) or len(parse_people(completion).people) >= 2):
                    blocks.append(completion)
            break
    return tuple(format_list(block) for block in blocks)


def feed_order_blocks(text):
    """Read the numbered task result from the rendered card. Stop at the next feed item."""
    lines = []
    for line in text.splitlines():
        lines.extend(part.strip() for part in INLINE_NUMBER.split(line) if part.strip())
    blocks = []
    for index, heading in enumerate(lines):
        if not ORDER_TASK.search(normalize(heading)):
            continue
        rows = []
        for line in lines[index + 1:]:
            numbered = NUMBERED_LINE.match(line)
            if not numbered:
                if not rows and normalize(line).rstrip(":") in {"результат", "результат выполнения"}:
                    continue
                break
            if int(numbered[1]) != len(rows) + 1:
                if rows:
                    rows.append("[Пропущена строка списка]")
                break
            if not parse_people([line]).people:
                if rows:
                    rows.append("[Нераспознанная строка списка]")
                break
            rows.append(line)
        if rows:
            blocks.append(format_list(rows))
    return tuple(blocks)


def format_list(lines):
    # Canonicalize numbering so the same task from the API and the card compares equally.
    clean_lines = (NUMBERED_LINE.sub("", line).strip() for line in lines)
    return "\n".join(("Список на заказ", *clean_lines))
