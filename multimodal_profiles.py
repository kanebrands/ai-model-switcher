"""Hardware-aware task recipes that preserve the stable text-model API ID."""
import html
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import urllib.parse
import uuid

from benchmark_views import shell


RECIPES = (
    ("general", "General assistant", "Chat, coding, documents, audio, images, and video when installed", "base"),
    ("documents", "Document desk", "PDF extraction, OCR, and spoken transcription", "small"),
    ("code", "Code desk", "Code generation and repository work", "tiny"),
    ("cad", "CAD / 3D Modeling", "Design parametric parts and download editable OpenSCAD source", "tiny"),
    ("creative", "Creative studio", "Text assistance and queued ComfyUI images", "base"),
    ("video", "Video studio", "Text-to-video clips through ComfyUI", "base"),
    ("audio", "Audio desk", "Speech transcription and speech generation", "small"),
)


def recent_jobs(task_db_path, catalog_db_path, limit=50):
    """Recent durable task and download records; never expose prompts or API keys."""
    rows = []
    task_db_path = Path(task_db_path)
    if task_db_path.is_file():
        with sqlite3.connect(task_db_path) as db:
            for ident, kind, status, stage, created, error in db.execute(
                    "SELECT id,kind,status,stage,created_at,error FROM jobs ORDER BY rowid DESC LIMIT 50"):
                rows.append({"id": ident, "source": "Task", "name": kind, "status": status, "stage": stage,
                             "created_at": created, "error": error, "source_url": None,
                             "download_url": None, "filename": None})
    with sqlite3.connect(catalog_db_path) as db:
        def saved_items(table):
            found = {}
            try:
                records = db.execute("SELECT items_json FROM " + table + " ORDER BY rowid DESC LIMIT 30").fetchall()
            except sqlite3.OperationalError:
                return found
            for (raw,) in records:
                try:
                    for item in json.loads(raw or "[]"):
                        if isinstance(item, dict) and item.get("id"):
                            found.setdefault(item["id"], item)
                except (ValueError, TypeError):
                    continue
            return found
        from model_catalog import BY_ID
        from media_catalog import MEDIA_BY_ID
        model_searches = saved_items("model_searches")
        media_searches = saved_items("media_searches")
        civitai_searches = saved_items("civitai_searches")
        for table, source in (("model_jobs", "Hugging Face · language"),
                              ("media_jobs", "Hugging Face · media"), ("civitai_jobs", "Civitai")):
            for ident, name, status, stage, created, error in db.execute(
                    "SELECT id,candidate_id,status,stage,started_at,error FROM " + table +
                    " ORDER BY rowid DESC LIMIT 50"):
                candidate = ((model_searches.get(name) or BY_ID.get(name, {})) if table == "model_jobs" else
                             (media_searches.get(name) or MEDIA_BY_ID.get(name, {})) if table == "media_jobs" else
                             civitai_searches.get(name, {}))
                repo = candidate.get("repo")
                if not repo and table == "media_jobs":
                    files = candidate.get("files") or ()
                    repo = files[0][0] if files else None
                source_url = candidate.get("source_url") if table == "civitai_jobs" else (
                    "https://huggingface.co/" + urllib.parse.quote(repo, safe="/") if repo else None)
                attempted = candidate.get("download_url") if table == "civitai_jobs" else None
                if attempted:
                    parsed = urllib.parse.urlsplit(attempted)
                    attempted = (urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
                                 if parsed.scheme == "https" and parsed.hostname == "civitai.com" else None)
                filename = candidate.get("file") if table == "model_jobs" else (
                    candidate.get("file") or candidate.get("destination") if table == "civitai_jobs" else
                    (candidate.get("files") or ((None, None, None),))[0][1])
                rows.append({"id": ident, "source": source, "name": candidate.get("name") or name, "status": status,
                             "stage": stage, "created_at": created, "error": error,
                             "source_url": source_url, "download_url": attempted, "filename": filename})
    rows.sort(key=lambda item: item["created_at"] or "", reverse=True)
    return rows[:limit]


