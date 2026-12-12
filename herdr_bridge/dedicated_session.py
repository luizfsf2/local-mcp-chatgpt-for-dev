"""Durable local ownership record. An uncertain turn is never retried."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import sqlite3
from pathlib import Path

from .dedicated_registry import canonical_directory, require
from .dedicated_adapter import native_id
from .dedicated_policy import strict_path


def identity(agent):
    data = [agent.agent_id, str(agent.worktree), agent.branch,
            str(agent.profile), str(agent.artifacts)]
    return hashlib.sha256(json.dumps(data, ensure_ascii=True).encode("ascii")).hexdigest()


class SessionStore:
    def __init__(self, agent):
        root = canonical_directory(str(agent.artifacts))
        state = root / ".pilot-state"
        state.mkdir(exist_ok=True)
        canonical_directory(str(state))
        self.path = state / "session.sqlite3"
        self.identity = identity(agent)
        # These files live in an operator-controlled local directory, not
        # an untrusted artifact supplied by the model.
        for suffix in ("", "-journal", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists() or p.is_symlink():
                strict_path(p)
                require(p.is_file(), "PILOT_STATE_PATH_INVALID")

    @contextmanager
    def transaction(self):
        connection = sqlite3.connect(str(self.path), timeout=3, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS session (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                identity TEXT NOT NULL, phase TEXT NOT NULL,
                thread_id TEXT, run_id TEXT)""")
            connection.execute("INSERT OR IGNORE INTO session VALUES (1, ?, 'idle', NULL, NULL)",
                               (self.identity,))
            row = connection.execute("SELECT identity,phase,thread_id,run_id FROM session").fetchone()
            require(row is not None and row[0] == self.identity, "SESSION_IDENTITY_CHANGED")
            require(row[1] in {"idle", "busy", "blocked", "human_reserved", "human_running", "human_closed"}, "SESSION_STATE_UNKNOWN")
            if row[2] is not None:
                native_id(row[2])
            yield connection, row
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def status(self):
        with self.transaction() as (_, row):
            return {"phase": row[1], "has_thread": row[2] is not None}

    def claim(self, run_id):
        native_id(run_id)
        with self.transaction() as (db, row):
            require(row[1] == "idle", "SESSION_NOT_AVAILABLE")
            db.execute("UPDATE session SET phase='busy',run_id=? WHERE singleton=1", (run_id,))
            return row[2]

    def claimed_thread(self, run_id):
        with self.transaction() as (_, row):
            require(row[1] == "busy" and row[3] == run_id, "SESSION_OWNER_MISMATCH")
            return row[2]

    def remember_thread(self, run_id, thread_id):
        native_id(thread_id)
        with self.transaction() as (db, row):
            require(row[1] == "busy" and row[3] == run_id, "SESSION_OWNER_MISMATCH")
            require(row[2] is None or row[2] == thread_id, "THREAD_ID_MISMATCH")
            db.execute("UPDATE session SET thread_id=? WHERE singleton=1", (thread_id,))

    def finish(self, run_id, *, blocked):
        with self.transaction() as (db, row):
            require(row[1] == "busy" and row[3] == run_id, "SESSION_OWNER_MISMATCH")
            db.execute("UPDATE session SET phase=?,run_id=NULL WHERE singleton=1",
                       ("blocked" if blocked else "idle",))

    def reserve_human(self, lease):
        native_id(lease)
        with self.transaction() as (db, row):
            require(row[1] == "idle", "SESSION_NOT_AVAILABLE")
            require(row[2] is not None, "THREAD_REQUIRED")
            db.execute("UPDATE session SET phase='human_reserved',run_id=? WHERE singleton=1",
                       (lease,))
            return row[2]

    def begin_human(self, lease):
        native_id(lease)
        with self.transaction() as (db, row):
            require(row[1] == "human_reserved" and row[3] == lease
                    and row[2] is not None, "HUMAN_LEASE_MISMATCH")
            db.execute("UPDATE session SET phase='human_running' WHERE singleton=1")
            return row[2]

    def end_human(self, lease):
        with self.transaction() as (db, row):
            require(row[1] == "human_running" and row[3] == lease, "HUMAN_LEASE_MISMATCH")
            db.execute("UPDATE session SET phase='human_closed' WHERE singleton=1")

    def human_reservation(self):
        with self.transaction() as (_, row):
            require(row[1] in {"human_reserved", "human_running", "human_closed"},
                    "HUMAN_LEASE_REQUIRED")
            native_id(row[3])
            return row[1], row[3]

    def release_human(self, phase, lease):
        # A pending launcher may be invalidated, but never release a running
        # CLI on the basis of an inventory snapshot alone.
        require(phase in {"human_reserved", "human_closed"}, "HUMAN_CLI_STILL_RUNNING")
        with self.transaction() as (db, row):
            require(row[1] == phase and row[3] == lease, "HUMAN_LEASE_MISMATCH")
            db.execute("UPDATE session SET phase='idle',run_id=NULL WHERE singleton=1")
