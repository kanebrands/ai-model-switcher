# AI Model Switcher

AI Model Switcher installs a local, OpenAI-compatible **text API**, Open WebUI, and a browser control panel on Ubuntu 24.04. Use the panel to find, install, switch, and benchmark models. The stable model ID `local-llm-api` points to the active language model, so clients do not need a new ID after a switch.

It runs on CPU-only systems and supports NVIDIA, AMD, and Intel GPUs where the selected engine is compatible. The installer detects hardware and asks which models to download; it does not download a default model.

## What you can do

- **Manage models:** Search Hugging Face for language and media models, search Civitai for image/video checkpoints, filter language search by compatible engine and model or publisher name, review hardware-aware recommendations, and install or remove supported models. The Find models page separates System, Language, Image, Inpainting, Video, Transcription, and Speech; System shows live engine activity and separate check and update times for llama.cpp, Strata, vLLM and Basalt.
- **Run task profiles:** Choose a language model and, where installed, image, inpainting, video, transcription, and speech models. An optional CPU planner routes short chat, complex text, and supported media requests. Configure [LoRA adapters](docs/MULTIMODAL.md#lora-adapters) separately for images, masked edits and video. Media work is queued; ComfyUI temporarily takes the GPU for image and video jobs, then restores the text model.
- **Create media and process documents:** Generate images from text or reference photos, edit uploaded images with a free-form prompt or mask, parse PDFs, run OCR, transcribe audio, synthesize speech, and render short videos with Wan 2.1 or MiniMax H3. The Image editor offers a private mode that does not retain prompts, uploads, or results in the switcher. [Task API and limits](docs/MULTIMODAL.md)
- **Operate and share:** See live GPU, active engine, and API-key usage. On the home page, choose the inference engine first to filter the installed model list; vLLM serves supported Safetensors models, llama.cpp serves GGUF, and Strata serves verified GGUF families plus the Qwen4-35B-A3B native pack. Set per-client limits, tune supported contexts, inspect queued work, and compare benchmarks by engine. The Coding harnesses page includes OpenClaw, Claude Code, and Codex CLI setup. [GPU support and Basalt installation](docs/OPERATIONS.md#gpu-support-and-basalt) cover Vulkan, ROCm, and Blackwell requirements.

## Screenshots

Captured from a running installation. Models, results, and available controls vary with installed workloads and hardware.

**Dashboard:** active workload, stable API ID, context controls, and live status.

![AI Model Switcher dashboard](docs/screenshots/dashboard.png)

**Find models:** recommendations show intended uses, estimated speed, context, and installation status.

![Hardware-aware model recommendations](docs/screenshots/find-models.png)

**Task profiles:** assign one installed model to each supported task.

![Task profile model selection table](docs/screenshots/task-profiles.png)

**Image editor:** generate from a prompt or reference images, then make prompt-guided edits.

![Image generation form with optional reference uploads](docs/screenshots/image-generation.png)

![Image editing form with prompt and optional mask](docs/screenshots/image-editing.png)

**Benchmarks and clients:** compare model runs and inspect usage for issued API keys.

![Model benchmark comparison](docs/screenshots/benchmarks.png)

![Client API key usage](docs/screenshots/client-sharing.png)

## Quick start

Copy `ai-setup.sh` to the Ubuntu host and run it as your normal user:

```bash
chmod +x ai-setup.sh
./ai-setup.sh
```

The installer may request a reboot after installing an NVIDIA driver. Rerun it afterward. It writes the stack to `~/ai_setup` by default and starts the first model you select. Downloads can require substantial disk space. See [Installation](docs/INSTALLATION.md) for unattended selection, storage paths, and upgrades.

| Service | Default URL |
| --- | --- |
| Text API | `http://HOST:8080/v1` |
| Open WebUI | `http://HOST:3000` |
| AI Model Switcher | `http://HOST:3001` |
| ComfyUI, when installed and active | `http://HOST:8188` |

Replace `HOST` with the Ubuntu host's LAN address. The switcher and ComfyUI use HTTP Basic authentication with username `operator`; get the password with `~/ai_setup/ai-control.sh switch-password`. Get the API key with `~/ai_setup/ai-control.sh key`, or create client-specific keys on the **Client sharing** page. The text API accepts `local-llm-api` as the model ID. Media job routes use the same API origin and key, but have asynchronous, switcher-specific responses; see [Multimodal tasks](docs/MULTIMODAL.md).

## More information

[Operations](docs/OPERATIONS.md) · [Architecture](docs/ARCHITECTURE.md) · [Development](docs/DEVELOPMENT.md) · [Security](SECURITY.md)

The generated `ai-setup.sh` is standalone. `ai-setup.base.sh` and `build_installer.py` produce it; the controller, gateway, Compose stack, and tests are also kept in this repository. The original NVIDIA deployment has been exercised on an RTX 3090. CPU, AMD/Intel Vulkan, and vLLM Safetensors paths have automated coverage but still need end-to-end testing on representative hardware.

To install the [Qwen4-35B-A3B Strata pack](https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata), search that exact repository on **Find models → Language** with the Strata filter. The verified pack, Q4 and Q8 lookup tables, and tokenizer files are downloaded together; each tier is a separate choice. Strata 0.2.28 or newer is required. Native packs use Strata only.
