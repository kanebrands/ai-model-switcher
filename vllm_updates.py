"""Explicit Docker Hub update flow for the vLLM image used on this host."""
import datetime as dt
import json
import os
import platform
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid

from engine_updates import observe_helper
from benchmarks import MODELS, docker_api, docker_stream_text


CHECK_INTERVAL = dt.timedelta(hours=6)
HELPER_IMAGE = "docker:cli"
GPU_IMAGE = "vllm/vllm-openai:latest"
GPU_COMPOSE_IMAGE = "vllm/vllm-openai:v0.32.0-ubuntu2404"
CPU_REPO = "vllm/vllm-openai-cpu"
BUILTIN_MODES = ("llm", "qwen4b", "vision")


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def image_for(hardware):
    if hardware.get("gpu_provider") == "nvidia" and hardware.get("vram_mib"):
        return "cuda", GPU_IMAGE
    architecture = "arm64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
    return "cpu-" + architecture, CPU_REPO + ":latest-" + architecture


def docker_hub_digest(image):
    repo, tag = image.rsplit(":", 1)
    token_url = "https://auth.docker.io/token?" + urllib.parse.urlencode(
        {"service": "registry.docker.io", "scope": "repository:" + repo + ":pull"})
    with urllib.request.urlopen(token_url, timeout=20) as response:
        token = json.load(response)["token"]
    request = urllib.request.Request("https://registry-1.docker.io/v2/" + repo + "/manifests/" + tag,
        method="HEAD", headers={"Authorization": "Bearer " + token,
                                "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json",
                                "User-Agent": "local-ai-model-switcher/2"})
    with urllib.request.urlopen(request, timeout=20) as response:
        digest = response.headers.get("Docker-Content-Digest")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
        raise ValueError("Docker Hub did not provide a vLLM image digest")
    return digest


