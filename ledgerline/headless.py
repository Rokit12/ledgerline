"""python -m ledgerline.headless"""
from .app import build

if __name__ == "__main__":
    app = build()
    app.reset(); app.tracer.reset()
    for s in ("rules", "session1", "session2", "session3", "session4", "baseline"):
        print(s, app.run(s) or "ok", flush=True)
    for m in app.metrics():
        print(m.get("label") or m["note"], m.get("values", ""))
    import json
    d = json.loads(app.db.execute("SELECT data FROM sessions WHERE mode='memory' AND n=3").fetchone()["data"])
    print("\nSession 3 plan:"); [print(" -", r["agent"], r["text"]) for r in d["plan"]["recs"]]
    print("changes:", d["plan"]["changes"])
