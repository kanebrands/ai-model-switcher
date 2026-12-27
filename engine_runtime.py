"""Engine compatibility, image selection, and bounded runtime metric parsing."""
import math
import re

STRATA_VERSION = "0.2.28"


def strata_family(repo, filename, model_format):
    """Only offer families documented by Strata; loading still verifies the pack."""
    if (model_format == "strata-pack" and repo == "strata-engine/Qwen4-35B-A3B-Strata" and
            (re.fullmatch(r"hf-[a-z0-9-]+", filename) or
             re.fullmatch(r"Qwen4-35B-A3B-(?:Compact|Balanced|Ultra)\.strata", filename))):
        return "qwen4-35b-a3b"
    if model_format != "gguf":
        return None
    name = (repo + " " + filename).lower().replace("_", "-")
    if re.search(r"qwen3[.-]?6.*35b.*a3b", name):
        return "qwen36"
    if "qwen3.8-flash-next" in name or "qwen3-8-flash-next" in name:
        return "qwen"
    # The published Strata Inkling GGUF path supports these two builds.  A
    # generic Inkling GGUF (including NVFP4) is not an interchangeable pack.
    if (re.search(r"inkling[.-]?2[.-]?mini", name) and
            ("gsq-rco-iq3-s" in name or "ud-q4-k-xl" in name)):
        return "inkling-2-mini"
    return None


def strata_image(hardware):
    provider = (hardware.get("gpu_provider") or "").lower()
    gpu = (hardware.get("gpu") or "").lower()
    if provider == "nvidia":
        # CUDA 12 also supports newer drivers; it is the safe fallback when the
        # host driver version is unavailable to the controller.
        driver = str(hardware.get("driver_version") or "")
        flavor = "cuda13" if driver and int(driver.split(".")[0]) >= 580 else "cuda12"
    elif provider == "amd":
        flavor = ("rocm-gfx120x" if any(x in gpu for x in ("rx 9", "r9700")) else
                  "rocm-gfx110x" if "rx 7" in gpu else
                  "rocm-gfx1151" if "8060s" in gpu else None)
    elif provider == "intel" and "arc" in gpu:
        flavor = "sycl"
    else:
        flavor = None
    if not flavor:
        raise ValueError("No documented Strata container image matches this GPU; use llama.cpp")
    return f"ghcr.io/niko1221/strata:{STRATA_VERSION}-{flavor}"


def parse_prometheus(raw, engine):
    if engine == "gufo":
        names = {"gufo_slot_generated_tokens_total": "Generated tokens",
                 "gufo_slot_decode_seconds_total": "Decode seconds",
                 "gufo_slot_draft_tokens_total": "Draft tokens",
                 "gufo_slot_draft_accepted_tokens_total": "Accepted draft tokens",
                 "gufo_device_lost_total": "GPU losses"}
        totals = {}
        for line in raw.splitlines():
            fields = line.split()
            if len(fields) < 2:
                continue
            key = fields[0].split("{", 1)[0]
            if key not in names:
                continue
            try:
                value = float(fields[1])
            except ValueError:
                continue
            if math.isfinite(value):
                totals[key] = totals.get(key, 0) + value
        return {k: {"label": names[k], "value": v} for k, v in totals.items()}
    names = ({
        "llamacpp:prompt_tokens_total": "Prompt tokens",
        "llamacpp:tokens_predicted_total": "Generated tokens",
        "llamacpp:prompt_tokens_seconds": "Prompt tokens/s",
        "llamacpp:predicted_tokens_seconds": "Generation tokens/s",
        "llamacpp:requests_processing": "Running requests",
        "llamacpp:requests_deferred": "Queued requests",
        "llamacpp:spec_decode_num_draft_tokens_total": "Draft tokens",
        "llamacpp:spec_decode_num_accepted_tokens_total": "Accepted draft tokens",
    } if engine == "llama_cpp" else {
        "strata:live_tok_s": "Live generation tokens/s",
        "strata:last_hit_rate": "Expert VRAM hit rate",
        "strata:gpu_util": "Engine GPU utilization",
        "strata:ram_used_bytes": "Engine RAM used",
        "vllm:num_requests_running": "Running requests",
        "vllm:kv_cache_usage_perc": "KV cache utilization",
        "vllm:spec_decode_num_draft_tokens_total": "Draft tokens",
        "vllm:spec_decode_num_accepted_tokens_total": "Accepted draft tokens",
    })
    result = {}
    for line in raw.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2 or parts[0] not in names or parts[0] in result:
            continue
        try:
            value = float(parts[1])
        except ValueError:
            continue
        if math.isfinite(value):
            result[parts[0]] = {"label": names[parts[0]], "value": value}
    return result


BASALT_IMAGE = "local-ai/basalt:current"


def basalt_blocker(hw):
    if hw.get("gpu_provider") != "nvidia" or hw.get("compute_cap") != "12.0":
        return "Basalt requires NVIDIA Blackwell compute capability 12.0 on this Docker deployment"
    if hw.get("architecture") not in ("x86_64", "amd64") or not hw.get("avx2"):
        return "The Basalt container requires x86-64 with AVX2"
    major = str(hw.get("driver_version")).split(".")[0]
    if not major.isdecimal() or int(major) < 580:
        return "Basalt requires NVIDIA driver 580 or newer"
    return ""


