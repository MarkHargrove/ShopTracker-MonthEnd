from datetime import date

from monthend import reconcile as rc
from monthend.shoptracker import database  # noqa: F401  (sys.path)
from cc_matcher.matcher import Charge


def chase_line(post, amount, desc="AMAZON MKTPL*X", type_="Sale"):
    c = Charge(date=post, amount=amount, descriptor=desc, issuer_category="Shopping",
               type_=type_, source="t")
    c.post_date = post
    return c


def w(i, d, amount, order, account="A", kind=None):
    return rc.WalletRow(i, account, d, amount, kind or ("charge" if amount > 0 else "refund"),
                        order, "AMZN Mktp US")


def purchase(order, ordered, total, vendor="Amazon"):
    return {"id": hash(order), "vendor": vendor, "transaction_date": ordered, "total": total,
            "order_number": order, "entered_by": "x", "cats": "?", "notes": None}


D = date


def test_same_amount_two_accounts_link_by_date_then_order():
    chase = [chase_line(D(2026, 11, 20), 154.61), chase_line(D(2026, 11, 26), 154.61)]
    wallet = [w(1, D(2026, 11, 25), 154.61, "111-M", "Mark"),
              w(2, D(2026, 11, 20), 154.61, "114-J", "Jen")]
    purchases = [purchase("111-M", "2026-11-23", 154.61)]          # Jen's never posted
    r = rc.reconcile("2026-11", chase, wallet, purchases, {"111-M", "114-J"})
    assert [c.wallet.id for c in sorted(chase, key=lambda c: c.post_date)] == [2, 1]
    assert [(i.order_number, i.account) for i in r.items["not_posted"]] == [("114-J", "Jen")]
    assert r.accounted == 154.61 and r.attention == 154.61


def test_buckets_add_back_to_chase_total():
    chase = [chase_line(D(2026, 11, 1), 247.26),                   # charged Oct 31
             chase_line(D(2026, 11, 28), 40.20), chase_line(D(2026, 11, 29), -39.89, type_="Return"),
             chase_line(D(2026, 11, 11), -87.25, "Amazon.com", "Return"),
             chase_line(D(2026, 11, 12), 15.42, "AMAZON PRIME*T9"),
             chase_line(D(2026, 11, 5), 50.00),
             chase_line(D(2026, 11, 8), 99.99, "KING SOOPERS")]    # not Amazon
    wallet = [w(1, D(2026, 11, 28), 40.20, "111-R"), w(2, D(2026, 11, 29), -39.89, "111-R"),
              w(3, D(2026, 11, 10), -87.25, None), w(4, D(2026, 11, 12), 15.42, "D01-1"),
              w(5, D(2026, 11, 4), 50.00, "111-OCT"), w(6, D(2026, 11, 30), 23.95, "111-LATE")]
    purchases = [purchase("111-OCT", "2026-10-30", 50.00), purchase("111-NEW", "2026-11-29", 19.99),
                 purchase("111-LATE", "2026-11-28", 23.95)]
    r = rc.reconcile("2026-11", chase, wallet, purchases, {"111-R", "111-OCT", "D01-1", "111-LATE"})
    assert r.chase_net == round(247.26 + 40.20 - 39.89 - 87.25 + 15.42 + 50.00, 2)
    assert round(r.accounted + r.set_aside + r.attention, 2) == r.chase_net
    kinds = {k: [(i.order_number, i.amount) for i in v] for k, v in r.items.items()}
    assert kinds["no_wallet_row"] == [(None, 247.26)]
    assert "previous month" in r.items["no_wallet_row"][0].detail
    assert kinds["return_residue"] == [("111-R", 0.31)]
    assert kinds["account_credit"] == [(None, -87.25)]
    assert kinds["digital"] == [("D01-1", 15.42)]
    assert kinds["carried_in"] == [("111-OCT", 50.00)]
    assert kinds["posts_next_month"] == [("111-LATE", 23.95)]
    assert kinds["not_charged_yet"] == [("111-NEW", 19.99)]
    assert "not_posted" not in kinds


def test_split_shipment_and_handled_marks():
    chase = [chase_line(D(2026, 11, 6), 30.00), chase_line(D(2026, 11, 9), 12.00)]
    wallet = [w(1, D(2026, 11, 5), 30.00, "111-S"), w(2, D(2026, 11, 8), 12.00, "111-S")]
    r = rc.reconcile("2026-11", chase, wallet, [], {"111-S"})
    [item] = r.items["not_posted"]
    assert item.amount == 42.00 and "2 charge" in item.detail
    r2 = rc.reconcile("2026-11", chase, wallet, [], {"111-S"}, handled={item.key: {"note": "x"}})
    assert r2.open_items("not_posted") == [] and r2.attention_open == 0 and r2.attention == 42.0


def test_handled_table_roundtrip(db):
    from monthend import handled
    handled.mark("not_posted|111-S|42.00|2026-11-05", "not_posted", "posted now")
    assert handled.all_marks()["not_posted|111-S|42.00|2026-11-05"]["note"] == "posted now"
    handled.unmark("not_posted|111-S|42.00|2026-11-05")
    assert handled.all_marks() == {}


def test_no_wallet_row_falls_back_to_amount_match():
    # Charged Oct 31, posted Nov 1, no wallet row; the order was posted late in ShopTracker.
    chase = [chase_line(D(2026, 11, 1), 247.26), chase_line(D(2026, 11, 1), 31.99),
             chase_line(D(2026, 11, 6), 50.00)]
    wallet = [w(1, D(2026, 11, 5), 50.00, "111-W")]
    purchases = [purchase("111-LATE", "2026-10-28", 247.26),
                 purchase("111-W", "2026-11-03", 50.00),
                 purchase("111-DUP", "2026-10-20", 50.00)]       # same amount, unclaimed
    r = rc.reconcile("2026-11", chase, wallet, purchases, {"111-W"})
    assert [(i.order_number, i.amount) for i in r.items["amount_match"]] == [("111-LATE", 247.26)]
    assert [i.amount for i in r.items["no_wallet_row"]] == [31.99]
    assert r.accounted == 297.26 and r.attention == 31.99
    assert round(r.accounted + r.set_aside + r.attention, 2) == r.chase_net
