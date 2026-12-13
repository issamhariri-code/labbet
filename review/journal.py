"""Append-only local research receipts. One database per frozen experiment."""
from contextlib import closing
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import sqlite3


def encode(value):
    def scalar(item):
        if isinstance(item, date):
            return item.isoformat()
        if isinstance(item, Decimal) and item.is_finite():
            return str(item)
        raise TypeError("Unsupported evidence value")

    return json.dumps(value, default=scalar, allow_nan=False, sort_keys=True, separators=(",", ":"))


class Journal:
    def __init__(self, path, scope):
        self.path = path
        self.scope = encode(scope)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS scope (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT, key TEXT, body TEXT NOT NULL, "
                       "digest TEXT NOT NULL, PRIMARY KEY(kind,key)) WITHOUT ROWID")
            db.execute("INSERT OR IGNORE INTO scope VALUES(1,?)", (self.scope,))
            self._check(db)

    def _check(self, db):
        if db.execute("SELECT body FROM scope WHERE id=1").fetchone() != (self.scope,):
            raise ValueError("experiment_scope_changed")

    def _digest(self, kind, key, body):
        return sha256(encode([self.scope, kind, key, body]).encode()).hexdigest()

    def append(self, kind, key, payload):
        body = encode(payload)
        digest = self._digest(kind, key, body)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._check(db)
            result = db.execute("INSERT INTO records VALUES(?,?,?,?) ON CONFLICT(kind,key) DO NOTHING",
                                (kind, key, body, digest))
            if result.rowcount:
                return True
            if db.execute("SELECT body,digest FROM records WHERE kind=? AND key=?",
                          (kind, key)).fetchone() != (body, digest):
                raise ValueError("conflicting_receipt")
            return False

    def records(self, kind):
        with closing(sqlite3.connect(self.path)) as db:
            self._check(db)
            rows = db.execute("SELECT key,body,digest FROM records WHERE kind=? ORDER BY key", (kind,))
            result = {}
            for key, body, digest in rows:
                if self._digest(kind, key, body) != digest:
                    raise ValueError("damaged_receipt")
                result[key] = json.loads(body)
            return result
