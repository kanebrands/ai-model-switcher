"""Bounded document, audio, and ComfyUI work for the persistent job service."""
import io
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile


MAX_PDF_PAGES = 20
TIMEOUT = 180
PIPER_VOICES = {"en_US-lessac-medium", "en_US-joe-medium"}
PIPER_DOWNLOAD_LOCK = threading.Lock()


def run(command, timeout=TIMEOUT):
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, env={**os.environ, "OMP_THREAD_LIMIT": "4"})
    return result.stdout


def pdf(job, payload):
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "document.pdf"
        source.write_bytes(payload)
        pages = int(run(["pdfinfo", str(source)]).decode(errors="replace").split("Pages:", 1)[1].splitlines()[0].strip())
        if pages > MAX_PDF_PAGES:
            raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit")
        text = run(["pdftotext", "-layout", "-f", "1", "-l", str(pages), str(source), "-"]).decode(errors="replace")
        ocr_used = False
        if not text.strip() and job["request"].get("ocr", True):
            prefix = Path(directory) / "page"
            run(["pdftoppm", "-f", "1", "-l", str(pages), "-r", "150", "-png", str(source), str(prefix)], timeout=300)
            text = "\n\n".join(run(["tesseract", str(page), "stdout"], timeout=60).decode(errors="replace")
                               for page in sorted(Path(directory).glob("page-*.png")))
            ocr_used = True
        return {"text": text, "pages": pages, "ocr_used": ocr_used}


def ocr(job, payload):
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "image"
        source.write_bytes(payload)
        language = job["request"].get("language", "eng")
        if not isinstance(language, str) or not language.replace("+", "").isalpha() or len(language) > 24:
            raise ValueError("Invalid OCR language")
        text = run(["tesseract", str(source), "stdout", "-l", language]).decode(errors="replace")
        return {"text": text, "language": language}


def transcription(job, payload):
    from faster_whisper import WhisperModel
    model_name = job["request"].get("model", "")
    if model_name not in {"tiny", "base", "small"}:
        raise ValueError("Choose a supported Whisper size: tiny, base, or small")
    cache = Path(os.environ.get("ASR_MODEL_DIR", "/app/data/asr-models"))
    cache.mkdir(parents=True, exist_ok=True)
    # The user explicitly selects the ASR size in the job or active profile.
    model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4,
                         download_root=str(cache))
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "audio"
        source.write_bytes(payload)
        segments, info = model.transcribe(str(source), beam_size=1)
        text = " ".join(segment.text.strip() for segment in segments)
        return {"text": text, "language": info.language, "duration": info.duration}


def install_audio_model(job):
    """Download only worker-supported models into the same cache used at inference."""
    role = job["request"].get("role")
    model = job["request"].get("model")
    if role == "transcription" and model in {"tiny", "base", "small"}:
        from faster_whisper.utils import download_model
        cache = Path(os.environ.get("ASR_MODEL_DIR", "/app/data/asr-models"))
        cache.mkdir(parents=True, exist_ok=True)
        download_model(model, cache_dir=str(cache))
        return {"role": role, "model": model, "installed": True}
    if role == "speech" and model in PIPER_VOICES:
        cache = Path(os.environ.get("PIPER_VOICE_DIR", "/app/data/multimodal/piper-voices"))
        cache.mkdir(parents=True, exist_ok=True)
        with PIPER_DOWNLOAD_LOCK:
            run([sys.executable, "-m", "piper.download_voices", model,
                 "--data-dir", str(cache)], timeout=300)
        return {"role": role, "model": model, "installed": True}
    raise ValueError("Unsupported audio model")


