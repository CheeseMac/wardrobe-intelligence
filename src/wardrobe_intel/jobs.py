"""Persistent analysis queue for the local app (SQLite, one worker).

The embedded database allows one writer at a time, so the queue is deliberately
simple: a single-process worker claims one job at a time. Jobs survive restarts
(a job left ``running`` when the process died goes back to ``pending``), are
retried a bounded number of times with the last error kept for the operator,
and analyse nothing more than one staged item per run — the heavy lifting stays
in :mod:`wardrobe_intel.workflow`.

The database file lives in the workspace (``jobs.sqlite3``); it is private
state, like the staged photos themselves.
"""

from __future__ import annotations

import contextlib
import io
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    item_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','running','done','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs(status, id);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class JobQueue:
    """Thread-safe wrapper around the jobs table."""

    def __init__(self, workspace: Path, *, max_attempts: int = 3) -> None:
        self.path = Path(workspace) / "jobs.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_attempts = max_attempts
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock, self.conn:
            self.conn.executescript(SCHEMA)
        self.recover()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def recover(self) -> int:
        """Return jobs interrupted by a restart to the queue."""
        with self._lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE jobs SET status='pending', updated_at=?, "
                "error=COALESCE(error, 'interrupted by a restart') WHERE status='running'",
                (_now(),),
            )
            return cursor.rowcount

    # -- producer side -----------------------------------------------------
    def enqueue(self, kind: str, item_key: str) -> int:
        """Queue one job; an identical pending/running job is reused."""
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT id FROM jobs WHERE kind=? AND item_key=? AND status IN "
                "('pending','running') ORDER BY id LIMIT 1",
                (kind, item_key),
            ).fetchone()
            if row:
                return int(row["id"])
            cursor = self.conn.execute(
                "INSERT INTO jobs(kind,item_key,status,max_attempts,created_at,updated_at) "
                "VALUES (?,?,'pending',?,?,?)",
                (kind, item_key, self.max_attempts, _now(), _now()),
            )
            return int(cursor.lastrowid)

    def retry(self, job_id: int) -> None:
        """Put a finished job back in the queue, resetting its attempt counter."""
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE jobs SET status='pending', attempts=0, error=NULL, updated_at=?, "
                "finished_at=NULL WHERE id=?",
                (_now(), int(job_id)),
            )

    # -- worker side -------------------------------------------------------
    def claim(self) -> dict | None:
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE status='pending' ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            self.conn.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, updated_at=? WHERE id=?",
                (_now(), row["id"]),
            )
            return dict(self.conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())

    def finish(self, job_id: int, error: str | None = None) -> None:
        """Mark a claimed job done, or schedule a retry / mark it failed."""
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT attempts, max_attempts FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            if row is None:
                return
            if error is None:
                self.conn.execute(
                    "UPDATE jobs SET status='done', error=NULL, updated_at=?, finished_at=? "
                    "WHERE id=?",
                    (_now(), _now(), job_id),
                )
                return
            if row["attempts"] < row["max_attempts"]:
                self.conn.execute(
                    "UPDATE jobs SET status='pending', error=?, updated_at=? WHERE id=?",
                    (error[:2000], _now(), job_id),
                )
            else:
                self.conn.execute(
                    "UPDATE jobs SET status='failed', error=?, updated_at=?, finished_at=? "
                    "WHERE id=?",
                    (error[:2000], _now(), _now(), job_id),
                )

    # -- reads -------------------------------------------------------------
    def get(self, job_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        return dict(row) if row else None

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]

    def for_item(self, item_key: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE item_key=? ORDER BY id DESC", (item_key,)
            ).fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            ).fetchall()
        counts = {"pending": 0, "running": 0, "done": 0, "failed": 0}
        for row in rows:
            counts[str(row["status"])] = int(row["n"])
        return counts

    def pending_for(self, item_key: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE item_key=? AND status IN ('pending','running') "
                "ORDER BY id LIMIT 1",
                (item_key,),
            ).fetchone()
        return dict(row) if row else None


class JobWorker:
    """Daemon thread that drains the queue through ``workflow``.

    ``analyze`` is injectable so tests can run the worker without a model.
    """

    def __init__(
        self, queue: JobQueue, workspace: Path, analyze=None, interval: float = 0.5
    ) -> None:
        self.queue = queue
        self.workspace = Path(workspace)
        self.interval = interval
        self.analyze = analyze or self._default
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="wardrobe-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def run_once(self) -> bool:
        """Process at most one job; returns whether a job was handled."""
        job = self.queue.claim()
        if job is None:
            return False
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.analyze(job["kind"], job["item_key"])
        except Exception as error:
            detail = str(error).strip() or type(error).__name__
            tail = output.getvalue().strip().splitlines()[-1:]
            self.queue.finish(job["id"], f"{detail}" + (f" ({tail[0]})" if tail else ""))
        else:
            self.queue.finish(job["id"])
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.interval)

    def _default(self, kind: str, item_key: str) -> None:
        from wardrobe_intel import workflow

        if kind == "analyze":
            code = workflow.analyze(self.workspace, [item_key])
        elif kind == "reanalyze":
            code = workflow.reanalyze(self.workspace, item_key)
        else:
            raise ValueError(f"unknown job kind: {kind}")
        if code:
            raise RuntimeError("analysis reported an error; see the job output")
