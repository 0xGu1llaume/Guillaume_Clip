"""SQLite store for proposals, decisions, runs and an audit log.

Proposal ids are deterministic (see match._id), so a re-run recognises findings it has
already seen. Anything approved/applied or rejected is never put back in the queue.
"""
import json
import sqlite3
from datetime import datetime, timezone

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    kind TEXT, category TEXT, title TEXT, confidence TEXT,
    account_id TEXT, slug TEXT,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,          -- pending | applied | rejected | failed | stale | obsolete
    first_seen_run INTEGER, last_seen_run INTEGER,
    created_at TEXT, decided_at TEXT, reviewer_comment TEXT,
    result TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT, summary TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT, proposal_id TEXT, action TEXT, detail TEXT
);
"""

DECIDED = ("applied", "rejected")      # never re-proposed
REOPENABLE = ("pending", "stale", "failed", "obsolete")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class State:
    def __init__(self, path=config.DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # -- runs ------------------------------------------------------------------
    def start_run(self) -> int:
        cur = self.db.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, summary: dict):
        self.db.execute("UPDATE runs SET finished_at=?, summary=? WHERE id=?", (now(), json.dumps(summary), run_id))
        self.db.commit()

    def last_run(self):
        row = self.db.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        return {**dict(row), "summary": json.loads(row["summary"])} if row else None

    # -- proposals -------------------------------------------------------------
    def sync_proposals(self, run_id: int, proposals: list[dict]) -> dict:
        """Insert new findings, refresh open ones, skip decided ones, retire ones that disappeared."""
        counts = {"new": 0, "refreshed": 0, "already_decided": 0, "obsolete": 0}
        seen = set()
        for p in proposals:
            seen.add(p["id"])
            row = self.db.execute("SELECT status FROM proposals WHERE id=?", (p["id"],)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO proposals (id, kind, category, title, confidence, account_id, slug, payload, status,"
                    " first_seen_run, last_seen_run, created_at) VALUES (?,?,?,?,?,?,?,?,'pending',?,?,?)",
                    (p["id"], p["kind"], p["category"], p["title"], p["confidence"], p["account_id"], p["slug"],
                     json.dumps(p), run_id, run_id, now()))
                counts["new"] += 1
            elif row["status"] in DECIDED:
                counts["already_decided"] += 1
            else:
                # Still open: refresh evidence/expected values from today's data and put it back in the queue.
                self.db.execute(
                    "UPDATE proposals SET payload=?, title=?, confidence=?, status='pending', last_seen_run=?, error=NULL"
                    " WHERE id=?", (json.dumps(p), p["title"], p["confidence"], run_id, p["id"]))
                counts["refreshed"] += 1
        # Open proposals that today's run no longer produces: the CRM or website already agrees.
        open_rows = self.db.execute("SELECT id FROM proposals WHERE status IN ('pending','stale','failed')").fetchall()
        for r in open_rows:
            if r["id"] not in seen:
                self.db.execute("UPDATE proposals SET status='obsolete' WHERE id=?", (r["id"],))
                self.log(r["id"], "obsolete", "No longer produced by the pipeline (CRM or website changed)")
                counts["obsolete"] += 1
        self.db.commit()
        return counts

    def get(self, pid: str):
        row = self.db.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        return self._row(row) if row else None

    ORDER = ("ORDER BY CASE category WHEN 'fix' THEN 0 WHEN 'new' THEN 1 WHEN 'duplicate' THEN 2 ELSE 3 END,"
             " CASE kind WHEN 'chow' THEN 0 WHEN 'reparent' THEN 1 ELSE 2 END, title")

    def list(self, status: str | None = None):
        if status and status != "all":
            rows = self.db.execute(f"SELECT * FROM proposals WHERE status=? {self.ORDER}", (status,))
        else:
            rows = self.db.execute(f"SELECT * FROM proposals {self.ORDER}")
        return [self._row(r) for r in rows]

    def counts(self) -> dict:
        return {r["status"]: r["n"] for r in self.db.execute("SELECT status, COUNT(*) n FROM proposals GROUP BY status")}

    def set_status(self, pid: str, status: str, *, result=None, error=None, comment=None):
        self.db.execute(
            "UPDATE proposals SET status=?, decided_at=?, result=COALESCE(?, result), error=?,"
            " reviewer_comment=COALESCE(?, reviewer_comment) WHERE id=?",
            (status, now(), json.dumps(result) if result is not None else None, error, comment, pid))
        self.db.commit()

    def save_result(self, pid: str, result: dict):
        """Persist partial progress (e.g. an account created before a later step failed)."""
        self.db.execute("UPDATE proposals SET result=? WHERE id=?", (json.dumps(result), pid))
        self.db.commit()

    def log(self, pid: str, action: str, detail):
        self.db.execute("INSERT INTO audit (ts, proposal_id, action, detail) VALUES (?,?,?,?)",
                        (now(), pid, action, detail if isinstance(detail, str) else json.dumps(detail)))
        self.db.commit()

    def audit(self, limit=200):
        return [dict(r) for r in self.db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]

    @staticmethod
    def _row(row) -> dict:
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        d["result"] = json.loads(d["result"]) if d.get("result") else None
        return d
