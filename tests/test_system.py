import json, os, unittest
from app.agent import Agent
from app.store import Store
from app.tms import TMSClient, RateLimiter
from app.util import mask
import mock_tms

def ndr(i, reason="CUSTOMER_NOT_REACHABLE", pref="en"):
    return {"ndr_id": f"N{i}", "awb": f"AWB{i}", "brand": "boAt", "reason_code": reason, "cod_amount": 499,
            "attempt_no": 1, "customer": {"name": "Kavya Rao", "phone": f"90000000{i:02d}", "preferred_language": pref},
            "address": {"line1": "1, MG Road", "city": "Pune", "pincode": "411001"}, "items": [{"name": "Kurta"}]}

class System(unittest.TestCase):
    def make(self, ndrs, **faults):
        os.environ["FAKE_TODAY"] = "2026-12-25"  # a Friday
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.tms_state = mock_tms.State(ndrs, **faults)
        srv = mock_tms.serve(self.tms_state); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        tms = TMSClient(f"http://127.0.0.1:{srv.server_port}", "k", attempts=8, backoff=0.01)
        tms.limiter = RateLimiter(10_000)
        self.agent = Agent(Store(), lambda t: tms)
        return tms

    def run_turns(self, tms, n, *turns):
        c, _ = self.agent.start(tms, n)
        replies = [self.agent.handle(c["id"], t) for t in turns]
        return self.agent.store.load(c["id"]), replies

    def writes(self, kind=None):
        return [w for w in self.tms_state.applied if not kind or w[1] == kind]

    def test_lost_responses_never_double_book(self):
        tms = self.make([ndr(1)], lose=0.7, fail=0.2)
        c, _ = self.run_turns(tms, ndr(1), "tomorrow evening", "yes", "yes")
        self.agent.reconcile(older_than=0)
        self.assertEqual(len(self.writes("reattempt")), 1)

    def test_outage_then_reconcile_reuses_key(self):
        tms = self.make([ndr(2)], lose=1.0)
        c, _ = self.run_turns(tms, ndr(2), "tomorrow evening", "yes")
        self.assertEqual(c["state"], "pending")
        self.tms_state.lose = 0
        self.agent.reconcile(older_than=0)
        self.assertEqual(self.agent.store.load(c["id"])["state"], "done")
        self.assertEqual(len(self.writes()), 1)

    def test_second_slot_goes_to_desk(self):
        tms = self.make([ndr(3)])
        c, _ = self.run_turns(tms, ndr(3), "tomorrow evening", "yes", "actually today morning", "yes")
        self.assertEqual((c["state"], len(self.writes())), ("handoff", 1))

    def test_sunday_refused(self):
        tms = self.make([ndr(4)])
        c, r = self.run_turns(tms, ndr(4), "day after tomorrow evening")
        self.assertIn("not possible", r[0][0]["text"])
        self.assertEqual(self.writes(), [])

    def test_bad_pincode_then_fix(self):
        tms = self.make([ndr(5, "ADDRESS_ISSUE")])
        c, r = self.run_turns(tms, ndr(5, "ADDRESS_ISSUE"),
                              "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 41102", "Sorry, it is 411021", "yes")
        self.assertEqual(self.writes("address")[0][2], {"line1": "Flat 302, Shanti Apartments, Sector 21",
                         "landmark": "SBI ATM", "city": "Pune", "pincode": "411021"})

    def test_stop_is_final(self):
        tms = self.make([ndr(6)])
        c, r = self.run_turns(tms, ndr(6), "STOP", "hello?")
        self.assertEqual((len(r[0]), r[1], len(self.writes("opt-out"))), (1, [], 1))
        self.assertEqual(self.agent.start(tms, ndr(6))[1], [])

    def test_abuse_and_money_write_nothing(self):
        tms = self.make([ndr(7)])
        c, r = self.run_turns(tms, ndr(7), "Give me 20% discount", "you useless idiots")
        self.assertEqual((c["state"], self.writes()), ("closed", []))

    def test_one_reminder_then_desk(self):
        tms = self.make([ndr(8)])
        c, _ = self.agent.start(tms, ndr(8))
        os.environ["REMINDER_MINUTES"] = "0"; self.addCleanup(os.environ.pop, "REMINDER_MINUTES")
        for _ in range(3): self.agent.tick()
        c = self.agent.store.load(c["id"])
        self.assertEqual((c["state"], c["n_out"]), ("handoff", 2))

    def test_pagination_and_masking(self):
        tms = self.make([ndr(i) for i in range(120)])
        self.assertEqual(len(list(tms.iter_open_ndrs())), 120)
        out = mask("Kavya 9167021521, 302 Sector, pin 411021", ["Kavya"])
        for secret in ("Kavya", "9167021521", "302", "411021"): self.assertNotIn(secret, out)

if __name__ == "__main__":
    unittest.main()
