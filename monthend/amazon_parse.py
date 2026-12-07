"""Parse one Amazon "Your Payments > Transactions" screenshot into rows.

Layout checked against real November 2026 captures: one row per transaction, each
carrying its own date ("Nov 30, 2026 · AMZN Mktp US"), card, order number, signed
amount and a Charged/Refunded status.

Plain module: no web framework, no Qt. The model transcribes what is on screen and
this code does every interpretation (dates, signs, kinds) deterministically, so a
mapping fix never needs a re-parse.

Parsing costs an API call and isn't deterministic, so the result is cached as JSON
next to the image (piece-01.png -> piece-01.json), keyed by the image's SHA-256.
A cached result is reused unless the image changed or force=True.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from . import config

PROMPT = """\
This is a screenshot of Amazon's "Your Payments > Transactions" page. Transcribe \
every transaction row visible on it, top to bottom, exactly as displayed. Do not \
interpret, total, or correct anything.

Each row normally shows, on its first line, a date and a merchant separated by a dot \
(for example "Nov 30, 2026 · AMZN Mktp US"); then the card (for example \
"United Quest •••• 5152"); then "Order #..." or a note such as "Sales tax credit". \
On the right is the amount with its sign (for example "-$23.95" or "+$6.07") and a \
status word such as "Charged" or "Refunded". Rows under a heading like "In progress" \
belong to section "in_progress"; all others are "completed".

For each row give:
- section: "in_progress" or "completed"
- date_text: the row's date, copied verbatim (from a date heading above it if the row \
itself has none), or null if no date is visible for it
- payment_method: the card line, verbatim, or null
- amount_text: the amount verbatim including its sign and currency symbol
- order_number: the order number without the "Order #" prefix, or null if the row \
has none (account-level credits have none)
- merchant: the merchant text after the date, verbatim, or null
- label: any other text on the row, such as "Sales tax credit", but not the status \
word "Charged" or "Refunded"; null if none
- partially_visible: true if the row is cut off by the top or bottom edge of the \
screenshot so that any of its lines can't be read, else false

