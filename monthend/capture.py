"""Amazon capture sessions: keep the screenshots, parse, stitch, commit.

Files live under <data>/<YYYY-MM>/amazon/<account>/piece-NN.<ext>, each with its
parsed JSON beside it. Screenshots are kept for provenance. The Chase CSV for the
same month goes in <data>/<YYYY-MM>/chase/.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import config
from .amazon_parse import MEDIA_TYPES, parse_screenshot
from .stitch import StitchResult, stitch, to_charges

SOURCE = "amazon"
_PIECE_RE = re.compile(r"^piece-(\d+)\.\w+$")


def _slug(account: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", account.lower()).strip("-")
    if not s:
        raise ValueError("account name is empty")
    return s


def capture_dir(period: str, account: str, root: Optional[Path] = None) -> Path:
    return month_dir(period, root) / "amazon" / _slug(account)


def month_dir(period: str, root: Optional[Path] = None) -> Path:
    """<data>/<YYYY-MM>: everything imported for one statement month."""
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        raise ValueError(f"period must be YYYY-MM, got {period!r}")
    return (root or config.data_dir()) / period


def pieces(folder: Path) -> list[Path]:
    """Screenshots in capture order."""
    if not folder.exists():
        return []
    found = [(int(m.group(1)), p) for p in folder.iterdir()
             if (m := _PIECE_RE.match(p.name)) and p.suffix.lower() in MEDIA_TYPES]
    return [p for _, p in sorted(found)]


def save_piece(folder: Path, data: bytes, suffix: str) -> Path:
    suffix = suffix.lower()
    if suffix not in MEDIA_TYPES:
        raise ValueError(f"unsupported image type: {suffix}")
    folder.mkdir(parents=True, exist_ok=True)
    existing = pieces(folder)
    n = int(_PIECE_RE.match(existing[-1].name).group(1)) + 1 if existing else 1
    path = folder / f"piece-{n:02d}{suffix}"
    path.write_bytes(data)
    return path


def _period_tuple(period: str) -> tuple[int, int]:
    y, m = period.split("-")
    return int(y), int(m)


def parse_and_stitch(folder: Path, period: str, client=None) -> StitchResult:
    parsed = [parse_screenshot(p, period=_period_tuple(period), client=client)
              for p in pieces(folder)]
    return stitch(parsed)


@dataclass
class CommitOutcome:
    batch_id: Optional[int] = None
    conflicts: list = field(default_factory=list)   # overlapping batches, when not replacing
    replaced: list = field(default_factory=list)    # batch ids deleted

    @property
    def committed(self) -> bool:
        return self.batch_id is not None


def commit(result: StitchResult, account: str, period: str, piece_count: int,
           replace: bool = False, note: Optional[str] = None) -> CommitOutcome:
    """Store the stitched rows as one charge batch.

    An existing batch for the same account whose span overlaps would double-count.
    Without replace=True nothing is written and the overlaps are returned for the
    user to decide. With it, the new batch is inserted first and the old ones deleted
    after, so a failed insert never leaves the account with no capture at all.
    """
    from .shoptracker import database
    charges, method = to_charges(result)
    if not charges:
        raise ValueError("nothing to commit: no usable rows")
    lo, hi = result.covered
    overlaps = database.find_overlapping_batches(SOURCE, account, lo, hi)
    if overlaps and not replace:
        return CommitOutcome(conflicts=overlaps)
    parts = [f"capture for {period}"]
    if note:
        parts.append(note)
    for t in result.tie_points:
        if not t.ok:
            parts.append(f"tie-point after piece {t.after_piece} failed: {t.detail}")
    batch_id = database.insert_charge_batch(
        SOURCE, account, method, charges, piece_count=piece_count,
        tie_points_ok=result.tie_points_ok, note="; ".join(parts))
    for b in overlaps:
        database.delete_charge_batch(b["id"])
    return CommitOutcome(batch_id=batch_id, replaced=[b["id"] for b in overlaps])


def remove_last_piece(folder: Path) -> Optional[Path]:
    """Undo the most recent paste: the image and its parsed JSON."""
    existing = pieces(folder)
    if not existing:
        return None
    last = existing[-1]
    last.with_suffix(".json").unlink(missing_ok=True)
    last.unlink()
    return last
