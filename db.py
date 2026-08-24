"""
db.py
─────
SQLite connection helper for the CRM. Single place that knows how to
open the database, apply the schema on first run, and hand back
row objects that behave like dicts (sqlite3.Row) so the rest of the
codebase can keep using data.get("field") style access where convenient.
"""

import sqlite3
from pathlib import Path

_SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def dict_factory(cursor, row):
    fields = [c[0] for c in cursor.description]
    return dict(zip(fields, row))


def get_connection(db_path: Path) -> sqlite3.Connection:
    """
    Open (and if needed, initialize) the CRM SQLite database.
    Returns a connection with foreign keys on and rows as plain dicts.
    Creates db_path's parent directory if it doesn't exist yet, so callers
    don't need to coordinate directory creation before connecting.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not db_path.exists()
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = dict_factory
    conn.execute("PRAGMA foreign_keys = ON")

    if is_new:
        conn.executescript(_SCHEMA_PATH.read_text())
        conn.commit()
    else:
        # Make sure any tables added to schema.sql since this DB was created
        # exist (CREATE TABLE IF NOT EXISTS would be needed in schema.sql for
        # this to matter across upgrades — schema.sql already just uses
        # CREATE TABLE, so this executescript on an existing DB is a no-op
        # unless run against a partially-initialized file).
        try:
            conn.executescript(_SCHEMA_PATH.read_text())
            conn.commit()
        except sqlite3.OperationalError:
            # Tables already exist — expected on every normal startup.
            conn.rollback()

    return conn
