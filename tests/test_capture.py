import pytest

from monthend import capture
from monthend.stitch import stitch
from conftest import raw, rows

A = raw("November 28, 2026", "-$10.00", "112-A")
B = raw("November 27, 2026", "-$20.00", "112-B")
CREDIT = raw("November 20, 2026", "+$87.25", None, merchant=None, label="Sales tax credit")


def test_piece_files_numbered_in_order(tmp_path):
    folder = capture.capture_dir("2026-11", "Account One", root=tmp_path)
    assert folder.name == "account-one"
    p1 = capture.save_piece(folder, b"1", ".PNG")
    p2 = capture.save_piece(folder, b"2", ".png")
    (folder / "piece-01.json").write_text("{}")
    assert [p.name for p in capture.pieces(folder)] == ["piece-01.png", "piece-02.png"]
    assert (p1.name, p2.name) == ("piece-01.png", "piece-02.png")
    with pytest.raises(ValueError):
        capture.capture_dir("Nov", "x", root=tmp_path)


def test_commit_then_conflict_then_replace(db):
    res = stitch([rows(A, B, CREDIT)])
    first = capture.commit(res, "acct1", "2026-11", piece_count=1)
    assert first.committed
    stored = db.get_charges("2026-11-01", "2026-11-30", account="acct1")
    assert len(stored) == 3
    assert any(c["order_number"] is None and float(c["amount"]) == -87.25 for c in stored)

    # other account, same days: no conflict
    assert capture.commit(res, "acct2", "2026-11", piece_count=1).committed

    again = capture.commit(res, "acct1", "2026-11", piece_count=1)
    assert not again.committed and [b["id"] for b in again.conflicts] == [first.batch_id]

    replaced = capture.commit(res, "acct1", "2026-11", piece_count=1, replace=True)
    assert replaced.replaced == [first.batch_id]
    assert len(db.get_charges("2026-11-01", "2026-11-30", account="acct1")) == 3


def test_failed_tie_point_recorded_in_batch(db):
    C = raw("November 25, 2026", "-$30.00", "112-C")
    res = stitch([rows(A), rows(C)])
    out = capture.commit(res, "acct1", "2026-11", piece_count=2)
    batch = [b for b in db.get_charge_batches("amazon") if b["id"] == out.batch_id][0]
    assert batch["tie_points_ok"] is False and "tie-point after piece 1" in batch["note"]
