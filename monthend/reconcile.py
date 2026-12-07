"""Tie one month's Chase statement to the Amazon wallet captures and to ShopTracker.

Two links, each exact where it can be:

1. Chase line -> wallet row: same amount to the cent, wallet date on or up to a few
   days before the Chase post date. They are the same card charge.
2. Wallet row -> ShopTracker purchase: by order number. No amounts involved, so two
   orders of the same amount on different accounts can't be confused.

Everything on the statement then lands in exactly one bucket, so the buckets add back
to Chase's Amazon total:
  - accounted for (order is in ShopTracker)
  - set aside (digital orders, account-level credits, return-fee residue)
  - needs attention (order not in ShopTracker; Chase line with no wallet row)

Plus two timing lists that aren't on this statement at all: wallet charges that will
post next month, and ShopTracker orders from this month that haven't been charged yet.

The core, reconcile(), is pure; load_inputs() does the database reads.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from .stitch import classify

POST_LAG_DAYS = 5          # wallet date to Chase post date, observed 0-1, allow slack
RESIDUE_MAX = 1.00         # a returned order netting under this is a kept fee, not a gap
LOOKBACK_DAYS = 120        # how far back an order can be placed and still charge now


@dataclass
class WalletRow:
    id: int
    account: str
    charge_date: date
    amount: float          # money out positive
    kind: str
    order_number: Optional[str]
    descriptor: Optional[str]


@dataclass
class Item:
    """One line on the exceptions screen."""
    kind: str
    date: date
    amount: float
    order_number: Optional[str] = None
    account: Optional[str] = None
    description: str = ""
    detail: str = ""
    handled: Optional[dict] = None

    @property
    def key(self) -> str:
        """Identity for a handled mark. Not a row id: rows are replaced on re-import."""
        return f"{self.kind}|{self.order_number or ''}|{self.amount:.2f}|{self.date.isoformat()}"


TITLES = {
    "not_posted": ("Not in ShopTracker",
                   "Charged on the card, but nobody posted the order to ShopTracker."),
    "no_wallet_row": ("On Chase, not in either Amazon capture",
                      "Usually an order charged just before the month started, or a "
                      "missing screenshot."),
    "posts_next_month": ("Charged late in the month, on next month's statement",
                         "Timing only. These will match next month."),
    "not_charged_yet": ("In ShopTracker this month, not charged yet",
                        "Usually timing: ordered late in the month and charged next month. "
                        "Not on this statement, so not part of the needs-attention total."),
    "amount_match": ("On Chase with no Amazon capture, matched to ShopTracker by amount",
                     "No wallet row, so no order number; matched on amount and date instead. "
                     "Check these if anything looks odd."),
    "carried_in": ("Ordered in an earlier month, charged this month",
                   "Timing only. Shown so the ShopTracker monthly total makes sense."),
    "digital": ("Digital orders", "No order to attach to, probably Kindle books, set aside."),
    "account_credit": ("Account-level credits", "No order to attach to; set aside."),
    "return_residue": ("Returns that kept a small fee",
                       "Refunded except a non-refundable delivery fee; set aside."),
    "refunded_unposted": ("Returned in full, never in ShopTracker",
                          "Charge and refund cancel out; set aside."),
}
ATTENTION = ("not_posted", "no_wallet_row", "not_charged_yet")
SET_ASIDE = ("digital", "account_credit", "return_residue", "refunded_unposted")
TIMING = ("amount_match", "posts_next_month", "carried_in")


@dataclass
class Report:
    period: str
    chase_lines: list                        # Amazon lines on the statement, each with .wallet
    items: dict = field(default_factory=lambda: defaultdict(list))
    chase_net: float = 0.0
    accounted: float = 0.0                   # wallet net for orders found in ShopTracker
    shoptracker_recorded: float = 0.0        # what ShopTracker recorded for those orders
    set_aside: float = 0.0
    attention: float = 0.0
    wallet_accounts: list = field(default_factory=list)

    @property
    def attention_open(self) -> float:
        """Needs-attention total less what has been marked handled."""
        return round(sum(i.amount for k in ATTENTION if k != "not_charged_yet"
                         for i in self.open_items(k)), 2)

    def open_total(self, kind: str) -> float:
        return round(sum(i.amount for i in self.open_items(kind)), 2)

    def open_items(self, kind: str) -> list[Item]:
        return [i for i in self.items.get(kind, []) if not i.handled]

    def handled_items(self, kind: str) -> list[Item]:
        return [i for i in self.items.get(kind, []) if i.handled]


def is_amazon(c) -> bool:
    """Chase lines billed by Amazon. Prime and Kindle bill under their own descriptors
    but appear in the wallet as digital (D01-) orders, so they belong here too."""
    d = (c.descriptor or "").upper()
    return c.vendor in ("AMAZON", "AMAZON PRIME") or d.startswith("KINDLE")


def month_bounds(period: str) -> tuple[date, date]:
    y, m = (int(x) for x in period.split("-"))
    lo = date(y, m, 1)
    hi = (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)
    return lo, hi


def _norm_order(o) -> Optional[str]:
    o = (o or "").strip().lstrip("#").upper()
    return o or None


def link_chase_to_wallet(chase_lines, wallet: list[WalletRow]) -> None:
    """Sets .wallet on each Chase line that has a wallet twin. Greedy by post date,
    nearest wallet date first; a wallet row is used once."""
    used = set()
    for c in sorted(chase_lines, key=lambda c: (c.post_date, -abs(c.amount))):
        c.wallet = None
        best = None
        for w in wallet:
            if w.id in used or abs(w.amount - c.amount) > 0.005:
                continue
            gap = (c.post_date - w.charge_date).days
            if 0 <= gap <= POST_LAG_DAYS and (best is None or gap < best[0]):
                best = (gap, w)
        if best:
            c.wallet = best[1]
            used.add(best[1].id)


def reconcile(period: str, chase_charges, wallet: list[WalletRow], purchases: list,
              charged_orders_ever: set, handled: Optional[dict] = None) -> Report:
    from cc_matcher.matcher import canon, match as amount_match
    handled = handled or {}
    lo, hi = month_bounds(period)

    chase_lines = [c for c in chase_charges if is_amazon(c)]
    link_chase_to_wallet(chase_lines, wallet)
    rep = Report(period=period, chase_lines=chase_lines,
                 chase_net=round(sum(c.amount for c in chase_lines), 2),
                 wallet_accounts=sorted({w.account for w in wallet}))

    by_order = {}
    for p in purchases:
        o = _norm_order(p.get("order_number"))
        if o:
            by_order.setdefault(o, p)
    wallet_by_order = defaultdict(list)
    for w in wallet:
        wallet_by_order[_norm_order(w.order_number)].append(w)

    def add(item: Item):
        item.handled = handled.get(item.key)
        rep.items[item.kind].append(item)

    # Wallet rows that are on this statement, grouped by order.
    on_statement = defaultdict(list)
    no_wallet = []
    for c in chase_lines:
        if c.wallet is None:
            no_wallet.append(c)
        else:
            on_statement[_norm_order(c.wallet.order_number)].append(c.wallet)

    # Chase lines with no wallet row have no order number, so fall back to ShopTracker's
    # existing amount matcher -- but only against purchases the order-number pass didn't
    # claim. This is what picks up an order posted late, dated in an earlier month.
    claimed = {by_order[o]["id"] for o in on_statement if o in by_order}
    pool = [p for p in purchases if canon(p["vendor"]) == "AMAZON" and p["id"] not in claimed]
    sales = [c for c in no_wallet if c.amount > 0]
    for c in sales:
        c.match, c.ties = None, []
    amount_match(sales, pool)
    for c in no_wallet:
        p = getattr(c, "match", None)
        if p:
            claimed.add(p["id"])
            rep.accounted += c.amount
            rep.shoptracker_recorded += float(p["total"] or 0)
            add(Item("amount_match", c.post_date, c.amount, _norm_order(p.get("order_number")),
                     p.get("entered_by"), c.descriptor,
                     detail=f"ShopTracker order of {p['transaction_date']}"
                            + (f"; {c.note}" if c.note else "")))
        else:
            add(Item("no_wallet_row", c.post_date, c.amount, description=c.descriptor,
                     detail=_no_wallet_hint(c, lo)))
            rep.attention += c.amount

    for order, rows in on_statement.items():
        net = round(sum(w.amount for w in rows), 2)
        first = min(rows, key=lambda w: w.charge_date)
        desc = first.descriptor or ""
        cls = classify(order)
        if order is None:
            for w in rows:      # each credit is its own thing
                add(Item("account_credit", w.charge_date, w.amount, None, w.account,
                         w.descriptor or ""))
            rep.set_aside += net
        elif cls == "digital":
            add(Item("digital", first.charge_date, net, order, first.account, desc))
            rep.set_aside += net
        elif order in by_order:
            p = by_order[order]
            rep.accounted += net
            rep.shoptracker_recorded += float(p["total"] or 0)
            ordered = date.fromisoformat(p["transaction_date"])
            if ordered < lo:
                add(Item("carried_in", first.charge_date, net, order, first.account, desc,
                         detail=f"ordered {ordered}"))
        else:
            # Judge returns on the whole order, not just this statement's part of it.
            all_rows = wallet_by_order.get(order, rows)
            whole = round(sum(w.amount for w in all_rows), 2)
            has_refund = any(w.kind == "refund" for w in all_rows)
            if has_refund and 0 < whole <= RESIDUE_MAX:
                add(Item("return_residue", first.charge_date, net, order, first.account, desc,
                         detail=f"order nets ${whole:.2f} after refund"))
                rep.set_aside += net
            elif has_refund and whole <= 0:
                add(Item("refunded_unposted", first.charge_date, net, order, first.account,
                         desc))
                rep.set_aside += net
            else:
                charges = [w for w in rows if w.kind == "charge"]
                add(Item("not_posted", first.charge_date, net, order, first.account, desc,
                         detail=f"{len(charges)} charge(s)" if len(rows) > 1 else ""))
                rep.attention += net

    # Wallet rows in the month that aren't on this statement.
    linked = {c.wallet.id for c in chase_lines if c.wallet}
    for w in wallet:
        if w.id in linked or not (lo <= w.charge_date <= hi):
            continue
        add(Item("posts_next_month", w.charge_date, w.amount, _norm_order(w.order_number),
                 w.account, w.descriptor or "",
                 detail="" if w.charge_date >= hi - timedelta(days=POST_LAG_DAYS)
                 else "not near month end: check the Chase file covers the whole month"))

    # ShopTracker Amazon orders placed this month with no charge anywhere yet.
    for p in purchases:
        if canon(p["vendor"]) != "AMAZON":
            continue
        ordered = date.fromisoformat(p["transaction_date"])
        if not (lo <= ordered <= hi):
            continue
        o = _norm_order(p.get("order_number"))
        if (o and o in charged_orders_ever) or p["id"] in claimed:
            continue
        if not o and any(abs(c.amount - float(p["total"])) < 0.005 for c in chase_lines):
            continue        # no order number, but an exact amount is on the statement
        add(Item("not_charged_yet", ordered, float(p["total"]), o,
                 p.get("entered_by"), p.get("cats") or "",
                 detail="" if o else "no order number in ShopTracker"))

    for k in ("accounted", "shoptracker_recorded", "set_aside", "attention"):
        setattr(rep, k, round(getattr(rep, k), 2))
    for items in rep.items.values():
        items.sort(key=lambda i: (i.date, i.amount))
    return rep


def _no_wallet_hint(c, month_start: date) -> str:
    if c.post_date <= month_start + timedelta(days=3):
        return ("posted at the start of the month: probably charged on the last days of "
                "the previous month. Include those days in the Amazon screenshots.")
    if c.type.lower() == "return":
        return "a refund with no matching wallet row"
    return "check that every screenshot for both accounts was captured"


# --- database reads ------------------------------------------------------------

def load_inputs(period: str):
    """Wallet rows, ShopTracker purchases and the all-time set of charged orders."""
    from .shoptracker import database
    from cc_matcher.matcher import load_purchases
    lo, hi = month_bounds(period)
    w_lo = lo - timedelta(days=POST_LAG_DAYS + 10)
    wallet = [WalletRow(id=r["id"], account=r["account"], charge_date=r["charge_date"],
                        amount=float(r["amount"]), kind=r["kind"],
                        order_number=r["order_number"], descriptor=r["descriptor"])
              for r in database.get_charges(w_lo.isoformat(), hi.isoformat())
              if r["source"] == "amazon"]
    # Whole-order view for return residue: pull every row of the orders we saw.
    orders = {_norm_order(w.order_number) for w in wallet} - {None}
    seen = {w.id for w in wallet}
    charged_ever = set()
    with database.get_connection() as conn:
        cur = database._cursor(conn)
        if orders:
            cur.execute("""SELECT c.*, b.account FROM charges c
                           JOIN charge_batches b ON b.id = c.batch_id
                           WHERE b.source = 'amazon' AND upper(c.order_number) = ANY(%s)""",
                        (list(orders),))
            for r in cur.fetchall():
                if r["id"] not in seen:
                    wallet.append(WalletRow(r["id"], r["account"], r["charge_date"],
                                            float(r["amount"]), r["kind"], r["order_number"],
                                            r["descriptor"]))
        cur.execute("""SELECT DISTINCT upper(c.order_number) AS o FROM charges c
                       JOIN charge_batches b ON b.id = c.batch_id
                       WHERE b.source = 'amazon' AND c.order_number IS NOT NULL""")
        charged_ever = {r["o"] for r in cur.fetchall()}
    purchases = load_purchases((lo - timedelta(days=LOOKBACK_DAYS)).isoformat(), hi.isoformat())
    return wallet, purchases, charged_ever
