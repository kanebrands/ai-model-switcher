"""Check GHCR for llama.cpp updates and apply them only after a UI action."""
import datetime as dt
import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid

from benchmarks import MODELS, docker_api, docker_stream_text
from engine_runtime import strata_image


IMAGE = "ghcr.io/ggml-org/llama.cpp:server-cuda13"
REPO = "ggml-org/llama.cpp"
HELPER_IMAGE = "docker:cli"
CHECK_INTERVAL = dt.timedelta(hours=6)
BUILTIN_LLAMA_MODES = ("huihui", "flint-iq4", "flint-q3", "deepseek", "qwen38", "gemma4")


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def registry_json(url, token, accept):
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                                                    "Accept": accept, "User-Agent": "local-ai-model-switcher/2"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def ghcr_tag_digest():
    token_url = "https://ghcr.io/token?" + urllib.parse.urlencode({"scope": "repository:" + REPO + ":pull", "service": "ghcr.io"})
    with urllib.request.urlopen(token_url, timeout=20) as response:
        token = json.load(response)["token"]
    request = urllib.request.Request("https://ghcr.io/v2/" + REPO + "/manifests/server-cuda13",
                                     headers={"Authorization": "Bearer " + token,
                                              "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json",
                                              "User-Agent": "local-ai-model-switcher/2"})
    with urllib.request.urlopen(request, timeout=20) as response:
        digest = response.headers.get("Docker-Content-Digest")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
        raise ValueError("GHCR did not provide an image manifest digest")
    return digest


def observe_helper(state, kind):
    """Read Docker evidence without claiming a controller health check ran after a restart."""
    job = state.get("job") or {}
    if job.get("status") not in ("running", "interrupted"):
        return state
    try:
        if kind == "strata":
            if job.get("was_running"):
                return state
            start = dt.datetime.fromisoformat(job["started_at"].replace("Z", "+00:00")).timestamp()
            helpers = docker_api("GET", "/containers/json?all=1")
            names = [c["Id"] for c in helpers if c.get("Created", 0) >= int(start)
                     and c.get("Command", "").removeprefix("docker-entrypoint.sh ") == "docker pull " + job["new_image"]
                     and any(n.startswith("/local-ai-image-pull-") for n in c.get("Names", []))]
            if not names:
                return state
            name = names[0]
        else:
            name = "local-ai-" + kind + "-update-" + job["id"][:12] + ("-apply" if kind == "engine" else "")
        path = "/containers/" + name
        info = docker_api("GET", path + "/json")
        runtime = info["State"]
        log = docker_stream_text(docker_api("GET", path + "/logs?stdout=1&stderr=1&tail=100"))
        if runtime["Running"]:
            layers = set(re.findall(r"([0-9a-f]{12}): Pull complete", log))
            stage = "Docker helper running"
            if layers:
                stage += f" · {len(layers)} completed layers in recent output"
            if "Recreat" in log:
                stage = "Recreating engine containers"
            return dict(state, busy=True, job=dict(job, status="running", stage=stage))
        if job["status"] == "interrupted" and runtime.get("Status") == "exited":
            finished = runtime["FinishedAt"][:19].replace("T", " ") + " UTC"
            if runtime["ExitCode"]:
                reason = next((s for s in ("crc32 mismatch", "no space left on device", "unauthorized",
                                            "connection reset", "timeout") if s in log.lower()), "see Docker logs")
                return dict(state, job=dict(job, status="failed", stage=f"Helper exited {finished} · {reason}"))
            stage = "Helper finished " + finished + ". Controller verification interrupted."
            if kind == "vllm" and "vLLM image applied" in log:
                stage = "Image applied " + finished + ". Controller verification interrupted."
            return dict(state, job=dict(job, stage=stage))
    except (KeyError, RuntimeError, ValueError, OSError, TypeError):
        pass
    return state


