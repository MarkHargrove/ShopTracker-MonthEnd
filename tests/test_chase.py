import datetime as dt

import openpyxl
import pytest

from monthend import chase

CSV = """Transaction Date,Post Date,Description,Category,Type,Amount,Memo
08/30/2026,08/31/2026,AMAZON MKTPL*5Q66D9TD2,Shopping,Sale,-22.92,
08/29/2026,08/30/2026,AMAZON MKTPLACE PMTS,Shopping,Return,6.07,
08/11/2026,08/11/2026,Payment Thank You Bill Pa,,Payment,9187.55,
"""


def test_raw_chase_csv(tmp_path):
    p = tmp_path / "Chase5152_Activity.CSV"
    p.write_text(CSV, encoding="utf-8-sig")
    cs = chase.load(p)
    assert [c.amount for c in cs] == [22.92, -6.07, -9187.55]
    assert cs[0].date == dt.date(2026, 8, 30) and cs[0].post_date == dt.date(2026, 8, 31)
    assert cs[0].vendor == "AMAZON" and cs[1].type == "Return"


def test_xlsx_header_offset_and_post_date_only(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["F1"], ws["G1"], ws["H1"], ws["I1"] = "Account", "Post Date", "Transaction - Payee", "Category"
    ws["J1"], ws["K1"], ws["L1"], ws["M1"] = "Type/Check #", "Amount", "Debit/Deposit", "Memo"
    ws.append([None] * 5 + [1, dt.datetime(2026, 11, 22), "AMAZON MKTPL*076JI58L3",
                            "Shopping", "Chase CC", -56.19, "Sale"])
    ws.append([None] * 5 + [1, dt.datetime(2026, 11, 29), "AMAZON MKTPLACE PMTS",
                            "Shopping", "Chase CC", 28.84, "Return"])
    p = tmp_path / "x.xlsx"
    wb.save(p)
    cs = chase.load(p)
    assert [(c.post_date, c.amount, c.type) for c in cs] == [
        (dt.date(2026, 11, 22), 56.19, "Sale"), (dt.date(2026, 11, 29), -28.84, "Return")]
    assert chase.statement_span(cs) == (dt.date(2026, 11, 22), dt.date(2026, 11, 29))


def test_unrecognised_file(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(chase.ChaseFormatError):
        chase.load(p)