def recommend(hardware, modes, media_ready, worker_enabled, checkpoints=(), current=None,
              video_bundles=(), image_checkpoints=None, edit_checkpoints=None):
    """Rank installed text workloads using detected RAM/VRAM; no model download."""
    vram = (hardware.get("vram_mib") or 0) / 1024
    ram = hardware.get("ram_gib") or 0
    modes = set(modes) - {"media"}
    preferred = ["qwen4b", "deepseek", "cpu-4b", "cpu-tiny", "llm", "gemma4", "huihui"]
    if vram >= 24 and ram >= 48:
        preferred = ["qwen4b", "llm", "deepseek", "gemma4", "huihui", "cpu-4b", "cpu-tiny"]
    elif vram < 12:
        preferred = ["cpu-4b", "cpu-tiny", "deepseek", "qwen4b", "llm"]
    chosen = current if current in modes else next((mode for mode in preferred if mode in modes), next(iter(sorted(modes)), None))
    if chosen is None:
        return []
    edit_choices = list(edit_checkpoints if edit_checkpoints is not None else
                        (name for name in checkpoints if "inpaint" in name.lower()))
    image_checkpoints = list(image_checkpoints if image_checkpoints is not None else
                             (name for name in checkpoints if "inpaint" not in name.lower()))
    video_choices = list(video_bundles)
    rows = []
    for ident, label, use, asr in RECIPES:
        video = bool(worker_enabled and media_ready and video_choices)
        image = bool(worker_enabled and media_ready and image_checkpoints)
        available = bool((worker_enabled or ident in ("general", "code", "cad")) and (ident not in ("creative", "video") or
                                             (image if ident == "creative" else video)))
        rows.append({"id": ident, "name": label, "use": use, "text_mode": chosen,
                     "text_modes": sorted(modes),
                     "orchestration_enabled": False,
                     "asr_model": asr if ident in ("documents", "audio") else "tiny",
                     "asr_models": ["tiny", "base", "small"] if worker_enabled else [],
                     "tts_model": "espeak-ng",
                     "tts_models": ["espeak-ng", "en_US-lessac-medium", "en_US-joe-medium"] if worker_enabled else [],
                     "prefer_ablit": False,
                     "pdf": worker_enabled, "ocr": worker_enabled, "audio": worker_enabled,
                     "image": image, "video": video,
                     "video_model": video_choices[0] if video else None,
                     "video_models": video_choices,
                     "image_checkpoint": image_checkpoints[0] if image else None,
                     "image_edit_checkpoint": edit_choices[0] if image and edit_choices else None,
                     "image_edit_checkpoints": edit_choices if image else [],
                     "checkpoints": list(image_checkpoints) if image else [],
                     "available": available,
                     "reason": ("Ready to configure" if available else
                                "Enable multimodal workers in the installer" if not worker_enabled else
                                "Install ComfyUI and an image checkpoint" if ident == "creative" else
                                "Install ComfyUI and a Wan 2.1 or MiniMax H3 video bundle from Find models")})
    return rows


def load_library(path):
    target = Path(path)
    if not target.is_file():
        return {"saved": {}, "custom": {}}
    data = json.loads(target.read_text())
    return {"saved": data.get("saved", {}), "custom": data.get("custom", {})}


def save_library(path, library):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(library, sort_keys=True))
    temporary.replace(target)


def profile_rows(rows, library):
    from copy import deepcopy
    rows = [deepcopy(row) for row in rows]
    base = {row["id"]: row for row in rows}
    for row in rows:
        row["base"] = row["id"]
        row["custom"] = False
        selected = library.get("saved", {}).get(row["id"], {})
        apply_choices(row, selected)
    for ident, saved in library.get("custom", {}).items():
        template = base.get(saved.get("base"))
        if template is None or not ident.startswith("custom-"):
            continue
        row = deepcopy(template)
        row.update(id=ident, name=saved.get("name", "Custom profile"), custom=True)
        apply_choices(row, saved.get("selection", {}))
        rows.append(row)
    return rows


