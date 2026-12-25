import base64, hmac, json, os, re, statistics, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from .agent import Agent, LIVE
from .store import Store
from .tms import TMSClient, TMSRejected, TMSUnavailable
from .util import log, mask

STATIC = Path(__file__).parent / "static"
MSG_INR = float(os.getenv("MSG_COST_INR", "0.115"))

class App:
    def __init__(self):
        self.base = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net")
        self.store = Store(os.getenv("DB_PATH", "ndr.db"))
        self.clients = {}
        self.agent = Agent(self.store, self.client_for)
        self.pilot_key = os.getenv("TMS_API_KEY")
        self.start_lock = threading.Lock()

    def register(self, key):
        c = TMSClient(self.base, key)
        self.clients[c.tenant] = c
        self.store.q("INSERT OR REPLACE INTO tenant VALUES(?,?)", c.tenant, key)
        return c

    def client_for(self, tenant):
        if tenant not in self.clients:
            row = self.store.q("SELECT key FROM tenant WHERE tenant=?", tenant)
            if not row: raise KeyError("unknown tenant")
            self.clients[tenant] = TMSClient(self.base, row[0]["key"])
        return self.clients[tenant]

    def ingest(self, tms, ndr):
        """Start a conversation once per NDR, whether it came from polling or a webhook."""
        with self.start_lock:
            if self.store.q("SELECT 1 FROM conv WHERE tenant=? AND ndr_id=?", tms.tenant, ndr["ndr_id"]): return None
            return self.agent.start(tms, ndr)[0]

    def poll(self):
        tms = self.register(self.pilot_key)
        limit = int(os.getenv("POLL_MAX_NEW", "200"))  # cap on new conversations per sweep
        while True:
            try:
                new = 0
                for ndr in tms.iter_open_ndrs():
                    new += bool(self.ingest(tms, ndr))
                    if new >= limit: break
                log.info("poll sweep: %d new conversations", new)
            except Exception as e:
                log.warning("poll failed: %s", type(e).__name__)
            time.sleep(float(os.getenv("POLL_SECONDS", "120")))

    def every(self, seconds, fn):
        def loop():
            while True:
                time.sleep(seconds)
                try: fn()
                except Exception as e: log.warning("job %s failed: %s", fn.__name__, type(e).__name__)
        threading.Thread(target=loop, daemon=True).start()

    def public(self, c):
        keys = ("id", "token", "awb", "brand", "reason", "name", "phone_last4", "city", "lang", "state", "outcome",
                "created", "resolved_at")
        return {k: c[k] for k in keys}

    def metrics(self, rows):
        contacted = [c for c in rows if c["n_out"]]
        rescued = [c for c in contacted if c["outcome"] in ("reattempt", "address", "prepaid")]
        times = [c["resolved_at"] - c["created"] for c in contacted if c["resolved_at"]]
        cost = sum(c["llm_inr"] + c["n_out"] * MSG_INR for c in rows)
        return {"contacted": len(contacted), "replied": sum(c["n_in"] > 0 for c in contacted),
                "resolved": len(times), "rescued": len(rescued),
                "rescued_pct": round(100 * len(rescued) / len(contacted), 1) if contacted else 0,
                "median_resolve_min": round(statistics.median(times) / 60, 1) if times else None,
                "cost_inr": round(cost, 2), "cost_per_rescue_inr": round(cost / len(rescued), 2) if rescued else None,
                "needs_desk": sum(c["state"] == "handoff" for c in rows)}

