#!/usr/bin/env python3
"""Small, fixed-action model switch. Only nginx should expose this service."""
import html
import http.client
import datetime as dt
from email.parser import BytesParser
from email.policy import default as email_policy
import base64
import json
import io
import zipfile
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from benchmarks import BenchmarkManager, MODELS
import benchmark_views
from model_catalog import BY_ID, ModelManager, model_display_name
from engine_runtime import GUFO_IMAGE, parse_prometheus, strata_image
from media_catalog import MediaManager, MEDIA_BY_ID, H3_ASSETS, h3_models
from catalog_discovery import CatalogDiscovery
from civitai_catalog import CivitaiCatalog
from engine_updates import BasaltUpdates, EngineUpdates, StrataUpdates, UpdateAll
from vllm_updates import VllmUpdates
from context_tuning import ContextTuner, context_presets
from webui_updates import WebUIUpdates
from sharing import SharingManager, FIELDS
from gpu_metrics import GPUMonitor
from parallel_tuning import ParallelTuner
import sharing_views
import model_views
import harness_views
import multimodal_profiles
import image_edit_views

PROFILE_PATH = "/app/data/multimodal/active_profile.json"
PROFILE_LIBRARY_PATH = "/app/data/multimodal/profile_library.json"
AUDIO_SEARCH = {"transcription": {"query": "", "items": []}, "speech": {"query": "", "items": []}}
AUDIO_MODELS = {
    "transcription": [(size, f"Systran/faster-whisper-{size}") for size in ("tiny", "base", "small")],
    "speech": [(voice, "rhasspy/piper-voices") for voice in ("en_US-lessac-medium", "en_US-joe-medium")],
}


def search_audio_models(role, query):
    if role not in AUDIO_MODELS or not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError("Enter a 2–100 character transcription or speech search")
    query = query.strip()
    matching = [(model, repo) for model, repo in AUDIO_MODELS[role]
                if all(term in (model + " " + repo).lower() for term in query.lower().removeprefix("https://huggingface.co/").strip("/").split())]
    items = []
    for model, repo in matching:
        url = "https://huggingface.co/api/models/" + urllib.parse.quote(repo, safe="/")
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ai-model-switcher/1"}), timeout=20) as response:
            info = json.load(response)
        if info.get("gated") or info.get("private"):
            continue
        items.append({"model": model, "repo": repo})
    AUDIO_SEARCH[role] = {"query": query, "items": items}
    return items


def audio_install_jobs():
    path = Path("/app/data/multimodal/jobs.sqlite3")
    if not path.is_file():
        return []
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT id, status, stage, error, request_json, created_at FROM jobs "
            "WHERE owner='switcher-controller' AND kind='audio_model_install' "
            "ORDER BY rowid DESC LIMIT 20")]


def uninstall_audio_model(role, model):
    if (role, model) not in {(kind, name) for kind, choices in AUDIO_MODELS.items()
                              for name, _ in choices}:
        raise ValueError("Unsupported audio model")
    active = multimodal_profiles.load(PROFILE_PATH) or {}
    selected = active.get("asr_model" if role == "transcription" else "tts_model")
    if selected == model:
        raise ValueError("Select a different audio model in the active Task profile first")
    root = Path("/app/data/multimodal")
    if role == "transcription":
        target = root / "asr-models" / ("models--Systran--faster-whisper-" + model)
        if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unsafe audio model path")
        if target.is_dir():
            shutil.rmtree(target)
    else:
        for suffix in (".onnx", ".onnx.json"):
            target = root / "piper-voices" / (model + suffix)
            if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
                raise ValueError("Unsafe audio model path")
            target.unlink(missing_ok=True)


def profile_model_info(modes=()):
    installed = {"hf-" + item["candidate_id"]: item for item in MODEL_MANAGER.installed()}
    text = {}
    for mode in modes:
        item = installed.get(mode)
        catalog = BY_ID.get(item["candidate_id"], {}) if item else {}
        name = model_display_name(item) if item else MODELS[mode][0]
        ablit = bool(catalog.get("ablit") or any(word in name.lower()
                     for word in ("abliterat", "ablit", "uncensored", "nsfw")))
        features = catalog.get("features") or "Installed language model; specialization unverified"
        coder = "coder" in name.lower() or "coding" in features.lower()
        text[mode] = {"name": name, "features": features,
                      "description": features + ("; altered alignment" if ablit else ""),
                      "pros": ("Code-focused option" if coder else "Available for local text tasks") +
                              ("; fewer prompt refusals may be possible" if ablit else ""),
                      "cons": ("Alignment changes may affect accuracy and tool use" if ablit else
                               "Task quality should be checked with local benchmarks"),
                      "context_tokens": item.get("context_tokens") if item else None,
                      "ablit": ablit}
    media = Path("/app/media_models") / "checkpoints"
    image = {}
    edit = {}
    for path in media.glob("*.safetensors"):
        match = next((bundle for bundle in MEDIA_BY_ID.values() if any(
            destination == "checkpoints/" + path.name for _, _, destination in bundle["files"])), None)
        name = match["name"] if match else path.stem
        if "inpaint" in path.name.lower():
            edit[path.name] = {"name": name, "description": "Installed mask-based inpainting checkpoint",
                               "pros": "Can fill a selected object mask",
                               "cons": "Compatibility and result quality require a test edit",
                               "rank": 1}
        else:
            image[path.name] = {"name": name,
                                "description": match["use"] if match else "Installed checkpoint; architecture unverified",
                                "pros": "Installed and selectable; no download required",
                                "cons": "Built-in generation currently expects SDXL-style checkpoints",
                                "rank": match.get("priority", 0) if match else 0}
    video = {name: {"name": "MiniMax H3 · " + name, "description": "Text to video at 24 fps",
                    "pros": "Model-only LoRA support", "cons": "Large encoder and silent WebM output", "rank": 2}
             for name in h3_models(Path("/app/media_models"))}
    for path in (Path("/app/media_models") / "diffusion_models").glob("wan2.1_t2v_*.safetensors"):
        known = "1.3b" in path.name.lower()
        video[path.name] = {"name": path.stem.replace("_", " "),
                            "description": "Wan 2.1 text-to-video" + ("; custom variant" if not known else ""),
                            "pros": "Installed and selectable; alternate prompt alignment if provided by its publisher",
                            "cons": "Short silent clips; custom variants require a trial render",
                            "rank": 2 if known else 1}
    asr = {"tiny": {"name": "Whisper tiny", "description": "Speech transcription",
                     "pros": "Fastest and smallest", "cons": "Lowest expected accuracy of the three", "rank": 1},
           "base": {"name": "Whisper base", "description": "Speech transcription",
                     "pros": "Balanced size and accuracy", "cons": "Slower than tiny", "rank": 3},
           "small": {"name": "Whisper small", "description": "Speech transcription",
                      "pros": "More capacity for difficult speech", "cons": "Slowest and largest of the three", "rank": 2}}
    tts = {"espeak-ng": {"name": "eSpeak NG", "description": "Built-in speech synthesis; no model download",
                         "pros": "Fast, small, works offline", "cons": "Synthetic-sounding voice", "rank": 1},
           "en_US-lessac-medium": {"name": "Piper Lessac medium", "description": "English US neural speech voice",
                                   "pros": "Natural-sounding CPU speech", "cons": "Downloads on first use; slower to start", "rank": 3},
           "en_US-joe-medium": {"name": "Piper Joe medium", "description": "English US neural speech voice",
                                "pros": "Alternative voice on CPU", "cons": "Downloads on first use; slower to start", "rank": 2}}
    return {"text": text, "image": image, "image_edit": edit, "video": video, "asr": asr, "tts": tts}


def profile_media(hardware, owned_media):
    checkpoints = sorted(path.name for path in (Path("/app/media_models") / "checkpoints").glob("*.safetensors"))
    supported_image_files = {Path(item["destination"]).name for item in owned_media
                             if item["role"] == "image" and item["destination"].startswith("checkpoints/")}
    supported_image_files.update(Path(item["destination"]).name for item in CIVITAI.installed("image")
                                 if item.get("profile_ready") and item["destination"].startswith("checkpoints/"))
    image_checkpoints = [name for name in checkpoints if
                         ("inpaint" not in name.lower() and ("xl" in name.lower() or "sdxl" in name.lower()))
                         or name in supported_image_files]
    civitai_inpaint = CIVITAI.installed("inpainting")
    unsupported_inpaint = {Path(item["destination"]).name for item in civitai_inpaint
                           if not item.get("profile_ready")}
    selectable_inpaint = {Path(item["destination"]).name for item in owned_media
                          if item["role"] == "inpainting" and item["destination"].startswith("checkpoints/")}
    selectable_inpaint.update(Path(item["destination"]).name for item in civitai_inpaint
                              if item.get("profile_ready") and item["destination"].startswith("checkpoints/"))
    edit_checkpoints = [name for name in checkpoints if name in selectable_inpaint or
                        ("inpaint" in name.lower() and name not in unsupported_inpaint)]
    media_ready = (hardware.get("gpu_provider") == "nvidia" and
                   workload_state(MEDIA) != "not created")
    media_models = Path("/app/media_models")
    video_companions = ("text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                        "vae/wan_2.1_vae.safetensors")
    video_bundles = (sorted(path.name for path in (media_models / "diffusion_models").glob(
        "wan2.1_t2v_*.safetensors")) if media_ready and all(
            (media_models / name).is_file() for name in video_companions) else [])
    if media_ready and all((media_models / name).is_file() for name in H3_ASSETS):
        video_bundles.extend(h3_models(media_models))
    return media_ready, checkpoints, video_bundles, image_checkpoints, edit_checkpoints


def adapter_inventory(owned_media, video_bundles, image_checkpoints, edit_checkpoints):
    adapters = MEDIA_MANAGER.adapters(owned_media)
    roles = {name: label for label, names in (("Image", image_checkpoints), ("Inpainting", edit_checkpoints),
                                               ("Video", video_bundles)) for name in names}
    for item in adapters:
        item["workflows"] = {name: roles.get(name, "Manual ComfyUI workflow")
                             for name, match in item["matches"].items() if match.startswith("Likely")}
    return adapters


def installed_images(hardware):
    images = docker("GET", "/images/json")
    engine_images = {ref for image in images for ref in
                     (image.get("RepoTags") or []) + (image.get("RepoDigests") or [])}
    for image in images:
        if "local-ai/basalt:current" in (image.get("RepoTags") or []):
            engine_images.add("basalt-version:" + (image.get("Labels") or {}).get("local-ai.basalt", ""))
    try:
        if MODEL_MANAGER.selected_strata_image(hardware) in engine_images:
            engine_images.add("strata-selected")
    except ValueError:
        pass
    return engine_images


def profile_recommendations():
    hardware = MODEL_MANAGER.hardware()
    available = {mode for mode, (_, container) in MODELS.items()
                 if mode not in ("media", "hf-qwen3-06b-planner") and
                 workload_state(container) != "not created"}
    owned_media = MEDIA_MANAGER.owned()
    media_ready, checkpoints, video_bundles, image_checkpoints, edit_checkpoints = profile_media(hardware, owned_media)
    rows = multimodal_profiles.recommend(hardware, available, media_ready,
                                         os.environ.get("AI_MULTIMODAL_ENABLED") == "1", checkpoints,
                                         active_mode(), video_bundles, image_checkpoints, edit_checkpoints)
    info = profile_model_info(available)
    for row in rows:
        if row["text_modes"]:
            row["text_mode"] = max(row["text_modes"], key=lambda mode:
                multimodal_profiles.text_fit(info["text"].get(mode, {}), row["id"]))
    rows = multimodal_profiles.profile_rows(rows, multimodal_profiles.load_library(PROFILE_LIBRARY_PATH))
    adapters = adapter_inventory(owned_media, video_bundles, image_checkpoints, edit_checkpoints)
    for row in rows:
        row["adapters"] = adapters
    return hardware, rows


def image_edit_job(ident, kind="image_edit"):
    try:
        if uuid.UUID(ident).version != 4:
            return None
    except (ValueError, TypeError):
        return None
    path = Path("/app/data/multimodal/jobs.sqlite3")
    if not path.is_file():
        return None
    db = sqlite3.connect(path)
    try:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM jobs WHERE id=? AND owner='switcher-admin' AND kind=?",
                         (ident, kind)).fetchone()
    finally:
        db.close()
    return dict(row) if row else None


def image_preview(data, content_type, query):
    values = urllib.parse.parse_qs(query).get("index", ["1"])
    if len(values) != 1 or values[0] not in ("1", "2", "3"):
        raise ValueError("Invalid preview index")
    index = int(values[0])
    if content_type == "image/png":
        if index != 1:
            raise ValueError("No image at that index")
        return data
    if content_type != "application/zip":
        raise ValueError("Unsupported result type")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        name = f"generated-{index:02}.png"
        if archive.getinfo(name).file_size > 32 * 1024 * 1024:
            raise ValueError("Image preview is too large")
        return archive.read(name)


def usage_window(query, prefix=""):
    """Read a bounded window for the shared and per-key usage views."""
    amount = query.get(prefix + "amount", ["24"])
    unit = query.get(prefix + "unit", ["hours"])
    if len(amount) != 1 or not amount[0].isdecimal() or len(unit) != 1:
        raise ValueError("Choose a valid usage window")
    return int(amount[0]), unit[0]

