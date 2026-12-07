"""Clear one month's MonthEnd work so the workflow can be run again from scratch.

Touches only what this app created:
  - Amazon charge batches whose note says "capture for <month>" (written by this app);
    batches loaded any other way are left alone
  - handled marks dated in the month (or the wallet look-back days before it)
  - the month's folder of screenshots, parsed JSON and Chase uploads, which is
    MOVED aside to <data>/<month>.reset-<timestamp>, not deleted
Never touches ShopTracker purchases or line items.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import capture
from .reconcile import POST_LAG_DAYS, month_bounds


@dataclass
class Plan:
    period: str
    batches: list = field(default_factory=list)
    marks: list = field(default_factory=list)
    folder: Optional[Path] = None


def plan(period: str) -> Plan:
    from .shoptracker import database
    from . import handled
    lo, hi = month_bounds(period)
    p = Plan(period)
    p.batches = [b for b in database.get_charge_batches(capture.SOURCE)
                 if (b["note"] or "").startswith(f"capture for {period}")]
    mark_lo = lo - timedelta(days=POST_LAG_DAYS + 10)
    p.marks = [m for m in handled.all_marks().values()
               if mark_lo.isoformat() <= m["key"].rsplit("|", 1)[-1] <= hi.isoformat()]
    folder = capture.month_dir(period)
    p.folder = folder if folder.exists() else None
    return p


def execute(p: Plan) -> Optional[Path]:
    from .shoptracker import database
    from . import handled
    for b in p.batches:
        database.delete_charge_batch(b["id"])
    for m in p.marks:
        handled.unmark(m["key"])
    if p.folder:
        dest = p.folder.with_name(f"{p.folder.name}.reset-{datetime.now():%Y%m%d-%H%M%S}")
        p.folder.rename(dest)
        return dest
    return None
