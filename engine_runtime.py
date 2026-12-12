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