LORA_TASKS = {"image": ("checkpoint", "image_checkpoint"),
              "inpainting": ("edit_checkpoint", "image_edit_checkpoint"),
              "video": ("video_model", "video_model")}


def adapter_key(role, name):
    return role + "_" + hashlib.sha256(name.encode()).hexdigest()[:16]


def set_adapters(row, fields):
    available = row.pop("adapters", [])
    groups = {}
    for role, (_, key) in LORA_TASKS.items():
        base = row.get(key)
        choices = []
        for item in available:
            name = item["name"]
            suffix = adapter_key(role, name)
            enabled = fields.get("enable_" + suffix) == ["on"]
            values = fields.get("strength_" + suffix, ["1"])
            if len(values) != 1:
                raise ValueError("Choose one strength per adapter")
            strength = float(values[0])
            if not -2 <= strength <= 2:
                raise ValueError("LoRA strength must be between -2 and 2")
            if enabled and (not base or item["matches"].get(base, "").startswith("Mismatch")):
                raise ValueError(f"Choose a compatible {role} base or disable {name}")
            if enabled or strength != 1 or any(x["name"] == name for x in row.get("loras", {}).get(role, [])):
                choices.append({"name": name, "enabled": enabled, "strength": strength})
        if sum(c["enabled"] for c in choices) > 8:
            raise ValueError("Enable at most eight adapters per workflow")
        groups[role] = choices
    row["loras"] = groups


def adapter_controls(row, role):
    esc = lambda value: html.escape(str(value), quote=True)
    field, key = LORA_TASKS[role]
    selected = {x["name"]: x for x in row.get("loras", {}).get(role, [])}
    controls = []
    for item in row.get("adapters", []):
        name = item["name"]
        suffix = adapter_key(role, name)
        saved = selected.get(name, {})
        enabled = " checked" if saved.get("enabled") else ""
        match = item["matches"].get(row.get(key), "Choose a base model")
        hints = "".join(f'<small>{esc(label)} · {esc(filename)}</small>'
                        for filename, label in item.get("workflows", {}).items())
        targets = {"image": "checkpoints", "inpainting": "image_edit_checkpoints", "video": "video_models"}
        for filename in row.get(targets[role], []):
            if item["matches"].get(filename, "").startswith("Likely"):
                hints += (f'<button type="button" data-pair-base="{esc(filename)}">'
                          f'Use {esc(filename)} with this adapter</button>')
        controls.append(f'<div class="adapter-row" data-matches="{esc(json.dumps(item["matches"]))}">'
                        f'<label><input type="checkbox" name="enable_{suffix}"{enabled}> {esc(name)}</label>'
                        f'<label>Strength <input type="number" name="strength_{suffix}" min="-2" max="2" step="0.05" '
                        f'value="{esc(saved.get("strength", 1))}"></label>'
                        f'<small role="status">{esc(match)}</small>{hints}</div>')
    count = sum(bool(x.get("enabled")) for x in selected.values())
    return (f'<details class="adapter-list" data-base="{field}"><summary>LoRA adapters · {count} enabled</summary>'
            '<p class="note">Choose a compatible base in this row, then use Load profile to apply changes. Save choices only updates the saved profile. Enable up to eight. They apply in the order shown. Start at 1, lower for less effect, '
            'or use a negative value to reverse the effect. Higher strengths can introduce artifacts. '
            'Family matches are estimates. Known mismatches cannot be enabled.</p>' +
            "".join(controls) + f'<a href="/models?tab={role}">Find adapters and base models</a></details>')


def apply_choices(row, saved):
    for key, choices in (("text_mode", "text_modes"), ("image_checkpoint", "checkpoints"),
                         ("image_edit_checkpoint", "image_edit_checkpoints"),
                         ("video_model", "video_models"), ("asr_model", "asr_models"),
                         ("tts_model", "tts_models")):
        if saved.get(key) in row.get(choices, []):
            row[key] = saved[key]
    row["loras"] = saved.get("loras", {})
    row["prefer_ablit"] = saved.get("prefer_ablit") is True
    row["orchestration_enabled"] = saved.get("orchestration_enabled") is True


