"""TMS client: per-key rate limit, retries with backoff, pagination, idempotent writes."""
import json, random, threading, time, urllib.error, urllib.parse, urllib.request
from collections import deque
from .util import log, sha

class TMSRejected(Exception):
    """A 4xx: the TMS refused. Retrying will not help."""
    def __init__(self, status): super().__init__(f"TMS rejected ({status})"); self.status = status

class TMSUnavailable(Exception):
    """Retries exhausted. For a write, the outcome is UNKNOWN (it may have succeeded)."""

class RateLimiter:
    def __init__(self, limit=29, window=60.0):
        self.limit, self.window, self.hits, self.lock = limit, window, deque(), threading.Lock()
    def acquire(self, low_priority=False, deadline=None):
        cap = self.limit // 2 if low_priority else self.limit  # polling leaves room for writes
        while True:
            with self.lock:
                now = time.monotonic()
                while self.hits and now - self.hits[0] >= self.window: self.hits.popleft()
                if len(self.hits) < cap:
                    self.hits.append(now); return
                wait = self.window - (now - self.hits[0]) + 0.05
            if deadline and time.monotonic() + wait > deadline:
                raise TMSUnavailable("rate limit budget exhausted")
            time.sleep(min(wait, 2))

_limiters, _limiters_lock = {}, threading.Lock()

def idempotency_key(tenant, ndr_id, action, body):
    """Deterministic, so a retry after a crash or restart reuses the same key."""
    return sha("|".join([tenant, ndr_id, action, json.dumps(body, sort_keys=True)]))

class TMSClient:
    def __init__(self, base, key, attempts=6, backoff=0.5, timeout=10, budget=75):
        self.base, self.key = base.rstrip("/"), key
        self.attempts, self.backoff, self.timeout, self.budget = attempts, backoff, timeout, budget
        self.tenant = sha(key)[:16]
        with _limiters_lock:
            self.limiter = _limiters.setdefault((self.base, self.tenant), RateLimiter())

    def _request(self, method, path, body=None, idem=None, low=False):
        deadline, last = time.monotonic() + self.budget, "no attempt"
        for n in range(self.attempts):
            self.limiter.acquire(low, deadline)
            headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                       "User-Agent": "ndr-rescue/1.0"}
            if idem: headers["Idempotency-Key"] = idem
            req = urllib.request.Request(self.base + path, method=method, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
            delay = min(self.backoff * 2 ** n, 8) * (0.5 + random.random() / 2)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    delay = float(e.headers.get("Retry-After") or delay)
                elif e.code < 500 and e.code != 408:
                    raise TMSRejected(e.code)
                last = f"HTTP {e.code}"
            except (OSError, ValueError, http_errors) as e:  # timeout, reset, truncated body
                last = type(e).__name__
            log.warning("TMS %s %s attempt %d failed: %s", method, path.split("?")[0], n + 1, last)
            if time.monotonic() + delay > deadline: break
            time.sleep(delay)
        raise TMSUnavailable(last)

    @staticmethod
    def _rows(data):
        if isinstance(data, list): return data
        if data.get("awb"): return [data]
        return next((v for v in data.values() if isinstance(v, list)), [])

    def get_ndr(self, awb):
        rows = self._rows(self._request("GET", "/v1/ndr?" + urllib.parse.urlencode({"awb": awb})))
        rows = [r for r in rows if r.get("awb") == awb]
        if not rows: raise TMSRejected(404)
        return max(rows, key=lambda r: r.get("attempted_at", ""))

    def iter_open_ndrs(self):
        page = 1
        while page:
            data = self._request("GET", f"/v1/ndr?status=open&page={page}&per_page=50", low=True)
            yield from self._rows(data)
            page = data.get("next_page") if isinstance(data, dict) else None

    def shipment_status(self, awb):
        d = self._request("GET", f"/v1/shipments/{urllib.parse.quote(awb)}")
        return str(d.get("status") or (d.get("shipment") or {}).get("status") or "")

    def opted_out(self, awb):
        return bool(self._request("GET", f"/v1/shipments/{urllib.parse.quote(awb)}").get("opted_out"))

    def serviceable(self, pincode):
        try:
            d = self._request("GET", f"/v1/pincodes/{int(pincode)}")
        except TMSRejected as e:
            if e.status in (400, 404, 422): return False
            raise
        return bool(d.get("serviceable", True))

    PATHS = {"reattempt": "reattempt", "address": "address", "prepaid": "payment-mode",
             "rto": "rto", "opt_out": "opt-out"}

    def write(self, awb, action, body, idem):
        return self._request("POST", f"/v1/shipments/{urllib.parse.quote(awb)}/{self.PATHS[action]}", body, idem)

import http.client
http_errors = http.client.HTTPException
