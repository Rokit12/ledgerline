"""Synthetic bank statements and budget for the Ledgerline household.

The household shares last month's statement at each session; it goes into the
knowledge base, and the budget agent reads actual spending from it. Essentials
match what the household says; lifestyle spending runs over budget at first
(dining and holiday shopping) and comes back down after the planner flags it.
Synthetic data; for demonstration only.
"""
from __future__ import annotations

import random
import re

BUDGET = {"essentials": 4300, "dining": 450, "shopping": 600, "subscriptions": 120, "travel & other": 930}
LIFESTYLE = ("dining", "shopping", "subscriptions", "travel & other")

# statement month shared at each session -> actual spend by category
STATEMENTS = {
    1: ("2026-12", {"dining": 780, "shopping": 820, "subscriptions": 140, "travel & other": 900}),
    2: ("2027-01", {"dining": 690, "shopping": 520, "subscriptions": 140, "travel & other": 880}),
    3: ("2027-03", {"dining": 520, "shopping": 610, "subscriptions": 165, "travel & other": 860}),
    4: ("2027-06", {"dining": 470, "shopping": 590, "subscriptions": 120, "travel & other": 910}),
}
ESSENTIALS = {"rent": 2450, "groceries": 900, "utilities": 260, "insurance": 690}
PAYEES = {"dining": ["Luca Trattoria", "Night Owl Ramen", "DoorDash", "Corner Bistro", "Blue Bottle"],
          "shopping": ["Target", "Amazon", "REI", "IKEA", "Uniqlo"],
          "subscriptions": ["Netflix", "Spotify Family", "iCloud+", "NYT", "Peloton App"],
          "travel & other": ["Delta Air Lines", "Shell", "Lyft", "City Gym", "Pharmacy"]}
TOTALS_RE = re.compile(r"Totals (\d{4}-\d{2}): income \$([\d,]+); essentials \$([\d,]+); lifestyle \$([\d,]+) \((.*?)\)\.")


def budget_doc() -> str:
    life = sum(v for k, v in BUDGET.items() if k in LIFESTYLE)
    return ("# Household budget 2027 (synthetic, for demonstration only)\n\n## Monthly targets\n"
            f"Essentials ${BUDGET['essentials']:,} (rent $2,450; groceries $900; utilities $260; insurance $690). "
            f"Lifestyle ${life:,}: " + ", ".join(f"{k} ${BUDGET[k]:,}" for k in LIFESTYLE) + ".\n\n"
            "## How we use it\nCompare each month's statement with these targets; anything over budget is discussed at the next planning session.\n")


def _split(total: int, parts: int, r: random.Random) -> list[int]:
    cuts = sorted(r.sample(range(1, total), parts - 1))
    return [b - a for a, b in zip([0] + cuts, cuts + [total])]


def statement_rows(n: int) -> list[tuple[str, str, str, int]]:
    """(date, description, category, amount) for the statement shared at session n."""
    month, life = STATEMENTS[n]
    r = random.Random(f"stmt-{month}")
    income = 9400
    rows = [(f"{month}-01", "Payroll Sam (Northwind)", "income", 5100), (f"{month}-01", "Payroll Ingrid (Fabrikam)", "income", 4300),
            (f"{month}-01", "Rent, Elm St apartment", "essentials", -ESSENTIALS["rent"])]
    for k in ("groceries", "utilities", "insurance"):
        for i, amt in enumerate(_split(ESSENTIALS[k], 3 if k == "groceries" else 1, r)):
            rows.append((f"{month}-{5 + 8 * i:02d}", k.title(), "essentials", -amt))
    for cat, total in life.items():
        k = 4 if cat in ("dining", "shopping") else 2
        for i, amt in enumerate(_split(total, k, r)):
            rows.append((f"{month}-{3 + 6 * i:02d}", PAYEES[cat][i % len(PAYEES[cat])], cat, -amt))
    rows += [(f"{month}-15", "Car loan payment", "debt", -410), (f"{month}-18", "Student loan payment", "debt", -290),
             (f"{month}-20", "Credit card payment", "debt", -300), (f"{month}-28", "Transfer to savings", "savings", -600)]
    rows.sort()
    return rows


def statement_doc(n: int) -> tuple[str, str]:
    month, life = STATEMENTS[n]
    income = 9400
    rows = statement_rows(n)
    lt = sum(life.values())
    text = (f"# Bank statement {month} · Sam & Ingrid joint account (synthetic)\n\n"
            f"Totals {month}: income ${income:,}; essentials ${sum(ESSENTIALS.values()):,}; lifestyle ${lt:,} ("
            + ", ".join(f"{k} ${v:,}" for k, v in life.items()) + ").\n\n## Transactions\n| date | description | category | amount |\n|---|---|---|---:|\n"
            + "\n".join(f"| {d} | {desc} | {c} | {a:,} |" for d, desc, c, a in rows) + "\n")
    return f"statement_{month}.md", text


