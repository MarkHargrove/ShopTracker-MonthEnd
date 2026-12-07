import json
from types import SimpleNamespace

import pytest

from monthend import amazon_parse as ap
from conftest import raw, rows


class FakeClient:
    """Stands in for anthropic.Anthropic; records calls."""
    def __init__(self, raw_rows, stop_reason="end_turn"):
        self.calls = []
        payload = json.dumps({"rows": raw_rows})
        resp = SimpleNamespace(stop_reason=stop_reason,
                               content=[SimpleNamespace(type="text", text=payload)])
        self.beta = SimpleNamespace(messages=SimpleNamespace(
            create=lambda **kw: (self.calls.append(kw), resp)[1]))


def test_amount_sign_flips_to_money_out_positive():
    assert ap.parse_amount("-$23.45") == 23.45
    assert ap.parse_amount("+$5.00") == -5.00
    assert ap.parse_amount("-$1,234.56") == 1234.56
    assert ap.parse_amount("$5.00") is None          # unsigned is ambiguous
    assert ap.parse_amount("garbage") is None


def test_date_with_and_without_year():
    assert ap.parse_date("November 28, 2026") == "2026-11-28"
    assert ap.parse_date("Nov 3, 2026") == "2026-11-03"
    # no year: nearest to the capture month, never "this year" by default
    assert ap.parse_date("December 30", (2027, 1)) == "2026-12-30"
    assert ap.parse_date("January 2", (2026, 12)) == "2027-01-02"
    assert ap.parse_date("December 30") is None


def test_interpret_kinds_and_problems():
    r = rows(raw("November 28, 2026", "-$23.45", "112-1111111-1111111"),
             raw("November 27, 2026", "+$87.25", None, merchant=None, label="Sales tax credit"),
             raw(None, "-$9.99", "113-1", section="in_progress"),
             raw("November 26, 2026", "-$4.00", "114-2", partial=True))
    assert (r[0].kind, r[0].amount, r[0].usable) == ("charge", 23.45, True)
    assert (r[1].kind, r[1].amount, r[1].order_number) == ("refund", -87.25, None)
    assert r[1].descriptor == "Sales tax credit"
    assert not r[2].usable and "in progress" in r[2].problems[0]
    assert not r[3].usable


def test_cache_parses_once_and_reparses_when_image_changes(tmp_path):
    img = tmp_path / "piece-01.png"
    img.write_bytes(b"\x89PNG fake")
    client = FakeClient([raw("November 28, 2026", "-$23.45", "112-1")])
    first = ap.parse_screenshot(img, (2026, 11), client=client)
    second = ap.parse_screenshot(img, (2026, 11), client=client)
    assert len(client.calls) == 1
    assert [r.amount for r in first] == [r.amount for r in second] == [23.45]
    cached = json.loads((tmp_path / "piece-01.json").read_text())
    assert cached["rows"][0]["amount_text"] == "-$23.45"

    img.write_bytes(b"\x89PNG different")
    ap.parse_screenshot(img, (2026, 11), client=client)
    assert len(client.calls) == 2
    ap.parse_screenshot(img, (2026, 11), client=client, force=True)
    assert len(client.calls) == 3


def test_request_shape(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    client = FakeClient([])
    ap.transcribe(img, client=client, model="m")
    kw = client.calls[0]
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["messages"][0]["content"][0]["source"]["media_type"] == "image/png"


def test_refusal_and_truncation_raise(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    for reason in ("refusal", "max_tokens"):
        with pytest.raises(ap.ParseError):
            ap.transcribe(img, client=FakeClient([], stop_reason=reason))
