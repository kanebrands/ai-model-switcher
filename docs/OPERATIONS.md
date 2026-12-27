# Operations

## URLs and credentials

The installed `ai-control.sh` prints the configured switcher and ComfyUI URLs:

```bash
cd ~/ai_setup
./ai-control.sh switch-url
./ai-control.sh comfy-url
./ai-control.sh key
./ai-control.sh switch-password
```

Keep the API key and switcher password private. The switcher and ComfyUI Basic Auth username is `operator`.

Open **Coding harnesses** in the switcher for official install and local API setup links for Hermes Agent, OpenCode, Pi, Aider, Cline, and Goose. The page compares their strengths and tradeoffs. Install a harness on the machine where it will edit files; use a dedicated key from **Client sharing**, the API base URL shown on the switcher home page, and model ID `local-llm-api`.

## Switch models and workloads

Open the switcher URL and select one of the models chosen during installation. ComfyUI appears only if selected. One model workload runs at a time. The home page shows **Loading model** until the active model responds through `/v1/models`; only **Ready to use** gets a green badge. If the container exits, the page reports the failure. Status updates in place every few seconds. The home page also shows a copyable API base URL, its configured port, and stable model ID `local-llm-api`: use that ID in a harness to follow whichever language model is active. The full URL includes `AI_PORT` when it is customized. `/v1/models` advertises the stable ID alongside the underlying model ID once the model is ready. During switching or when ComfyUI is active, language model requests may fail until a language model becomes ready. A GPU/VRAM graph appears when a GPU workload is available. **Find models** lists compatible recommendations on GPU hosts and offers a specific Hugging Face model search on both GPU and CPU hosts. **Benchmarks** records results with timestamps and detected hardware details.

The **Context tuning** control offers preset sizes in a dropdown. It omits the current size and excludes values above a native limit when the running model reports one. These are valid tuner inputs, not guaranteed memory fits; the switcher restarts the model, checks readiness, saves successful settings, and attempts to restore the previous context if a test fails.

## Language engines

On the home page, choose **Inference engine**, select a compatible installed model, then click **Use selected model and engine**. The installed rows under **Find models → Language** also offer activation. Wait for **Ready to use**. Switching engines on the same files keeps the API ID and `local-llm-api`. If activation fails, the switcher attempts to restore the prior workload.

