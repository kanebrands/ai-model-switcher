"""Durable, owner-scoped jobs for CPU and GPU media tasks."""
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid


CPU_KINDS = frozenset({"pdf", "ocr", "transcription", "speech", "audio_model_install"})
GPU_KINDS = frozenset({"image", "image_edit", "video"})
KINDS = CPU_KINDS | GPU_KINDS


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class JobStore:
    def __init__(self, db_path, artifact_dir):
        self.db_path = str(db_path)
        self.artifact_dir = Path(artifact_dir)
        self.artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.artifact_dir.chmod(0o700)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                started_at TEXT, completed_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL, request_json TEXT NOT NULL, input_name TEXT,
                result_name TEXT, result_type TEXT, result_json TEXT, error TEXT,
                backend_ref TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_pending ON jobs(status,kind,created_at)")
            cancelled_on_restart = [row[0] for row in db.execute(
                "SELECT id FROM jobs WHERE status='cancel_requested'")]
            # A single worker process owns this database. On restart, resume unfinished work.
            db.execute("UPDATE jobs SET status='queued', stage='resuming after worker restart', "
                       "updated_at=? WHERE status='running'", (utc_now(),))
            db.execute("UPDATE jobs SET status='cancelled', stage='cancelled during worker restart', "
                       "completed_at=?, updated_at=? WHERE status='cancel_requested'", (utc_now(), utc_now()))
        for ident in cancelled_on_restart:
            (self.artifact_dir / (ident + ".input")).unlink(missing_ok=True)
            (self.artifact_dir / (ident + ".result")).unlink(missing_ok=True)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def _save_file(self, name, payload):
        target = self.artifact_dir / name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    def submit(self, owner, kind, request, payload=b""):
        if kind not in KINDS or not owner or not isinstance(request, dict):
            raise ValueError("Invalid job")
        if not isinstance(payload, bytes):
            raise ValueError("Job input must be bytes")
        ident = str(uuid.uuid4())
        input_name = ident + ".input" if payload else None
        if input_name:
            self._save_file(input_name, payload)
        now = utc_now()
        try:
            with self.connect() as db:
                db.execute("""INSERT INTO jobs
                    (id,owner,kind,status,created_at,updated_at,stage,request_json,input_name)
                    VALUES(?,?,?,'queued',?,?,'waiting',?,?)""",
                    (ident, owner, kind, now, now, json.dumps(request), input_name))
        except BaseException:
            if input_name:
                (self.artifact_dir / input_name).unlink(missing_ok=True)
            raise
        return self.get(ident, owner)

    def get(self, ident, owner=None):
        try:
            valid = isinstance(ident, str) and uuid.UUID(ident).version == 4
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Invalid job ID")
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row or (owner is not None and row["owner"] != owner):
            return None
        value = dict(row)
        value["request"] = json.loads(value.pop("request_json"))
        value["result"] = json.loads(value.pop("result_json")) if value.get("result_json") else None
        return value

    def active(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,kind,status,stage,created_at,started_at,backend_ref FROM jobs "
                "WHERE status IN ('queued','running','cancel_requested') ORDER BY rowid")]

    def cancel(self, ident):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,backend_ref FROM jobs WHERE id=?", (ident,)).fetchone()
            if not row or row["status"] not in ("queued", "running", "cancel_requested"):
                return None
            status = "cancelled" if row["status"] == "queued" else "cancel_requested"
            db.execute("UPDATE jobs SET status=?,stage=?,updated_at=?,completed_at=? WHERE id=?",
                       (status, "cancelled before starting" if status == "cancelled" else "cancellation requested",
                        utc_now(), utc_now() if status == "cancelled" else None, ident))
        if status == "cancelled":
            (self.artifact_dir / (ident + ".input")).unlink(missing_ok=True)
        return {"status": status, "backend_ref": row["backend_ref"]}

    def cancel_requested(self, ident):
        with self.connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (ident,)).fetchone()
        return bool(row and row["status"] in ("cancel_requested", "cancelled"))

    def mark_cancelled(self, ident):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='cancelled',stage='cancelled',completed_at=?,updated_at=? "
                       "WHERE id=? AND status IN ('running','cancel_requested')", (utc_now(), utc_now(), ident))
        (self.artifact_dir / (ident + ".input")).unlink(missing_ok=True)
        (self.artifact_dir / (ident + ".result")).unlink(missing_ok=True)

    def claim(self, kinds):
        if not kinds or not set(kinds) <= KINDS:
            raise ValueError("Invalid job kinds")
        placeholders = ",".join("?" for _ in kinds)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT id FROM jobs WHERE status='queued' AND kind IN ({placeholders}) "
                             "ORDER BY rowid LIMIT 1", tuple(kinds)).fetchone()
            if row:
                db.execute("UPDATE jobs SET status='running', stage='starting', started_at=COALESCE(started_at,?), "
                           "updated_at=?, attempts=attempts+1 WHERE id=?", (utc_now(), utc_now(), row["id"]))
        return self.get(row["id"]) if row else None

    def update(self, ident, **values):
        allowed = {"stage", "backend_ref", "status", "result_name", "result_type", "result_json", "error", "completed_at"}
        if not values or set(values) - allowed:
            raise ValueError("Invalid job update")
        values["updated_at"] = utc_now()
        columns = ",".join(f"{name}=?" for name in values)
        with self.connect() as db:
            db.execute(f"UPDATE jobs SET {columns} WHERE id=?", (*values.values(), ident))

    def complete(self, ident, result=None, artifact=None, content_type=None):
        if self.cancel_requested(ident):
            self.mark_cancelled(ident)
            return
        name = ident + ".result" if artifact is not None else None
        if name:
            (self.artifact_dir / name).unlink(missing_ok=True)
            self._save_file(name, artifact)
        with self.connect() as db:
            changed = db.execute("UPDATE jobs SET status='completed',stage='ready',completed_at=?,updated_at=?,"
                                 "result_name=?,result_type=?,result_json=? WHERE id=? AND status IN ('running','queued')",
                                 (utc_now(), utc_now(), name, content_type,
                                  json.dumps(result) if result is not None else None, ident)).rowcount
        if not changed:
            if name:
                (self.artifact_dir / name).unlink(missing_ok=True)
            self.mark_cancelled(ident)
        input_name = ident + ".input"
        (self.artifact_dir / input_name).unlink(missing_ok=True)

    def fail(self, ident, reason):
        if self.cancel_requested(ident):
            self.mark_cancelled(ident)
            return
        with self.connect() as db:
            changed = db.execute("UPDATE jobs SET status='failed',stage='failed',completed_at=?,updated_at=?,error=? "
                                 "WHERE id=? AND status='running'",
                                 (utc_now(), utc_now(), str(reason)[:500], ident)).rowcount
        if not changed:
            self.mark_cancelled(ident)
        (self.artifact_dir / (ident + ".input")).unlink(missing_ok=True)

    def artifact(self, job):
        name = job.get("result_name")
        if name != job["id"] + ".result":
            return None
        return (self.artifact_dir / name).read_bytes()

    def input(self, job):
        if job.get("input_name") != job["id"] + ".input":
            return b""
        return (self.artifact_dir / job["input_name"]).read_bytes()

    def list(self, owner, limit=50):
        with self.connect() as db:
            rows = db.execute("SELECT id FROM jobs WHERE owner=? ORDER BY rowid DESC LIMIT ?",
                              (owner, min(max(int(limit), 1), 100))).fetchall()
        return [self.get(row["id"], owner) for row in rows]


