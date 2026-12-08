import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path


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
            yield database

    def marked(self, day):
        with self.database() as database:
            return set(database.execute(
                "SELECT source, school, class_name FROM processed_classes WHERE day = ?", (day.isoformat(),)
            ))

    def set_marked(self, day, keys, marked):
        records = [(day.isoformat(), *key) for key in keys]
        with self.database() as database:
            if marked:
                database.executemany("INSERT OR IGNORE INTO processed_classes VALUES (?, ?, ?, ?)", records)
            else:
                database.executemany(
                    "DELETE FROM processed_classes WHERE (day, source, school, class_name) = (?, ?, ?, ?)", records
                )

    def remember_report(self, source, day):
        with self.database() as database:
            self.create_history(database)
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
                ORDER BY julianday(opened_at) DESC, rowid DESC
            """, (include_periods,)).fetchall()

    @staticmethod
    def create_history(database):
        database.execute("""
            CREATE TABLE IF NOT EXISTS recent_reports (
                path TEXT NOT NULL, day TEXT NOT NULL, opened_at TEXT NOT NULL, PRIMARY KEY (path, day)
            )
        """)