def selected_choices(row):
    return {key: row[key] for key in ("text_mode", "image_checkpoint", "image_edit_checkpoint",
                                     "video_model", "asr_model", "tts_model", "prefer_ablit", "orchestration_enabled", "loras")}


def new_custom_id():
    return "custom-" + uuid.uuid4().hex


def save(path, profile):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(profile, sort_keys=True))
    temporary.replace(target)


def load(path):
    target = Path(path)
    return json.loads(target.read_text()) if target.is_file() else None


def text_fit(info, role, prefer_ablit=False):
    name = (info.get("name") or "").lower()
    features = (info.get("features") or "").lower()
    context = int(info.get("context_tokens") or 0)
    ablit = bool(info.get("ablit"))
    score = (2 if context >= 32768 and role in ("documents", "code", "cad") else 0)
    score += 3 if role in ("code", "cad") and ("coder" in name or "coding" in features) else 0
    if role == "cad" and any(word in name + " " + features for word in ("openscad", "cadquery", "text-to-cad")):
        score += 5
    score += 2 if role == "documents" and ("document" in features or "reasoning" in features) else 0
    score += 2 if role in ("creative", "video") and ablit else 0
    score += 3 if prefer_ablit and ablit else 0
    score += 1 if role == "audio" and ("4b" in name or "tiny" in name) else 0
    return score


def _comparison(esc, title, choices, details, selected, role, prefer_ablit=False):
    if not choices:
        return ""
    ranked = sorted(choices, key=lambda key: (-text_fit(details.get(key, {}), role, prefer_ablit), key)
                    if title == "Language models" else (-details.get(key, {}).get("rank", 0), key))
    rows = []
    for index, key in enumerate(ranked):
        info = details.get(key, {})
        label = info.get("name") or key
        note = "Suggested · " if index == 0 else ""
        note += "Selected · " if key == selected else ""
        rows.append(f'<tr><td><strong>{esc(label)}</strong><br><small>{esc(key)}</small></td>'
                    f'<td>{esc(note + info.get("description", "Installed model"))}</td>'
                    f'<td>{esc(info.get("pros", "Installed and selectable"))}</td>'
                    f'<td>{esc(info.get("cons", "Performance depends on this system"))}</td></tr>')
    return (f'<details><summary>{esc(title)}: descriptions and tradeoffs</summary>'
            '<div class="table-wrap"><table><thead><tr><th>Model</th><th>Use</th><th>Pros</th><th>Cons</th>'
            '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div></details>')


def live_queue_card(items, csrf, error=None):
    esc = lambda value: html.escape(str(value), quote=True)
    rows = ''.join('<tr><td>' + esc(item['created_at']) + '</td><td>' + esc(item['source']) + '</td>'
                   '<td>' + esc(item['name']) + '</td><td>' + esc(item['status']) + '</td><td>'
                   + esc(item['stage']) + '</td><td>' + esc(item.get('position') or '—') + '</td><td>'
                   + (f'<form method="post" action="/profiles/cancel"><input type="hidden" name="token" value="{esc(csrf)}">'
                      f'<input type="hidden" name="source" value="{esc(item["source"])}">'
                      f'<input type="hidden" name="id" value="{esc(item["id"])}">'
                      '<button type="submit">Cancel</button></form>'
                      if item['status'] in ('queued', 'running') else 'Cancellation requested'
                      if item['status'] == 'cancel_requested' else 'Finishing') + '</td></tr>' for item in items)
    return ('<style>.live-queue .table-wrap{overflow-x:auto}.live-queue table{min-width:46rem}'
            '.live-queue td:nth-child(3),.live-queue td:nth-child(5){overflow-wrap:anywhere}'
            '.live-queue td:last-child{white-space:nowrap}.live-queue td form{margin:0}'
            '.live-queue td button{min-height:2.1rem;padding:.3rem .65rem}</style>'
            '<section class="card live-queue" data-live-queue data-csrf="' + esc(csrf) + '">'
            '<h2>Running and queued jobs</h2><p>Task jobs and model downloads appear here while active. '
            'Cancel removes queued work immediately; running work stops at its next safe point and partial downloads are removed. '
            'A finalizing installation has already published its verified files and cannot be cancelled.</p>'
            '<p data-queue-error role="status">' + esc(error or '') + '</p>'
            '<div class="table-wrap"><table><thead><tr><th>Submitted UTC</th><th>Source</th><th>Job</th>'
            '<th>Status</th><th>Stage</th><th>Queue</th><th>Action</th></tr></thead>'
            '<tbody data-queue-rows>' + (rows or '<tr><td colspan="7">No jobs are running or queued.</td></tr>')
            + '</tbody></table></div></section>')


