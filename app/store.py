"""SQLite store with synthetic shop data. Swap for Azure SQL or Cosmos DB later."""
import hashlib
import hmac
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(
  id TEXT PRIMARY KEY, name TEXT, email TEXT, phone TEXT, address TEXT, marketing INTEGER);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, customer_id TEXT, ordered_on TEXT, item TEXT, total_pence INTEGER,
  status TEXT, delivery_address TEXT, courier_note TEXT);
CREATE TABLE IF NOT EXISTS conversations(
  id TEXT PRIMARY KEY, customer_id TEXT, started_at TEXT);
CREATE TABLE IF NOT EXISTS messages(
  conversation_id TEXT, role TEXT, text TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS privacy_requests(
  id INTEGER PRIMARY KEY, customer_id TEXT, kind TEXT, status TEXT, opened_at TEXT, due_on TEXT);
CREATE TABLE IF NOT EXISTS audit(
  at TEXT, customer_ref TEXT, event TEXT, detail TEXT);
"""


def now():
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, path, audit_key):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete=ON")  # overwrite deleted rows
        self.db.executescript(SCHEMA)
        self._key = audit_key.encode()

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql, *args):
        return next(iter(self.rows(sql, *args)), None)

    def run(self, sql, *args):
        with self.db:
            return self.db.execute(sql, args)

    def ref(self, customer_id):
        """Keyed hash, so the log can be searched without holding the real ID."""
        return hmac.new(self._key, customer_id.encode(), hashlib.sha256).hexdigest()[:16]

    def audit(self, customer_id, event, detail=""):
        """`detail` must never hold personal data: IDs, counts and codes only."""
        self.run("INSERT INTO audit VALUES(?,?,?,?)", now().isoformat(), self.ref(customer_id), event, detail)

    def add_message(self, conversation_id, role, safe_text):
        self.run("INSERT INTO messages VALUES(?,?,?,?)", conversation_id, role, safe_text, now().isoformat())

    def seed(self):
        if self.one("SELECT 1 FROM customers"):
            return
        with self.db:
            self.db.executemany("INSERT INTO customers VALUES(?,?,?,?,?,?)", [
                ("C1", "Amara Osei", "amara@example.com", "07700 900123", "14 Larch Road, Leeds LS1 4AB", 1),
                ("C2", "Tom Weller", "tom@example.com", "07700 900456", "3 Quay Street, Bristol BS1 5TR", 0),
            ])
            self.db.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)", [
                ("ORD-1001", "C1", "2026-12-18", "Walking boots", 8999, "Out for delivery",
                 "14 Larch Road, Leeds LS1 4AB", "If out, call neighbour on 07700 900999"),
                ("ORD-1002", "C1", "2026-11-02", "Rain jacket", 6500, "Delivered",
                 "14 Larch Road, Leeds LS1 4AB", None),
                ("ORD-2001", "C2", "2026-12-20", "Camping stove", 4250, "Packed",
                 "3 Quay Street, Bristol BS1 5TR", None),
            ])
