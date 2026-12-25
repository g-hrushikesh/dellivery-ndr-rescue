"""Local stand-in for the TMS sandbox, built from its docs page. Used by tests, eval and offline demos."""
import json, random, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

class State:
    def __init__(self, ndrs, fail=0.0, lose=0.0, seed=1):
        self.ndrs, self.fail, self.lose, self.rng = ndrs, fail, lose, random.Random(seed)
        self.applied, self.seen = [], set()  # applied = writes that actually took effect

    def serviceable(self, pin): return len(str(pin)) == 6 and str(pin)[:3] in \
        {"400", "110", "560", "302", "411", "641", "226", "500", "600", "800"}

def serve(state, port=0):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def out(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            if state.rng.random() < state.fail: return self.out(500, {})
            u = urlparse(self.path); q = parse_qs(u.query); p = u.path.split("/")
            if u.path == "/v1/ndr":
                rows = [n for n in state.ndrs if "awb" not in q or n["awb"] == q["awb"][0]]
                page = int(q.get("page", ["1"])[0])
                return self.out(200, {"data": rows[(page - 1) * 50:page * 50],
                                      "next_page": page + 1 if page * 50 < len(rows) else None})
            if p[2] == "pincodes": return self.out(200, {"serviceable": state.serviceable(p[3])})
            return self.out(200, {"awb": p[3], "status": "ndr"})
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if state.rng.random() < state.fail: return self.out(500, {})
            key, p = self.headers.get("Idempotency-Key"), self.path.split("/")
            if not key or key not in state.seen:
                state.seen.add(key); state.applied.append((p[3], p[4], body))
            if state.rng.random() < state.lose: return self.out(500, {})  # applied, response lost
            self.out(200, {"ok": True})
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

if __name__ == "__main__":
    import sys, time
    ndrs = [json.loads(l) for l in open(sys.argv[1])]
    serve(State(ndrs, fail=0.1, lose=0.1), 9000)
    print("mock TMS on :9000"); time.sleep(10**9)
