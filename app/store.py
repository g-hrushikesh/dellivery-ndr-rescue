import json, sqlite3, threading, time

class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS conv(id TEXT PRIMARY KEY, token TEXT UNIQUE, tenant TEXT, awb TEXT, ndr_id TEXT, data TEXT);
          CREATE TABLE IF NOT EXISTS event(seq INTEGER PRIMARY KEY, tenant TEXT, awb TEXT, conv_id TEXT, ts REAL, kind TEXT, text TEXT);
          CREATE TABLE IF NOT EXISTS ledger(tenant TEXT, ndr_id TEXT, action TEXT, body TEXT, status TEXT, awb TEXT,
                 conv_id TEXT, updated REAL, PRIMARY KEY(tenant, ndr_id, action));
          CREATE TABLE IF NOT EXISTS optout(phone_hash TEXT PRIMARY KEY, ts REAL);
          CREATE TABLE IF NOT EXISTS tenant(tenant TEXT PRIMARY KEY, key TEXT);""")

    def q(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def save(self, c):
        self.q("INSERT INTO conv VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
               c["id"], c["token"], c["tenant"], c["awb"], c["ndr_id"], json.dumps(c))

    def load(self, value, by="id"):
        r = self.q(f"SELECT data FROM conv WHERE {'token' if by == 'token' else 'id'}=?", value)
        return json.loads(r[0]["data"]) if r else None

    def all(self):
        return [json.loads(r["data"]) for r in self.q("SELECT data FROM conv")]

    def event(self, c, kind, text=""):
        self.q("INSERT INTO event(tenant,awb,conv_id,ts,kind,text) VALUES(?,?,?,?,?,?)",
               c["tenant"], c["awb"], c["id"], time.time(), kind, text)

    def timeline(self, tenant, awb):
        return [dict(r) for r in self.q("SELECT seq,conv_id,ts,kind,text FROM event WHERE tenant=? AND awb=? ORDER BY seq", tenant, awb)]
