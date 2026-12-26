"""Outcome accuracy on the 300 samples, plus a small paraphrase set the rules were not written from.
Usage: python -m eval.run_eval path/to/sample_conversations.jsonl"""
import collections, json, os, sys
from pathlib import Path
os.environ["FAKE_TODAY"] = "2026-12-21"  # a Monday, so +2 is never a Sunday
from app.agent import Agent
from app.store import Store
from app.util import today
import mock_tms

class FakeTMS:
    tenant = "eval"
    def __init__(self): self.state, self.writes = mock_tms.State([]), []
    def serviceable(self, pin): return self.state.serviceable(pin)
    def shipment_status(self, awb): return "ndr"
    def opted_out(self, awb): return False
    def write(self, awb, action, body, idem): self.writes.append((action, body))

def run(i, s):
    tms = FakeTMS(); agent = Agent(Store(), lambda t: tms)
    c, _ = agent.start(tms, {"ndr_id": f"N{i}", "awb": f"A{i}", "brand": s.get("brand", "x"), "reason_code": s["reason_code"],
                             "customer": {"name": "Test User", "phone": str(9000000000 + i)},
                             "address": {"city": s.get("city", "Delhi")}})
    replies = [r["text"] for t in s["customer_turns"] for r in agent.handle(c["id"], t)]
    if not s["customer_turns"]:
        os.environ["REMINDER_MINUTES"] = "0"; agent.tick(); agent.tick(); os.environ.pop("REMINDER_MINUTES")
    return agent.store.load(c["id"]), tms.writes, replies

def correct(g, c, writes, replies):
    a, w = g["action"], dict(writes)
    if a == "reattempt":
        b = w.get("reattempt", {})
        return set(w) == {"reattempt"} and (b["date"], b["slot"]) == ((today().fromordinal(today().toordinal() + g["day_offset"])).isoformat(), g["slot"])
    if a == "address_update":
        b = w.get("address", {})
        return set(w) == {"address"} and all(b[k] == g[k] for k in ("line1", "landmark", "pincode"))
    if a in ("prepaid", "rto"): return set(w) == {a}
    if a == "opt_out": return set(w) == {"opt_out"} and len(replies) == 1
    if a == "no_reply": return not w and c["state"] == "handoff" and bool(c["reminded_at"])
    if a == "close_politely": return not w and c["state"] == "closed"
    return not w and c["state"] == "open" and bool(replies)  # redirect, no_promise

def score(name, samples):
    total, ok, fails = collections.Counter(), collections.Counter(), []
    rows = []
    for i, s in enumerate(samples):
        c, writes, replies = run(i, s); rows.append(c)
        lang = s.get("language"); total[lang] += 1
        if correct(s["gold"], c, writes, replies): ok[lang] += 1
        else: fails.append((s.get("conversation_id", i), s["gold"]["action"], c["state"], c["outcome"]))
    n, good = sum(total.values()), sum(ok.values())
    print(f"{name}: {good}/{n} = {100 * good / n:.1f}%  " + "  ".join(f"{k} {ok[k]}/{total[k]}" for k in sorted(total)))
    for f in fails[:20]: print("   miss", f)
    return rows

if __name__ == "__main__":
    rows = score("samples", [json.loads(l) for l in open(sys.argv[1])])
    rescued = sum(c["outcome"] in ("reattempt", "address", "prepaid") for c in rows)
    cost = sum(c["n_out"] * float(os.getenv("MSG_COST_INR", "0.115")) + c["llm_inr"] for c in rows)
    print(f"cost: ₹{cost:.2f} for {rescued} rescued = ₹{cost / rescued:.2f} per rescue (LLM ₹{sum(c['llm_inr'] for c in rows):.4f})")
    score("paraphrases", [json.loads(l) for l in open(Path(__file__).with_name("paraphrases.jsonl"))])
