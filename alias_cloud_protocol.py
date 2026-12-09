"""Shared wire format for the school-alias service and desktop client."""

import json
import re
import unicodedata


BATCH_ID = re.compile(r"[0-9a-f]{32}")
REVISION_ID = re.compile(r"[0-9a-f]{32}:[0-9]+")
MAX_JOURNAL_BYTES = 900_000


def normalize(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value) if value is not None else "")
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    return " ".join(text.split()).casefold().replace("ё", "е")


def encode_journal(batches):
    return json.dumps({"version": 1, "batches": batches}, ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True).encode("utf-8")


def decode_journal(data):
    journal = json.loads(data)
    if not isinstance(journal, dict) or journal.get("version") != 1 or not isinstance(journal.get("batches"), dict):
        raise ValueError("Неверный формат общего справочника.")
    batches = journal["batches"]
    for batch_id, rows in batches.items():
        if not BATCH_ID.fullmatch(batch_id):
            raise ValueError("Неверный идентификатор изменения.")
        validate_batch(rows)
    return batches


def validate_batch(changes):
    if not isinstance(changes, list):
        raise ValueError("Неверный формат общего списка сокращений.")
    for row in changes:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("Неверный формат записи сокращения.")
        key, name, alias, parents = row
        if (not isinstance(key, str) or not key or normalize(key) != key
                or not isinstance(name, str) or normalize(name) != key
                or (alias is not None and (not isinstance(alias, str) or not normalize(alias)))
                or not isinstance(parents, list)
                or any(not isinstance(parent, str) or not REVISION_ID.fullmatch(parent) for parent in parents)):
            raise ValueError("Неверные данные в общем списке сокращений.")
    return changes
