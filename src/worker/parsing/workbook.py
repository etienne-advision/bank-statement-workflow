"""Build the combined transactions workbook (XLSX) from parsed transactions.

Two sheets, in openpyxl only:
  All Transactions  one Excel table with every transaction from every statement
  Summary           live per-statement control totals (SUMIFS/COUNTIFS over the
                    table) with a validation column against the stated totals
"""
import io

from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableColumn, TableStyleInfo

ARIAL = "Arial"
C_DARK = "303030"
C_SUB = "626262"
C_XSHEET = "2E7D6B"
F_BODY = Font(name=ARIAL, size=11, color=C_DARK)
F_HDR = Font(name=ARIAL, size=11, bold=True, color="FFFFFF")
F_TITLE = Font(name=ARIAL, size=20, color=C_DARK)
F_SUB = Font(name=ARIAL, size=11, color=C_SUB)
F_BOLD = Font(name=ARIAL, size=11, bold=True, color=C_DARK)
F_NOTE = Font(name=ARIAL, size=10, color=C_SUB)
F_X = Font(name=ARIAL, size=11, color=C_XSHEET)
FILL_HDR = PatternFill("solid", fgColor=C_DARK)
THICK_ORANGE = Border(bottom=Side(style="thick", color="FA500F"))
AL_R = Alignment(horizontal="right")
AL_L = Alignment(horizontal="left")
AL_WRAP = Alignment(horizontal="left", wrap_text=True)
NF_AMT = "#,##0.00"
NF_BAL = "#,##0.00;[Red]-#,##0.00"
NF_DATE = "yyyy-mm-dd"


def _pdate(s):
    if not s:
        return None
    for f in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, f).date()
        except Exception:
            pass
    return None


