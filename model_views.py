"""Escaped model recommendation and installation page."""
import html
import json
from urllib.parse import quote

from benchmark_views import shell
from media_catalog import family
from hybrid_memory import memory_plan
from model_catalog import BY_ID, ModelManager, model_display_name, preferred_alias
from engine_runtime import GUFO_IMAGE, gufo_supports, gufo_blocker, BASALT_IMAGE, basalt_blocker, strata_family, strata_image

MODEL_TABS = ("system", "language", "image", "inpainting", "video", "transcription", "speech")
MODEL_TAB_LABELS = ("System", "Language", "Image", "Inpainting", "Video", "Transcription", "Speech")
TAB_STYLE = '''<style>
.model-tab-list{display:flex;flex-wrap:wrap;gap:.45rem;margin:1.3rem 0 1.5rem;border-bottom:1px solid #3b5557;padding-bottom:.7rem}
.model-tab-list button,.recent-tab-list button{background:#14272a;color:#d6e5e1;border:1px solid #3c585b;border-radius:.55rem;min-height:2.4rem;padding:.5rem .8rem}
.model-tab-list button[aria-selected=true],.recent-tab-list button[aria-selected=true]{background:#e9b977;border-color:#f5ce96;color:#172126}
.model-tab-panel{display:none}
.overview-grid #engine,.overview-grid #hardware{grid-column:1/-1;min-width:0}
#engine-progress{margin:1rem 0}
#engine-progress td:nth-child(-n+4){white-space:nowrap}
#engine-progress td:last-child{overflow-wrap:anywhere}
#engine-progress strong{text-transform:capitalize}
html:not([data-model-tab]) #tab-system,html[data-model-tab=system] #tab-system,html[data-model-tab=language] #tab-language,
html[data-model-tab=image] #tab-image,html[data-model-tab=inpainting] #tab-inpainting,
html[data-model-tab=video] #tab-video,html[data-model-tab=transcription] #tab-transcription,
html[data-model-tab=speech] #tab-speech{display:block}
.model-tab-panel>h2:first-child{margin-top:.2rem}
.recent-tab-list{display:flex;gap:.35rem;flex-wrap:wrap;margin-top:1rem}
.recent-install-table td{overflow-wrap:anywhere}
.strata-updates{border-top:1px solid #3b5557;margin-top:1.2rem;padding-top:.8rem}.strata-updates h3{margin:.25rem 0}
input[type=password]{color:#eff5f2;background:#101d21;border:1px solid #466066;border-radius:.5rem;padding:.62rem .75rem;min-height:2.65rem;max-width:100%}
html[data-recent-tab]:not([data-recent-tab=all]) .recent-install-table tr[data-type]{display:none}
html[data-recent-tab=language] .recent-install-table tr[data-type=language],
html[data-recent-tab=image] .recent-install-table tr[data-type=image],
html[data-recent-tab=inpainting] .recent-install-table tr[data-type=inpainting],
html[data-recent-tab=video] .recent-install-table tr[data-type=video],
html[data-recent-tab=transcription] .recent-install-table tr[data-type=transcription],
html[data-recent-tab=speech] .recent-install-table tr[data-type=speech]{display:table-row}
@media(max-width:740px){.model-tab-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.model-tab-list button{width:100%}}
</style>'''
TAB_SCRIPT = '<script src="/assets/operation_poll.js?v=model-tabs-5" defer></script>'


def esc(value):
    return html.escape(str(value if value is not None else "—"), quote=True)


def hugging_face_source(repo):
    if not repo:
        return ""
    url = "https://huggingface.co/" + quote(str(repo), safe="/")
    return f'<a class="model-source" href="{esc(url)}" target="_blank" rel="noopener noreferrer">Hugging Face source</a>'


def compatible_engines(item, hardware=None, engine_images=()):
    """Show compatible runtimes and whether their image is already present."""
    fmt = item.get("format", "gguf")
    if fmt == "basalt":
        return basalt_blocker(hardware or {}) or ("Basalt (installed)" if BASALT_IMAGE in engine_images else "Build Basalt on the System tab")
    if fmt == "strata-pack":
        if (hardware or {}).get("gpu_provider") == "intel":
            return "Strata native Qwen4 tiers unavailable on Intel Arc"
        if not selectable_engines(item, hardware):
            return "Strata unavailable on this hardware"
        names = ("Strata",)
    elif fmt == "safetensors":
        names = ("vLLM",)
    elif fmt.startswith("gguf"):
        names = ("llama.cpp",)
        if "gufo" in selectable_engines(item, hardware):
            names += ("Gufo",)
        filename = item.get("filename") or item.get("file") or ""
        if fmt == "gguf" and strata_family(item.get("repo", ""), filename, fmt):
            try:
                strata_image(hardware or {})
            except ValueError:
                pass
            else:
                names += ("Strata",)
    else:
        return "Engine compatibility unknown"
    runtime = item.get("runtime", "gpu")
    expected = {"Gufo": GUFO_IMAGE, "llama.cpp": ModelManager.runtime_image("gguf", runtime),
                "vLLM": ModelManager.runtime_image("safetensors", runtime)}
    def present(name):
        return ("strata-selected" in engine_images if name == "Strata" else
                expected[name] in engine_images)
    return " · ".join(name + (" (installed)" if present(name) else " (downloads on use)") for name in names)


def installed_model_identity(item, hardware=None, engine_images=()):
    return (f'<strong>{esc(model_display_name(item))}</strong>'
            f'<small class="note model-meta">API ID: {esc(item["alias"])}</small>'
            f'<small class="note model-meta">Repository: {esc(item["repo"])}</small>'
            f'<small class="note model-meta">Compatible engines: {esc(compatible_engines(item, hardware, engine_images))}</small>'
            f'{hugging_face_source(item.get("repo"))}')


def selectable_engines(item, hardware=None):
    """Engines actually selectable for this installed model and host."""
    model_format = item.get("format", "gguf")
    if model_format == "basalt":
        return () if basalt_blocker(hardware or {}) or not (item.get("filename") or item.get("file", "")).endswith(".basalt") else ("basalt",)
    if model_format == "strata-pack":
        if (hardware or {}).get("gpu_provider") == "intel":
            return ()
        try:
            strata_image(hardware or {})
        except ValueError:
            return ()
        return ("strata",)
    if model_format == "safetensors":
        return ("vllm",)
    if not model_format.startswith("gguf"):
        return ()
    choices = ["llama_cpp"]
    if not gufo_blocker(hardware or {}) and gufo_supports(item.get("repo", ""), item.get("filename") or item.get("file", ""), model_format):
        choices.append("gufo")
    if model_format == "gguf" and strata_family(item.get("repo", ""), item.get("filename", ""), "gguf"):
        try:
            strata_image(hardware or {})
        except ValueError:
            pass
        else:
            choices.append("strata")
    return tuple(choices)


def activate_form(item, csrf, hardware=None):
    mode = "hf-" + item["candidate_id"]
    engine = item.get("engine") or ("vllm" if item.get("format") == "safetensors" else "llama_cpp")
    if not selectable_engines(item, hardware):
        return '<span class="note">Unavailable on this hardware</span>'
    choices = "".join(f'<option value="{name}"{" selected" if engine == name else ""}>{"llama.cpp" if name == "llama_cpp" else name.title()}</option>'
                      for name in selectable_engines(item, hardware) if name != "vllm")
    selector = (f'<label>Engine <select name="engine">{choices}</select></label>' if choices else
                f'<span class="note">Engine: {esc(engine)}</span>')
    return (f'<form class="model-primary-action" method="post" action="/switch">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            f'<input type="hidden" name="mode" value="{esc(mode)}">'
            f'{selector}<button type="submit">Activate</button></form>')


def uninstall_form(item, csrf, active_models=()):
    active = item["candidate_id"] in active_models
    if active:
        return '<p class="note model-action-note">Switch workloads before uninstalling.</p>'
    return (f'<details class="model-action-panel danger"><summary>Uninstall model</summary>'
            f'<form method="post" action="/models/uninstall">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            f'<input type="hidden" name="candidate" value="{esc(item["candidate_id"])}">'
            f'<input type="hidden" name="confirm" value="{esc(item["alias"])}">'
            '<label class="model-delete-check"><input type="checkbox" name="delete_ack" value="1" required> '
            'Delete this model and its downloaded files</label>'
            '<button type="submit">Delete model and files</button></form></details>')


