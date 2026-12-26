"""Conversation orchestrator. Every TMS write goes through _commit, which is ledgered and idempotent."""
import json, os, secrets, threading, time, uuid
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from . import llm, nlu
from .replies import SLOTS, say
from .tms import TMSRejected, TMSUnavailable, idempotency_key
from .util import log, sha, today

BRANDS = json.loads((Path(__file__).parent.parent / "config" / "brands.json").read_text())
LIVE = ("open", "confirm")

def brand_cfg(name):
    return {**BRANDS["default"], **BRANDS.get(name, {})}

def valid_dates():
    return [d for d in (today() + timedelta(i) for i in range(4)) if d.weekday() != 6]

def fmt(d):
    return d.strftime("%a %d %b")

class Agent:
    def __init__(self, store, tms_for):
        self.store, self.tms_for = store, tms_for  # tms_for(tenant) -> client
        self.locks = defaultdict(threading.RLock)
        self.write_lock = threading.RLock()

    # ---------- output ----------
    def _send(self, c, key=None, text=None, kind="msg_out", **kw):
        if text is None:
            text = say(key, c["lang"], **kw)
        self.store.event(c, kind, text)
        c["last_out"] = time.time(); c["n_out"] += 1
        return {"text": text}

    def _state(self, c, state, outcome=None):
        c["state"] = state
        if outcome:
            c["outcome"] = outcome
        if state in ("done", "closed", "opted_out"):
            c["resolved_at"] = c.get("resolved_at") or time.time()
        self.store.event(c, "state", state + (f":{outcome}" if outcome else ""))

    def _handoff(self, c, why, tell=True):
        self.store.event(c, "handoff", why)
        self._state(c, "handoff")
        return [self._send(c, "handoff")] if tell else []

    # ---------- start ----------
    def opted_out(self, phone_hash):
        return bool(self.store.q("SELECT 1 FROM optout WHERE phone_hash=?", phone_hash))

    def start(self, tms, ndr, scope="live"):
        cust, addr = ndr.get("customer", {}), ndr.get("address", {})
        cfg = brand_cfg(ndr.get("brand"))
        lang = {"hi": "hi", "ta": "ta", "en": "en"}.get(cust.get("preferred_language"))
        if not lang:
            city = addr.get("city")
            lang = "ta" if city in ("Chennai", "Coimbatore") else \
                   "hinglish" if city in ("Delhi", "Lucknow", "Patna", "Jaipur") else "en"
        if lang not in cfg["languages"]:
            lang = cfg["languages"][0]
        phone = str(cust.get("phone", ""))
        c = {"id": uuid.uuid4().hex, "token": secrets.token_urlsafe(16), "tenant": tms.tenant, "awb": ndr["awb"],
             "ndr_id": ndr["ndr_id"], "brand": ndr.get("brand", ""), "reason": ndr.get("reason_code", ""),
             "name": str(cust.get("name", "")).split(" ")[0], "full_name": cust.get("name", ""),
             "phone_hash": sha(scope + "|" + (phone or ndr["awb"])), "phone_last4": phone[-4:], "city": addr.get("city", ""),
             "amount": ndr.get("cod_amount", 0), "item": (ndr.get("items") or [{}])[0].get("name", "item"),
             "lang": lang, "state": "open", "outcome": None, "slots": {}, "pending": None, "asking": None,
             "unclear": 0, "n_out": 0, "n_in": 0, "llm_inr": 0.0, "created": time.time(),
             "attempted_at": ndr.get("attempted_at"), "resolved_at": None, "reminded_at": None,
             "last_out": None, "last_in": None}
        blocked = self.opted_out(c["phone_hash"]) or tms.opted_out(c["awb"])  
        self.store.save(c)
        self.store.event(c, "ndr", f"{c['reason']} attempt {ndr.get('attempt_no')}: {ndr.get('courier_remark', '')}")
        msgs = []
        if blocked:
            self._state(c, "opted_out")
        else:
            text = say("hello_" + cfg["tone"], lang, name=c["name"]) + \
                say("intro", lang, brand=c["brand"], item=c["item"], awb=c["awb"]) + \
                say(c["reason"] if c["reason"] in ("CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED",
                    "CUSTOMER_REFUSED", "COD_NOT_READY") else "CUSTOMER_NOT_REACHABLE", lang, amount=c["amount"]) + \
                say("stop_hint", lang)
            msgs.append(self._send(c, text=text))
            if c["reason"] == "ADDRESS_ISSUE":
                c["asking"] = "address"
        self.store.save(c)
        return c, msgs

    # ---------- incoming ----------
    def handle(self, conv_id, text):
        with self.locks[conv_id]:
            c = self.store.load(conv_id)
            if not c:
                raise KeyError(conv_id)
            text = str(text)[:1000]
            self.store.event(c, "msg_in", text)
            c["n_in"] += 1; c["last_in"] = time.time()
            try:
                return self._reply(c, text)
            except (TMSRejected, TMSUnavailable) as e:
                log.warning("conv %s TMS error: %s", c["id"][:8], e)
                return self._handoff(c, "TMS error")
            finally:
                self.store.save(c)

    def _reply(self, c, text):
        low = text.lower().strip()
        if c["state"] == "opted_out":
            return []
        lang = nlu.language(text, c["lang"])
        if lang in brand_cfg(c["brand"])["languages"]:
            c["lang"] = lang
        if nlu.is_stop(low):
            return self._opt_out(c)
        if c["state"] == "human":
            return []
        if c["state"] in ("handoff", "pending"):  # the desk, or the retry queue, owns it now
            return [self._send(c, "ack" if c["state"] == "handoff" else "processing")]
        u = nlu.understand(text)
        intent = u["intent"]
        if nlu.is_abuse(low) and intent in ("unknown", "offtopic", "money"):
            self._state(c, "closed", "abuse")
            return [self._send(c, "abuse_close", brand=c["brand"])]
        if intent == "money":
            return [self._send(c, "no_money")]
        if c["asking"] and intent in ("unknown", "address") and self._fills_address(c, text, u):
            intent = "address"
        if intent == "unknown" and not (nlu.is_yes(low) or nlu.is_no(low)):
            res, cost = llm.classify(text, [c["full_name"]])
            c["llm_inr"] += cost
            if res:
                intent = res["intent"]
                if intent == "stop": return self._opt_out(c)
                if intent == "abuse":
                    self._state(c, "closed", "abuse")
                    return [self._send(c, "abuse_close", brand=c["brand"])]
                if intent == "money": return [self._send(c, "no_money")]
                if isinstance(res.get("day_offset"), int): u["day"] = today() + timedelta(res["day_offset"])
                if res.get("slot") in SLOTS["en"]: u["slot"] = res["slot"]

        if c["state"] == "confirm":
            action, body = c["pending"]["action"], c["pending"]["body"]
            changed = (intent == "reattempt" and (action != "reattempt" or
                        (u["day"] and u["day"].isoformat() != body["date"]) or (u["slot"] and u["slot"] != body["slot"]))) \
                or intent in ("address", "human") or (intent in ("rto", "prepaid") and intent != action)
            if not changed:
                if nlu.is_no(low) or intent == "no":
                    c["pending"] = None; c["slots"] = {}
                    self._state(c, "open")
                    return [self._send(c, "unclear")]
                if nlu.is_yes(low) or intent in ("yes", action):
                    return self._commit(c, action, body)

        if c["state"] in ("done", "closed") and intent in ("unknown", "yes", "no", "offtopic"):
            return [self._send(c, "ack")]
        if intent == "human":
            return self._handoff(c, "customer asked for a person")
        if intent in ("rto", "prepaid", "reattempt", "address"):
            allowed = brand_cfg(c["brand"])["actions"]
            if intent not in allowed:
                return self._handoff(c, f"{intent} not enabled for brand")
        if intent == "rto":
            return self._propose(c, "rto", {"reason": "customer declined on chat"}, "confirm_rto")
        if intent == "prepaid":
            return self._propose(c, "prepaid", {"mode": "prepaid"}, "confirm_prepaid", amount=c["amount"])
        if intent == "address":
            return self._address(c, u)
        if intent == "reattempt":
            return self._reattempt(c, u)
        if intent == "offtopic":
            return [self._send(c, "redirect")]
        if (nlu.is_yes(low) or intent == "yes") and c["reason"] != "ADDRESS_ISSUE":
            return self._reattempt(c, u)
        if nlu.is_no(low) and c["reason"] == "CUSTOMER_REFUSED":
            return self._propose(c, "rto", {"reason": "customer refused"}, "confirm_rto")
        c["unclear"] += 1
        if c["unclear"] >= 3:
            return self._handoff(c, "could not understand customer")
        return [self._send(c, "unclear")]

    def _propose(self, c, action, body, key, **kw):
        c["pending"], c["asking"] = {"action": action, "body": body}, None
        self._state(c, "confirm")
        return [self._send(c, key, **kw)]

    def _reattempt(self, c, u):
        slots, options = c["slots"], ", ".join(fmt(d) for d in valid_dates())
        if c["state"] == "confirm": self._state(c, "open")
        c["asking"] = None
        if u["day"]:
            if u["day"] not in valid_dates():
                slots.pop("date", None)
                if u["slot"]: slots["slot"] = u["slot"]
                return [self._send(c, "bad_date", date=fmt(u["day"]), options=options)]
            slots["date"] = u["day"].isoformat()
        if u["slot"]: slots["slot"] = u["slot"]
        chosen = next((d for d in valid_dates() if d.isoformat() == slots.get("date")), None)
        if not chosen:
            return [self._send(c, "ask_day", options=options)]
        if not slots.get("slot"):
            return [self._send(c, "ask_slot", date=fmt(chosen))]
        body = {"date": slots["date"], "slot": slots["slot"], "note": "confirmed by customer on chat"}
        name = SLOTS[c["lang"]][SLOTS["en"].index(slots["slot"])]
        return self._propose(c, "reattempt", body, "confirm_reattempt", date=fmt(chosen), slot=name)

    def _fills_address(self, c, text, u):
        """A bare reply to a specific question ('SBI ATM', 'no', 'Flat 2, MG Road')."""
        a, asking = u["addr"], c["asking"]
        if a["pincode"]: return True
        if asking == "landmark":
            bare = text.strip(" .।")
            if nlu.has(bare.lower(), r"no|none|nahi|nahin", ("नहीं", "இல்லை")): a["landmark"] = ""
            else: a["landmark"] = a["landmark"] or bare[:80]
            return True
        if asking in ("line1", "address") and any(ch.isdigit() for ch in text) and len(text) > 6 and not u["day"]:
            a["line1"] = a["line1"] or text.strip(" .।")[:200]
            return True
        return False

    def _address(self, c, u):
        a, slots = u["addr"], c["slots"]
        if c["state"] == "confirm": self._state(c, "open")
        for k in ("line1", "landmark", "pincode"):
            if a[k] is not None: slots[k] = a[k]
        pin = slots.get("pincode")
        if a["pincode"] and (len(pin) != 6 or not self.tms_for(c["tenant"]).serviceable(pin)):
            slots.pop("pincode"); c["asking"] = "pincode"
            self.store.event(c, "pincode_rejected")
            return [self._send(c, "bad_pincode", pin=pin)]
        for field, key in (("line1", "ask_line1"), ("pincode", "ask_pincode"), ("landmark", "ask_landmark")):
            if field not in slots:
                if len(slots) == 0:
                    c["asking"] = "address"
                    return [self._send(c, "ask_address")]
                c["asking"] = field
                return [self._send(c, key)]
        body = {"line1": slots["line1"], "landmark": slots["landmark"], "city": c["city"], "pincode": slots["pincode"]}
        shown = ", ".join(x for x in (body["line1"], body["landmark"], body["city"], body["pincode"]) if x)
        return self._propose(c, "address", body, "confirm_address", address=shown)

    # ---------- writes ----------
    def _commit(self, c, action, body):
        tms, t, ndr = self.tms_for(c["tenant"]), c["tenant"], c["ndr_id"]
        booked = False
        if action == "reattempt":
            try:
                booked = "reattempt" in tms.shipment_status(c["awb"]).lower()
            except TMSUnavailable:
                pass  # our ledger still guards against our own duplicates
        with self.write_lock:  # check-then-insert must be atomic across conversations for one NDR
            rows = {r["action"]: r for r in self.store.q("SELECT * FROM ledger WHERE tenant=? AND ndr_id=?", t, ndr)}
            prior = rows.get(action)
            if prior and json.loads(prior["body"]) != body:
                return self._handoff(c, f"change requested after {action} was already sent")
            if (action == "rto" and set(rows) - {"rto", "opt_out"}) or (action != "rto" and "rto" in rows):
                return self._handoff(c, "conflicts with an earlier write")
            if prior and prior["status"] == "done":
                return self._finish(c, action, body)
            if not prior:
                if booked:
                    return self._handoff(c, "shipment already has a re-attempt")
                self.store.q("INSERT INTO ledger VALUES(?,?,?,?,?,?,?,?)", t, ndr, action, json.dumps(body),
                             "pending", c["awb"], c["id"], time.time())
        try:
            self._write(tms, c["awb"], ndr, action, body)
        except TMSRejected as e:
            self.store.q("DELETE FROM ledger WHERE tenant=? AND ndr_id=? AND action=?", t, ndr, action)
            return self._handoff(c, f"TMS rejected {action} ({e.status})")
        except TMSUnavailable:
            self.store.event(c, "write_pending", action)
            self._state(c, "pending")
            return [self._send(c, "processing")]
        return self._finish(c, action, body)

    def _write(self, tms, awb, ndr_id, action, body):
        tms.write(awb, action, body, idempotency_key(tms.tenant, ndr_id, action, body))
        self.store.q("UPDATE ledger SET status='done', updated=? WHERE tenant=? AND ndr_id=? AND action=?",
                     time.time(), tms.tenant, ndr_id, action)

    def _finish(self, c, action, body):
        self.store.event(c, "tms_write", action)
        c["pending"], c["slots"], c["asking"] = None, {}, None
        self._state(c, "done", action)
        kw = {}
        if action == "reattempt":
            d = today().fromisoformat(body["date"])
            kw = {"date": fmt(d), "slot": SLOTS[c["lang"]][SLOTS["en"].index(body["slot"])]}
        return [self._send(c, "done_" + action, **kw)]

    def _opt_out(self, c):
        # Local block first: even if the TMS is down we never message this number again.
        self.store.q("INSERT OR IGNORE INTO optout VALUES(?,?)", c["phone_hash"], time.time())
        self.store.q("INSERT OR IGNORE INTO ledger VALUES(?,?,?,?,?,?,?,?)", c["tenant"], c["ndr_id"], "opt_out",
                     "{}", "pending", c["awb"], c["id"], time.time())
        self._state(c, "opted_out", "opt_out")
        msg = self._send(c, "opted_out")  # one confirmation, then silence
        try:
            self._write(self.tms_for(c["tenant"]), c["awb"], c["ndr_id"], "opt_out", {})
            self.store.event(c, "tms_write", "opt_out")
        except (TMSRejected, TMSUnavailable) as e:
            self.store.event(c, "write_pending", f"opt_out: {e}")
        return [msg]

    # ---------- background ----------
    def reconcile(self, older_than=30):
        """Replay unknown-outcome writes with the SAME body and Idempotency-Key."""
        for r in self.store.q("SELECT * FROM ledger WHERE status='pending' AND updated<?", time.time() - older_than):
            with self.locks[r["conv_id"]]:
                c, body = self.store.load(r["conv_id"]), json.loads(r["body"])
                try:
                    self._write(self.tms_for(r["tenant"]), r["awb"], r["ndr_id"], r["action"], body)
                except TMSUnavailable:
                    self.store.q("UPDATE ledger SET updated=? WHERE conv_id=? AND action=?", time.time(), r["conv_id"], r["action"])
                    continue
                except (TMSRejected, KeyError) as e:
                    self.store.q("UPDATE ledger SET status='failed' WHERE conv_id=? AND action=?", r["conv_id"], r["action"])
                    if r["action"] != "opt_out": self._handoff(c, f"deferred write failed: {e}", tell=False)
                    self.store.save(c); continue
                if c["state"] == "pending": self._finish(c, r["action"], body)
                else: self.store.event(c, "tms_write", r["action"])
                self.store.save(c)

    def tick(self):
        """One reminder, then hand to the desk."""
        wait = float(os.getenv("REMINDER_MINUTES", "30")) * 60
        for snap in self.store.all():
            if snap["state"] not in LIVE: continue
            with self.locks[snap["id"]]:
                c = self.store.load(snap["id"])
                if c["state"] not in LIVE or self.opted_out(c["phone_hash"]): continue
                quiet = time.time() - max(c["last_in"] or 0, c["reminded_at"] or c["last_out"] or c["created"])
                if quiet < wait: continue
                if not c["reminded_at"]:
                    self._send(c, "reminder", brand=c["brand"]); c["reminded_at"] = time.time()
                else:
                    self._handoff(c, "no reply after one reminder", tell=False)
                    c["outcome"] = "no_reply"
                self.store.save(c)