class EngineUpdates:
    def __init__(self, db_path, api_key):
        self.db_path = db_path
        self.api_key = api_key
        self.lock = threading.Lock()
        self.checking = False
        self.busy = False
        self.check = {"checked_at": None, "local_id": None, "upstream_id": None,
                      "local_build": None, "update_available": None, "error": None}
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS engine_jobs (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
                status TEXT NOT NULL, stage TEXT NOT NULL, old_image TEXT, new_image TEXT, error TEXT)""")
            db.execute("UPDATE engine_jobs SET status='interrupted', ended_at=?, stage='controller restarted' WHERE status='running'",
                       (utc_now(),))

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def _job(self, job_id, **values):
        with self.connect() as db:
            db.execute("UPDATE engine_jobs SET " + ", ".join(key + "=?" for key in values) + " WHERE id=?",
                       (*values.values(), job_id))

    def latest_job(self):
        with self.connect() as db:
            row = db.execute("SELECT * FROM engine_jobs ORDER BY started_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def local_image_id(self):
        return docker_api("GET", "/images/" + urllib.parse.quote(IMAGE, safe="") + "/json")["Id"]

    def local_registry_digest(self):
        details = docker_api("GET", "/images/" + urllib.parse.quote(IMAGE, safe="") + "/json")
        prefix = IMAGE.split(":", 1)[0] + "@"
        digest = next((item[len(prefix):] for item in details.get("RepoDigests", [])
                       if item.startswith(prefix)), None)
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
            raise ValueError("Local llama.cpp image has no GHCR repository digest; pull it again")
        return digest

    def local_build(self):
        name = "local-ai-engine-version-" + uuid.uuid4().hex[:12]
        container = None
        try:
            container = docker_api("POST", "/containers/create?name=" + name, {
                "Image": IMAGE, "Entrypoint": ["/app/llama-server"], "Cmd": ["--version"],
                "HostConfig": {"NetworkMode": "none", "Memory": 256 * 2**20}})["Id"]
            docker_api("POST", "/containers/" + container + "/start")
            for _ in range(20):
                state = docker_api("GET", "/containers/" + container + "/json")["State"]
                if not state.get("Running"):
                    break
                time.sleep(.5)
            raw = docker_api("GET", "/containers/" + container + "/logs?stdout=1&stderr=1&tail=10")
            match = re.search(r"build\s+(\d+)", docker_stream_text(raw))
            return int(match.group(1)) if match else None
        finally:
            if container:
                docker_api("DELETE", "/containers/" + container + "?force=1")

    def status(self):
        with self.lock:
            result = {**self.check, "checking": self.checking, "busy": self.busy}
        result["job"] = self.latest_job()
        with self.connect() as db:
            result["updated_at"] = db.execute("SELECT MAX(ended_at) FROM engine_jobs WHERE status='completed'").fetchone()[0]
        return observe_helper(result, "engine")

    def check_async(self, force=False):
        with self.lock:
            if self.checking or self.busy:
                return False
            checked = self.check.get("checked_at")
            if not force and checked:
                try:
                    if dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(checked) < CHECK_INTERVAL:
                        return False
                except ValueError:
                    pass
            self.checking = True
        threading.Thread(target=self._check, daemon=True).start()
        return True

    def _check(self):
        try:
            local = self.local_image_id()
            local_digest = self.local_registry_digest()
            upstream = ghcr_tag_digest()
            build = self.local_build()
            result = {"checked_at": utc_now(), "local_id": local, "upstream_id": upstream,
                      "local_build": build, "update_available": local_digest != upstream, "error": None}
        except Exception as exc:
            result = {"checked_at": utc_now(), "local_id": None, "upstream_id": None,
                      "local_build": None, "update_available": None,
                      "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
        with self.lock:
            self.check = result
            self.checking = False

    def _stack_dir(self):
        own = docker_api("GET", "/containers/" + socket.gethostname() + "/json")
        mount = next((item for item in own["Mounts"] if item.get("Destination") == "/app/server.py"), None)
        if not mount or not mount["Source"].endswith("/gpu_control/server.py"):
            raise RuntimeError("Could not identify the installed Compose directory")
        return os.path.dirname(os.path.dirname(mount["Source"]))

    def _helper(self, mode, old_image, job_id):
        stack = self._stack_dir()
        name = "local-ai-engine-update-" + job_id[:12] + "-" + mode
        container = None
        try:
            container = docker_api("POST", "/containers/create?name=" + name, {
                "Image": HELPER_IMAGE, "Cmd": ["sh", "/stack/gpu_control/update-engine.sh", mode],
                "Env": ["OLD_IMAGE_ID=" + old_image],
                "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock",
                                         stack + ":/stack:ro"],
                               "NetworkMode": "bridge", "Memory": 768 * 2**20}})["Id"]
            docker_api("POST", "/containers/" + container + "/start")
            for _ in range(900):
                state = docker_api("GET", "/containers/" + container + "/json")["State"]
                if not state.get("Running"):
                    raw = docker_api("GET", "/containers/" + container + "/logs?stdout=1&stderr=1&tail=20")
                    log = docker_stream_text(raw)
                    if state.get("ExitCode") != 0:
                        raise RuntimeError("Engine helper failed: " + log[-500:])
                    return log
                if _ % 6 == 0:
                    self._job(job_id, stage="pulling image and recreating engine containers")
                time.sleep(2)
            raise TimeoutError("Engine update exceeded 30 minutes")
        finally:
            if container:
                try:
                    docker_api("DELETE", "/containers/" + container + "?force=1")
                except RuntimeError:
                    pass

    def _active_builtin(self):
        for mode in BUILTIN_LLAMA_MODES:
            try:
                state = docker_api("GET", "/containers/" + MODELS[mode][1] + "/json")["State"]
                if state.get("Running"):
                    return mode
            except RuntimeError:
                continue
        return None

    def _wait_ready(self, mode):
        if not mode:
            return True
        expected = MODELS[mode][0]
        for _ in range(90):
            try:
                request = urllib.request.Request("http://nginx:8080/v1/models",
                                                 headers={"Authorization": "Bearer " + self.api_key})
                with urllib.request.urlopen(request, timeout=5) as response:
                    models = json.load(response)
                if expected in [item.get("id") for item in models.get("data", [])]:
                    return True
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(3)
        return False

    def start_update(self):
        with self.lock:
            if self.busy or self.checking:
                raise RuntimeError("Engine check or update already running")
            if not self.check.get("update_available"):
                raise ValueError("No engine update is currently detected; check again first")
            old = self.local_image_id()
            if old != self.check["local_id"]:
                raise ValueError("Local engine image changed; check again")
            job_id = str(uuid.uuid4())
            with self.connect() as db:
                db.execute("INSERT INTO engine_jobs(id,started_at,status,stage,old_image) VALUES(?,?,?,?,?)",
                           (job_id, utc_now(), "running", "queued", old))
            self.busy = True
        threading.Thread(target=self._update, args=(job_id, old), daemon=True).start()
        return job_id

    def _update(self, job_id, old):
        active = self._active_builtin()
        try:
            self._job(job_id, stage="pulling and applying llama.cpp image")
            self._helper("apply", old, job_id)
            new = self.local_image_id()
            self._job(job_id, new_image=new, stage="checking active model")
            if new == old:
                raise RuntimeError("Registry image did not change")
            if not self._wait_ready(active):
                self._job(job_id, stage="active model failed; restoring previous engine")
                self._helper("rollback", old, job_id)
                raise RuntimeError("Updated engine did not make the active model ready; previous image restored")
            self._job(job_id, status="completed", stage="engine updated; managed models update when next selected",
                      ended_at=utc_now())
        except Exception as exc:
            self._job(job_id, status="failed", stage="failed", ended_at=utc_now(),
                      error=f"{type(exc).__name__}: {str(exc)[:500]}")
        finally:
            with self.lock:
                self.busy = False
                self.check["checked_at"] = None
            self.check_async(force=True)


class StrataUpdates:
    """Pull a GPU-matched Strata image and roll back a live model on failure."""

    def __init__(self, db_path, manager):
        self.db_path = db_path
        self.manager = manager
        self.lock = threading.Lock()
        self.checking = False
        self.busy = False
        self.check = {"checked_at": None, "update_available": None, "current_image": None,
                      "latest_image": None, "error": None, "flavor": None}
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS strata_update_jobs (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL,
                stage TEXT NOT NULL, old_image TEXT, new_image TEXT, error TEXT,
                model_name TEXT, backup_name TEXT, flavor TEXT,
                was_running INTEGER NOT NULL DEFAULT 0)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(strata_update_jobs)")}
            for name, definition in (("model_name", "TEXT"), ("backup_name", "TEXT"),
                                     ("flavor", "TEXT"), ("was_running", "INTEGER NOT NULL DEFAULT 0")):
                if name not in columns:
                    db.execute(f"ALTER TABLE strata_update_jobs ADD COLUMN {name} {definition}")
        self._recover_interrupted()

    def _recover_interrupted(self):
        with self.connect() as db:
            jobs = [dict(row) for row in db.execute("SELECT * FROM strata_update_jobs WHERE status='running'")]
        for job in jobs:
            stage = "controller restarted"
            error = None
            name, backup = job.get("model_name"), job.get("backup_name")
            if name and backup:
                try:
                    docker_api("GET", "/containers/" + backup + "/json")
                except RuntimeError:
                    pass  # The old container was never renamed, or the update committed.
                else:
                    try:
                        try:
                            docker_api("DELETE", "/containers/" + name + "?force=1")
                        except RuntimeError:
                            pass
                        docker_api("POST", "/containers/" + backup + "/rename?name=" + name)
                        if job["was_running"]:
                            docker_api("POST", "/containers/" + name + "/start")
                        if job.get("flavor") and job.get("old_image"):
                            self.manager.restore_strata_image(job["flavor"], job["old_image"])
                        stage = "controller restarted; previous Strata container restored"
                    except Exception as exc:
                        error = f"Recovery failed: {type(exc).__name__}: {str(exc)[:300]}"
            self._job(job["id"], status="interrupted", ended_at=utc_now(), stage=stage, error=error)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def _job(self, job_id, **values):
        with self.connect() as db:
            db.execute("UPDATE strata_update_jobs SET " + ", ".join(key + "=?" for key in values) + " WHERE id=?",
                       (*values.values(), job_id))

    def status(self):
        with self.lock:
            result = {**self.check, "checking": self.checking, "busy": self.busy}
        with self.connect() as db:
            row = db.execute("SELECT * FROM strata_update_jobs ORDER BY started_at DESC LIMIT 1").fetchone()
            result["updated_at"] = db.execute("SELECT MAX(ended_at) FROM strata_update_jobs WHERE status='completed'").fetchone()[0]
        result["job"] = dict(row) if row else None
        result["installed_models"] = sum(item.get("engine") == "strata" for item in self.manager.installed())
        return observe_helper(result, "strata")

    @staticmethod
    def registry_digest(tag):
        token_url = "https://ghcr.io/token?" + urllib.parse.urlencode(
            {"scope": "repository:niko1221/strata:pull", "service": "ghcr.io"})
        with urllib.request.urlopen(token_url, timeout=20) as response:
            token = json.load(response)["token"]
        request = urllib.request.Request("https://ghcr.io/v2/niko1221/strata/manifests/" + tag,
            headers={"Authorization": "Bearer " + token,
                     "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json",
                     "User-Agent": "local-ai-model-switcher/2"})
        with urllib.request.urlopen(request, timeout=20) as response:
            digest = response.headers.get("Docker-Content-Digest")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
            raise ValueError("GHCR did not provide a Strata image digest")
        return digest

    def check_async(self, force=False):
        with self.lock:
            if self.checking or self.busy:
                return False
            checked = self.check.get("checked_at")
            if not force and checked:
                try:
                    if dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(checked) < CHECK_INTERVAL:
                        return False
                except ValueError:
                    pass
            self.checking = True
        threading.Thread(target=self._check, daemon=True).start()
        return True

    def _check(self):
        try:
            hardware = self.manager.hardware()
            baseline = strata_image(hardware)
            current = self.manager.selected_strata_image(hardware)
            flavor = baseline.rsplit(":", 1)[1].split("-", 1)[1]
            current_digest = (current.split("@", 1)[1] if "@" in current else
                              self.registry_digest(current.rsplit(":", 1)[1]))
            latest_digest = self.registry_digest("latest-" + flavor)
            result = {"checked_at": utc_now(), "update_available": current_digest != latest_digest,
                      "current_image": current, "latest_image": "ghcr.io/niko1221/strata@" + latest_digest,
                      "error": None, "flavor": flavor}
        except Exception as exc:
            result = {"checked_at": utc_now(), "update_available": None, "current_image": None,
                      "latest_image": None, "error": f"{type(exc).__name__}: {str(exc)[:180]}", "flavor": None}
        with self.lock:
            self.check = result
            self.checking = False

    def start_update(self):
        with self.lock:
            if self.busy or self.checking:
                raise RuntimeError("Strata check or update already running")
            if not self.check.get("update_available"):
                raise ValueError("No Strata update is detected; check again first")
            hardware = self.manager.hardware()
            old = self.manager.selected_strata_image(hardware)
            if old != self.check["current_image"]:
                raise ValueError("Selected Strata image changed; check again")
            new = self.check["latest_image"]
            job_id = str(uuid.uuid4())
            with self.connect() as db:
                db.execute("INSERT INTO strata_update_jobs(id,started_at,status,stage,old_image,new_image,flavor) "
                           "VALUES(?,?,?,?,?,?,?)", (job_id, utc_now(), "running", "queued", old, new,
                                                        self.check["flavor"]))
            self.busy = True
        threading.Thread(target=self._update, args=(job_id, hardware, old, new), daemon=True).start()
        return job_id

    def _wait_ready(self, name):
        # Large packs on network storage may need conversion and full verification.
        deadline = time.monotonic() + 1200
        while time.monotonic() < deadline:
            container = docker_api("GET", "/containers/" + name + "/json")
            if container.get("RestartCount", 0) >= 3:
                raise RuntimeError("Updated Strata repeatedly restarted during model preparation")
            state = container["State"]
            if state.get("Status") in ("exited", "dead"):
                raise RuntimeError("Updated Strata container exited while loading")
            try:
                request = urllib.request.Request("http://" + name + ":8080/v1/models",
                    headers={"Authorization": "Bearer " + self.manager.api_key})
                with urllib.request.urlopen(request, timeout=4) as response:
                    payload = json.load(response)
                if any(item.get("id") for item in payload.get("data", []) if isinstance(item, dict)):
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(3)
        raise TimeoutError("Updated Strata model did not become ready within twenty minutes")

    def _update(self, job_id, hardware, old, new):
        name = backup = None
        was_running = False
        staged = False
        try:
            self._job(job_id, stage="downloading Strata image")
            self.manager._ensure_image(new)
            for item in self.manager.installed():
                if item.get("engine") != "strata":
                    continue
                state = docker_api("GET", "/containers/" + item["container"] + "/json")["State"]
                if state.get("Running"):
                    name, was_running = item["container"], True
                    backup = name + "-strata-update-" + job_id[:8]
                    self._job(job_id, model_name=name, backup_name=backup, was_running=1)
                    self._job(job_id, stage="stopping active Strata model")
                    docker_api("POST", "/containers/" + name + "/stop?t=120")
                    docker_api("POST", "/containers/" + name + "/rename?name=" + backup)
                    staged = True
                    self._job(job_id, stage="starting new Strata image")
                    docker_api("POST", "/containers/create?name=" + name,
                               self.manager.serving_config(item["filename"], item["alias"], item["context_tokens"],
                                   image=new, parallel_slots=item["parallel_slots"], runtime=item["runtime"], hardware=hardware,
                                   model_format=item["format"], engine="strata", repo=item["repo"],
                                   hybrid_enabled=bool(item["hybrid_enabled"])))
                    docker_api("POST", "/containers/" + name + "/start")
                    self._job(job_id, stage="checking updated model readiness")
                    self._wait_ready(name)
                    break
            self.manager.save_strata_image(hardware, new)
            if staged:
                try:
                    docker_api("DELETE", "/containers/" + backup + "?force=1")
                except RuntimeError:
                    pass
            stage = ("Strata updated; stopped models update when next activated" if staged or
                     any(item.get("engine") == "strata" for item in self.manager.installed()) else
                     "Strata image downloaded; load-test when a compatible model is activated")
            self._job(job_id, status="completed", stage=stage,
                      ended_at=utc_now())
        except Exception as exc:
            if staged:
                self._job(job_id, stage="restoring previous Strata container")
                try:
                    if name:
                        docker_api("DELETE", "/containers/" + name + "?force=1")
                    docker_api("POST", "/containers/" + backup + "/rename?name=" + name)
                    if was_running:
                        docker_api("POST", "/containers/" + name + "/start")
                    flavor = strata_image(hardware).rsplit(":", 1)[1].split("-", 1)[1]
                    self.manager.restore_strata_image(flavor, old)
                except Exception as rollback_exc:
                    exc = RuntimeError(f"{exc}; rollback also failed: {rollback_exc}")
            elif was_running and name:
                try:
                    docker_api("POST", "/containers/" + name + "/start")
                except RuntimeError:
                    pass
            self._job(job_id, status="failed", stage="failed", ended_at=utc_now(),
                      error=f"{type(exc).__name__}: {str(exc)[:500]}")
        finally:
            with self.lock:
                self.busy = False
                self.check["checked_at"] = None
            self.check_async(force=True)


class BasaltUpdates:
    def __init__(self, db_path=None):
        self.db_path = db_path
        self.updated_at = self.checked_at = self.started_at = None
        if db_path:
            with sqlite3.connect(db_path) as db:
                db.execute("CREATE TABLE IF NOT EXISTS basalt_history (id INTEGER PRIMARY KEY, updated_at TEXT)")
                self.updated_at = db.execute("SELECT MAX(updated_at) FROM basalt_history").fetchone()[0]
        self.lock = threading.Lock()
        self.busy = False
        self.checked = 0
        self.latest = ""
        self.error = None
        self.message = "Check for a Basalt release."

    def status(self):
        return dict(busy=self.busy, message=self.message, error=self.error, latest=self.latest,
                    checked_at=self.checked_at, updated_at=self.updated_at, started_at=self.started_at)

    def start(self, hardware, action):
        from engine_runtime import basalt_blocker
        reason = basalt_blocker(hardware)
        if reason:
            if action == "auto":
                return
            raise ValueError(reason)
        with self.lock:
            if action == "auto" and (self.busy or time.monotonic() < self.checked):
                return
            if self.busy:
                raise RuntimeError("Basalt operation already running")
            if action == "update" and not self.latest:
                raise ValueError("Check Basalt releases first")
            self.busy = True
            self.started_at = utc_now()
            self.error = None
            self.message = "Building and testing Basalt…" if action == "update" else "Checking releases…"
            threading.Thread(target=self._run, args=(action,), daemon=True).start()

    def _run(self, action):
        try:
            if action != "update":
                with urllib.request.urlopen("https://api.github.com/repos/jesdga95/basalt/releases/latest", timeout=15) as response:
                    tag = json.load(response)["tag_name"]
                if not re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", tag):
                    raise ValueError("Unexpected Basalt release tag")
                self.checked_at = utc_now()
                self.latest = tag
                self.message = "Latest release " + tag
            else:
                self._build(self.latest)
                self.updated_at = utc_now()
                if self.db_path:
                    with sqlite3.connect(self.db_path) as db:
                        db.execute("INSERT OR REPLACE INTO basalt_history VALUES(1,?)", (self.updated_at,))
                self.message = "Built and checked " + self.latest + ". Switch away and back to load the update."
        except Exception as exc:
            self.error = str(exc)[:350] or type(exc).__name__
            self.message = "Basalt operation failed. " + str(exc)[:350]
        finally:
            self.checked = time.monotonic() + 21600
            self.busy = False

    def _build(self, tag):
        from engine_runtime import BASALT_IMAGE
        helper = docker_api("POST", "/containers/create?name=local-ai-basalt-build-" + uuid.uuid4().hex[:12], {
            "Image": HELPER_IMAGE, "Entrypoint": ["sh", "-ec"],
            "Cmd": ['docker build --label local-ai.basalt="$1" -t "$2" "https://github.com/jesdga95/basalt.git#$1" && '
                    'docker run --rm --network none --gpus device=0 --entrypoint basalt "$2" doctor && '
                    'docker tag "$2" "$3"', "build", tag, "local-ai/basalt:" + tag, BASALT_IMAGE],
            "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"], "NetworkMode": "bridge",
                           "LogConfig": {"Type": "json-file", "Config": {"max-size": "2m"}}}})["Id"]
        path = "/containers/" + helper
        try:
            docker_api("POST", path + "/start")
            for _ in range(1800):
                state = docker_api("GET", path + "/json")["State"]
                if not state["Running"]:
                    if state["ExitCode"]:
                        logs = docker_api("GET", path + "/logs?stdout=1&stderr=1&tail=5")
                        raise RuntimeError(docker_stream_text(logs)[-300:] or "Build or GPU check failed")
                    return
                time.sleep(3)
            raise TimeoutError("Build exceeded 90 minutes")
        finally:
            docker_api("DELETE", path + "?force=1")


class UpdateAll:
    """Coordinate independent engine jobs, keeping their existing recovery logic."""
    def __init__(self, llama, strata, vllm, basalt):
        self.engines = {"llama.cpp": llama, "Strata": strata, "vLLM": vllm, "Basalt": basalt}
        self.lock = threading.Lock()
        self.busy = False
        self.results = {}
        self.started = None

    def status(self):
        with self.lock:
            return dict(busy=self.busy, results=self.results.copy(), started=self.started)

    def start(self, hardware, images):
        from engine_runtime import basalt_blocker, gufo_blocker
        from vllm_updates import image_for, GPU_COMPOSE_IMAGE
        variant, image = image_for(hardware)
        installed = {
            "llama.cpp": IMAGE in images and hardware.get("gpu_provider") == "nvidia",
            "Strata": "strata-selected" in images,
            "vLLM": image in images or (variant == "cuda" and GPU_COMPOSE_IMAGE in images),
            "Basalt": "local-ai/basalt:current" in images and not basalt_blocker(hardware),
        }
        with self.lock:
            if self.busy or any(engine.busy for engine in self.engines.values()):
                raise RuntimeError("An engine operation is already running")
            self.started = utc_now()
            self.results = {name: "Checking" if eligible else "Skipped (missing or incompatible)"
                            for name, eligible in installed.items()}
            if not gufo_blocker(hardware):
                self.results["Gufo"] = "Skipped (version pinned)"
            self.busy = True
        try:
            threading.Thread(target=self._run, args=(hardware, images, installed), daemon=True).start()
        except Exception:
            self.busy = False
            raise

    def _run(self, hardware, images, installed):
        from concurrent.futures import ThreadPoolExecutor
        try:
            with ThreadPoolExecutor(max_workers=len(self.engines)) as pool:
                for name, eligible in installed.items():
                    if eligible:
                        pool.submit(self._one, name, hardware, images)
        finally:
            with self.lock:
                self.busy = False

    def _one(self, name, hardware, images):
        engine = self.engines[name]
        def record(value):
            with self.lock:
                self.results[name] = value
        try:
            if name == "Basalt":
                engine.start(hardware, "check")
            else:
                engine.check_async(force=True)
            while engine.busy or getattr(engine, "checking", False):
                time.sleep(0.25)
            state = engine.status()
            if state.get("error"):
                raise RuntimeError(state["error"])
            if name == "Basalt":
                available = "basalt-version:" + state["latest"] not in images
            else:
                available = state["update_available"]
            if available is None:
                raise RuntimeError("No registry result")
            if not available:
                record("Current")
                return
            record("Updating")
            if name == "Basalt":
                engine.start(hardware, "update")
            else:
                ident = engine.start_update()
            while engine.busy:
                time.sleep(0.5)
            if name == "Basalt":
                if engine.error:
                    raise RuntimeError(engine.error)
            else:
                job = engine.status().get("job") or {}
                if job.get("id") != ident or job.get("status") != "completed":
                    raise RuntimeError(job.get("error") or "Update could not be verified")
            record("Updated")
        except Exception as exc:
            record("Failed · " + str(exc)[:350])
