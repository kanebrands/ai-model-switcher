"""Bounded chat routing for an opt-in CPU planner and existing task workers."""
import base64
import binascii
import json
import re
from pathlib import Path
import urllib.request


PLANNER_MODEL = "local-planner"
TASKS = {"small", "specialist"}
MEDIA = {
    "image": "/v1/images/generations", "image_edit": "/v1/images/edits",
    "ocr": "/v1/ocr", "pdf": "/v1/documents/parse",
    "transcription": "/v1/audio/transcriptions", "speech": "/v1/audio/speech",
    "video": "/v1/videos/generations",
}


def enabled_profile(path):
    try:
        profile = json.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError):
        return None
    return profile if isinstance(profile, dict) and profile.get("orchestration_enabled") is True else None


def _data_uri(value):
    if not isinstance(value, str) or not value.startswith("data:") or ";base64," not in value:
        raise ValueError("Attach local image, PDF, or audio data; remote URLs are not fetched")
    header, encoded = value.split(",", 1)
    mime = header[5:].split(";", 1)[0].lower()
    if mime not in ("image/png", "image/jpeg", "image/webp", "application/pdf",
                    "audio/wav", "audio/mpeg", "audio/mp4", "audio/webm"):
        raise ValueError("Unsupported attachment type")
    try:
        data = base64.b64decode(encoded, validate=True)
    except binascii.Error:
        raise ValueError("Invalid attachment encoding") from None
    if not 1 <= len(data) <= 16 * 1024 * 1024:
        raise ValueError("Attachment must be 1–16 MiB")
    return mime, base64.b64encode(data).decode("ascii")


def chat_input(body):
    """Take only the last user turn; never fetch arbitrary client-provided URLs."""
    messages = body.get("messages")
    if not isinstance(messages, list):
        raise ValueError("Chat messages must be a list")
    user = next((entry for entry in reversed(messages)
                 if isinstance(entry, dict) and entry.get("role") == "user"), None)
    if user is None:
        raise ValueError("A user message is required")
    content = user.get("content")
    texts, attachments = [], []
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind in ("text", "input_text") and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif kind == "image_url":
                value = part.get("image_url")
                attachments.append(_data_uri(value.get("url") if isinstance(value, dict) else value))
            elif kind in ("file", "input_file"):
                value = part.get("file") or part
                attachments.append(_data_uri(value.get("file_data") if isinstance(value, dict) else None))
            elif kind == "input_audio":
                value = part.get("input_audio") or {}
                if not isinstance(value, dict) or not isinstance(value.get("data"), str):
                    raise ValueError("Audio input must contain base64 data")
                fmt = value.get("format", "wav")
                attachments.append(_data_uri("data:audio/" + str(fmt) + ";base64," + value["data"]))
    else:
        raise ValueError("User content must be text or supported attachments")
    if len(attachments) > 1:
        raise ValueError("Orchestrated chat accepts one attachment per request")
    prompt = "\n".join(texts).strip()
    if len(prompt) > 4000:
        prompt = prompt[:4000]
    return prompt, attachments[0] if attachments else None


def obvious_task(prompt, attachment):
    lower = prompt.lower()
    if attachment:
        mime = attachment[0]
        if mime.startswith("image/"):
            if re.search(r"\b(ocr|read|extract|transcribe)\b.*\b(text|writing|words|image|photo)\b", lower):
                return "ocr"
            if re.search(r"\b(edit|remove|erase|delete|add|change|replace|retouch|touch up|airbrush|recolor)\b", lower):
                return "image_edit"
            raise ValueError("Image description requires a configured vision model; use the Image editor for edits or ask to read text")
        if mime == "application/pdf":
            return "pdf"
        if mime.startswith("audio/"):
            return "transcription"
    if re.search(r"\b(generate|create|draw|make)\b.*\b(image|picture|illustration|artwork|photo)\b", lower):
        return "image"
    if re.search(r"\b(generate|create|make)\b.*\b(video|clip|animation)\b", lower):
        return "video"
    if (re.search(r"\b(speak|say aloud|read aloud|synthesize speech)\b", lower) or
            re.search(r"\b(generate|create|make|produce|synthesize)\b.*\b(speech|spoken audio|voice audio)\b", lower)):
        return "speech"
    if re.search(r"\b(code|program|debug|refactor|implement|repository|algorithm)\b", lower):
        return "specialist"
    return None


def planner_decision(prompt, key, timeout=30):
    instruction = ("Classify the user's request for a local AI system. Reply with only JSON: "
                   '{"task":"small"} or {"task":"specialist"}. Use specialist for code, long analysis, '
                   "reasoning, media requests, or uncertainty. Use small only for short everyday conversation. "
                   "Do not execute the request.")
    body = {"model": PLANNER_MODEL, "messages": [{"role": "system", "content": instruction},
             {"role": "user", "content": prompt[:2000] + "\n/no_think"}], "temperature": 0, "max_tokens": 128,
            "stream": False}
    request = urllib.request.Request("http://planner:8080/v1/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        reply = json.load(response)["choices"][0]["message"]["content"]
    match = re.search(r'\{\s*"task"\s*:\s*"([a-z_]+)"\s*\}', reply or "")
    task = match.group(1) if match else None
    return task if task in TASKS else "specialist"


def small_chat(body):
    """Ask Qwen3 to answer directly instead of spending short replies on reasoning tokens."""
    updated = dict(body)
    messages = [dict(item) for item in body["messages"]]
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = content + "\n/no_think"
            elif isinstance(content, list):
                message["content"] = [*content, {"type": "text", "text": "/no_think"}]
            break
    updated["messages"] = messages
    return updated


def task_body(task, prompt, attachment, private=False):
    body = {"private": private}
    if task in ("image", "image_edit", "video"):
        body["prompt"] = prompt
    if task == "speech":
        spoken = re.search(r"\b(?:saying|speaking|reading)\s+[\"“]?(.+?)[\"”]?\s*$", prompt, re.I | re.S)
        body["input"] = spoken.group(1).strip() if spoken else prompt
    if task in ("image_edit", "ocr", "pdf", "transcription"):
        expected = {"image_edit": "image/", "ocr": "image/", "pdf": "application/pdf",
                    "transcription": "audio/"}[task]
        if attachment is None or not attachment[0].startswith(expected):
            raise ValueError("Attach the source file required for this task")
        body["data"] = attachment[1]
    if task in ("image", "video", "speech") and attachment:
        raise ValueError("This task does not accept an attachment through chat")
    if not prompt and task not in ("ocr", "pdf", "transcription"):
        raise ValueError("Describe the requested task")
    return body