def build_workbook_bytes(tx, stmts):
    """tx: list of transaction dicts (parser output); stmts: statement metadata dicts."""
    wb = Workbook()

    # ============================================================ All Transactions
    ws = wb.active
    ws.title = "All Transactions"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2

    headers = ["Bank", "Client", "Account Number", "Currency", "Date", "Value Date",
               "Reference", "Description", "Debit", "Credit", "Balance",
               "Statement Period", "Source File", "Data Note"]
    widths = [16, 48, 20, 10, 13, 13, 31, 60, 17, 17, 18, 27, 52, 60]
    for j, (h, w) in enumerate(zip(headers, widths), start=2):
        ws.column_dimensions[get_column_letter(j)].width = w
    ncols = len(headers)
    last_col = get_column_letter(1 + ncols)

    ws.row_dimensions[1].height = 28
    c = ws.cell(row=1, column=2, value="All Transactions — Bank Statement Extraction")
    c.font = F_TITLE
    ws.merge_cells(start_row=1, start_column=2, end_row=1, end_column=1 + ncols)
    n_banks = len({t["bank"] for t in tx})
    n_clients = len({t["client"] for t in tx})
    c = ws.cell(row=2, column=2,
                value=f"{len(tx):,} transactions from {len(stmts)} bank statements · "
                      f"{n_banks} banks · {n_clients} clients · "
                      "validated against each statement's running balance and stated totals")
    c.font = F_SUB
    ws.merge_cells(start_row=2, start_column=2, end_row=2, end_column=1 + ncols)
    for j in range(2, 2 + ncols):
        ws.cell(row=2, column=j).border = THICK_ORANGE

    hdr_row = 3
    for j, h in enumerate(headers, start=2):
        c = ws.cell(row=hdr_row, column=j, value=h)
        c.font = F_HDR
        c.fill = FILL_HDR
        c.alignment = AL_R if h in ("Debit", "Credit", "Balance", "Date", "Value Date") else AL_L

    r = 4
    for t in tx:
        vals = [t["bank"], t["client"], t["account"], t["currency"],
                _pdate(t["date"]), _pdate(t["value_date"]), t["ref"], t["desc"],
                t["debit"], t["credit"], t["balance"], t["period"],
                t["src"], t.get("note", "")]
        for j, v in enumerate(vals, start=2):
            if isinstance(v, str) and v.startswith("="):
                v = "'" + v
            c = ws.cell(row=r, column=j, value=v)
            c.font = F_BODY
            h = headers[j - 2]
            if h in ("Debit", "Credit"):
                c.number_format = NF_AMT
                c.alignment = AL_R
            elif h == "Balance":
                c.number_format = NF_BAL
                c.alignment = AL_R
            elif h in ("Date", "Value Date"):
                c.number_format = NF_DATE
                c.alignment = AL_R
            elif h in ("Description", "Data Note"):
                c.alignment = AL_WRAP
            else:
                c.alignment = AL_L
        r += 1
    last_data = r - 1
    tot_row = last_data + 1

    tc = ws.cell(row=tot_row, column=2, value="TOTAL")
    tc.font = F_BOLD
    for col in (10, 11):
        c = ws.cell(row=tot_row, column=col,
                    value=f"=SUBTOTAL(109,Transactions[{headers[col - 2]}])")
        c.font = F_BOLD
        c.number_format = NF_AMT
        c.alignment = AL_R

    table = Table(displayName="Transactions", ref=f"B{hdr_row}:{last_col}{tot_row}")
    table.totalsRowCount = 1
    table.tableColumns = [
        TableColumn(id=i, name=h,
                    **({"totalsRowFunction": "sum"} if h in ("Debit", "Credit") else {}))
        for i, h in enumerate(headers, start=1)
    ]
    table.tableStyleInfo = TableStyleInfo(name=None, showRowStripes=False)
    ws.add_table(table)
    ws.freeze_panes = f"A{hdr_row + 1}"

    # ============================================================ Summary
    ws2 = wb.create_sheet("Summary")
    ws2.sheet_view.showGridLines = False
    ws2.column_dimensions["A"].width = 2
    s_headers = ["Bank", "Client", "Account Number", "Currency", "Statement Period",
                 "Transactions", "Total Debits", "Total Credits", "Opening Balance",
                 "Closing Balance", "Stated Debits", "Stated Credits", "Validation", "Source File"]
    s_widths = [16, 48, 20, 10, 27, 14, 18, 18, 18, 18, 18, 18, 34, 64]
    for j, (h, w) in enumerate(zip(s_headers, s_widths), start=2):
        ws2.column_dimensions[get_column_letter(j)].width = w
    sncols = len(s_headers)

    ws2.row_dimensions[1].height = 28
    c = ws2.cell(row=1, column=2, value="Summary by Statement")
    c.font = F_TITLE
    ws2.merge_cells(start_row=1, start_column=2, end_row=1, end_column=1 + sncols)
    c = ws2.cell(row=2, column=2,
                 value="Live control totals per statement, computed from the All Transactions "
                       "table, compared with the totals stated in each PDF")
    c.font = F_SUB
    ws2.merge_cells(start_row=2, start_column=2, end_row=2, end_column=1 + sncols)
    for j in range(2, 2 + sncols):
        ws2.cell(row=2, column=j).border = THICK_ORANGE

    for j, h in enumerate(s_headers, start=2):
        c = ws2.cell(row=3, column=j, value=h)
        c.font = F_HDR
        c.fill = FILL_HDR
        c.alignment = AL_R if ("Balance" in h or "Debit" in h or "Credit" in h or h == "Transactions") else AL_L

    last_bal, stmt_src, stmt_bank = {}, {}, {}
    for t in tx:
        last_bal[(t["account"], t["period"])] = t["balance"]
        stmt_src.setdefault((t["account"], t["period"]), t["src"])
        stmt_bank.setdefault((t["account"], t["period"]), t["bank"])

    numh = {"Transactions", "Total Debits", "Total Credits", "Opening Balance",
            "Closing Balance", "Stated Debits", "Stated Credits"}
    row = 4
    for s in stmts:
        acct, period = s["account"], s["period"]
        g = f"=COUNTIFS(Transactions[Account Number],$D{row},Transactions[Statement Period],$F{row})"
        h = f"=SUMIFS(Transactions[Debit],Transactions[Account Number],$D{row},Transactions[Statement Period],$F{row})"
        i_ = f"=SUMIFS(Transactions[Credit],Transactions[Account Number],$D{row},Transactions[Statement Period],$F{row})"
        stated_d, stated_c = s.get("tdebit"), s.get("tcredit")
        if s.get("open") is not None:
            j_open = s["open"]
            k_close = f"=J{row}+I{row}-H{row}"
        else:
            j_open = f"=K{row}-I{row}+H{row}"
            k_close = last_bal[(acct, period)]
        if stated_d is None and stated_c is None:
            n_val = '="n/a — no stated totals in PDF"'
        else:
            n_val = (f'=IF(AND(ABS(H{row}-{stated_d})<=0.05,ABS(I{row}-{stated_c})<=0.05),'
                     f'"OK","MISMATCH")')
        vals = [stmt_bank.get((acct, period)), s.get("client"), acct, s.get("currency"), period,
                g, h, i_, j_open, k_close, stated_d, stated_c, n_val,
                stmt_src.get((acct, period))]
        for j, v in enumerate(vals, start=2):
            c = ws2.cell(row=row, column=j, value=v)
            hname = s_headers[j - 2]
            if hname in numh:
                c.number_format = NF_BAL
                c.alignment = AL_R
                if isinstance(v, str) and v.startswith("=") and "[" in v:
                    c.font = F_X
                else:
                    c.font = F_BODY
            else:
                c.font = F_BODY
                c.alignment = AL_L
        row += 1
    last_s = row - 1
    tot_s = row
    c = ws2.cell(row=tot_s, column=2, value=f"TOTAL — {len(stmts)} statements")
    c.font = F_BOLD
    for col, f in ((7, f"=SUM(G4:G{last_s})"), (8, f"=SUM(H4:H{last_s})"), (9, f"=SUM(I4:I{last_s})")):
        c = ws2.cell(row=tot_s, column=col, value=f)
        c.font = F_BOLD
        c.number_format = NF_AMT
        c.alignment = AL_R
    ws2.freeze_panes = "A4"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
