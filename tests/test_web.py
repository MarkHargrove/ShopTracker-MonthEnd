import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from monthend import auth, web
from conftest import raw

PIECE1 = [raw("Nov 30, 2026", "-$10.00", "112-A"), raw("Nov 21, 2026", "-$20.00", "112-B")]
PIECE2 = [raw("Nov 21, 2026", "-$20.00", "112-B"), raw("Nov 09, 2026", "-$30.00", "112-C")]


class QueueClient:
    """Fake Anthropic client returning one prepared transcription per call."""
    def __init__(self, *responses):
        self.queue = list(responses)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        rows = self.queue.pop(0)
        return SimpleNamespace(stop_reason="end_turn", content=[
            SimpleNamespace(type="text", text=json.dumps({"rows": rows}))])


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MONTHEND_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONTHEND_ACCOUNTS", "Acct One,Acct Two")
    monkeypatch.setenv("MONTHEND_PASSWORD_HASH", auth.hash_password("pw"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    return TestClient(web.app)


def login(c):
    assert c.post("/login", data={"password": "pw"}, follow_redirects=False).status_code == 303


def test_password_hash_roundtrip():
    h = auth.hash_password("secret")
    assert auth.check_password("secret", h) and not auth.check_password("nope", h)
    assert not auth.check_password("x", "garbage")


def test_pages_need_login(client):
    r = client.get("/import", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/login", data={"password": "wrong"}).status_code == 401
    r = client.post("/import/piece", data={"period": "2026-11", "account": "Acct One"},
                    files={"file": ("a.png", b"x", "image/png")})
    assert r.status_code == 401


def test_paste_two_pieces_then_review(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "parser_client", QueueClient(PIECE1, PIECE2))
    login(client)
    for img in (b"one", b"two"):
        r = client.post("/import/piece", data={"period": "2026-11", "account": "Acct Two"},
                        files={"file": ("image.png", img, "image/png")})
        assert r.json()["ok"], r.json()
    assert (tmp_path / "2026-11/amazon/acct-two/piece-02.json").exists()

    page = client.get("/import?period=2026-11&account=Acct Two").text
    assert "they overlap correctly" in page
    assert "Save 3 transactions for Acct Two" in page
    assert "60.00" in page                        # net
    assert "reach the database right now" in page  # shown, not fatal

    client.post("/import/remove-last", data={"period": "2026-11", "account": "Acct Two"})
    assert not (tmp_path / "2026-11/amazon/acct-two/piece-02.png").exists()


def test_rejects_unknown_account_and_non_images(client):
    login(client)
    r = client.post("/import/piece", data={"period": "2026-11", "account": "Mallory"},
                    files={"file": ("a.png", b"x", "image/png")})
    assert r.status_code == 400
    r = client.post("/import/piece", data={"period": "2026-11", "account": "Acct One"},
                    files={"file": ("a.txt", b"x", "text/plain")})
    assert r.status_code == 400
    assert client.get("/files/2026-11/Acct One/..%2F..%2Fetc").status_code == 404


def test_commit_and_conflict(client, monkeypatch, db):
    monkeypatch.setenv("DATABASE_URL", __import__("os").environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(web, "parser_client", QueueClient(PIECE1))
    login(client)
    client.post("/import/piece", data={"period": "2026-11", "account": "Acct One"},
                files={"file": ("a.png", b"one", "image/png")})
    page = client.post("/import/commit", data={"period": "2026-11", "account": "Acct One"}).text
    assert "Saved 2 rows for Acct One" in page
    page = client.post("/import/commit", data={"period": "2026-11", "account": "Acct One"}).text
    assert "Replace it" in page
    page = client.post("/import/commit", data={"period": "2026-11", "account": "Acct One",
                                                "replace": "true"}).text
    assert "Replaced batch" in page
    assert len(db.get_charges("2026-11-01", "2026-11-30", account="Acct One")) == 2


def test_no_password_means_no_login(client, monkeypatch):
    monkeypatch.setenv("MONTHEND_PASSWORD_HASH", "")
    r = client.get("/import", follow_redirects=False)
    assert r.status_code == 200 and "Log out" not in r.text
    assert client.get("/login", follow_redirects=False).headers["location"] == "/"


def test_chase_upload(client, tmp_path):
    login(client)
    from test_chase import CSV
    r = client.post("/chase", data={"period": "2026-08"},
                    files={"file": ("Chase5152_Activity.CSV", CSV.encode(), "text/csv")})
    assert "Read 3 transactions" in r.text and "22.92" in r.text
    assert (tmp_path / "2026-08/chase/Chase5152_Activity.csv").exists()
    r = client.post("/chase", data={"period": "2026-11"},
                    files={"file": ("bad.csv", b"a,b\n1,2\n", "text/csv")})
    assert "Couldn" in r.text and not list((tmp_path / "2026-11/chase").iterdir())


def test_reconcile_page_without_statement(client):
    login(client)
    r = client.get("/reconcile?period=2026-11")
    assert r.status_code == 200 and "No Chase statement uploaded" in r.text
