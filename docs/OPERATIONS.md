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

The home page shows the currently running engine below **Active workload**. Under **Choose a workload → Language model**, choose **Inference engine** first; **LLM model and saved context** then lists only compatible installed models. Click **Use selected model and engine**. An engine choice also appears on installed model rows under **Find models → Language**. vLLM is separate from Strata: the former serves the installer vLLM models and supported Safetensors repositories; llama.cpp serves GGUF; Strata is selectable for recognized switcher-installed single-file GGUF families and verified Qwen4 native packs when the GPU is supported. Inkling requires a documented GSQ-RCO-IQ3_S or UD-Q4_K_XL GGUF (an NVFP4 GGUF is not offered). The switcher downloads the Strata image when first selected, loads the verified model files through a read-only mount, and waits for `/v1/models`; if loading fails, it restores the previous engine and workload. Family recognition does not guarantee that a particular third-party quantization or finetune will load. The public model ID and `local-llm-api` remain stable. Built-in installer models, sharded GGUF, and Safetensors keep their existing engine. Strata context uses the same tested context presets as other installed models; a failed readiness test restores the previous container. Strata parallel slots are carried over from the saved model configuration and are not changed by the slot tuner.

The home page shows metrics for the active llama.cpp, Strata, or vLLM engine between the GPU graph and API-key usage. It updates without reloading the page. Metrics are reported by the engine and reset when its process restarts; they are separate from the gateway's per-key usage history. The benchmark table shows the engine under each model and averages repeated runs only within the same model and engine. Historical runs whose container image cannot identify an engine appear as Unknown.

**Find models → System** has separate llama.cpp, Strata, and vLLM update controls. The llama.cpp check covers its CUDA 13 image regardless of the active workload. The Strata check compares the selected image for the detected GPU with Strata's published `latest-<GPU flavor>` image. When an update exists, click **Update Strata**. The switcher pulls the exact image digest, restarts an active Strata model, checks `/v1/models`, and restores the previous container if loading fails. Model files and Strata preparation data remain mounted outside the container. Stopped Strata models move to the saved image digest when next activated. If no model uses Strata yet, the button instead says **Download latest Strata image** and load testing waits for the first compatible model activation. The vLLM check targets the official NVIDIA CUDA image on a detected NVIDIA host, or the CPU image otherwise. Applying it updates the locally tagged image, recreates installed vLLM installer services, verifies an active one, and restores its previous image if readiness fails. Switcher-installed Safetensors models use the new vLLM image when next activated after switching away. The card shows check and update status; a failed job records its error. ComfyUI updates remain separate.

Language recommendations, Hugging Face search results, discoveries, and installed model rows show compatible text engines with an **installed** or **downloads on use** indicator. This is a family, file-format, hardware, and local-image check, not a successful model load test. Image, inpainting, and video rows identify ComfyUI; transcription and speech rows identify their CPU worker.

On **Find models → Language**, search by model name, publisher, or exact Hugging Face repository and select **Compatible engine**. Choose Strata with an empty search box to browse recognized GGUF families and Qwen4 native packs on supported hardware; add `Qwen` or `unsloth` to narrow those results. For the native model, search `strata-engine/Qwen4-35B-A3B-Strata` and choose Compact, Balanced, or Ultra. The pack, required Q4 and Q8 PLE tables, and tokenizer files download together and are verified against the pinned Hub revision. Strata selects one table at startup based on available RAM; the Balanced download is about 56 GB because both are retained for reliable starts after hardware changes. Other engine filters require a search term. Broad Strata searches inspect up to 120 popular matching repositories and display up to 200 verified variants in pages of 25. The filter indicates likely switcher compatibility, not a guaranteed successful model load; activate and test an installed model to confirm it.

