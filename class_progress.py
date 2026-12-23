from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
import json
from collections import Counter
from hashlib import sha256


def payment_signature(payment):
    # Row numbers are generated on import and may change when a sheet is sorted.
    values = (None if payment.payment_date_export else payment.order_id, payment.name.casefold(),
              payment.amount, str(payment.quantity), str(payment.day))
    return sha256(json.dumps(values).encode()).hexdigest()


def changes(payments, previous):
    remaining = Counter(previous)
    added = set()
    for payment in payments:
        signature = payment_signature(payment)
        if remaining[signature]:
            remaining[signature] -= 1
        else:
            added.add(payment.order_id)
    return added, bool(added or +remaining)


class ClassProgress:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def database(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("""
                CREATE TABLE IF NOT EXISTS processed_classes (
                    day TEXT, source TEXT, school TEXT, class_name TEXT,
                    PRIMARY KEY (day, source, school, class_name)
                )
            """)
            database.execute("""
                CREATE TABLE IF NOT EXISTS processed_rows (
                    day TEXT, source TEXT, school TEXT, class_name TEXT, signatures TEXT NOT NULL,
                    PRIMARY KEY (day, source, school, class_name)
                )
            """)
            yield database

    def marked(self, day):
        with self.database() as database:
            return set(database.execute(
                "SELECT source, school, class_name FROM processed_classes WHERE day = ?", (day.isoformat(),)
            ))

    def snapshots(self, day):
        with self.database() as database:
            return {(src, school, label): json.loads(rows) for src, school, label, rows in database.execute(
                "SELECT source, school, class_name, signatures FROM processed_rows WHERE day=?", (day.isoformat(),)
            )}

    def set_marked(self, day, keys, marked, groups=None):
        records = [(day.isoformat(), *key) for key in keys]
        with self.database() as database:
            database.executemany(
                "DELETE FROM processed_rows WHERE (day, source, school, class_name) = (?, ?, ?, ?)", records)
            if marked and groups is not None:
                database.executemany("INSERT INTO processed_rows VALUES (?, ?, ?, ?, ?)", (
                    (*record, json.dumps([payment_signature(p) for p in groups[record[1:]].payments]))
                    for record in records))
            if marked:
                database.executemany("INSERT OR IGNORE INTO processed_classes VALUES (?, ?, ?, ?)", records)
            else:
                database.executemany(
                    "DELETE FROM processed_classes WHERE (day, source, school, class_name) = (?, ?, ?, ?)", records
                )

    def remember_report(self, source, day):
        with self.database() as database:
            self.create_history(database)
            # Reuse the oldest slot at capacity, preserving any pre-existing larger archive.
            if not database.execute("SELECT 1 FROM recent_reports WHERE path=? AND day=?",
                                    (str(source), day.isoformat())).fetchone():
                database.execute("""DELETE FROM recent_reports WHERE rowid = (
                    SELECT rowid FROM recent_reports ORDER BY julianday(opened_at) DESC, rowid DESC
                    LIMIT 1 OFFSET 99
                )""")
            database.execute("""
                INSERT INTO recent_reports VALUES (?, ?, ?)
                ON CONFLICT(path, day) DO UPDATE SET opened_at = excluded.opened_at
            """, (str(source), day.isoformat(), datetime.now().astimezone().isoformat()))

    def recent_reports(self, *, include_periods=False):
        with self.database() as database:
            self.create_history(database)
            return database.execute("""
                SELECT path, day, opened_at FROM recent_reports
                WHERE ? OR instr(day, '/') = 0
                ORDER BY julianday(opened_at) DESC, rowid DESC LIMIT 100
            """, (include_periods,)).fetchall()

    @staticmethod
    def create_history(database):
        database.execute("""
            CREATE TABLE IF NOT EXISTS recent_reports (
                path TEXT NOT NULL, day TEXT NOT NULL, opened_at TEXT NOT NULL, PRIMARY KEY (path, day)
            )
        """)
