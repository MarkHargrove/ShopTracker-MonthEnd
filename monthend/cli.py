"""Command-line check of a capture before the web pages exist.

    python -m monthend.cli show   --period 2026-11 --account NAME
    python -m monthend.cli add    --period 2026-11 --account NAME FILE...
    python -m monthend.cli commit --period 2026-11 --account NAME [--replace]
    python -m monthend.cli hash-password
    python -m monthend.cli reset  --period 2026-11 [--yes]

`add` copies screenshots into the capture folder in the order given. `show` parses
(once per image, then cached), stitches and prints the result.
"""
import argparse
import sys
from pathlib import Path

from . import capture


def _print(result) -> None:
    for piece, r in result.rows:
        flag = "" if r.usable else "  SKIP: " + "; ".join(r.problems)
        amt = f"{r.amount:>9.2f}" if r.amount is not None else "        ?"
        print(f"  p{piece} {r.charge_date or '??????????'} {amt}  "
              f"{(r.order_number or '-'):<20} {(r.descriptor or '')[:30]:<30}"
              f" {r.payment_method or ''}{flag}")
    print()
    for t in result.tie_points:
        print(f"  tie after piece {t.after_piece}: {'OK' if t.ok else 'BROKEN'}  {t.detail}")
    for w in result.warnings:
        print(f"  warning: {w}")
    if result.covered:
        net = sum(r.amount for r in result.usable)
        print(f"\n  {len(result.usable)} usable rows, {result.covered[0]} .. "
              f"{result.covered[1]}, net ${net:,.2f}")
        if len(result.payment_methods) > 1:
            print(f"  payment methods: {dict(result.payment_methods)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="monthend.cli")
    ap.add_argument("action", choices=["show", "add", "commit", "hash-password", "reset"])
    ap.add_argument("--period")
    ap.add_argument("--account")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--yes", action="store_true", help="reset without asking")
    ap.add_argument("files", nargs="*", type=Path)
    a = ap.parse_args(argv)
    if a.action == "hash-password":
        import getpass
        from .auth import hash_password
        pw = getpass.getpass("Password: ")
        if pw != getpass.getpass("Again: "):
            print("Passwords differ.")
            return 1
        print(f"MONTHEND_PASSWORD_HASH={hash_password(pw)}")
        return 0
    if a.action == "reset":
        if not a.period:
            ap.error("--period is required")
        from . import reset
        p = reset.plan(a.period)
        print(f"Reset {a.period} will:")
        for b in p.batches:
            print(f"  delete Amazon batch #{b['id']} ({b['account']}, {b['covered_from']} to "
                  f"{b['covered_to']}, {b['row_count']} rows)")
        print(f"  remove {len(p.marks)} handled mark(s)")
        print(f"  move {p.folder} aside" if p.folder else "  (no files for this month)")
        print("It will not touch ShopTracker purchases, or batches this app didn't create.")
        if not (p.batches or p.marks or p.folder):
            print("Nothing to reset.")
            return 0
        if not a.yes and input("Go ahead? [y/N] ").strip().lower() != "y":
            print("Nothing changed.")
            return 1
        moved = reset.execute(p)
        print("Done." + (f" Files moved to {moved}" if moved else ""))
        return 0
    if not (a.period and a.account):
        ap.error("--period and --account are required")
    folder = capture.capture_dir(a.period, a.account)

    if a.action == "add":
        for f in a.files:
            print(capture.save_piece(folder, f.read_bytes(), f.suffix))
        return 0
    result = capture.parse_and_stitch(folder, a.period)
    _print(result)
    if a.action == "commit":
        out = capture.commit(result, a.account, a.period,
                             piece_count=len(capture.pieces(folder)), replace=a.replace)
        if out.conflicts:
            print("\nNot committed: overlaps existing batch(es) "
                  + ", ".join(f"#{b['id']} {b['covered_from']}..{b['covered_to']}"
                              for b in out.conflicts) + ". Use --replace.")
            return 1
        print(f"\ncommitted batch #{out.batch_id}"
              + (f", replaced {out.replaced}" if out.replaced else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