On **Image**, **Inpainting**, and **Video**, search Hugging Face by name or paste an exact repository URL. A name search shows up to four files per repository and an exact search shows up to twelve. Expand the excluded repositories to see why files were skipped. Use **Find base files** to check the publisher reference or **Download and install base** for a suggested family match. Enable [LoRA adapters](MULTIMODAL.md#lora-adapters) in Task profiles. Each tab also has a separate Civitai search.

**Transcription** and **Speech** search the supported Whisper and Piper catalogs. Try `Whisper small` or `Piper lessac`. You can also install directly from the supported audio list.

Download rows update in place. If a transfer fails, check the row for the error before retrying. Hugging Face media downloads show progress per file and retry a failed size or checksum check once from the pinned revision. The switcher verifies the replacement before installation.

To add a text model, open **Find models → Language → Search a specific Hugging Face model**. Enter a name such as `Qwen3`, an exact `owner/repository` ID, or its `https://huggingface.co/owner/repository` URL. Review the variant type, total download size, proposed runtime, and fit status; click **Install**. Search results are separate from the curated top ten and recent-release list. Single GGUF files and complete GGUF shard sets have LFS SHA256 verification per weight. Safetensors repositories include the standard configuration, tokenizer, index, and weight files pinned to one Hub commit; LFS files have SHA256 verification. Small Git metadata files are commit-pinned and size-checked. Gated repositories, separate vision projectors, and model-specific Python code are excluded. Multimodal models may still need extra assets and image input is not guaranteed.

You can choose additional text or ComfyUI model downloads while one is running. Each type has its own first-in, first-out queue; the page shows queued and running stages. The queue is in the controller process, so a controller restart marks unfinished jobs interrupted and you must request those downloads again. The page no longer reloads every five seconds: a small status line updates without moving forms or scroll position. When work finishes, click **Show updated results** to refresh the tables once.

Discovered candidates use an internal `discovered-...` ID so the switcher can distinguish repositories and variants. The installed-model table now shows the repository model name as its main label; new installations receive a readable API ID such as `local-inkling-2-mini-q4-k-m`. Older API IDs are kept so existing clients continue working. For an inactive installed model, use **Change API ID** to replace an older ID explicitly; update Open WebUI and other API clients afterward. Previously recorded benchmarks keep their original model labels.

To remove a text model installed through **Find models**, switch to a different workload, open **Language → Installed Hugging Face models**, expand **Uninstall model**, check **Delete this model and its downloaded files**, and click **Delete model and files**. The switcher removes its managed model files and serving container, then clears its installation record. It keeps benchmark history. The active model cannot be removed. Image, Inpainting, and Video tabs can uninstall primary model files downloaded after media ownership tracking was added. Switch the active profile away first; shared encoders and VAEs stay in place. Civitai installations can be removed from their role tab after checksum verification. Manually added and older media files without ownership records need manual review.

The **GPU + system RAM** option on Find models defaults to enabled. It is a saved preference for new installations. When weights are estimated to exceed GPU memory, llama.cpp can keep some GGUF layers in RAM and vLLM receives a calculated `--cpu-offload-gb` value for NVIDIA Safetensors. The switcher reserves a portion of RAM for the host and a portion of VRAM for serving, then shows an estimated RAM requirement beside assisted candidates. Disabling the option selects CPU inference for models estimated too large for VRAM. Existing installed models retain their current settings until you click **Apply saved preference** on their row. A running model is restarted and checked; a failure restores its previous container. A stopped model is staged and checked when activated. RAM and VRAM are not merged into one pool: loading can fail and inference can slow substantially across the GPU bus. Run a benchmark after activating an assisted model.

**Try anyway** permits a model whose estimated memory use exceeds the detected RAM or VRAM. It does not bypass disk space, checksum, file completeness, or runtime checks. A successful install means files were verified and a stopped container was created; activate the model to test whether its architecture, quantization, and context actually load. For AMD/Intel, GGUF uses the Vulkan image when a render device is detected; Safetensors uses CPU vLLM. A newer vLLM image may support more architectures; use its own update control on the System tab.

Hugging Face downloads keep partial files under the model cache's `gguf/.catalog_downloads/<candidate ID>/` directory. Retrying the same candidate resumes a partial file using an HTTP byte range and skips files already at the expected size; each file is checked against the published size and SHA256 before installation. Transient transfer errors are retried. The downloader has no small container memory cap, so filesystem cache used during large writes cannot kill it at 512 MiB. A failed job on **Find models** records the container exit code, out-of-memory state, and final log lines before the container is removed.

If the memory estimate is exceeded, check **Try anyway** on that row before installing. This bypasses the 4 GiB serving-memory reserve; it does not bypass disk capacity or SHA256 verification. The model may fail to load, use swap, or run slowly. Installation downloads the file and creates a stopped container; activate it from the switcher home page and test `/v1/models` and a real request. Recheck the search after a hardware change because fit labels reflect the most recent search. On a CPU-only host, rerun the installer with a new `AI_MODEL_SELECTION` to change its built-in CPU models.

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

**Find models → System → Model engine updates** shows registry checks, the last successful switcher update, and the latest attempt for each engine in UTC. A blank time means no recorded event. The page polls while work is active. If the controller restarts, a Docker helper can finish independently. Its reported finish time does not establish model readiness. Check available space on the Docker filesystem before large updates, even when weights live on a different volume.