class PrivateJobStore:
    """Ephemeral jobs: no database rows, upload files, result files, or history list."""

    def __init__(self, ttl_seconds=900, max_jobs=4):
        self.ttl_seconds = ttl_seconds
        self.max_jobs = max_jobs
        self.lock = threading.RLock()
        self.jobs = {}

    def _purge(self):
        cutoff = time.monotonic() - self.ttl_seconds
        for ident, row in list(self.jobs.items()):
            if row["status"] in ("completed", "failed", "cancelled") and row["finished_mono"] < cutoff:
                del self.jobs[ident]

    def submit(self, owner, kind, request, payload=b""):
        if kind not in KINDS or not owner or not isinstance(request, dict) or not isinstance(payload, bytes):
            raise ValueError("Invalid private job")
        ident = str(uuid.uuid4())
        now = utc_now()
        with self.lock:
            self._purge()
            if len(self.jobs) >= self.max_jobs:
                raise ValueError("Private job capacity reached; retrieve or discard an earlier result")
            self.jobs[ident] = {"id": ident, "owner": owner, "kind": kind, "status": "queued",
                                "created_at": now, "updated_at": now, "started_at": None,
                                "completed_at": None, "attempts": 0, "stage": "waiting",
                                "request": dict(request), "payload": payload, "result": None,
                                "artifact_data": None, "result_name": None, "result_type": None,
                                "error": None, "backend_ref": None, "finished_mono": None}
            return self.get(ident, owner)

    def get(self, ident, owner=None):
        with self.lock:
            self._purge()
            row = self.jobs.get(ident)
            if row is None or owner is not None and row["owner"] != owner:
                return None
            return dict(row)

    def active(self):
        with self.lock:
            self._purge()
            return [{key: row[key] for key in ("id", "kind", "status", "stage", "created_at", "started_at", "backend_ref")}
                    for row in self.jobs.values() if row["status"] in ("queued", "running", "cancel_requested")]

    def cancel(self, ident):
        with self.lock:
            row = self.jobs.get(ident)
            if row is None or row["status"] not in ("queued", "running", "cancel_requested"):
                return None
            row["status"] = "cancelled" if row["status"] == "queued" else "cancel_requested"
            row["stage"] = "cancelled before starting" if row["status"] == "cancelled" else "cancellation requested"
            row["updated_at"] = utc_now()
            if row["status"] == "cancelled":
                row.update(request={}, payload=b"", completed_at=utc_now(), finished_mono=time.monotonic())
            return {"status": row["status"], "backend_ref": row["backend_ref"]}

    def cancel_requested(self, ident):
        with self.lock:
            row = self.jobs.get(ident)
            return bool(row and row["status"] in ("cancel_requested", "cancelled"))

    def mark_cancelled(self, ident):
        with self.lock:
            row = self.jobs.get(ident)
            if row is not None:
                row.update(status="cancelled", stage="cancelled", completed_at=utc_now(),
                           updated_at=utc_now(), request={}, payload=b"", result=None,
                           artifact_data=None, finished_mono=time.monotonic())

    def claim(self, kinds):
        with self.lock:
            self._purge()
            row = next((row for row in self.jobs.values()
                        if row["status"] == "queued" and row["kind"] in kinds), None)
            if row is None:
                return None
            row.update(status="running", stage="starting", started_at=utc_now(),
                       updated_at=utc_now(), attempts=row["attempts"] + 1)
            return dict(row)

    def update(self, ident, **values):
        allowed = {"stage", "backend_ref", "status", "error"}
        if not values or set(values) - allowed:
            raise ValueError("Invalid private job update")
        with self.lock:
            row = self.jobs.get(ident)
            if row is not None:
                row.update(values, updated_at=utc_now())

    def complete(self, ident, result=None, artifact=None, content_type=None):
        with self.lock:
            row = self.jobs[ident]
            if row["status"] in ("cancel_requested", "cancelled"):
                self.mark_cancelled(ident)
                return
            row.update(status="completed", stage="ready", completed_at=utc_now(),
                       updated_at=utc_now(), request={}, payload=b"", result=result,
                       artifact_data=artifact, result_name=ident + ".result" if artifact is not None else None,
                       result_type=content_type, finished_mono=time.monotonic())

    def fail(self, ident, reason):
        with self.lock:
            row = self.jobs[ident]
            if row["status"] in ("cancel_requested", "cancelled"):
                self.mark_cancelled(ident)
                return
            row.update(status="failed", stage="failed", completed_at=utc_now(), updated_at=utc_now(),
                       request={}, payload=b"", error=str(reason)[:500], finished_mono=time.monotonic())

    def input(self, job):
        return job["payload"]

    def artifact(self, job):
        return job["artifact_data"]

    def delete(self, ident, owner):
        with self.lock:
            row = self.jobs.get(ident)
            if row is None or row["owner"] != owner or row["status"] not in ("completed", "failed"):
                return False
            del self.jobs[ident]
            return True