def cad_source(profile, ident, mode, prompt, snapshot, chat):
    """Ask the loaded specialist directly. Never execute generated geometry on the host."""
    if not profile or profile.get("base") != "cad" or profile.get("id") != ident or profile.get("text_mode") != mode:
        raise RuntimeError("Load this CAD profile with your chosen model first.")
    if snapshot.get("state") != "ready" or snapshot.get("mode") != mode or not snapshot.get("api_id"):
        raise RuntimeError("Wait for the selected CAD model to become ready or reload the profile.")
    if not 1 <= len(prompt.strip()) <= 4000:
        raise ValueError("Describe the part in 1 to 4,000 characters.")
    messages = [{"role": "system", "content": (
        "Return only complete, standalone OpenSCAD source for the described 3D model. "
        "Use millimeters, named parameters at the top, and comments for assumptions. "
        "Instantiate the geometry. No external files, libraries, Markdown or prose.")},
        {"role": "user", "content": prompt.strip()}]
    result, _ = chat(mode, snapshot["api_id"], messages, 4096, 0.2)
    choice = (result.get("choices") or [{}])[0]
    source = (choice.get("message", {}).get("content") or "").strip()
    fence = re.fullmatch(r"`{3}(?:openscad|scad)?\s*\n(.*?)\n`{3}", source, re.S | re.I)
    if fence:
        source = fence[1].strip()
    if (choice.get("finish_reason") == "length" or "```" in source or
            re.search(r"\b(?:include|use|import|surface)\s*[<(]", source, re.I) or
            not re.search(r"\b(?:cube|cylinder|sphere|polyhedron|linear_extrude|rotate_extrude|text|polygon)\s*\(", source)):
        raise ValueError("The model did not return complete standalone OpenSCAD. Simplify the part or try a coding model.")
    return (source + "\n").encode("utf-8")


def cad_controls(row, active):
    if row["base"] != "cad":
        return ""
    if not active or active.get("id") != row["id"] or active.get("text_mode") != row["text_mode"]:
        return '<p>Choose a CAD model and click Load profile to enable OpenSCAD generation.</p>'
    return ('<label>Describe your part and dimensions in millimeters'
            '<textarea style="display:block;width:100%;margin:.7rem 0" name="prompt" rows="5" maxlength="4000" '
            'placeholder="A 60 × 30 × 4 mm plate with four 4 mm through holes, each centered 6 mm from both adjacent edges."></textarea></label>'
            '<button type="submit" formaction="/profiles/cad">Generate and download .scad</button>'
            '<p class="note">Load the profile again after changing models. Review the source, dimensions and clearances '
            'in OpenSCAD before rendering or exporting STL. The switcher does not execute the file.</p>')