def parse_totals(text: str) -> dict | None:
    m = TOTALS_RE.search(text)
    if not m:
        return None
    cats = {k.strip(): int(v.replace(",", "")) for k, v in re.findall(r"([a-z& ]+) \$([\d,]+)", m.group(5))}
    return {"month": m.group(1), "income": int(m.group(2).replace(",", "")), "essentials": int(m.group(3).replace(",", "")),
            "lifestyle": int(m.group(4).replace(",", "")), "categories": cats}


def parse_budget(text: str) -> dict:
    return {k: int(v.replace(",", "")) for k, v in re.findall(r"(dining|shopping|subscriptions|travel & other) \$([\d,]+)", text)}


LEDGER_SCHEMA = "CREATE TABLE IF NOT EXISTS tx(month TEXT, date TEXT, description TEXT, category TEXT, amount INTEGER)"


def ledger_totals(db, month: str) -> dict | None:
    """The same totals as a statement header, computed with SQL over the ledger."""
    rows = db.query("SELECT category, SUM(amount) AS total FROM tx WHERE month=? GROUP BY category", (month,))
    if not rows:
        return None
    t = {r["category"]: int(r["total"]) for r in rows}
    cats = {k: -t.get(k, 0) for k in LIFESTYLE}
    return {"month": month, "income": t.get("income", 0), "essentials": -t.get("essentials", 0),
            "lifestyle": sum(cats.values()), "categories": cats, "childcare": -t.get("childcare", 0)}


# -- OFX: the format banks export statements in -------------------------------------------------
def statement_ofx(n: int) -> str:
    """The session's statement as an OFX 1.0.2 bank file (what 'Download transactions' gives you)."""
    month, _ = STATEMENTS[n]
    rows = statement_rows(n)
    tx = []
    for i, (d, desc, _cat, amt) in enumerate(rows):
        kind = "CREDIT" if amt > 0 else "DEBIT"
        tx.append(f"<STMTTRN><TRNTYPE>{kind}<DTPOSTED>{d.replace('-', '')}120000<TRNAMT>{amt:.2f}"
                  f"<FITID>{month.replace('-', '')}{i:03d}<NAME>{desc[:32]}</STMTTRN>")
    last = max(r[0] for r in rows).replace("-", "")
    return ("OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:USASCII\nCHARSET:1252\nCOMPRESSION:NONE\n"
            "OLDFILEUID:NONE\nNEWFILEUID:NONE\n\n<OFX><SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS>"
            f"<DTSERVER>{last}120000<LANGUAGE>ENG</SONRS></SIGNONMSGSRSV1><BANKMSGSRSV1><STMTTRNRS><TRNUID>1"
            "<STATUS><CODE>0<SEVERITY>INFO</STATUS><STMTRS><CURDEF>USD<BANKACCTFROM><BANKID>000000000<ACCTID>JOINT-0001"
            f"<ACCTTYPE>CHECKING</BANKACCTFROM><BANKTRANLIST><DTSTART>{month.replace('-', '')}01<DTEND>{last}"
            + "".join(tx) + f"</BANKTRANLIST><LEDGERBAL><BALAMT>0.00<DTASOF>{last}</LEDGERBAL></STMTRS></STMTTRNRS>"
            "</BANKMSGSRSV1></OFX>\n")


# payee rules: how the intake agent categorises a bank transaction it has never seen labelled
PAYEE_RULES = [(r"^payroll", "income"), (r"^(rent|groceries|utilities|insurance)", "essentials"),
               (r"loan payment|credit card payment", "debt"), (r"transfer to savings", "savings")] + [
    (re.escape(p.lower()), cat) for cat, ps in PAYEES.items() for p in ps]


def categorise(payee: str) -> str:
    p = payee.lower()
    return next((cat for pat, cat in PAYEE_RULES if re.search(pat, p)), "uncategorised")


def parse_ofx(text: str) -> list[tuple[str, str, str, int]]:
    """(date, payee, category, amount) from an OFX file, parsed with ofxparse and categorised by payee."""
    import io
    import warnings
    from ofxparse import OfxParser
    with warnings.catch_warnings():  # ofxparse uses BeautifulSoup's deprecated findAll
        warnings.simplefilter("ignore", DeprecationWarning)
        ofx = OfxParser.parse(io.BytesIO(text.encode()))
    out = []
    for t in ofx.account.statement.transactions:
        out.append((t.date.strftime("%Y-%m-%d"), t.payee, categorise(t.payee), int(round(float(t.amount)))))
    return sorted(out)
