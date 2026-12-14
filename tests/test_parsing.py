"""Engine tests: synthetic statement fixtures (no real client data).

The deep regression (2,408 transactions across 6 real statements, all chain and
stated-totals checks green) runs against the real documents out of band.
"""
import io

from openpyxl import load_workbook

from worker.parsing import UnsupportedDocumentError, parse_document
from worker.parsing.workbook import build_workbook_bytes

# ---------------------------------------------------------------- BK current layout
BK_PAGE = """
BANK OF KIGALI - ACCOUNT STATEMENT

Account No: 100012345678
Account Name : TEST CLIENT LTD
Currency : RWF
Period : 2025-01-01 To 2025-01-31
Opening Balance : 100,000
Total Debits : 1,500
Total Credits : 2,000
Closing Balance : 100,500

| 2025-01-02 | 2025-01-02 | TX001 | TRANSFER OUT | 1,000 | | 99,000 |
| --- | --- | --- | --- | --- | --- | --- |
| 2025-01-03 | 2025-01-03 | TX002 | INCOMING TRANSFER | | 2,000 | 101,000 |
| 2025-01-05 | 2025-01-05 | TX003 | WITHDRAWAL | 500 | | 100,500 |
"""


def test_bk_layout_parses_and_validates():
    doc = parse_document([("page-001", BK_PAGE)], src_name="bk-fixture.pdf")
    assert doc["template"] == "bk7"
    assert doc["bank"] == "Bank of Kigali"
    assert len(doc["transactions"]) == 3
    assert doc["validation"]["issues"] == []
    stmt = doc["validation"]["statements"][0]
    assert stmt["n_transactions"] == 3
    assert stmt["total_debits"] == 1500
    assert stmt["total_credits"] == 2000
    assert stmt["closing_balance"] == 100500
    t0 = doc["transactions"][0]
    assert t0["debit"] == 1000 and t0["credit"] is None
    assert t0["client"] == "TEST CLIENT LTD"
    assert t0["account"] == "100012345678"
    assert t0["currency"] == "RWF"


# ---------------------------------------------------------------- I&M layout
IM_PAGE = """
I&M BANK (RWANDA) LTD - CUSTOMER STATEMENT

A/C NO: 20026935001
A/C Name: TEST CLIENT LTD
PERIOD OF 21-03-2021 to 23-03-2021

|  21-03-2021 | OPENING DEPOSIT | 1.0000 | S123456 |  |  | 150,000 | 150,000Cr  |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  22-03-2021 | LEDGER FEE | 1.0000 | S123457 |  | 5,000 |  | 143,500Cr  |
|  23-03-2021 | ANOTHER FEE | 1.0000 | S123458 |  | 2,000 |  | 143,000Cr  |
|  Grand Total: |   |   |   | 7,000 | 150,000 | 143,000Cr  |
"""


def test_im_layout_reconstructs_misprinted_balance():
    """The 143,500Cr balance is a misprint (true balance 145,000): the engine must
    keep the printed amount (5,000) and reconstruct the balance from the chain,
    which the stated Grand Total confirms."""
    doc = parse_document([("page-001", IM_PAGE)], src_name="im-fixture.pdf")
    assert doc["template"] == "im8"
    assert doc["bank"] == "I&M Bank"
    assert doc["validation"]["issues"] == []
    rows = doc["transactions"]
    assert len(rows) == 3
    assert rows[0]["credit"] == 150000
    assert rows[1]["debit"] == 5000 and rows[1]["balance"] == 145000
    assert "printed balance appears misprinted" in rows[1]["note"]
    assert rows[2]["debit"] == 2000 and rows[2]["balance"] == 143000
    stmt = doc["validation"]["statements"][0]
    assert stmt["total_debits"] == 7000 and stmt["total_credits"] == 150000


# ---------------------------------------------------------------- unsupported input
def test_unsupported_document_raises():
    try:
        parse_document([("page-001", "# A random research paper\n\nsome text")],
                       src_name="paper.pdf")
        raised = False
    except UnsupportedDocumentError:
        raised = True
    assert raised


# ---------------------------------------------------------------- workbook
def test_workbook_builds():
    doc = parse_document([("page-001", BK_PAGE)], src_name="bk-fixture.pdf")
    xlsx = build_workbook_bytes(doc["transactions"], doc["statements"])
    assert xlsx[:2] == b"PK"
    wb = load_workbook(io.BytesIO(xlsx))
    assert wb.sheetnames == ["All Transactions", "Summary"]
    ws = wb["All Transactions"]
    assert ws.cell(row=3, column=2).value == "Bank"
    assert ws.cell(row=4, column=10).value == 1000  # first debit
    assert ws.cell(row=7, column=2).value == "TOTAL"  # totals row
    ws2 = wb["Summary"]
    assert ws2.cell(row=4, column=7).value.startswith("=COUNTIFS")  # live formula