def speech(job):
    text = job["request"].get("input", "")
    voice = job["request"].get("voice", "en")
    model = job["request"].get("model", "espeak-ng")
    if not isinstance(text, str) or not 1 <= len(text) <= 4000:
        raise ValueError("Speech input must have 1–4000 characters")
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "speech.wav"
        if model == "espeak-ng":
            if not isinstance(voice, str) or not voice.replace("-", "").isalpha() or len(voice) > 24:
                raise ValueError("Invalid speech voice")
            run(["espeak-ng", "-v", voice, "-w", str(output), text], timeout=60)
        elif model in PIPER_VOICES:
            cache = Path(os.environ.get("PIPER_VOICE_DIR", "/app/data/multimodal/piper-voices"))
            cache.mkdir(parents=True, exist_ok=True)
            voice_file = cache / (model + ".onnx")
            with PIPER_DOWNLOAD_LOCK:
                if not voice_file.is_file() or not (cache / (model + ".onnx.json")).is_file():
                    run([sys.executable, "-m", "piper.download_voices", model,
                         "--data-dir", str(cache)], timeout=300)
            run([sys.executable, "-m", "piper", "--model", str(voice_file),
                 "--output-file", str(output), "--", text], timeout=120)
            voice = model
        else:
            raise ValueError("Select a supported speech generation model")
        return {"model": model, "voice": voice, "format": "wav"}, output.read_bytes(), "audio/wav"


def comfy_request(path, body=None, timeout=30):
    base = os.environ.get("COMFY_INTERNAL_URL", "http://comfyui:8188")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


class JobCancelled(Exception):
    """A worker noticed a cancellation request at a safe checkpoint."""


def check_cancelled(job):
    callback = job.get("_cancel_check")
    if callback and callback():
        raise JobCancelled("Task cancelled")


