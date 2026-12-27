# Architecture

```mermaid
flowchart LR
    Agent[API clients] --> Nginx[Nginx :8080]
    Browser[Operator browser] --> Nginx
    Nginx --> Gateway[Fairness gateway]
    Gateway --> Controller[Switcher controller]
    Gateway --> Engine["Active language engine: llama.cpp, Gufo, Strata, vLLM or Basalt"]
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

Nginx exposes the LAN ports and protects the switcher and ComfyUI with Basic Auth. The gateway authenticates each API key, applies rate and concurrency limits, asks the controller for the active backend and forwards the request. The shared SQLite database holds client-key hashes, per-key request timings, token counts, model records, benchmark history and tuning state. Usage charts aggregate counters across keys or by key without storing request bodies.

The [engine matrix](OPERATIONS.md#language-engines) describes supported formats. The controller stages replacements through Docker, verifies readiness, and keeps the old container for rollback during an engine change. Strata maps its internal model name to the installed alias. Gufo receives that alias directly, uses an internal port and checks readiness through `/ready` and `/v1/models`. Clients can follow the active specialist with `local-llm-api`. Benchmark runs record the engine. Live engine counters are available for llama.cpp, Gufo, Strata and vLLM.

Open WebUI connects through Nginx. The installer records explicit CPU or NVIDIA preset choices in `.env`. The switcher probes NVIDIA through its runtime and reads host sysfs for AMD and Intel render devices. For Gufo, KFD topology identifies the render device by minor number and GPU target. The fit calculation counts integrated GPU and CPU memory once. The switcher checks model manifests before creating serving containers. Model files and media live in host directories, Open WebUI data in a Docker volume and controller state in `gpu_control/results`.

An optional host-specific HTTPS listener can be included in Nginx for a restricted client such as a mail service. Its certificates, allowlist, and credentials are local configuration and are not included in this repository.

With the optional multimodal worker enabled, the gateway sends task-specific routes to a persistent SQLite queue. It forwards a trusted client ID after authenticating each API key; job status and artifacts are scoped to that ID. A CPU worker extracts PDF text, runs Tesseract OCR, transcribes selected Whisper models, and synthesizes speech. For object removal, Grounding DINO locates the named object and SAM builds its mask before a GPU lease is taken. The GPU worker reserves the GPU through the controller, submits an image, inpainting, or supported Wan 2.1 or MiniMax H3 video workflow to ComfyUI, collects the artifact, releases the GPU, waits for the previous language model to become ready, and marks the job complete. The controller persists GPU leases so a worker restart does not lose the prior model. See [Multimodal task profiles](MULTIMODAL.md) for API paths and limits.

Private multimodal requests use a separate in-memory job store. The worker's `/tmp` is tmpfs. The private ComfyUI adapter uses custom in-memory input/output nodes and removes its ComfyUI prompt-history entry after retrieving the result. The browser image editor uses a tab-scoped result URL and removes the private server result after fetching it. No private request body or artifact is written into the switcher's SQLite queue or artifact directory.
