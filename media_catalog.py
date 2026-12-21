"""Curated image/video model bundles for the installed ComfyUI service."""
import concurrent.futures
import datetime as dt
import hashlib
from functools import lru_cache
from pathlib import Path
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid

from benchmarks import docker_api, docker_stream_text
from model_catalog import DOWNLOAD_IMAGE, DOWNLOAD_SCRIPT, DownloadCancelled


def file(repo, source, destination):
    return (repo, source, destination)


MEDIA_CATALOG = (
    {"id": "sd21-inpaint", "name": "Stable Diffusion 2.1 Inpainting", "kind": "Inpainting", "use": "Masked object removal and local edits", "vram": 8, "ram": 16, "priority": 80,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/inpaint/", "files": (file("Comfy-Org/stable-diffusion-2.1", "512-inpainting-ema.safetensors", "checkpoints/512-inpainting-ema.safetensors"),)},
    {"id": "sdxl-base", "name": "SDXL 1.0 Base", "kind": "Image", "use": "General images and image-to-image editing", "vram": 8, "ram": 16, "priority": 81,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/sdxl/", "files": (file("stabilityai/stable-diffusion-xl-base-1.0", "sd_xl_base_1.0.safetensors", "checkpoints/sd_xl_base_1.0.safetensors"),)},
    {"id": "sdxl-turbo", "name": "SDXL Turbo", "kind": "Image", "use": "Fast previews and rough concepts", "vram": 8, "ram": 16, "priority": 77,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/sdturbo/", "files": (file("stabilityai/sdxl-turbo", "sd_xl_turbo_1.0_fp16.safetensors", "checkpoints/sd_xl_turbo_1.0_fp16.safetensors"),)},
    {"id": "animagine-xl-4", "name": "Animagine XL 4.0", "kind": "Image", "use": "Illustration and anime art", "vram": 8, "ram": 16, "priority": 74,
     "workflow": "https://huggingface.co/cagliostrolab/animagine-xl-4.0", "files": (file("cagliostrolab/animagine-xl-4.0", "animagine-xl-4.0.safetensors", "checkpoints/animagine-xl-4.0.safetensors"),)},
    {"id": "juggernaut-xl-v9", "name": "Juggernaut XL v9", "kind": "Image", "use": "Photorealistic SDXL images", "vram": 8, "ram": 16, "priority": 82,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/sdxl/", "files": (file("RunDiffusion/Juggernaut-XL-v9", "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors", "checkpoints/Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors"),)},
    {"id": "flux1-schnell-fp8", "name": "FLUX.1 Schnell FP8", "kind": "Image", "use": "Fast prompt-based images; single checkpoint", "vram": 20, "ram": 32, "priority": 88,
     "workflow": "https://huggingface.co/Comfy-Org/Flux-1-Schnell", "files": (file("Comfy-Org/Flux-1-Schnell", "flux1-schnell-fp8.safetensors", "checkpoints/flux1-schnell-fp8.safetensors"),)},
    {"id": "flux2-klein-4b", "name": "FLUX.2 Klein 4B", "kind": "Image", "use": "Image generation and reference-guided editing", "vram": 18, "ram": 32, "priority": 93,
     "workflow": "https://docs.comfy.org/tutorials/flux/flux-2-klein", "files": (
         file("Comfy-Org/Flux-2-Klein-4B", "split_files/diffusion_models/flux-2-klein-4b.safetensors", "diffusion_models/flux-2-klein-4b.safetensors"),
         file("Comfy-Org/Flux-2-Klein-4B", "split_files/text_encoders/qwen_3_4b.safetensors", "text_encoders/qwen_3_4b.safetensors"),
         file("Comfy-Org/Flux-2-Klein-4B", "split_files/vae/flux2-vae.safetensors", "vae/flux2-vae.safetensors"))},
    {"id": "z-image-turbo", "name": "Z-Image Turbo", "kind": "Image", "use": "Fast photorealism and English/Chinese text", "vram": 16, "ram": 32, "priority": 91,
     "workflow": "https://docs.comfy.org/tutorials/image/z-image/z-image-turbo", "files": (
         file("Comfy-Org/Z-Image-Turbo", "split_files/diffusion_models/z_image_turbo_bf16.safetensors", "diffusion_models/z_image_turbo_bf16.safetensors"),
         file("Comfy-Org/Z-Image-Turbo", "split_files/text_encoders/qwen_3_4b.safetensors", "text_encoders/qwen_3_4b.safetensors"),
         file("Comfy-Org/Z-Image-Turbo", "split_files/vae/ae.safetensors", "vae/ae.safetensors"))},
    {"id": "z-image-turbo-ablit", "name": "Z-Image Turbo + abliterated Qwen encoder", "kind": "Image", "use": "Fast photorealism with an abliterated prompt encoder", "vram": 16, "ram": 32, "priority": 90, "ablit": True,
     "workflow": "https://docs.comfy.org/tutorials/image/z-image/z-image-turbo", "files": (
         file("Comfy-Org/Z-Image-Turbo", "split_files/diffusion_models/z_image_turbo_bf16.safetensors", "diffusion_models/z_image_turbo_bf16.safetensors"),
         file("BoyoDiffusion/qwen_abliterated_fp8_e4m3fn.safetensors", "qwen_abliterated_fp8_e4m3fn.safetensors", "text_encoders/qwen_abliterated_fp8_e4m3fn.safetensors"),
         file("Comfy-Org/Z-Image-Turbo", "split_files/vae/ae.safetensors", "vae/ae.safetensors"))},
    {"id": "flux1-dev-ablit-q4", "name": "FLUX.1-dev Abliterated V2 Q4_K_M", "kind": "Image", "use": "Abliterated FLUX image generation; manual ComfyUI-GGUF workflow", "vram": 12, "ram": 24, "priority": 86, "ablit": True, "profile_role": "manual",
     "workflow": "https://github.com/city96/ComfyUI-GGUF", "files": (
         file("anlord/Flux-12B-abliterated-V2-GGUF", "flux-abliterated-v2-Q4_K_M.gguf", "diffusion_models/flux-abliterated-v2-Q4_K_M.gguf"),
         file("comfyanonymous/flux_text_encoders", "clip_l.safetensors", "text_encoders/clip_l.safetensors"),
         file("comfyanonymous/flux_text_encoders", "t5xxl_fp16.safetensors", "text_encoders/t5xxl_fp16.safetensors"),
         file("camenduru/FLUX.1-dev", "ae.safetensors", "vae/ae.safetensors"))},
    {"id": "wan22-5b", "name": "Wan 2.2 TI2V 5B", "kind": "Video", "use": "Text-to-video and image-to-video clips", "vram": 20, "ram": 32, "priority": 96,
     "workflow": "https://docs.comfy.org/tutorials/video/wan/wan2_2", "files": (
         file("Comfy-Org/Wan-2.2", "split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors", "diffusion_models/wan2.2_ti2v_5B_fp16.safetensors"),
         file("Comfy-Org/Wan-2.2", "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
         file("Comfy-Org/Wan-2.2", "split_files/vae/wan2.2_vae.safetensors", "vae/wan2.2_vae.safetensors"))},
    {"id": "wan21-1b", "name": "Wan 2.1 T2V 1.3B", "kind": "Video", "use": "Lower-memory text-to-video experiments", "vram": 12, "ram": 24, "priority": 72,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/wan/", "files": (
         file("Comfy-Org/Wan-2.1", "split_files/diffusion_models/wan2.1_t2v_1.3B_fp16.safetensors", "diffusion_models/wan2.1_t2v_1.3B_fp16.safetensors"),
         file("Comfy-Org/Wan-2.1", "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
         file("Comfy-Org/Wan-2.1", "split_files/vae/wan_2.1_vae.safetensors", "vae/wan_2.1_vae.safetensors"))},
    {"id": "ltx-video-2b", "name": "LTX-Video 2B v0.9.5", "kind": "Video", "use": "Lightweight text-to-video and image-to-video", "vram": 16, "ram": 24, "priority": 80,
     "workflow": "https://comfyanonymous.github.io/ComfyUI_examples/ltxv/", "files": (
         file("Lightricks/LTX-Video", "ltx-video-2b-v0.9.5.safetensors", "checkpoints/ltx-video-2b-v0.9.5.safetensors"),
         file("comfyanonymous/flux_text_encoders", "t5xxl_fp16.safetensors", "text_encoders/t5xxl_fp16.safetensors"))},
)
MEDIA_BY_ID = {item["id"]: item for item in MEDIA_CATALOG}
ALLOWED_FOLDERS = {"checkpoints", "diffusion_models", "text_encoders", "vae", "loras"}

# Rough RTX 3090 planning ranges, not measured on this host. Image: one 1024x1024
# output; video: 30 seconds at 24 fps assembled from short model-native clips.
# Actual workflows, step counts, offloading, and upscaling can change runtime greatly.
ESTIMATES_3090 = {
    "sd21-inpaint": ("NA", "~5–18 s", "NA", "NA"),
    "sdxl-base": ("~6–20 s", "~5–18 s", "NA", "NA"),
    "sdxl-turbo": ("~1–5 s", "~1–5 s", "NA", "NA"),
    "animagine-xl-4": ("~6–20 s", "NA", "NA", "NA"),
    "juggernaut-xl-v9": ("~6–20 s", "~5–18 s", "NA", "NA"),
    "flux1-schnell-fp8": ("~5–20 s", "NA", "NA", "NA"),
    "flux2-klein-4b": ("~5–20 s", "~5–25 s", "NA", "NA"),
    "z-image-turbo": ("~6–25 s", "NA", "NA", "NA"),
    "z-image-turbo-ablit": ("~6–25 s", "NA", "NA", "NA"),
    "flux1-dev-ablit-q4": ("Unmeasured", "NA", "NA", "NA"),
    "wan22-5b": ("NA", "NA", "~30–90 min; 6 clips", "Upscale required; unmeasured"),
    "wan21-1b": ("NA", "NA", "720p not recommended; unmeasured", "Upscale required; unmeasured"),
    "ltx-video-2b": ("NA", "NA", "~15–60 min; 4+ clips", "Upscale required; unmeasured"),
}


def estimated_benchmarks(candidate, hardware):
    gpu = str(hardware.get("gpu") or "").lower()
    if "rtx 3090" not in gpu or hardware.get("vram_mib", 0) < 24 * 1024:
        return ("Uncalibrated",) * 4
    return ESTIMATES_3090[candidate["id"]]


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def safe_destination(destination):
    parts = destination.split("/")
    return (len(parts) == 2 and parts[0] in ALLOWED_FOLDERS and
            bool(re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:safetensors|gguf)", parts[1], re.I)) and
            (not parts[1].lower().endswith(".gguf") or parts[0] == "diffusion_models"))


def declared_bases(info):
    card = info.get("cardData") or {}
    names = card.get("base_model", []) if isinstance(card, dict) else []
    names = list(names) if isinstance(names, list) else [names]
    names += [tag.split(":")[-1] for tag in info.get("tags") or [] if tag.startswith("base_model:")]
    return list(dict.fromkeys(name for name in names if isinstance(name, str) and
                re.fullmatch(r"[\w-][\w.-]*/[\w-][\w.-]*", name, re.ASCII)))[:4]


H3_REPO = "Comfy-Org/MiniMax-H3"
H3_ASSETS = ("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
             "vae/minimax_h3_video_vae_int8_convrot.safetensors")


def h3_models(root):
    return sorted(p.name for p in (root / "diffusion_models").glob("*.safetensors")
                  if not p.is_symlink() and p.name.lower().startswith("minimax_h3_fl2va"))


def family(text):
    text = text.lower()
    for pattern, label in (
        (r"minimax[._ -]?h3", "MiniMax H3"),
        (r"wan[._ -]?2[._ -]?2", "Wan 2.2"),
        (r"wan[._ -]?2[._ -]?1", "Wan 2.1"),
        (r"sd[._ -]?xl|stable.diffusion.xl|xl[_.-]", "SDXL"),
        (r"sd[._ -]?1[._ -]?5|stable.diffusion.v?1.5", "SD 1.5"),
        (r"sd[._ -]?2[._ -]?1|stable.diffusion.2.1|512-inpainting-ema", "SD 2.1"),
        (r"flux[._ -]?2", "FLUX 2"), (r"flux", "FLUX 1"),
        (r"ltx.video", "LTX Video"), (r"z.image", "Z Image"),
        (r"qwen.image", "Qwen Image")):
        if re.search(pattern, text):
            if label == "Wan 2.1":
                size = re.search(r"(1[._]3|14)b", text)
                if size:
                    return label + " " + size[1].replace("_", ".") + "B"
            return label
    return ""


def lora_info(repo, source, info):
    bases = declared_bases(info)
    return {"bases": bases, "family": family(" ".join(bases + [source, repo]))}


@lru_cache(maxsize=128)
def _signature(path, stamp, size):
    # Read only the bounded safetensors header, never the tensor payload.
    try:
        with path.open("rb") as stream:
            length = int.from_bytes(stream.read(8), "little")
            if not 2 <= length <= min(size - 8, 16 * 1024**2):
                return {}, ""
            data = json.loads(stream.read(length))
        meta = data.pop("__metadata__", {})
        hint = family(" ".join(str(meta.get(k, "")) for k in
                      ("ss_base_model_version", "modelspec.architecture", "ss_sd_model_name")))
        shapes = {}
        for key, value in data.items():
            if not key.endswith(".weight"):
                continue
            key = key.removeprefix("model.").removeprefix("diffusion_model.")
            shapes[key] = value.get("shape") or []
        return shapes, hint
    except (OSError, ValueError, AttributeError, TypeError):
        return {}, ""


def signature(path):
    try:
        stat = path.stat()
        return _signature(path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}, ""


def compare_adapter(adapter, base, adapter_family, base_family):
    if adapter_family and base_family and adapter_family != base_family:
        if not (adapter_family.startswith("Wan 2.1") and base_family.startswith("Wan 2.1")
                and "Wan 2.1" in (adapter_family, base_family)):
            return "Mismatch · different model families or sizes"
    hits = 0
    for key, dims in adapter.items():
        match = re.fullmatch(r"(.+)\.lora_(A|B|up|down)\.weight", key)
        if not match or not isinstance(dims, list) or len(dims) != 2:
            continue
        shape = base.get(match[1] + ".weight")
        if isinstance(shape, list) and len(shape) == 2:
            axis = 1 if match[2] in ("A", "down") else 0
            if shape[axis] != dims[axis]:
                return "Mismatch · tensor dimensions differ"
            hits += 1
    if any(k.startswith("audio_patch_proj.") for k in adapter) and base and "audio_patch_proj.weight" not in base:
        return "Mismatch · base lacks audio layers"
    if hits >= 4:
        return "Likely compatible · matching tensor dimensions"
    if adapter_family and base_family:
        return "Likely compatible · same family"
    return "Unknown · verify before enabling"


class MediaManager:
    def __init__(self, db_path):
        self.db_path = db_path
        self.path = os.environ["MEDIA_MODEL_DIR"]
        self.host_path = os.environ["MEDIA_HOST_DIR"]
        self.lock = threading.Lock()
        self.busy = False
        self.pending_installs = []
        self.reserved_bytes = 0
        self.cache = {}
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS media_jobs (
                id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, started_at TEXT NOT NULL,
                ended_at TEXT, status TEXT NOT NULL, stage TEXT NOT NULL, error TEXT)""")
            cancelled_on_restart = [row[0] for row in db.execute("SELECT id FROM media_jobs WHERE status='cancel_requested'")]
            db.execute("UPDATE media_jobs SET status='cancelled',stage='cancelled during restart',ended_at=? WHERE status='cancel_requested'", (utc_now(),))
            db.execute("UPDATE media_jobs SET status='interrupted', stage='controller restarted', ended_at=? WHERE status IN ('queued','running','cancel_requested','finalizing')", (utc_now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS media_searches
                (id TEXT PRIMARY KEY, role TEXT, query TEXT, created_at TEXT, items_json TEXT)""")
            if "notes" not in {r[1] for r in db.execute("PRAGMA table_info(media_searches)")}:
                db.execute("ALTER TABLE media_searches ADD COLUMN notes TEXT DEFAULT '[]'")
            db.execute("CREATE TABLE IF NOT EXISTS adapter_info (candidate_id TEXT PRIMARY KEY, metadata TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS media_owned
                (candidate_id TEXT PRIMARY KEY, role TEXT NOT NULL, name TEXT NOT NULL,
                 repo TEXT NOT NULL, destination TEXT NOT NULL, sha256 TEXT NOT NULL,
                 size INTEGER NOT NULL, installed_at TEXT NOT NULL)""")
        for ident in cancelled_on_restart:
            for number in range(1, 20):
                try:
                    docker_api("DELETE", f"/containers/local-ai-media-download-{ident[:12]}-{number}?force=1")
                except Exception:
                    pass
            shutil.rmtree(os.path.join(self.path, ".media_downloads", ident), ignore_errors=True)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def jobs(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM media_jobs WHERE status IN ('queued','running','cancel_requested','finalizing') OR rowid IN (SELECT rowid FROM media_jobs ORDER BY rowid DESC LIMIT 10) ORDER BY rowid DESC")]

    def owned(self):
        with self.connect() as db:
            meta = {key: json.loads(data) for key, data in db.execute("SELECT * FROM adapter_info")}
            return [dict(row, adapter=meta.get(row["candidate_id"])) for row in
                    db.execute("SELECT * FROM media_owned ORDER BY installed_at DESC")]

    def adapters(self, owned):
        root = Path(self.path)
        folder = root / "loras"
        if folder.is_symlink() or not any(folder.glob("*.safetensors")):
            return []
        catalog = {m["destination"]: m for m in owned}
        bases = {}
        for base_dir in ("checkpoints", "diffusion_models"):
            for path in (root / base_dir).glob("*.safetensors"):
                if path.is_file() and not path.is_symlink():
                    shapes, hint = signature(path)
                    repo = catalog.get(base_dir + "/" + path.name, {}).get("repo", "")
                    bases[path.name] = (shapes, hint or family(path.name + " " + repo))
        result = []
        for path in sorted(folder.glob("*.safetensors")):
            if not path.is_file() or path.is_symlink():
                continue
            entry = catalog.get("loras/" + path.name, {})
            meta = entry.get("adapter") or {}
            shapes, hint = signature(path)
            arch = hint or meta.get("family") or family(path.name)
            matches = {name: compare_adapter(shapes, weights, arch, kind)
                       for name, (weights, kind) in bases.items()}
            result.append(dict(name=path.name, family=arch, bases=meta.get("bases", []), matches=matches,
                               repo=entry.get("repo", ""), role=entry.get("role", "image")))
        return result

    def refresh_adapter(self, ident):
        item = next((m for m in self.owned() if m["candidate_id"] == ident and
                     m["destination"].startswith("loras/")), None)
        if not item:
            raise ValueError("Choose an installed adapter")
        repo = item["repo"]
        self.cache.pop(repo, None)
        meta = lora_info(repo, item["destination"], self._repo(repo))
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO adapter_info VALUES(?,?)", (ident, json.dumps(meta)))

    def uninstall(self, candidate_id, active_names=()):
        with self.lock:
            if self.busy:
                raise RuntimeError("Finish media downloads before uninstalling")
            with self.connect() as db:
                row = db.execute("SELECT * FROM media_owned WHERE candidate_id=?", (candidate_id,)).fetchone()
            if not row:
                raise ValueError("This media file was not downloaded by the switcher after ownership tracking began")
            if not safe_destination(row["destination"]):
                raise ValueError("Unsafe media model path")
            if os.path.basename(row["destination"]) in active_names:
                raise ValueError("Select a different model in the active Task profile first")
            item = dict(row)
            path = self._destination(item)
            if os.path.islink(path):
                raise ValueError("Unsafe media model path")
            if os.path.isfile(path):
                self._verify(path, item)
                os.unlink(path)
            with self.connect() as db:
                db.execute("DELETE FROM media_owned WHERE candidate_id=?", (candidate_id,))

    def latest_search(self, role):
        with self.connect() as db:
            row = db.execute("SELECT * FROM media_searches WHERE role=? ORDER BY rowid DESC LIMIT 1", (role,)).fetchone()
        return {"query": row["query"], "items": json.loads(row["items_json"]), "notes": json.loads(row["notes"] or "[]")} if row else {"query": "", "items": []}

    def searched_candidate(self, ident):
        with self.connect() as db:
            rows = db.execute("SELECT items_json FROM media_searches ORDER BY rowid DESC LIMIT 20").fetchall()
        return next((item for row in rows for item in json.loads(row[0]) if item["id"] == ident), None)

    def search(self, role, query, bases_only=False):
        if role not in ("image", "inpainting", "video") or not isinstance(query, str) or not 2 <= len(query.strip()) <= 200:
            raise ValueError("Enter a model name or a Hugging Face repository")
        query = query.strip().removeprefix("https://huggingface.co/").strip("/")
        repo_pattern = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*"
        if re.fullmatch(repo_pattern, query):
            repos = [query]
        else:
            if "/" in query or len(query) < 2:
                raise ValueError("Use a model name or owner/repository")
            url = "https://huggingface.co/api/models?" + urllib.parse.urlencode(
                {"search": query, "sort": "downloads", "direction": "-1", "limit": 24})
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "local-ai-model-switcher/2"}), timeout=15) as response:
                found = json.load(response)
            if not isinstance(found, list):
                raise ValueError("Unexpected Hugging Face search response")
            repos = [row["id"] for row in found if isinstance(row, dict) and
                     isinstance(row.get("id"), str) and re.fullmatch(repo_pattern, row["id"])]
            # Known bundles are often buried under adapters in broad searches.
            terms = re.sub("[^a-z0-9]", "", query.lower())
            for item in MEDIA_CATALOG:
                repo = item["files"][0][0]
                if (item["kind"].lower() == role and terms and terms in
                        re.sub("[^a-z0-9]", "", (repo + " " + item["name"]).lower()) and repo not in repos):
                    repos.insert(0, repo)

        def inspect(repo):
            try:
                info = self._repo(repo)
            except (OSError, ValueError, KeyError) as exc:
                return [], str(exc)[:160]
            candidates = []
            rejected = []
            probes = 0
            for files, profile in self._media_files(role, repo, info):
                source = files[0][1]
                candidate = {"id": "media-hf-" + hashlib.sha256((repo + source).encode()).hexdigest()[:16],
                             "name": repo.split("/")[1], "kind": role.title(), "role": role,
                             "use": "Hugging Face search result", "vram": 0, "ram": 0, "priority": 0,
                             "ablit": "ablit" in repo.lower(), "profile_role": profile,
                             "workflow": "https://docs.comfy.org/", "files": files, "repo": repo}
                try:
                    manifests = self.metadata(candidate)
                except (OSError, ValueError, KeyError) as exc:
                    rejected.append(str(exc)[:160])
                    continue
                primary = manifests[0]
                if (len(files) == 1 and source.lower().endswith(".safetensors")
                        and not files[0][2].startswith("loras/") and primary["size"] < 1_000_000_000):
                    if probes >= 2:
                        continue
                    probes += 1
                    if not self._adapter_header(primary):
                        rejected.append("Small weight file could not be identified as a standalone model or LoRA.")
                        continue
                    candidate["files"] = (file(repo, source, "loras/" + source.split("/")[-1]),)
                    candidate["profile_role"] = "manual"
                if candidate["files"][0][2].startswith("loras/"):
                    if bases_only:
                        rejected.append("This repository lists adapters, not a standalone base for this workflow.")
                        continue
                    candidate["adapter"] = lora_info(repo, source, info)
                    candidate["profile_role"] = "adapter"
                candidate["total_gb"] = round(sum(item["size"] for item in manifests) / 1e9, 1)
                candidates.append(candidate)
                if len(candidates) >= (12 if "/" in query else 4):
                    break
            return candidates, "" if candidates else (rejected or ["No supported file for this tab. Check the model type, adapters or split weights."])[0]

        items, notes = [], []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for repo, (matches, reason) in zip(repos, pool.map(inspect, repos)):
                items.extend(matches)
                if reason:
                    notes.append([repo, reason])
        with self.connect() as db:
            db.execute("INSERT INTO media_searches(id,role,query,created_at,items_json,notes) VALUES(?,?,?,?,?,?)",
                       (str(uuid.uuid4()), role, query, utc_now(), json.dumps(items), json.dumps(notes)))
        return items

    @staticmethod
    def _adapter_header(item):
        """Check a bounded prefix for LoRA tensor keys in untagged small weights."""
        url = f'https://huggingface.co/{item["repo"]}/resolve/{item["revision"]}/{item["source"]}'
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-8191"}), timeout=4) as response:
                header = response.read(8192)
        except OSError:
            return False
        return bool(re.search(rb'"[^"]*lora[_.][^"]*":\s*\{', header[8:], re.I))

    @staticmethod
    def _media_files(role, repo, info):
        """Preserve known companion sets. Offer other standalone media weights for manual workflows."""
        pipeline = info.get("pipeline_tag") or ""
        if pipeline and pipeline not in ("image-to-image", "text-to-image", "inpainting", "image-to-video",
                                         "text-to-video", "video-to-video", "unconditional-image-generation", "any-to-any"):
            return
        if info.get("gated") or info.get("private"):
            return
        curated = {m["files"][0][1] for m in MEDIA_CATALOG if m["files"][0][0] == repo}
        for row in sorted(info.get("siblings", []), key=lambda r: r.get("rfilename") not in curated):
            source = row.get("rfilename", "")
            if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:safetensors|gguf)", source, re.I):
                continue
            name = source.split("/")[-1]
            text = (repo + "/" + source).lower()
            tagged_adapter = ("lora" in (info.get("tags") or []) or
                              any(t.startswith("base_model:adapter:") for t in info.get("tags") or []) or
                              re.search(r"(?:^|[/_.-])loras?(?:[/_.-]|$)", text))
            if (re.search(r"lycoris|controlnet|embedding|(?:text|audio|vision|image)[_-]?encoder|wav2vec|(?:^|[/_.-])(?:vae|clip|t5|umt5|ae|mmproj)(?:[/_.-]|$)", text)
                    or re.search(r"-\d{5}-of-\d{5}", name)
                    or (not tagged_adapter and ("adapter" in text or re.match(r"(?:model|diffusion_pytorch_model|pytorch_model)[.]", name, re.I)))
                    or any(part in source.lower().split("/") for part in ("transformer", "unet", "safety_checker"))):
                continue
            known = next((m for m in MEDIA_CATALOG if m["files"][0][:2] == (repo, source)), None)
            if known:
                if known["kind"].lower() == role:
                    yield known["files"], known.get("profile_role", role if role != "video" or known["id"] == "wan21-1b" else "manual")
                continue
            video = "video" in pipeline or re.search(r"minimax[._ -]?h3|wan[._ -]?2|ltx|hunyuanvideo|video|[it]2v|cogvideo|mochi", text + " " + " ".join(declared_bases(info)).lower())
            inpaint = "inpaint" in text or "inpaint" in pipeline or "inpainting" in (info.get("tags") or [])
            if (role == "video") != bool(video):
                continue
            if name.lower().endswith(".safetensors") and tagged_adapter:
                if role != "image" or not inpaint:
                    yield (file(repo, source, "loras/" + name),), "manual"
                continue
            if not video and (role == "inpainting") != inpaint:
                continue
            if not video and not inpaint and not (pipeline or re.search(r"sdxl|xl|stable.diffusion|sd[._-]?[123]|flux|krea|image|aio|diffusion|checkpoint|pixart|chroma", text)):
                continue
            if video and name.lower().startswith("minimax_h3_fl2va") and name.endswith(".safetensors"):
                yield (file(repo, source, "diffusion_models/" + name),
                       *(file(H3_REPO, asset, asset) for asset in H3_ASSETS)), "video"
                continue
            if re.fullmatch(r"wan2\.1_t2v_[A-Za-z0-9_.-]+\.safetensors", name, re.I):
                yield (file(repo, source, "diffusion_models/" + name), *MEDIA_BY_ID["wan21-1b"]["files"][1:]), role
                continue
            if role == "image" and "flux" in text and "ablit" in text and name.lower().endswith(".gguf"):
                yield (file(repo, source, "diffusion_models/" + name), *MEDIA_BY_ID["flux1-dev-ablit-q4"]["files"][1:]), "manual"
                continue
            diffusion = (name.lower().endswith(".gguf") or "diffusion_models/" in source.lower() or
                         ("checkpoints/" not in source.lower() and "aio" not in text and
                          (video or "flux" in text or "z-image" in text)))
            folder = "diffusion_models" if diffusion else "checkpoints"
            profile = role if not diffusion and ("xl" in text or inpaint) else "manual"
            yield (file(repo, source, folder + "/" + name),), profile

    def _job(self, job_id, **values):
        with self.connect() as db:
            columns = ", ".join(f"{key}=?" for key in values)
            db.execute(f"UPDATE media_jobs SET {columns} WHERE id=?", (*values.values(), job_id))

    def cancel_install(self, job_id):
        with self.lock:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT status FROM media_jobs WHERE id=?", (job_id,)).fetchone()
                if not row or row["status"] not in ("queued", "running", "cancel_requested"):
                    raise ValueError("Download is finished or cannot be cancelled during finalization")
                pending = next((item for item in self.pending_installs if item[0] == job_id), None)
                if pending:
                    self.pending_installs.remove(pending)
                    self.reserved_bytes = max(0, self.reserved_bytes - pending[2])
                status = "cancelled" if pending else "cancel_requested"
                db.execute("UPDATE media_jobs SET status=?,stage=?,ended_at=? WHERE id=?",
                           (status, "cancelled before starting" if pending else "cancellation requested",
                            utc_now() if pending else None, job_id))
        if status == "cancel_requested":
            for number in range(1, 20):
                try:
                    docker_api("DELETE", f"/containers/local-ai-media-download-{job_id[:12]}-{number}?force=1")
                except RuntimeError:
                    pass
        return status

    def _check_download(self, job_id, final=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM media_jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] in ("cancel_requested", "cancelled"):
                raise DownloadCancelled()
            if final:
                if row["status"] != "running":
                    raise DownloadCancelled()
                db.execute("UPDATE media_jobs SET status='finalizing',stage='finishing installation' WHERE id=?", (job_id,))

    def _repo(self, repo):
        cached = self.cache.get(repo)
        if cached and time.monotonic() - cached[0] < 1800:
            return cached[1]
        url = "https://huggingface.co/api/models/" + urllib.parse.quote(repo, safe="/") + "/revision/main?blobs=true"
        request = urllib.request.Request(url, headers={"User-Agent": "local-ai-model-switcher/1"})
        with urllib.request.urlopen(request, timeout=20) as response:
            info = json.load(response)
        if info.get("gated") or not re.fullmatch(r"[0-9a-f]{40}", info.get("sha", "")):
            raise ValueError(f"Repository unavailable or gated: {repo}")
        self.cache[repo] = (time.monotonic(), info)
        return info

    def metadata(self, candidate):
        files = []
        for repo, source, destination in candidate["files"]:
            if not safe_destination(destination) or not re.fullmatch(r"[A-Za-z0-9_.\-/]+\.(?:safetensors|gguf)", source, re.I) or ".." in source.split("/"):
                raise ValueError("Unsafe catalog path")
            info = self._repo(repo)
            blob = next((row for row in info.get("siblings", []) if row.get("rfilename") == source), None)
            if not blob:
                raise ValueError(f"Missing Hugging Face file: {repo}/{source}")
            size = blob.get("size") or (blob.get("lfs") or {}).get("size")
            digest = (blob.get("lfs") or {}).get("sha256")
            if not isinstance(size, int) or not (0 if destination.startswith("loras/") else 100_000_000) < size < 35_000_000_000 or not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
                raise ValueError(f"Missing verified metadata: {repo}/{source}")
            files.append({"repo": repo, "source": source, "destination": destination,
                          "revision": info["sha"], "size": size, "sha256": digest})
        return files

    def _destination(self, item):
        path = os.path.join(self.path, item["destination"])
        base = os.path.realpath(self.path)
        parent = os.path.realpath(os.path.dirname(path))
        if os.path.islink(path) or not parent.startswith(base + os.sep):
            raise ValueError("Unsafe media model destination")
        return path

    def recommendations(self, hardware, prefer_ablit=True):
        def get(candidate):
            try:
                return candidate, self.metadata(candidate)
            except (OSError, ValueError, KeyError):
                return candidate, None
        chosen = tuple(candidate for candidate in MEDIA_CATALOG
                       if candidate["id"] != ("z-image-turbo" if prefer_ablit else "z-image-turbo-ablit"))
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            fetched = list(pool.map(get, chosen))
        disk_free = shutil.disk_usage(self.path).free
        suggestions = []
        for candidate, files in fetched:
            if not files:
                continue
            if not hardware["vram_mib"] or hardware["vram_mib"] < candidate["vram"] * 1024 or hardware["ram_gib"] < candidate["ram"]:
                continue
            conflicts = [item for item in files if os.path.lexists(os.path.join(self.path, item["destination"]))
                         and (not os.path.isfile(self._destination(item)) or os.path.getsize(self._destination(item)) != item["size"])]
            missing = [item for item in files if not os.path.isfile(self._destination(item)) or os.path.getsize(self._destination(item)) != item["size"]]
            needed = sum(item["size"] for item in missing)
            if needed * 1.15 > disk_free:
                continue
            suggestions.append({**candidate, "installed": not missing, "conflict": bool(conflicts),
                                "ablit": candidate.get("ablit", False),
                                "estimates": estimated_benchmarks(candidate, hardware),
                                "total_gb": round(sum(item["size"] for item in files) / 1e9, 1),
                                "download_gb": round(needed / 1e9, 1), "files_count": len(files)})
        suggestions.sort(key=lambda item: (-item["priority"], item["name"]))
        return suggestions

    def start_install(self, candidate_id, hardware):
        candidate = MEDIA_BY_ID.get(candidate_id) or self.searched_candidate(candidate_id)
        if not candidate:
            raise ValueError("Unknown media model")
        with self.lock:
            with self.connect() as db:
                if db.execute("SELECT 1 FROM media_jobs WHERE candidate_id=? AND status IN ('queued','running','cancel_requested','finalizing')",
                              (candidate_id,)).fetchone():
                    raise ValueError("This media model is already queued or downloading")
            if not candidate.get("role") and (not hardware["vram_mib"] or hardware["vram_mib"] < candidate["vram"] * 1024 or hardware["ram_gib"] < candidate["ram"]):
                raise ValueError("This model is not recommended for the detected hardware")
            files = self.metadata(candidate)
            conflicts = [item for item in files if os.path.lexists(os.path.join(self.path, item["destination"]))
                         and (not os.path.isfile(self._destination(item)) or os.path.getsize(self._destination(item)) != item["size"])]
            if conflicts:
                raise ValueError("A ComfyUI file has the same name but a different size; move it before installing")
            missing = [item for item in files if not os.path.isfile(self._destination(item)) or os.path.getsize(self._destination(item)) != item["size"]]
            if not missing:
                raise ValueError("All files are already installed")
            reserve = int(sum(item["size"] for item in missing) * 1.15)
            if reserve + self.reserved_bytes > shutil.disk_usage(self.path).free:
                raise ValueError("Insufficient media model storage")
            job_id = str(uuid.uuid4())
            with self.connect() as db:
                db.execute("INSERT INTO media_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                           (job_id, candidate_id, utc_now(), "queued", "queued behind current download" if self.busy else "queued"))
            self.reserved_bytes += reserve
            if self.busy:
                self.pending_installs.append((job_id, missing, reserve))
            else:
                self.busy = True
                threading.Thread(target=self._install, args=(job_id, missing, reserve), daemon=True).start()
            return job_id

    def _verify(self, path, item):
        if os.path.getsize(path) != item["size"]:
            raise ValueError("File size does not match Hugging Face: " + item["destination"])
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            while chunk := stream.read(4 * 2**20):
                digest.update(chunk)
        if digest.hexdigest() != item["sha256"]:
            raise ValueError("SHA256 does not match Hugging Face: " + item["destination"])

    def _retry_transfer(self, job_id, stage, item, source_url):
        """Replace a corrupt staged transfer once, then check the stored bytes again."""
        os.unlink(stage)
        self._check_download(job_id)
        self._job(job_id, stage="Checksum mismatch. Retrying " + item["source"])
        url = source_url + "/" + urllib.parse.quote(item["source"], safe="/")
        received = 0
        update = 0
        with urllib.request.urlopen(url, timeout=90) as response, open(stage, "xb") as output:
            while chunk := response.read(4 * 2**20):
                received += len(chunk)
                if received > item["size"]:
                    raise ValueError("Retry exceeded expected file size")
                if time.monotonic() >= update:
                    self._check_download(job_id)
                    self._job(job_id, stage=f"Retrying {item['source']} · {received/item['size']:.1%}")
                    update = time.monotonic() + 2
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        self._check_download(job_id)
        self._job(job_id, stage="Verifying retry · " + item["source"])
        self._verify(stage, item)

    def _install(self, job_id, files, reserve=0):
        created = []
        stages = []
        owned_id = None
        try:
            with self.connect() as db:
                started = db.execute("UPDATE media_jobs SET status='running',stage='checking existing files' WHERE id=? AND status='queued'", (job_id,)).rowcount
            if not started:
                raise DownloadCancelled()
            for number, item in enumerate(files, 1):
                self._check_download(job_id)
                destination = self._destination(item)
                if os.path.exists(destination):
                    self._verify(destination, item)
                    continue
                repo_folder = item["repo"].replace("/", "--")
                staged_root = ".media_downloads/" + job_id + "/" + repo_folder
                stage = os.path.join(self.path, staged_root, item["source"])
                stages.append(stage)
                self._job(job_id, stage=f"downloading {number}/{len(files)}: {os.path.basename(destination)}")
                name = "local-ai-media-download-" + job_id[:12] + "-" + str(number)
                source_url = ("https://huggingface.co/" + urllib.parse.quote(item["repo"], safe="/") +
                              "/resolve/" + item["revision"])
                config = {"Image": DOWNLOAD_IMAGE,
                          "Cmd": ["python", "-c", DOWNLOAD_SCRIPT, source_url,
                                  "/models/" + staged_root, json.dumps([{"path": item["source"], "size": item["size"]}])],
                          "HostConfig": {"Binds": [self.host_path + ":/models"], "NetworkMode": "bridge", "Memory": 8 * 2**30}}
                container = None
                try:
                    container = docker_api("POST", "/containers/create?name=" + name, config)["Id"]
                    self._check_download(job_id)
                    docker_api("POST", f"/containers/{container}/start")
                    for _ in range(1440):
                        self._check_download(job_id)
                        state = docker_api("GET", f"/containers/{container}/json")["State"]
                        if not state.get("Running"):
                            if state.get("ExitCode") != 0:
                                raw = docker_api("GET", f"/containers/{container}/logs?stdout=1&stderr=1&tail=15")
                                raise RuntimeError("Download failed: " + docker_stream_text(raw)[-400:])
                            break
                        try:
                            received = os.path.getsize(stage)
                        except FileNotFoundError:
                            received = 0
                        self._job(job_id, stage=f"Downloading {number}/{len(files)} · {received/item['size']:.1%} "
                                  f"({received/1e6:.1f} of {item['size']/1e6:.1f} MB) · {os.path.basename(destination)}")
                        time.sleep(5)
                    else:
                        raise TimeoutError("Download exceeded two hours")
                finally:
                    if container:
                        try:
                            docker_api("DELETE", f"/containers/{container}?force=1")
                        except RuntimeError:
                            pass
                self._job(job_id, stage=f"verifying {number}/{len(files)}: {os.path.basename(destination)}")
                self._check_download(job_id)
                try:
                    self._verify(stage, item)
                except ValueError:
                    self._retry_transfer(job_id, stage, item, source_url)
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                destination = self._destination(item)
                if os.path.exists(destination):
                    self._verify(destination, item)
                else:
                    self._check_download(job_id)
                    os.replace(stage, destination)
                    created.append(destination)
                    if number == 1:
                        with self.connect() as db:
                            candidate_id = db.execute("SELECT candidate_id FROM media_jobs WHERE id=?", (job_id,)).fetchone()[0]
                            owned_id = candidate_id
                            candidate = MEDIA_BY_ID.get(candidate_id) or self.searched_candidate(candidate_id)
                            if (candidate or {}).get("adapter"):
                                db.execute("INSERT OR REPLACE INTO adapter_info VALUES(?,?)",
                                           (candidate_id, json.dumps(candidate["adapter"])))
                            db.execute("INSERT OR REPLACE INTO media_owned VALUES(?,?,?,?,?,?,?,?)",
                                       (candidate_id, (candidate or {}).get("role", (candidate or {}).get("kind", "")).lower(),
                                        (candidate or {}).get("name", os.path.basename(item["destination"])),
                                        item["repo"], item["destination"], item["sha256"], item["size"], utc_now()))
            self._check_download(job_id, final=True)
            self._job(job_id, status="completed", stage="installed; select its workflow in ComfyUI", ended_at=utc_now())
        except DownloadCancelled:
            for destination in created:
                os.unlink(destination)
            if owned_id:
                with self.connect() as db:
                    db.execute("DELETE FROM media_owned WHERE candidate_id=?", (owned_id,))
            self._job(job_id, status="cancelled", stage="cancelled; partial download removed", ended_at=utc_now())
        except Exception as exc:
            try:
                self._check_download(job_id)
            except DownloadCancelled:
                for destination in created:
                    os.unlink(destination)
                if owned_id:
                    with self.connect() as db:
                        db.execute("DELETE FROM media_owned WHERE candidate_id=?", (owned_id,))
                self._job(job_id, status="cancelled", stage="cancelled; partial download removed", ended_at=utc_now())
            else:
                self._job(job_id, status="failed", stage="failed", ended_at=utc_now(), error=f"{type(exc).__name__}: {str(exc)[:300]}")
        finally:
            for stage in stages:
                try:
                    os.unlink(stage)
                except FileNotFoundError:
                    pass
            shutil.rmtree(os.path.join(self.path, ".media_downloads", job_id), ignore_errors=True)
            with self.lock:
                self.reserved_bytes = max(0, self.reserved_bytes - reserve)
                if self.pending_installs:
                    args = self.pending_installs.pop(0)
                    threading.Thread(target=self._install, args=args, daemon=True).start()
                else:
                    self.busy = False
