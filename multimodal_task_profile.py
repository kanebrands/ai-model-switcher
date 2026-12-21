"""Resolve task workers from one active profile, with saved recipe fallback."""
import json
from pathlib import Path


def _read(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _installed(folder, name):
    return (isinstance(name, str) and Path(name).name == name and
            name.endswith(".safetensors") and (folder / name).is_file())


def _choice(folder, names, predicate=lambda name: True):
    for name in names:
        if _installed(folder, name) and predicate(name):
            return name
    return None


def select_task_models(data_root, media_root):
    """Keep text profile active; select installed models for its task workers."""
    data_root, media_root = Path(data_root), Path(media_root)
    active = _read(data_root / "active_profile.json")
    saved = _read(data_root / "profile_library.json").get("saved", {})
    if not isinstance(saved, dict):
        saved = {}
    creative = saved.get("creative") if isinstance(saved.get("creative"), dict) else {}
    video = saved.get("video") if isinstance(saved.get("video"), dict) else {}
    documents = saved.get("documents") if isinstance(saved.get("documents"), dict) else {}
    audio = saved.get("audio") if isinstance(saved.get("audio"), dict) else {}
    checkpoints = media_root / "checkpoints"
    diffusion = media_root / "diffusion_models"
    base = (_choice(checkpoints, (active.get("image_checkpoint"), creative.get("image_checkpoint"))) or
            _choice(checkpoints, sorted(path.name for path in checkpoints.glob("*.safetensors")),
                    lambda name: "inpaint" not in name.lower() and
                    ("xl" in name.lower() or "sdxl" in name.lower())))
    inpaint = (_choice(checkpoints, (active.get("image_edit_checkpoint"), creative.get("image_edit_checkpoint"))) or
               _choice(checkpoints, sorted(path.name for path in checkpoints.glob("*inpaint*.safetensors")),
                       lambda name: "inpaint" in name.lower()))
    complete_video = all((media_root / item).is_file() for item in
                         ("text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", "vae/wan_2.1_vae.safetensors"))
    h3_ready = all((media_root / name).is_file() for name in
                   ("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
                    "vae/minimax_h3_video_vae_int8_convrot.safetensors"))
    def supported(name):
        return ((complete_video and name.lower().startswith("wan2.1_t2v_")) or
                (h3_ready and name.lower().startswith("minimax_h3_fl2va")))
    video_model = _choice(diffusion, (active.get("video_model"), video.get("video_model"),
                          *sorted((p.name for p in diffusion.glob("*.safetensors") if supported(p.name)),
                                  key=lambda n: (not n.startswith("wan"), n))), supported)
    asr_choices = ((active.get("asr_model"), documents.get("asr_model"), audio.get("asr_model"), "tiny")
                   if active.get("asr_models") else
                   (documents.get("asr_model"), audio.get("asr_model"), active.get("asr_model"), "tiny"))
    asr_model = next((name for name in asr_choices if name in ("tiny", "base", "small")), "tiny")
    tts_choices = (active.get("tts_model"), audio.get("tts_model"), "espeak-ng")
    tts_model = next((name for name in tts_choices if name in
                      ("espeak-ng", "en_US-lessac-medium", "en_US-joe-medium")), "espeak-ng")
    stacks = {}
    for role, selected, key, fallback in (("image", base, "image_checkpoint", creative),
                                          ("inpainting", inpaint, "image_edit_checkpoint", creative),
                                          ("video", video_model, "video_model", video)):
        if not selected:
            continue
        source = active if active.get(key) == selected else fallback
        if source.get(key) != selected:
            continue
        enabled = [entry for entry in source.get("loras", {}).get(role, []) if entry.get("enabled")]
        if enabled:
            stacks[role] = {"base": selected, "items": enabled}
    return {"loras": stacks, "image_checkpoint": base, "image_edit_checkpoint": inpaint,
            "video_model": video_model, "asr_model": asr_model, "tts_model": tts_model}
