"""RUN THIS FIRST. Checks the assumed response shapes against the real sandbox and drives one write twice.
Usage: python scripts/smoke_sandbox.py"""
import json, sys, urllib.request
sys.path.insert(0, ".")
from app.tms import TMSClient, idempotency_key
from app.util import mask, today
from datetime import timedelta

BASE = "https://d2fx6o52qv8n2b.cloudfront.net"
req = urllib.request.Request(BASE + "/v1/sandbox/tenants", json.dumps({"name": "smoke"}).encode(),
                             {"Content-Type": "application/json", "User-Agent": "ndr-rescue/1.0"})
tenant = json.load(urllib.request.urlopen(req, timeout=20))
print("tenant response fields:", list(tenant))
key = next((tenant[k] for k in ("api_key", "key", "token", "apiKey") if k in tenant), None) or input("Paste the key: ")
t = TMSClient(BASE, key)

def show(label, value): print(f"\n== {label}\n{mask(json.dumps(value), min_digits=8)[:1200]}")

page = t._request("GET", "/v1/ndr?status=open&page=1&per_page=2"); show("ndr page", page)
rows = t._rows(page); assert rows and rows[0]["awb"] and rows[0]["ndr_id"], "adjust TMSClient._rows"
awb = rows[0]["awb"]
assert t.get_ndr(awb)["awb"] == awb
show("shipment before", t._request("GET", f"/v1/shipments/{awb}"))
show("pincode 400001", t._request("GET", "/v1/pincodes/400001"))
print("serviceable(999999) should be False:", t.serviceable("999999"))
d = next(x for x in (today() + timedelta(i) for i in range(1, 4)) if x.weekday() != 6)
body = {"date": d.isoformat(), "slot": "evening", "note": "smoke test"}
idem = idempotency_key(t.tenant, rows[0]["ndr_id"], "reattempt", body)
for i in (1, 2): show(f"reattempt call {i} (same Idempotency-Key)", t.write(awb, "reattempt", body, idem))
show("shipment after: expect exactly ONE re-attempt", t._request("GET", f"/v1/shipments/{awb}"))
