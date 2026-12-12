"""Curated links to coding harnesses that can use a local API."""
import json

from benchmark_views import esc, shell


# These links point to project-maintained documentation, not third-party installers.
HARNESSES = (
    ("OpenClaw", "Personal assistant for messaging and automation",
     "Connects multiple channels to one local assistant and supports scheduled work.",
     "Requires a running gateway and careful permissions for connected channels and tools.",
     "https://docs.openclaw.ai/start/getting-started", "https://docs.openclaw.ai/start/onboarding-overview"),
    ("Claude Code", "Terminal coding with repository tools",
     "Interactive edits, shell commands and project instructions.",
     "Requires Anthropic Messages support or a translating gateway. Local model tool use varies.",
     "https://code.claude.com/docs/en/setup", "https://code.claude.com/docs/en/llm-gateway"),
    ("Codex CLI", "Repository edits, reviews and tests",
     "A local provider profile keeps the usual cloud configuration available.",
     "Requires streaming Responses with tool calls. Chat Completions alone is insufficient.",
     "https://developers.openai.com/codex/cli/", "https://developers.openai.com/codex/config-reference/"),
    ("Hermes Agent", "Persistent assistant across terminal and messaging channels",
     "Memory, skills, automation, and multiple execution backends.",
     "More setup and permission decisions than a focused coding tool; small local models may struggle with long tool loops.",
     "https://hermes-agent.nousresearch.com/docs/getting-started/quickstart",
     "https://hermes-agent.nousresearch.com/docs/user-guide/configuration"),
    ("OpenCode", "Terminal and IDE coding with model choice",
     "Agent workflows, file edits, and flexible custom providers in one interface.",
     "Custom models need explicit endpoint, limits, and capability settings; tool-call reliability depends on the model.",
     "https://opencode.ai/docs/", "https://opencode.ai/docs/providers/"),
    ("Pi", "Lean terminal coding agent and custom extensions",
     "Small core with read, write, edit, and shell tools; custom OpenAI-compatible models.",
     "Less guided setup; extensions can run code with the user's privileges, so review them before installation.",
     "https://github.com/earendil-works/pi/tree/main/packages/coding-agent",
     "https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/models.md"),
    ("Aider", "Focused edits in an existing Git repository",
     "Git-aware changes, readable diffs, and a low-overhead terminal workflow.",
     "Less suited to broad autonomous workflows; some local models fail to produce valid edits.",
     "https://aider.chat/docs/install.html", "https://aider.chat/docs/llms/openai-compat.html"),
    ("Cline", "Agentic coding inside VS Code",
     "Visual file review, checkpoints, and explicit approval controls.",
     "Multi-step runs can be slow on local models; tool use and context capacity matter.",
     "https://docs.cline.bot/getting-started/installing-cline",
     "https://docs.cline.bot/provider-config/openai-compatible"),
    ("Goose", "Extensible terminal or desktop agent",
     "Extensions and MCP tools support tasks beyond editing code.",
     "More moving parts than a minimal editor; requires reliable tool calling from the selected model.",
     "https://github.com/aaif-goose/goose",
     "https://github.com/aaif-goose/goose/blob/main/documentation/docs/getting-started/providers.md"),
)


def _link(url, label):
    return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(label)}</a>'