def rename_form(item, csrf, installed, active_models=()):
    if item["candidate_id"] in active_models:
        return ""
    suggested = preferred_alias({"id": item["candidate_id"], "repo": item["repo"],
                                 "file": (item.get("filename") or "").split("--")[-1]},
                                {other["alias"] for other in installed if other["candidate_id"] != item["candidate_id"]})
    return (f'<details class="model-action-panel"><summary>Change API ID</summary>'
            f'<form method="post" action="/models/rename">'
            f'<input type="hidden" name="token" value="{esc(csrf)}">'
            f'<input type="hidden" name="candidate" value="{esc(item["candidate_id"])}">'
            f'<label>New API ID <input type="text" name="alias" required maxlength="64" value="{esc(suggested)}"></label>'
            '<button type="submit">Save API ID</button></form></details>')


ACTIVE_INSTALL = {"queued", "running", "cancel_requested", "finalizing"}


def download_status(jobs, candidate, state):
    job = next((j for j in jobs if j["candidate_id"] == candidate), None)
    if not job or state == "Installed":
        return esc(state)
    if job["status"] in ACTIVE_INSTALL:
        return (f'<span role="status" data-download="{esc(job.get("id"))}">'
                f'{esc(job["status"])} · {esc(job.get("stage", ""))}</span>')
    if job["status"] in ("failed", "interrupted", "cancelled"):
        return f'{esc(state)}<small class="note model-meta">Last attempt {esc(job["status"])} · {esc(job.get("error") or job.get("stage"))}</small>'
    return esc(state)


