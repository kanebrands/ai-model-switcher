# Architecture

```mermaid
flowchart LR
    Agent[API clients] --> Nginx[Nginx :8080]
    Browser[Operator browser] --> Nginx
    Nginx --> Gateway[Fairness gateway]
    Gateway --> Controller[Switcher controller]
    Gateway --> Engine[Active vLLM, llama.cpp, or Strata model]
    Gateway --> Jobs[Persistent multimodal job service]
    Jobs --> CPU[PDF OCR and audio workers]
    Jobs --> ComfyUI
    Jobs --> Controller
    Controller --> Docker[Docker socket]
    Docker --> Engine
    Nginx --> WebUI[Open WebUI :3000]
    Nginx --> Controller
    Nginx --> ComfyUI[ComfyUI :8188]
    Controller --> Database[(Benchmark and settings SQLite DB)]
    Gateway --> Database
    Jobs --> JobDB[(Task SQLite DB and artifacts)]
```

Nginx exposes the LAN ports and protects the switcher and ComfyUI with Basic Auth. The API gateway checks a client key, applies the configured rate and concurrency limits, and streams accepted requests to the active model. It asks the controller which model backend is active. The controller manages containers through the Docker socket and stores benchmarks, installed-model metadata, client-key hashes, and tuning status in SQLite. The gateway writes per-key request timing and engine-reported token counts to the same database; it does not store API keys, prompts, or responses in usage records. A selected key's usage page aggregates that history into time buckets and charts.

For supported single-file GGUF families, a model installed through Find models can run under llama.cpp or Strata. The verified Qwen4-35B-A3B native pack is Strata-only and includes the required PLE tables and tokenizer files. Supported Safetensors and selected installer models use vLLM. The home page filters models by the selected engine. The controller keeps one engine active, stages a replacement container, checks its model endpoint, and restores the prior container if startup fails. The gateway maps Strata's internal model ID to the installed model's public ID and `local-llm-api`. Strata's model preparation files stay in a per-model directory under the model cache. The Strata updater compares GPU-specific GHCR image digests, stores the selected immutable digest in SQLite, and replaces an active Strata container with readiness checking and rollback. The vLLM updater compares the platform-matched Docker Hub image digest, updates its local image, and checks a restarted installer model before committing. Engine metrics are read over the internal Docker network and displayed between the GPU graph and API usage; benchmark snapshots record the engine used for each run.

Open WebUI connects to the API through Nginx. The installer offers CPU inference without a GPU and adds GPU profiles only when compatible hardware is detected. It records selected model IDs in `.env`, downloads only those model files, and creates their containers; one selected text or vision model starts initially. The switcher can search Hugging Face for single or sharded GGUF and standard Safetensors repositories. It verifies complete weight sets and checksums before creating a stopped llama.cpp or vLLM container. The controller detects NVIDIA through its container runtime probe and AMD/Intel render devices through host sysfs. GGUF uses CUDA, Vulkan, or CPU; Safetensors uses CUDA or CPU. A saved GPU + RAM preference, enabled by default, uses a conservative RAM/VRAM budget to select hybrid placement for new installs; vLLM receives a weight offload limit and llama.cpp uses automatic layer placement. Memory estimates can be overridden explicitly, while disk capacity, file integrity, and runtime support remain required. ComfyUI is an optional, separate GPU workload. The switcher stops conflicting workloads when changing the active model. Most data stays outside the source tree: model caches and media are host directories, Open WebUI has a Docker volume, and the SQLite database sits in the installed `gpu_control/results` directory.

An optional host-specific HTTPS listener can be included in Nginx for a restricted client such as a mail service. Its certificates, allowlist, and credentials are local configuration and are not included in this repository.

With the optional multimodal worker enabled, the gateway sends task-specific routes to a persistent SQLite queue. It forwards a trusted client ID after authenticating each API key; job status and artifacts are scoped to that ID. A CPU worker extracts PDF text, runs Tesseract OCR, transcribes selected Whisper models, and synthesizes speech. For object removal, Grounding DINO locates the named object and SAM builds its mask before a GPU lease is taken. The GPU worker reserves the GPU through the controller, submits an image, inpainting, or supported Wan 2.1 video workflow to ComfyUI, collects the artifact, releases the GPU, waits for the previous language model to become ready, and marks the job complete. The controller persists GPU leases so a worker restart does not lose the prior model. See [Multimodal task profiles](MULTIMODAL.md) for API paths and limits.

Private multimodal requests use a separate in-memory job store. The worker's `/tmp` is tmpfs. The private ComfyUI adapter uses custom in-memory input/output nodes and removes its ComfyUI prompt-history entry after retrieving the result. The browser image editor uses a tab-scoped result URL and removes the private server result after fetching it. No private request body or artifact is written into the switcher's SQLite queue or artifact directory.
