"""Read a Chase card export, .xlsx or .csv, into cc_matcher Charge objects.

Chase's own column names have varied between exports, so columns are found by name
(any of several spellings) and the header row is found wherever it sits on the sheet.
Rows come back in cc_matcher's convention: money out POSITIVE.

The uploaded file itself is kept under <data>/<YYYY-MM>/chase/.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from . import shoptracker  # noqa: F401  (puts ShopTracker on sys.path)
from cc_matcher.matcher import Charge

COLUMNS = {
    "transaction_date": ("transaction date", "trans date", "date"),
    "post_date": ("post date", "posting date", "posted date"),
    "description": ("description", "transaction - payee", "payee", "merchant"),
    "category": ("category",),
    "type": ("type", "debit/deposit", "transaction type"),
    "amount": ("amount",),
    "memo": ("memo",),
}
REQUIRED = ("description", "amount")


class ChaseFormatError(Exception):
    pass


def _norm(v) -> str:
    return " ".join(str(v or "").strip().lower().split())


def _find_columns(header: list) -> Optional[dict]:
    names = [_norm(h) for h in header]
    found = {}
    for key, spellings in COLUMNS.items():
        for s in spellings:
            if s in names:
                found[key] = names.index(s)
                break
    if all(k in found for k in REQUIRED) and ("transaction_date" in found or "post_date" in found):
        return found
    return None


def _to_date(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ChaseFormatError(f"unreadable date {s!r}")


def _to_amount(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = re.sub(r"[^\d.]", "", s)
    if not s:
        raise ChaseFormatError(f"unreadable amount {v!r}")
    return -float(s) if neg else float(s)


def _rows_from_table(table: list[list], source: str) -> list[Charge]:
    for i, row in enumerate(table[:20]):
        cols = _find_columns(row)
        if cols:
            break
    else:
        raise ChaseFormatError("couldn't find the header row (looked for Description/"
                               "Payee, Amount and a date column)")

    def cell(row, key):
        j = cols.get(key)
        return row[j] if j is not None and j < len(row) else None

    out = []
    for row in table[i + 1:]:
        if all(v in (None, "") for v in row):
            continue
        desc = str(cell(row, "description") or "").strip()
        if not desc:
            continue
        post = _to_date(cell(row, "post_date"))
        txn = _to_date(cell(row, "transaction_date")) or post
        c = Charge(date=txn, amount=-_to_amount(cell(row, "amount")), descriptor=desc,
                   issuer_category=str(cell(row, "category") or "").strip(),
                   type_=str(cell(row, "type") or "").strip(), source=source)
        c.post_date = post or txn
        out.append(c)
    if not out:
        raise ChaseFormatError("the file has a header but no transactions")
    return out


def load(path: Path) -> list[Charge]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        text = path.read_bytes().decode("utf-8-sig")
        table = [r for r in csv.reader(io.StringIO(text))]
    elif suffix in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        table = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        raise ChaseFormatError(f"expected .xlsx or .csv, got {suffix or 'no extension'}")
    return _rows_from_table(table, source=path.stem)


def statement_span(charges: list[Charge]) -> tuple[date, date]:
    dates = [c.post_date for c in charges]
    return min(dates), max(dates)