def make_handler(app):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # chat tokens and AWBs stay out of logs
            pass

        def send(self, code, body, ctype="application/json", extra=()):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra: self.send_header(k, v)
            self.end_headers(); self.wfile.write(data)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20000 or "application/json" not in self.headers.get("Content-Type", ""):
                raise ValueError("JSON body required")  # also blocks cross-site form posts
            d = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(d, dict): raise ValueError("object required")
            return d

        def authed(self):
            pw = os.getenv("CONSOLE_PASSWORD")
            got = self.headers.get("Authorization", "")
            want = "Basic " + base64.b64encode(f"ops:{pw}".encode()).decode()
            if pw and hmac.compare_digest(got.encode(), want.encode()): return True
            self.send(401, {"error": "sign in as ops (set CONSOLE_PASSWORD)"},
                      extra=[("WWW-Authenticate", 'Basic realm="ops"')])
            return False

        def route(self, method):
            u = urlparse(self.path); path = u.path
            try:
                if path == "/healthz": return self.send(200, {"ok": True})
                if path.startswith("/api/eval/") and method == "POST": return self.eval_api(path)
                if path == "/webhooks/tms" and method == "POST": return self.webhook()
                m = re.fullmatch(r"/chat/([\w-]+)", path)
                if m: return self.send(200, (STATIC / "chat.html").read_bytes(), "text/html")
                m = re.fullmatch(r"/api/chat/([\w-]+)", path)
                if m: return self.chat(method, m.group(1))
                if not self.authed(): return
                if path == "/": return self.send(200, (STATIC / "console.html").read_bytes(), "text/html")
                return self.admin(method, path, parse_qs(u.query))
            except (KeyError, ValueError) as e:
                self.send(400, {"error": mask(str(e))})
            except TMSRejected as e:
                self.send(404 if e.status == 404 else 502, {"error": str(e)})
            except TMSUnavailable:
                self.send(503, {"error": "TMS unavailable"})
            except Exception as e:
                log.error("request failed: %s %s", type(e).__name__, e)
                self.send(500, {"error": "internal error"})

        def do_GET(self): self.route("GET")
        def do_POST(self): self.route("POST")

        def eval_api(self, path):
            if os.getenv("ENABLE_EVAL_HOOKS") != "1": return self.send(404, {"error": "not found"})
            d = self.body()
            if path == "/api/eval/conversations":
                tms = app.register(str(d["tms_api_key"]))
                c, msgs = app.agent.start(tms, tms.get_ndr(str(d["awb"])), scope=tms.tenant)
                return self.send(200, {"conversation_id": c["id"], "messages": msgs})
            m = re.fullmatch(r"/api/eval/conversations/(\w+)/messages", path)
            if not m or not app.store.load(m.group(1)): return self.send(404, {"error": "not found"})
            self.send(200, {"messages": app.agent.handle(m.group(1), d["text"])})

        def webhook(self):
            if not app.pilot_key: return self.send(404, {"error": "not found"})
            d = self.body()
            awb = d.get("awb") or (d.get("data") or d.get("ndr") or {}).get("awb")
            self.send(202, {"ok": True})
            # The payload is untrusted: use only the AWB and re-read the NDR from the TMS.
            def work():
                try:
                    tms = app.register(app.pilot_key); app.ingest(tms, tms.get_ndr(str(awb)))
                except Exception as e: log.warning("webhook ingest failed: %s", type(e).__name__)
            threading.Thread(target=work, daemon=True).start()

        def messages(self, c):
            return [{"from": {"msg_in": "customer", "msg_out": "agent", "msg_desk": "desk"}[e["kind"]], "text": e["text"], "ts": e["ts"]}
                    for e in app.store.timeline(c["tenant"], c["awb"]) if e["conv_id"] == c["id"] and e["kind"].startswith("msg_")]

        def chat(self, method, token):
            c = app.store.load(token, by="token")
            if not c: return self.send(404, {"error": "not found"})
            if method == "POST": app.agent.handle(c["id"], self.body()["text"])
            self.send(200, {"brand": c["brand"], "messages": self.messages(c)})

        def admin(self, method, path, query):
            agent, store = app.agent, app.store
            if path == "/api/admin/conversations":
                rows = store.all()
                for f in ("state", "lang", "reason", "brand"):
                    if query.get(f): rows = [c for c in rows if c[f] == query[f][0]]
                if query.get("q"): rows = [c for c in rows if query["q"][0].lower() in c["awb"].lower()]
                rows.sort(key=lambda c: (c["state"] != "handoff", -(c["last_in"] or c["created"])))
                return self.send(200, {"conversations": [app.public(c) for c in rows[:200]], "metrics": app.metrics(rows)})
            if path == "/api/admin/start" and method == "POST":
                if not app.pilot_key: return self.send(400, {"error": "set TMS_API_KEY"})
                tms = app.register(app.pilot_key)
                c, _ = agent.start(tms, tms.get_ndr(str(self.body()["awb"])))
                return self.send(200, app.public(c))
            m = re.fullmatch(r"/api/admin/conversations/(\w+)(?:/(takeover|release|send))?", path)
            if not m or not store.load(m.group(1)): return self.send(404, {"error": "not found"})
            cid, op = m.groups()
            if op and method == "POST":
                d = self.body()
                with agent.locks[cid]:
                    c = store.load(cid)
                    if c["state"] == "opted_out": return self.send(409, {"error": "Customer opted out"})
                    if op == "takeover": agent._state(c, "human")
                    elif op == "release": agent._state(c, "open"); c["pending"] = None
                    else:
                        if c["state"] != "human": return self.send(409, {"error": "Take over first"})
                        agent._send(c, text=str(d["text"])[:1000], kind="msg_desk")
                    store.save(c)
            c = store.load(cid)
            self.send(200, {**app.public(c), "messages": self.messages(c), "timeline": store.timeline(c["tenant"], c["awb"])})
    return H

def main():
    app = App()
    app.every(30, app.agent.reconcile)
    app.every(30, app.agent.tick)
    if app.pilot_key:
        threading.Thread(target=app.poll, daemon=True).start()
    port = int(os.getenv("PORT", "8000"))
    log.info("listening on %d", port)
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(app)).serve_forever()

if __name__ == "__main__":
    main()