def sdxl_workflow(prompt, checkpoint, width, height, steps):
    return {
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
        "8": {"class_type": "KSampler", "inputs": {"seed": int(time.time_ns() % (2**53)),
                 "steps": steps, "cfg": 7, "sampler_name": "euler", "scheduler": "normal",
                 "denoise": 1, "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0]}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["4", 2]}},
        "10": {"class_type": "SaveImage", "inputs": {"filename_prefix": "ai-switcher", "images": ["9", 0]}},
    }


def sdxl_reference_workflow(prompt, checkpoint, image_data, width, height, steps, strength):
    graph = sdxl_workflow(prompt, checkpoint, width, height, steps)
    graph["5"] = {"class_type": "AISwitcherReferenceImage",
                  "inputs": {"image_base64": base64.b64encode(image_data).decode("ascii")}}
    graph["11"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["5", 0], "vae": ["4", 2]}}
    graph["8"]["inputs"]["latent_image"] = ["11", 0]
    graph["8"]["inputs"]["denoise"] = strength
    return graph


def reference_images(payload):
    if not payload:
        return []
    from PIL import Image, ImageOps
    images = []
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        if not 1 <= len(names) <= 3 or names != [f"reference-{index}.bin" for index in range(1, len(names) + 1)]:
            raise ValueError("Reference archive must contain 1–3 images")
        for name in names:
            if archive.getinfo(name).file_size > 8 * 1024 * 1024:
                raise ValueError("Each reference image must be at most 8 MiB")
            with Image.open(io.BytesIO(archive.read(name))) as opened:
                if opened.format not in ("JPEG", "PNG", "WEBP") or opened.width * opened.height > 20_000_000 or min(opened.size) < 256:
                    raise ValueError("References must be JPEG, PNG, or WebP, 256 px or larger and at most 20 megapixels")
                images.append(ImageOps.exif_transpose(opened).convert("RGB"))
    return images


def _prepare_reference(image, width=None, height=None):
    from PIL import ImageOps
    if width is None and height is None:
        scale = min(1, 1024 / max(image.size))
        width = max(256, round(image.width * scale / 8) * 8)
        height = max(256, round(image.height * scale / 8) * 8)
    image = ImageOps.fit(image, (width, height))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue(), width, height


def image(job, payload, update):
    request = job["request"]
    prompt = request.get("prompt", "")
    checkpoint = request.get("checkpoint", "")
    width, height, steps = (request.get(key) for key in ("width", "height", "steps"))
    strength = request.get("reference_strength", 0.55)
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= 4000:
        raise ValueError("Image prompt must have 1–4000 characters")
    if not isinstance(checkpoint, str) or Path(checkpoint).name != checkpoint or not checkpoint.endswith(".safetensors"):
        raise ValueError("Select an installed checkpoint")
    if not (isinstance(steps, int) and not isinstance(steps, bool) and 1 <= steps <= 60):
        raise ValueError("Choose 1–60 sampling steps")
    if not (width is None and height is None or
            type(width) is int and type(height) is int and 256 <= width <= 1536 and
            256 <= height <= 1536 and width % 8 == height % 8 == 0):
        raise ValueError("Choose width/height 256–1536 in multiples of 8 and steps 1–60")
    if strength not in (0.35, 0.55, 0.75):
        raise ValueError("Choose a reference strength of 0.35, 0.55, or 0.75")
    installed = Path(os.environ.get("COMFY_MODEL_DIR", "/app/media_models")) / "checkpoints" / checkpoint
    if not installed.is_file():
        raise ValueError("Checkpoint is not installed in ComfyUI")
    references = reference_images(payload)
    private = bool(request.get("_private"))
    outputs = []
    for index, reference in enumerate(references or [None], 1):
        if reference is None:
            output_width, output_height = width or 1024, height or 1024
            workflow = sdxl_workflow(prompt, checkpoint, output_width, output_height, steps)
        else:
            prepared, output_width, output_height = _prepare_reference(reference, width, height)
            workflow = sdxl_reference_workflow(prompt, checkpoint, prepared, output_width,
                                               output_height, steps, strength)
        if private:
            workflow["10"] = {"class_type": "AISwitcherPrivateImageResult", "inputs": {"images": ["9", 0]}}
        update(job["id"], stage=f"rendering image {index} of {len(references) or 1}")
        result, data, mime = render_workflow(job, workflow, update,
                                             private_key="private_images" if private else None)
        outputs.append(data)
    if len(outputs) == 1:
        return {**result, "checkpoint": checkpoint, "reference_count": len(references),
                "output_count": 1}, outputs[0], "image/png"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for index, data in enumerate(outputs, 1):
            bundle.writestr(f"generated-{index:02}.png", data)
    return {"checkpoint": checkpoint, "reference_count": len(references),
            "output_count": len(outputs)}, archive.getvalue(), "application/zip"


def wan21_workflow(prompt, width, height, frames, fps, steps,
                   model_name="wan2.1_t2v_1.3B_fp16.safetensors"):
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": model_name, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "wan_2.1_vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry, static, low quality, distorted", "clip": ["2", 0]}},
        "6": {"class_type": "EmptyHunyuanLatentVideo", "inputs": {"width": width, "height": height, "length": frames, "batch_size": 1}},
        "7": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8}},
        "8": {"class_type": "KSampler", "inputs": {"seed": int(time.time_ns() % (2**53)), "steps": steps,
                "cfg": 6, "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1,
                "model": ["7", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveWEBM", "inputs": {"images": ["9", 0],
                 "filename_prefix": "ai-switcher-video", "codec": "vp9", "fps": fps, "crf": 32}},
    }


H3_ENCODER = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
H3_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"


def h3_workflow(prompt, width, height, frames, steps, model_name):
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    return {
        "1": node("UNETLoader", unet_name=model_name, weight_dtype="default"),
        "2": node("CLIPLoader", clip_name=H3_ENCODER, type="minimax", device="default"),
        "3": node("VAELoader", vae_name=H3_VAE),
        "4": node("MiniMaxH3ImageToVideo", clip=["2", 0], vae=["3", 0], prompt=prompt,
                  width=width, height=height, length=frames),
        "5": node("RandomNoise", noise_seed=time.time_ns() % (2**53)),
        "6": node("KSamplerSelect", sampler_name="res_multistep"),
        "7": node("BasicScheduler", model=["1", 0], scheduler="simple", steps=steps, denoise=1.0),
        "8": node("BasicGuider", model=["1", 0], conditioning=["4", 0]),
        "11": node("SamplerCustomAdvanced", noise=["5", 0], guider=["8", 0], sampler=["6", 0],
                   sigmas=["7", 0], latent_image=["4", 1]),
        "12": node("LTXVSeparateAVLatent", av_latent=["11", 0]),
        "9": node("VAEDecode", samples=["12", 0], vae=["3", 0]),
        "10": node("SaveWEBM", images=["9", 0], filename_prefix="ai-switcher-video",
                   codec="vp9", fps=24, crf=32),
    }