| Engine | Eligible files and hardware | Installation and updates |
| --- | --- | --- |
| llama.cpp | Single or complete sharded GGUF on CPU, NVIDIA CUDA or AMD/Intel Vulkan | Default for ordinary GGUF. System updater targets the CUDA 13 image. |
| [Gufo](#gufo-on-amd-ryzen-ai) | Six Unsloth GGUF variants on AMD Strix/Gorgon Point and Halo | The Gufo filter stages Gufo directly. The switcher pins version 0.45.0. No in-page updater. |
| Strata | Recognized single GGUF variants on supported NVIDIA, AMD or Intel GPUs. Native Qwen4 packs require supported NVIDIA or AMD hardware. | Select Strata on a compatible GGUF row or install a native pack. System checks the GPU-specific image. |
| vLLM | Supported Safetensors snapshots on NVIDIA or CPU and selected installer workloads | System checks the platform-specific image. Quantized architectures may require CUDA. |
| [Basalt](#gpu-support-and-basalt) | Version 2 `.basalt` packs on supported NVIDIA Blackwell systems | Build or update the image on System before installing a pack. |

Installer presets retain their assigned engine. For switcher downloads, **Compatible engines** lists the choices for that file and hardware. An installed image means Docker has the runtime available. A successful request confirms the model loads. Strata and Basalt keep their configured parallel slots. Gufo passes the saved context and session count to its text server.

The home page shows metrics for the active llama.cpp, Gufo, Strata, or vLLM engine between the GPU graph and API-key usage. It updates without reloading the page. Metrics are reported by the engine and reset when its process restarts; they are separate from the gateway's per-key usage history. The benchmark table shows the engine under each model and averages repeated runs only within the same model and engine. Historical runs whose container image cannot identify an engine appear as Unknown.

For a native Qwen4 pack, the switcher requests MTP on container creation when its own `.strata-data/<id>/` directory contains both an `enable-mtp` marker and the verified draft file at `Strata-data/models/qwen4-35b-a3b/Qwen4-35B-A3B-MTP.strata`. Verify the download against the installed Strata manifest before adding the marker. Removing the marker disables this setting at the next container recreation. A simple restart preserves the existing container environment. Confirm the active mode with `engine.drafting` in Strata’s JSON metrics.

**Update All** checks installed, compatible engines in parallel and applies available updates immediately. It covers llama.cpp CUDA 13, the selected Strata image, the host's vLLM variant and installed Basalt builds. Gufo stays pinned. Missing images are skipped. Allow disk space and bandwidth for simultaneous downloads and expect a brief service interruption if an active container restarts. Wait for benchmarks, tuning and downloads to finish first.

The activity table shows individual stages. The latest batch summary lasts until the next batch or controller restart. A failed engine leaves other successes intact. Review its error and retry individually.

**Find models → System → Model engine updates** provides checks for llama.cpp, Strata, vLLM and Basalt. Strata checks the active model after replacement and reverts on startup failure. Stopped Strata models use the saved image on their next activation. vLLM checks active installer workloads after recreation. Switcher-installed Safetensors models pick up the updated image on their next activation after switching away. Gufo displays its pinned image on compatible hosts. ComfyUI updates are separate.

Language recommendations, Hugging Face search results, discoveries, and installed model rows show compatible text engines with an **installed** or **downloads on use** indicator. This is a family, file-format, hardware, and local-image check, not a successful model load test. Image, inpainting, and video rows identify ComfyUI; transcription and speech rows identify their CPU worker.

### Search by engine

Search **Find models → Language** by name, publisher, exact Hugging Face repository ID or repository URL. Leave the query blank to browse **Gufo**, **Strata** or **Basalt**. **Any engine**, **llama.cpp** and **vLLM** require a query.

- On eligible Ryzen AI hosts, **Any engine** prioritizes matching Gufo variants before limiting broad results per repository. Select **Gufo** to restrict results to supported variants and install with Gufo. Try `Qwen4 Q8` or `Inkling`.
- **Strata** recognizes selected GGUF families. For Inkling choose GSQ-RCO-IQ3_S or UD-Q4_K_XL. For native packs search `strata-engine/Qwen4-35B-A3B-Strata` and choose Compact, Balanced or Ultra. The download includes both PLE tables and tokenizer files. Strata chooses a table at startup. These packs cannot run in Gufo.
- **Basalt** searches version 2 pack candidates. The installer checks the actual pack header after download. See [hardware and build requirements](#gpu-support-and-basalt).

On **Image**, **Inpainting**, and **Video**, search Hugging Face by name or paste an exact repository URL. A name search shows up to four files per repository and an exact search shows up to twelve. Expand the excluded repositories to see why files were skipped. Use **Find base files** to check the publisher reference or **Download and install base** for a suggested family match. Enable [LoRA adapters](MULTIMODAL.md#lora-adapters) in Task profiles. Each tab also has a separate Civitai search.

**Transcription** and **Speech** search the supported Whisper and Piper catalogs. Try `Whisper small` or `Piper lessac`. You can also install directly from the supported audio list.

Download rows update in place. If a transfer fails, check the row for the error before retrying. Hugging Face media downloads show progress per file and retry a failed size or checksum check once from the pinned revision. The switcher verifies the replacement before installation.

Review the file list, size, runtime and memory estimate, then click **Install**. Language search is separate from recommendations and recent releases. The downloader pins the Hub revision and checks weight hashes for each file, including every shard. Small Git metadata files are size-checked against that revision. Gated repositories, separate vision projectors and custom repository Python code are excluded.

You can choose additional text or ComfyUI model downloads while one is running. Each type has its own first-in, first-out queue; the page shows queued and running stages. The queue is in the controller process, so a controller restart marks unfinished jobs interrupted and you must request those downloads again. The page no longer reloads every five seconds: a small status line updates without moving forms or scroll position. When work finishes, click **Show updated results** to refresh the tables once.

Discovered candidates use an internal `discovered-...` ID so the switcher can distinguish repositories and variants. The installed-model table now shows the repository model name as its main label; new installations receive a readable API ID such as `local-inkling-2-mini-q4-k-m`. Older API IDs are kept so existing clients continue working. For an inactive installed model, use **Change API ID** to replace an older ID explicitly; update Open WebUI and other API clients afterward. Previously recorded benchmarks keep their original model labels.

To remove a text model installed through **Find models**, switch to a different workload, open **Language → Installed Hugging Face models**, expand **Uninstall model**, check **Delete this model and its downloaded files**, and click **Delete model and files**. The switcher removes its managed model files and serving container, then clears its installation record. It keeps benchmark history. The active model cannot be removed. Image, Inpainting, and Video tabs can uninstall primary model files downloaded after media ownership tracking was added. Switch the active profile away first; shared encoders and VAEs stay in place. Civitai installations can be removed from their role tab after checksum verification. Manually added and older media files without ownership records need manual review.

The **GPU + system RAM** option on Find models defaults to enabled. It is a saved preference for new installations. When weights are estimated to exceed GPU memory, llama.cpp can keep some GGUF layers in RAM and vLLM receives a calculated `--cpu-offload-gb` value for NVIDIA Safetensors. The switcher reserves a portion of RAM for the host and a portion of VRAM for serving, then shows an estimated RAM requirement beside assisted candidates. Disabling the option selects CPU inference for models estimated too large for VRAM. Existing installed models retain their current settings until you click **Apply saved preference** on their row. A running model is restarted and checked; a failure restores its previous container. A stopped model is staged and checked when activated. RAM and VRAM are not merged into one pool: loading can fail and inference can slow substantially across the GPU bus. Run a benchmark after activating an assisted model.

**Try anyway** overrides the memory estimate only. Disk, completeness, checksum and runtime checks still apply. On supported AMD Ryzen AI systems the GPU shares physical RAM with the CPU. The fit calculation counts this memory once. Gufo and Basalt manage their own placement. The hybrid preference applies to supported llama.cpp and vLLM downloads.

Hugging Face downloads keep partial files under the model cache's `gguf/.catalog_downloads/<candidate ID>/` directory. Retrying the same candidate resumes a partial file using an HTTP byte range and skips files already at the expected size; each file is checked against the published size and SHA256 before installation. Transient transfer errors are retried. The downloader has no small container memory cap, so filesystem cache used during large writes cannot kill it at 512 MiB. A failed job on **Find models** records the container exit code, out-of-memory state, and final log lines before the container is removed.

After a hardware change, rescan and repeat the search. Activate the installed model and test both `/v1/models` and a real request. A successful download alone does not verify inference.

Use **Client sharing** to create a key for each agent and adjust per-client request rate, burst, active and queued requests, global limits, output length, and request size. The page explains each control. Save confirms the gateway loaded the new policy; failure restores the previous values. The original shared key remains valid, but all clients using it count as one client. The Client API keys table shows an initially collapsed usage row below every key, including revoked keys; open a row to see its compact stats. Cumulative usage across all keys remains visible below the table. Its single selected window applies to every row. The same all-key graphs appear below the home page GPU graph, where the window can be chosen independently. Token totals include only requests for which the engine reported usage. Rejected requests receive HTTP 429 and `Retry-After`.

Choose an amount from 1 to 90 and a unit of minutes, hours, or days above the Client API keys table to update all key rows and the cumulative totals together. The gateway records per-request timing and token counts reported by the active engine, including Chat Completions streaming usage. It never stores prompts, responses, or key values in usage history. If an endpoint omits token counts, the request is counted but its tokens are marked unmeasured; displayed totals are known counts, not estimates. Effective output tokens/s is total measured output divided by measured end-to-end request seconds. Revoked keys retain their previous usage history. The usage and GPU plots show UTC time markers, value markers, and a light grid.

The same page can test a new parallel generation-slot count. This restarts the active model, interrupts in-flight requests, waits for readiness, and saves the new count on success. A failed readiness test attempts to restore the old count and reports the result. Increasing a gateway concurrency limit alone does not add generation slots to a model server. Context tuning is a separate control; the switcher displays context values that completed its tuning checks.

## API check

```bash
cd ~/ai_setup
./ai-control.sh test
```

For an agent, use the API base URL shown at setup, `/v1`, a model ID returned by `/v1/models`, and either the existing key or a dedicated key from **Client sharing**. Vision requests can also use `/vision/v1` when the vision model is active. API compatibility depends on the selected serving engine and model; test each client's required endpoint and tool-calling behavior. CPU models can be significantly slower than GPU models, especially at larger contexts.

## Service checks and recovery

```bash
cd ~/ai_setup
./ai-control.sh status
./ai-control.sh web-test
./ai-control.sh logs
./ai-control.sh web-logs
./ai-control.sh media-logs
```

The script also has model-specific log commands; run `./ai-control.sh help` for the full list. `./ai-control.sh logs` follows the model chosen to start at installation; after a web switch, use the model-specific command. If a slot or context change fails, read its status on the switcher page before retrying. If an engine or Open WebUI update fails, inspect its status in the switcher and the corresponding service logs. Keep the installation's `.env`, results database, Open WebUI volume, and media files in regular backups; repository source alone does not restore user data.

## GPU support and Basalt

Installer presets target NVIDIA CUDA or CPU. On AMD and Intel, expose the GPU to Ubuntu and check for a render node under /dev/dri. Use **Find models → System → Rescan hardware**, then install GGUF under **Language** for llama.cpp Vulkan. RX 9070 series cards with PCI ID 1002:7550 can also use Strata gfx120x for supported models with /dev/kfd. Some Intel Arc devices have Strata SYCL mappings. CUDA media presets and NVIDIA telemetry remain NVIDIA-specific. Check the engine and GPU use after switching hardware.

[Basalt](https://github.com/jesdga95/basalt) uses single version 2 .basalt packs. This integration targets Linux x86-64 with AVX2, NVIDIA GPU 0 with compute capability 12.0 and driver 580+. On **System**, check Basalt updates and build the release. Docker BuildKit needs GitHub access and disk space for CUDA compilation. The switcher runs basalt doctor before tagging the new image current. Existing models keep running until switched away and reactivated. Failed builds leave the current image in place.

On **Language**, choose Basalt and leave the query empty or narrow by filename, model or publisher. Broad searches inspect up to 100 matching repositories. Use an exact repository ID for other packs. The switcher checks file metadata, hardware, disk, checksum and pack header. Only a successful load establishes runtime compatibility. Activate the installed model on the dashboard. Initial context is 8,192 tokens with one slot. Use Context tuning to test larger windows.

Under **Coding harnesses**, OpenClaw uses Chat Completions, Codex CLI needs streaming Responses and Claude Code needs Anthropic Messages. Check the selected engine supports your client's protocol and tools.

## Engine activity

The activity table tracks registry checks, completed updates and the latest attempt in UTC for the four engines with update controls. A blank time means no recorded event. Docker helpers can finish independently after a controller restart. Verify readiness separately and check available space on the Docker filesystem before large updates, even when weights are stored elsewhere.

## Gufo on AMD Ryzen AI

The switcher runs Gufo 0.45.0 for text generation on Linux x86-64. It matches the AMD KFD topology to a DRM render node for Strix or Gorgon Point (`gfx1150`) and Halo (`gfx1151`). Follow [Gufo’s host preparation guide](https://github.com/gufo-org/gufo/blob/v0.45.0/docs/install/host.md) for kernel, firmware, GTT and locked memory. After a hardware change, use **Find models → System → Rescan hardware**. If Gufo is missing, check that the host exposes `/dev/kfd`, a matching `/dev/dri/renderD*` and the GPU topology under `/sys/class/kfd/kfd/topology/nodes`.

1. Under **Find models → Language**, select **Gufo** as the compatible engine. Search with an empty query to browse all supported targets or narrow by model or quantization.
2. Install a variant that leaves room for the operating system, context and concurrent sessions. CPU and integrated GPU share physical memory. Estimates cannot guarantee a successful load.
3. On the main page select **Gufo**, choose the model and click **Use selected model and engine**. Existing compatible downloads can switch between Gufo and llama.cpp without downloading the weights again. Wait for **Ready to use** before sending requests to `local-llm-api`.

| Unsloth GGUF | Supported variants | Files per variant |
| --- | --- | --- |
| Inkling 2 Mini | UD-Q4_K_XL | 1 |
| Qwen3.8 27B | UD-Q4_K_XL, UD-Q8_K_XL | 1 |
| Qwen4 35B-A3B | UD-Q4_K_XL, UD-Q8_K_XL | 2 |
| Qwen3.8 Flash-Next | UD-Q4_K_XL | 4 |

The switcher pulls the pinned [Gufo container](https://github.com/gufo-org/gufo/blob/v0.45.0/docs/install/container.md) on demand. It mounts the selected file or shard directory read-only and disables engine downloads and speculative drafting. The Strata native pack is a separate download. Gufo ignores API keys, so keep its port internal and use the switcher gateway. The home page aggregates engine counters across sessions. Benchmarks identify Gufo separately. Media jobs still use the existing workers.
