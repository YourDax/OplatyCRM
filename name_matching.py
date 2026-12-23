from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from given_names import ALIASES


WORD = r"[^\W\d_]+"
NAME_WORD = rf"{WORD}(?:[-']{WORD})*"
NAME_RE = re.compile(rf"{NAME_WORD}(?: {NAME_WORD}){{0,3}}")
TOKEN = re.compile(NAME_WORD)
CYRILLIC = re.compile(r"[а-я]")
PATRONYMIC = re.compile(r"(?:ович|евич|ич|овна|евна|ична|инична)$")
SUFFIX = str.maketrans({"‐": "-", "‑": "-", "–": "-", "’": "'", "ʼ": "'", "‘": "'"})
LOOKALIKES = str.maketrans("abcehkmoptxy", "авсенкмортху")
ROMAN = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                 ("a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
                  "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya")))
LABEL = re.compile(
    r"(?<!\w)(?:фио|ф\s*\.\s*и\s*\.\s*о\.?|фамилия|имя|отчество|"
    r"оплата(?:\s+за)?|оплатил[аи]?|плательщик|заказ|класс)\s*[:=–—-]?\s*(?!\w)", re.I,
)
CHILD = re.compile(r"\b(?:(?:фио\s+)?(?:ребенок|ребенка|ученик(?:а)?|ученица|ученицы)|за\s+ребенка)\s*[:=–—-]\s*")
ADULT = re.compile(r"\b(?:мама|папа|родитель|плательщик)\s*[:=–—-]")
EMAIL = re.compile(r"[^\s,;()]+@[^\s,;()]+")
NUMBER = re.compile(r"(?<!\w)\+?\d+(?:[\s().-]*\d+)*(?:[a-zа-я](?!\w))?")
JOIN = re.compile(r"(?<=\w{2})\s+и\s+(?=\w{2})|[+&/]")
GIVEN_NAMES = set(ALIASES).union(*ALIASES.values())
EDGE_MARKS = " \t\r\n.,;:!?+＋-–—*✓✔✅"
SURNAME_ENDINGS = (
    ("овой", "ова"), ("евой", "ева"), ("иной", "ина"), ("ыной", "ына"),
    ("скую", "ская"), ("ской", "ская"), ("цкую", "цкая"), ("цкой", "цкая"),
    ("ову", "ов"), ("еву", "ев"), ("ину", "ин"), ("ыну", "ын"),
    ("овым", "ов"), ("евым", "ев"), ("иным", "ин"), ("ыным", "ын"),
    ("ского", "ский"), ("скому", "ский"), ("цкого", "цкий"), ("цкому", "цкий"),
)


@dataclass(frozen=True)
class NameMatch:
    person: str
    status: str
    reason: str = ""


def normalize_name(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е").translate(SUFFIX)
    return "".join(char for char in text if unicodedata.category(char) not in {"Cf", "Mn"})


def canonical_token(token: str) -> str:
    if CYRILLIC.search(token) and all(not char.isascii() or not char.isalpha()
                                    or char in "abcehkmoptxy" for char in token):
        return token.translate(LOOKALIKES)
    return token


def name_tokens(text: str) -> tuple[str, ...]:
    normalized = re.sub(r"(?<=\w)\s*-\s*(?=\w)", "-", normalize_name(text))
    return tuple(canonical_token(token) for token in TOKEN.findall(normalized))


def payment_tokens(raw: str) -> tuple[tuple[str, ...], bool]:
    text = normalize_name(raw)
    # A parent and a child may both be specified; an explicit child label has priority.
    children = list(CHILD.finditer(text))
    if len(children) == 1:
        text = ADULT.split(text[children[0].end():], maxsplit=1)[0].strip(" ,;\r\n")
    text = LABEL.sub(" ", EMAIL.sub(" ", text))
    text = NUMBER.sub(" ", text).strip(EDGE_MARKS)
    tokens = name_tokens(text)
    joined = bool(JOIN.search(text)) or sum(len(name_tokens(part)) >= 2 for part in re.split(r"[,;\n]", text)) > 1
    return tokens, len(children) > 1 or joined or len(tokens) > 3


def split_patronymic(tokens: tuple[str, ...]) -> tuple[tuple[str, ...], str]:
    if len(tokens) == 3:
        indices = [index for index, token in enumerate(tokens) if PATRONYMIC.search(token)]
        if len(indices) == 1:
            index = indices[0]
            return tokens[:index] + tokens[index + 1:], tokens[index]
    return tokens, ""


def romanize(token: str) -> str:
    return "".join(ROMAN.get(char, char) for char in token)


def one_typo(left: str, right: str) -> bool:
    if left == right or min(len(left), len(right)) < 4 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) > len(right):
        left, right = right, left
    if len(left) != len(right):
        index = next((i for i, char in enumerate(left) if char != right[i]), len(left))
        return left[index:] == right[index + 1:]
    differences = [i for i, pair in enumerate(zip(left, right)) if pair[0] != pair[1]]
    if len(differences) == 1:
        return True
    if len(differences) == 2:
        first, second = differences
        return second == first + 1 and (left[first], left[second]) == (right[second], right[first])
    return False


def name_alias(left: str, right: str) -> bool:
    # Direct pairs only. A shared nickname does not make two full names equivalent.
    return right in ALIASES.get(left, ()) or left in ALIASES.get(right, ())


def matches_given_name(entered: tuple[str, ...], roster: tuple[str, ...]) -> bool:
    if len(entered) != 2 or len(roster) != 2:
        return False
    surname, given = roster
    # CRM normally puts the surname first. Allow a clearly reversed entry too.
    if surname in GIVEN_NAMES and given not in GIVEN_NAMES:
        surname, given = given, surname
    if len(surname) < 2:
        return False
    first, second = entered
    return ((first == surname and name_alias(given, second))
            or (second == surname and name_alias(given, first)))


