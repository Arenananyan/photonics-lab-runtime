"""Single-writer transactions for the worker and every operator client."""

import json
import sqlite3
import threading
from contextlib import contextmanager


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Store:
    def __init__(self, db):
        self.conn = sqlite3.connect(
            db, isolation_level=None, check_same_thread=False, timeout=10
        )
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.version = 0
        self.conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, run TEXT NOT NULL, at REAL NOT NULL,
            kind TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS events_by_run ON events(run,seq);
        """)

    @contextmanager
    def tx(self):
        with self.lock:
            before = self.conn.total_changes
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            if self.conn.total_changes != before:
                self.version += 1
                self.changed.notify_all()

    def write(self, run):
        self.conn.execute(
            "INSERT INTO runs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
            (run["id"], encode(run)),
        )

    def event(self, rid, at, kind, detail):
        if kind == "conversation" and self.get(rid).get("chat_deleted"):
            raise ValueError("This chat has been deleted.")
        self.conn.execute(
            "INSERT INTO events(run,at,kind,detail) VALUES(?,?,?,?)",
            (rid, at, kind, encode(detail)),
        )

    def clear_conversation(self, rid):
        self.conn.execute("DELETE FROM events WHERE run=? AND kind='conversation'", (rid,))

    def get(self, rid):
        with self.lock:
            row = self.conn.execute(
                "SELECT state FROM runs WHERE id=?", (rid,)
            ).fetchone()
            if not row:
                raise KeyError("Experiment not found")
            return json.loads(row[0])

    def snapshot(self, rid):
        with self.lock:
            run = self.get(rid)
            run["events"] = [
                {"at": t, "kind": k, "detail": json.loads(d)}
                for t, k, d in self.conn.execute(
                    "SELECT at,kind,detail FROM events WHERE run=? ORDER BY seq", (rid,)
                )
            ]
            return run

    def find(self, predicate):
        """Read newest first and stop decoding history as soon as a match is found."""
        with self.lock:
            for (state,) in self.conn.execute("SELECT state FROM runs ORDER BY rowid DESC"):
                run = json.loads(state)
                if predicate(run):
                    return run
        return None

    def runs(self):
        with self.lock:
            return [
                json.loads(r[0])
                for r in self.conn.execute("SELECT state FROM runs ORDER BY rowid DESC")
            ]

    def recent_observations(self, key, limit, rid=None):
        """Read just the newest matching records without decoding the entire journal."""
        with self.lock:
            runs = ([self.get(rid)] if rid else
                    (json.loads(row[0]) for row in self.conn.execute("SELECT state FROM runs ORDER BY rowid DESC")))
            found = []
            for run in runs:
                if run.get("chat_deleted"):
                    continue
                for obs in reversed(run.get("observations", [])):
                    if obs.get(key):
                        found.append((run, obs))
                        if len(found) == limit:
                            return found
            return found

    def recent_events(self, rid, limit, before):
        with self.lock:
            self.get(rid)
            data = self.conn.execute(
                "SELECT seq,at,kind,detail FROM events WHERE run=? AND (? IS NULL OR seq<?) "
                "ORDER BY seq DESC LIMIT ?", (rid, before, before, limit))
            return [{"seq": seq, "at": at, "kind": kind, "detail": json.loads(detail)}
                    for seq, at, kind, detail in data]

    def close(self):
        self.conn.close()