def page(rows, active, hardware, csrf, jobs=(), model_info=None,
         planner_installed=False, planner_state="not created", live_jobs=(), queue_error=None):
    esc = lambda value: html.escape(str(value), quote=True)
    model_info = model_info or {}
    selected_id = next((row["id"] for row in rows if active and row["id"] == active.get("id")),
                       rows[0]["id"] if rows else "")
    cards = []
    for row in rows:
        state = "Available" if row["available"] else "Unavailable"
        models = (
            ("CAD model" if row["base"] == "cad" else "Language model",
             "Parametric OpenSCAD generation" if row["base"] == "cad" else "Chat, coding, document analysis", "text_mode", row["text_modes"],
             row["text_mode"], lambda mode: model_info.get("text", {}).get(mode, {}).get("name", mode),
             "Install a language model"),
            ("Image checkpoint", "Image generation and full-frame edits", "checkpoint", row["checkpoints"],
             row["image_checkpoint"], str, "Install an SDXL image checkpoint"),
            ("Inpainting checkpoint", "Object removal and masked edits", "edit_checkpoint",
             row["image_edit_checkpoints"], row["image_edit_checkpoint"], str,
             "Install an inpainting checkpoint"),
            ("Video model", "Text-to-video jobs", "video_model", row["video_models"],
             row["video_model"], lambda n: ("MiniMax H3 · " if n.lower().startswith("minimax_h3") else "") + n, "Install a complete Wan or MiniMax H3 bundle"),
            ("Transcription model", "Speech-to-text jobs", "asr_model", row["asr_models"],
             row["asr_model"], lambda mode: "Whisper " + mode, "Enable the audio worker"),
            ("Speech generation", "Text-to-speech jobs", "tts_model", row["tts_models"],
             row["tts_model"], lambda mode: "eSpeak NG (built in)" if mode == "espeak-ng" else "Piper " + mode,
             "Enable the audio worker"),
        )
        model_rows = []
        for label, purpose, name, choices, selected, display, unavailable in models:
            control = (f'<select name="{esc(name)}" aria-label="{esc(label)}">' +
                       "".join(f'<option value="{esc(choice)}"{" selected" if choice == selected else ""}>'
                               f'{esc(display(choice))}</option>' for choice in choices) + '</select>'
                       if choices else f'<span class="note">{esc(unavailable)}</span>')
            for role, (field, _) in LORA_TASKS.items():
                if name == field:
                    control += adapter_controls(row, role)
            model_rows.append(f'<tr><th scope="row">{esc(label)}<small>{esc(purpose)}</small></th>'
                              f'<td>{control}</td></tr>')
        model_table = ('<table class="profile-model-table"><thead><tr><th>Task</th><th>Selected model</th>'
                       '</tr></thead><tbody>' + "".join(model_rows) + '</tbody></table>')
        preference = ('<label><input type="checkbox" name="prefer_ablit" value="on"'
                      + (' checked' if row["prefer_ablit"] else '') +
                      '> Prefer abliterated or uncensored models in suggestions; this does not change model behavior.</label>')
        orchestration = ('<label><input type="checkbox" name="orchestration_enabled" value="on"'
                         + (' checked' if row.get("orchestration_enabled") else '') +
                         '> Use the always-loaded CPU planner for automatic chat handoff</label>')
        custom_name = '<label>Copy name <input name="copy_name" maxlength="60" placeholder="My workflow"></label>'
        buttons = ('<button name="action" value="save" type="submit">Save choices</button> '
                   '<button name="action" value="load" type="submit">Load profile</button> '
                   '<button name="action" value="copy" type="submit">Save as copy</button>'
                   + (' <button name="action" value="delete" type="submit">Delete this copy</button>'
                      if row["custom"] else ''))
        button = (f'<form class="profile-form" method="post" action="/profiles/apply">'
                  f'<input type="hidden" name="token" value="{esc(csrf)}">'
                  f'<input type="hidden" name="profile" value="{esc(row["id"])}">{model_table}'
                  f'<div class="profile-options">{orchestration}{preference}</div>'
                  f'<div class="profile-actions">{custom_name}{buttons}</div>{cad_controls(row, active)}</form>')
        comparisons = _comparison(esc, "Language models", row["text_modes"], model_info.get("text", {}),
                                  row["text_mode"], row["base"], row["prefer_ablit"])
        if row["image"]:
            comparisons += _comparison(esc, "Image generation", row["checkpoints"],
                                       model_info.get("image", {}), row["image_checkpoint"], row["base"])
            comparisons += _comparison(esc, "Image editing", row["image_edit_checkpoints"],
                                       model_info.get("image_edit", {}), row["image_edit_checkpoint"], row["base"])
        if row["video"]:
            comparisons += _comparison(esc, "Video generation", row["video_models"],
                                       model_info.get("video", {}), row["video_model"], row["base"])
        if row["asr_models"]:
            comparisons += _comparison(esc, "Transcription", row["asr_models"],
                                       model_info.get("asr", {}), row["asr_model"], row["base"])
        if row["tts_models"]:
            comparisons += _comparison(esc, "Speech generation", row["tts_models"],
                                       model_info.get("tts", {}), row["tts_model"], row["base"])
        cards.append(f'<section class="profile-panel" id="profile-panel-{esc(row["id"])}" '
                     f'role="tabpanel" aria-labelledby="profile-tab-{esc(row["id"])}"'
                     f'{"" if row["id"] == selected_id else " hidden"}>'
                     f'<div class="eyebrow">{esc(state)}</div><h2>{esc(row["name"])}</h2>'
                     f'<p>{esc(row["use"])}</p><p>Language model: {esc(row["text_mode"])} via '
                     '<code>local-llm-api</code>. PDF/OCR and audio run as queued CPU work. '
                     f'Image generation: {"queued on ComfyUI" if row["image_checkpoint"] else "not configured"}. '
                     f'Object removal: {"available" if row["image_edit_checkpoint"] else "install an inpainting checkpoint"}. '
                     f'Video: {esc(row["video_model"] or "not configured")}. '
                     f'Transcription: Whisper {esc(row["asr_model"])}. '
                     f'Speech: {esc(row["tts_model"])}.</p><p>{esc(row["reason"])}</p>{button}'
                     f'{comparisons}<p><a href="/models">Download or uninstall models</a> · '
                     '<a href="/benchmarks">Compare benchmarks</a></p></section>')
    current = (f'Active profile: {esc(active["name"])}; language model: {esc(active["text_mode"])}.'
               if active else 'No multimodal profile is active.')
    if active and active.get("video_model"):
        names = [esc(item["name"]) for item in active.get("loras", {}).get("video", []) if item.get("enabled")]
        current += f' Active video model: {esc(active["video_model"])}. Video adapters: {", ".join(names) or "none"}.'
    planner_install = ('' if planner_installed else
                       f'<form method="post" action="/models/install"><input type="hidden" name="token" value="{esc(csrf)}">'
                       '<input type="hidden" name="candidate" value="qwen3-06b-planner">'
                       '<button type="submit">Download and install CPU planner</button></form>')
    body = ('<section class="card"><div class="eyebrow">MULTIMODAL PROFILES</div><h1>Task profiles</h1>'
            f'<p>{current}</p><p>Detected hardware: {esc(hardware.get("gpu") or "CPU only")}; '
            f'{esc(hardware.get("ram_gib"))} GiB RAM. Profiles choose installed models and worker settings; '
            'they do not download a language or image model.</p><p>Clients continue using the same '
            'OpenAI compatible base URL and <code>local-llm-api</code> for text. '
            'Each profile can assign installed image, video, and transcription models; the selected language model '
            'handles chat, coding, and document analysis. Speech generation can use built-in eSpeak NG or a Piper voice; '
            'the selected Piper voice downloads on first use. Image and video jobs automatically load ComfyUI on the GPU '
            'and restore the language model afterward. Document, audio, image, and video tasks also have dedicated '
            'paths at the same API base URL.</p>'
            f'<p>CPU planner: <strong>{esc(planner_state)}</strong>. Enable automatic handoff on a profile and '
            'press <strong>Load profile</strong>. The planner handles short chat, the selected language model '
            'handles complex text, and supported media requests queue a worker job. Quick PDF/OCR/transcription '
            'results feed the specialist; binary media returns a job ID to retrieve with the same API key. '
            'Streaming text and tool-calling requests remain '
            f'OpenAI compatible. This is one-step routing, not an autonomous multi-step agent.</p>{planner_install}'
            '<p><a href="/models">Find image and video models</a> · '
            '<a href="/image-edit">Open image editor</a> · <a href="/">Back to switcher</a></p></section>')
    def status_cell(item):
        if item["status"] == "failed":
            details = ('<p><strong>Reason:</strong> ' +
                       esc(item.get("error") or "No error detail was recorded for this job.") + '</p>')
            for key, label in (("source_url", "Model source"), ("download_url", "Attempted download URL")):
                url = item.get(key)
                if url:
                    parsed = urllib.parse.urlsplit(url)
                    if parsed.scheme == "https" and parsed.hostname in ("huggingface.co", "civitai.com"):
                        details += f'<p><strong>{label}:</strong> <a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{esc(url)}</a></p>'
            if item.get("filename"):
                details += '<p><strong>File:</strong> ' + esc(item["filename"]) + '</p>'
            return '<details><summary>Failed</summary>' + details + '</details>'
        return esc(item["status"])
    queue = ('<style>.recent-jobs .table-wrap{overflow-x:auto}.recent-jobs table{min-width:46rem}'
             '.recent-jobs td:nth-child(3),.recent-jobs td:nth-child(5){overflow-wrap:anywhere}'
             '.recent-jobs td details{margin:0}.recent-jobs td details p{max-width:34rem;white-space:normal}</style>'
             '<section class="card recent-jobs" data-recent-jobs><h2>Recent jobs</h2>'
             '<p>Completed, failed, and cancelled task jobs and model downloads. Click <strong>Failed</strong> to see '
             'the recorded reason. Task results remain available through the authenticated API job URL; private jobs '
             'are omitted from history.</p><div class="table-wrap"><table><thead><tr><th>Submitted UTC</th>'
             '<th>Source</th><th>Job</th><th>Status</th><th>Stage</th></tr></thead><tbody data-recent-rows>' +
            "".join(f'<tr data-recent-id="{esc(item["id"])}"><td>{esc(item["created_at"])}</td><td>{esc(item["source"])}</td>'
                     f'<td>{esc(item["name"])}</td><td>{status_cell(item)}</td>'
                     f'<td>{esc(item["stage"])}</td></tr>' for item in jobs) +
             ('' if jobs else '<tr><td colspan="5">No recent jobs.</td></tr>') +
             '</tbody></table></div></section>')
    tabs = "".join(
        f'<button type="button" role="tab" id="profile-tab-{esc(row["id"])}" '
        f'aria-controls="profile-panel-{esc(row["id"])}" '
        f'aria-selected="{str(row["id"] == selected_id).lower()}" '
        f'tabindex="{0 if row["id"] == selected_id else -1}" '
        f'data-profile-tab="{esc(row["id"])}">{esc(row["name"])}</button>'
        for row in rows)
    tab_script = '<script src="/assets/operation_poll.js?v=profiles-4" defer></script>'
    tab_style = '''<style>.profile-tab-list{display:flex;gap:.45rem;overflow-x:auto;padding:.25rem 0 .8rem;
      border-bottom:1px solid #3b5558}.profile-tab-list button{flex:0 0 auto;background:#203438;color:#d9e8e4;
      border:1px solid #49636a}.profile-tab-list button[aria-selected="true"]{background:#e9b977;
      color:#172126;border-color:#f5ce96}.profile-panel[hidden]{display:none}.profile-panel h2{margin-top:1.2rem}
      </style>'''
    profile_card = (f'<section class="card profile-tabs-card">{tab_style}'
                    f'<div class="profile-tab-list" role="tablist" aria-label="Task profile">{tabs}</div>'
                    + "".join(cards) + tab_script + '</section>') if rows else ""
    return shell("Multimodal profiles", body + profile_card + live_queue_card(live_jobs, csrf, queue_error) + queue)
