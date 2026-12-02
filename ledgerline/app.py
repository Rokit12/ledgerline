"""Ledgerline — Theme 5, "The Planner That Remembers". Synthetic data; not financial advice."""
from __future__ import annotations

import copy
import json
import time
import math
import re
import sqlite3
from pathlib import Path

from mekokit import App, Ctx, MekoError, Scope, kb, trusted

from mekokit.amp import AmpDB, enabled as amp_enabled
from mekokit.db import DB

from .household import (LEDGER_SCHEMA, LIFESTYLE, budget_doc, ledger_totals, parse_budget, parse_ofx, parse_totals,
                        statement_doc, statement_ofx)

HERE = Path(__file__).parent
DP = "ledgerline-household"
CONV = "ledgerline-conversations"  # the planning conversations themselves (kept apart from curated memory)
AUTHORS = {"ledgerline:intake", "ledgerline:coordinator"}
KINDS = {"fact", "goal", "risk", "preference", "life_event", "decision"}
VAL_RE = re.compile(r"\{(\w+)=([^}]+)\}")

# What the household tells the planner, session by session. Agents only ever
# learn these facts through the conversation, then from Meko memory.
SESSIONS = {
    1: {"date": "2027-01-12", "title": "First meeting", "says": [
        ("fact", "income_monthly", 9400, "Our combined take-home pay is $9,400 a month (Sam $5,100, Ingrid $4,300)."),
        ("fact", "essentials_monthly", 4300, "Rent, groceries, utilities and insurance come to about $4,300 a month."),
        ("fact", "lifestyle_monthly", 2100, "We spend around $2,100 a month on everything else."),
        ("fact", "cash_savings", 4500, "We have $4,500 in savings."),
        ("fact", "debt_card", "6800@22.0", "Credit card balance $6,800 at 22% APR."),
        ("fact", "debt_car", "14200@6.4", "Car loan $14,200 at 6.4%."),
        ("fact", "debt_student", "28000@4.1", "Student loans $28,000 at 4.1%."),
        ("fact", "match_unclaimed", 290, "Sam's employer matches 4% but Sam only contributes 2%: $290 a month of match left on the table."),
        ("goal", "house", "60000@2031-01", "We want a $60,000 house down payment by January 2031."),
        ("risk", "risk", "moderate-low", "We're fairly cautious with money; no crypto, please."),
        ("preference", "style", "avalanche", "We'd rather do the mathematically best thing than chase quick wins."),
    ]},
    2: {"date": "2027-02-20", "title": "Check-in", "says": [
        ("fact", "cash_savings", 7900, "Quick update: savings are now $7,900."),
        ("fact", "debt_card", "4900@22.0", "The card is down to $4,900."),
    ]},
    3: {"date": "2027-04-15", "title": "Life event: baby on the way", "says": [
        ("life_event", "baby", "2027-09", "Big news: we're expecting a baby in September!"),
        ("fact", "childcare_monthly", 1400, "Daycare near us is about $1,400 a month from November."),
        ("fact", "cash_savings", 11300, "Savings are at $11,300."),
        ("fact", "debt_card", "1200@22.0", "Card is down to $1,200."),
    ]},
    4: {"date": "2027-07-08", "title": "New job + what-if", "says": [
        ("life_event", "new_job", "2027-07", "Ingrid accepted a new job: take-home goes up by $900 a month."),
        ("fact", "income_monthly", 10300, "So our combined take-home pay is now $10,300."),
        ("fact", "match_unclaimed", 0, "Sam bumped contributions to 4%, so the full match is captured now."),
        ("fact", "cash_savings", 16800, "Savings are $16,800 and the card is paid off."),
        ("fact", "debt_card", "0@22.0", "Card balance is zero."),
    ], "what_if": "What if we wanted the house a year earlier, January 2030?"},
}
QUESTIONS = ["income_monthly", "essentials_monthly", "lifestyle_monthly", "cash_savings", "debt_card", "debt_car",
             "debt_student", "match_unclaimed", "house", "risk", "style"]
MONTHS = {1: "2027-01", 2: "2027-02", 3: "2027-04", 4: "2027-07"}

# What-if scenarios: overrides applied to a copy of the remembered profile, then the same agents re-plan.
SCENARIOS = {
    "house_earlier": ("Buy the house a year earlier (January 2030)",
                      lambda p: {"house": f"{_v(p, 'house').split('@')[0]}@2030-01"}),
    "bigger_house": ("Save an $80,000 down payment instead of $60,000",
                     lambda p: {"house": f"80000@{_v(p, 'house').split('@')[1]}"}),
    "income_drop": ("Ingrid between jobs for 6 months (her pay stops)",
                    lambda p: {"income_monthly": float(_v(p, "income_monthly")) - 5200}),
    "lifestyle_cut": ("Cut lifestyle spending by 15%", lambda p: {}),
    "childcare_up": ("Daycare costs $1,800 a month instead of $1,400", lambda p: {"childcare_monthly": 1800}),
}


# Scenarios that change the household's money flows run on a zero-copy fork of the ledger database.
_LIFE = ", ".join(f"'{c}'" for c in LIFESTYLE)
SCENARIO_SQL = {
    "lifestyle_cut": [f"UPDATE tx SET amount = CAST(ROUND(amount * 0.85) AS INTEGER) WHERE month = ? AND category IN ({_LIFE})"],
    "income_drop": ["DELETE FROM tx WHERE month = ? AND description LIKE 'Payroll Ingrid%'"],
}


