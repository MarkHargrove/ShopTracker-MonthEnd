"""Join one account's screenshot pieces into a single run of rows.

Capture convention: consecutive pieces overlap by exactly one transaction. The overlap
is a positive assertion of continuity: the last full row of one piece must be the first
full row of the next. When it is, that duplicate is dropped. When it isn't, nothing is
dropped and the boundary is reported, because rows may be missing between the pieces.

Dedup is positional only. Two identical charges against one order on one day are
legal, so rows are never collapsed by value.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from .amazon_parse import Row

DIGITAL_PREFIX = "D01-"


@dataclass
class TiePoint:
    after_piece: int                  # 1-based: the boundary between this piece and the next
    ok: bool
    detail: str


@dataclass
class StitchResult:
    rows: list[tuple[int, Row]]       # (1-based piece number, row), in page order
    tie_points: list[TiePoint]
    warnings: list[str] = field(default_factory=list)

    @property
    def tie_points_ok(self) -> bool:
        return all(t.ok for t in self.tie_points)

    @property
    def usable(self) -> list[Row]:
        return [r for _, r in self.rows if r.usable]

    @property
    def skipped(self) -> list[tuple[int, Row]]:
        return [(p, r) for p, r in self.rows if not r.usable]

    @property
    def covered(self) -> Optional[tuple[str, str]]:
        dates = [r.charge_date for r in self.usable]
        return (min(dates), max(dates)) if dates else None

    @property
    def payment_methods(self) -> Counter:
        return Counter(r.payment_method for r in self.usable)


def _describe(r: Row) -> str:
    return f"{r.charge_date} ${r.amount:,.2f} {r.order_number or '(no order #)'}" \
        if r.amount is not None else f"{r.charge_date} (amount unreadable)"


def stitch(pieces: list[list[Row]]) -> StitchResult:
    """pieces are in capture order: the top of the payment history first."""
    out: list[tuple[int, Row]] = []
    ties: list[TiePoint] = []
    warnings: list[str] = []
    prev_full: list[Row] = []

    for n, piece in enumerate(pieces, start=1):
        # A row cut off at the edge is not the overlap row; the overlap is a full row.
        full = [r for r in piece if not r.partially_visible]
        cut = [r for r in piece if r.partially_visible]
        start = 0
        if n > 1:
            if not prev_full or not full:
                ties.append(TiePoint(n - 1, False, "a piece has no complete rows"))
            else:
                last, first = prev_full[-1], full[0]
                if last.key() == first.key() and last.amount is not None:
                    ties.append(TiePoint(n - 1, True, f"ties on {_describe(first)}"))
                    start = 1
                else:
                    detail = (f"piece {n - 1} ends with {_describe(last)}, "
                              f"piece {n} starts with {_describe(first)}")
                    # Bigger overlap than the convention? Say so, but don't drop anything:
                    # a value match deeper in can be a legitimate identical charge.
                    deeper = [k for k, r in enumerate(reversed(prev_full[:-1]), start=2)
                              if r.key() == first.key()]
                    if deeper:
                        detail += (f"; that row is {deeper[0]} rows from the end of piece "
                                   f"{n - 1}, so the pieces may overlap by more than one row")
                    else:
                        detail += "; rows may be missing between them"
                    ties.append(TiePoint(n - 1, False, detail))
        out.extend((n, r) for r in full[start:])
        # Keep cut-off rows visible on the review screen; they're never committed.
        out.extend((n, r) for r in cut)
        prev_full = full

    # Within the page, newest is at the top, so dates never increase going down.
    dated = [(p, r) for p, r in out if r.usable and r.charge_date]
    for (p1, a), (p2, b) in zip(dated, dated[1:]):
        if b.charge_date > a.charge_date:
            warnings.append(f"date goes backwards between piece {p1} ({_describe(a)}) and "
                            f"piece {p2} ({_describe(b)}): pieces out of order?")
    # Stable order: page order, with cut-off rows following their piece's full rows.
    return StitchResult(rows=out, tie_points=ties, warnings=warnings)


def classify(order_number: Optional[str]) -> Optional[str]:
    """Rows the matcher sets aside rather than reports as gaps."""
    if not order_number:
        return "account_credit"
    if order_number.upper().startswith(DIGITAL_PREFIX):
        return "digital"
    return None


def to_charges(result: StitchResult):
    """Usable rows as database.Charge, oldest first. Rows paid with a different card
    from the batch's main one carry it in note, since payment_method is per batch."""
    from .shoptracker import database
    methods = result.payment_methods
    main = methods.most_common(1)[0][0] if methods else None
    charges = []
    for r in sorted(result.usable, key=lambda r: r.charge_date):
        note = f"paid with {r.payment_method}" if r.payment_method != main else None
        charges.append(database.Charge(
            charge_date=r.charge_date, amount=round(r.amount, 2), kind=r.kind,
            descriptor=r.descriptor, order_number=r.order_number, note=note))
    return charges, main
