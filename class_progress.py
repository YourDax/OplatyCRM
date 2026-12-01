import sqlite3
from contextlib import closing, contextmanager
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
