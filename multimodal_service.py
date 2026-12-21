#!/usr/bin/env python3
"""Authenticated-internal HTTP front end and persistent task workers."""
import base64
import binascii
import io
import json
import os
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from multimodal_jobs import JobStore, PrivateJobStore, CPU_KINDS, GPU_KINDS
import multimodal_workers as workers
from multimodal_task_profile import select_task_models


ROOT = os.environ.get("MULTIMODAL_DATA", "/app/data/multimodal")
STORE = JobStore(ROOT + "/jobs.sqlite3", ROOT + "/artifacts")
PRIVATE_STORE = PrivateJobStore()
TOKEN = os.environ["MULTIMODAL_INTERNAL_KEY"]
CONTROLLER = os.environ.get("MULTIMODAL_CONTROLLER", "http://gpu-control:8001")
ROUTES = {"/v1/documents/parse": "pdf", "/v1/ocr": "ocr",
          "/v1/audio/transcriptions": "transcription", "/v1/audio/speech": "speech",
          "/v1/images/generations": "image", "/v1/images/edits": "image_edit",
          "/v1/videos/generations": "video",
          "/internal/audio-models/install": "audio_model_install"}


def controller(action, ident):
    body = json.dumps({"job_id": ident}).encode()
    request = urllib.request.Request(CONTROLLER + "/multimodal/" + action, data=body,
                                     headers={"Authorization": "Bearer " + TOKEN,
                                              "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600 if action == "release" else 180) as response:
        return json.load(response)


def worker(kinds):
    while True:
        private_job = PRIVATE_STORE.claim(kinds)
        store = PRIVATE_STORE if private_job else STORE
        job = private_job or STORE.claim(kinds)
        if job is None:
            time.sleep(1)
            continue
        leased = False
        job["_cancel_check"] = lambda ident=job["id"], owner=store: owner.cancel_requested(ident)
        try:
            workers.check_cancelled(job)
            payload = store.input(job)
            kind = job["kind"]
            if kind == "pdf":
                store.complete(job["id"], workers.pdf(job, payload))
            elif kind == "ocr":
                store.complete(job["id"], workers.ocr(job, payload))
            elif kind == "transcription":
                store.complete(job["id"], workers.transcription(job, payload))
            elif kind == "speech":
                result, artifact, mime = workers.speech(job)
                store.complete(job["id"], result, artifact, mime)
            elif kind == "audio_model_install":
                store.update(job["id"], stage="downloading audio model")
                store.complete(job["id"], workers.install_audio_model(job))
            elif kind in ("image", "image_edit", "video"):
                prepared = None
                if kind == "image_edit":
                    store.update(job["id"], stage="locating object and building mask")
                    prepared = workers.prepare_image_edit(job, payload, store.update)
                workers.check_cancelled(job)
                store.update(job["id"], stage="waiting for GPU")
                controller("acquire", job["id"])
                leased = True
                workers.check_cancelled(job)
                store.update(job["id"], stage="loading ComfyUI")
                ready_by = time.monotonic() + 300
                while True:
                    workers.check_cancelled(job)
                    try:
                        workers.comfy_request("/system_stats", timeout=5)
                        break
                    except Exception:
                        if time.monotonic() >= ready_by:
                            raise TimeoutError("ComfyUI did not become ready within five minutes")
                        time.sleep(5)
                result, artifact, mime = (workers.image_edit(job, prepared, store.update)
                                          if kind == "image_edit" else workers.video(job, store.update)
                                          if kind == "video" else workers.image(job, payload, store.update))
                store.update(job["id"], stage="restoring language model")
                release = controller("release", job["id"])
                leased = False
                restored = release.get("restored")
                if restored and restored != "media":
                    ready_by = time.monotonic() + 300
                    while True:
                        with urllib.request.urlopen(CONTROLLER + "/workload/status", timeout=10) as response:
                            state = json.load(response)
                        if state.get("mode") == restored and state.get("state") == "ready":
                            break
                        if time.monotonic() >= ready_by:
                            raise TimeoutError("Previous language model did not become ready within five minutes")
                        time.sleep(5)
                store.complete(job["id"], result, artifact, mime)
        except workers.JobCancelled:
            store.mark_cancelled(job["id"])
        except Exception as exc:
            store.fail(job["id"], str(exc))
        finally:
            if leased:
                try:
                    controller("release", job["id"])
                except Exception as exc:
                    store.update(job["id"], stage="completed; previous model restore failed: " + str(exc)[:160])


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value):
        raw = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def identity(self):
        if self.headers.get("X-Internal-Token") != TOKEN:
            self.reply(403, {"error": {"message": "Internal access only"}})
            return None
        owner = self.headers.get("X-AI-Client-ID", "")
        if not owner or len(owner) > 120:
            self.reply(400, {"error": {"message": "Missing client identity"}})
            return None
        return owner

    def do_POST(self):
        owner = self.identity()
        if owner is None:
            return
        if self.path == "/internal/jobs/cancel":
            if owner != "switcher-controller":
                self.reply(403, {"error": {"message": "Controller only"}})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 256:
                    raise ValueError("Invalid cancellation request")
                ident = json.loads(self.rfile.read(length))["id"]
                job = PRIVATE_STORE.get(ident) or STORE.get(ident)
                if not job:
                    self.reply(404, {"error": {"message": "Job not found"}})
                    return
                state = (PRIVATE_STORE if "artifact_data" in job else STORE).cancel(ident)
                if state is None:
                    self.reply(409, {"error": {"message": "Job already finished"}})
                    return
                if state["backend_ref"]:
                    for endpoint, body in (("/queue", {"delete": [state["backend_ref"]]}),
                                           ("/interrupt", {"prompt_id": state["backend_ref"]})):
                        try:
                            request = urllib.request.Request(os.environ.get("COMFY_INTERNAL_URL", "http://comfyui:8188")
                                                             + endpoint, data=json.dumps(body).encode(),
                                                             headers={"Content-Type": "application/json"})
                            with urllib.request.urlopen(request, timeout=5):
                                pass
                        except Exception:
                            pass
                self.reply(200, {"id": ident, "status": state["status"]})
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                self.reply(400, {"error": {"message": "Invalid cancellation request"}})
            return
        kind = ROUTES.get(self.path)
        if not kind:
            self.reply(404, {"error": {"message": "Unknown task route"}})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or not 1 <= int(length) <= 24 * 1024 * 1024:
            self.reply(413, {"error": {"message": "Request body must be 1–24 MiB"}})
            return
        try:
            request = json.loads(self.rfile.read(int(length)))
            if not isinstance(request, dict):
                raise ValueError("JSON object required")
            private = request.pop("private", False)
            if type(private) is not bool:
                raise ValueError("private must be true or false")
            if kind == "audio_model_install":
                if owner != "switcher-controller" or private:
                    raise ValueError("Audio model installation is controller-only")
                if (request.get("role"), request.get("model")) not in {
                    ("transcription", size) for size in ("tiny", "base", "small")
                } | {("speech", voice) for voice in ("en_US-lessac-medium", "en_US-joe-medium")}:
                    raise ValueError("Unsupported audio model")
            if private:
                request["_private"] = True
            profile = select_task_models(ROOT, os.environ.get("COMFY_MODEL_DIR", "/app/media_models"))
            request.pop("_profile_loras", None)
            if kind in ("image", "image_edit", "video"):
                request["_profile_loras"] = profile.get("loras", {})
            if kind == "transcription":
                request.setdefault("model", profile.get("asr_model", "tiny"))
            if kind == "speech":
                request.setdefault("model", profile.get("tts_model", "espeak-ng"))
            if kind == "image":
                if not profile.get("image_checkpoint"):
                    raise ValueError("Install an SDXL image checkpoint and select it in Task profiles")
                request.setdefault("checkpoint", profile.get("image_checkpoint"))
                has_references = bool(request.get("references")) or request.get("data") is not None
                request.setdefault("width", None if has_references else 1024)
                request.setdefault("height", None if has_references else 1024)
                request.setdefault("steps", 20)
                request.setdefault("reference_strength", 0.55)
            if kind == "image_edit":
                if not profile.get("image_checkpoint"):
                    raise ValueError("Install an SDXL image checkpoint and select it in Task profiles")
                request.setdefault("checkpoint", profile.get("image_edit_checkpoint"))
                request.setdefault("image_checkpoint", profile.get("image_checkpoint"))
                request.setdefault("mode", "auto")
                request.setdefault("strength", 0.55)
                request.setdefault("steps", 22)
            if kind == "video":
                if not profile.get("video_model"):
                    raise ValueError("Install a supported video bundle and select it in Task profiles")
                request.setdefault("model", profile.get("video_model"))
                if request["model"] != profile.get("video_model"):
                    raise ValueError("Select the video model in the active profile")
                request.setdefault("width", 512)
                request.setdefault("height", 512)
                if request["model"].lower().startswith("minimax_h3"):
                    request.setdefault("fps", 24)
                    request.setdefault("frames", 56)
                    request.setdefault("steps", 20)
                request.setdefault("frames", 33)
                request.setdefault("fps", 16)
                request.setdefault("steps", 30)
            data = request.pop("data", None)
            references = request.pop("references", None)
            mask = request.pop("mask", None)
            if kind == "image":
                if mask is not None:
                    raise ValueError("Image generation does not accept an edit mask")
                if data is not None and references is not None:
                    raise ValueError("Use data or references, not both")
                if data is not None:
                    references = [data]
                if references is None:
                    references = []
                if not isinstance(references, list) or len(references) > 3:
                    raise ValueError("Upload at most three reference images")
                decoded = []
                for encoded in references:
                    if not isinstance(encoded, str):
                        raise ValueError("Each reference must be base64 text")
                    raw = base64.b64decode(encoded, validate=True)
                    if not 1 <= len(raw) <= 8 * 1024 * 1024:
                        raise ValueError("Each reference must be 1–8 MiB")
                    decoded.append(raw)
                if sum(map(len, decoded)) > 16 * 1024 * 1024:
                    raise ValueError("Reference images total more than 16 MiB")
                archive = io.BytesIO()
                if decoded:
                    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
                        for index, raw in enumerate(decoded, 1):
                            bundle.writestr(f"reference-{index}.bin", raw)
                payload = archive.getvalue()
            elif kind in {"pdf", "ocr", "transcription", "image_edit"}:
                if references is not None:
                    raise ValueError("This task does not accept reference images")
                if not isinstance(data, str):
                    raise ValueError("Base64 data field is required")
                payload = base64.b64decode(data, validate=True)
                if not 1 <= len(payload) <= 16 * 1024 * 1024:
                    raise ValueError("Input must be 1–16 MiB")
                if kind == "pdf" and not payload.startswith(b"%PDF-"):
                    raise ValueError("Input is not a PDF")
                if kind == "image_edit" and mask is not None:
                    if not isinstance(mask, str):
                        raise ValueError("Mask must be a base64 PNG")
                    mask_data = base64.b64decode(mask, validate=True)
                    if not 1 <= len(mask_data) <= 8 * 1024 * 1024 or len(payload) + len(mask_data) > 16 * 1024 * 1024:
                        raise ValueError("Image and mask must total no more than 16 MiB")
                    archive = io.BytesIO()
                    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
                        bundle.writestr("source.bin", payload)
                        bundle.writestr("mask.bin", mask_data)
                    payload = archive.getvalue()
                    request["_has_mask"] = True
                elif mask is not None:
                    raise ValueError("Only image editing accepts a mask")
            else:
                payload = b""
                if data is not None or references is not None or mask is not None:
                    raise ValueError("This task does not accept uploaded data")
            job = (PRIVATE_STORE if private else STORE).submit(owner, kind, request, payload)
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            self.reply(400, {"error": {"message": str(exc)}})
            return
        self.reply(202, {"id": job["id"], "status": "queued", "kind": kind, "private": private,
                         "status_url": "/v1/jobs/" + job["id"]})

    def do_GET(self):
        owner = self.identity()
        if owner is None:
            return
        path = self.path.split("?", 1)[0]
        if path == "/internal/jobs/active":
            if owner != "switcher-controller":
                self.reply(403, {"error": {"message": "Controller only"}})
                return
            rows = [dict(row, private=False) for row in STORE.active()]
            rows.extend(dict(row, private=True) for row in PRIVATE_STORE.active())
            self.reply(200, {"jobs": rows})
            return
        if path == "/v1/jobs":
            self.reply(200, {"data": [self.public(job) for job in STORE.list(owner)]})
            return
        parts = path.strip("/").split("/")
        if len(parts) not in (3, 4) or parts[:2] != ["v1", "jobs"]:
            self.reply(404, {"error": {"message": "Unknown task route"}})
            return
        try:
            job = PRIVATE_STORE.get(parts[2], owner) or STORE.get(parts[2], owner)
        except ValueError:
            job = None
        if job is None:
            self.reply(404, {"error": {"message": "Job not found"}})
            return
        if len(parts) == 3:
            self.reply(200, self.public(job))
            return
        if parts[3] != "result" or job["status"] != "completed" or not job["result_name"]:
            self.reply(404, {"error": {"message": "Result not available"}})
            return
        data = (PRIVATE_STORE if "artifact_data" in job else STORE).artifact(job)
        self.send_response(200)
        self.send_header("Content-Type", job["result_type"] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self):
        owner = self.identity()
        if owner is None:
            return
        parts = self.path.strip("/").split("/")
        if len(parts) != 3 or parts[:2] != ["v1", "jobs"] or not PRIVATE_STORE.delete(parts[2], owner):
            self.reply(404, {"error": {"message": "Private job not found or still running"}})
            return
        self.reply(200, {"deleted": True})

    @staticmethod
    def public(job):
        return {key: job[key] for key in ("id", "kind", "status", "created_at", "updated_at",
                                        "started_at", "completed_at", "attempts", "stage", "result", "error")}


if __name__ == "__main__":
    for kinds in (CPU_KINDS, GPU_KINDS):
        threading.Thread(target=worker, args=(kinds,), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8003), Handler).serve_forever()