def specific_search_section(search, installed, jobs, csrf, engine=None, hardware=None, hybrid_enabled=True,
                            active_models=(), engine_images=(), search_page=1):
    search = search or {"status": "not searched", "items": [], "query": "", "engine": "any", "error": None}
    installing = {job["candidate_id"]: job["status"] for job in jobs if job["status"] in ACTIVE_INSTALL}
    installed_files = {(item["repo"], item["sha256"]) for item in installed}
    installed_ids = {item["candidate_id"] for item in installed}
    engine_build = (engine or {}).get("local_build") or 0
    page_size = 25
    total = len(search["items"])
    pages = max(1, (total + page_size - 1) // page_size)
    search_page = max(1, min(search_page, pages))
    rows = []
    for item in search["items"][(search_page - 1) * page_size:search_page * page_size]:
        installed_here = item["id"] in installed_ids or (item["repo"], item["sha256"]) in installed_files
        gufo_install = item.get("preferred_engine") == "gufo"
        needs_engine = (not gufo_install and item.get("runtime") == "gpu" and item.get("format", "gguf").startswith("gguf") and
                        item.get("min_engine_build", 0) > engine_build)
        busy = item["id"] in installing
        fit = bool(item.get("fits"))
        disk_fits = item.get("disk_fits", True)
        state = ("Installed" if installed_here else "Queued" if installing.get(item["id"]) == "queued" else "Installing" if busy else
                 "Insufficient disk" if not disk_fits else "Engine update needed" if needs_engine else
                 "Likely fits with RAM assistance" if fit and item.get("hybrid_used") else
                 "Likely fits" if fit else "Memory estimate exceeded")
        disabled = " disabled" if installed_here or busy or needs_engine or not disk_fits else ""
        override = ('' if fit else
                    '<label class="note"><input type="checkbox" name="override_fit" value="1" required> '
                    'Try anyway; loading may fail or use swap and run slowly</label><br>')
        if gufo_install and "gufo" not in selectable_engines(item, hardware):
            disabled, override = " disabled", ""
            state = gufo_blocker(hardware or {}) or "Gufo compatibility changed. Search again."
        if item.get("format") == "basalt":
            reason = basalt_blocker(hardware or {}) or ("Build Basalt on System first" if BASALT_IMAGE not in engine_images else
                     "GPU placement required" if item.get("runtime") != "gpu" else "")
            if reason:
                disabled, override, state = " disabled", "", reason
        action = (f'<form method="post" action="/models/discovered/install">'
                  f'<input type="hidden" name="token" value="{esc(csrf)}">'
                  f'<input type="hidden" name="candidate" value="{esc(item["id"])}">'
                  f'{override}<button type="submit"{disabled}>{"Install" if not installed_here else "Installed"}</button></form>')
        variant = (item.get("format") or "gguf").upper()
        if item.get("quantization"):
            variant += " / " + item["quantization"].upper()
        file_label = item["file"] + (f' ({len(item["files"])} files)' if len(item.get("files", [])) > 1 else "")
        runtime_label = ("Gufo · shared RAM" if gufo_install else
                         "Basalt GPU" if item.get("format") == "basalt" else "Strata GPU" if item.get("format") == "strata-pack" else
                         item.get("runtime", "gpu").upper())
        if item.get("hybrid_used") and not gufo_install:
            runtime_label += f' + RAM (est. {item.get("ram_needed_gib", "?")} GiB)'
        rows.append(f'<tr><td><a href="https://huggingface.co/{esc(item["repo"])}" target="_blank" rel="noopener noreferrer">'
                    f'{esc(item["repo"])}</a><small class="note model-meta">Compatible engines: {esc(compatible_engines(item, hardware, engine_images))}</small></td><td>{esc(variant)}<br>{esc(file_label)}</td><td>{esc(item["size_gb"])} GB</td>'
                    f'<td>{esc(runtime_label)}</td><td>{download_status(jobs, item["id"], state)}</td><td>{action}</td></tr>')
    status = esc(search["status"])
    if search.get("error"):
        status += ': ' + esc(search["error"])
    if search["status"] == "completed" and not rows:
        status += ' — no supported model files found for this engine and search. Gated repositories are not supported.'
    if search["status"] == "completed" and total:
        status += f' · {total} verified variant(s); page {search_page} of {pages}'
    pager = ('<nav aria-label="Search result pages">' + ''.join(
        f'<a href="/models?tab=language&amp;search_page={page}"'
        f'{" aria-current=page" if page == search_page else ""}>{page}</a>'
        for page in range(1, pages + 1)) + '</nav>') if pages > 1 else ''
    search_engine = search.get("engine") or "any"
    engine_options = ''.join(f'<option value="{value}"{" selected" if search_engine == value else ""}>{label}</option>'
                             for value, label in (("any", "Any engine"), ("llama_cpp", "llama.cpp"),
                                                  ("gufo", "Gufo"), ("strata", "Strata"), ("basalt", "Basalt"), ("vllm", "vLLM")))
    installed_rows = []
    for item in installed:
        assistance = "Unified memory" if item.get("engine") == "gufo" else "Managed by Basalt" if item.get("format") == "basalt" else "Enabled" if item.get("hybrid_enabled", 1) else "Disabled"
        if item.get("cpu_offload_gb"):
            assistance += f' · {item["cpu_offload_gb"]} GiB vLLM offload'
        plan = memory_plan(hardware or {}, item["size"], item.get("format", "gguf"), hybrid_enabled)
        differs = (plan["runtime"] != item.get("runtime", "gpu") or
                   plan["hybrid_enabled"] != bool(item.get("hybrid_enabled", 1)) or
                   plan["offload_gb"] != item.get("cpu_offload_gb", 0))
        apply_form = ""
        if differs and item.get("format") != "basalt" and item.get("engine") != "gufo":
            override = ('' if plan["fits"] else
                        '<label class="note"><input type="checkbox" name="override_fit" value="1" required> Try anyway</label> ')
            apply_form = (f'<details class="model-action-panel"><summary>Update memory setting</summary>'
                          f'<form method="post" action="/models/hybrid/apply">'
                          f'<input type="hidden" name="token" value="{esc(csrf)}">'
                          f'<input type="hidden" name="candidate" value="{esc(item["candidate_id"])}">'
                          f'{override}<button type="submit">Apply saved preference</button></form></details>')
        installed_rows.append(f'<tr><td>{installed_model_identity(item, hardware, engine_images)}</td>'
                              f'<td>{"Gufo / AMD" if item.get("engine") == "gufo" else "STRATA / GPU" if item.get("format") == "strata-pack" else esc(item.get("format", "gguf").upper()) + " / " + esc(item.get("runtime", "gpu").upper())}</td>'
                              f'<td>{esc(assistance)}</td>'
                              f'<td><div class="model-actions">{activate_form(item, csrf, hardware)}'
                              f'{apply_form}{rename_form(item, csrf, installed, active_models)}'
                              f'{uninstall_form(item, csrf, active_models)}</div></td></tr>')
    return (f'<section class="card" id="specific-search"><h2>Search Hugging Face models by name or engine</h2>'
            '<p>Search by model name, publisher, exact owner/repository ID, or a Hugging Face repository URL. '
            'Leave the query blank with Gufo, Strata or Basalt to browse supported variants. '
            'On AMD Strix and Gorgon, choose Gufo to install with that engine or refine by publisher, model or quantization. '
            'Any engine prioritizes Gufo matches on those hosts and stages ordinary GGUF downloads with llama.cpp. '
            'The installed row lets you switch compatible files between engines. '
            'Compatibility is an estimate until you activate the model. '
            'A model is downloaded only after you choose Install. The memory estimate reserves space for serving and the host; '
            'you can explicitly try a model that exceeds this estimate. Disk capacity and SHA256 verification still apply. '
            'llama.cpp supports CUDA, Vulkan and CPU. Gufo uses AMD unified memory. Strata also supports native Qwen4 packs. Basalt needs a compatible Blackwell GPU and a version 2 pack. '
            'Safetensors uses vLLM on NVIDIA or CPU; AWQ and GPTQ support depends on the engine and model architecture. '
            'Loading, context, and speed are unverified until the model runs. Try anyway overrides the memory estimate only; '
            'it cannot make an unsupported engine or missing files work. Gated models and projector files are excluded. '
            'Safetensors model code is not executed with trust_remote_code.</p>'
            f'<form method="post" action="/models/search"><input type="hidden" name="token" value="{esc(csrf)}">'
            f'<label for="specific-model">Model or publisher</label> <input id="specific-model" type="text" name="query" '
            f'maxlength="200" value="{esc(search.get("query") or "")}" placeholder="Qwen, unsloth, or owner/model-GGUF"> '
            f'<label for="search-engine">Compatible engine</label> <select id="search-engine" name="engine">{engine_options}</select> '
            '<button type="submit">Search Hugging Face</button></form>'
            f'<p data-search-state="{esc(search["status"])}" role="status">Search: {status}</p>'
            '<div class="scroll"><table><thead><tr><th>Repository</th><th>Variant</th><th>Size</th><th>Runtime</th><th>Fit/status</th><th>Action</th></tr></thead>'
            f'<tbody>{"".join(rows) if rows else "<tr><td colspan=6>No model files to show.</td></tr>"}</tbody></table></div>{pager}'
            '<h3>Installed Hugging Face models</h3><p class="note">Use Apply saved preference to update an installed model. '
            'A running model is restarted and checked; failure restores its previous container. '
            'A stopped model is staged with the new setting and checked when activated. '
            'Uninstall removes the selected switcher-managed files and serving container; benchmark history stays available. '
            'Changing an API ID requires switching away first and will require API clients to use the new ID; old benchmark labels remain as recorded. '
            'Switch away from an active model first. Files you added manually and shared ComfyUI assets are not removed.</p>'
            '<div class="scroll"><table class="installed-models-table"><tr><th>Model</th><th>Engine</th><th>Memory setting</th><th>Action</th></tr>'
            f'{"".join(installed_rows) if installed_rows else "<tr><td colspan=4>None yet.</td></tr>"}</table></div></section>')


def base_options(meta, tab, csrf, suggestions, media_jobs, installed_id=None):
    arch = meta.get("family", "")
    result = [f'<strong>LoRA · {esc(arch or "Family unverified")}</strong>']
    matches = meta.get("matches", {})
    for name, reason in matches.items():
        if reason.startswith("Likely"):
            workflow = meta.get("workflows", {}).get(name, "Check Task profiles")
            result.append(f'<small class="model-meta">Installed · {esc(name)} · {esc(reason)} · <strong>{esc(workflow)}</strong></small>')
    if matches and not any(v.startswith("Likely") for v in matches.values()):
        result.append('<small class="model-meta">No likely installed match detected.</small>')
    result.append('<small class="note model-meta">Estimates only. Files outside the profile menus require manual ComfyUI workflows.</small>')
    def search_fields(role):
        return ('<form action="/models/media/search" method="post">'
                f'<input type="hidden" name="token" value="{esc(csrf)}">'
                f'<input type="hidden" name="role" value="{role}">')
    for repo in meta.get("bases", []):
        result.append(search_fields(tab) + '<input type="hidden" name="bases_only" value="1">'
                      f'<input type="hidden" name="query" value="{esc(repo)}">'
                      f'<small class="model-meta">Publisher reference · {esc(repo)} · {hugging_face_source(repo)}</small>'
                      '<button type="submit">Find base files</button></form>')
    for model in suggestions:
        if not arch or model["kind"].lower() != tab or model.get("conflict"):
            continue
        base_family = family(model["files"][0][2] + " " + model["files"][0][0])
        if (arch != base_family and not (arch == "Wan 2.1" and base_family.startswith("Wan 2.1 "))) or model.get("installed"):
            continue
        ident = model["id"]
        busy = any(j["candidate_id"] == ident and j["status"] in ACTIVE_INSTALL for j in media_jobs)
        result.append(f'<form action="/models/media/install" method="post">'
                      f'<input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<input type="hidden" name="role" value="{tab}">'
                      f'<input type="hidden" name="candidate" value="{esc(ident)}">'
                      f'<small class="model-meta">Family match · {esc(model["name"])} · {esc(model["download_gb"])} GB</small>'
                      f'<span>{download_status(media_jobs, ident, "")}</span>'
                      f'<button type="submit"{" disabled" if busy else ""}>Download and install base</button></form>')
    if installed_id:
        result.append(search_fields(tab) + f'<button name="refresh_adapter" value="{esc(installed_id)}">'
                      'Refresh base metadata</button></form>')
    return "".join(result)


def engine_progress(engine, strata, vllm, basalt, batch=None):
    rows = []
    for name, info in (("llama.cpp", engine), ("Strata", strata), ("vLLM", vllm), ("Basalt", basalt)):
        job = info.get("job") or {}
        running = info.get("busy") or info.get("checking")
        started = info.get("started_at") or job.get("started_at")
        stage = info.get("message") or job.get("stage", "")
        state = job.get("status", "Idle")
        if info.get("checking") and not info.get("busy"):
            state, stage, started = "Checking", "Contacting registry", None
        elif running:
            state = "Running"
        elif job.get("error"):
            stage = job["error"]
        def stamp(t):
            return esc(t[:19].replace("T", " ")) if t else "—"
        rows.append(f'<tr><th>{name}</th><td>{stamp(info.get("checked_at"))}</td>'
                    f'<td>{stamp(info.get("updated_at"))}</td><td>{stamp(started)}</td>'
                    f'<td><strong>{esc(state)}</strong> · {esc(stage)}</td></tr>')
    summary = ""
    if batch and batch["started"]:
        summary = ('<strong>Update All · ' + ('Running' if batch['busy'] else 'Finished') +
                   ' · ' + stamp(batch["started"]) + ' UTC</strong><ul>' +
                   ''.join(f'<li>{esc(name)} · {esc(result)}</li>' for name, result in batch["results"].items()) + '</ul>')
    return ('<div class="scroll" id="engine-progress" role="status">' + summary + '<table><thead><tr><th>Engine</th>'
            '<th>Checked UTC</th><th>Last successful update UTC</th><th>Started UTC</th><th>Activity</th>'
            '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


def index(hardware, suggestions, installed, jobs, csrf, prefer_ablit=True,
          media_suggestions=(), media_jobs=(), comfy_url="", discovery=None, engine=None, search=None,
          hybrid_enabled=True, active_models=(), message="", media_query="", civitai=None,
          civitai_installed=(), civitai_jobs=(), civitai_token_set=False, media_search=None,
          audio_search=None, audio_jobs=(), media_owned=(), strata=None, vllm=None, engine_images=(), search_page=1, basalt=None, adapters=(), batch=None):
    selected_on = " selected" if prefer_ablit else ""
    selected_off = "" if prefer_ablit else " selected"
    hardware_line = (f'<h2>Detected hardware</h2><p>GPU: <strong>{esc(hardware["gpu"] or "unavailable")}</strong> · '
                     f'VRAM: {esc(hardware["vram_mib"])} MiB · RAM: {esc(hardware["ram_gib"])} GiB · '
                     f'CPU: {esc(hardware.get("cpu_model"))} · Threads: {esc(hardware.get("cpu_threads"))} · '
                     f'Model storage free: {esc(hardware["disk_free_gib"])} GiB</p>'
                     f'<p class="note">Last scan UTC: {esc(hardware.get("checked_at"))} · '
                     f'Last hardware change UTC: {esc(hardware.get("changed_at"))}. '
                     'The switcher scans about once a minute while this page is used. '
                     'A GPU or memory change refreshes the Hugging Face discoveries and recalculates suitability. '
                     'RAM can hold model weights that do not fit in VRAM, but this does not increase physical VRAM or guarantee speed.</p>'
                     f'<form method="post" action="/models/hardware/rescan"><input type="hidden" name="token" value="{esc(csrf)}">'
                     '<button type="submit">Rescan hardware and suggestions</button></form>')
    search_section = specific_search_section(search, installed, jobs, csrf, engine, hardware, hybrid_enabled,
                                             active_models, engine_images, search_page)
    hybrid_box = (f'<section class="card" id="hybrid-memory"><h2>GPU + system RAM</h2>'
                  f'<p>New model installs: <strong>{"Enabled" if hybrid_enabled else "Disabled"}</strong> (default: enabled).</p>'
                  '<p>When a model exceeds GPU memory, llama.cpp can keep some GGUF layers in system RAM. '
                  'For NVIDIA Safetensors, vLLM receives an estimated CPU weight offload budget. '
                  'This can make larger models load, but each request may move weights across the GPU connection and run much slower. '
                  'The switcher reserves RAM for Ubuntu and GPU memory for serving; actual fit and speed are verified only when you activate and test a model. '
                  'For discrete GPUs, disabling assistance selects CPU inference if the model exceeds the GPU budget. Gufo uses unified memory and Basalt manages its own placement. '
                  'This preference affects new installs. Apply it to an installed model using the control in that model’s row below.</p>'
                  f'<form method="post" action="/models/hybrid"><input type="hidden" name="token" value="{esc(csrf)}">'
                  f'<label><input type="checkbox" name="enabled" value="1"{" checked" if hybrid_enabled else ""}> '
                  'Allow GPU + system RAM for models</label> <button type="submit">Save memory preference</button></form>'
                  + (f'<p role="status">Latest model operation: {esc(jobs[0]["status"])} · {esc(jobs[0]["stage"])}'
                     f' · {esc(jobs[0].get("error"))}</p>' if jobs else '') + '</section>')
    cpu_note = ('<p class="note">No GPU VRAM was detected. CPU text models remain searchable; media bundles require '
                'a compatible ComfyUI GPU service and appear only when their fit checks pass.</p>'
                if not hardware.get("vram_mib") else '')
    discovery = discovery or {"status": "not checked", "items": [], "query": "", "error": None}
    engine = engine or {"checked_at": None, "checking": False, "update_available": None,
                        "local_build": None, "error": None, "job": None, "busy": False}
    engine_status = ("Checking GHCR for an update…" if engine.get("checking") else
                     "Update available" if engine.get("update_available") else
                     "Current image matches GHCR" if engine.get("update_available") is False else
                     "Not checked yet")
    if engine.get("error"):
        engine_status = "Update check failed: " + str(engine["error"])
    engine_job = engine.get("job") or {}
    engine_action = ""
    if engine.get("update_available") and not engine.get("busy"):
        engine_action = (f'<form method="post" action="/models/engine/update"><input type="hidden" name="token" value="{esc(csrf)}">'
                         '<button type="submit">Download and apply llama.cpp update</button></form>')
    engine_box = (f'<h2>llama.cpp engine updates</h2><p>CUDA 13 image: <strong>{esc(engine_status)}</strong> · '
                  f'Installed build: {esc(engine.get("local_build"))} · Last checked UTC: {esc(engine.get("checked_at"))}</p>'
                  '<p class="note">The check runs automatically when this page opens and every six hours thereafter. Applying an update pulls the current image, '
                  'recreates the built-in llama.cpp containers, and may briefly interrupt the active model. '
                  'The previous image is restored if the active model does not become ready. '
                  'Models installed from discoveries use the updated engine when next activated after switching away. '
                  'This check is for llama.cpp CUDA 13 regardless of which engine is active. '
                  'This button updates only the llama.cpp CUDA 13 image.</p>'
                  f'<form method="post" action="/models/engine/check"><input type="hidden" name="token" value="{esc(csrf)}">'
                  '<button type="submit">Check engine updates now</button></form>' + engine_action
                  + (f'<p>Latest update job: <strong>{esc(engine_job.get("status"))}</strong> · {esc(engine_job.get("stage"))}'
                     f' · {esc(engine_job.get("error"))}</p>' if engine_job else ''))
    strata = strata or {"checking": False, "busy": False, "update_available": None,
                        "error": None, "installed_models": 0, "job": None}
    strata_status = ("Checking the GPU-matched Strata image…" if strata.get("checking") else
                     "Update available" if strata.get("update_available") else
                     "Current" if strata.get("update_available") is False else
                     "Not checked")
    if strata.get("error"):
        strata_status = "Update check unavailable: " + str(strata["error"])
    strata_job = strata.get("job") or {}
    strata_action = (f'<form method="post" action="/models/strata/update"><input type="hidden" name="token" value="{esc(csrf)}">'
                     f'<button type="submit">{"Update Strata" if strata.get("installed_models") else "Download latest Strata image"}</button></form>'
                     if strata.get("update_available") and
                        not strata.get("busy") and not strata.get("checking") else '')
    engine_box += (f'<div class="strata-updates"><h3>Strata updates</h3><p><strong>{esc(strata_status)}</strong> · '
                   f'GPU image: {esc(strata.get("flavor"))} · Last checked UTC: {esc(strata.get("checked_at"))}</p>'
                   f'<p class="note">{esc(strata.get("installed_models", 0))} switcher-installed model(s) use Strata. '
                   'The update checks the matching GHCR image for this GPU. Updating downloads that image, '
                   'restarts an active Strata model, verifies readiness, and restores its previous container on failure. '
                   'Model files and Strata preparation data remain on disk. Stopped models use the new image when activated. '
                   'If no model currently uses Strata, the button downloads the image and its load test happens at first activation.</p>'
                   f'<form method="post" action="/models/strata/check"><input type="hidden" name="token" value="{esc(csrf)}">'
                   '<button type="submit">Check Strata updates</button></form>' + strata_action +
                   (f'<p>Latest Strata update: <strong>{esc(strata_job.get("status"))}</strong> · '
                    f'{esc(strata_job.get("stage"))} · {esc(strata_job.get("error"))}</p>' if strata_job else '') + '</div>')
    if not gufo_blocker(hardware):
        status = "Installed" if GUFO_IMAGE in engine_images else "Downloads on first activation"
        engine_box += (f'<div class="strata-updates"><h3>Gufo · AMD Ryzen AI</h3><p>{status} · {esc(GUFO_IMAGE)} · '
                       f'{esc(", ".join(hardware["gufo_devices"].values()))}</p>'
                       '<p>Choose Gufo under Language to install compatible GGUF files. This release pins the Gufo version and provides no separate update button. '
                       'The GPU shares system memory. Allow space for the host and context.</p></div>')
    basalt = basalt or {}
    reason = basalt_blocker(hardware)
    installed_tag = next((ref.split(":", 1)[1] for ref in engine_images if ref.startswith("basalt-version:")), "")
    engine_box += '<div class="strata-updates"><h3>Basalt updates</h3>'
    if reason:
        engine_box += f'<p>{esc(reason)}. Browse native packs on the Language tab.</p>'
    else:
        engine_box += f'<p>Installed version · {esc(installed_tag or "Unavailable")} · {esc(basalt.get("message", ""))}</p>'
        engine_box += '<p>Builds the official release locally. Allow time and disk space for CUDA compilation. Activate the model again after switching away.</p>'
        if not basalt.get("busy"):
            for action, title in (("check", "Check Basalt updates"), ("update", "Update Basalt" if installed_tag else "Build and install Basalt")):
                if action == "update" and (not basalt.get("latest") or installed_tag == basalt["latest"]):
                    continue
                engine_box += (f'<form method="post" action="/models/basalt/{action}">'
                               f'<input type="hidden" name="token" value="{esc(csrf)}"><button>{title}</button></form>')
    engine_box += '</div>'
    vllm = vllm or {"checking": False, "busy": False, "update_available": None,
                    "error": None, "job": None, "variant": None}
    vllm_status = ("Checking Docker Hub…" if vllm.get("checking") else
                   "Update available" if vllm.get("update_available") else
                   "Current" if vllm.get("update_available") is False else "Not checked")
    if vllm.get("error"):
        vllm_status = "Update check unavailable: " + str(vllm["error"])
    vllm_job = vllm.get("job") or {}
    vllm_action = (f'<form method="post" action="/models/vllm/update"><input type="hidden" name="token" value="{esc(csrf)}">'
                   '<button type="submit">Download and apply vLLM update</button></form>'
                   if vllm.get("update_available") and not vllm.get("busy") and not vllm.get("checking") else '')
    engine_box += (f'<div class="strata-updates"><h3>vLLM updates</h3><p><strong>{esc(vllm_status)}</strong> · '
                   f'Image: {esc(vllm.get("image"))} · Platform: {esc(vllm.get("variant"))} · '
                   f'Last checked UTC: {esc(vllm.get("checked_at"))}</p>'
                   '<p class="note">Checks the official Docker Hub image for the detected NVIDIA CUDA or CPU platform. '
                   'Applying an update can briefly interrupt an active installer vLLM model; readiness is checked and the previous image is restored if it fails. '
                   'Switcher-installed Safetensors models use the updated image when next activated. '
                   'An active switcher-installed model continues on its current image until you switch away and back. '
                   'Other engines retain their current images.</p>'
                   f'<form method="post" action="/models/vllm/check"><input type="hidden" name="token" value="{esc(csrf)}">'
                   '<button type="submit">Check vLLM updates</button></form>' + vllm_action +
                   (f'<p>Latest vLLM update: <strong>{esc(vllm_job.get("status"))}</strong> · '
                    f'{esc(vllm_job.get("stage"))} · {esc(vllm_job.get("error"))}</p>' if vllm_job else '') + '</div>')
    rows = []
    installing = {job["candidate_id"]: job["status"] for job in jobs if job["status"] in ACTIVE_INSTALL}
    for number, item in enumerate(suggestions, 1):
        source = "https://huggingface.co/" + item["repo"]
        estimate = item["estimated_tps"] + " tokens/s" if item["estimated_tps"] else "No comparable run"
        state = "Installed" if item["installed"] else "Queued" if installing.get(item["id"]) == "queued" else "Installing" if item["id"] in installing else "Available"
        context = f'{item["context_tokens"]:,} tokens' if item.get("context_tokens") else "Unknown"
        context += " (configured)" if item["installed"] else " (target)"
        download = f'{item["size_gb"]} GB'
        if item.get("hybrid_used"):
            download += f'<br>GPU + RAM; about {esc(item.get("ram_needed_gib"))} GiB RAM'
        disabled = " disabled" if state != "Available" else ""
        button_text = state if disabled else "Download and install"
        form = (f'<form method="post" action="/models/install"><input type="hidden" name="token" value="{esc(csrf)}">'
                f'<input type="hidden" name="candidate" value="{esc(item["id"])}"><button type="submit"{disabled}>{esc(button_text)}</button></form>')
        rows.append(f'<tr><td>{number}</td><td><strong>{esc(item["name"])}</strong><br><a href="{esc(source)}" target="_blank" rel="noopener noreferrer">Hugging Face source</a>'
                    f'<small class="note model-meta">Compatible engines: {esc(compatible_engines(item, hardware, engine_images))}</small></td>'
                    f'<td>{esc(item["features"])}</td><td>{"Yes" if item["ablit"] else "No"}</td><td>{download}</td>'
                    f'<td>{esc(estimate)}</td><td>{esc(context)}</td><td><strong>{download_status(jobs, item["id"], state)}</strong></td><td>{form}</td></tr>')
    installed_rows = []
    for item in installed:
        mode = "hf-" + item["candidate_id"]
        form = activate_form(item, csrf, hardware)
        configured_context = f'{item.get("context_tokens") or 32768:,} tokens'
        installed_rows.append(f'<tr><td>{installed_model_identity(item, hardware, engine_images)}</td>'
                              f'<td>{esc(configured_context)}</td><td>{esc(item["installed_at"])}</td>'
                              f'<td><div class="model-actions">{form}{rename_form(item, csrf, installed, active_models)}'
                              f'{uninstall_form(item, csrf, active_models)}</div></td></tr>')
    job_rows = []
    job_names = {item["candidate_id"]: model_display_name(item) for item in installed}
    job_names.update({item["id"]: item.get("name") or model_display_name(item) for item in suggestions})
    job_names.update({item["id"]: item.get("name") or model_display_name(item)
                      for item in (discovery or {}).get("items", []) + (search or {}).get("items", [])})
    job_names.update({item["id"]: item["name"] for item in BY_ID.values()})
    for job in jobs:
        job_rows.append(f'<tr data-job-row="{esc(job.get("id"))}"><td>{esc(job_names.get(job["candidate_id"], "Hugging Face model"))}</td><td>{esc(job["status"])}</td>'
                        f'<td>{esc(job["stage"])}</td><td>{esc(job["error"])}</td></tr>')
    refreshing = any(job["status"] in ACTIVE_INSTALL for group in (jobs, civitai_jobs, audio_jobs) for job in group)
    discovery_rows = []
    installing.update({job["candidate_id"]: job["status"] for job in jobs if job["status"] in ACTIVE_INSTALL})
    installed_ids = {item["candidate_id"] for item in installed}
    for number, item in enumerate(discovery.get("items", []), 1):
        installed_here = item["id"] in installed_ids
        required = item.get("min_engine_build") or 0
        blocked = (required and item.get("runtime", "gpu") == "gpu" and
                   (engine.get("local_build") or 0) < required)
        state = ("Installed" if installed_here else "Queued" if installing.get(item["id"]) == "queued" else "Installing" if item["id"] in installing
                 else f"Needs llama.cpp build {required}+" if blocked else
                 "GPU + RAM estimate" if item.get("hybrid_used") else "Untested engine compatibility")
        disabled = " disabled" if installed_here or item["id"] in installing or blocked else ""
        label = "Download and stage" if not disabled else state
        form = (f'<form method="post" action="/models/discovered/install"><input type="hidden" name="token" value="{esc(csrf)}">'
                f'<input type="hidden" name="candidate" value="{esc(item["id"])}"><button type="submit"{disabled}>{esc(label)}</button></form>')
        discovery_rows.append(f'<tr><td>{number}</td><td><strong>{esc(item["name"])}</strong><br>'
                              f'<a href="https://huggingface.co/{esc(item["repo"])}" target="_blank" rel="noopener noreferrer">Hugging Face source</a>'
                              f'<small class="note model-meta">Compatible engines: {esc(compatible_engines(item, hardware, engine_images))}</small></td>'
                              f'<td>{esc(item["created_at"])}</td><td>{esc(item["file"])}</td><td>{esc(item["size_gb"])} GB</td>'
                              f'<td>{esc(item["pipeline"])}</td><td>{"Yes" if item["ablit"] else "No"}</td>'
                              f'<td>{download_status(jobs, item["id"], state)}</td><td>{form}</td></tr>')
    discovery_status = (f'{esc(discovery["status"])} · Search: {esc(discovery.get("query") or "newest")} · '
                        f'Checked UTC: {esc(discovery.get("ended_at") or discovery.get("started_at"))}')
    if discovery.get("error"):
        discovery_status += " · " + esc(discovery["error"])
    media_installing = {job["candidate_id"]: job["status"] for job in media_jobs if job["status"] in ACTIVE_INSTALL}
    media_rows = {"Image": [], "Inpainting": [], "Video": []}
    for number, item in enumerate(media_suggestions, 1):
        if media_query and media_query.lower() not in (item['name'] + ' ' + ' '.join(repo for repo, _, _ in item['files'])).lower():
            continue
        state = ("Installed" if item["installed"] else "Queued" if media_installing.get(item["id"]) == "queued" else "Installing" if item["id"] in media_installing
                 else "File conflict" if item.get("conflict") else "Available")
        disabled = " disabled" if state != "Available" else ""
        label = state if disabled else "Download and install"
        repo = item["files"][0][0]
        form = (f'<form id="install-{esc(item["id"])}" method="post" action="/models/media/install"><input type="hidden" name="role" value="{esc(item["kind"].lower())}"><input type="hidden" name="token" value="{esc(csrf)}">'
                f'<input type="hidden" name="candidate" value="{esc(item["id"])}"><button type="submit"{disabled}>{esc(label)}</button></form>')
        estimates = item.get("estimates", ("Uncalibrated",) * 4)
        media_rows.setdefault(item["kind"], []).append(f'<tr><td>{number}</td><td>{esc(item["kind"])}</td>'
                          f'<td><strong>{esc(item["name"])}</strong><br><a href="https://huggingface.co/{esc(repo)}" target="_blank" rel="noopener noreferrer">Hugging Face source</a><small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                          f'<td>{esc(item["use"])}</td><td>{"Prompt encoder only" if item.get("ablit") else "No"}</td><td>{esc(item["vram"])} GiB</td>'
                          f'<td>{esc(item["total_gb"])} GB total<br>{esc(item["download_gb"])} GB needed · {esc(item["files_count"])} files</td>'
                          f'<td>{esc(estimates[0])}</td><td>{esc(estimates[1])}</td><td>{esc(estimates[2])}</td><td>{esc(estimates[3])}</td>'
                          f'<td><strong>{download_status(media_jobs, item["id"], state)}</strong></td>'
                          f'<td><a href="{esc(item["workflow"])}" target="_blank" rel="noopener noreferrer">Workflow guide</a></td><td>{form}</td></tr>')
    media_job_rows = []
    for job in media_jobs:
        media_job_rows.append(f'<tr data-job-row="{esc(job.get("id"))}"><td>{esc(job["candidate_id"])}</td><td>{esc(job["status"])}</td>'
                              f'<td>{esc(job["stage"])}</td><td>{esc(job["error"])}</td></tr>')
    updating_all = bool(batch and batch["busy"])
    disabled = ' disabled' if updating_all else ''
    bulk = (f'<form method="post" action="/models/engines/update"><input type="hidden" name="token" value="{esc(csrf)}">'
            f'<button type="submit"{disabled}>Update All</button></form>'
            '<p class="note">Checks installed, compatible engines and applies available updates in parallel. '
            'Downloads can use substantial disk space and briefly interrupt the active model. '
            'Each engine reports its own result. Pinned versions stay unchanged.</p>')
    if updating_all:
        engine_box = '<fieldset disabled style="border:0;padding:0;min-width:0">' + engine_box + '</fieldset>'
    refreshing = (refreshing or updating_all or vllm.get("busy") or vllm.get("checking") or bool(media_installing) or discovery["status"] == "running"
                  or bool(engine.get("checking")) or bool(engine.get("busy")) or
                  bool(strata.get("checking")) or bool(strata.get("busy")) or bool(basalt.get("busy")))
    comfy_link = f'<a href="{esc(comfy_url)}">Open ComfyUI</a>' if comfy_url else "Open ComfyUI from the switcher"
    tab_buttons = ''.join(f'<button type="button" role="tab" id="button-{tab}" aria-controls="tab-{tab}" '
                          f'aria-selected="{str(tab == "system").lower()}" data-tab-target="{tab}">{label}</button>'
                          for tab, label in zip(MODEL_TABS, MODEL_TAB_LABELS))
    recent_rows = []
    for item in installed:
        recent_rows.append(f'<tr data-type="language"><td>Language</td><td>{installed_model_identity(item, hardware, engine_images)}</td>'
                           f'<td>{esc(item.get("installed_at"))}</td><td>Installed</td></tr>')
    owned_media_ids = {item['candidate_id'] for item in media_owned}
    for item in media_suggestions:
        if item.get("installed") and item['id'] not in owned_media_ids:
            kind = item["kind"].lower()
            recent_rows.append(f'<tr data-type="{esc(kind)}"><td>{esc(item["kind"])}</td>'
                               f'<td><strong>{esc(item["name"])}</strong><br>{hugging_face_source(item["files"][0][0])}<small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                               '<td>Installed file</td><td>Ready in ComfyUI</td></tr>')
    for item in media_owned:
        recent_rows.append(f'<tr data-type="{esc(item["role"])}"><td>{esc(item["role"].title())}</td>'
                           f'<td><strong>{esc(item["name"])}</strong><br>{hugging_face_source(item["repo"])}<small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                           f'<td>{esc(item["installed_at"])}</td><td>Installed from Hugging Face</td></tr>')
    for item in civitai_installed:
        recent_rows.append(f'<tr data-type="{esc(item["role"])}"><td>{esc(item["role"].title())}</td>'
                           f'<td><strong>{esc(item["name"])}</strong><br><a href="{esc(item["source_url"])}" target="_blank" rel="noopener noreferrer">Civitai source</a><small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                           f'<td>{esc(item["installed_at"])}</td><td>Installed from Civitai</td></tr>')
    from pathlib import Path
    audio_root = Path('/app/data/multimodal')
    for size in ('tiny', 'base', 'small'):
        if any((audio_root / 'asr-models').glob('models--Systran--faster-whisper-' + size + '/snapshots/*/model.bin')):
            recent_rows.append(f'<tr data-type="transcription"><td>Transcription</td><td>Whisper {size}<small class="note model-meta">Compatible engine: faster-whisper CPU worker</small></td><td>Installed file</td><td>Available</td></tr>')
    for voice in ('en_US-lessac-medium', 'en_US-joe-medium'):
        if (audio_root / 'piper-voices' / (voice + '.onnx')).is_file():
            recent_rows.append(f'<tr data-type="speech"><td>Speech</td><td>Piper {voice}<small class="note model-meta">Compatible engine: Piper CPU worker</small></td><td>Installed file</td><td>Available</td></tr>')
    recent_buttons = ''.join(f'<button type="button" aria-selected="{str(tab == "all").lower()}" '
                             f'data-recent-target="{tab}">{label}</button>'
                             for tab, label in zip(('all',) + MODEL_TABS[1:], ('All',) + MODEL_TAB_LABELS[1:]))
    system_panel = (hybrid_box + '<div class="overview-grid"><section class="card" id="hardware">' + hardware_line +
                    '</section><section class="card" id="engine">' + '<h2>Model engine updates</h2>' + bulk + engine_progress(engine, strata, vllm, basalt, batch) + engine_box + '</section></div>' + cpu_note +
                    '<section class="card"><h2>Recently installed</h2><div class="recent-tab-list" aria-label="Installed model types">' + recent_buttons + '</div>'
                    '<div class="scroll"><table class="recent-install-table"><thead><tr><th>Type</th><th>Model</th><th>Installed</th><th>Status</th></tr></thead><tbody>' +
                    (''.join(recent_rows) if recent_rows else '<tr><td colspan="4">No switcher-managed models installed yet.</td></tr>') + '</tbody></table></div></section>' +
                    '<section class="card"><h2>Recent installation jobs</h2><div class="scroll"><table><tr><th>Model</th><th>Status</th><th>Stage</th><th>Error</th></tr>' +
                    (''.join(job_rows + media_job_rows + [f'<tr data-job-row="{esc(job.get("id"))}"><td>{esc(job["candidate_id"])}</td><td>{esc(job["status"])}</td><td>{esc(job["stage"])}</td><td>{esc(job["error"])}</td></tr>' for job in civitai_jobs])
                     if job_rows or media_job_rows or civitai_jobs else '<tr><td colspan="4">No download jobs yet.</td></tr>') + '</table></div></section>')
    language_panel = (search_section + '<h2 id="text-models">Recommended language models</h2>'
                      '<p class="note">Top reviewed GGUF choices for this hardware. Engine compatibility is inferred from file type, model family, hardware, and locally installed images; a successful load confirms it. Downloading does not activate a model; use its installed row to activate it.</p>'
                      f'<form method="get" action="/models"><input type="hidden" name="tab" value="language"><label for="ablit">Abliterated preference</label> '
                      f'<select id="ablit" name="ablit"><option value="1"{selected_on}>Prefer abliterated</option><option value="0"{selected_off}>No preference</option></select>'
                      ' <button type="submit">Update recommendations</button></form>'
                      '<div class="scroll"><table><thead><tr><th>#</th><th>Model</th><th>Suitable for</th><th>Abliterated</th><th>Download</th><th>Estimated speed</th><th>Context on this hardware</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
                      (''.join(rows) if rows else '<tr><td colspan="9">No suitable reviewed candidates found.</td></tr>') + '</tbody></table></div>'
                      '<section id="catalog-results"><h2 id="discovered-models">Recent Hugging Face discoveries</h2><p>Search recent GGUF releases from bartowski, unsloth and mradermacher. For other publishers use the main language search.</p>'
                      f'<form method="post" action="/models/refresh"><input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<label for="model-search">Search models</label> <input id="model-search" name="search" maxlength="64" value="{esc(discovery.get("query") or "")}" placeholder="Blank for newest"> '
                      '<button type="submit">Refresh Hugging Face catalog</button></form>'
                      f'<p data-search-state="{esc(discovery["status"])}">Catalog refresh: {discovery_status}</p>'
                      '<div class="scroll"><table class="results-table"><thead><tr><th>#</th><th>Model</th><th>Published UTC</th><th>GGUF file</th><th>Size</th><th>Source type</th><th>Abliterated</th><th>Engine status</th><th>Action</th></tr></thead><tbody>' +
                      (''.join(discovery_rows) if discovery_rows else '<tr><td colspan="9">No verified GGUF discoveries in this refresh.</td></tr>') + '</tbody></table></div></section>'
                      '<h2 id="installed-models">Installed from the switcher</h2><div class="scroll"><table class="installed-models-table"><tr><th>Model</th><th>Context</th><th>Installed UTC</th><th>Action</th></tr>' +
                      (''.join(installed_rows) if installed_rows else '<tr><td colspan="4">None yet.</td></tr>') + '</table></div>')
    media_panels = {}
    media_search = media_search or {}
    civitai = civitai or {}
    civitai_installed_ids = {item['id'] for item in civitai_installed}
    civitai_running = {item['candidate_id']: item['status'] for item in civitai_jobs if item['status'] in ('queued', 'running')}
    adapter_map = {a["name"]: a for a in adapters}
    for kind in ('Image', 'Inpainting', 'Video'):
        tab = kind.lower()
        role_items = [item for item in media_suggestions if item['kind'] == kind]
        installed_items = [item for item in role_items if item.get('installed')]
        hf_search = media_search.get(tab) or {'query': '', 'items': []}
        hf_results = []
        notes = hf_search.get("notes", [])
        hf_feedback = ""
        if hf_search.get("query"):
            hf_feedback = f'<p role="status">{len(hf_search["items"])} download options with checksum metadata for “{esc(hf_search["query"])}”.</p>'
            if notes:
                reasons = "".join(f'<li>{esc(repo)} · {hugging_face_source(repo)} · {esc(reason)}</li>' for repo, reason in notes)
                hf_feedback += f'<details><summary>{len(notes)} repositories without an installable {tab} file</summary><ul>{reasons}</ul></details>'
            elif not hf_search["items"]:
                hf_feedback += '<p>No matching repositories. Check the spelling or paste a Hugging Face repository URL.</p>'
        for item in hf_search.get('items', []):
            installed_here = all((Path('/app/media_models') / destination).is_file() for _, _, destination in item['files'])
            state = 'Installed' if installed_here else media_installing.get(item['id'], 'Available')
            usage = "Candidate for Task profiles. Load test required."
            if item["files"][0][2].startswith("loras/"):
                local = adapter_map.get(Path(item["files"][0][2]).name) if installed_here else None
                usage = base_options(local or item.get("adapter") or {}, tab, csrf, role_items, media_jobs)
            elif item.get("profile_role") == "manual":
                usage = "Manual ComfyUI workflow"
            hf_results.append(f'<tr><td><strong>{esc(item["name"])}</strong><br>{hugging_face_source(item["repo"])}<small class="note model-meta">{esc(item["files"][0][1])}</small><small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                              f'<td>{esc(item["total_gb"])} GB</td><td>{usage}</td>'
                              f'<td>{download_status(media_jobs, item["id"], state)}</td><td><form id="install-{esc(item["id"])}" method="post" action="/models/media/install"><input type="hidden" name="role" value="{tab}">'
                              f'<input type="hidden" name="token" value="{esc(csrf)}"><input type="hidden" name="candidate" value="{esc(item["id"])}">'
                              f'<button type="submit"{" disabled" if state != "Available" else ""}>{"Download and install" if state == "Available" else esc(state)}</button></form></td></tr>')
        owned_in_role = [item for item in media_owned if item['role'] == tab]
        owned_ids = {item['candidate_id'] for item in owned_in_role}
        installed_media = ''.join(
            f'<tr><td><strong>{esc(item["name"])}</strong><br>{hugging_face_source(item["repo"])}'
            f'<br><small>{esc(item["destination"])}</small><small class="note model-meta">Compatible engine: ComfyUI</small></td><td>Installed {esc(item["installed_at"])}; '
            + (base_options(adapter_map.get(Path(item["destination"]).name) or item.get("adapter") or {},
                            tab, csrf, role_items, media_jobs, item["candidate_id"])
               if item["destination"].startswith("loras/") else "Use a compatible Task profile or manual ComfyUI workflow") +
            '</td>'
            f'<td><a href="/profiles">Task profiles</a> · {comfy_link} '
            f'<details class="model-action-panel danger"><summary>Uninstall</summary>'
            f'<form method="post" action="/models/media/uninstall"><input type="hidden" name="token" value="{esc(csrf)}">'
            f'<input type="hidden" name="role" value="{tab}"><input type="hidden" name="candidate" value="{esc(item["candidate_id"])}">'
            '<label><input type="checkbox" name="delete_ack" value="1" required> Delete this model file</label>'
            '<button type="submit">Uninstall</button></form></details></td></tr>'
            for item in owned_in_role)
        installed_media += ''.join(
            f'<tr><td><strong>{esc(item["name"])}</strong><br>{hugging_face_source(item["files"][0][0])}<small class="note model-meta">Compatible engine: ComfyUI</small></td>'
            '<td>Existing file; switcher ownership was not recorded</td>'
            f'<td><a href="/profiles">Task profiles</a> · {comfy_link}</td></tr>'
            for item in installed_items if item['id'] not in owned_ids)
        civitai_search = civitai.get(tab) or {'query': '', 'items': []}
        civitai_results = []
        civitai_empty = ("No verified checkpoints matched this tab. Try a different model name." if civitai_search.get("query")
                         else "Search Civitai to see verified checkpoint files.")
        for item in civitai_search.get('items', []):
            state = ('Installed' if item['id'] in civitai_installed_ids else
                     civitai_running.get(item['id'], 'Available'))
            profile_fit = ('SDXL inpainting candidate for Task profiles; test an edit' if tab == 'inpainting' and item['profile_ready'] else
                           'SDXL image candidate for Task profiles; test a render' if tab == 'image' and item['profile_ready'] else
                           'Manual ComfyUI workflow; companion files may be needed')
            button = (f'<form method="post" action="/models/civitai/install"><input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<input type="hidden" name="role" value="{tab}"><input type="hidden" name="candidate" value="{esc(item["id"])}">'
                      f'<button type="submit"{" disabled" if state != "Available" else ""}>{"Download and install" if state == "Available" else esc(state)}</button></form>')
            civitai_results.append(f'<tr><td><strong>{esc(item["name"])}</strong><br><a href="{esc(item["source_url"])}" target="_blank" rel="noopener noreferrer">Civitai source</a><small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                                   f'<td>{esc(item["base_model"])}</td><td>{esc(item["file"])}</td><td>{esc(item["size_gb"])} GB</td>'
                                   f'<td>{esc(profile_fit)}</td>'
                                   f'<td>{download_status(civitai_jobs, item["id"], state)}</td><td>{button}</td></tr>')
        civitai_installed_rows = []
        for item in civitai_installed:
            if item['role'] != tab:
                continue
            delete = (f'<details class="model-action-panel danger"><summary>Uninstall</summary>'
                      f'<form method="post" action="/models/civitai/uninstall"><input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<input type="hidden" name="role" value="{tab}"><input type="hidden" name="candidate" value="{esc(item["id"])}">'
                      '<label><input type="checkbox" name="delete_ack" value="1" required> Delete this model file</label>'
                      '<button type="submit">Uninstall</button></form></details>')
            select_link = '<a href="/profiles">Select in profile</a>' if item.get('profile_ready') else comfy_link + ' · manual workflow'
            civitai_installed_rows.append(f'<tr><td>{esc(item["name"])}<br><a href="{esc(item["source_url"])}" target="_blank" rel="noopener noreferrer">Civitai source</a><small class="note model-meta">Compatible engine: ComfyUI</small></td>'
                                          f'<td>{esc(item["destination"])}</td><td>{esc(item["installed_at"])}</td>'
                                          f'<td>{select_link} {delete}</td></tr>')
        civitai_block = ''
        if tab in ('image', 'inpainting', 'video'):
            civitai_block = (f'<h3 id="civitai-results-{tab}">Search Civitai {tab} checkpoints</h3>'
                             '<p class="note">Results require a published SafeTensor or GGUF file and a SHA256 checksum. '
                             'A checkpoint may need other ComfyUI files or a manual workflow. SDXL image and inpainting checkpoints can be selected in Task profiles after installation, but should be test rendered; '
                             'other architectures remain manual. Installing a video checkpoint alone does not enable a video profile.</p>'
                             f'<form method="post" action="/models/civitai/search"><input type="hidden" name="token" value="{esc(csrf)}">'
                             f'<input type="hidden" name="role" value="{tab}"><label for="civitai-{tab}">Search Civitai</label> '
                             f'<input id="civitai-{tab}" name="query" type="text" maxlength="100" required value="{esc(civitai_search.get("query", ""))}" placeholder="Model name"> '
                             '<button type="submit">Search Civitai</button></form>'
                             '<details><summary>Civitai download API key (optional for search)</summary>'
                             f'<p>{"An API key is saved on this server." if civitai_token_set else "No API key saved. Some downloads require one."} '
                             'Create a key in your Civitai account settings; it is sent only from the server to Civitai.</p>'
                             f'<form method="post" action="/models/civitai/token"><input type="hidden" name="token" value="{esc(csrf)}">'
                             f'<input type="hidden" name="role" value="{tab}"><label>API key <input name="api_key" type="password" maxlength="500" required autocomplete="off"></label> '
                             '<button type="submit">Save key</button></form>'
                             f'<form method="post" action="/models/civitai/token"><input type="hidden" name="token" value="{esc(csrf)}">'
                             f'<input type="hidden" name="role" value="{tab}"><button name="remove" value="1" type="submit">Remove saved key</button></form></details>'
                             '<div class="scroll"><table><thead><tr><th>Model</th><th>Base</th><th>File</th><th>Size</th><th>Profile fit</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
                             (''.join(civitai_results) if civitai_results else f'<tr><td colspan="7">{civitai_empty}</td></tr>') + '</tbody></table></div>'
                             '<h3>Installed from Civitai</h3><div class="scroll"><table><thead><tr><th>Model</th><th>File</th><th>Installed UTC</th><th>Action</th></tr></thead><tbody>' +
                             (''.join(civitai_installed_rows) if civitai_installed_rows else '<tr><td colspan="4">None yet.</td></tr>') + '</tbody></table></div>')
        adapter_rows = "".join(
            f'<tr><td>{esc(a["name"])}</td><td>{base_options(a, tab, csrf, role_items, media_jobs)}</td>'
            '<td><a href="/profiles">Configure in Task profiles</a></td></tr>'
            for a in adapters if not any(item["destination"] == "loras/" + a["name"] for item in owned_in_role))
        adapter_table = ('<details><summary>Other installed LoRAs and base models</summary><div class="scroll">'
                         '<table><thead><tr><th>Adapter</th><th>Compatibility</th><th>Action</th></tr></thead>'
                         f'<tbody>{adapter_rows}</tbody></table></div></details>') if adapter_rows else ""
        media_panels[tab] = (f'<h2>{kind} models</h2><p class="note">Search by repository, publisher or model name. Showing up to four options per repository. Paste owner/repository for up to twelve. Files are checked for size and checksum metadata. '
                             'Install verifies file sizes and SHA256. Some model families require a manual ComfyUI workflow; '
                             'their row says so, and they are not automatically selectable in Task profiles. ' +
                             ('The full Diffusers FLUX.1-dev Abliterated V2 repository is not a ComfyUI checkpoint; '
                              'search for anlord/Flux-12B-abliterated-V2-GGUF to install its validated GGUF conversion and companion files.'
                              if tab == 'image' else '') + '</p>'
                             f'<form id="hf-{tab}" method="post" action="/models/media/search"><input type="hidden" name="token" value="{esc(csrf)}">'
                             f'<input type="hidden" name="role" value="{tab}"><label for="search-{tab}">Search Hugging Face</label> '
                             f'<input id="search-{tab}" name="query" type="text" required minlength="2" maxlength="200" value="{esc(hf_search.get("query", ""))}" placeholder="Model or owner/repository"> '
                             '<button type="submit">Search Hugging Face</button></form>'
                             '<p class="note">Search for LoRA by name. Find base files checks the publisher reference for downloadable weights. '
                             'References may point to other adapters or gated repositories. Configure installed LoRAs under Task profiles.</p>'
                             f'{hf_feedback}'
                             '<div class="scroll"><table><thead><tr><th>Model</th><th>Bundle size</th><th>Profile support</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
                             (''.join(hf_results) if hf_results or hf_feedback else '<tr><td colspan="5">Search for verified Hugging Face model bundles.</td></tr>') + '</tbody></table></div>'
                             '<div class="scroll"><table class="results-table"><thead><tr><th>#</th><th>Type</th><th>Model</th><th>Suitable for</th><th>Abliterated</th><th>VRAM</th><th>Files</th><th>Text → image</th><th>Image edit</th><th>30s 720p video</th><th>30s 1080p video</th><th>Status</th><th>Workflow</th><th>Action</th></tr></thead><tbody>' +
                             (''.join(media_rows.get(kind, [])) if media_rows.get(kind) else '<tr><td colspan="14">No verified bundle fits this hardware.</td></tr>') + '</tbody></table></div>'
                             '<h3>Installed from the switcher</h3><div class="scroll"><table><thead><tr><th>Model</th><th>How to use</th><th>Action</th></tr></thead><tbody>' +
                             (installed_media if installed_media else '<tr><td colspan="3">None yet.</td></tr>') + '</tbody></table></div>' + adapter_table + civitai_block)
    audio_search = audio_search or {}
    def audio_panel(role, label, supported):
        found = audio_search.get(role) or {'query': '', 'items': []}
        active_downloads = {}
        for job in audio_jobs:
            try:
                request = json.loads(job['request_json'])
                if request.get('role') == role and request.get('model') in supported:
                    active_downloads.setdefault(request['model'], dict(job, candidate_id=request['model']))
            except (ValueError, TypeError, KeyError):
                pass
        def installed(model):
            return (any((audio_root / 'asr-models').glob('models--Systran--faster-whisper-' + model + '/snapshots/*/model.bin'))
                    if role == 'transcription' else (audio_root / 'piper-voices' / (model + '.onnx')).is_file())
        def row(model, repo):
            ready = installed(model)
            job = active_downloads.get(model, {})
            busy = job.get("status") in ACTIVE_INSTALL
            status = 'Installed' if ready else job['status'] if busy else 'Not installed'
            action = ('<a href="/profiles">Select in Task profiles</a>' if ready else
                      f'<form method="post" action="/models/audio/install"><input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<input type="hidden" name="role" value="{role}"><input type="hidden" name="model" value="{esc(model)}">'
                      f'<button type="submit"{" disabled" if busy else ""}>'
                      f'{esc(status) if busy else "Download and install"}</button></form>')
            if ready:
                action += (f' <details class="model-action-panel danger"><summary>Uninstall</summary>'
                           f'<form method="post" action="/models/audio/uninstall"><input type="hidden" name="token" value="{esc(csrf)}">'
                           f'<input type="hidden" name="role" value="{role}"><input type="hidden" name="model" value="{esc(model)}">'
                           '<label><input type="checkbox" name="delete_ack" value="1" required> Delete cached weights</label>'
                           '<button type="submit">Uninstall</button></form></details>')
            return (f'<tr><td>{esc("Whisper " if role == "transcription" else "Piper ")}{esc(model)}'
                    f'<small class="note model-meta">Compatible engine: {"faster-whisper CPU worker" if role == "transcription" else "Piper CPU worker"}</small></td>'
                    f'<td>{hugging_face_source(repo)}</td><td>{download_status(active_downloads.values(), model, status)}</td><td>{action}</td></tr>')
        audio_empty = "No supported models matched. See supported models below." if found.get("query") else "Search the supported models below."
        search_rows = ''.join(row(item['model'], item['repo']) for item in found.get('items', []))
        all_rows = ''.join(row(model, repo) for model, repo in supported.items())
        return (f'<h2>{esc(label)} models</h2><p>These are the Hugging Face models supported by the installed CPU audio worker. '
                'Search checks Hub availability. You can also install directly from the supported list. Select the model in Task profiles after installation. '
                'Audio task endpoints do not use text-model API IDs.</p>'
                f'<form method="post" action="/models/audio/search"><input type="hidden" name="token" value="{esc(csrf)}">'
                f'<input type="hidden" name="role" value="{role}"><label for="audio-search-{role}">Search Hugging Face</label> '
                f'<input id="audio-search-{role}" name="query" type="text" maxlength="100" required '
                f'value="{esc(found.get("query", ""))}" placeholder="Model name or repository"> '
                '<button type="submit">Search Hugging Face</button></form>'
                '<div class="scroll"><table><thead><tr><th>Model</th><th>Source</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
                (search_rows if search_rows else f'<tr><td colspan="4">{audio_empty}</td></tr>') +
                '</tbody></table></div><h3>Supported models and installed state</h3>'
                '<div class="scroll"><table><thead><tr><th>Model</th><th>Source</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
                all_rows + '</tbody></table></div>')
    transcription_panel = audio_panel('transcription', 'Transcription',
                                      {size: 'Systran/faster-whisper-' + size for size in ('tiny', 'base', 'small')})
    speech_panel = audio_panel('speech', 'Speech generation',
                               {voice: 'rhasspy/piper-voices' for voice in ('en_US-lessac-medium', 'en_US-joe-medium')})
    panels = {'system': system_panel, 'language': language_panel, 'image': media_panels['image'],
              'inpainting': media_panels['inpainting'], 'video': media_panels['video'],
              'transcription': transcription_panel, 'speech': speech_panel}
    body = ((f'<p class="message" role="status">{esc(message)}</p>' if message else '') + TAB_STYLE +
            '<div class="model-tab-list" role="tablist" aria-label="Model types">' + tab_buttons + '</div>' +
            ''.join(f'<section class="model-tab-panel" id="tab-{tab}" role="tabpanel" aria-labelledby="button-{tab}">{panels[tab]}</section>' for tab in MODEL_TABS) +
            TAB_SCRIPT)
    return shell("Hugging Face model recommendations", body,
                 refresh=refreshing or (search or {}).get("status") == "running", wide=True)