class VllmUpdates:
    def __init__(self, db_path, manager):
        self.db_path = db_path
        self.manager = manager
        self.lock = threading.Lock()
        self.checking = False
        self.busy = False
        self.check = {"checked_at": None, "update_available": None, "local_id": None,
                      "upstream_id": None, "variant": None, "image": None, "error": None}
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS vllm_update_jobs (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
                status TEXT NOT NULL, stage TEXT NOT NULL, variant TEXT,
                old_image TEXT, new_image TEXT, error TEXT)""")
            db.execute("UPDATE vllm_update_jobs SET status='interrupted', ended_at=?, "
                       "stage='controller restarted' WHERE status='running'", (utc_now(),))

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def _job(self, job_id, **values):
        with self.connect() as db:
            db.execute("UPDATE vllm_update_jobs SET " + ", ".join(key + "=?" for key in values) + " WHERE id=?",
                       (*values.values(), job_id))

    def status(self):
        with self.lock:
            result = {**self.check, "checking": self.checking, "busy": self.busy}
        with self.connect() as db:
            row = db.execute("SELECT * FROM vllm_update_jobs ORDER BY started_at DESC LIMIT 1").fetchone()
            result["updated_at"] = db.execute("SELECT MAX(ended_at) FROM vllm_update_jobs WHERE status='completed'").fetchone()[0]
        result["job"] = dict(row) if row else None
        return observe_helper(result, "vllm")

    @staticmethod
    def local_image_id(image):
        try:
            return docker_api("GET", "/images/" + urllib.parse.quote(image, safe="") + "/json")["Id"]
        except RuntimeError as exc:
            if "Docker API 404" in str(exc):
                return None
            raise

    @staticmethod
    def local_digest(image):
        try:
            details = docker_api("GET", "/images/" + urllib.parse.quote(image, safe="") + "/json")
        except RuntimeError as exc:
            if "Docker API 404" in str(exc):
                return None
            raise
        prefix = image.rsplit(":", 1)[0] + "@"
        return next((digest[len(prefix):] for digest in details.get("RepoDigests", [])
                     if digest.startswith(prefix) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest[len(prefix):])), None)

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
            variant, image = image_for(self.manager.hardware())
            local_id = (self.local_image_id(GPU_COMPOSE_IMAGE) or self.local_image_id(image)
                        if variant == "cuda" else self.local_image_id(image))
            local_digest = (self.local_digest(GPU_COMPOSE_IMAGE) or self.local_digest(image)
                            if variant == "cuda" else self.local_digest(image))
            upstream = docker_hub_digest(image)
            result = {"checked_at": utc_now(), "update_available": local_digest != upstream,
                      "local_id": local_id, "upstream_id": upstream, "variant": variant,
                      "image": image, "error": None}
        except Exception as exc:
            result = {"checked_at": utc_now(), "update_available": None, "local_id": None,
                      "upstream_id": None, "variant": None, "image": None,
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

    def _helper(self, action, variant, old, job_id):
        name = "local-ai-vllm-update-" + job_id[:12]
        container = None
        try:
            container = docker_api("POST", "/containers/create?name=" + name, {
                "Image": HELPER_IMAGE, "Cmd": ["sh", "/stack/gpu_control/update-vllm.sh", action, variant],
                "Env": ["OLD_IMAGE_ID=" + (old or "none")],
                "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock",
                                         self._stack_dir() + ":/stack:ro"],
                               "NetworkMode": "bridge", "Memory": 768 * 2**20}})["Id"]
            docker_api("POST", "/containers/" + container + "/start")
            for attempt in range(900):
                state = docker_api("GET", "/containers/" + container + "/json")["State"]
                if not state.get("Running"):
                    raw = docker_api("GET", "/containers/" + container + "/logs?stdout=1&stderr=1&tail=20")
                    if state.get("ExitCode") != 0:
                        raise RuntimeError("vLLM update helper failed: " + docker_stream_text(raw)[-500:])
                    return
                if attempt % 6 == 0:
                    self._job(job_id, stage="pulling vLLM image and recreating installed services")
                time.sleep(2)
            raise TimeoutError("vLLM update exceeded 30 minutes")
        finally:
            if container:
                try:
                    docker_api("DELETE", "/containers/" + container + "?force=1")
                except RuntimeError:
                    pass

    @staticmethod
    def _active_builtin():
        for mode in BUILTIN_MODES:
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
        for _ in range(120):
            try:
                request = urllib.request.Request("http://nginx:8080/v1/models",
                    headers={"Authorization": "Bearer " + self.manager.api_key})
                with urllib.request.urlopen(request, timeout=5) as response:
                    payload = json.load(response)
                if expected in [item.get("id") for item in payload.get("data", [])]:
                    return True
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(3)
        return False

    def start_update(self):
        with self.lock:
            if self.busy or self.checking:
                raise RuntimeError("vLLM check or update already running")
            if not self.check.get("update_available"):
                raise ValueError("No vLLM update is currently detected; check again first")
            variant, image = image_for(self.manager.hardware())
            if (variant, image) != (self.check["variant"], self.check["image"]):
                raise ValueError("Detected vLLM platform changed; check again")
            old = (self.local_image_id(GPU_COMPOSE_IMAGE) or self.local_image_id(image)
                   if variant == "cuda" else self.local_image_id(image))
            if old != self.check["local_id"]:
                raise ValueError("Local vLLM image changed; check again")
            job_id = str(uuid.uuid4())
            with self.connect() as db:
                db.execute("INSERT INTO vllm_update_jobs(id,started_at,status,stage,variant,old_image) "
                           "VALUES(?,?,?,?,?,?)", (job_id, utc_now(), "running", "queued", variant, old))
            self.busy = True
        threading.Thread(target=self._update, args=(job_id, variant, image, old), daemon=True).start()
        return job_id

    def _update(self, job_id, variant, image, old):
        active = self._active_builtin() if variant == "cuda" else None
        try:
            self._job(job_id, stage="downloading vLLM image")
            self._helper("apply", variant, old, job_id)
            new = self.local_image_id(image)
            self._job(job_id, new_image=new, stage="checking active model")
            if not new:
                raise RuntimeError("Updated vLLM image is unavailable")
            if not self._wait_ready(active):
                self._job(job_id, stage="active model failed; restoring previous vLLM image")
                self._helper("rollback", variant, old, job_id)
                raise RuntimeError("Updated vLLM did not make the active model ready; previous image restored")
            self._job(job_id, status="completed", ended_at=utc_now(),
                      stage="vLLM updated; switcher-installed models use it when next activated")
        except Exception as exc:
            self._job(job_id, status="failed", stage="failed", ended_at=utc_now(),
                      error=f"{type(exc).__name__}: {str(exc)[:500]}")
        finally:
            with self.lock:
                self.busy = False
                self.check["checked_at"] = None
            self.check_async(force=True)