def variants(left: str, right: str) -> str:
    if left == right:
        return "точно"
    if min(len(left), len(right)) == 1 and left[0] == right[0]:
        return "инициал"
    if name_alias(left, right):
        return "вариант имени"
    if romanize(left) == romanize(right):
        return "транслитерация"
    for modified, original in ((left, right), (right, left)):
        if any(modified.endswith(ending) and len(modified) > len(ending) + 2 and
               modified[:-len(ending)] + canonical == original for ending, canonical in SURNAME_ENDINGS):
            return "форма фамилии"
    if one_typo(left, right):
        return "возможная опечатка"
    return ""


def score_person(payer: tuple[str, ...], person: tuple[str, ...]) -> tuple[int, str]:
    if not payer or not person:
        return 0, ""
    entered, patronymic = split_patronymic(payer)
    roster, expected_patronymic = split_patronymic(person)
    if len(roster) == 1:
        token = roster[0]
        if token in entered:
            if len(entered) >= 2 and len(token) > 1 and any(len(part) > 1 for part in entered if part != token):
                return 90, "В amoCRM указана только фамилия, она найдена среди слов оплаты"
            return 65, "Присутствует только одно сопоставимое слово"
        for part in entered:
            reason = variants(token, part)
            if reason in {"транслитерация", "возможная опечатка", "форма фамилии"}:
                return 45, reason.capitalize()
        return 0, ""
    if len(entered) >= 2 and len(roster) == 2 and set(roster) <= set(entered) and len(set(roster)) == 2:
        if patronymic and expected_patronymic and patronymic != expected_patronymic:
            return 75, "Имя и фамилия совпали, отчества различаются"
        return 100, "Имя и фамилия совпали"
    if matches_given_name(entered, roster):
        if patronymic and expected_patronymic and patronymic != expected_patronymic:
            return 75, "Фамилия и вариант имени совпали, отчества различаются"
        return 95, "Фамилия совпала, имя указано в другой форме"
    if len(entered) == len(roster) == 3 and sorted(entered) == sorted(roster):
        return 100, "Все три части ФИО совпали"
    if len(roster) == 2:
        left, right = roster
        partial = [(variants(left, first), variants(right, second)) for at, first in enumerate(entered)
                   for index, second in enumerate(entered) if index != at]
        for reason in ("инициал", "вариант имени", "транслитерация", "форма фамилии", "возможная опечатка"):
            if any({a, b} == {"точно", reason} for a, b in partial):
                return 75, reason.capitalize()
        if ("транслитерация", "транслитерация") in partial:
            return 70, "Имя и фамилия похожи в транслитерации"
    if set(roster).intersection(entered):
        return 60, "Совпала одна часть ФИО, остальные части отсутствуют или отличаются"
    return 0, ""


def match_names(raw: str, people: tuple[str, ...], order_people: tuple[str, ...] = (), *,
                roster_name=None) -> NameMatch:
    payer, multiple_fields = payment_tokens(raw)
    def roster_tokens(person):
        return name_tokens(roster_name(person) if roster_name else person)

    scored = []
    for person in people:
        score, reason = score_person(payer, roster_tokens(person))
        if score:
            scored.append((score, person, reason))
    scored.sort(key=lambda item: -item[0])
    if not payer:
        return NameMatch("", "ФИО в оплате не распознано", "В поле имени нет распознаваемых слов")
    if not scored:
        return NameMatch("", "Человек отсутствует в списке", "Можно вручную выбрать участника класса")
    top, person, reason = scored[0]
    if multiple_fields:
        return NameMatch("", "В оплате несколько имён или лишние данные", "Проверьте, кому относится платёж")
    # The complete order may expose namesakes absent from the current debt list.
    tokens = roster_tokens(person)
    same_surname = len(tokens) == 1 and sum(
        tokens[0] in split_patronymic(roster_tokens(other))[0] for other in order_people
    ) > 1
    tied = len(scored) > 1 and scored[1][0] == top
    conflicting_single = top == 90 and sum(score >= 75 for score, _, _ in scored) > 1
    entered, patronymic = split_patronymic(payer)
    remaining = set(entered).difference(tokens)
    extra_candidate = top == 100 and not patronymic and any(
        score >= 90 and remaining.intersection(roster_tokens(other)) for score, other, _ in scored[1:]
    )
    alias_conflict = top >= 95 and any(score == 95 or (top == 95 and score == 90)
                                       for score, _, _ in scored[1:])
    if top == 95:
        # Either list may use the short form. Check both spellings against the order.
        roster, _ = split_patronymic(tokens)
        possible = 0
        for other in order_people:
            parts, _ = split_patronymic(roster_tokens(other))
            if len(parts) != 2:
                continue
            matches = [sorted(parts) == sorted(name) or matches_given_name(name, parts)
                       for name in (entered, roster)]
            if any(matches):
                possible += 1
                if possible > 1 or not all(matches):
                    alias_conflict = True
                    break
    if tied or same_surname or conflicting_single or extra_candidate or alias_conflict:
        return NameMatch("", "Несколько возможных участников", "Однозначный выбор по ФИО невозможен")
    if top >= 90:
        status = "Совпали имя и фамилия" if top >= 95 else "Однозначная фамилия в списке"
        return NameMatch(person, status, reason)
    status = "Совпала одна часть ФИО" if top in (60, 65) else "Похожее ФИО — проверить"
    return NameMatch(person, status, reason)
