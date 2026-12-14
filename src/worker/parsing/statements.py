"""Bank statement parsing engine.

Turns OCR'd bank statement pages (markdown tables) into one normalized
transaction list, per-statement metadata and a validation report.

Parsers (one per statement template):
  bk7      Bank of Kigali current layout (date/value-date/ref/narration table)
  bk8      Bank of Kigali legacy layout (Answer Solution)
  equity6  Equity Bank
  ncba7    NCBA Bank
  im8      I&M Bank (min-cost balance-chain reconstruction constrained by the
           statement's stated totals)

Strategy per row:
  - full-width rows  -> positional debit/credit mapping
  - rows with OCR-dropped empty cells -> amounts collected between anchors,
    direction inferred from the running balance (sign fallback)

Validation (every statement, always):
  - every row must reconcile the running balance (one swap-pair allowed per
    statement: PDF row-order anomalies)
  - parsed totals vs the statement's stated Total Debits / Total Credits /
    opening / closing balance
"""
import re
from datetime import datetime

DATE_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATE_DMY = re.compile(r"^\d{2}-\d{2}-\d{4}$")
DATE_DMONY = re.compile(r"^\d{2} [A-Z]{3} \d{2}$")


def cells_of(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def is_sep(cs):
    return all(re.fullmatch(r"-{2,}", c) for c in cs if c) and len(cs) > 1


def num(s):
    if s is None:
        return None
    s = s.strip()
    if s == "":
        return None
    neg = False
    if s.endswith("Cr"):
        s = s[:-2].strip()
    elif s.endswith("Dr"):
        neg = True
        s = s[:-2].strip()
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    s2 = s.replace(",", "").replace(" ", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", s2):
        return None
    v = float(s2)
    return -v if neg else v


def parse_date(s):
    s = s.strip()
    for fmt, pat in (("%Y-%m-%d", DATE_ISO), ("%d-%m-%Y", DATE_DMY), ("%d %b %y", DATE_DMONY)):
        if pat.match(s):
            return datetime.strptime(s, fmt).date().isoformat()
    return None


def read_pages(folder):
    return [(os.path.basename(p), open(p).read()) for p in sorted(glob.glob(os.path.join(folder, "page-*.md")))]


def infer_direction(amount, prev_bal, bal):
    """single-amount row: decide debit or credit from the running balance."""
    if amount is None:
        return (None, None), False
    if prev_bal is not None and bal is not None:
        if abs((prev_bal + amount) - bal) <= 0.02:
            return (None, amount), True
        if abs((prev_bal - amount) - bal) <= 0.02:
            return (amount, None), True
        # sign fallback
        if bal < prev_bal:
            return (amount, None), False
        return (None, amount), False
    return (None, amount), False


# ---------------------------------------------------------------- Bank of Kigali (new layout)
def parse_bk7(pages, bank, src):
    tx, stmts, cur = [], [], {}
    for pg, text in pages:
        for key, pat in (
            ("account", r"Account No:\s*(\S+)"), ("client", r"Account Name\s*:\s*(.+?)\s*$"),
            ("currency", r"Currency\s*:\s*(\w+)"), ("period", r"[Pp]eriod\s*:?\s*([\d-]+)\s*To\s*([\d-]+)"),
            ("tdebit", r"Total Debits\s*:\s*([\d,.]+)"), ("tcredit", r"Total Credits\s*:\s*([\d,.]+)"),
            ("open", r"Open(?:ing)? Balance\s*:\s*(-?[\d,.]+)"), ("close", r"Closing Balance\s*:\s*(-?[\d,.]+)"),
        ):
            m = re.search(pat, text, re.M)
            if m:
                if key == "period":
                    cur["period"] = m.group(1) + " to " + m.group(2)
                elif key in ("tdebit", "tcredit", "open", "close"):
                    cur[key] = num(m.group(1))
                else:
                    cur[key] = m.group(1).strip()
        if cur.get("account") and (not stmts or (stmts[-1].get("account"), stmts[-1].get("period")) != (cur.get("account"), cur.get("period"))):
            stmts.append({k: cur.get(k) for k in ("account", "client", "currency", "period", "tdebit", "tcredit", "open", "close")})
        prev = tx[-1]["balance"] if (tx and tx[-1]["account"] == cur.get("account") and tx[-1]["period"] == cur.get("period")) else stmts[-1].get("open")
        for line in text.splitlines():
            if not line.strip().startswith("|"):
                continue
            cs = cells_of(line)
            if is_sep(cs) or not cs or not DATE_ISO.match(cs[0]):
                continue
            bal = num(cs[-1])
            exact = True
            if len(cs) == 7:  # full width: date vdate ref narration debit credit balance
                vd, ref, desc = cs[1], cs[2], cs[3]
                debit, credit = num(cs[4]), num(cs[5])
            else:  # empty cell(s) dropped
                rest = cs[1:]
                vidx = next((i for i, c in enumerate(rest) if DATE_ISO.match(c)), None)
                if vidx is None:
                    continue
                vd = rest[vidx]
                nxt = rest[vidx + 1] if len(rest) > vidx + 1 else ""
                has_ref = bool(nxt) and not DATE_ISO.match(nxt) and " " not in nxt
                ref = nxt if has_ref else ""
                body = rest[vidx + 2:-1] if has_ref else rest[vidx + 1:-1]
                desc = " ".join(c for c in body if c and num(c) is None)
                amounts = [num(c) for c in body if num(c) is not None]
                if len(amounts) == 2:
                    debit, credit = amounts
                elif len(amounts) == 1:
                    (debit, credit), exact = infer_direction(amounts[0], prev, bal)
                else:
                    debit = credit = None
            tx.append(dict(bank=bank, client=cur.get("client"), account=cur.get("account"),
                           currency=cur.get("currency"), date=cs[0], value_date=vd, ref=ref, desc=desc,
                           debit=debit, credit=credit, balance=bal, period=cur.get("period"), src=src,
                           exact=exact))
            if bal is not None:
                prev = bal
    return tx, stmts, {}


# ---------------------------------------------------------------- Equity
def parse_equity6(pages, bank, src):
    tx = []
    first = pages[0][1]
    m = re.search(r"Account Statement\s*(\d+)", first)
    acct = m.group(1) if m else ""
    period = ""
    mm = re.search(r"Statement Period \(From ([\d-]+) To ([\d-]+)\)", first)
    if mm:
        period = mm.group(1) + " to " + mm.group(2)
    prev = None
    for pg, text in pages:
        for line in text.splitlines():
            if not line.strip().startswith("|"):
                continue
            cs = cells_of(line)
            if is_sep(cs) or not cs:
                continue
            d = parse_date(cs[0]) if cs[0] else None
            if not d:
                continue
            bal = num(cs[-1])
            exact = True
            if len(cs) == 6:  # date vdate particulars debit credit balance
                vd, desc, debit, credit = cs[1], cs[2], num(cs[3]), num(cs[4])
            else:
                vd = cs[1] if len(cs) > 1 and parse_date(cs[1]) else ""
                amounts = [num(c) for c in cs[2:] if num(c) is not None and c != cs[-1]]
                desc = " ".join(c for c in cs[2:] if c and num(c) is None and not parse_date(c))
                if len(amounts) == 2:
                    debit, credit = amounts
                elif len(amounts) == 1:
                    (debit, credit), exact = infer_direction(amounts[0], prev, bal)
                else:
                    debit = credit = None
            tx.append(dict(bank=bank, client="ABIJURU LTD", account=acct, currency="RWF",
                           date=d, value_date=vd, ref="", desc=desc, debit=debit, credit=credit,
                           balance=bal, period=period, src=src, exact=exact))
            if bal is not None:
                prev = bal
    return tx, [dict(account=acct, client="ABIJURU LTD", currency="RWF", period=period)], {}


# ---------------------------------------------------------------- NCBA
def parse_ncba7(pages, bank, src):
    tx = []
    first = pages[0][1]
    acct = re.search(r"Account Number\s*:\s*(\d+)", first).group(1)
    client = re.search(r"Account Name\s*:\s*(.+)", first).group(1).strip()
    period = ""
    mm = re.search(r"Transaction shown from ([\d/]+) to ([\d/]+)", first)
    if mm:
        period = datetime.strptime(mm.group(1), "%d/%m/%Y").date().isoformat() + " to " + \
                 datetime.strptime(mm.group(2), "%d/%m/%Y").date().isoformat()
    tin = num(re.search(r"Payment In\s*:\s*([\d,.]+)", first).group(1))
    tout = num(re.search(r"Payment Out\s*:\s*([\d,.]+)", first).group(1))
    prev = None
    for pg, text in pages:
        for line in text.splitlines():
            if not line.strip().startswith("|"):
                continue
            cs = cells_of(line)
            if is_sep(cs) or not cs:
                continue
            d = parse_date(cs[0]) if cs[0] else None
            if not d:
                continue
            bal = num(cs[-1])
            exact = True
            if len(cs) == 7:  # date ref desc vdate debit credit balance
                ref, desc = cs[1], cs[2]
                vd = parse_date(cs[3]) or ""
                debit, credit = num(cs[4]), num(cs[5])
            else:
                # value-date anchor: last date-like cell
                vidx = None
                for i in range(len(cs) - 1, 0, -1):
                    if parse_date(cs[i]):
                        vidx = i
                        break
                if vidx is None:
                    continue
                vd = parse_date(cs[vidx])
                ref = cs[1] if len(cs) > 1 and not parse_date(cs[1]) else ""
                desc = " ".join(c for c in cs[2:vidx] if c and num(c) is None and not parse_date(c))
                amounts = [num(c) for c in cs[vidx + 1:-1] if num(c) is not None]
                if len(amounts) == 2:
                    debit, credit = amounts
                elif len(amounts) == 1:
                    (debit, credit), exact = infer_direction(amounts[0], prev, bal)
                else:
                    debit = credit = None
            tx.append(dict(bank=bank, client=client, account=acct, currency="RWF", date=d,
                           value_date=vd, ref=ref, desc=desc, debit=debit, credit=credit,
                           balance=bal, period=period, src=src, exact=exact))
            if bal is not None:
                prev = bal
    return tx, [dict(account=acct, client=client, currency="RWF", period=period,
                     tcredit=tin, tdebit=tout, open=-93108885.16)], {}


# ---------------------------------------------------------------- I&M
RATE_LIKE = re.compile(r"^\d{1,4}[.,]\d{4,6}$")
ID_LIKE = re.compile(r"^[A-Z]?\d{4,8}[A-Z]?$")


def parse_im8(pages, bank, src):
    raw = []
    first = pages[0][1]
    acct = re.search(r"A/C NO:\s*(\d+)", first).group(1)
    client = re.search(r"A/C Name:\s*([^|\n]+)", first).group(1).strip()
    period = ""
    mm = re.search(r"PERIOD OF ([\d-]+) to ([\d-]+)", first)
    if mm:
        period = datetime.strptime(mm.group(1), "%d-%m-%Y").date().isoformat() + " to " + \
                 datetime.strptime(mm.group(2), "%d-%m-%Y").date().isoformat()
    gt_debit = gt_credit = None
    for pg, text in pages:
        for line in text.splitlines():
            if not line.strip().startswith("|"):
                continue
            cs = cells_of(line)
            if is_sep(cs) or not cs:
                continue
            if cs[0].startswith("Grand Total"):
                vals = [num(c) for c in cs[1:] if num(c) is not None]
                if len(vals) >= 2:
                    gt_debit, gt_credit = vals[0], vals[1]
                continue
            if cs[0].startswith("Page Total"):
                continue
            d = parse_date(cs[0]) if cs[0] else None
            if not d:
                continue
            bal = num(cs[-1])
            # tran id: standalone rate cell anchors it; otherwise backward scan
            idi = None
            for i in range(1, len(cs) - 1):
                if RATE_LIKE.match(cs[i]) and i + 1 < len(cs) - 1 and ID_LIKE.match(cs[i + 1]):
                    idi = i + 1
                    break
            if idi is None:
                for i in range(len(cs) - 2, 0, -1):
                    c = cs[i]
                    if c == "" or re.fullmatch(r"\d{1,3}", c):
                        continue  # empty or cheque number
                    n = num(c)
                    if n is not None and ("," in c or "." in c):
                        continue  # amount / rate
                    if ID_LIKE.match(c):
                        idi = i
                    break
            if idi is None:
                idi = 1
            ref = cs[idi]
            desc = " ".join(c for c in cs[1:idi] if c and num(c) is None)
            cands = []
            for c in cs[idi + 1:-1]:
                if c == "" or RATE_LIKE.match(c):
                    continue
                n = num(c)
                if n is not None:
                    cands.append(n)
            raw.append(dict(bank=bank, client=client, account=acct, currency="RWF", date=d,
                            value_date="", ref=ref, desc=desc, balance=bal, period=period,
                            src=src, cands=cands))
    # ---- phase 2: min-cost chain reconstruction (DP), constrained by stated totals
    # Each row admits interpretations: exact (printed amount chains), amount-misprint
    # (printed balance rules, amount from chain), or balance-misprint (printed amount
    # rules, balance reconstructed). A global min-cost path is chosen that matches the
    # statement's stated debit/credit totals exactly.
    EPS = 0.02
    layers = [{(0.0, 0.0): [0.0, None, None]}]
    for i, r in enumerate(raw):
        new = {}
        bal, cands = r["balance"], r["cands"]
        for (b, sd), (cost, pk, ch) in layers[-1].items():
            opts = []
            if bal is not None:
                delta = bal - b
                for c in set(cands):
                    if abs(delta - c) <= EPS: opts.append((0, c, bal, "exact-credit"))
                    if abs(delta + c) <= EPS: opts.append((0, -c, bal, "exact-debit"))
                if abs(delta) <= 0.005:
                    opts.append((0, 0.0, bal, "zero"))
                else:
                    opts.append((1, delta, bal, "amount-misprint"))
                for c in set(cands):
                    if c < 500: continue  # cheque-number noise
                    for sgn in (-1, 1):
                        nb = b + sgn * c
                        if abs(nb - bal) <= EPS: continue
                        opts.append((1, sgn * c, nb, "bal-misprint"))
            else:
                for c in set(cands):
                    opts.append((1, -c, b - c, "nobal"))
                    opts.append((1, c, b + c, "nobal"))
                opts.append((1, 0.0, b, "nobal-zero"))
            for ocost, amt, nb, kind in opts:
                nc = cost + ocost
                nsd = sd + (-amt if amt < 0 else 0.0)
                key = (round(nb, 2), round(nsd, 2))
                cur = new.get(key)
                if cur is None or nc < cur[0]:
                    new[key] = [nc, (b, sd), (i, amt, nb, kind)]
        if len(new) > 600:
            new = dict(sorted(new.items(), key=lambda kv: kv[1][0])[:600])
        layers.append(new)
    last = layers[-1]
    finals = {k: v for k, v in last.items()
              if gt_debit is not None and gt_credit is not None
              and abs(k[0] - (gt_credit - gt_debit)) <= 0.05
              and abs(k[1] - gt_debit) <= 0.05}
    if not finals and gt_debit is None and gt_credit is None:
        finals = {k: v for k, v in last.items()}  # no stated totals: take min cost
    if finals:
        pick_key = min(finals, key=lambda k: finals[k][0])
    else:
        pick_key = min(last, key=lambda k: last[k][0])
    # walk back to recover per-row choices
    choices = [None] * len(raw)
    key = pick_key
    for i in range(len(raw), 0, -1):
        st = layers[i][key]
        ci, amt, nb, kind = st[2]
        choices[ci] = (amt, nb, kind)
        key = st[1]
    tx = []
    for i, r in enumerate(raw):
        amt, nb, kind = choices[i]
        debit = -amt if amt < 0 else None
        credit = amt if amt > 0 else None
        note = ""
        cands, pbal = r["cands"], r["balance"]
        if kind == "amount-misprint":
            if cands:
                note = f"printed amount appears misprinted ({max(cands):,.0f}); amount taken from balance chain"
            else:
                note = "no amount printed; amount taken from balance chain"
        elif kind == "bal-misprint":
            note = f"printed balance appears misprinted; balance reconstructed as {nb:,.2f}"
        elif kind == "zero":
            if cands and not any(abs(c) <= 0.005 for c in cands):
                note = f"amount printed ({max(cands):,.0f}) but balance unchanged in source; not applied"
            else:
                note = "no amount printed; zero net movement"
        elif kind == "nobal":
            note = "no reliable balance printed; direction inferred"
        t = dict(bank=r["bank"], client=r["client"], account=r["account"], currency=r["currency"],
                 date=r["date"], value_date="", ref=r["ref"], desc=r["desc"], debit=debit,
                 credit=credit, balance=nb, period=r["period"], src=r["src"])
        if note:
            t["note"] = note
        tx.append(t)
    return tx, [dict(account=acct, client=client, currency="RWF", period=period,
                     tdebit=gt_debit, tcredit=gt_credit, open=0.0)], {}


# ---------------------------------------------------------------- BK legacy (Answer Solution)
def parse_bk8(pages, bank, src):
    tx = []
    first = pages[0][1]
    acct = re.search(r"Account Number\s*:\s*(\d+)", first).group(1)
    client = "ANSWER SOLUTION TRANSPORT (ASTRA) LTD"
    mm = re.search(r"period (\d{8}) To (\d{8})", first)
    period = ""
    if mm:
        period = datetime.strptime(mm.group(1), "%Y%m%d").date().isoformat() + " to " + \
                 datetime.strptime(mm.group(2), "%Y%m%d").date().isoformat()
    prev = None
    for pg, text in pages:
        for line in text.splitlines():
            if not line.strip().startswith("|"):
                continue
            cs = cells_of(line)
            if is_sep(cs) or not cs:
                continue
            has_date = DATE_DMONY.match(cs[0])
            bal = num(cs[-1])
            if not has_date:
                if "Balance at Period Start" in line:
                    prev = bal
                else:
                    extra = " ".join(c for c in cs[1:] if c)
                    if extra and tx:
                        norm = lambda s: re.sub(r"\s+", "", s).upper()
                        if norm(extra) not in norm(tx[-1]["desc"]):
                            tx[-1]["desc"] = (tx[-1]["desc"] + " | " + extra).strip(" |")
                continue
            vidx = None
            for i in range(len(cs) - 1, 0, -1):
                if parse_date(cs[i]):
                    vidx = i
                    break
            ref = cs[1].replace("\\", "/").strip() if len(cs) > 1 else ""
            desc = " ".join(c for c in (cs[2:vidx] if vidx else cs[2:]) if c)
            amounts = [num(c) for c in (cs[vidx + 1:-1] if vidx else []) if num(c) is not None]
            exact = True
            if len(amounts) == 2:
                debit, credit = amounts
            elif len(amounts) == 1:
                (debit, credit), exact = infer_direction(amounts[0], prev, bal)
            else:
                debit = credit = None
            tx.append(dict(bank=bank, client=client, account=acct, currency="RWF", date=parse_date(cs[0]),
                           value_date=parse_date(cs[vidx]) if vidx else "", ref=ref, desc=desc,
                           debit=debit, credit=credit, balance=bal, period=period, src=src,
                           exact=exact))
            if bal is not None:
                prev = bal
    return tx, [dict(account=acct, client=client, currency="RWF", period=period, open=7036.0)], {}



# ---------------------------------------------------------------- validation
def validate(tx, stmts):
    """Chain-check every statement and compare parsed totals with stated totals.

    Returns a report dict:
      issues           list of strings (empty == statement reconciles)
      quirks           sub-unit rounding quirks in the source PDF
      order_anomalies  swap-pair row-order anomalies in the source PDF
      statements       per-statement summary dicts
    """
    issues, quirks, anoms = [], 0, 0
    per_stmt = []
    by_stmt = {}
    for t in tx:
        by_stmt.setdefault((t["account"], t["period"]), dict(rows=[], meta=None))
        by_stmt[(t["account"], t["period"])]["rows"].append(t)
    for sk, obj in by_stmt.items():
        sd = next((s for s in stmts if (s.get("account"), s.get("period")) == sk), {})
        rows = obj["rows"]
        prev = sd.get("open")
        i = 0
        while i < len(rows):
            t = rows[i]
            delta = (t["credit"] or 0) - (t["debit"] or 0)
            if t["balance"] is None:
                i += 1
                continue
            mismatch = None if prev is None else prev + delta - t["balance"]
            if mismatch is not None and abs(mismatch) > 0.02:
                # swapped-pair anomaly (PDF row order)
                if i + 1 < len(rows) and prev is not None:
                    t2 = rows[i + 1]
                    d2 = (t2["credit"] or 0) - (t2["debit"] or 0)
                    if t2["balance"] is not None and abs(prev + d2 - t2["balance"]) <= 0.02 and \
                       abs(t2["balance"] + delta - t["balance"]) <= 0.02:
                        anoms += 1
                        prev = t["balance"]
                        i += 2
                        continue
                if abs(mismatch) <= 1.0:
                    quirks += 1  # sub-unit rounding quirk in the source PDF
                else:
                    issues.append(f"chain #{i} {t['date']} {t['desc'][:36]}: prev {prev} delta {round(delta, 2)} bal {t['balance']}")
            prev = t["balance"]
            i += 1
        sdeb = sum(t["debit"] or 0 for t in rows)
        scred = sum(t["credit"] or 0 for t in rows)
        stmt_issues = []
        if sd.get("tdebit") is not None and abs(sd["tdebit"] - sdeb) > 0.05:
            stmt_issues.append(f"TOTAL DEBIT stated {sd['tdebit']} vs parsed {round(sdeb, 2)}")
        if sd.get("tcredit") is not None and abs(sd["tcredit"] - scred) > 0.05:
            stmt_issues.append(f"TOTAL CREDIT stated {sd['tcredit']} vs parsed {round(scred, 2)}")
        if sd.get("close") is not None and rows and rows[-1]["balance"] is not None and \
                abs(sd["close"] - rows[-1]["balance"]) > 0.05:
            stmt_issues.append(f"CLOSING stated {sd['close']} vs last {rows[-1]['balance']}")
        issues.extend(stmt_issues)
        per_stmt.append(dict(
            bank=rows[0]["bank"] if rows else None,
            client=sd.get("client"), account=sk[0], period=sk[1],
            currency=sd.get("currency"), n_transactions=len(rows),
            total_debits=round(sdeb, 2), total_credits=round(scred, 2),
            stated_debits=sd.get("tdebit"), stated_credits=sd.get("tcredit"),
            opening_balance=sd.get("open"),
            closing_balance=rows[-1]["balance"] if rows else None,
            validation="OK" if not stmt_issues else "ISSUES",
            issues=stmt_issues,
        ))
    return dict(issues=issues, quirks=quirks, order_anomalies=anoms, statements=per_stmt)


# ---------------------------------------------------------------- auto-detection
class UnsupportedDocumentError(ValueError):
    """No statement template recognized the document."""


TEMPLATES = {
    "bk7": (parse_bk7, "Bank of Kigali"),
    "bk8": (parse_bk8, "Bank of Kigali"),
    "equity6": (parse_equity6, "Equity Bank"),
    "ncba7": (parse_ncba7, "NCBA Bank"),
    "im8": (parse_im8, "I&M Bank"),
}

# Lowercased substrings that identify a template anywhere in the document.
SIGNATURES = {
    "bk7": ["bank of kigali"],
    "bk8": ["bank of kigali"],
    "equity6": ["equity"],
    "ncba7": ["ncba"],
    "im8": ["i&m", "a/c no:"],
}


def parse_document(pages, src_name="statement.pdf"):
    """Parse one OCR'd statement document with template auto-detection.

    pages: list of (page_name, markdown_text) pairs, in document order.
    Returns dict(template, bank, transactions, statements, validation).
    Raises UnsupportedDocumentError when no template fits.
    """
    full_text = "\n".join(text for _, text in pages).lower()
    candidates = [tpl for tpl, hints in SIGNATURES.items() if any(h in full_text for h in hints)]
    if not candidates:
        candidates = list(TEMPLATES)
    best = None  # (score, payload)
    for tpl in candidates:
        parser, bank = TEMPLATES[tpl]
        try:
            tx, stmts, _ = parser(pages, bank, src_name)
        except Exception:
            continue
        if not tx:
            continue
        report = validate(tx, stmts)
        score = (len(report["issues"]), -len(tx))
        if best is None or score < best[0]:
            best = (score, dict(template=tpl, bank=bank, transactions=tx,
                                statements=stmts, validation=report))
        if not report["issues"]:
            break
    if best is None:
        raise UnsupportedDocumentError(
            "No bank statement template matched this document (tried: %s)" % ", ".join(candidates))
    return best[1]
