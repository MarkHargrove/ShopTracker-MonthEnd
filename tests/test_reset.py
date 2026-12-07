from monthend import capture, handled, reset
from monthend.stitch import stitch
from conftest import raw, rows


def test_reset_only_touches_this_apps_month(db, tmp_path, monkeypatch):
    monkeypatch.setenv("MONTHEND_DATA_DIR", str(tmp_path))
    res = stitch([rows(raw("November 20, 2026", "-$10.00", "112-A"))])
    ours = capture.commit(res, "A", "2026-11", piece_count=1).batch_id
    other = db.insert_charge_batch("amazon", "B", None, [db.Charge("2026-11-05", 5.0, "charge")],
                                   note="loaded by hand")
    october = capture.commit(stitch([rows(raw("October 20, 2026", "-$7.00", "112-O"),
                                          period=(2026, 10))]), "A", "2026-10", 1).batch_id
    handled.mark("not_posted|112-A|10.00|2026-11-20", "not_posted")
    handled.mark("not_posted|112-Q|9.00|2026-09-01", "not_posted")
    folder = capture.save_piece(capture.capture_dir("2026-11", "A"), b"x", ".png").parent

    p = reset.plan("2026-11")
    assert [b["id"] for b in p.batches] == [ours] and len(p.marks) == 1
    moved = reset.execute(p)
    left = {b["id"] for b in db.get_charge_batches()}
    assert ours not in left and {other, october} <= left
    assert list(handled.all_marks()) == ["not_posted|112-Q|9.00|2026-09-01"]
    assert not (tmp_path / "2026-11").exists() and (moved / "amazon/a/piece-01.png").exists()
    assert folder.name == "a"