def drm_name(provider, device):
    if provider == "amd" and device == "0x7550":
        return "AMD Radeon RX 9070 series (gfx1201)"
    if provider == "intel" and device in {"0x56a0", "0x56a1", "0x56a5", "0xe20b", "0xe20c"}:
        return "Intel Arc " + device
    return ("AMD" if provider == "amd" else "Intel") + " GPU (Vulkan)"


GUFO_IMAGE = "ghcr.io/gufo-org/toolboxes/gufo-runtime:0.45.0"
# Official text targets. Only the first shard is passed to Gufo.
GUFO_MODELS = {
    "unsloth/Inkling-2-Mini-GGUF": ("Inkling-2-Mini-UD-Q4_K_XL.gguf",),
    "unsloth/Qwen3.8-27B-GGUF": tuple(f"Qwen3.8-27B-UD-Q{bits}_K_XL.gguf" for bits in (4, 8)),
    "unsloth/Qwen4-35B-A3B-GGUF": tuple(
        f"Qwen4-35B-A3B-UD-Q{bits}_K_XL-00001-of-00002.gguf" for bits in (4, 8)),
    "unsloth/Qwen3.8-Flash-Next-GGUF": ("Qwen3.8-Flash-Next-UD-Q4_K_XL-00001-of-00004.gguf",),
}


def gufo_devices(render_devices, sys_root="/host_sys"):
    """Match KFD GPU nodes to their DRM minors, avoiding CPU and discrete nodes."""
    from pathlib import Path
    nodes = Path(sys_root) / "class/kfd/kfd/topology/nodes"
    found = {}
    for path in sorted(nodes.glob("*/properties")):
        try:
            fields = dict(line.split() for line in path.read_text().splitlines() if len(line.split()) == 2)
            target = {"110500": "gfx1150", "110501": "gfx1151"}.get(fields.get("gfx_target_version"))
            device = "/dev/dri/renderD" + fields["drm_render_minor"]
            if target and device in render_devices:
                found[device] = target
        except (OSError, KeyError, UnicodeError):
            continue
    return found


def gufo_blocker(hw):
    if hw.get("architecture") not in ("x86_64", "amd64"):
        return "Gufo requires an x86-64 Linux host"
    if not any(node in hw.get("render_devices", []) and re.fullmatch(r"/dev/dri/renderD[0-9]+", node)
               and target in ("gfx1150", "gfx1151") for node, target in hw.get("gufo_devices", {}).items()):
        return "Gufo requires a Strix or Gorgon Point/Halo GPU with AMD KFD and a matching render device"
    return ""


def gufo_supports(repo, filename, fmt):
    name = re.sub(r"^discovered-[0-9a-f]{16}--", "", filename.rsplit("/", 1)[-1])
    expected = "gguf-sharded" if "-00001-of-" in name else "gguf"
    return fmt == expected and name in GUFO_MODELS.get(repo, ())


def gufo_config(hw, repo, filename, fmt, alias, context, slots, host_dir, network, image=None):
    import os
    if gufo_blocker(hw):
        raise ValueError(gufo_blocker(hw))
    if (not gufo_supports(repo, filename, fmt) or filename.startswith("/") or
            any(part in ("", ".", "..") for part in filename.split("/")) or ":" in filename):
        raise ValueError("Choose a supported Gufo GGUF or complete shard set")
    render = next(node for node, target in hw["gufo_devices"].items()
                  if target in ("gfx1150", "gfx1151") and node in hw["render_devices"]
                  and re.fullmatch(r"/dev/dri/renderD[0-9]+", node))
    # Expose just this file or its shard directory. Gufo ignores bearer keys.
    if fmt == "gguf-sharded" and "/" not in filename:
        raise ValueError("Gufo shards must have a dedicated model directory")
    source = os.path.join(host_dir, filename)
    target = "/weights/" + os.path.basename(filename)
    bind = (os.path.dirname(source) + ":/weights:ro" if fmt == "gguf-sharded"
            else source + ":" + target + ":ro")
    return {"Image": image or GUFO_IMAGE, "User": "0:0",
            "Labels": {"local-ai.engine": "gufo", "local-ai.model-manager": "1",
                       "local-ai.gfx": hw["gufo_devices"][render]},
            "Env": [f"CONTEXT={context}", f"PARALLEL={slots}"],
            "Cmd": ["gufo", "serve", "--host", "0.0.0.0", "--port", "8080", "--no-download",
                    "llm", "--model", target, "--served-model-name", alias, "--context", str(context),
                    "--sessions", str(slots), "--speculative", "off"],
            "HostConfig": {"Binds": [bind], "NetworkMode": network,
                           "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
                           "Devices": [{"PathOnHost": dev, "PathInContainer": dev, "CgroupPermissions": "rw"}
                                       for dev in ("/dev/kfd", render)],
                           "Ulimits": [{"Name": "memlock", "Soft": -1, "Hard": -1}],
                           "RestartPolicy": {"Name": "unless-stopped"}}}