SOCKET = "/var/run/docker.sock"
LLM = "local-ai-llm"
CPU_TINY = "local-ai-cpu-tiny"
CPU_4B = "local-ai-cpu-4b"
QWEN4B = "local-ai-qwen4b"
HUIHUI = "local-ai-huihui"
FLINT_IQ4 = "local-ai-flint-iq4"
FLINT_Q3 = "local-ai-flint-q3"
DEEPSEEK = "local-ai-deepseek-v4-distill"
QWEN38 = "local-ai-qwen38-ablit"
GEMMA4 = "local-ai-gemma4-ablit"
VISION = "local-ai-vision"
MEDIA = "local-ai-comfyui"
PLANNER = "local-ai-planner"
PLANNER_FILENAME = "Qwen3-0.6B-Q8_0.gguf"
ASSET_PATH = "/app/assets/gpu-workstation.webp"
ORIGIN = os.environ["CONTROL_ORIGIN"]
WEB_URL = os.environ["WEB_URL"]
COMFY_URL = os.environ["COMFY_URL"]
PUBLIC_API_URL = os.environ.get("PUBLIC_API_URL", ORIGIN.rsplit(":", 1)[0] + ":8080/v1")
CSRF = os.environ["CONTROL_CSRF_TOKEN"]
SELECTED_MODES = {value for value in os.environ.get("AI_SELECTED_MODELS", "").split(",") if value}
LOCK = threading.RLock()
LAST_SWITCH_MODE = None
ENGINE_SWITCHING = False
MEDIA_LEASE_PATH = Path("/app/data/multimodal/gpu_lease.json")
try:
    MEDIA_LEASE = json.loads(MEDIA_LEASE_PATH.read_text())
except (OSError, ValueError):
    MEDIA_LEASE = None
BUILTIN_LABELS = {
    "cpu-tiny": "Qwen3 0.6B Q8 CPU (local-cpu-tiny)",
    "cpu-4b": "Qwen3 4B Q4 CPU (local-cpu-4b)",
    "llm": "Qwen3 Coder 30B-A3B (local-coder)",
    "qwen4b": "Qwen3 4B Instruct 2507 (local-qwen4b)",
    "huihui": "Huihui Qwen3.6 35B-A3B Q3_K (local-huihui)",
    "flint-iq4": "Flint 40B-A2.5B IQ4_XS (local-flint-iq4)",
    "flint-q3": "Flint 40B-A2.5B Q3_K_M (local-flint-q3)",
    "deepseek": "DeepSeek V4 Pro distill / Qwen3.5 9B abliterated Q5_K_M (local-deepseek-v4-distill)",
    "qwen38": "Qwen3.8 35B-A3B MoE distill abliterated (local-qwen38-ablit)",
    "gemma4": "Huihui Gemma 4 26B-A4B abliterated Q4_K_M (local-gemma4-ablit)",
    "vision": "Qwen3-VL 30B-A3B (local-vision)",
}


class UnixConnection(http.client.HTTPConnection):
    def __init__(self):
        super().__init__("localhost", timeout=45)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def docker(method, path):
    conn = UnixConnection()
    try:
        conn.request(method, path, headers={"Host": "localhost", "Content-Length": "0"})
        resp = conn.getresponse()
        body = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"Docker API {resp.status}: {body[:240].decode('utf-8', 'replace')}")
        return json.loads(body) if body else None
    finally:
        conn.close()


def running(name):
    try:
        return bool(docker("GET", f"/containers/{name}/json")["State"]["Running"])
    except RuntimeError as exc:
        if "Docker API 404" in str(exc):
            return False
        raise


def workload_state(name):
    try:
        state = docker("GET", f"/containers/{name}/json")["State"]
    except RuntimeError as exc:
        if "Docker API 404" in str(exc):
            return "not created"
        raise
    status = state.get("Status", "unknown")
    if status == "running":
        return state.get("Health", {}).get("Status", "running")
    if status in ("exited", "dead"):
        return f"{status} (exit {state.get('ExitCode', '?')})"
    return status


def switch(target, internal=False, engine=None):
    global LAST_SWITCH_MODE, ENGINE_SWITCHING
    workloads = {mode: container for mode, (_, container) in MODELS.items()}
    if target not in workloads:
        raise ValueError("Unknown mode")
    if SELECTED_MODES and target not in SELECTED_MODES and not target.startswith("hf-"):
        raise ValueError("This workload was not selected at installation")
    if not SELECTED_MODES and workload_state(workloads[target]) == "not created":
        raise ValueError("This workload is not installed")
    if ENGINE_UPDATES.busy or STRATA_UPDATES.busy or VLLM_UPDATES.busy or CONTEXT_TUNER.busy or PARALLEL_TUNER.busy or MODEL_MANAGER.busy:
        raise RuntimeError("Wait for the model operation or context change to finish before switching models")
    with LOCK:
        if ALL_UPDATES.busy:
            raise RuntimeError("Wait for Update All to finish")
        if MEDIA_LEASE and not internal:
            raise RuntimeError("An image job is using the GPU; wait for it to finish")
        old_mode = LAST_SWITCH_MODE
        start_name = workloads[target]
        change = None
        backup = None
        change_requested = False
        started_here = False
        if engine is None and target.startswith("hf-") and active_engine(target) in ("basalt", "gufo"):
            engine = active_engine(target)
        if engine is not None and target.startswith("hf-"):
            row = next((item for item in MODEL_MANAGER.installed() if item["candidate_id"] == target[3:]), None)
            if not row or engine not in model_views.selectable_engines(row, MODEL_MANAGER.hardware()):
                raise ValueError("The selected model does not support that engine on this host")
            change_requested = row["engine"] != engine
            if row["engine"] != engine:
                image = (GUFO_IMAGE if engine == "gufo" else
                         MODEL_MANAGER.selected_strata_image(MODEL_MANAGER.hardware()) if engine == "strata" else
                         MODEL_MANAGER.runtime_image(row["format"], row["runtime"]))
                MODEL_MANAGER._ensure_image(image)
        elif engine is not None and engine != active_engine(target):
            raise ValueError("The selected installer model does not support that engine")
        change_needed = change_requested
        if change_needed:
            with MODEL_MANAGER.lock:
                if MODEL_MANAGER.busy:
                    raise RuntimeError("A model operation is already running")
                MODEL_MANAGER.busy = True
            ENGINE_SWITCHING = True
        elif not change_requested:
            backup = MODEL_MANAGER.ensure_current_engine(target)
        previous = []
        try:
            previous = [name for name in workloads.values() if name != start_name and running(name)]
            for name in previous:
                docker("POST", f"/containers/{name}/stop?t=30")
            if change_needed:
                if running(start_name):
                    docker("POST", f"/containers/{start_name}/stop?t=120")
                    previous.append(start_name)
                change = MODEL_MANAGER.prepare_engine_change(target, engine)
            if not running(start_name):
                docker("POST", f"/containers/{start_name}/start")
                started_here = True
            if change or (started_here and target.startswith("hf-") and active_engine(target) in ("gufo", "strata", "basalt")):
                for _ in range(180):
                    state = workload_state(start_name)
                    if state.startswith(("exited", "dead")):
                        raise RuntimeError("Selected engine exited while loading the model")
                    try:
                        if engine == "gufo":
                            with urllib.request.urlopen("http://" + start_name + ":8080/ready", timeout=4) as response:
                                if json.load(response).get("status") != "ready":
                                    raise ValueError("Gufo is loading")
                        if active_engine(target) == "basalt":
                            health = urllib.request.Request("http://" + start_name + ":8080/health",
                                headers={"Authorization": "Bearer " + MODEL_MANAGER.api_key})
                            with urllib.request.urlopen(health, timeout=4) as response:
                                if not json.load(response).get("loaded"):
                                    raise ValueError("Basalt is loading")
                        request = urllib.request.Request("http://" + start_name + ":8080/v1/models",
                                                         headers={"Authorization": "Bearer " + MODEL_MANAGER.api_key})
                        with urllib.request.urlopen(request, timeout=4) as response:
                            data = json.load(response)
                        if any(isinstance(item, dict) and item.get("id") and
                               (engine != "gufo" or item["id"] == MODELS[target][0])
                               for item in data.get("data", [])):
                            break
                    except (OSError, ValueError, KeyError):
                        pass
                    time.sleep(2)
                else:
                    raise RuntimeError("Selected engine did not become ready within six minutes")
            MODEL_MANAGER.finish_engine_recreation(target, backup, True)
            MODEL_MANAGER.finish_engine_change(change, True)
            LAST_SWITCH_MODE = target
            try:
                SHARING.settings(MODEL_MANAGER.hardware(), active_server_slots())
            except Exception:
                pass
        except Exception:
            if started_here and running(start_name):
                try:
                    docker("POST", f"/containers/{start_name}/stop?t=120")
                except Exception:
                    pass
            if change:
                MODEL_MANAGER.finish_engine_change(change, False)
            else:
                MODEL_MANAGER.finish_engine_recreation(target, backup, False)
            for name in previous:
                try:
                    docker("POST", f"/containers/{name}/start")
                except Exception:
                    pass
            LAST_SWITCH_MODE = old_mode
            raise
        finally:
            if change_needed:
                ENGINE_SWITCHING = False
                MODEL_MANAGER._finish_operation()


BENCHMARKS = BenchmarkManager(switch)
MODEL_MANAGER = ModelManager(BENCHMARKS.path, os.environ["BENCHMARK_API_KEY"])
MEDIA_MANAGER = MediaManager(BENCHMARKS.path)
CIVITAI = CivitaiCatalog(BENCHMARKS.path, os.environ["MEDIA_MODEL_DIR"], "/app/data/civitai-token")
DISCOVERY = CatalogDiscovery(BENCHMARKS.path, MODEL_MANAGER)
ENGINE_UPDATES = EngineUpdates(BENCHMARKS.path, os.environ["BENCHMARK_API_KEY"])
BASALT = BasaltUpdates(BENCHMARKS.path)
STRATA_UPDATES = StrataUpdates(BENCHMARKS.path, MODEL_MANAGER)
VLLM_UPDATES = VllmUpdates(BENCHMARKS.path, MODEL_MANAGER)
ALL_UPDATES = UpdateAll(ENGINE_UPDATES, STRATA_UPDATES, VLLM_UPDATES, BASALT)
CONTEXT_TUNER = ContextTuner(BENCHMARKS.path, MODEL_MANAGER, os.environ["BENCHMARK_API_KEY"])
WEBUI_UPDATES = WebUIUpdates(BENCHMARKS.path)
SHARING = SharingManager(BENCHMARKS.path)
GPU_MONITOR = GPUMonitor()
PARALLEL_TUNER = ParallelTuner(BENCHMARKS.path, MODEL_MANAGER, os.environ["BENCHMARK_API_KEY"])


def active_mode():
    active = [mode for mode, (_, container) in MODELS.items() if running(container)]
    return active[0] if len(active) == 1 else None


def active_engine(mode=None):
    mode = mode or active_mode()
    if not mode or mode == "media":
        return None
    if mode.startswith("hf-"):
        row = next((item for item in MODEL_MANAGER.installed() if item["candidate_id"] == mode[3:]), None)
        return row.get("engine") if row else None
    if mode in ("llm", "qwen4b", "vision"):
        return "vllm"
    return "llama_cpp" if mode in ("cpu-tiny", "cpu-4b", "huihui", "flint-iq4", "flint-q3",
                                    "deepseek", "qwen38", "gemma4") else None


def engine_metrics_snapshot():
    mode = active_mode()
    engine = active_engine(mode)
    if engine not in ("gufo", "strata", "llama_cpp", "vllm"):
        return {"engine": None, "metrics": {}, "status": "No active language engine"}
    name = MODELS[mode][1]
    port = "8000" if engine == "vllm" else "8080"
    request = urllib.request.Request("http://" + name + ":" + port + "/metrics",
                                     headers={"Authorization": "Bearer " + MODEL_MANAGER.api_key,
                                              "Accept": "text/plain"})
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("Metrics response exceeded the size limit")
        metrics = parse_prometheus(raw.decode("utf-8", "replace"), engine)
        return {"engine": engine, "metrics": metrics,
                "status": "Live engine readings" if metrics else "This engine has not reported metrics yet"}
    except (OSError, ValueError) as exc:
        return {"engine": engine, "metrics": {}, "status": "Engine metrics unavailable: " + type(exc).__name__}


def planner_available():
    return (Path(os.environ["MODEL_DIR"]) / PLANNER_FILENAME).is_file() and \
        workload_state(PLANNER) != "not created"


def configure_planner(enabled):
    if not enabled:
        if running(PLANNER):
            docker("POST", f"/containers/{PLANNER}/stop?t=20")
        return
    if not planner_available():
        raise ValueError("Install the Qwen3 0.6B CPU planner from Task profiles, then enable orchestration")
    started = False
    if not running(PLANNER):
        docker("POST", f"/containers/{PLANNER}/start")
        started = True
    try:
        for _ in range(90):
            try:
                request = urllib.request.Request("http://planner:8080/v1/models",
                    headers={"Authorization": "Bearer " + os.environ["BENCHMARK_API_KEY"]})
                with urllib.request.urlopen(request, timeout=3) as response:
                    if any(item.get("id") == "local-planner" for item in json.load(response).get("data", [])):
                        return
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(2)
        raise RuntimeError("CPU planner did not become ready within three minutes")
    except Exception:
        if started:
            try:
                docker("POST", f"/containers/{PLANNER}/stop?t=10")
            except Exception:
                pass
        raise


def media_lease(action, job_id):
    """Reserve the sole GPU for one ComfyUI job and restore its prior model."""
    global MEDIA_LEASE
    with LOCK:
        if action == "acquire":
            if ALL_UPDATES.busy:
                raise RuntimeError("Wait for Update All to finish")
            if MEDIA_LEASE:
                if MEDIA_LEASE["job_id"] == job_id:
                    if active_mode() != "media":
                        switch("media", internal=True)
                    return {"state": "leased", "previous": MEDIA_LEASE["previous"]}
                raise RuntimeError("The GPU is reserved for another image job")
            if workload_state(MEDIA) == "not created":
                raise ValueError("ComfyUI is not installed; select it in the installer")
            previous = active_mode()
            MEDIA_LEASE = {"job_id": job_id, "previous": previous}
            MEDIA_LEASE_PATH.parent.mkdir(parents=True, exist_ok=True)
            MEDIA_LEASE_PATH.write_text(json.dumps(MEDIA_LEASE))
            try:
                if previous != "media":
                    switch("media", internal=True)
            except Exception:
                MEDIA_LEASE = None
                MEDIA_LEASE_PATH.unlink(missing_ok=True)
                raise
            return {"state": "leased", "previous": previous}
        if action == "release":
            if not MEDIA_LEASE or MEDIA_LEASE["job_id"] != job_id:
                raise ValueError("Image job does not own the GPU lease")
            previous = MEDIA_LEASE["previous"]
            if previous and previous != "media":
                switch(previous, internal=True)
            elif previous is None and running(MEDIA):
                docker("POST", f"/containers/{MEDIA}/stop?t=30")
            MEDIA_LEASE = None
            MEDIA_LEASE_PATH.unlink(missing_ok=True)
            return {"state": "released", "restored": previous}
        raise ValueError("Unknown GPU lease action")


