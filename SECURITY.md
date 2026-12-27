# Security and private data

The repository contains source code and example configuration only. Do not commit the generated `~/ai_setup/.env`, `.htpasswd`, TLS certificates or private keys, model files, ComfyUI inputs/outputs, benchmark databases, WebUI data, logs, or backups. `.gitignore` excludes common copies of these, but review `git status` before every push.

The installer generates API, WebUI, terminal, switcher, and CSRF secrets on the Ubuntu host. Retrieve them with `~/ai_setup/ai-control.sh` only when needed; do not paste them into issues, logs, or commits. The API gateway stores newly created client keys as hashes and displays each full key only once. Revoke a lost key in **Client sharing**.

The default API URL uses HTTP on a private LAN address. Bearer keys sent through HTTP are visible to anyone able to observe that traffic. If access is needed beyond a trusted LAN, place a properly configured HTTPS reverse proxy in front of the API and restrict firewall access. Do not expose the switcher, ComfyUI, Docker socket, or model backends directly to the internet.

The [language engines](docs/OPERATIONS.md#language-engines) are llama.cpp, Gufo, Strata, vLLM and Basalt. Keep backend ports internal. Gufo ignores API keys, so publishing its port directly would bypass gateway authentication and client limits. Restrict access to the internal Docker network to trusted services.

Hugging Face language downloads support single and sharded GGUF, native Strata packs, Basalt packs and supported Safetensors snapshots. The controller pins a repository revision, checks weight hashes and validates metadata sizes. It excludes custom repository Python code. Checksums verify the download against its source. Choose publishers you trust. The optional memory override can exhaust available memory and does not bypass disk or integrity checks.

Keep Civitai download credentials out of shared logs and backups intended for distribution. Private media jobs use temporary in-memory storage. Review [private mode limitations](docs/MULTIMODAL.md#task-api) before using sensitive inputs.

The controller has access to the Docker socket so it can switch and update containers. Treat access to the switcher as administrative access to this host. Use the generated Basic Auth password and restrict network access to trusted operators.

If a credential is accidentally committed, revoke or rotate it on the Ubuntu host and remove it from the Git history. Making a repository private does not make committed secrets safe.
