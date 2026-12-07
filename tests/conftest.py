import os

import pytest

from monthend.amazon_parse import interpret


def raw(date_text, amount_text, order, *, section="completed", merchant="AMZN Mktp US",
        label=None, method="Visa ****1234", partial=False):
    return {"section": section, "date_text": date_text, "payment_method": method,
            "amount_text": amount_text, "order_number": order, "merchant": merchant,
            "label": label, "partially_visible": partial}


def rows(*raws, period=(2026, 11)):
    return interpret(list(raws), period)


@pytest.fixture
def db():
    """A scratch ShopTracker schema. Set TEST_DATABASE_URL to run; skipped otherwise.
    Never point this at the real database: it truncates the charge tables."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    os.environ["DATABASE_URL"] = url
    from monthend.shoptracker import database
    database.initialize()
    with database.get_connection() as conn:
        conn.cursor().execute("CREATE TABLE IF NOT EXISTS monthend_handled (key TEXT PRIMARY KEY, kind TEXT NOT NULL, note TEXT, handled_at TIMESTAMPTZ NOT NULL DEFAULT now()); TRUNCATE charge_batches, charges, monthend_handled RESTART IDENTITY CASCADE")
    return database