def workload_snapshot():
    """Report readiness from the public model API, not just Docker's running flag."""
    mode = active_mode() or LAST_SWITCH_MODE
    if not mode or mode not in MODELS:
        return {"mode": None, "state": "idle", "detail": "No model is running", "api_id": None}
    api_id, container = MODELS[mode]
    state = workload_state(container)
    if state.startswith(("exited", "dead")) or state in ("not created", "created", "unhealthy"):
        return {"mode": mode, "state": "failed", "detail": "Container " + state, "api_id": api_id}
    if state not in ("running", "healthy", "starting"):
        return {"mode": mode, "state": "loading", "detail": "Container " + state, "api_id": api_id}
    if mode == "media":
        ready = state == "healthy"
        native_context = None
    else:
        ready = False
        native_context = None
        try:
            request = urllib.request.Request("http://nginx:8080/v1/models",
                                             headers={"Authorization": "Bearer " + os.environ["BENCHMARK_API_KEY"]})
            with urllib.request.urlopen(request, timeout=3) as response:
                item = next((item for item in json.load(response).get("data", [])
                             if isinstance(item, dict) and item.get("id") == api_id), None)
                ready = bool(item) and (active_engine(mode) != "basalt" or state == "healthy")
                if item:
                    candidate = (item.get("meta") or {}).get("n_ctx_train")
                    if isinstance(candidate, int) and candidate > 0:
                        native_context = candidate
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return {"mode": mode, "state": "ready" if ready else "loading",
            "detail": ("ComfyUI is ready; the language model API is unavailable until you select a language model"
                       if mode == "media" and ready else "Ready for requests" if ready else
                       "Model is loading; API requests may fail until ready"),
            "api_id": api_id, "native_context_tokens": native_context}


def active_server_slots():
    mode = active_mode()
    if not mode or mode == "media":
        return 1
    try:
        config = docker("GET", "/containers/" + MODELS[mode][1] + "/json")["Config"]
        if config.get("Labels", {}).get("local-ai.engine") == "strata":
            env = dict(item.split("=", 1) for item in config.get("Env", []) if "=" in item)
            return max(1, int(env["PARALLEL"]))
        command = config["Cmd"]
        for flag in ("--parallel", "--max-num-seqs", "--sessions"):
            if flag in command:
                return max(1, int(command[command.index(flag) + 1]))
    except (RuntimeError, KeyError, ValueError, IndexError):
        pass
    return 1


def verify_sharing_settings(expected):
    request = urllib.request.Request("http://fairness-gateway:8002/gateway/health",
                                     headers={"Authorization": "Bearer " + os.environ["BENCHMARK_API_KEY"]})
    with urllib.request.urlopen(request, timeout=5) as response:
        reported = json.load(response)["policy"]
    if any(reported.get(key) != expected[key] for key in FIELDS):
        raise RuntimeError("Gateway did not load the requested sharing limits")


