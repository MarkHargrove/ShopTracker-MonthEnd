from monthend.stitch import classify, stitch, to_charges
from conftest import raw, rows

A = raw("November 28, 2026", "-$10.00", "112-A")
B = raw("November 27, 2026", "-$20.00", "112-B")
C = raw("November 26, 2026", "-$30.00", "112-C")
D = raw("November 25, 2026", "-$40.00", "112-D")


def test_one_row_overlap_is_removed():
    res = stitch([rows(A, B), rows(B, C), rows(C, D)])
    assert [r.order_number for r in res.usable] == ["112-A", "112-B", "112-C", "112-D"]
    assert res.tie_points_ok and len(res.tie_points) == 2
    assert res.covered == ("2026-11-25", "2026-11-28")


def test_missing_overlap_is_reported_and_nothing_dropped():
    res = stitch([rows(A, B), rows(C, D)])
    assert not res.tie_points_ok
    assert "rows may be missing" in res.tie_points[0].detail
    assert len(res.usable) == 4


def test_identical_legal_charges_are_not_deduped_by_value():
    twin = raw("November 27, 2026", "-$20.00", "112-B")
    res = stitch([rows(A, B, twin), rows(twin, C)])
    # B and its twin both survive; only the positional overlap row is dropped
    assert [r.order_number for r in res.usable] == ["112-A", "112-B", "112-B", "112-C"]
    assert res.tie_points_ok


def test_bigger_overlap_is_flagged_not_guessed():
    res = stitch([rows(A, B, C), rows(B, C, D)])
    assert not res.tie_points_ok
    assert "more than one row" in res.tie_points[0].detail
    assert len(res.usable) == 6          # left for a human to resolve


def test_cut_off_rows_ignored_for_tie_and_never_committed():
    cut_c = raw("November 26, 2026", "-$30.00", "112-C", partial=True)
    cut_b = raw("November 27, 2026", "-$20.00", "112-B", partial=True)
    res = stitch([rows(A, B, cut_c), rows(cut_b, B, C)])
    assert res.tie_points_ok
    assert [r.order_number for r in res.usable] == ["112-A", "112-B", "112-C"]
    assert len(res.skipped) == 2


def test_out_of_order_pieces_warn():
    res = stitch([rows(C, D), rows(A, B)])
    assert any("backwards" in w for w in res.warnings)


def test_to_charges_and_mixed_cards():
    other = raw("November 24, 2026", "+$5.00", "112-E", method="Gift card")
    charges, main = to_charges(stitch([rows(A, B, other)]))
    assert main == "Visa ****1234"
    assert [c.charge_date for c in charges] == ["2026-11-24", "2026-11-27", "2026-11-28"]
    assert charges[0].kind == "refund" and charges[0].amount == -5.0
    assert charges[0].note == "paid with Gift card" and charges[1].note is None


def test_classify():
    assert classify(None) == "account_credit"
    assert classify("D01-1234567-1234567") == "digital"
    assert classify("112-1234567-1234567") is None