def video(job, update):
    request = job["request"]
    prompt = request.get("prompt")
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= 4000:
        raise ValueError("Video prompt must have 1–4000 characters")
    model_name = request.get("model")
    if model_name == "wan21-1b":
        model_name = "wan2.1_t2v_1.3B_fp16.safetensors"
    if (not isinstance(model_name, str) or Path(model_name).name != model_name or
            not model_name.lower().startswith(("wan2.1_t2v_", "minimax_h3_fl2va")) or not model_name.endswith(".safetensors")):
        raise ValueError("Choose an installed Wan 2.1 or MiniMax H3 video model")
    width, height, frames, fps, steps = (request.get(key) for key in
                                        ("width", "height", "frames", "fps", "steps"))
    h3 = model_name.lower().startswith("minimax_h3_")
    if any(type(value) is not int for value in (width, height, frames, fps, steps)) or not 1 <= steps <= 50:
        raise ValueError("Video parameters must be integers with 1–50 steps")
    if h3:
        if (width, height) not in ((320, 192), (512, 512), (832, 480)) or not 5 <= frames <= 175 or fps != 24:
            raise ValueError("MiniMax H3 supports 320x192, 512x512 or 832x480, 5–175 frames at 24 fps")
        frames += (5 - frames) % 17
        companions = ("text_encoders/" + H3_ENCODER, "vae/" + H3_VAE)
        workflow = h3_workflow(prompt, width, height, frames, steps, model_name)
    else:
        if (width, height) not in ((512, 512), (832, 480)) or frames not in (17, 33, 49, 81) or fps not in (8, 16, 24):
            raise ValueError("Choose 512x512 or 832x480, 17/33/49/81 frames, 8/16/24 fps, and 1–50 steps")
        companions = ("text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", "vae/wan_2.1_vae.safetensors")
        workflow = wan21_workflow(prompt, width, height, frames, fps, steps, model_name)
    model_dir = Path(os.environ.get("COMFY_MODEL_DIR", "/app/media_models"))
    if not all((model_dir / name).is_file() for name in ("diffusion_models/" + model_name, *companions)):
        raise ValueError("Install the complete video bundle in ComfyUI")
    private = bool(request.get("_private"))
    if private:
        workflow["10"] = {"class_type": "AISwitcherPrivateVideoResult",
                          "inputs": {"images": ["9", 0], "fps": fps}}
    result, data, mime = render_workflow(job, workflow, update, output_extension=".webm",
                                         timeout=3600, size_limit=128 * 1024 * 1024,
                                         private_key="private_videos" if private else None)
    return {**result, "model": model_name, "frames": frames, "fps": fps,
            "width": width, "height": height}, data, mime


def apply_loras(graph, request):
    """Chain adapters before sampling and preserve the original VAE and output paths."""
    if not request.get("_profile_loras"):
        return
    video = graph.get("1", {}).get("class_type") == "UNETLoader"
    masked = any(node["class_type"] == "VAEEncodeForInpaint" for node in graph.values())
    role = "video" if video else "inpainting" if masked else "image"
    stack = request.get("_profile_loras", {}).get(role)
    if not stack:
        return
    model, clip = (["1", 0], ["2", 0]) if video else (["4", 0], ["4", 1])
    base = graph[model[0]]["inputs"]["unet_name" if video else "ckpt_name"]
    if stack["base"] != base:
        raise ValueError("The selected LoRA stack requires its profile base model")
    directory = Path(os.environ.get("COMFY_MODEL_DIR", "/app/media_models")) / "loras"
    original = list(graph.values())
    if len(stack["items"]) > 8:
        raise ValueError("Too many LoRA adapters")
    for i, entry in enumerate(stack["items"]):
        name, strength = entry["name"], entry["strength"]
        if (not isinstance(name, str) or Path(name).name != name or not name.endswith(".safetensors")
                or directory.is_symlink() or (directory / name).is_symlink() or not (directory / name).is_file()
                or type(strength) not in (int, float) or not -2 <= strength <= 2):
            raise ValueError("Missing or invalid LoRA. Review the active Task profile.")
        node_id = str(100 + i)
        inputs = {"model": model, "lora_name": name, "strength_model": strength}
        if not video:
            inputs.update(clip=clip, strength_clip=strength)
            clip = [node_id, 1]
        graph[node_id] = {"class_type": "LoraLoaderModelOnly" if video else "LoraLoader", "inputs": inputs}
        model = [node_id, 0]
    for node in original:
        inputs = node["inputs"]
        if inputs.get("model") == (["1", 0] if video else ["4", 0]):
            inputs["model"] = model
        if not video and inputs.get("clip") == ["4", 1]:
            inputs["clip"] = clip