If a field is unreadable, use null rather than guessing."""

ROW_SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "section": {"type": "string", "enum": ["in_progress", "completed"]},
                    "date_text": {"type": ["string", "null"]},
                    "payment_method": {"type": ["string", "null"]},
                    "amount_text": {"type": ["string", "null"]},
                    "order_number": {"type": ["string", "null"]},
                    "merchant": {"type": ["string", "null"]},
                    "label": {"type": ["string", "null"]},
                    "partially_visible": {"type": "boolean"},
                },
                "required": ["section", "date_text", "payment_method", "amount_text",
                             "order_number", "merchant", "label", "partially_visible"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["rows"],
    "additionalProperties": False,
}

MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif"}


class ParseError(Exception):
    pass


@dataclass
class Row:
    """One transaction as read from a screenshot, after interpretation.

    amount follows database.Charge: money out POSITIVE, so a refund is negative.
    Amazon displays charges with a minus sign; the sign is flipped here, once.
    """
    position: int                     # 0-based, top to bottom within its piece
    section: str                      # 'completed' | 'in_progress'
    charge_date: Optional[str]        # ISO, None if no heading was visible
    amount: Optional[float]
    kind: Optional[str]               # 'charge' | 'refund'
    order_number: Optional[str]
    descriptor: Optional[str]         # merchant, plus label when there is one
    payment_method: Optional[str]
    partially_visible: bool
    problems: list[str]               # why this row can't be trusted as-is

    @property
    def usable(self) -> bool:
        return not self.problems

    def key(self) -> tuple:
        """Identity for the positional tie-point check -- never for dedup by value."""
        return (self.charge_date, self.amount, self.order_number)

    def to_dict(self) -> dict:
        return asdict(self)


# --- the API call --------------------------------------------------------------

def _image_block(path: Path) -> dict:
    media = MEDIA_TYPES.get(path.suffix.lower())
    if media is None:
        raise ParseError(f"unsupported image type: {path.suffix}")
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}


def transcribe(path: Path, client=None, model: Optional[str] = None) -> list[dict]:
    """Ask the model for the raw rows on one screenshot. One API call."""
    import anthropic
    client = client or anthropic.Anthropic()
    model = model or config.parse_model()
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"format": {"type": "json_schema", "schema": ROW_SCHEMA}},
        messages=[{"role": "user", "content": [_image_block(path),
                                               {"type": "text", "text": PROMPT}]}],
    )
    if response.stop_reason == "refusal":
        raise ParseError(f"model declined to read {path.name}")
    if response.stop_reason == "max_tokens":
        raise ParseError(f"response for {path.name} was cut off")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise ParseError(f"no text in response for {path.name}")
    try:
        return json.loads(text)["rows"]
    except (json.JSONDecodeError, KeyError) as e:
        raise ParseError(f"unreadable response for {path.name}: {e}") from e


# --- cache ---------------------------------------------------------------------

def cache_path(image: Path) -> Path:
    return image.with_suffix(".json")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def transcribe_cached(image: Path, client=None, force: bool = False) -> list[dict]:
    """Raw rows for an image, from the JSON cache when it matches the image."""
    image = Path(image)
    digest = _sha256(image)
    cp = cache_path(image)
    if cp.exists() and not force:
        try:
            cached = json.loads(cp.read_text(encoding="utf-8"))
            if cached.get("image_sha256") == digest:
                return cached["rows"]
        except (json.JSONDecodeError, KeyError):
            pass                      # corrupt cache: fall through and re-parse
    model = config.parse_model()
    rows = transcribe(image, client=client, model=model)
    cp.write_text(json.dumps({
        "image": image.name,
        "image_sha256": digest,
        "model": model,
        "parsed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": rows,
    }, indent=2), encoding="utf-8")
    return rows


# --- interpretation ------------------------------------------------------------

_AMOUNT_RE = re.compile(r"^\s*([+-])?\s*\$?\s*([\d,]+\.\d{2})\s*$")
_DATE_FORMATS_WITH_YEAR = ("%b %d, %Y", "%B %d, %Y", "%A, %B %d, %Y")
_DATE_FORMATS_NO_YEAR = ("%B %d", "%b %d", "%A, %B %d")


def parse_amount(text: Optional[str]) -> Optional[float]:
    """Displayed amount to money-out-positive. "-$23.45" -> 23.45, "+$5.00" -> -5.00.

    An unsigned amount is ambiguous (charge or credit?) and returns None.
    """
    if not text:
        return None
    m = _AMOUNT_RE.match(text)
    if not m or not m.group(1):
        return None
    value = float(m.group(2).replace(",", ""))
    return value if m.group(1) == "-" else -value


def parse_date(text: Optional[str], period: Optional[tuple[int, int]] = None) -> Optional[str]:
    """Date heading to ISO. A heading with no year takes it from `period` (year, month):
    the year that puts the date nearest the capture month. Never today's year by default
    -- ShopTracker learned that the hard way with receipts."""
    if not text:
        return None
    text = text.strip()
    for fmt in _DATE_FORMATS_WITH_YEAR:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    if period is None:
        return None
    year, month = period
    for fmt in _DATE_FORMATS_NO_YEAR:
        try:
            d = datetime.strptime(f"{text} 2000", f"{fmt} %Y").date()   # 2000: leap-safe
        except ValueError:
            continue
        anchor = date(year, month, 15)
        options = []
        for y in (year - 1, year, year + 1):
            try:
                options.append(d.replace(year=y))
            except ValueError:            # Feb 29 in a non-leap year
                pass
        return min(options, key=lambda c: abs((c - anchor).days)).isoformat()
    return None


def interpret(raw_rows: list[dict], period: Optional[tuple[int, int]] = None) -> list[Row]:
    out = []
    for i, r in enumerate(raw_rows):
        problems = []
        amount = parse_amount(r.get("amount_text"))
        if amount is None:
            problems.append(f"amount unreadable: {r.get('amount_text')!r}")
        elif amount == 0:
            problems.append("zero amount")
        charge_date = parse_date(r.get("date_text"), period)
        if charge_date is None and r.get("section") == "completed":
            problems.append(f"date unreadable: {r.get('date_text')!r}")
        if r.get("section") == "in_progress":
            problems.append("in progress, not yet charged")
        if r.get("partially_visible"):
            problems.append("cut off at the screenshot edge")
        order = (r.get("order_number") or "").strip().lstrip("#") or None
        merchant, label = r.get("merchant"), r.get("label")
        descriptor = " - ".join(x for x in (merchant, label) if x) or None
        out.append(Row(
            position=i,
            section=r.get("section") or "completed",
            charge_date=charge_date,
            amount=amount,
            kind=None if not amount else ("charge" if amount > 0 else "refund"),
            order_number=order,
            descriptor=descriptor,
            payment_method=r.get("payment_method"),
            partially_visible=bool(r.get("partially_visible")),
            problems=problems,
        ))
    return out


def parse_screenshot(image: Path, period: Optional[tuple[int, int]] = None,
                     client=None, force: bool = False) -> list[Row]:
    """Rows on one screenshot, top to bottom. Calls the API only on a cache miss."""
    return interpret(transcribe_cached(Path(image), client=client, force=force), period)
