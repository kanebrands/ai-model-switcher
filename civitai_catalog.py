"""Civitai checkpoint discovery and checksum-verified ComfyUI downloads."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import urllib.parse
import urllib.request
import uuid


ROLES = ("image", "inpainting", "video")
VIDEO_BASE = ("wan", "ltx", "hunyuan", "mochi", "cogvideo", "video")
INPAINT_NAME = re.compile(r"in[\s_-]?paint", re.I)
USER_AGENT = "ai-model-switcher/1"


class DownloadCancelled(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def safe_filename(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:safetensors|gguf)", value, re.I))


def classify(base, *names):
    if any(word in (base.lower() if isinstance(base, str) else "") for word in VIDEO_BASE):
        return "video"
    if any(INPAINT_NAME.search(value) for value in (base, *names) if isinstance(value, str)):
        return "inpainting"
    return "image"


def candidate_from_model(model, role):
    if model.get("type") != "Checkpoint" or model.get("mode") or not isinstance(model.get("id"), int):
        return None
    for version in model.get("modelVersions", [])[:3]:
        if not isinstance(version.get("id"), int):
            continue
        for item in version.get("files", []):
            if item.get("type") != "Model" or not item.get("primary") or not safe_filename(item.get("name")):
                continue
            if classify(version.get("baseModel"), model.get("name"), version.get("name"), item["name"]) != role:
                continue
            digest = (item.get("hashes") or {}).get("SHA256", "").lower()
            size_kb = item.get("sizeKB")
            if not re.fullmatch(r"[0-9a-f]{64}", digest) or not isinstance(size_kb, (float, int)) or not 100_000 < size_kb < 150_000_000:
                continue
            if item.get("virusScanResult") == "Danger" or item.get("pickleScanResult") == "Danger":
                continue
            fmt = (item.get("metadata") or {}).get("format", "")
            if item["name"].lower().endswith(".safetensors") and fmt not in ("SafeTensor", ""):
                continue
            download = item.get("downloadUrl", "")
            parsed = urllib.parse.urlsplit(download)
            if parsed.scheme != "https" or parsed.hostname != "civitai.com" or not parsed.path.startswith("/api/download/models/"):
                continue
            base = version.get("baseModel") if isinstance(version.get("baseModel"), str) else "Unknown"
            profile_ready = role in ("image", "inpainting") and "sdxl" in base.lower() and item["name"].lower().endswith(".safetensors")
            folder = "checkpoints" if role in ("image", "inpainting") and item["name"].lower().endswith(".safetensors") else "diffusion_models"
            return {"id": f'civitai-{version["id"]}-{item["id"]}', "role": role,
                    "model_id": model["id"], "version_id": version["id"], "file_id": item["id"],
                    "name": model.get("name", item["name"]), "file": item["name"],
                    "base_model": base, "size_gb": round(size_kb / 1_000_000, 2),
                    "size_kb": size_kb, "sha256": digest,
                    "destination": folder + "/" + item["name"], "download_url": download,
                    "profile_ready": profile_ready,
                    "source_url": f'https://civitai.com/models/{model["id"]}?modelVersionId={version["id"]}'}
    return None


class NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urllib.parse.urlsplit(newurl).hostname != "civitai.com":
            redirected.remove_header("Authorization")
        return redirected


class CivitaiCatalog:
    def __init__(self, db_path, model_dir, token_path):
        self.db_path, self.model_dir, self.token_path = db_path, Path(model_dir), Path(token_path)
        self.lock = threading.Lock()
        self.busy = False
        self.pending = []
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS civitai_searches
                (id TEXT PRIMARY KEY, role TEXT, query TEXT, created_at TEXT, items_json TEXT, error TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS civitai_models
                (id TEXT PRIMARY KEY, role TEXT, name TEXT, source_url TEXT, destination TEXT,
                 sha256 TEXT, size_kb REAL, installed_at TEXT,
                 base_model TEXT, profile_ready INTEGER)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(civitai_models)")}
            if "base_model" not in columns:
                db.execute("ALTER TABLE civitai_models ADD COLUMN base_model TEXT")
            if "profile_ready" not in columns:
                db.execute("ALTER TABLE civitai_models ADD COLUMN profile_ready INTEGER")
            db.execute("""CREATE TABLE IF NOT EXISTS civitai_jobs
                (id TEXT PRIMARY KEY, candidate_id TEXT, role TEXT, status TEXT, stage TEXT,
                 started_at TEXT, ended_at TEXT, error TEXT)""")
            cancelled_on_restart = [row[0] for row in db.execute(
                "SELECT id FROM civitai_jobs WHERE status='cancel_requested'")]
            db.execute("UPDATE civitai_jobs SET status='cancelled',stage='cancelled during restart',ended_at=? "
                       "WHERE status='cancel_requested'", (now(),))
            db.execute("UPDATE civitai_jobs SET status='interrupted', stage='controller restarted', ended_at=? WHERE status IN ('queued','running','cancel_requested','finalizing')", (now(),))
        for ident in cancelled_on_restart:
            for stage in self.model_dir.rglob("*." + ident + ".part"):
                stage.unlink(missing_ok=True)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def token_set(self):
        return self.token_path.is_file() or bool(os.environ.get("CIVITAI_API_KEY"))

    def token(self):
        return self.token_path.read_text().strip() if self.token_path.is_file() else os.environ.get("CIVITAI_API_KEY", "")

    def save_token(self, value):
        if not isinstance(value, str) or len(value) > 500 or any(ch.isspace() for ch in value):
            raise ValueError("Invalid Civitai API key")
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        if not value:
            self.token_path.unlink(missing_ok=True)
            return
        fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(value)
        os.chmod(self.token_path, 0o600)

    def _request(self, url):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self.token():
            headers["Authorization"] = "Bearer " + self.token()
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def search(self, role, query):
        if role not in ROLES or not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
            raise ValueError("Enter a 2–100 character image, inpainting, or video search")
        query = query.strip()
        url = "https://civitai.com/api/v1/models?" + urllib.parse.urlencode(
            {"query": query, "types": "Checkpoint", "limit": 30, "nsfw": "true"})
        results = self._request(url)
        if not isinstance(results.get("items"), list):
            raise ValueError("Civitai returned an unexpected search response")
        items = [found for model in results["items"][:30]
                 if (found := candidate_from_model(model, role))]
        with self.connect() as db:
            db.execute("INSERT INTO civitai_searches VALUES(?,?,?,?,?,?)",
                       (str(uuid.uuid4()), role, query, now(), json.dumps(items), None))
        return items

    def latest(self, role):
        with self.connect() as db:
            row = db.execute("SELECT * FROM civitai_searches WHERE role=? ORDER BY rowid DESC LIMIT 1", (role,)).fetchone()
        return {"query": row["query"], "items": json.loads(row["items_json"])} if row else {"query": "", "items": []}

    def installed(self, role=None):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM civitai_models WHERE role=? ORDER BY installed_at DESC", (role,)).fetchall() if role else db.execute(
                "SELECT * FROM civitai_models ORDER BY installed_at DESC").fetchall()
        return [dict(row) for row in rows]

    def jobs(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM civitai_jobs ORDER BY rowid DESC LIMIT 20")]

    def cancel_install(self, job_id):
        with self.lock:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT status FROM civitai_jobs WHERE id=?", (job_id,)).fetchone()
                if not row or row["status"] not in ("queued", "running", "cancel_requested"):
                    raise ValueError("Download is finished or cannot be cancelled during finalization")
                pending = next((entry for entry in self.pending if entry[0] == job_id), None)
                if pending:
                    self.pending.remove(pending)
                status = "cancelled" if pending else "cancel_requested"
                db.execute("UPDATE civitai_jobs SET status=?,stage=?,ended_at=? WHERE id=?",
                           (status, "cancelled before starting" if pending else "cancellation requested",
                            now() if pending else None, job_id))
        return status

    def _check_download(self, job_id, final=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM civitai_jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] in ("cancel_requested", "cancelled"):
                raise DownloadCancelled()
            if final:
                if row["status"] != "running":
                    raise DownloadCancelled()
                db.execute("UPDATE civitai_jobs SET status='finalizing',stage='publishing verified model' WHERE id=?", (job_id,))

    def candidate(self, ident):
        with self.connect() as db:
            rows = db.execute("SELECT items_json FROM civitai_searches ORDER BY rowid DESC LIMIT 20").fetchall()
        return next((item for row in rows for item in json.loads(row[0]) if item["id"] == ident), None)

    def start_install(self, ident):
        item = self.candidate(ident)
        if not item:
            raise ValueError("Search result expired; search again")
        with self.lock:
            if ident in {model["id"] for model in self.installed()} or any(
                    pending[1]["id"] == ident for pending in self.pending):
                raise ValueError("Model is already installed")
            if shutil.disk_usage(self.model_dir).free < item["size_kb"] * 1024 * 1.15:
                raise ValueError("Insufficient media model storage")
            job_id = str(uuid.uuid4())
            with self.connect() as db:
                db.execute("INSERT INTO civitai_jobs VALUES(?,?,?,?,?,?,?,?)",
                           (job_id, ident, item["role"], "queued", "queued", now(), None, None))
            self.pending.append((job_id, item))
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._run_queue, daemon=True).start()
        return job_id

    def _run_queue(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.busy = False
                    return
                job_id, item = self.pending.pop(0)
            self._install(job_id, item)

    def _job(self, ident, **values):
        with self.connect() as db:
            db.execute("UPDATE civitai_jobs SET " + ", ".join(key + "=?" for key in values) + " WHERE id=?",
                       (*values.values(), ident))

    def _install(self, job_id, item):
        stage = None
        try:
            with self.connect() as db:
                started = db.execute("UPDATE civitai_jobs SET status='running',stage='rechecking Civitai version' WHERE id=? AND status='queued'", (job_id,)).rowcount
            if not started:
                raise DownloadCancelled()
            version = self._request("https://civitai.com/api/v1/model-versions/" + str(item["version_id"]))
            self._check_download(job_id)
            match = next((row for row in version.get("files", []) if row.get("id") == item["file_id"]), None)
            if not match or (match.get("hashes") or {}).get("SHA256", "").lower() != item["sha256"] or match.get("name") != item["file"]:
                raise ValueError("Civitai file changed; search again")
            destination = self.model_dir / item["destination"]
            root = self.model_dir.resolve()
            if not destination.parent.resolve().is_relative_to(root) or destination.is_symlink():
                raise ValueError("Unsafe model destination")
            if destination.exists():
                raise ValueError("A file with this name already exists; move it before installing")
            destination.parent.mkdir(parents=True, exist_ok=True)
            stage = destination.with_name("." + destination.name + "." + job_id + ".part")
            headers = {"User-Agent": USER_AGENT}
            if self.token():
                headers["Authorization"] = "Bearer " + self.token()
            self._job(job_id, stage="downloading " + item["file"])
            opener = urllib.request.build_opener(NoCredentialRedirect())
            digest = hashlib.sha256()
            received = 0
            last_progress = -5
            with opener.open(urllib.request.Request(item["download_url"], headers=headers), timeout=90) as response, stage.open("wb") as output:
                while chunk := response.read(4 * 2**20):
                    self._check_download(job_id)
                    output.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    progress = min(99, int(received * 100 / (item["size_kb"] * 1024)))
                    if progress >= last_progress + 5:
                        self._job(job_id, stage=f"downloading {progress}%: " + item["file"])
                        last_progress = progress
            self._check_download(job_id)
            self._job(job_id, stage="verifying SHA256")
            if digest.hexdigest() != item["sha256"]:
                raise ValueError("Downloaded SHA256 does not match Civitai metadata")
            if abs(stage.stat().st_size - item["size_kb"] * 1024) > max(1024 * 1024, item["size_kb"] * 1024 * 0.01):
                raise ValueError("Downloaded file size does not match Civitai metadata")
            self._check_download(job_id, final=True)
            os.replace(stage, destination)
            with self.connect() as db:
                db.execute("INSERT INTO civitai_models VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (item["id"], item["role"], item["name"], item["source_url"], item["destination"],
                            item["sha256"], item["size_kb"], now(), item["base_model"], int(item["profile_ready"])))
            self._job(job_id, status="completed", stage="installed in ComfyUI", ended_at=now())
        except DownloadCancelled:
            self._job(job_id, status="cancelled", stage="cancelled; partial download removed", ended_at=now())
        except Exception as exc:
            self._job(job_id, status="failed", stage="failed", error=f"{type(exc).__name__}: {str(exc)[:250]}", ended_at=now())
        finally:
            if stage:
                stage.unlink(missing_ok=True)

    def uninstall(self, ident, active_names=()):
        row = next((item for item in self.installed() if item["id"] == ident), None)
        if not row:
            raise ValueError("Model is not installed from Civitai")
        name = Path(row["destination"]).name
        if name in active_names:
            raise ValueError("Select a different model in Task profiles before uninstalling")
        destination = self.model_dir / row["destination"]
        if destination.is_symlink() or not destination.parent.resolve().is_relative_to(self.model_dir.resolve()):
            raise ValueError("Unsafe model destination")
        if destination.is_file():
            digest = hashlib.sha256()
            with destination.open("rb") as stream:
                while chunk := stream.read(4 * 2**20):
                    digest.update(chunk)
            if digest.hexdigest() != row["sha256"]:
                raise ValueError("File differs from the installed model; review it manually")
            destination.unlink()
        with self.connect() as db:
            db.execute("DELETE FROM civitai_models WHERE id=?", (ident,))
