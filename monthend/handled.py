"""Jennifer's "handled" marks on exceptions. ("handled" is a placeholder term.)

A mark is keyed by what the item is (kind, order number, amount, date), not by a row
id, so it survives a re-import of the screenshots and carries into later months. The
table belongs to this app and is created here; ShopTracker's schema is untouched.
"""
from typing import Optional

_ready = False


def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    cur.execute("""
        CREATE TABLE IF NOT EXISTS monthend_handled (
            key        TEXT PRIMARY KEY,
            kind       TEXT NOT NULL,
            note       TEXT,
            handled_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")
    _ready = True


def all_marks() -> dict:
    from .shoptracker import database
    with database.get_connection() as conn:
        cur = database._cursor(conn)
        _ensure(cur)
        cur.execute("SELECT * FROM monthend_handled")
        return {r["key"]: dict(r) for r in cur.fetchall()}


def mark(key: str, kind: str, note: Optional[str] = None) -> None:
    from .shoptracker import database
    with database.get_connection() as conn:
        cur = database._cursor(conn)
        _ensure(cur)
        cur.execute("""INSERT INTO monthend_handled (key, kind, note) VALUES (%s, %s, %s)
                       ON CONFLICT (key) DO UPDATE SET note = EXCLUDED.note,
                                                       handled_at = now()""",
                    (key, kind, note))


def unmark(key: str) -> None:
    from .shoptracker import database
    with database.get_connection() as conn:
        cur = database._cursor(conn)
        _ensure(cur)
        cur.execute("DELETE FROM monthend_handled WHERE key = %s", (key,))