def opencode_config(api_base_url, context_tokens=4096):
    """Provide an instance-specific endpoint without embedding a key or model name."""
    context = max(4096, min(int(context_tokens or 4096), 262144))
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": "local-llm/local-llm-api",
        "providers": {
            "local-llm": {
                "name": "AI Model Switcher",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": api_base_url,
                    "apiKey": "{file:~/.config/opencode/local-llm-api-key}",
                },
                "models": {
                    "local-llm-api": {
                        "modelID": "local-llm-api",
                        "name": "Active local model",
                        "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
                        "limit": {"context": context, "output": min(8192, max(1024, context // 4))},
                    },
                },
            },
        },
    }


def index(api_base_url="http://YOUR-SWITCHER-HOST:YOUR-API-PORT/v1", context_tokens=4096):
    rows = "".join(
        f'<article class="card harness-card"><div><h2>{esc(name)}</h2><p class="harness-purpose">{esc(purpose)}</p></div>'
        f'<div><h3>Strengths</h3><p>{esc(strength)}</p><h3>Tradeoffs</h3><p>{esc(weakness)}</p></div>'
        f'<div class="harness-links">{_link(install, "Install guide")}{_link(connect, "Local API setup")}</div></article>'
        for name, purpose, strength, weakness, install, connect in HARNESSES
    )
    config = esc(json.dumps(opencode_config(api_base_url, context_tokens), indent=2))
    body = f'''<style>.harness-intro,.harness-config{{width:100%}}.harness-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}}.harness-card{{margin:0;display:flex;flex-direction:column;justify-content:space-between}}.harness-card h2{{margin:.1rem 0 .3rem}}.harness-card h3{{font-size:.8rem;letter-spacing:.12em;text-transform:uppercase;color:#e9bc82;margin:1rem 0 .2rem}}.harness-card p{{margin:.2rem 0}}.harness-purpose{{color:#b8d0ca}}.harness-links{{display:flex;flex-wrap:wrap;gap:.65rem;margin-top:1.2rem}}.harness-links a{{padding:.5rem .75rem;border:1px solid #52706c;border-radius:.55rem;text-decoration:none;background:#203438}}.harness-config pre{{overflow-x:auto;font-size:.84rem}}@media(max-width:800px){{.harness-grid{{grid-template-columns:1fr}}}}</style>
<section class="card harness-intro"><h2>Connect a harness to this server</h2><ol><li>Install the harness on the computer where it should edit files. These links do not install software on the switcher host.</li><li>Use the API base <code>{esc(api_base_url)}</code> and a dedicated key from <a href="/sharing">Client sharing</a>.</li><li>Use stable model ID <code>local-llm-api</code> so the harness follows the active language model without changing its configuration.</li><li>Choose an OpenAI-compatible <strong>Chat Completions</strong> provider where offered. Test a read, a file edit, and a tool call before allowing autonomous work.</li></ol><p class="note">Compatibility and speed depend on the active engine, model, context, and tool-call format. A successful chat response does not prove that agent tools work. On an untrusted network, put the API behind HTTPS before sending keys.</p></section>
<section class="card harness-config" id="opencode-config"><h2>Use this API in OpenCode 2.x</h2><p>Save this JSON in <code>~/.config/opencode/opencode.json</code> on the computer running OpenCode, or merge it into that file if you already have a configuration. OpenCode’s <code>--server</code> option expects an OpenCode V2 server with <code>/api/info</code>; the AI Model Switcher provides an OpenAI-compatible <code>/v1</code> model API. Configure it as a model provider instead.</p><pre><code>{config}</code></pre><p>Save a dedicated API key from <a href="/sharing">Client sharing</a> in <code>~/.config/opencode/local-llm-api-key</code> and make that file readable only by your user. The <code>apiKey</code> setting sends the bearer token; a separate Authorization header is unnecessary. The example uses the active model’s current context as a starting value. If OpenCode runs outside this network, change <code>baseURL</code> to the address it can reach. If you switch to a model with a smaller context or different tool support, adjust <code>limit</code> and <code>capabilities</code> accordingly.</p><p class="note">See OpenCode’s {_link("https://opencode.ai/docs/config/", "config locations")} and {_link("https://opencode.ai/docs/models/", "OpenAI-compatible model setup")}.</p></section>
<section class="card harness-config"><h2>Local provider setup</h2>
<p>Use a dedicated client key. The commands below assume you have set <code>SWITCHER_API_KEY</code> in your terminal.</p>
<details><summary>OpenClaw</summary><p>Run <code>openclaw onboard</code> on the gateway host. Choose Custom Provider → OpenAI-compatible (Chat Completions). Enter <code>{esc(api_base_url)}</code>, your key and model ID <code>local-llm-api</code>. Complete the connection test before linking channels.</p></details>
<details><summary>Claude Code</summary><p>With a backend serving Anthropic Messages at <code>/v1/messages</code>, launch with the server root. For a Chat Completions-only model, use the root URL and credentials of an Anthropic-compatible translation gateway instead. Use a separate terminal without conflicting Anthropic credentials.</p>
<pre><code>ANTHROPIC_BASE_URL={esc(api_base_url.removesuffix("/v1"))} ANTHROPIC_AUTH_TOKEN="$SWITCHER_API_KEY" claude --model local-llm-api</code></pre></details>
<details><summary>Codex CLI</summary><p>For an engine supporting <code>/v1/responses</code>, merge these sections into <code>~/.codex/config.toml</code>. Start with <code>codex --profile switcher</code>. Use plain <code>codex</code> for your normal default.</p>
<pre><code>[model_providers.switcher]
name = "AI Model Switcher"
base_url = "{esc(api_base_url)}"
env_key = "SWITCHER_API_KEY"
wire_api = "responses"

[profiles.switcher]
model_provider = "switcher"
model = "local-llm-api"</code></pre></details>
<p class="note">These clients use the selected local model. The switcher forwards requests without converting between API formats.</p></section>
<h2>Choose a harness</h2><p class="note">The tradeoffs below are practical guidance based on each project's documented features; they are not benchmark results for the currently selected model.</p><div class="harness-grid">''' + rows + '</div>'
    return shell("Coding harnesses", body)