def render_workflow(job, workflow, update, output_node="10", output_extension=None,
                    timeout=900, size_limit=32 * 1024 * 1024, private_key=None):
    check_cancelled(job)
    apply_loras(workflow, job.get("request", {}))
    reply = comfy_request("/prompt", {"prompt": workflow, "client_id": job["id"]})
    ref = reply.get("prompt_id")
    if not ref:
        raise RuntimeError("ComfyUI rejected the workflow")
    update(job["id"], backend_ref=ref, stage="rendering in ComfyUI")
    deadline = time.monotonic() + timeout
    cancelled = False
    try:
        while time.monotonic() < deadline:
            try:
                check_cancelled(job)
            except JobCancelled:
                cancelled = True
                raise
            history = comfy_request("/history/" + ref).get(ref)
            if history:
                if history.get("status", {}).get("status_str") == "error":
                    raise RuntimeError("ComfyUI workflow failed")
                outputs = history.get("outputs", {})
                entries = outputs.get(output_node, {})
                if private_key and entries.get(private_key):
                    data = base64.b64decode(entries[private_key][0], validate=True)
                    if len(data) > size_limit:
                        raise ValueError("Private ComfyUI result exceeds the job size limit")
                    return {"prompt_id": ref}, data, "video/webm" if output_extension == ".webm" else "image/png"
                candidates = [item for value in entries.values() if isinstance(value, list)
                              for item in value if isinstance(item, dict) and "filename" in item]
                matches = [item for item in candidates if
                           output_extension is None or item["filename"].lower().endswith(output_extension)]
                if matches and not private_key:
                    item = matches[0]
                    from urllib.parse import urlencode
                    url = os.environ.get("COMFY_INTERNAL_URL", "http://comfyui:8188") + "/view?" + urlencode({
                        "filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": item.get("type", "output")})
                    with urllib.request.urlopen(url, timeout=60) as response:
                        data = response.read(size_limit + 1)
                        if len(data) > size_limit:
                            raise ValueError("ComfyUI result exceeds the job size limit")
                        mime = "video/webm" if output_extension == ".webm" else response.headers.get_content_type()
                        return {"prompt_id": ref}, data, mime
            time.sleep(3)
        raise TimeoutError("ComfyUI job timed out")
    finally:
        if private_key or cancelled:
            base = os.environ.get("COMFY_INTERNAL_URL", "http://comfyui:8188")
            if cancelled:
                for endpoint, body in (("/queue", {"delete": [ref]}),
                                       ("/interrupt", {"prompt_id": ref})):
                    try:
                        request = urllib.request.Request(base + endpoint, data=json.dumps(body).encode(),
                                                         headers={"Content-Type": "application/json"})
                        with urllib.request.urlopen(request, timeout=10):
                            pass
                    except Exception:
                        pass
            try:
                request = urllib.request.Request(base + "/history", data=json.dumps({"delete": [ref]}).encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=10):
                    pass
            except Exception:
                pass


def prepare_image_edit(job, payload, update):
    from image_edit import prepare
    return prepare(job, payload, update)


def image_edit(job, prepared, update):
    from image_edit import render
    return render(job, prepared, update, render_workflow)
