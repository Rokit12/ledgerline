import json

import pytest

from mekokit import Settings

from .app import build


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    s = Settings()
    s.meko_mode, s.meko_api_key, s.anthropic_api_key, s.data_dir = "local", "", "", str(tmp_path_factory.mktemp("ll"))
    a = build(s)
    for step in ("rules", "session1", "session2", "session3", "session4", "whatif", "baseline"):
        a.run(step)
    return a


def vals(app, label):
    return next(m["values"] for m in app.metrics() if m.get("label") == label)


def plan(app, n):
    return json.loads(app.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=?", (n,)).fetchone()["data"])["plan"]


def test_memory_carries_over(app):
    assert all(v == 0 for v in vals(app, "Questions re-asked (with Meko)").values())
    assert vals(app, "Questions re-asked (no memory)")["Session 2"] >= 5
    assert vals(app, "Facts recalled from memory")["Session 4"] >= 10


def test_plan_adapts_to_life_event(app):
    p2, p3 = plan(app, 2), plan(app, 3)
    ef = lambda p: next(r for r in p["recs"] if r["key"] == "emergency_fund")  # noqa: E731
    assert ef(p2)["target_months"] == 3 and ef(p3)["target_months"] == 6
    assert any(r["key"] == "new_child" for r in p3["recs"])
    assert "emergency fund target 3 → 6 months" in p3["changes"]


def test_every_recommendation_is_traceable(app):
    for n in range(1, 5):
        for r in plan(app, n)["recs"]:
            assert r["sources"]
    assert plan(app, 4)["what_if"]["extra_per_month"] > 0
    r = app.replay("s3")
    assert r["source"] == "meko" and r["reproduced"]


def test_plans_stored_as_artifacts(app):
    case = app.db.execute("SELECT case_id FROM sessions WHERE mode='memory' AND n=4").fetchone()["case_id"]
    names = [a["filename"] for a in app.tracer.artifacts(case)]
    assert "plan_session4.md" in names and "statement_2027-06.ofx" in names


def test_budget_agent_reads_statements_from_kb(app):
    over = vals(app, "Lifestyle over budget ($/mo, from statement)")
    assert over["Session 1"] == 550 and over["Session 4"] == 0 and over["Session 2"] < over["Session 1"]
    r = next(r for r in plan(app, 1)["recs"] if r["key"] == "budget_variance")
    assert "statement_2026-12.md" in r["sources"] and "dining ($780 vs $450)" in r["text"]


def test_planning_conversations_stored_and_recalled(app):
    d = json.loads(app.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=4").fetchone()["data"])
    conv = d["conversation"]
    assert conv["id"] and conv["turns"] >= 6
    got = app.meko.conversation_get(conv["id"], "ledgerline:coordinator", "ledgerline-conversations")
    assert "January 2030" in json.dumps(got)
    assert any("house down payment" in h["text"] for h in d["past_conversations"])


def test_what_if_scenarios(app):
    d = json.loads(app.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=4").fetchone()["data"])
    sc = d["scenarios"]
    assert len(sc) >= 5
    assert sc["income_drop"]["surplus"] < 0 and sc["income_drop"]["runway_months"] > 0
    assert sc["lifestyle_cut"]["surplus"] > d["plan"]["surplus"] > sc["childcare_up"]["surplus"]
    assert app.item_action("s4", "bigger_house", {})["label"].startswith("Save an $80,000")


def test_ledger_in_meko_postgres_and_whatifs_on_branches(app):
    d = json.loads(app.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=4").fetchone()["data"])
    assert d["statement"]["database"] == "Meko AMP stand-in" and d["statement"]["doc_agrees"]
    cut, drop = d["scenarios"]["lifestyle_cut"]["ledger"], d["scenarios"]["income_drop"]["ledger"]
    assert cut["branch"] == "whatif-lifestyle_cut" and cut["main_unchanged"] and drop["main_unchanged"]
    assert cut["totals"]["lifestyle"] < d["statement"]["totals"]["lifestyle"]
    assert drop["totals"]["income"] == d["statement"]["totals"]["income"] - 4300
    conv = app.meko.conversation_create("t", "t", "x")
    assert app.meko.call("amp_core_budget", conversation_id=conv)["used_cores"] == 0.25  # forks released their compute


def test_ofx_round_trip_and_categories():
    from .household import parse_ofx, statement_ofx, statement_rows
    for n in (1, 2, 3, 4):
        got = parse_ofx(statement_ofx(n))
        assert [(r[2], r[3]) for r in got] == [(r[2], r[3]) for r in sorted(statement_rows(n))]
        assert not [r for r in got if r[2] == "uncategorised"]


def test_debt_payoff_includes_interest():
    from .app import payoff
    fast, slow = payoff(4800, 22.9, 544), payoff(4800, 22.9, 144)
    assert fast["months"] == 10 and slow["months"] == 54 and slow["interest"] - fast["interest"] > 2000
    assert payoff(4800, 22.9, 50)["months"] is None  # doesn't cover the interest