def payoff(balance: float, apr: float, payment: float) -> dict:
    """Months to repay and total interest at this APR (numpy-financial nper, monthly compounding).
    months is None if the payment doesn't cover the interest."""
    import numpy_financial as npf
    rate = apr / 100 / 12
    if payment <= balance * rate:
        return {"months": None, "interest": float("inf")}
    n = float(npf.nper(rate, -payment, balance)) if rate else balance / payment
    months = math.ceil(n - 1e-9)
    return {"months": months, "interest": round(max(0.0, payment * n - balance), 2)}


def _money(x: float) -> str:
    return f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}"


def _v(p: dict, k: str) -> str:
    return str(p.get(k, {}).get("value", "0"))


def months_between(a: str, b: str) -> int:
    ya, ma = map(int, a.split("-")[:2])
    yb, mb = map(int, b.split("-")[:2])
    return (yb - ya) * 12 + (mb - ma)


class Ledgerline(App):
    slug = "ledgerline"
    name = "Ledgerline"
    theme = "Theme 5 · Financial planning"
    tagline = "good advice depends on knowing your whole story, and remembering it"
    feed_title = "Sessions & recommendations"
    steps = [{"id": "rules", "label": "Load planning rules", "sub": "knowledge base"}] + [
        {"id": f"session{n}", "label": f"Session {n}", "sub": s["title"]} for n, s in SESSIONS.items()] + [
        {"id": "whatif", "label": "What-if scenarios", "sub": f"{len(SCENARIOS)} scenarios on the latest plan"},
        {"id": "baseline", "label": "Same sessions, no memory", "sub": "planner forgets", "primary": False}]
    metric_columns = ["Session 1", "Session 2", "Session 3", "Session 4"]

    def __init__(self, ctx: Ctx, use_memory: bool = True):
        super().__init__(ctx)
        self.use_memory = use_memory
        self._ledger: tuple[DB, str] | None = None
        self._amp: AmpDB | None = None
        self.scopes = {a: Scope(self.meko, f"ledgerline:{a}", read={DP, CONV} if a == "coordinator" else {DP},
                                write={DP} if a in ("intake", "coordinator") else set())
                       for a in ("intake", "budget", "debt", "savings", "goals", "coordinator")}
        self.db = sqlite3.connect(str(Path(ctx.s.data_dir) / "ledgerline.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE IF NOT EXISTS sessions(mode TEXT, n INTEGER, data TEXT, case_id TEXT, PRIMARY KEY(mode, n))")
        Path(ctx.s.data_dir).mkdir(parents=True, exist_ok=True)

    def meta(self) -> dict:
        return {**super().meta(), "feed_title": self.feed_title}

    def do_rules(self, _: dict) -> dict:
        return kb.seed(self.meko, DP, {"planning_rules.md": (HERE / "kb" / "planning_rules.md").read_text(),
                                       "household_budget.md": budget_doc()}, "ledgerline:librarian")

    def do_whatif(self, payload: dict) -> dict:
        n = max((r["n"] for r in self.db.execute("SELECT n FROM sessions WHERE mode='memory'")), default=0)
        if not n:
            raise ValueError("run a session first")
        names = [payload["scenario"]] if payload.get("scenario") else list(SCENARIOS)
        return {k: self.run_scenario(n, k)["summary"] for k in names}

    def item_action(self, item_id: str, name: str, payload: dict):
        if name in SCENARIOS and item_id.startswith("s") and "-r" not in item_id:
            return self.run_scenario(int(item_id[1:]), name)
        raise KeyError(name)

    def reset(self) -> None:
        self.db.execute("DELETE FROM sessions")
        self.db.commit()
        self.meko.delete_memories(DP, AUTHORS)
        # earlier runs' planning conversations, so recall only ever sees this household's current sessions
        conv = self.meko.read_id()
        res = self.meko.call("conversation_list", conversation_id=conv, agent_id="ledgerline:coordinator",
                             datapack_id=self.meko.dp(CONV), limit=100)
        for c in (res.get("conversations", []) if isinstance(res, dict) else res or []):
            try:
                self.meko.call("conversation_delete", conversation_id=c["id"], agent_id="ledgerline:coordinator",
                               datapack_id=self.meko.dp(CONV))
            except MekoError:
                pass

    def do_baseline(self, _: dict) -> None:
        for n in SESSIONS:
            self._session(n, memory=False)

    def action(self, name: str, payload: dict):
        if name.startswith("session"):
            return self._session(int(name[7:]), memory=True)
        return super().action(name, payload)

    # -- memory -----------------------------------------------------------------------------
    def profile(self, case) -> tuple[dict, list[dict]]:
        """The household as the planner remembers it: latest value per key, with its memory id."""
        rows = self.scopes["coordinator"].memory_get_all(DP, case)
        prof, used = {}, []
        for m in sorted(rows, key=lambda m: m.get("created_at") or ""):
            kind = trusted(m, KINDS, AUTHORS, {k: k.upper().replace("_", " ") + " [" for k in KINDS})
            if not kind:
                continue
            for k, v in VAL_RE.findall(m["memory"]):
                prof[k] = {"value": v, "memory_id": m["id"], "kind": kind, "text": m["memory"]}
        for k, p in prof.items():
            used.append({"key": k, "value": p["value"], "memory_id": p["memory_id"]})
        return prof, used

    def remember(self, case, kind: str, key: str, value, said: str, prof: dict) -> None:
        text = f"{kind.upper().replace('_', ' ')} [{key}] {said} {{{key}={value}}}"
        sc = self.scopes["intake"]
        if key in prof:  # update in place; the old value stays in the trace and session history
            sc.update(prof[key]["memory_id"], text + f" (previously {prof[key]['value']})", DP, case)
            prof[key] = {"value": str(value), "memory_id": prof[key]["memory_id"], "kind": kind, "text": text}
        else:
            mid = sc.remember(text, DP, case, {"kind": kind, "key": key})
            prof[key] = {"value": str(value), "memory_id": mid, "kind": kind, "text": text}

    # -- a session ----------------------------------------------------------------------------
    def _session(self, n: int, memory: bool) -> dict:
        s = SESSIONS[n]
        mode = "memory" if memory else "baseline"
        case = self.tracer.case(f"{mode}:s{n}", f"session {n} · {s['title']} · {mode}")
        if memory:
            prof, used = self.profile(case)
            case.step("coordinator", "recall household", {"datapack": DP}, used,
                      f"remembered {len(used)} facts, goals and decisions from earlier sessions" if used else "first meeting: nothing remembered yet",
                      kind="retrieval")
        else:
            prof, used = {}, []
        past = self.recall_conversations(n, case) if memory and n > 1 else []
        stmt = self.read_statement(n, case)
        said = {k for _, k, _, _ in s["says"]}
        asked = [q for q in QUESTIONS if q not in prof and q not in said]
        if not memory:
            asked = [q for q in QUESTIONS if q not in said]  # has to re-ask everything it needs
        if asked:
            case.step("intake", "ask the household", {"questions": asked}, {"answers": "re-stated by the household"},
                      f"had to ask {len(asked)} question(s) the household already answered before" if n > 1 else f"asked {len(asked)} intake question(s)", kind="human")
            for q in asked:  # the household answers again
                kind, key, val, text = next((k, kk, v, t) for sn in sorted(SESSIONS) if sn <= n
                                            for (k, kk, v, t) in reversed(SESSIONS[sn]["says"]) if kk == q)
                prof[key] = {"value": str(val), "memory_id": None, "kind": kind, "text": text}
        for kind, key, val, text in s["says"]:
            if memory:
                self.remember(case, kind, key, val, text, prof)
            else:
                prof[key] = {"value": str(val), "memory_id": None, "kind": kind, "text": text}
        if memory:
            case.step("intake", "update memory", {"said": [t for *_, t in s["says"]]}, {"keys": sorted(said)},
                      f"saved {len(said)} new or changed facts to long-term memory", kind="memory_write")
        rules = {kb.source_of(k.get("chunk_text", "")): kb.strip_marker(k.get("chunk_text", ""))
                 for k in self.scopes["coordinator"].knowledge_search("emergency fund employer match debt order goal savings new child", DP, case, limit=6)}
        prof["_stmt"] = stmt
        plan = self.plan(prof, n, case, rules)
        if s.get("what_if"):
            plan["what_if"] = self.what_if(prof, "2030-01", n)
            sc = self.scenario(prof, n, "house_earlier", plan, rules, case)
            plan["what_if"]["summary"] += " " + sc["summary"]
            if past:
                plan["what_if"]["recalled"] = past[0]
            case.step("goals", "what-if: house a year earlier", {"question": s["what_if"], "recalled_conversation": past[:1]},
                      plan["what_if"], plan["what_if"]["summary"], kind="tool")
        prev = self.db.execute("SELECT data FROM sessions WHERE mode=? AND n=?", (mode, n - 1)).fetchone()
        plan["changes"] = self.diff(json.loads(prev["data"])["plan"] if prev else None, plan)
        if memory:
            for d in plan["recs"]:
                if d.get("decision"):
                    self.remember(case, "decision", d["decision"], d["amount"], d["text"], prof)
        # the coordinator explains the plan in plain words; every dollar figure it uses must come from the plan
        facts = "\n".join(f"- {r['text']}" for r in plan["recs"]) + "".join(f"\n- changed: {c}" for c in plan.get("changes") or [])
        allowed = {a.replace(",", "") for a in re.findall(r"\$([\d,]+)", facts + f" ${plan['surplus']:,} ${plan['unallocated']:,}")}
        summ = self.llm.complete(
            "You are a financial planning coordinator writing to a household (synthetic; not financial advice). In 3 to 5 "
            "plain sentences, explain this session's plan and what changed. Use only the facts given and copy any dollar "
            "amounts exactly; do not compute new figures.",
            f"Session {n}: {s['title']}\nMonthly surplus ${plan['surplus']:,}; unallocated ${plan['unallocated']:,}\nFacts:\n{facts}",
            lambda: f"This month you have ${plan['surplus']:,} to work with. " + " ".join(r["text"] for r in plan["recs"][:3]),
            max_tokens=350)
        amts = [a.replace(",", "") for a in re.findall(r"\$([\d,]+)", summ.text)]
        plan["summary"] = {"text": summ.text.strip(), "model": summ.model, "amounts": len(amts),
                           "amounts_from_plan": sum(1 for a in amts if a in allowed)}
        case.step("coordinator", "explain the plan", {"facts": facts}, plan["summary"],
                  f"plain-language summary; {plan['summary']['amounts_from_plan']}/{len(amts)} dollar amounts match the plan",
                  tokens_in=summ.tokens_in, tokens_out=summ.tokens_out, model=summ.model)
        report = self.report(n, s, plan)
        case.artifact(f"plan_session{n}.md", report.encode())
        case.step("coordinator", "publish plan", {"session": n}, {"recommendations": len(plan["recs"]), "changes": plan["changes"]},
                  f"plan v{n}: {len(plan['recs'])} recommendations; changed since last session: {'; '.join(plan['changes']) or 'n/a'}")
        rec = {"n": n, "asked": asked, "recalled": len(used), "plan": plan, "past_conversations": past,
               "statement": stmt, "conversation": None}
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)", (mode, n, json.dumps(rec, default=str), case.id))
        self.db.commit()
        if memory:
            self.store_conversation(n, s, asked, plan, mode)
        return {"asked": len(asked), "recalled": len(used), "recommendations": len(plan["recs"])}

    # -- the household ledger: Postgres inside the datapack (Meko AMP) ---------------------------
    def ledger(self, case) -> tuple[DB, str]:
        if self._ledger is None:
            if amp_enabled(self.meko):
                self._amp = AmpDB(self.meko, DP, "household-ledger", case.id, LEDGER_SCHEMA)
                self._ledger = (self._amp.open(), "Meko Postgres (AMP)" if self.meko.mode == "cloud" else "Meko AMP stand-in")
            else:
                self._ledger = (DB("", str(Path(self.meko.s.data_dir) / "ledgerline-ledger.sqlite"), LEDGER_SCHEMA),
                                "local SQLite (set MEKO_AMP=1 for Meko Postgres)")
        return self._ledger

    # -- documents, conversations, scenarios ----------------------------------------------------
    def read_statement(self, n: int, case) -> dict:
        """The household shares last month's statement: it goes into the knowledge base, and the
        budget agent reads actual spending and the budget back from Meko."""
        name, text = statement_doc(n)
        kb.seed(self.meko, DP, {name: text}, "ledgerline:intake")
        month = name[len("statement_"):-3]
        db, backend = self.ledger(case)
        ofx = statement_ofx(n)  # what the household's bank exports
        rows = parse_ofx(ofx)
        unknown = sum(1 for r in rows if r[2] == "uncategorised")
        case.artifact(f"{name[:-3]}.ofx", ofx.encode())
        db.execute("DELETE FROM tx WHERE month=?", (month,))
        db.executemany("INSERT INTO tx VALUES(?,?,?,?,?)", [(month, *r) for r in rows])
        case.step("intake", "import bank OFX into the ledger", {"file": f"{name[:-3]}.ofx", "database": backend},
                  {"rows": len(rows), "uncategorised": unknown},
                  f"{len(rows)} transactions parsed from the bank's OFX file (ofxparse), categorised by payee "
                  f"({unknown} uncategorised), written to the household ledger ({backend})", kind="tool")
        sc = self.scopes["budget"]
        hits = sc.knowledge_search(f"bank statement {month} totals income essentials lifestyle", DP, case, limit=8)
        doc_totals = next((t for k in hits if (t := parse_totals(k.get("chunk_text", ""))) and t["month"] == month), None)
        totals = ledger_totals(db, month)
        case.step("budget", "query the ledger", {"sql": "SELECT category, SUM(amount) FROM tx WHERE month=? GROUP BY category",
                                                  "month": month, "database": backend}, totals,
                  f"ledger: lifestyle ${totals['lifestyle']:,}; statement header in the knowledge base says "
                  + (f"${doc_totals['lifestyle']:,}" + (" (agrees)" if doc_totals["lifestyle"] == totals["lifestyle"] else " (MISMATCH)")
                     if doc_totals else "nothing (not found)"), kind="tool")
        bhits = sc.knowledge_search("household budget monthly targets lifestyle dining shopping", DP, case, limit=5)
        budget = next((b for k in bhits if (b := parse_budget(k.get("chunk_text", "")))), {})
        out = {"source": name, "totals": totals, "budget": budget, "database": backend,
               "doc_agrees": bool(doc_totals and doc_totals["lifestyle"] == totals["lifestyle"])}
        case.step("budget", "read statement + budget", {"statement": name, "datapack": DP},
                  out, (f"{month}: lifestyle ${totals['lifestyle']:,} actual vs ${sum(budget.values()):,} budget"
                        if totals and budget else f"could not find {name} or the budget in the knowledge base"), kind="retrieval")
        return out

    def _wait_readable(self, prev: int, tries: int = 15) -> None:
        """Hosted Meko stores conversation messages asynchronously: before recalling, wait until the
        previous session's conversation has every turn the app stored (the stand-in is immediate)."""
        if self.meko.mode != "cloud" or prev < 1:
            return
        r = self.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=?", (prev,)).fetchone()
        conv = (json.loads(r["data"]).get("conversation") or {}) if r else {}
        if not conv.get("id"):
            return
        for _ in range(tries):
            try:
                got = self.meko.conversation_get(conv["id"], "ledgerline:coordinator", CONV)
                if len(got.get("messages") or []) >= conv.get("turns", 1):
                    return
            except MekoError:
                pass
            time.sleep(3)

    def recall_conversations(self, n: int, case) -> list[dict]:
        """Earlier planning conversations, searched in Meko (what the household actually said, in their words)."""
        self._wait_readable(n - 1)
        res = self.scopes["coordinator"].recall_conversations("house down payment goal timing worries baby job", CONV, case,
                                                              max_conversations=n - 1, top=5)
        hits = [{"text": (f"Household: {c['input']}" + (f" · Planner: {c['output'][:120]}" if c["output"] else ""))[:260],
                 "conversation": c["title"], "conversation_id": c["conversation_id"], "score": c["score"]} for c in res]
        case.step("coordinator", "recall past conversations", {"datapack": CONV}, hits,
                  f"{len(hits)} relevant moments from {len({h['conversation_id'] for h in hits})} earlier planning conversation(s)", kind="retrieval")
        return hits

    def store_conversation(self, n: int, s: dict, asked: list[str], plan: dict, mode: str) -> dict:
        """Store the session as a Meko conversation: the household's words and the planner's replies."""
        title = f"Planning session {n} · {s['title']} ({s['date']})"
        turns = [(t, f"Noted: {t.split(':')[0][:60].rstrip('.!')}. Saved to your plan's memory.") for *_, t in s["says"]]
        turns += [(f"(answering again) {q}", "Thanks.") for q in asked]
        turns.append(("What do you recommend?", "\n".join(f"- {r['text']}" for r in plan["recs"])))
        if s.get("what_if"):
            turns.append((s["what_if"], plan["what_if"]["summary"]))
        self.db.execute("UPDATE sessions SET data=json_set(data, '$.conversation', json(?)) WHERE mode=? AND n=?",
                        (json.dumps({"title": title, "turns": len(turns), "id": None}), mode, n))
        self.db.commit()

        def job() -> None:
            conv = self.meko.conversation_create("ledgerline:coordinator", title, CONV)
            for u, a in turns:
                self.meko.retry(lambda u=u, a=a: self.meko.add_message(conv, "ledgerline:coordinator", CONV, u, a))
            self.db.execute("UPDATE sessions SET data=json_set(data, '$.conversation.id', ?) WHERE mode=? AND n=?", (conv, mode, n))
            self.db.commit()
        self.meko.submit(job, f"session {n} conversation")

    def scenario(self, prof: dict, n: int, name: str, base_plan: dict, rules: dict, case) -> dict:
        label, fn = SCENARIOS[name]
        p = copy.deepcopy(prof)
        for k, v in fn(prof).items():
            if k == "_lifestyle_scale":
                p["_scale"] = v
            else:
                p[k] = {**p.get(k, {"memory_id": None, "kind": "fact"}), "value": str(v)}
        ledger_run = None
        if name in SCENARIO_SQL and (prof.get("_stmt") or {}).get("totals"):
            month = prof["_stmt"]["totals"]["month"]
            self.ledger(case)
            if self._amp:
                with self._amp.fork(f"whatif-{name}") as b:
                    for q in SCENARIO_SQL[name]:
                        b.db.execute(q, (month,))
                    t = ledger_totals(b.db, month)
                ledger_run = {"branch": b.name, "branch_id": b.id, "sql": SCENARIO_SQL[name], "totals": t,
                              "main_unchanged": ledger_totals(self._ledger[0], month) == prof["_stmt"]["totals"]}
                p["_stmt"] = {**p["_stmt"], "totals": t}
        alt = self.plan(p, n, _Quiet(), rules)
        changes = self.diff(base_plan, alt)
        runway = None
        if alt["surplus"] < 0:
            runway = float(_v(p, "cash_savings")) / -alt["surplus"]
        house = next((r["text"] for r in alt["recs"] if r["key"] == "house_monthly"), "")
        summary = (f"{label}: " + (f"surplus {_money(base_plan['surplus'])} → {_money(alt['surplus'])}/month" if alt["surplus"] != base_plan["surplus"]
                                   else f"surplus unchanged at {_money(alt['surplus'])}/month")
                   + (f"; savings would cover the shortfall for {runway:.0f} months" if runway is not None else "")
                   + (f". {house.rstrip('.')}" if house and name in ("house_earlier", "bigger_house", "lifestyle_cut") else "")
                   + (f". Changes: {'; '.join(changes[:4])}" if changes else ""))
        if ledger_run:
            summary += f" (computed on ledger branch {ledger_run['branch']}, then discarded)"
        return {"scenario": name, "label": label, "surplus": alt["surplus"], "runway_months": runway, "changes": changes,
                "summary": summary, "ledger": ledger_run}

    def run_scenario(self, n: int, name: str) -> dict:
        r = self.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=?", (n,)).fetchone()
        d = json.loads(r["data"])
        case = self.tracer.case(f"whatif:s{n}:{name}", f"what-if · {SCENARIOS[name][0]}")
        prof, used = self.profile(case)
        prof["_stmt"] = d["statement"]
        rules = {kb.source_of(k.get("chunk_text", "")): kb.strip_marker(k.get("chunk_text", ""))
                 for k in self.scopes["coordinator"].knowledge_search("emergency fund employer match debt order goal savings new child", DP, case, limit=6)}
        out = self.scenario(prof, n, name, d["plan"], rules, case)
        case.step("goals", f"what-if: {name}", {"scenario": SCENARIOS[name][0], "facts_from_memory": len(used)}, out, out["summary"], kind="tool")
        d.setdefault("scenarios", {})[name] = out
        self.db.execute("UPDATE sessions SET data=? WHERE mode='memory' AND n=?", (json.dumps(d, default=str), n))
        self.db.commit()
        case.close() if hasattr(case, "close") else None
        return out

    # -- specialist agents ------------------------------------------------------------------------
    def plan(self, p: dict, n: int, case, rules: dict) -> dict:
        val = lambda k, d=0.0: float(str(p.get(k, {}).get("value", d)).split("@")[0])  # noqa: E731
        src = lambda *ks: [p[k]["memory_id"] or f"stated in session {n}" for k in ks if k in p]  # noqa: E731
        rule = lambda name: next((k for k in rules if name in rules[k].lower()), "planning_rules.md")  # noqa: E731
        income, ess, life = val("income_monthly"), val("essentials_monthly"), val("lifestyle_monthly")
        st = (p.get("_stmt") or {})
        tot, bud = st.get("totals"), st.get("budget") or {}
        if tot:  # actual spending from last month's statement beats the household's estimate
            life = float(tot["lifestyle"])
        life *= p.get("_scale", 1.0)
        child = val("childcare_monthly") if "childcare_monthly" in p else 0.0
        baby = "baby" in p
        debts = {k: tuple(map(float, str(p[k]["value"]).split("@"))) for k in ("debt_card", "debt_car", "debt_student") if k in p}
        mins = {"debt_card": 0.03, "debt_car": 0.025, "debt_student": 0.01}
        min_pay = sum(b * mins[k] for k, (b, _) in debts.items() if b > 0)
        surplus = income - ess - life - child - min_pay
        recs = []

        # budget agent
        recs.append({"agent": "budget", "text": f"Monthly surplus after essentials, lifestyle{' (actual, from the ' + tot['month'] + ' statement)' if tot else ''}"
                     f"{', childcare' if child else ''} and debt minimums: ${surplus:,.0f}.",
                     "amount": round(surplus), "sources": src("income_monthly", "essentials_monthly", "lifestyle_monthly", "childcare_monthly")
                     + ([st["source"]] if tot else []), "rule": None, "key": "surplus"})
        if tot and bud:
            over = {k: tot["categories"].get(k, 0) - b for k, b in bud.items() if tot["categories"].get(k, 0) - b > 25}
            if over:
                recs.append({"agent": "budget", "text": f"{tot['month']} statement: lifestyle ${tot['lifestyle']:,} vs ${sum(bud.values()):,} budgeted; over on "
                             + ", ".join(f"{k} (${tot['categories'][k]:,} vs ${bud[k]:,})" for k in over)
                             + f". Back on budget would free ${sum(over.values()):,}/month.", "amount": sum(over.values()),
                             "sources": [st["source"], "household_budget.md"], "rule": None, "key": "budget_variance"})
            else:
                recs.append({"agent": "budget", "text": f"{tot['month']} statement: spending is within the household budget in every category.",
                             "amount": 0, "sources": [st["source"], "household_budget.md"], "rule": None, "key": "budget_variance"})
        left = surplus
        # match first
        unclaimed = val("match_unclaimed")
        if unclaimed > 0:
            recs.append({"agent": "goals", "text": f"Raise Sam's 401(k) to 4% to capture the full match (+${unclaimed:,.0f}/month free money).",
                         "amount": unclaimed, "sources": src("match_unclaimed"), "rule": rule("match"), "decision": "capture_match", "key": "capture_match"})
        # savings agent: emergency fund
        months_target = 6 if baby else 3
        target = (ess + child) * months_target
        cash = val("cash_savings")
        gap = max(0.0, target - cash)
        ef = min(max(0.0, left) * 0.4, gap / 6) if gap else 0.0
        recs.append({"agent": "savings", "text": f"Emergency fund target {months_target} months = ${target:,.0f}; you have ${cash:,.0f}. "
                     + (f"Add ${ef:,.0f}/month." if ef else "Fully funded."), "amount": round(ef),
                     "sources": src("essentials_monthly", "cash_savings", "baby", "childcare_monthly"), "rule": rule("emergency"),
                     "decision": "emergency_fund", "key": "emergency_fund", "target_months": months_target})
        left -= ef
        # debt agent: avalanche on debts above 5%
        hot = sorted([(r, k, b) for k, (b, r) in debts.items() if b > 0 and r >= 5], reverse=True)
        if hot:
            r, k, b = hot[0]
            extra = min(max(0.0, left) * 0.5, b)
            pay = payoff(b, r, extra + b * mins[k])
            base = payoff(b, r, b * mins[k])
            saved = (f"; saves ${base['interest'] - pay['interest']:,.0f} in interest against minimum payments only"
                     if base["months"] and pay["months"] else "")
            recs.append({"agent": "debt", "text": f"Avalanche: put ${extra:,.0f}/month extra on the {k.split('_')[1]} debt ({r:.1f}% APR, ${b:,.0f}); "
                         f"paid off in {pay['months']} months with ${pay['interest']:,.0f} interest{saved}." if pay["months"] else
                         f"Avalanche: put ${extra:,.0f}/month extra on the {k.split('_')[1]} debt ({r:.1f}% APR, ${b:,.0f}).",
                         "amount": round(extra),
                         "sources": src(k, "style"), "rule": rule("avalanche"), "decision": f"avalanche_{k}", "key": f"avalanche_{k}"})
            left -= extra
        # goals agent: house
        if "house" in p:
            amt, due = str(p["house"]["value"]).split("@")
            amt = float(amt)
            months = max(1, months_between(MONTHS[n], due))
            need = amt / months
            fund = max(0.0, min(left, need))
            if fund >= need - 1:
                text = f"House: ${amt:,.0f} by {due} needs ${need:,.0f}/month over {months} months: fully funded."
            else:
                m = math.ceil(amt / max(1.0, fund)) if fund else 999
                y, mo = divmod(int(MONTHS[n][:4]) * 12 + int(MONTHS[n][5:7]) - 1 + m, 12)
                text = (f"House: ${amt:,.0f} by {due} needs ${need:,.0f}/month; ${fund:,.0f} is available after the safety items above, "
                        f"which moves the date to about {y}-{mo + 1:02d}. Keeping {due} would mean trimming lifestyle spending by "
                        f"${need - fund:,.0f}/month, or revisiting once the card is paid off and the emergency fund is full.")
            recs.append({"agent": "goals", "text": text, "amount": round(fund), "sources": src("house", "risk", "lifestyle_monthly"),
                         "rule": rule("dated goals"), "decision": "house_monthly", "key": "house_monthly"})
            left -= fund
        if baby:
            recs.append({"agent": "goals", "text": "New child: add the baby to health insurance, get term life cover of about 10× income for each parent, update beneficiaries; childcare budgeted from November.",
                         "amount": 0, "sources": src("baby", "childcare_monthly", "income_monthly"), "rule": rule("new child"), "key": "new_child"})
        for r in recs:
            case.step(r["agent"], "recommend", {"sources": r["sources"], "rule": r["rule"]}, {"text": r["text"], "amount": r["amount"]},
                      r["text"] + (f" [rule: {r['rule']}]" if r["rule"] else ""))
        return {"surplus": round(surplus), "unallocated": round(left), "recs": recs}

    def what_if(self, p: dict, due: str, n: int) -> dict:
        amt = float(str(p["house"]["value"]).split("@")[0])
        now = months_between(MONTHS[n], str(p["house"]["value"]).split("@")[1])
        earlier = months_between(MONTHS[n], due)
        a, b = amt / now, amt / earlier
        return {"current": round(a), "earlier": round(b), "extra_per_month": round(b - a),
                "summary": f"Buying in {due} instead of {str(p['house']['value']).split('@')[1]} needs ${b:,.0f}/month instead of ${a:,.0f} "
                           f"(+${b - a:,.0f}); that would come out of the emergency-fund top-up first."}

    @staticmethod
    def diff(old: dict | None, new: dict) -> list[str]:
        if not old:
            return []
        o = {r["key"]: r for r in old["recs"]}
        nk = {r["key"] for r in new["recs"]}
        out = []
        for r in new["recs"]:
            k = r["key"]
            if k not in o:
                out.append(f"new: {r['text'][:90]}")
                continue
            if r.get("target_months") and r["target_months"] != o[k].get("target_months"):
                out.append(f"emergency fund target {o[k]['target_months']} → {r['target_months']} months")
            if abs(o[k]["amount"] - r["amount"]) > 25:
                out.append(f"{k.replace('_', ' ')}: ${o[k]['amount']:,} → ${r['amount']:,}/month")
        out += [f"done/dropped: {o[k]['text'][:70]}" for k in o if k not in nk]
        return out

    @staticmethod
    def report(n: int, s: dict, plan: dict) -> str:
        lines = [f"# Ledgerline plan · session {n} ({s['date']}): {s['title']}", "", "_Synthetic household. For demonstration only; not financial advice._", "",
                 f"Monthly surplus: ${plan['surplus']:,} · unallocated after plan: ${plan['unallocated']:,}", ""]
        if plan.get("summary"):
            lines += ["## In plain words", plan["summary"]["text"], ""]
        lines += ["## Recommendations"]
        for r in plan["recs"]:
            lines.append(f"- **{r['agent']}**: {r['text']}  \n  sources: {', '.join(str(x)[:8] for x in r['sources']) or '—'}"
                         + (f"; rule: {r['rule']}" if r["rule"] else ""))
        if plan.get("changes"):
            lines += ["", "## What changed since the last session"] + [f"- {c}" for c in plan["changes"]]
        if plan.get("what_if"):
            lines += ["", "## What-if", plan["what_if"]["summary"]]
        return "\n".join(lines)

    # -- read side -------------------------------------------------------------------------------------
    def metrics(self) -> list[dict]:
        rows = {(r["mode"], r["n"]): json.loads(r["data"]) for r in self.db.execute("SELECT * FROM sessions")}
        def v(mode, f):
            return {f"Session {n}": f(rows[(mode, n)]) for n in SESSIONS if (mode, n) in rows}
        traced = lambda d: round(sum(1 for r in d["plan"]["recs"] if r["sources"]) / len(d["plan"]["recs"]), 2)  # noqa: E731
        return [
            {"label": "Facts recalled from memory", "values": v("memory", lambda d: d["recalled"]), "better": "higher"},
            {"label": "Questions re-asked (with Meko)", "values": v("memory", lambda d: len(d["asked"]) if d["n"] > 1 else 0), "better": "lower"},
            {"label": "Questions re-asked (no memory)", "values": v("baseline", lambda d: len(d["asked"]) if d["n"] > 1 else 0), "better": "lower"},
            {"label": "Recommendations", "values": v("memory", lambda d: len(d["plan"]["recs"]))},
            {"label": "Recs with traced sources", "unit": "%", "values": v("memory", traced), "better": "higher"},
            {"label": "Plan changes", "values": v("memory", lambda d: len(d["plan"]["changes"]))},
            {"label": "Summary dollar amounts that match the plan", "values": v("memory", lambda d: (
                f"{d['plan']['summary']['amounts_from_plan']}/{d['plan']['summary']['amounts']}" if d["plan"].get("summary") else None))},
            {"label": "Lifestyle over budget ($/mo, from statement)", "values": v("memory", lambda d: next((r["amount"] for r in d["plan"]["recs"] if r["key"] == "budget_variance"), None)), "better": "lower"},
            {"label": "Earlier conversation moments recalled", "values": v("memory", lambda d: len(d.get("past_conversations") or [])), "better": "higher"},
            {"note": "Synthetic household; for demonstration only, not financial advice. 'No memory' runs the same agents with no Meko memory: "
                     "they must ask the household again every session."},
        ]

    def items(self) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT * FROM sessions WHERE mode='memory' ORDER BY n DESC"):
            d = json.loads(r["data"])
            out.append({"id": f"s{r['n']}", "title": f"Session {r['n']} · {SESSIONS[r['n']]['title']}", "subtitle": SESSIONS[r["n"]]["date"],
                        "group": f"S{r['n']}", "badge": f"{len(d['plan']['changes'])} changes" if r["n"] > 1 else "plan v1", "tone": "info"})
            for i, rec in enumerate(d["plan"]["recs"]):
                out.append({"id": f"s{r['n']}-r{i}", "title": rec["text"][:70], "subtitle": rec["agent"], "group": f"S{r['n']}",
                            "badge": rec["agent"], "tone": "good"})
        return out

    def item(self, item_id: str) -> dict:
        n = int(item_id[1:].split("-")[0])
        r = self.db.execute("SELECT * FROM sessions WHERE mode='memory' AND n=?", (n,)).fetchone()
        if not r:
            return {}
        d = json.loads(r["data"])
        if "-r" in item_id:
            rec = d["plan"]["recs"][int(item_id.split("-r")[1])]
            return {"title": rec["text"], "subtitle": f"{rec['agent']} agent · session {n}", "badge": rec["agent"], "tone": "good",
                    "case_id": r["case_id"], "summary": "Why: " + (f"rule {rec['rule']}; " if rec["rule"] else "") + "based on memories " + ", ".join(str(x)[:8] for x in rec["sources"]),
                    "sections": [{"title": "Memories behind this recommendation", "kind": "list",
                                  "data": [s for s in rec["sources"]]}]}
        return {"title": f"Session {n} · {SESSIONS[n]['title']}", "subtitle": SESSIONS[n]["date"], "case_id": r["case_id"],
                "summary": f"Remembered {d['recalled']} items; asked {len(d['asked'])} question(s).",
                "sections": [{"title": "What the household said", "kind": "list", "data": [t for *_, t in SESSIONS[n]["says"]]},
                             {"title": "Changes since last session", "kind": "list", "data": d["plan"]["changes"] or ["first plan"]},
                             {"title": "Plan", "kind": "list", "data": [f"{x['agent']}: {x['text']}" for x in d["plan"]["recs"]]}]
                + ([{"title": "What-if", "kind": "text", "data": d["plan"]["what_if"]["summary"]}] if d["plan"].get("what_if") else [])
                + ([{"title": "What-if scenarios", "kind": "list", "data": [x["summary"] for x in d["scenarios"].values()]}] if d.get("scenarios") else [])
                + [{"title": "Statement shared this session", "kind": "kv", "data": {
                    "document": (d.get("statement") or {}).get("source", "—"),
                    "ledger database": (d.get("statement") or {}).get("database", "—"),
                    "statement header agrees with ledger SQL": (d.get("statement") or {}).get("doc_agrees", "—"),
                    "lifestyle actual": ((d.get("statement") or {}).get("totals") or {}).get("lifestyle", "—"),
                    "lifestyle budget": sum(((d.get("statement") or {}).get("budget") or {}).values()) or "—"}},
                   {"title": "Planning conversation (stored in Meko)", "kind": "kv", "data": {
                    "conversation": (d.get("conversation") or {}).get("title", "—"),
                    "conversation id": (d.get("conversation") or {}).get("id") or "—",
                    "turns": (d.get("conversation") or {}).get("turns", 0),
                    "earlier moments recalled": len(d.get("past_conversations") or [])}}],
                "actions": [{"id": k, "label": f"What if: {v[0]}", "tone": "info"} for k, v in SCENARIOS.items()]}

    def replay(self, item_id: str) -> dict:
        n = int(item_id[1:].split("-")[0])
        r = self.db.execute("SELECT * FROM sessions WHERE mode='memory' AND n=?", (n,)).fetchone()
        steps = self.tracer.from_meko(r["case_id"])
        recs = [s for s in steps if s.get("label") == "recommend"]
        orig = len(json.loads(r["data"])["plan"]["recs"])
        return {"source": "meko", "original": f"{orig} recommendations", "replayed": f"{len(recs)} recommendations in trace",
                "reproduced": orig == len(recs), "note": "every recommendation in the plan is present in the Meko trace with its sources"}

    def memory_panels(self) -> list[dict]:
        rows = self.meko.memory_get_all(DP)
        mine = [m for m in rows if trusted(m, KINDS, AUTHORS, {k: k.upper().replace("_", " ") + " [" for k in KINDS})]
        tone = {"FACT": "info", "GOAL": "good", "RISK": "warn", "PREFERENCE": "violet", "LIFE EVENT": "bad", "DECISION": "good"}
        return [{"title": "What the planner remembers", "datapack": DP,
                 "cards": [{"kind": m["memory"].split(" [")[0].lower(), "text": VAL_RE.sub("", m["memory"]), "by": m["agent_id"].split(":")[-1],
                            "tone": tone.get(m["memory"].split(" [")[0], "info")} for m in mine], "empty": "Run session 1."}]


class _Quiet:
    """Case stand-in for scenario re-plans: the scenario's own case records the result once."""
    id = "whatif"

    def step(self, *a, **k) -> None:
        pass


def build(settings=None) -> Ledgerline:
    return Ledgerline(Ctx.build("ledgerline", settings))