def active_queue():
    """Combine task and download queues without exposing payloads or client identities."""
    rows = []
    error = None
    try:
        request = urllib.request.Request("http://multimodal:8003/internal/jobs/active",
                                         headers={"X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                  "X-AI-Client-ID": "switcher-controller"})
        with urllib.request.urlopen(request, timeout=4) as response:
            tasks = json.load(response)["jobs"]
        rows.extend({"id": item["id"], "source": "task", "name": item["kind"] + (" (private)" if item.get("private") else ""),
                     "status": item["status"], "stage": item["stage"], "created_at": item["created_at"]}
                    for item in tasks)
    except Exception:
        error = "Task worker status is unavailable; download jobs are still shown."
    with sqlite3.connect(BENCHMARKS.path) as db:
        db.row_factory = sqlite3.Row
        for table, source in (("model_jobs", "language"), ("media_jobs", "media"),
                              ("civitai_jobs", "civitai")):
            for item in db.execute("SELECT id,candidate_id,status,stage,started_at FROM " + table +
                                   " WHERE status IN ('queued','running','cancel_requested','finalizing') ORDER BY rowid"):
                rows.append({"id": item["id"], "source": source, "name": item["candidate_id"],
                             "status": item["status"], "stage": item["stage"], "created_at": item["started_at"]})
    positions = {}
    for row in sorted(rows, key=lambda item: item["created_at"] or ""):
        if row["status"] == "queued":
            positions[row["source"]] = positions.get(row["source"], 0) + 1
            row["position"] = positions[row["source"]]
        else:
            row["position"] = None
    return sorted(rows, key=lambda item: item["created_at"] or ""), error


class Handler(BaseHTTPRequestHandler):
    def _send_html(self, page, status=200, embeddable=False):
        data = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'self'" if embeddable else "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        """Keep controller errors in the same visual system as the switcher."""
        reason = self.responses.get(code, ("Request failed", ""))[0]
        detail = message or reason
        body = (f'<section class="card"><div class="eyebrow">HTTP {code}</div>'
                f'<h2>{html.escape(reason)}</h2><p>{html.escape(str(detail))}</p>'
                '<p><a href="/">Return to AI Model Switcher</a></p></section>')
        self._send_html(benchmark_views.shell("Request failed", body), code)

    def _page(self, message="", status=200):
        try:
            cpu_tiny_on, cpu_4b_on, llm_on, qwen4b_on, huihui_on, flint_iq4_on, flint_q3_on, deepseek_on, qwen38_on, gemma4_on, vision_on, media_on = (
                running(CPU_TINY), running(CPU_4B), running(LLM), running(QWEN4B), running(HUIHUI),
                running(FLINT_IQ4), running(FLINT_Q3), running(DEEPSEEK), running(QWEN38), running(GEMMA4), running(VISION), running(MEDIA)
            )
            huihui_state = workload_state(HUIHUI)
            cpu_tiny_state = workload_state(CPU_TINY)
            cpu_4b_state = workload_state(CPU_4B)
            llm_state = workload_state(LLM)
            vision_state = workload_state(VISION)
            qwen4b_state = workload_state(QWEN4B)
            flint_iq4_state = workload_state(FLINT_IQ4)
            flint_q3_state = workload_state(FLINT_Q3)
            deepseek_state = workload_state(DEEPSEEK)
            qwen38_state = workload_state(QWEN38)
            gemma4_state = workload_state(GEMMA4)
            media_state = workload_state(MEDIA)
            managed = MODEL_MANAGER.installed()
        except Exception as exc:
            cpu_tiny_on = cpu_4b_on = llm_on = qwen4b_on = huihui_on = flint_iq4_on = flint_q3_on = deepseek_on = qwen38_on = gemma4_on = vision_on = media_on = False
            cpu_tiny_state = cpu_4b_state = llm_state = vision_state = qwen4b_state = huihui_state = flint_iq4_state = flint_q3_state = deepseek_state = qwen38_state = gemma4_state = media_state = "unknown"
            message = f"Docker status error: {exc}"
            status = 503
            managed = []
        active = [label for label, on in (("Qwen3 0.6B CPU", cpu_tiny_on), ("Qwen3 4B CPU", cpu_4b_on),
                  ("Coder", llm_on), ("Qwen3 4B", qwen4b_on),
                  ("Huihui Qwen3.6", huihui_on), ("Flint IQ4_XS", flint_iq4_on),
                  ("Flint Q3_K_M", flint_q3_on), ("Vision", vision_on),
                  ("DeepSeek V4 distill Q5", deepseek_on),
                  ("Qwen3.8 MoE distill abliterated", qwen38_on),
                  ("Gemma 4 26B-A4B abliterated", gemma4_on),
                  ("ComfyUI", media_on)) if on]
        active.extend(model_display_name(item) for item in managed if running(item["container"]))
        mode = active[0] if len(active) == 1 else "No model running" if not active else "Conflict: " + ", ".join(active)
        h = lambda s: html.escape(s, quote=True)
        try:
            api_port = urllib.parse.urlsplit(PUBLIC_API_URL).port
        except ValueError:
            api_port = None
        api_port_note = f'<span class="api-port">Port: {api_port}</span>' if api_port else ''
        try:
            snapshot = workload_snapshot()
        except (OSError, RuntimeError, ValueError, KeyError):
            snapshot = {"state": "unavailable", "detail": "Could not check model status"}
        badge_label = {"ready": "Ready to use", "loading": "Loading model", "failed": "Model failed",
                       "idle": "No active workload", "unavailable": "Status unavailable"}.get(snapshot["state"], "Status unavailable")
        try:
            hardware_info = MODEL_MANAGER.hardware()
            fingerprint = hardware_info.get("fingerprint")
            contexts = CONTEXT_TUNER.contexts(fingerprint)
        except (RuntimeError, ValueError, KeyError):
            hardware_info = {}
            contexts = {}
        def context_text(which):
            item = contexts.get(which) or {}
            tokens = item.get("tokens")
            return f'{tokens:,} tokens ({item["state"]})' if tokens else item.get("state", "unavailable")
        builtin_states = {"cpu-tiny": cpu_tiny_state, "cpu-4b": cpu_4b_state, "llm": llm_state,
                          "qwen4b": qwen4b_state, "huihui": huihui_state,
                          "flint-iq4": flint_iq4_state, "flint-q3": flint_q3_state,
                          "deepseek": deepseek_state, "qwen38": qwen38_state,
                          "gemma4": gemma4_state, "vision": vision_state, "media": media_state}
        def available_builtin(which):
            return which in SELECTED_MODES if SELECTED_MODES else builtin_states.get(which) != "not created"
        model_labels = {**{key: value for key, value in BUILTIN_LABELS.items()
                           if available_builtin(key)},
                        **{"hf-" + item["candidate_id"]: model_display_name(item) + " (Hugging Face; API " + item["alias"] + ")" for item in managed}}
        try:
            loaded_profile = multimodal_profiles.load(PROFILE_PATH)
        except (OSError, ValueError, TypeError):
            loaded_profile = None
        if loaded_profile:
            assigned = [("Text", model_labels.get(loaded_profile.get("text_mode"), loaded_profile.get("text_mode"))),
                        ("Image", loaded_profile.get("image_checkpoint") if loaded_profile.get("image") else None),
                        ("Inpainting", loaded_profile.get("image_edit_checkpoint") if loaded_profile.get("image") else None),
                        ("Video", loaded_profile.get("video_model") if loaded_profile.get("video") else None),
                        ("Transcription", "Whisper " + str(loaded_profile["asr_model"])
                         if loaded_profile.get("asr_models") and loaded_profile.get("asr_model") else None),
                        ("Speech", loaded_profile.get("tts_model") if loaded_profile.get("tts_models") else "eSpeak NG")]
            assignments = " · ".join(f"{label}: {value}" for label, value in assigned if value)
            routing_note = ("Automatic chat handoff is on: the CPU planner routes short chat, complex text, and supported media jobs. "
                            if loaded_profile.get("orchestration_enabled") else
                            "Clients choose a task endpoint; chat does not automatically delegate. ")
            mismatch = (" The current text workload differs from this profile’s saved text model."
                        if snapshot.get("mode") not in (None, loaded_profile.get("text_mode")) and
                        snapshot.get("state") == "ready" else "")
            profile_banner = (f'<div class="profile-summary"><strong>Loaded task profile: '
                              f'<a href="/profiles">{h(str(loaded_profile.get("name") or loaded_profile.get("id") or "Profile"))}</a></strong>'
                              f'<span>{h(assignments)}</span><small>{h(routing_note)}The selected text model stays loaded alongside the CPU planner when enabled. Image and video jobs '
                              f'temporarily use the GPU, then restore text service.{h(mismatch)}</small></div>')
        else:
            profile_banner = ('<div class="profile-summary"><strong>No task profile loaded</strong>'
                              '<span><a href="/profiles">Choose a profile</a> to assign models for text, image, video, and audio tasks.</span></div>')
        selected_mode = snapshot.get("mode") if snapshot.get("mode") in model_labels else next(iter(model_labels), None)
        managed_by_mode = {"hf-" + item["candidate_id"]: item for item in managed}
        engine_labels = {"gufo": "Gufo", "basalt": "Basalt", "llama_cpp": "llama.cpp", "strata": "Strata", "vllm": "vLLM"}
        def engine_choice(which):
            item = managed_by_mode.get(which)
            if item:
                choices = model_views.selectable_engines(item, hardware_info)
                return choices, item.get("engine") or choices[0]
            current = active_engine(which)
            return (current,), current
        available_engines = tuple(name for name in ("llama_cpp", "gufo", "strata", "basalt", "vllm")
                                  if any(name in engine_choice(which)[0] for which in model_labels))
        selected_engine = engine_choice(selected_mode)[1] if selected_mode else (available_engines[0] if available_engines else "")
        model_options = "".join(
            f'<option value="{h(which)}" data-engines="{h(",".join(engine_choice(which)[0]))}" '
            f'{" hidden disabled" if selected_engine not in engine_choice(which)[0] else ""}'
            f'{" selected" if which == selected_mode else ""}>'
            f'{h(label)} · {h(context_text(which))}</option>'
            for which, label in model_labels.items())
        engine_options = "".join(f'<option value="{h(name)}"{" selected" if name == selected_engine else ""}>'
                                 f'{h(engine_labels[name])}</option>' for name in available_engines)
        running_engine = active_engine(snapshot.get("mode"))
        running_engine_note = (f'<p class="active-detail">Running engine: <strong>{h(engine_labels.get(running_engine, running_engine))}</strong></p>'
                               if running_engine else '')
        context_rows = "".join(
            f'<tr><td>{h(label)}</td><td>{h(context_text(which))}</td></tr>'
            for which, label in model_labels.items())
        context_status = CONTEXT_TUNER.status()
        context_active = None
        if not (CONTEXT_TUNER.busy or ENGINE_UPDATES.busy or VLLM_UPDATES.busy or PARALLEL_TUNER.busy):
            try:
                context_active = CONTEXT_TUNER.active(active_mode())
            except (RuntimeError, ValueError, KeyError):
                pass
        context_job = context_status.get("job") or {}
        context_note = (f'<p>Latest context test: <strong>{h(context_job.get("status", ""))}</strong> · '
                        f'{h(context_job.get("mode", ""))}: {h(str(context_job.get("previous_tokens", "")))} → '
                        f'{h(str(context_job.get("requested_tokens", "")))} tokens · '
                        f'{h(context_job.get("stage", ""))} · {h(context_job.get("error") or "")}</p>') if context_job else ""
        if context_active:
            native_limit = (snapshot.get("native_context_tokens")
                            if snapshot.get("mode") == context_active["mode"] else None)
            choices = context_presets(context_active["tokens"], native_limit)
            options = "".join(f'<option value="{tokens}">{tokens:,} tokens</option>' for tokens in choices)
            limit_note = (f'Reported native limit: {native_limit:,} tokens.' if native_limit else
                          'The model did not report a native context limit.')
            context_form = (f'<p>Loaded model: <strong>{h(context_active["alias"])}</strong> · '
                            f'Context: <strong>{h(context_text(context_active["mode"]))}</strong></p>'
                            f'<p class="note">{h(limit_note)} Choose a preset to test; only a successful test is saved.</p>'
                            f'<form method="post" action="/context/tune"><input type="hidden" name="token" value="{h(CSRF)}">'
                            f'<input type="hidden" name="mode" value="{h(context_active["mode"])}">'
                            '<label for="context-tokens">New context size</label><br>'
                            '<select id="context-tokens" name="context_tokens" required>'
                            f'<option value="" selected disabled>Select a preset to test</option>{options}</select> '
                            '<button type="submit">Test and save context</button></form>' if choices else
                            '<p>No different supported context preset is available for this model.</p>')
        else:
            context_form = '<p>Start one model to tune its context.</p>'
        if context_status["busy"]:
            context_form = '<p>Context test running. Progress updates above without reloading this page.</p>'
        states = (("cpu-tiny", "Qwen3 0.6B CPU", cpu_tiny_state),
                  ("cpu-4b", "Qwen3 4B CPU", cpu_4b_state),
                  ("llm", "Qwen3 Coder", llm_state),
                  ("vision", "Qwen3 VL", vision_state),
                  ("qwen4b", "Qwen 4B", qwen4b_state), ("huihui", "Huihui", huihui_state),
                  ("flint-iq4", "Flint IQ4", flint_iq4_state), ("flint-q3", "Flint Q3", flint_q3_state),
                  ("deepseek", "DeepSeek distill", deepseek_state), ("qwen38", "Qwen3.8 distill", qwen38_state),
                  ("gemma4", "Gemma 4", gemma4_state), ("media", "ComfyUI", media_state))
        status_cards = "".join(
            f'<div class="service"><span>{h(label)}</span><strong class="{"ready" if state in ("healthy", "running") else "idle"}">{h(state)}</strong></div>'
            for key, label, state in states if available_builtin(key))
        webui_status = WEBUI_UPDATES.status()
        webui_job = webui_status.get("job") or {}
        webui_card = ""
        webui_result = ""
        if webui_job.get("status") in ("completed", "failed", "interrupted") and not webui_job.get("dismissed_at"):
            try:
                recent = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(webui_job["started_at"]) < dt.timedelta(hours=24)
            except (ValueError, KeyError):
                recent = False
            if recent:
                text = ("Open WebUI update completed. Data backup: " + str(webui_job.get("backup_path", ""))
                        if webui_job["status"] == "completed" else
                        "Open WebUI update " + webui_job["status"] + ": " + str(webui_job.get("error") or webui_job.get("stage")))
                webui_result = (f'<div class="message message-banner" role="status"><p>{h(text)}</p>'
                                f'<form method="post" action="/webui/update/dismiss">'
                                f'<input type="hidden" name="token" value="{h(CSRF)}">'
                                f'<input type="hidden" name="job_id" value="{h(webui_job["id"])}">'
                                '<button type="submit" aria-label="Dismiss Open WebUI update message">Dismiss</button>'
                                '</form></div>')
        if webui_status["update_available"] or webui_status["busy"]:
            webui_action = (f'<form method="post" action="/webui/update"><input type="hidden" name="token" value="{h(CSRF)}">'
                            '<button type="submit">Back up and update Open WebUI</button></form>') if webui_status["update_available"] and not (webui_status["busy"] or webui_status["checking"]) else ''
            progress = (f'<p role="status">Update {h(webui_job.get("status", "running"))}: '
                        f'{h(webui_job.get("stage", "starting"))}</p>') if webui_status["busy"] else ''
            webui_card = ('<section class="card update-card"><div><div class="eyebrow">Software update available</div>'
                          '<h2>Open WebUI</h2><p>A newer container image is available. Updating briefly takes Open WebUI offline. '
                          'The current data volume is backed up first and restored if the new version fails its health check.</p>'
                          '</div><div>' + webui_action + progress + '</div></section>')
        try:
            all_usage = SHARING.usage_summary("all", *usage_window(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query), "all_"))
        except ValueError as exc:
            self.send_error(400, str(exc))
            return
        except Exception as exc:
            all_usage_panel = f'<p class="note" role="status">API usage is temporarily unavailable: {h(type(exc).__name__)}</p>'
        else:
            all_usage_panel = sharing_views.usage_panel(all_usage, "all API keys", embedded=True, action="/")
        gpu_present = any(available_builtin(item) for item in ('llm','qwen4b','huihui','flint-iq4','flint-q3','deepseek','qwen38','gemma4','vision','media'))
        engine_name = active_engine()
        engine_panel = (f'<div class="engine-metrics" data-engine-metrics data-engine="{h(engine_name)}"><h2>{h({"gufo": "Gufo", "strata": "Strata", "llama_cpp": "llama.cpp", "vllm": "vLLM"}.get(engine_name))} engine metrics</h2>'
                        '<p class="note" data-engine-status>Reading engine metrics…</p><div class="engine-metric-grid" data-engine-values></div></div>'
                        if engine_name in ("gufo", "strata", "llama_cpp", "vllm") else '')
        gpu_card = ('<section class="card">' +
                    ('<h2>Live GPU status</h2><p class="gpu-note">GPU use and VRAM use over recent samples. Temperature and power are current readings. This panel refreshes every five seconds without reloading the switcher controls.</p><iframe class="gpu-frame" src="/gpu/graph" title="Live GPU utilization and memory graph" loading="lazy"></iframe>' if gpu_present else '<h2>API usage</h2>')
                    + engine_panel + all_usage_panel + '</section>')
        queue_items, queue_error = active_queue()
        queue_card = multimodal_profiles.live_queue_card(queue_items, CSRF, queue_error)
        home_style = """.home-grid{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(19rem,1fr);gap:1rem;align-items:start}.home-grid .card{margin:0}.home-grid select{width:100%;margin:.45rem 0}.home-grid button{margin:.55rem .5rem .2rem 0}.home-actions{display:flex;flex-wrap:wrap;align-items:center;gap:.3rem 1rem}.home-actions form{margin:0}.active-line{display:flex;align-items:center;gap:.8rem;flex-wrap:wrap}.active-badge{display:inline-flex;align-items:center;gap:.5rem;background:#1b3a34;border:1px solid #437864;color:#c8efd9;border-radius:99px;padding:.28rem .75rem;font-size:.82rem;font-weight:800}.active-badge:before{content:"";height:.48rem;width:.48rem;border-radius:50%;background:#82d6a2;box-shadow:0 0 0 3px #82d6a226}.services{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.6rem}.service{display:flex;flex-direction:column;gap:.3rem;background:#122126;border:1px solid #30464b;border-radius:.55rem;padding:.75rem}.service span{font-size:.8rem;color:#b5c8c7}.service strong{font-size:.82rem;overflow-wrap:anywhere}.service .ready{color:#a8e0bc}.service .idle{color:#ced8d3}details{margin:1rem 0}summary{cursor:pointer;color:#f3bf80;font-weight:700}details table{font-size:.88rem}.home-footer{display:flex;gap:.6rem;flex-wrap:wrap;margin:1.5rem 0}.home-footer a{padding:.65rem .9rem;border:1px solid #49605e;border-radius:.6rem;text-decoration:none;background:#17282b}.home-footer a:hover{background:#24393a}.message{padding:.75rem 1rem;border-left:3px solid #e9b977;background:#24302d;border-radius:.3rem}@media(max-width:900px){.home-grid{grid-template-columns:1fr}.services{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:480px){.services{grid-template-columns:1fr 1fr}.home-actions button{width:100%}}"""
        home_style += ".update-card{display:grid;grid-template-columns:1fr auto;gap:1rem;align-items:center;border-color:#8a6843;background:linear-gradient(110deg,#27332d,#1a292c)}.update-card h2{margin:.35rem 0}.update-card p{max-width:65rem}.update-card form{margin:0}@media(max-width:740px){.update-card{grid-template-columns:1fr}}"
        home_style += ".message-banner{display:flex;align-items:center;justify-content:space-between;gap:1rem}.message-banner p,.message-banner form{margin:0}.message-banner button{min-height:2.2rem;padding:.3rem .7rem;background:transparent;border-color:#c5a976;color:#f8d9a5;white-space:nowrap}.message-banner button:hover{background:#3a4437}@media(max-width:740px){.message-banner{align-items:flex-start;flex-direction:column}}"
        home_style += ".gpu-frame{width:100%;height:345px;border:0;background:#17262a}.gpu-note{font-size:.9rem;color:#b6c6c4}.all-key-usage{margin-top:1.5rem;padding-top:1.2rem;border-top:1px solid #365056}@media(max-width:740px){.gpu-frame{height:440px}}"
        home_style += ".engine-metrics{margin-top:1.5rem;padding:1.2rem 0;border-top:1px solid #365056}.engine-metrics h2{margin:.2rem 0}.engine-metric-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(10rem,1fr));gap:.65rem}.engine-metric{background:#122126;border:1px solid #344b50;border-radius:.55rem;padding:.7rem}.engine-metric span{display:block;color:#b5c8c7;font-size:.78rem}.engine-metric strong{font-size:1.15rem}"
        home_style += ".active-caption{font-size:.83rem;font-weight:750;color:#d4e3db}.active-badge:not(.is-ready){background:#443926;border-color:#987445;color:#ffe1ad}.active-badge:not(.is-ready):before{background:#f0b967;box-shadow:0 0 0 3px #f0b96726}.active-badge.is-failed{background:#492a2a;border-color:#a85b55;color:#ffcbc5}.active-badge.is-failed:before{background:#f28b83}.active-detail{margin:.45rem 0;color:#d5e0db}.api-connection{display:flex;gap:.75rem 1.2rem;flex-wrap:wrap;align-items:end;margin-top:.7rem}.api-connection label{display:grid;gap:.2rem;color:#cad9d5;font-size:.82rem}.api-connection input{width:min(100%,22rem);font-family:ui-monospace,SFMono-Regular,monospace;font-size:.88rem}.api-connection .api-base{width:min(100%,28rem)}.api-note{font-size:.84rem;color:#c4d5d0;margin:.45rem 0 0}"
        home_style += ".api-connection{display:grid;grid-template-columns:minmax(0,12rem) minmax(0,1fr);gap:1rem;align-items:start}.api-connection label{min-width:0;margin:0}.api-connection input[type=text]{width:100%;max-width:none}.api-port{display:block;color:#e8ba78;font-size:.78rem;font-weight:700}@media(max-width:680px){.api-connection{grid-template-columns:1fr}}"
        home_style += ".profile-summary{display:grid;gap:.2rem;margin:.8rem 0;padding:.7rem .9rem;border:1px solid #466066;border-radius:.6rem;background:#102024c9;color:#dce9e4}.profile-summary span{font-size:.88rem;overflow-wrap:anywhere}.profile-summary small{color:#b6c9c3;font-size:.78rem}.engine-picker-row{display:grid;grid-template-columns:minmax(0,1fr);gap:.8rem}.engine-picker-row label{display:grid;gap:.3rem;margin:0}.engine-picker-row select{width:100%}.engine-picker-row button{justify-self:start}.engine-picker-note{display:block;margin:.25rem 0 .75rem;color:#b6c9c3;font-size:.86rem}"
        page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Model Switcher</title><style>{benchmark_views.STYLE}{home_style}{sharing_views.USAGE_STYLE}</style>
<main>{benchmark_views.MAIN_NAV}
<header class="hero"><div class="hero-copy"><div class="eyebrow">Local AI / Control desk</div><h1>AI Model Switcher</h1><p>Manage local workloads and model context from one place.</p><div class="active-line"><span class="active-caption">Active workload</span><span class="active-badge {'is-ready' if snapshot['state'] == 'ready' else 'is-failed' if snapshot['state'] == 'failed' else ''}" data-workload-badge>{h(badge_label)}</span><strong data-workload-label>{h(mode)}</strong></div><p class="active-detail" role="status" data-workload-detail>{h(snapshot['detail'])}</p>{running_engine_note}{profile_banner}<div class="api-connection"><label>Stable API model ID<input type="text" readonly value="local-llm-api" data-copy-field aria-label="Copyable stable API model ID"></label><label>OpenAI API base URL<input type="text" class="api-base" readonly value="{h(PUBLIC_API_URL)}" data-copy-field aria-label="Copyable OpenAI API base URL">{api_port_note}</label></div><p class="api-note">Use <code>local-llm-api</code> as the model in your harness to reach the currently loaded language model. Wait for “Ready to use” before sending requests.</p></div></header>
<script src="/assets/operation_poll.js?v=queue-2" defer></script>
<script src="/assets/engine_metrics.js?v=3" defer></script>
{'<p class="message" role="status" data-operation-monitor="/operations/status?scope=home">Checking operation status…</p>' if context_status['busy'] or webui_status['checking'] or webui_status['busy'] else ''}
{webui_card}
{webui_result}
{f'<p class="message" role="status">{h(message)}</p>' if message else ''}
<h2>Choose a workload</h2><div class="home-grid"><section class="card"><h3>Language model</h3>
<form method="post" action="/switch"><input type="hidden" name="token" value="{h(CSRF)}"><div class="engine-picker-row"><label for="engine-choice">Inference engine<select id="engine-choice" name="engine" data-engine-selector>{engine_options}</select></label><label for="model">LLM model and saved context<select id="model" name="mode" data-model-selector>{model_options}</select></label><button type="submit"{" disabled" if not model_options else ""}>Use selected model and engine</button></div><small class="engine-picker-note">Only models compatible with the selected engine are listed. <a href="/models?tab=language">Find models</a></small></form>
<details><summary>Context for every model before loading</summary><table><tr><th>Model</th><th>Context</th></tr>{context_rows}</table></details>
{'' if not available_builtin('media') else '<div class="home-actions"><span class="note">Image and video workflow</span>'}
{'' if not available_builtin('media') else f'''<form method="post" action="/switch"><input type="hidden" name="token" value="{h(CSRF)}"><button name="mode" value="media">Use ComfyUI</button></form></div>'''}
<p class="note">Switching stops the other model workloads and interrupts active requests. In Open WebUI, choose the matching model after it starts.</p></section>
<section class="card"><h3>Context tuning</h3>{context_form}{context_note}<p class="note">“Tuned” means the value passed a restart and readiness test on this hardware. Testing briefly interrupts requests; a failed test restores the previous setting. Larger context uses more memory and may reduce speed.</p></section></div>
<h2>Service status</h2><div class="services">{status_cards}</div><p><a href="/">Refresh status</a></p>
{gpu_card}
{queue_card}
<p class="note">If a service fails, check ai-control.sh huihui-logs or media-logs. If Open WebUI still shows local-coder after switching, set its connection URL to http://nginx:8080/v1 in Admin → Settings → Connections.</p>
<div class="home-footer"><a href="/models">Find models</a><a href="/benchmarks">Benchmarks and results</a><a href="/profiles">Task profiles</a><a href="/image-edit">Image editor</a><a href="/sharing">Client sharing and rate limits</a><a href="/harnesses">Coding harnesses</a><a href="{h(WEB_URL)}">Open WebUI</a>{f'<a href="{h(COMFY_URL)}">ComfyUI</a>' if available_builtin('media') else ''}</div></main></html>"""
        data = page.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; frame-src 'self'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path)
        if path.path == "/engine/metrics":
            data = json.dumps(engine_metrics_snapshot()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/assets/engine_metrics.js":
            try:
                data = Path("/app/engine_metrics.js").read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/profiles/queue":
            items, error = active_queue()
            data = json.dumps({"jobs": items, "error": error}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/profiles/recent":
            try:
                rows = multimodal_profiles.recent_jobs("/app/data/multimodal/jobs.sqlite3", BENCHMARKS.path)
            except Exception as exc:
                self.send_error(503, "Could not read recent jobs: " + str(exc))
                return
            data = json.dumps({"jobs": rows}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/image-edit":
            query = urllib.parse.parse_qs(path.query)
            job_id = query.get("job", [None])[0]
            task = query.get("task", ["edit"])[0]
            if task not in ("edit", "generate") or job_id and not image_edit_job(
                    job_id, "image" if task == "generate" else "image_edit"):
                self.send_error(404, "Image edit job not found")
                return
            self._send_html(image_edit_views.page(CSRF, job_id, task))
            return
        if path.path.startswith("/image-edit/private/preview/"):
            self._private_image_preview(path.path.rsplit("/", 1)[1], path.query)
            return
        for prefix, suffix in (("/image-edit/private/status/", ""),
                               ("/image-edit/private/result/", "/result")):
            if path.path.startswith(prefix):
                self._private_edit_proxy(path.path[len(prefix):], suffix)
                return
        for prefix, kind, binary, preview in (
                ("/image-edit/status/", "image_edit", False, False),
                ("/image-edit/result/", "image_edit", True, False),
                ("/image-edit/generation/status/", "image", False, False),
                ("/image-edit/generation/result/", "image", True, False),
                ("/image-edit/generation/preview/", "image", True, True)):
            if path.path.startswith(prefix):
                job = image_edit_job(path.path[len(prefix):], kind)
                if not job:
                    self.send_error(404, "Image edit job not found")
                    return
                if binary:
                    if job["status"] != "completed" or job["result_name"] != job["id"] + ".result":
                        self.send_error(404, "Edited image is not ready")
                        return
                    data = (Path("/app/data/multimodal/artifacts") / job["result_name"]).read_bytes()
                    content_type = job["result_type"] or "image/png"
                    if preview:
                        try:
                            data = image_preview(data, content_type, path.query)
                        except (ValueError, KeyError, zipfile.BadZipFile):
                            self.send_error(400, "Invalid image preview")
                            return
                        content_type = "image/png"
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    data = json.dumps({"id": job["id"], "kind": job["kind"], "status": job["status"],
                                       "stage": job["stage"], "error": job["error"],
                                       "result": json.loads(job["result_json"]) if job["result_json"] else None}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
                return
        if path.path == "/profiles":
            try:
                hardware, rows = profile_recommendations()
                active = multimodal_profiles.load(PROFILE_PATH)
                jobs = multimodal_profiles.recent_jobs("/app/data/multimodal/jobs.sqlite3", BENCHMARKS.path)
            except Exception as exc:
                self.send_error(503, "Could not read profile recommendations: " + str(exc))
                return
            queue_items, queue_error = active_queue()
            self._send_html(multimodal_profiles.page(rows, active, hardware, CSRF, jobs,
                                                     profile_model_info({mode for row in rows
                                                                         for mode in row["text_modes"]}),
                                                     planner_installed=(Path(os.environ["MODEL_DIR"]) / PLANNER_FILENAME).is_file(),
                                                     planner_state=workload_state(PLANNER),
                                                     live_jobs=queue_items, queue_error=queue_error))
            return
        if path.path == "/assets/operation_poll.js":
            try:
                with open("/app/operation_poll.js", "rb") as script:
                    data = script.read()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/assets/image_edit_poll.js":
            try:
                data = Path("/app/image_edit_poll.js").read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/workload/status":
            try:
                snapshot = workload_snapshot()
            except (OSError, RuntimeError, ValueError, KeyError):
                snapshot = {"mode": None, "state": "unavailable", "detail": "Could not check model status", "api_id": None}
            snapshot["label"] = (BUILTIN_LABELS.get(snapshot["mode"]) or
                                 next((model_display_name(item) for item in MODEL_MANAGER.installed()
                                       if "hf-" + item["candidate_id"] == snapshot["mode"]), "No model running"))
            data = json.dumps(snapshot).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/operations/status":
            query = urllib.parse.parse_qs(path.query)
            scope = query.get("scope", [""])[0]
            try:
                if scope == "models":
                    jobs = MODEL_MANAGER.jobs()
                    media = MEDIA_MANAGER.jobs() + CIVITAI.jobs()
                    for audio in audio_install_jobs():
                        request = json.loads(audio["request_json"])
                        media.append(dict(audio, candidate_id=request["model"], started_at=audio["created_at"]))
                    media.sort(key=lambda job: job["started_at"], reverse=True)
                    catalog = DISCOVERY.latest()
                    search = DISCOVERY.latest_search()
                    engine = ENGINE_UPDATES.status()
                    strata = STRATA_UPDATES.status()
                    vllm = VLLM_UPDATES.status()
                    job_names = {item["candidate_id"]: model_display_name(item) for item in MODEL_MANAGER.installed()}
                    job_names.update({item["id"]: item.get("name") or model_display_name(item)
                                      for item in catalog["items"] + search["items"]})
                    job_names.update({item["id"]: item["name"] for item in BY_ID.values()})
                    active = (any(job["status"] in ("queued", "running", "finalizing", "cancel_requested") for job in jobs + media) or
                              catalog["status"] == "running" or search["status"] == "running" or
                              ALL_UPDATES.busy or engine["checking"] or engine["busy"] or strata["checking"] or strata["busy"] or BASALT.busy or
                              vllm["checking"] or vllm["busy"])
                    lines = [f'Text {job_names.get(job["candidate_id"], "Hugging Face model")}: {job["status"]} · {job["stage"]}'
                             for job in jobs if job["status"] in ("queued", "running")][:5]
                    lines += [f'Media {job["candidate_id"]}: {job["status"]} · {job["stage"]}'
                              for job in media if job["status"] in ("queued", "running", "finalizing", "cancel_requested")][:5]
                    if catalog["status"] == "running":
                        lines.append("Catalog refresh running")
                    if search["status"] == "running":
                        lines.append("Hugging Face search running")
                    if ALL_UPDATES.busy:
                        lines.append("Update All running")
                    if engine["checking"] or engine["busy"]:
                        lines.append("Engine check or update running")
                    if BASALT.busy:
                        lines.append(BASALT.message)
                    if strata["checking"] or strata["busy"]:
                        lines.append("Strata check or update running")
                    if vllm["checking"] or vllm["busy"]:
                        lines.append("vLLM check or update running")
                    if not lines:
                        latest = max(jobs + media, key=lambda job: job["started_at"], default=None)
                        lines = [f'{job_names.get(latest["candidate_id"], latest["candidate_id"])}: {latest["status"]} · {latest["stage"]}' if latest else "Operation finished"]
                elif scope == "home":
                    context = CONTEXT_TUNER.status()
                    webui = WEBUI_UPDATES.status()
                    active = context["busy"] or webui["checking"] or webui["busy"]
                    lines = []
                    if context["job"]:
                        lines.append(f'Context: {context["job"]["status"]} · {context["job"]["stage"]}')
                    if webui["job"]:
                        lines.append(f'Open WebUI: {webui["job"]["status"]} · {webui["job"]["stage"]}')
                    if webui["checking"]:
                        lines.append("Checking Open WebUI update")
                elif scope == "sharing":
                    slot = PARALLEL_TUNER.status()
                    active = slot["busy"]
                    job = slot["job"]
                    lines = [f'Slot test: {job["status"]} · {job["stage"]}'] if job else []
                elif scope == "benchmark":
                    run_id = query.get("run_id", [""])[0]
                    uuid.UUID(run_id)
                    run = BENCHMARKS.get_run(run_id)
                    if not run:
                        raise ValueError("Benchmark run missing")
                    active = run["status"] in ("queued", "running")
                    lines = [f'Benchmark: {run["status"]} · {run["stage"]}']
                else:
                    raise ValueError("Unknown operation scope")
            except (ValueError, KeyError):
                self.send_error(400, "Invalid operation status request")
                return
            progress = model_views.engine_progress(engine, strata, vllm, BASALT.status(), ALL_UPDATES.status()) if scope == "models" else ""
            data = json.dumps({"engineProgress": progress, "active": bool(active), "downloads": [{k: job[k] for k in ("id", "status", "stage", "error")} for job in jobs + media] if scope == "models" else [], "searchRunning": scope == "models" and DISCOVERY.busy, "message": " | ".join(lines) or "Operation finished"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/harnesses":
            try:
                current = CONTEXT_TUNER.active(active_mode())
                context_tokens = current["tokens"] if current else 4096
            except (RuntimeError, ValueError, KeyError):
                context_tokens = 4096
            self._send_html(harness_views.index(PUBLIC_API_URL, context_tokens))
            return
        if path.path == "/gpu/graph":
            self._send_html(GPU_MONITOR.render(), embeddable=True)
            return
        if path.path == "/sharing":
            try:
                hardware = MODEL_MANAGER.hardware()
                settings = SHARING.settings(hardware, active_server_slots())
                clients = SHARING.clients()
                query = urllib.parse.parse_qs(path.query)
                amount, unit = usage_window(query, "all_")
                window_end = dt.datetime.now(dt.timezone.utc)
                all_usage = SHARING.usage_summary("all", amount, unit, end=window_end)
                client_usage = {client_id: SHARING.usage_summary(client_id, amount, unit, end=window_end)
                                for client_id in ["legacy", *(item["id"] for item in clients)]}
                notice = {"limits_saved": "Sharing limits saved and confirmed by the API gateway.",
                          "defaults_restored": "Detected hardware defaults restored and confirmed by the API gateway.",
                          "key_revoked": "Client key revoked. New requests using it are denied.",
                          "slot_test_started": "Model slot test started. This page will report readiness or rollback."}.get(
                              query.get("status", [""])[0], "")
                self._send_html(sharing_views.index(settings, clients, CSRF, hardware, active_server_slots(),
                                                    active_mode(), PARALLEL_TUNER.status(), message=notice,
                                                    all_usage=all_usage, client_usage=client_usage))
            except ValueError as exc:
                self.send_error(400, str(exc))
            except Exception as exc:
                self.send_error(503, "Sharing settings unavailable: " + type(exc).__name__)
            return
        if path.path == "/assets/gpu-workstation.webp":
            try:
                with open(ASSET_PATH, "rb") as asset:
                    data = asset.read()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.path == "/models":
            query = urllib.parse.parse_qs(path.query)
            prefer_ablit = query.get("ablit", ["1"])[0] != "0"
            try:
                search_page = max(1, min(20, int(query.get("search_page", ["1"])[0])))
                hardware = MODEL_MANAGER.hardware()
                if hardware.get("vram_mib"):
                    DISCOVERY.maybe_refresh(hardware)
                if not ALL_UPDATES.busy:
                    if hardware.get("vram_mib"):
                        ENGINE_UPDATES.check_async()
                    STRATA_UPDATES.check_async()
                    BASALT.start(hardware, "auto")
                    VLLM_UPDATES.check_async()
                try:
                    engine_images = installed_images(hardware)
                except RuntimeError:
                    engine_images = set()
                hardware, suggestions = MODEL_MANAGER.recommendations(prefer_ablit, hardware)
                media_suggestions = MEDIA_MANAGER.recommendations(hardware, prefer_ablit)
                installed = MODEL_MANAGER.installed()
                active_models = {item["candidate_id"] for item in installed if running(item["container"])}
                owned_media = MEDIA_MANAGER.owned()
                self._send_html(model_views.index(hardware, suggestions, installed, MODEL_MANAGER.jobs(), CSRF,
                                                  prefer_ablit, media_suggestions, MEDIA_MANAGER.jobs(), COMFY_URL,
                                                  DISCOVERY.latest(hardware), ENGINE_UPDATES.status(), DISCOVERY.latest_search(hardware),
                                                  MODEL_MANAGER.hybrid_enabled(), active_models,
                                                  "Model uninstalled. Benchmarks were retained." if
                                                  urllib.parse.parse_qs(path.query).get("removed") == ["1"] else
                                                  "API ID changed. Update API clients and Open WebUI to use the new ID." if
                                                  urllib.parse.parse_qs(path.query).get("renamed") == ["1"] else "",
                                                  media_query=query.get("media_query", [""])[0],
                                                  civitai={role: CIVITAI.latest(role) for role in ("image", "inpainting", "video")},
                                                  civitai_installed=CIVITAI.installed(),
                                                  civitai_jobs=CIVITAI.jobs(), civitai_token_set=CIVITAI.token_set(),
                                                  media_search={role: MEDIA_MANAGER.latest_search(role) for role in ("image", "inpainting", "video")},
                                                  media_owned=owned_media,
                                                  adapters=adapter_inventory(owned_media, *profile_media(hardware, owned_media)[2:]),
                                                  audio_search=AUDIO_SEARCH, audio_jobs=audio_install_jobs(),
                                                  batch=ALL_UPDATES.status(), basalt=BASALT.status(), strata=STRATA_UPDATES.status(), vllm=VLLM_UPDATES.status(), engine_images=engine_images,
                                                  search_page=search_page))
            except Exception as exc:
                self.send_error(503, f"Recommendations unavailable: {type(exc).__name__}")
            return
        if path.path == "/benchmarks":
            query = urllib.parse.parse_qs(path.query)
            deleted = query.get("deleted", [""])[0]
            message = f"Deleted {deleted} benchmark run(s)." if deleted.isdecimal() and len(deleted) <= 6 else ""
            self._send_html(benchmark_views.index(
                BENCHMARKS.list_runs(), CSRF, message=message, active_mode=active_mode(),
                sort=query.get("sort", ["tokens_per_second"])[0],
                direction=query.get("dir", ["desc"])[0],
                group_context=query.get("group", [""])[0] == "context"))
            return
        if path.path == "/benchmarks/model":
            query = urllib.parse.parse_qs(path.query)
            model_id = query.get("model_id", [])
            selected_engine = query.get("engine", [])
            if len(model_id) != 1 or not 1 <= len(model_id[0]) <= 256:
                self.send_error(400, "Invalid model")
                return
            if selected_engine and (len(selected_engine) != 1 or selected_engine[0] not in ("llama_cpp", "gufo", "strata", "basalt", "vllm", "comfyui", "unknown")):
                self.send_error(400, "Invalid engine")
                return
            runs = BENCHMARKS.model_runs(model_id[0], selected_engine[0] if selected_engine else None)
            if not runs:
                self.send_error(404)
                return
            self._send_html(benchmark_views.model_detail(model_id[0], runs, CSRF))
            return
        if self.path.startswith("/benchmarks/") and self.path.endswith("/image"):
            run_id = self.path[len("/benchmarks/"):-len("/image")]
            try:
                uuid.UUID(run_id)
            except ValueError:
                self.send_error(404)
                return
            run = BENCHMARKS.get_run(run_id)
            image = (json.loads(run["results_json"] or "{}").get("image_generation") or {}) if run else {}
            filename = image.get("filename", "")
            if image.get("status") != "completed" or image.get("subfolder") or not re.fullmatch(r"benchmark_512_sdxl_\d+_\.png", filename):
                self.send_error(404)
                return
            try:
                fd = os.open(os.path.join("/app/images", filename), os.O_RDONLY | os.O_NOFOLLOW)
            except OSError:
                self.send_error(404)
                return
            with os.fdopen(fd, "rb") as file:
                size = os.fstat(file.fileno()).st_size
                if size < 1 or size > 10_000_000:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                while chunk := file.read(65536):
                    self.wfile.write(chunk)
            return
        if self.path.startswith("/benchmarks/"):
            slug = self.path.removeprefix("/benchmarks/")
            json_response = slug.endswith(".json")
            run_id = slug[:-5] if json_response else slug
            try:
                uuid.UUID(run_id)
            except ValueError:
                self.send_error(404)
                return
            run = BENCHMARKS.get_run(run_id)
            if not run:
                self.send_error(404)
                return
            if json_response:
                export = dict(run)
                export["system"] = json.loads(export.pop("system_json") or "{}")
                export["results"] = json.loads(export.pop("results_json") or "{}")
                data = json.dumps(export, indent=2).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="benchmark-{run_id}.json"')
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
            else:
                self._send_html(benchmark_views.detail(run))
            return
        if self.path == "/route":
            try:
                if ENGINE_SWITCHING or (STRATA_UPDATES.busy and active_engine() == "strata"):
                    self.send_error(503, "Model engine is changing")
                    return
                mode = active_mode()
                if not mode or mode == "media":
                    self.send_error(503, "No active language model")
                    return
                backends = {"qwen4b": "qwen4b:8000", "flint-iq4": "flint-iq4:8080",
                            "flint-q3": "flint-q3:8080", "deepseek": "deepseek-v4-distill:8080",
                            "qwen38": "qwen38-ablit:8080", "gemma4": "gemma4-ablit:8080",
                            "huihui": "huihui:8080", "cpu-4b": "cpu-4b:8080",
                            "cpu-tiny": "cpu-tiny:8080", "vision": "vision:8000", "llm": "llm:8000"}
                if mode.startswith("hf-"):
                    item = next(item for item in MODEL_MANAGER.installed() if item["candidate_id"] == mode[3:])
                    backend = item["container"] + (":8000" if item.get("format") == "safetensors" else ":8080")
                else:
                    backend = backends[mode]
                model_id = MODELS[mode][0]
                public_id = model_id
                if active_engine(mode) == "strata":
                    request = urllib.request.Request("http://" + backend + "/v1/models",
                        headers={"Authorization": "Bearer " + MODEL_MANAGER.api_key})
                    with urllib.request.urlopen(request, timeout=4) as response:
                        model_id = next(row["id"] for row in json.load(response).get("data", [])
                                        if isinstance(row, dict) and row.get("id"))
            except Exception:
                self.send_error(503, "Docker status unavailable")
                return
            self.send_response(200)
            self.send_header("X-LLM-Backend", backend)
            self.send_header("X-LLM-Model", model_id)
            self.send_header("X-LLM-Public-Model", public_id)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.path != "/":
            self.send_error(404)
            return
        WEBUI_UPDATES.check_async()
        self._page()

    def _submit_image_edit(self):
        if self.headers.get("Origin") != ORIGIN or self.headers.get("Host") != urllib.parse.urlsplit(ORIGIN).netloc:
            self.send_error(403, "Invalid origin")
            return
        content_type = self.headers.get("Content-Type", "")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= 24 * 1024 * 1024 or not content_type.startswith("multipart/form-data;"):
            self.send_error(413, "Upload a JPEG, PNG, or WebP image up to 16 MiB")
            return
        raw = self.rfile.read(length)
        document = BytesParser(policy=email_policy).parsebytes(
            b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode("ascii", "ignore") + b"\r\n\r\n" + raw)
        if not document.is_multipart():
            self.send_error(400, "Invalid upload form")
            return
        fields = {}
        for part in document.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name not in ("token", "prompt", "image", "mask", "mode", "strength", "private") or name in fields:
                self.send_error(400, "Invalid upload form fields")
                return
            fields[name] = part.get_payload(decode=True)
        if fields.get("token") != CSRF.encode():
            self.send_error(403, "Invalid request")
            return
        image_data = fields.get("image", b"")
        mask_data = fields.get("mask", b"")
        try:
            prompt = fields.get("prompt", b"").decode("utf-8")
            mode = fields.get("mode", b"auto").decode("ascii")
            strength = fields.get("strength", b"0.55").decode("ascii")
        except UnicodeDecodeError:
            self.send_error(400, "Instruction must be UTF-8 text")
            return
        if not 1 <= len(image_data) <= 16 * 1024 * 1024 or not 1 <= len(prompt) <= 1000 or \
                len(mask_data) > 8 * 1024 * 1024 or len(image_data) + len(mask_data) > 16 * 1024 * 1024 or \
                mode not in ("auto", "whole", "masked", "remove") or strength not in ("0.35", "0.55", "0.75"):
            self.send_error(400, "Choose an image, a short instruction, and valid edit settings")
            return
        if fields.get("private") not in (None, b"on"):
            self.send_error(400, "Invalid privacy setting")
            return
        private = fields.get("private") == b"on"
        request_body = {"data": base64.b64encode(image_data).decode(), "prompt": prompt,
                        "mode": mode, "strength": float(strength), "private": private}
        if mask_data:
            request_body["mask"] = base64.b64encode(mask_data).decode()
        payload = json.dumps(request_body).encode()
        request = urllib.request.Request("http://multimodal:8003/v1/images/edits", data=payload,
                                         headers={"Content-Type": "application/json",
                                                  "X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                  "X-AI-Client-ID": "switcher-admin"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                ident = json.load(response)["id"]
        except urllib.error.HTTPError as exc:
            try:
                detail = json.load(exc).get("error", {}).get("message", "Image edit was rejected")
            except (ValueError, TypeError):
                detail = "Image edit was rejected"
            self.send_error(exc.code, detail)
            return
        except (OSError, KeyError, ValueError):
            self.send_error(502, "Image-edit worker is unavailable")
            return
        if private:
            data = json.dumps({"id": ident, "status": "queued", "private": True}).encode()
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(303)
        self.send_header("Location", "/image-edit?job=" + ident)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _submit_image_generation(self):
        if self.headers.get("Origin") != ORIGIN or self.headers.get("Host") != urllib.parse.urlsplit(ORIGIN).netloc:
            self.send_error(403, "Invalid origin")
            return
        content_type = self.headers.get("Content-Type", "")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= 24 * 1024 * 1024 or not content_type.startswith("multipart/form-data;"):
            self.send_error(413, "Upload up to three reference images, 16 MiB total")
            return
        document = BytesParser(policy=email_policy).parsebytes(
            b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode("ascii", "ignore") +
            b"\r\n\r\n" + self.rfile.read(length))
        if not document.is_multipart():
            self.send_error(400, "Invalid upload form")
            return
        fields, references = {}, []
        for part in document.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name == "reference":
                data = part.get_payload(decode=True)
                if data:
                    references.append(data)
            elif name in ("token", "prompt", "private", "reference_strength") and name not in fields:
                fields[name] = part.get_payload(decode=True)
            else:
                self.send_error(400, "Invalid upload form fields")
                return
        if fields.get("token") != CSRF.encode():
            self.send_error(403, "Invalid request")
            return
        try:
            prompt = fields.get("prompt", b"").decode("utf-8")
            strength = fields.get("reference_strength", b"0.55").decode("ascii")
        except UnicodeDecodeError:
            self.send_error(400, "Invalid prompt or reference strength")
            return
        if not 1 <= len(prompt) <= 1000 or strength not in ("0.35", "0.55", "0.75") or \
                not 0 <= len(references) <= 3 or any(not 1 <= len(item) <= 8 * 1024 * 1024 for item in references) or \
                sum(map(len, references)) > 16 * 1024 * 1024 or fields.get("private") not in (None, b"on"):
            self.send_error(400, "Use a short prompt and up to three reference images, 16 MiB total")
            return
        private = fields.get("private") == b"on"
        payload = json.dumps({"prompt": prompt, "references": [base64.b64encode(item).decode() for item in references],
                              "reference_strength": float(strength), "private": private}).encode()
        request = urllib.request.Request("http://multimodal:8003/v1/images/generations", data=payload,
                                         headers={"Content-Type": "application/json",
                                                  "X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                  "X-AI-Client-ID": "switcher-admin"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                ident = json.load(response)["id"]
        except urllib.error.HTTPError as exc:
            try:
                detail = json.load(exc).get("error", {}).get("message", "Image generation was rejected")
            except (ValueError, TypeError):
                detail = "Image generation was rejected"
            self.send_error(exc.code, detail)
            return
        except (OSError, KeyError, ValueError):
            self.send_error(502, "Image worker is unavailable")
            return
        if private:
            data = json.dumps({"id": ident, "status": "queued", "private": True}).encode()
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(303)
        self.send_header("Location", "/image-edit?task=generate&job=" + ident)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _private_image_preview(self, ident, query):
        try:
            if uuid.UUID(ident).version != 4:
                raise ValueError("Invalid job ID")
            request = urllib.request.Request("http://multimodal:8003/v1/jobs/" + ident + "/result",
                                             headers={"X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                      "X-AI-Client-ID": "switcher-admin"})
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read(128 * 1024 * 1024 + 1)
                if len(data) > 128 * 1024 * 1024:
                    raise ValueError("Result too large")
                image = image_preview(data, response.headers.get_content_type(), query)
        except (ValueError, KeyError, zipfile.BadZipFile, OSError):
            self.send_error(404, "Private image preview unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(image)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(image)

    def _private_edit_proxy(self, ident, suffix="", method="GET"):
        try:
            if uuid.UUID(ident).version != 4:
                raise ValueError("Invalid job ID")
        except (TypeError, ValueError):
            self.send_error(404, "Private job not found")
            return
        request = urllib.request.Request("http://multimodal:8003/v1/jobs/" + ident + suffix,
                                         method=method, headers={
                                             "X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                             "X-AI-Client-ID": "switcher-admin"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read(128 * 1024 * 1024 + 1)
                if len(data) > 128 * 1024 * 1024:
                    raise ValueError("Private result exceeds 128 MiB")
                status = response.status
                content_type = response.headers.get_content_type()
        except (urllib.error.HTTPError, OSError, ValueError):
            self.send_error(404, "Private job is unavailable or expired")
            return
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self):
        prefix = "/image-edit/private/"
        if not self.path.startswith(prefix) or self.headers.get("Origin") != ORIGIN or \
                self.headers.get("Host") != urllib.parse.urlsplit(ORIGIN).netloc or \
                self.headers.get("X-CSRF-Token") != CSRF:
            self.send_error(403, "Invalid request")
            return
        self._private_edit_proxy(self.path[len(prefix):], method="DELETE")

    def do_POST(self):
        if self.path == "/image-edit/generate":
            self._submit_image_generation()
            return
        if self.path == "/image-edit/submit":
            self._submit_image_edit()
            return
        if self.path in ("/multimodal/acquire", "/multimodal/release"):
            if self.headers.get("Authorization") != "Bearer " + os.environ["BENCHMARK_API_KEY"]:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 128 or self.headers.get("Content-Type") != "application/json":
                    raise ValueError("Invalid lease request")
                job_id = json.loads(self.rfile.read(length))["job_id"]
                uuid.UUID(job_id)
                result = media_lease(self.path.rsplit("/", 1)[1], job_id)
            except (ValueError, KeyError, TypeError) as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            data = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path not in ("/switch", "/benchmark", "/context/tune", "/benchmarks/delete", "/profiles/apply", "/profiles/cad", "/profiles/cancel", "/models/install", "/models/uninstall", "/models/rename",
                             "/models/media/install", "/models/media/search", "/models/media/uninstall", "/models/audio/search", "/models/audio/install", "/models/audio/uninstall", "/models/refresh", "/models/search", "/models/hardware/rescan", "/models/discovered/install", "/models/hybrid", "/models/hybrid/apply",
                             "/models/civitai/search", "/models/civitai/install", "/models/civitai/token", "/models/civitai/uninstall",
                             "/models/engines/update", "/models/engine/check", "/models/engine/update", "/models/basalt/check", "/models/basalt/update", "/models/strata/check", "/models/strata/update",
                             "/models/vllm/check", "/models/vllm/update", "/webui/update", "/webui/update/dismiss",
                             "/sharing/save", "/sharing/reset", "/sharing/client", "/sharing/revoke",
                             "/sharing/parallel"):
            self.send_error(404)
            return
        if self.headers.get("Origin") != ORIGIN or self.headers.get("Host") != urllib.parse.urlsplit(ORIGIN).netloc:
            self.send_error(403, "Invalid origin")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        limit = 262144 if self.path in ("/profiles/apply", "/profiles/cad") else 1024
        if not 1 <= length <= limit or self.headers.get("Content-Type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            self.send_error(400)
            return
        fields = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"), strict_parsing=True)
        if fields.get("token") != [CSRF]:
            self.send_error(403, "Invalid request")
            return
        if ALL_UPDATES.busy and self.path in ("/switch", "/profiles/apply", "/benchmark", "/context/tune",
                "/sharing/parallel", "/models/hardware/rescan", "/models/hybrid/apply", "/models/uninstall"):
            self.send_error(409, "Wait for Update All to finish")
            return
        if self.path == "/profiles/cad":
            try:
                if any(len(fields.get(k, [])) != 1 for k in ("profile", "text_mode", "prompt")):
                    raise ValueError("Choose a CAD profile and describe a part.")
                with LOCK:
                    if ALL_UPDATES.busy or MEDIA_LEASE or BENCHMARKS.busy:
                        raise RuntimeError("Wait for the current operation to finish.")
                    data = multimodal_profiles.cad_source(
                        multimodal_profiles.load(PROFILE_PATH), fields["profile"][0], fields["text_mode"][0],
                        fields["prompt"][0], workload_snapshot(), BENCHMARKS._chat)
            except urllib.error.HTTPError as exc:
                return self.send_error(422, f"CAD model returned HTTP {exc.code}. Check the model and context size.")
            except (OSError, KeyError, TypeError, AttributeError):
                return self.send_error(422, "CAD model unavailable or incompatible. Check readiness and retry.")
            except (RuntimeError, ValueError) as exc:
                return self.send_error(409, str(exc))
            self.send_response(200)
            self.send_header("Content-Disposition", 'attachment; filename="part.scad"')
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/profiles/cancel":
            source = fields.get("source", [""])[0]
            ident = fields.get("id", [""])[0]
            try:
                uuid.UUID(ident)
                if source == "task":
                    request = urllib.request.Request("http://multimodal:8003/internal/jobs/cancel",
                                                     data=json.dumps({"id": ident}).encode(),
                                                     headers={"Content-Type": "application/json",
                                                              "X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                              "X-AI-Client-ID": "switcher-controller"})
                    with urllib.request.urlopen(request, timeout=15):
                        pass
                else:
                    manager = {"language": MODEL_MANAGER, "media": MEDIA_MANAGER, "civitai": CIVITAI}.get(source)
                    if not manager:
                        raise ValueError("Unknown job source")
                    manager.cancel_install(ident)
            except (ValueError, urllib.error.HTTPError) as exc:
                self.send_error(409, str(exc))
                return
            except (OSError, urllib.error.URLError) as exc:
                self.send_error(502, "Cancellation request failed: " + str(exc)[:140])
                return
            self.send_response(303)
            self.send_header("Location", "/profiles" if self.headers.get("Referer", "").endswith("/profiles") else "/")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path.startswith("/models/civitai/"):
            role = fields.get("role", [""])[0]
            try:
                if self.path == "/models/civitai/search":
                    CIVITAI.search(role, fields.get("query", [""])[0])
                elif self.path == "/models/civitai/install":
                    candidate_id = fields.get("candidate", [""])[0]
                    candidate = CIVITAI.candidate(candidate_id)
                    if not candidate or candidate["role"] != role:
                        raise ValueError("Select a Civitai result from this tab")
                    CIVITAI.start_install(candidate_id)
                elif self.path == "/models/civitai/token":
                    if fields.get("remove") == ["1"]:
                        CIVITAI.save_token("")
                    else:
                        CIVITAI.save_token(fields.get("api_key", [""])[0])
                elif self.path == "/models/civitai/uninstall":
                    if fields.get("delete_ack") != ["1"]:
                        raise ValueError("Check the deletion confirmation box")
                    active = multimodal_profiles.load(PROFILE_PATH) or {}
                    CIVITAI.uninstall(fields.get("candidate", [""])[0],
                                      (active.get("image_checkpoint"), active.get("image_edit_checkpoint"), active.get("video_model")))
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            except (OSError, urllib.error.URLError) as exc:
                self.send_error(502, "Civitai request failed: " + str(exc)[:140])
                return
            self.send_response(303)
            self.send_header("Location", "/models?tab=" + (role if role in ("image", "inpainting", "video") else "system") +
                             ("#civitai-results-" + role if self.path == "/models/civitai/search" else ""))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/profiles/apply":
            ident = fields.get("profile", [])
            if len(ident) != 1:
                self.send_error(400, "Select one profile")
                return
            try:
                _, rows = profile_recommendations()
                selected = next((row for row in rows if row["id"] == ident[0]), None)
                if selected is None:
                    raise ValueError("Profile not found")
                selected = dict(selected)
                action = fields.get("action", ["load"])
                if len(action) != 1 or action[0] not in ("save", "load", "copy", "delete"):
                    raise ValueError("Unknown profile action")
                action = action[0]
                library = multimodal_profiles.load_library(PROFILE_LIBRARY_PATH)
                if action == "delete":
                    if not selected["custom"] or (multimodal_profiles.load(PROFILE_PATH) or {}).get("id") == selected["id"]:
                        raise ValueError("Switch to another profile before deleting this copy")
                    library["custom"].pop(selected["id"], None)
                    multimodal_profiles.save_library(PROFILE_LIBRARY_PATH, library)
                    self.send_response(303)
                    self.send_header("Location", "/profiles")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                text_modes = fields.get("text_mode", [])
                if len(text_modes) != 1 or text_modes[0] not in selected["text_modes"]:
                    raise ValueError("Select an installed language model")
                selected["text_mode"] = text_modes[0]
                selected["prefer_ablit"] = fields.get("prefer_ablit") == ["on"]
                selected["orchestration_enabled"] = fields.get("orchestration_enabled") == ["on"]
                if selected["asr_models"]:
                    asr = fields.get("asr_model", [])
                    if len(asr) != 1 or asr[0] not in selected["asr_models"]:
                        raise ValueError("Select a supported transcription model")
                    selected["asr_model"] = asr[0]
                if selected["tts_models"]:
                    tts = fields.get("tts_model", [])
                    if len(tts) != 1 or tts[0] not in selected["tts_models"]:
                        raise ValueError("Select a supported speech generation model")
                    selected["tts_model"] = tts[0]
                if selected["image"]:
                    checkpoint = fields.get("checkpoint", [])
                    if selected["checkpoints"]:
                        if len(checkpoint) != 1 or checkpoint[0] not in selected["checkpoints"]:
                            raise ValueError("Select an installed image checkpoint")
                        selected["image_checkpoint"] = checkpoint[0]
                    if selected["image_edit_checkpoints"]:
                        edit_checkpoint = fields.get("edit_checkpoint", [])
                        if len(edit_checkpoint) != 1 or edit_checkpoint[0] not in selected["image_edit_checkpoints"]:
                            raise ValueError("Select an installed inpainting checkpoint")
                        selected["image_edit_checkpoint"] = edit_checkpoint[0]
                if selected["video"]:
                    video_model = fields.get("video_model", [])
                    if len(video_model) != 1 or video_model[0] not in selected["video_models"]:
                        raise ValueError("Select an installed video model")
                    selected["video_model"] = video_model[0]
                multimodal_profiles.set_adapters(selected, fields)
                if action == "copy":
                    name = fields.get("copy_name", [""])
                    if len(name) != 1 or not 2 <= len(name[0].strip()) <= 60:
                        raise ValueError("Enter a copy name of 2–60 characters")
                    copy_id = multimodal_profiles.new_custom_id()
                    library["custom"][copy_id] = {"base": selected["base"], "name": name[0].strip(),
                                                  "selection": multimodal_profiles.selected_choices(selected)}
                    multimodal_profiles.save_library(PROFILE_LIBRARY_PATH, library)
                elif action == "save":
                    if selected["custom"]:
                        library["custom"][selected["id"]]["selection"] = multimodal_profiles.selected_choices(selected)
                    else:
                        library["saved"][selected["id"]] = multimodal_profiles.selected_choices(selected)
                    multimodal_profiles.save_library(PROFILE_LIBRARY_PATH, library)
                else:
                    if not selected["available"]:
                        raise ValueError("Install the required model files before loading this profile")
                    previous = active_mode()
                    old_profile = multimodal_profiles.load(PROFILE_PATH)
                    old_planner = running(PLANNER) if workload_state(PLANNER) != "not created" else False
                    if previous != selected["text_mode"]:
                        switch(selected["text_mode"])
                    try:
                        configure_planner(selected["orchestration_enabled"])
                        multimodal_profiles.save(PROFILE_PATH, selected)
                        if selected["custom"]:
                            library["custom"][selected["id"]]["selection"] = multimodal_profiles.selected_choices(selected)
                        else:
                            library["saved"][selected["id"]] = multimodal_profiles.selected_choices(selected)
                        multimodal_profiles.save_library(PROFILE_LIBRARY_PATH, library)
                    except Exception:
                        try:
                            configure_planner(old_planner)
                        except Exception:
                            pass
                        if previous and previous != selected["text_mode"]:
                            switch(previous)
                        if old_profile:
                            multimodal_profiles.save(PROFILE_PATH, old_profile)
                        raise
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except Exception as exc:
                self.send_error(409, "Profile activation failed; previous configuration restored: " + str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/profiles")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/models/uninstall":
            candidate = fields.get("candidate", [])
            confirmation = fields.get("confirm", [])
            if len(candidate) != 1 or len(confirmation) != 1 or fields.get("delete_ack") != ["1"]:
                self.send_error(400, "Select one model and confirm deletion")
                return
            try:
                if candidate[0] == "qwen3-06b-planner" and (running(PLANNER) or
                    (multimodal_profiles.load(PROFILE_PATH) or {}).get("orchestration_enabled")):
                    raise RuntimeError("Disable orchestration in the active profile before removing the CPU planner")
                if any((BENCHMARKS.busy, MEDIA_MANAGER.busy, CONTEXT_TUNER.busy,
                        ENGINE_UPDATES.busy, VLLM_UPDATES.busy, PARALLEL_TUNER.busy)):
                    raise RuntimeError("Finish the active benchmark, download, or tuning operation first")
                with LOCK:
                    MODEL_MANAGER.uninstall(candidate[0], confirmation[0])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/models?removed=1#specific-search")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/rename":
            candidate = fields.get("candidate", [])
            alias = fields.get("alias", [])
            if len(candidate) != 1 or len(alias) != 1:
                self.send_error(400, "Select one model and API ID")
                return
            try:
                if any((BENCHMARKS.busy, MEDIA_MANAGER.busy, CONTEXT_TUNER.busy,
                        ENGINE_UPDATES.busy, VLLM_UPDATES.busy, PARALLEL_TUNER.busy)):
                    raise RuntimeError("Finish the active benchmark, download, or tuning operation first")
                with LOCK:
                    MODEL_MANAGER.rename_alias(candidate[0], alias[0])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/models?renamed=1#specific-search")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path.startswith("/sharing/"):
            try:
                hardware = MODEL_MANAGER.hardware()
                slots = active_server_slots()
                settings = SHARING.settings(hardware, slots)
                created = None
                status_message = ""
                if self.path == "/sharing/parallel":
                    modes = fields.get("mode", [])
                    wanted = fields.get("slots", [])
                    if (len(modes) != 1 or len(wanted) != 1 or not wanted[0].isdecimal() or
                            modes[0] != active_mode()):
                        raise ValueError("Select the active model and a whole-number slot count")
                    if BENCHMARKS.busy or MODEL_MANAGER.busy or MEDIA_MANAGER.busy or CONTEXT_TUNER.busy or ENGINE_UPDATES.busy or VLLM_UPDATES.busy:
                        raise RuntimeError("Finish the active benchmark, download, context test or engine update first")
                    PARALLEL_TUNER.start(modes[0], int(wanted[0]))
                    status_message = "slot_test_started"
                elif self.path == "/sharing/save":
                    saved = SHARING.save_settings({key: fields.get(key, [""])[0] for key in FIELDS})
                    try:
                        verify_sharing_settings(saved)
                    except Exception:
                        SHARING.restore_settings(settings)
                        raise RuntimeError("Gateway did not accept sharing limits; previous settings restored")
                    status_message = "limits_saved"
                elif self.path == "/sharing/reset":
                    saved = SHARING.reset(hardware, slots)
                    try:
                        verify_sharing_settings(saved)
                    except Exception:
                        SHARING.restore_settings(settings)
                        raise RuntimeError("Gateway did not accept hardware defaults; previous settings restored")
                    status_message = "defaults_restored"
                elif self.path == "/sharing/client":
                    created = SHARING.create_client(fields.get("label", [""])[0])
                else:
                    ids = fields.get("client_id", [])
                    if len(ids) != 1 or not SHARING.revoke(ids[0]):
                        raise ValueError("Client key is missing or already revoked")
                    status_message = "key_revoked"
            except ValueError as exc:
                self._send_html(sharing_views.index(SHARING.settings(), SHARING.clients(), CSRF,
                                                    hardware, slots, active_mode(), PARALLEL_TUNER.status(),
                                                    message="Change not applied: " + str(exc)), status=400)
                return
            except RuntimeError as exc:
                self._send_html(sharing_views.index(SHARING.settings(), SHARING.clients(), CSRF,
                                                    hardware, slots, active_mode(), PARALLEL_TUNER.status(),
                                                    message="Change failed; current settings retained: " + str(exc)), status=409)
                return
            if created:
                self._send_html(sharing_views.index(SHARING.settings(), SHARING.clients(), CSRF,
                                                    hardware, slots, active_mode(), PARALLEL_TUNER.status(),
                                                    created=created))
            else:
                self.send_response(303)
                self.send_header("Location", "/sharing?status=" + status_message)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            return
        if self.path == "/webui/update/dismiss":
            job_ids = fields.get("job_id", [])
            if len(job_ids) != 1 or not WEBUI_UPDATES.dismiss_result(job_ids[0]):
                self.send_error(409, "No current Open WebUI update result to dismiss")
                return
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/webui/update":
            try:
                WEBUI_UPDATES.start_update()
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/context/tune":
            try:
                mode_values = fields.get("mode", [])
                token_values = fields.get("context_tokens", [])
                if len(mode_values) != 1 or len(token_values) != 1 or not token_values[0].isdecimal():
                    raise ValueError("Select a model and whole-number context")
                if active_mode() != mode_values[0]:
                    raise ValueError("Tune only the currently active model")
                if (BENCHMARKS.busy or MODEL_MANAGER.busy or MEDIA_MANAGER.busy or
                        ENGINE_UPDATES.busy or VLLM_UPDATES.busy or PARALLEL_TUNER.busy):
                    raise RuntimeError("Finish the active benchmark, download or engine update first")
                CONTEXT_TUNER.start(mode_values[0], int(token_values[0]))
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/models/hybrid":
            values = fields.get("enabled", [])
            if values not in ([], ["1"]):
                self.send_error(400, "Invalid GPU + RAM preference")
                return
            if MODEL_MANAGER.busy:
                self.send_error(409, "Finish the current model operation first")
                return
            try:
                MODEL_MANAGER.set_hybrid_enabled(values == ["1"])
            except sqlite3.Error:
                self.send_error(503, "Memory preference was not saved")
                return
            self.send_response(303)
            self.send_header("Location", "/models#hybrid-memory")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/hybrid/apply":
            candidates = fields.get("candidate", [])
            override = fields.get("override_fit", [])
            if len(candidates) != 1 or override not in ([], ["1"]):
                self.send_error(400, "Select one installed model and a valid memory override")
                return
            try:
                if BENCHMARKS.busy or CONTEXT_TUNER.busy or PARALLEL_TUNER.busy or ENGINE_UPDATES.busy or VLLM_UPDATES.busy:
                    raise RuntimeError("Finish the current benchmark or engine change first")
                MODEL_MANAGER.start_reconfigure_hybrid(candidates[0], allow_unfit=override == ["1"])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/models#hybrid-memory")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path in ("/models/refresh", "/models/search", "/models/hardware/rescan", "/models/engines/update", "/models/engine/check", "/models/engine/update", "/models/basalt/check", "/models/basalt/update", "/models/strata/check", "/models/strata/update", "/models/vllm/check", "/models/vllm/update", "/models/discovered/install"):
            try:
                if self.path.endswith(("/update", "/check")):
                    with LOCK:
                        if ALL_UPDATES.busy:
                            raise RuntimeError("Update All is already running")
                        if self.path.endswith("/update") and (MEDIA_LEASE or ENGINE_SWITCHING or
                                BENCHMARKS.busy or MODEL_MANAGER.busy or MEDIA_MANAGER.busy or
                                CONTEXT_TUNER.busy or PARALLEL_TUNER.busy or
                                any(u.status().get("busy") for u in ALL_UPDATES.engines.values())):
                            raise RuntimeError("Finish the current engine operation, GPU task, benchmark, download or tuning first")
                        if self.path == "/models/engines/update":
                            hardware = MODEL_MANAGER.hardware()
                            ALL_UPDATES.start(hardware, installed_images(hardware))
                        elif self.path.startswith("/models/basalt/"):
                            BASALT.start(MODEL_MANAGER.hardware(), self.path.split("/")[-1])
                        else:
                            updater = {"engine": ENGINE_UPDATES, "strata": STRATA_UPDATES,
                                       "vllm": VLLM_UPDATES}[self.path.split("/")[2]]
                            if self.path.endswith("/check"):
                                updater.check_async(force=True)
                            else:
                                updater.start_update()
                elif self.path == "/models/refresh":
                    DISCOVERY.start_refresh(fields.get("search", [""])[0])
                elif self.path == "/models/search":
                    values = fields.get("query", [""])
                    engines = fields.get("engine", ["any"])
                    if len(values) != 1 or len(engines) != 1:
                        raise ValueError("Choose one search term and one engine")
                    DISCOVERY.start_search(values[0], engines[0])
                elif self.path == "/models/hardware/rescan":
                    hardware = MODEL_MANAGER.hardware(force=True)
                    SHARING.settings(hardware, active_server_slots())
                    DISCOVERY.maybe_refresh(hardware)
                else:
                    selected = fields.get("candidate", [])
                    if len(selected) != 1:
                        raise ValueError("Select one discovered model")
                    candidate = DISCOVERY.candidate(selected[0])
                    if not candidate:
                        raise ValueError("Candidate is no longer in the latest search or catalog refresh")
                    override = fields.get("override_fit", [])
                    if override not in ([], ["1"]):
                        raise ValueError("Invalid memory override")
                    MODEL_MANAGER.start_install(selected[0], candidate, ENGINE_UPDATES.status().get("local_build"),
                                                allow_unfit=override == ["1"])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", "/models?tab=language#specific-search" if self.path == "/models/search" else
                             "/models?tab=language#catalog-results" if self.path == "/models/refresh" else
                             "/models?tab=language" if self.path == "/models/discovered/install" else
                             "/models?tab=system#engine" if self.path.endswith(("/update", "/check")) else "/models")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/benchmarks/delete":
            run_id = fields.get("run_id", [])
            before = fields.get("before", [])
            model_id = fields.get("model_id", [])
            if sum(bool(item) for item in (run_id, before, model_id)) != 1:
                self.send_error(400, "Choose one deletion action")
                return
            try:
                if run_id:
                    uuid.UUID(run_id[0])
                    deleted = BENCHMARKS.delete_run(run_id[0])
                elif model_id:
                    if len(model_id) != 1 or not 1 <= len(model_id[0]) <= 256:
                        raise ValueError("Invalid model")
                    selected_engine = fields.get("engine", [])
                    if selected_engine and (len(selected_engine) != 1 or selected_engine[0] not in
                                            ("llama_cpp", "gufo", "strata", "basalt", "vllm", "comfyui", "unknown")):
                        raise ValueError("Invalid engine")
                    deleted = BENCHMARKS.delete_model(model_id[0], selected_engine[0] if selected_engine else None)
                else:
                    date = dt.date.fromisoformat(before[0])
                    if date.isoformat() != before[0]:
                        raise ValueError("Invalid date")
                    deleted = BENCHMARKS.delete_before(date.isoformat() + "T00:00:00+00:00")
            except (ValueError, IndexError):
                self.send_error(400, "Invalid run or date")
                return
            if deleted is None:
                self.send_error(409, "Finish the active benchmark before deleting this model")
                return
            self.send_response(303)
            self.send_header("Location", f"/benchmarks?deleted={deleted}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/install":
            candidate = fields.get("candidate", [])
            if len(candidate) != 1:
                self.send_error(400, "Select one catalog model")
                return
            try:
                job_id = MODEL_MANAGER.start_install(candidate[0])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", f"/models?job={job_id}&tab=language")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/audio/uninstall":
            role, model = fields.get("role", [""])[0], fields.get("model", [""])[0]
            if fields.get("delete_ack") != ["1"]:
                self.send_error(400, "Confirm the audio model deletion with the checkbox")
                return
            try:
                uninstall_audio_model(role, model)
            except ValueError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            self.send_header("Location", f"/models?tab={role}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/audio/search":
            role, query = fields.get("role", [""])[0], fields.get("query", [""])[0]
            try:
                search_audio_models(role, query)
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except (OSError, KeyError, json.JSONDecodeError):
                self.send_error(502, "Could not verify audio models with Hugging Face")
                return
            self.send_response(303)
            self.send_header("Location", f"/models?tab={role}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/audio/install":
            role, model = fields.get("role", [""])[0], fields.get("model", [""])[0]
            if (role, model) not in {(kind, name) for kind, choices in AUDIO_MODELS.items()
                                      for name, _ in choices}:
                self.send_error(400, "Unsupported audio model")
                return
            request = urllib.request.Request("http://multimodal:8003/internal/audio-models/install",
                                             data=json.dumps({"role": role, "model": model}).encode(),
                                             headers={"Content-Type": "application/json",
                                                      "X-Internal-Token": os.environ["BENCHMARK_API_KEY"],
                                                      "X-AI-Client-ID": "switcher-controller"})
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    json.load(response)
            except (OSError, ValueError):
                self.send_error(502, "Audio worker could not queue this model download")
                return
            self.send_response(303)
            self.send_header("Location", f"/models?tab={role}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/media/search":
            role = fields.get("role", [""])[0]
            query = fields.get("query", [""])[0]
            try:
                if fields.get("refresh_adapter"):
                    MEDIA_MANAGER.refresh_adapter(fields["refresh_adapter"][0])
                else:
                    MEDIA_MANAGER.search(role, query, bases_only=fields.get("bases_only") == ["1"])
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except OSError as exc:
                self.send_error(502, f"Hugging Face search failed: {exc}")
                return
            self.send_response(303)
            self.send_header("Location", f"/models?tab={role}#hf-{role}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/media/uninstall":
            if fields.get("delete_ack") != ["1"]:
                self.send_error(400, "Confirm deletion with the checkbox")
                return
            active = multimodal_profiles.load(PROFILE_PATH) or {}
            try:
                MEDIA_MANAGER.uninstall(fields.get("candidate", [""])[0],
                                        (active.get("image_checkpoint"), active.get("image_edit_checkpoint"),
                                         active.get("video_model"),
                                         *(entry["name"] for stack in active.get("loras", {}).values()
                                           for entry in stack if entry.get("enabled"))))
            except ValueError as exc:
                self.send_error(409, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            role = fields.get("role", ["image"])[0]
            self.send_response(303)
            self.send_header("Location", "/models?tab=" + (role if role in ("image", "inpainting", "video") else "image"))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path == "/models/media/install":
            candidate = fields.get("candidate", [])
            if len(candidate) != 1:
                self.send_error(400, "Select one media model")
                return
            try:
                job_id = MEDIA_MANAGER.start_install(candidate[0], MODEL_MANAGER.hardware())
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except RuntimeError as exc:
                self.send_error(409, str(exc))
                return
            self.send_response(303)
            role = fields.get("role", ["image"])[0]
            tab = role if role in ("image", "video", "inpainting") else "image"
            self.send_header("Location", f"/models?media_job={job_id}&tab={tab}#install-{urllib.parse.quote(candidate[0])}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if fields.get("mode") not in ([mode] for mode in MODELS):
            self.send_error(403, "Invalid request")
            return
        mode = fields["mode"][0]
        if SELECTED_MODES and mode not in SELECTED_MODES and not mode.startswith("hf-"):
            self.send_error(403, "This workload was not selected at installation")
            return
        if self.path == "/benchmark":
            if CONTEXT_TUNER.busy or ENGINE_UPDATES.busy or VLLM_UPDATES.busy or PARALLEL_TUNER.busy:
                self.send_error(409, "Finish the context test or engine update before benchmarking")
                return
            run_id = BENCHMARKS.start(mode)
            if not run_id:
                self._send_html(benchmark_views.index(BENCHMARKS.list_runs(), CSRF, "A benchmark is already running.", active_mode()), 409)
                return
            self.send_response(303)
            self.send_header("Location", f"/benchmarks/{run_id}")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if BENCHMARKS.busy:
            self.send_error(409, "Benchmark in progress")
            return
        try:
            choice = fields.get("engine", [])
            if choice and (len(choice) != 1 or choice[0] not in ("llama_cpp", "gufo", "strata", "basalt", "vllm")):
                raise ValueError("Choose llama.cpp, Gufo, Basalt, Strata, or vLLM")
            switch(mode, engine=choice[0] if choice else None)
            self._page(f"Start requested for {mode}. Refresh status before opening the service.")
        except Exception as exc:
            self._page(f"Switch failed: {exc}", 500)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8001), Handler).serve_forever()
