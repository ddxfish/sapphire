# Technical Reference

System architecture and internals for developers and power users. For API endpoints, see [API.md](API.md).

---

## Architecture Overview

```
main.py (runner with restart loop)
├── instance lock (core/single_instance.py) → one Sapphire per user/
├── pre-start window → pending update, restore, GPU torch install (core/gpu_install.py), integrity check
└── sapphire.py (VoiceChatSystem)
    ├── LLMChat (core/chat/)
    │   ├── llm_providers → Claude, OpenAI, Gemini (core) + custom + plugin-provided
    │   ├── plugin_loader → core/plugins/*, user/plugins/*
    │   ├── function_manager → plugin tools, functions/*, scopes
    │   └── session_manager → chat history (SQLite)
    ├── Continuity (core/continuity/)
    │   ├── scheduler → cron-based task runner
    │   └── executor → context isolation, task execution
    ├── TTS (core/tts/) → provider-based: Kokoro, sapphire_router (core) + plugins (Piper, ElevenLabs, gTTS)
    ├── STT (core/stt/) → provider-based: faster-whisper (worker process), fireworks-whisper, sapphire_router (core) + plugins
    ├── Wake Word (core/wakeword/) → thread (hot-toggleable)
    ├── Conversation (core/conversation/) → true speech mode: engine, driver, manager
    ├── Network Facade (core/net.py) → one LAN/WAN proxy decision point for outbound HTTP
    ├── Provider Registry (core/provider_registry.py) → TTS, STT, Embedding, LLM
    ├── Agents (core/agents/) → agent spawning, registry, lifecycle
    ├── FastAPI Server (core/api_fastapi.py + core/routes/) → 0.0.0.0:8073
    ├── MCP server door (core/mcp_server.py + core/routes/mcp.py) → POST /mcp, off by default
    ├── Notification center (core/notify.py) → rows, progress, toasts
    ├── Event Bus (core/event_bus.py) → SSE pub/sub
    └── Watchdogs → core/loop_watch.py (event-loop stalls), core/watchdog.py (wedged shutdown: stacks + exit at 60 s)
```

**Process model:** `main.py` is a runner that spawns `sapphire.py` with automatic restart on crash or restart request (exit code 42). It takes the instance lock first (a second runner on the same `user/` exits 43) and never restarts exits 43 (another instance or the web port held) or 44 (bad web host, port or certificate, or a data folder this version cannot use: one a newer version moved, or one that cannot be written). Before each spawn it applies a pending update, restore, or GPU torch install — the one moment nothing holds files open. `sapphire.py` spawns the Kokoro TTS server as a subprocess via `ProcessManager` when that provider is selected, and faster-whisper runs in its own worker process (`core/stt/whisper_worker.py`, JSON lines over stdin/stdout, no port) so a native crash can't take Sapphire down. The FastAPI/uvicorn server handles all web traffic directly (auth, static files, API, SSE, MCP) on a single port bound in the main thread. Every Hugging Face model download runs in a short-lived child too (`core/hf_fetch_worker.py`, so a hung download can be ended and tried another way), and a plugin may declare services of its own that run as `ProcessManager` children (the avatar's render server; logs in `user/logs/<plugin>-<service>.log`). Everything else runs in the main process.

---

## Scopes Architecture

Scopes isolate data per-chat via ContextVars. Only `rag` and `private` are hardcoded in `function_manager.py`; every other scope is **plugin-manifest-driven** — a plugin declares scopes in `capabilities.scopes` and `register_plugin_scope()` creates the ContextVar at load time, so the available scopes depend on which plugins are enabled. Typical scopes with the core + integration plugins loaded:

| Scope | What it isolates | Overlay | Source |
|-------|-----------------|---------|--------|
| `scope_memory` | Mind Palace memory slot: memories, Library, goals | Yes (sees own + global; the Library sees own only) | mindpalace plugin |
| `scope_people` | Mind Palace contacts (UI label "contacts") | Yes | mindpalace plugin |
| `scope_github` | GitHub account | No | github plugin |
| `scope_email` | Email account | No | email plugin |
| `scope_bitcoin` | Wallet | No | bitcoin plugin |
| `scope_gcal` | Calendar (local, with its Google / ICS links) | No | calendar plugin |
| `scope_telegram` | Telegram account | No | telegram plugin |
| `scope_discord` | Discord account | No | discord plugin |
| `scope_social`, `scope_twilio`, `scope_wordpress` | Social profile, phone number, WordPress site | No | social, twilio-voice, wordpress plugins |
| `scope_rag` | Per-chat documents | No (strict) | core (hardcoded) |
| `scope_private` | Private chat (bool) — non-local tools refuse | N/A | core (hardcoded) |

**Global overlay:** The palace's memory and people scopes see both their own data AND entries in the read-only "global" scope. RAG is strict — only the chat's own documents. (The legacy `memory` plugin, which left core in 2.17, also registered `goal` and `knowledge` scopes; Mind Palace has neither.)

**Setting scopes:** Per-chat, in the chat sidebar's 🧠 Mind accordion. Set to "none" to disable a system for that chat.

**ContextVars:** Thread/async-safe isolation. Core scopes use `set_rag_scope()` / `set_private_chat()`; all scopes (including plugin-registered ones) are applied per execution context via `apply_scopes_from_settings()`.

---

## User Directory

All user customization lives in `user/` (gitignored). Created on first run.

```
user/
├── settings.json           # Your settings overrides
├── settings/
│   └── chat_defaults.json  # Defaults for new chats
├── prompts/
│   ├── prompt_monoliths.json
│   ├── prompt_pieces.json
│   ├── prompt_spices.json
│   └── prompt_vault.enc      # Encrypted vault (prompts + chat data key)
├── personas/
│   ├── personas.json       # Persona definitions
│   └── avatars/            # Persona avatar images
├── toolsets/
│   └── toolsets.json       # Custom toolsets
├── continuity/
│   ├── tasks.json          # Scheduled task definitions
│   └── activity.json       # Task execution log
├── webui/
│   └── plugins/            # Plugin settings (HA, email, etc.)
├── functions/              # Retired: loose tool files here are kept but no longer loaded (make each a plugin)
├── plugins/                # Your private plugins
├── history/
│   └── sapphire_history.db # Chat sessions (SQLite WAL)
├── memory/
│   ├── mind.db             # Mind Palace: memories, entities/people, goals (SQLite)
│   └── library.db          # Mind Palace: the Library (documents, their chunks and vectors)
├── knowledge.db            # Documents attached to chats (core). Also the old memory engine's knowledge and people, if you ran it
├── public/
│   └── avatars/            # User/assistant avatars
├── wakeword/models/        # Your wake word models (Settings > Wakeword > Library)
├── notifications.json      # Notification center rows
├── ssl/                    # Self-signed cert (10yr, persistent)
├── metrics/token_usage.db  # Token metrics
├── backgrounds/, fonts/    # Scene library, downloaded fonts
└── logs/                   # sapphire.log, kokoro.log, whisper.log, hf_fetch.log (model downloads), gpu-install.log, startup_errors.log, <plugin>-<service>.log; a process log's previous run is kept as .prev
```

**Bootstrap:** On first run, `core/setup.py` copies factory defaults from `core/prompt_defaults/` to `user/`.

---

## Configuration System

```
config.py (thin proxy)
    ↓
core/settings_manager.py
    ↓ merges
core/settings_defaults.json  ← Factory defaults (don't edit)
        +
user/settings.json           ← Your overrides
        =
Runtime config
```

**Access pattern:** `import config` then `config.TTS_PROVIDER`, `config.LLM_PROVIDERS`, etc.

### Settings Categories

| Category | Examples |
|----------|----------|
| identity | `DEFAULT_USERNAME`, `DASHBOARD_DISPLAY_NAME`, `DEFAULT_PERSONA`, `USER_TIMEZONE` |
| network | `SOCKS_ENABLED`, `SOCKS_HOST`, `SOCKS_PORT`, `SOCKS_TIMEOUT`, `SOCKS_ROUTE_LLM`, `SOCKS_REMOTE_DNS`, `SOCKS_NO_PROXY_EXTRA`, `UPDATE_CHECK_ENABLED` — see [NETWORK.md](NETWORK.md) |
| privacy | `VAULT_IDLE_MINUTES`, `METRICS_ENABLED`, `PRIVATE_ALLOW_UNFLAGGED_TOOLS` |
| wakeword | `WAKE_WORD_ENABLED`, `WAKEWORD_MODEL`, `WAKEWORD_THRESHOLD` |
| stt | `STT_PROVIDER`, `STT_MODEL_SIZE`, `FASTER_WHISPER_*` |
| recorder | `STT_VAD_ENABLED`, `RECORDER_*` (silence/VAD tuning), `CONVERSATION_*` (conversation-mode tuning) |
| tts | `TTS_PROVIDER`, `TTS_SERVER_PORT`, `TTS_STREAMING_ENABLED` + `TTS_STREAMING_*` tuning |
| llm | `LLM_PROVIDERS`, `LLM_CUSTOM_PROVIDERS`, `LLM_FALLBACK_ORDER`, `MODEL_GENERATION_PROFILES` |
| audio | `AUDIO_INPUT_DEVICE`, `AUDIO_OUTPUT_DEVICE` |
| tools | `MAX_TOOL_ITERATIONS`, `MAX_PARALLEL_TOOLS`, `TOOL_RESULT_MAX_CHARS` |
| embedding | `EMBEDDING_PROVIDER`, `EMBEDDING_API_URL` |
| rag / memory | `RAG_SIMILARITY_THRESHOLD`, `MEMORY_DEDUP_THRESHOLD` |
| plugins | `ALLOW_UNSIGNED_PLUGINS`, `PLUGIN_KEYS_URL` |
| store | `STORE_ENABLED`, `STORE_URL` |
| server | `WEB_UI_HOST`, `WEB_UI_PORT`, `WEB_UI_SSL_ADHOC` (self-signed HTTPS, default on; off behind a reverse proxy), `LOG_LEVEL`, `MAX_DAEMON_TASKS`, `MAX_TOTAL_TASKS` |
| mcp | `MCP_SERVER_ENABLED`, `MCP_SERVER_TOOLS`, `MCP_SERVER_MIC`, `INSTANCE_NAME` — see [MCP.md](MCP.md) |
| notifications | `NOTIFY_TOAST_SECONDS`, `NOTIFY_TOAST_MIN_LEVEL` |
| backups | `BACKUPS_ENABLED`, `BACKUPS_KEEP_DAILY`, etc. |

**Environment overrides** (env wins over the UI, re-applied every boot): `STT_PROVIDER`, `TTS_PROVIDER`, `EMBEDDING_PROVIDER`, `WEB_UI_HOST`, `WEB_UI_PORT`, `WAKE_WORD_ENABLED`, `LMSTUDIO_BASE_URL`; `SAPPHIRE_ROUTER_URL` / `SAPPHIRE_ROUTER_TENANT_ID` are internal to managed (hosted) installs. `SAPPHIRE_MANAGED` locks those keys plus `WEB_UI_SSL_ADHOC`, audio devices, `ALLOW_UNSIGNED_PLUGINS` and the task caps. GPU install testing knobs: `SAPPHIRE_GPU_INDEX=cu126|cu128` forces the torch offer and index, `SAPPHIRE_GPU_INSTALL_DRY_RUN=1` makes pip only resolve.

Two things that look like settings but aren't:

- `STT_ENABLED` / `TTS_ENABLED` are **derived** compatibility values, not stored keys — the settings manager computes them from `STT_PROVIDER` / `TTS_PROVIDER` (`true` when the provider isn't `none`). To turn a system on or off, set the provider.
- **Voice, pitch, and speed are per-chat settings**, not global keys — they live in the chat sidebar's TTS (Voice) accordion and travel with each chat. See [VOICE.md](VOICE.md).

### Settings Reload Tiers

| Tier | When Applied | Examples |
|------|-------------|---------|
| **Hot** | Immediate | Names, LLM settings, SOCKS, vault idle timeout, generation params |
| **Hot-toggle** | Runtime on/off | Wakeword, STT, TTS provider switch (no restart needed) |
| **File-watched** | ~2s after save | settings.json, prompts/*.json, toolsets.json |
| **Restart** | Exit code 42 | Port changes, model configs, code changes |

The settings manager tracks which changes need restart via `get_pending_restart_keys()`.

**Tool-registered settings:** Tool modules can declare `SETTINGS` and `SETTINGS_HELP` dicts. These are registered at startup via `register_tool_settings()` and appear in the Settings UI under Custom Tools.

### LLM Configuration

```json
{
  "LLM_PROVIDERS": {
    "claude": { "provider": "claude", "model": "claude-opus-5-5", "enabled": false },
    "openai": { "provider": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-5.6-terra", "enabled": false },
    "gemini": { "provider": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-3.8-flash", "enabled": false }
  },
  "LLM_CUSTOM_PROVIDERS": {
    "lmstudio": { "template": "openai", "base_url": "http://127.0.0.1:1234/v1", "is_local": true, "enabled": true }
  },
  "LLM_FALLBACK_ORDER": ["lmstudio", "claude", "gemini", "openai"]
}
```

Core providers (claude, openai, gemini) live in `LLM_PROVIDERS`. Custom/user-added providers (lmstudio default) live in `LLM_CUSTOM_PROVIDERS`. Plugins can also register LLM providers via `capabilities.providers`. Providers are tried in fallback order. Each chat can override to use a specific provider.

**Request headers & session affinity.** Every custom provider takes an optional `extra_headers` JSON object (Settings → LLM → the provider → Advanced), the header-side twin of `extra_body`. Two placeholders are filled per request, in both fields: `{session}` — a stable per-chat id (a salted hash; the chat name never leaves the machine) that gateways use for replica routing and prompt-cache affinity — and `{version}`, Sapphire's version, for a self-identifying `User-Agent`. Blank means the SDK's own headers, byte-identical to before. The OpenCode Go / Zen presets send `x-opencode-session: {session}` (the gateway answers 400 `MissingSessionID` without it) plus `User-Agent: sapphire/{version}`; the Fireworks preset sends `{session}` in the `user` body field. Any lane with a chat (web, voice, phone, continuity tasks with a target chat, compression) keys on that chat; lanes without one use a per-install id so a required header is always present.

### Claude-Friendly Settings

**For prompt caching (up to 90% cost savings on cached input):**
- Enable caching: Settings → LLM → Claude → Prompt Caching (default ON since 2.6.4)
- Sapphire automatically caches system prompt + tools + full conversation history
- Per-turn variations (spice, datetime) ride the **ghost-message rail** outside the cached prefix — they don't break cache and don't need to be disabled

**What disables system-prompt caching:** any loaded plugin that registers a `prompt_inject` hook (RAG/context injectors, Vanta-class plugins). The check is whether such a hook exists, not whether it added anything this turn. **Two plugins that ship enabled register one, Game Room (the costume) and Discord, so on a default install the system-prompt breakpoint is skipped** (the log says so). The cost is smaller than it sounds: tools still cache, and once a chat has history the history breakpoint caches the whole prefix, system prompt included. What you lose is the first turn or two of each chat. Turning those two plugins off brings the breakpoint back; making the check per turn is on our list. Most plugins use the safer `ghost_inject` hook (see `core/ghost_messages.py`) which has zero caching impact.

Cache TTL can be 5m (default) or 1h for longer sessions with idle gaps.

### Per-Turn Injection (Ghost Messages)

Per-turn ephemera (spice, current datetime, plugin-contributed context) lives in `core/ghost_messages.py` and is delivered as a labeled user-role message at the end of every model call of the turn (since 2.18; it used to sit right before the new user message, which made each turn re-read the one before it). The envelope opens with `[System context from Sapphire's own app — not written by the user]` and closes with `[End of system context. Not a message to answer.]`, so the assistant sees these contributions as app-provided metadata, not user voice, and can tell where they stop (reworded 2026-08-03 — the old "operator-injected" header read like prompt-injection vocabulary and made models suspicious). Each line is attributed to the contributing plugin name. Ghost messages are NEVER persisted to chat history. **Full guide: [GHOST_MESSAGES.md](GHOST_MESSAGES.md)** — the three contribution paths (built-in, the per-chat "Ghost Message" sidebar box, the `ghost_inject` plugin hook), the anti-manipulation gate, and the cache mechanics.

This is the rail that keeps spice/datetime/plugin context cache-friendly. Plugins use the `ghost_inject` hook to contribute (see `docs/plugin-author/hooks.md`).

---

## Extended Thinking & Reasoning

| Provider | Feature | How It Works |
|----------|---------|--------------|
| **Claude** | Adaptive Thinking | Thinking blocks, the model decides how much; an Effort level steers it |
| **GPT-5.x** | Reasoning Summaries | Responses API, `reasoning_summary` param |
| **Gemini** | Reasoning Effort | The `reasoning_effort` setting is sent as Gemini's own thinking config |

**Claude:** LLM settings → Claude → **Adaptive Thinking** (on by default) with an **Effort** picker (default High). Only Haiku is sent a token budget, worked out from the effort (about 2,000 / 6,000 / 12,000). A custom Anthropic-compatible provider uses `thinking_budget` (default 10,000). Auto-disables for continue mode and tool cycles without thinking. Thinking blocks preserved across tool calls.

**GPT-5.x:** Uses Responses API. Configure `reasoning_effort` (low/medium/high) and `reasoning_summary` (auto/detailed).

**Gemini:** The `reasoning_effort` setting (low/medium/high) is translated into Gemini's thinking config: a thinking level on the 3.x models, a thinking budget on 2.5. The 3.x models and 2.5 Pro cannot fully stop thinking.

**Cross-provider:** Thinking blocks are stripped from history when switching to non-Claude providers.

**Outbound lanes (continuity tasks):** `ExecutionContext` only hands a reply to Discord, Telegram, email or TTS when a person would see an answer in it. Think-only text, reasoning substituted for an empty answer (`LLMResponse.content_is_reasoning`), and degenerate output (a wall of `...`, a line on repeat, a two-token stub after reasoning spent `max_tokens`) get one fresh decode, then the run ends degraded with an empty reply and the reason in the log and the chat bubble. The web chat renders thinking itself and is not gated.

---

## Authentication & Credentials

### Password

One bcrypt hash is the login password, and only that — it is never accepted as an API key. Browser sessions ride a separate `session_secret` file. Changing the password (Settings › System) rotates the hash atomically and logs out every other session — named API Keys (bearer tokens) are unaffected.

| OS | Path |
|----|------|
| Linux | `~/.config/sapphire/secret_key` |
| macOS | `~/Library/Application Support/Sapphire/secret_key` |
| Windows | `%APPDATA%\Sapphire\secret_key` |

**Reset password:** Delete the `secret_key` file and restart.

### Credential Manager

API keys, SOCKS credentials, email accounts, and wallet keys stored separately via `core/credentials_manager.py`.

| OS | Path |
|----|------|
| Linux | `~/.config/sapphire/credentials.json` |
| macOS | `~/Library/Application Support/Sapphire/credentials.json` |
| Windows | `%APPDATA%\Sapphire\credentials.json` |

**Not included in backups** for security. Sensitive fields encrypted with machine-identity Fernet key.

What plugins and tasks keep (secret plugin settings, account tokens, webhook secrets) is in `credentials.kept.json` beside it, every value encrypted the same way, kept apart per data folder (the folder's id and where it is). It is a file of its own because versions before 2.18 rewrite `credentials.json` whole from the copy they read at start.

**Priority:** Stored credential → Environment variable fallback (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `SAPPHIRE_SOCKS_USERNAME`, `SAPPHIRE_SOCKS_PASSWORD`)

### Credential Encryption Details

Sensitive fields (Bitcoin WIF keys, API keys, passwords) are encrypted at rest using [Fernet](https://cryptography.io/en/latest/fernet/) symmetric encryption:

| Layer | Detail |
|-------|--------|
| **Cipher** | Fernet = AES-128-CBC + HMAC-SHA256 (encrypt-then-MAC) |
| **Key derivation** | PBKDF2-HMAC-SHA256, 100,000 iterations |
| **Key input** | Random 32-byte salt + machine identity (`hostname:username`) |
| **Salt file** | `~/.config/sapphire/.scramble_salt` (permissions `0600`) |

**Machine binding:** The encryption key is derived from a salt file plus the current machine's hostname and OS username. This means `credentials.json` **cannot be decrypted on a different machine** or after an OS reinstall, even if copied.

**Permanent key loss scenarios:**
- Machine hardware failure or OS reinstall
- `~/.config/sapphire/` directory deleted
- `.scramble_salt` file deleted or corrupted
- Username or hostname changed (different key derivation input)

**Backup implications:**
- `credentials.json` is deliberately excluded from Sapphire's `user/` backup system
- For Bitcoin wallets: use the **Export Backup** button in Settings → Plugins → Bitcoin to save a plaintext WIF file you can import on any machine
- For API keys: re-enter them in Settings after a fresh install (or set via environment variables)

---

## Plugin Signing & Verification

Plugins are signed with ed25519 to detect tampering. The signing key lives outside the repo; the public key is baked into the app.

### How Signing Works (Authors)

The signing tool (`tools/sign_plugin.py`) walks every file in a plugin directory matching `SIGNABLE_EXTENSIONS` (`.py`, `.json`, `.js`, `.css`, `.html`, `.md`) plus `RAW_EXTENSIONS` (`.wasm`, hashed as raw bytes), computes a SHA256 hash of each, builds a JSON manifest, and signs it with an ed25519 private key. The output is `plugin.sig` in the plugin directory. It is for keyholders only (Sapphire devs, authors on the central key list) — a self-generated key signs as `failed`, which is always blocked.

```
python tools/sign_plugin.py core/plugins/voice-commands/
python tools/sign_plugin.py --all          # sign all plugins in core/plugins/
```

**Private key:** `user/plugin_signing_key.pem` by default (gitignored; `--key` overrides). Authorized authors generate theirs with the snippet in [SIGNING.md](SIGNING.md).

### How Verification Works (App)

On plugin load (`core/plugin_verify.py`), the app:

1. Loads `plugin.sig` and verifies the ed25519 signature — against the baked-in official key first, then the authorized third-party keys list
2. Re-hashes every file listed in the manifest and compares to the signed hashes
3. Scans for any new files not in the manifest (injection detection)

**Results:** `official` (signed with Sapphire's baked-in key), `verified_author` (signed by an authorized third-party key), `unsigned` (no `plugin.sig` — loads with a warning only when sideloading is enabled), or `failed` (signature doesn't match a trusted key, or files were modified — always blocked). Managed installs (`SAPPHIRE_MANAGED`; plain Docker only sets `SAPPHIRE_DOCKER` and doesn't count) add a `validated` tier: unsigned plugins that pass strict file validation load without a signature. Full guide: [SIGNING.md](SIGNING.md).

### Cross-Platform Line Ending Normalization

Both the signer and verifier normalize line endings before hashing — `CRLF` (`\r\n`) is converted to `LF` (`\n`) in memory. This ensures signatures are valid regardless of OS or git `core.autocrlf` settings.

Without this, a plugin signed on Linux (LF) would read as tampered on Windows if git converts line endings to CRLF on checkout. The normalization is in-memory only — no files are modified on disk.

### Settings

| Setting | Default | Effect |
|---------|---------|--------|
| `ALLOW_UNSIGNED_PLUGINS` | `false` | Allow unsigned plugins with sideloading confirmation |

Default is `false` — only `official` and `verified_author` plugins load; unsigned plugins are blocked entirely (except the managed-mode `validated` lane above). Flip the switch on the Settings > Plugins banner (guarded by a danger dialog) to load unsigned plugins with a warning. `failed` plugins are blocked regardless.

---

## Default Ports

| Service | Port | Binding |
|---------|------|---------|
| FastAPI Server | 8073 | `0.0.0.0` (all interfaces, HTTPS) |
| TTS Server | 5012 | `127.0.0.1` (configurable) |
| TTS share door | 5013 | `0.0.0.0`, TLS and a key per client. Open only when `TTS_SHARE_ENABLED` is on (off by default): it lets another computer use this one's Kokoro |
| LM Studio (default) | 1234 | External |

---

## Component Services

The user-facing guide for the whole voice stack (STT, TTS, wake word, conversation mode, echo tiers) is [VOICE.md](VOICE.md) — the notes below are the architecture view.

### TTS (Text-to-Speech)

- Registry: `core/tts/providers/__init__.py` (provider registry)
- Server: `core/tts/tts_server.py` (Kokoro, HTTP subprocess)
- Client: `core/tts/tts_client.py`
- Core providers: Kokoro (local), sapphire_router (managed), Null (disabled)
- Plugin providers: Piper (local), ElevenLabs, gTTS (Google Translate), and any plugin-registered provider

The Kokoro subprocess is started by `ProcessManager` when the Kokoro provider is selected; its output goes to `user/logs/kokoro.log`. Auto-restarts on crash. A leak guard measures its warm size after the first word and restarts it (once quiet for 5 s) when it grows 2 GB past that, or after 500 requests.

Kokoro: 28 voices (American and British, male and female). Voice, pitch, and speed are per-chat settings, not global keys. Pitch is native for Kokoro and Piper; providers without native pitch get it via resampling. Plugin providers appear in Settings → TTS → Provider dropdown.

**Streaming TTS** (`core/tts/streaming.py` + `core/tts/stream_pump.py`): with `TTS_STREAMING_ENABLED` on and a streaming-capable provider (Kokoro, Piper), Sapphire synthesizes and starts speaking each chunk as the LLM finishes it, instead of waiting for the whole reply — this is also what gives Conversation mode its voice. Other providers fall back to whole-reply playback. Details and tuning: [VOICE.md](VOICE.md).

### STT (Speech-to-Text)

- Registry: `core/stt/providers/__init__.py` (provider registry)
- Recorder: `core/stt/recorder.py` (adaptive VAD, silence detection)
- Guard: `core/stt/utils.py` (shared `can_transcribe()` check)
- Core providers: faster-whisper (local GPU/CPU), fireworks-whisper (cloud), sapphire_router (managed)
- Plugin providers: any plugin-registered STT provider

`core/stt/server.py` is a backwards-compat shim only. `core/stt/providers/faster_whisper.py` is the client of `core/stt/whisper_worker.py`, a separate process (one JSON line per message on stdin/stdout, no port; errors to `user/logs/whisper.log`) — CTranslate2 needs CUDA 12's cuBLAS, and a native crash there must not take Sapphire down. Supports **hot-toggle** at runtime via `VoiceChatSystem.toggle_stt()`. GPU (CUDA) with CPU fallback.

### Conversation Mode

- `core/conversation/` — the "true speech mode" subsystem: `engine.py` (pure turn-state machine: IDLE / USER_SPEAKING / RESPONDING, barge-in arming), `driver.py` (bridges STT → streaming chat → TTS sink; barge-in cancels generation and cuts audio), `manager.py` (lifecycle, wakeword fail-safe handoff), `vad.py` plus local / duplex / browser audio sources.
- Audible replies require streaming TTS with a capable provider. Full guide: [VOICE.md](VOICE.md).

### Wake Word

- Detector: `core/wakeword/wake_detector.py` (OpenWakeWord)
- Recorder: `core/wakeword/audio_recorder.py`
- Null impl: `core/wakeword/wakeword_null.py`

Supports **hot-toggle** at runtime. Auto-suppresses when web UI mic is active. Model library: `core/wakeword/library.py` — shipped models in `core/wakeword/models/`, the user's in `user/wakeword/models/` (uploaded on Settings > Wakeword or made by the Wakeword Maker). The desktop detector is offered `.onnx` (openWakeWord) models; a library `.tflite` is microWakeWord for ESP32 satellites and never offered to it.

### Audio Device Manager

- Manager: `core/audio/device_manager.py` (singleton)
- Cross-platform device detection, sample rate negotiation, fallback logic
- Shared by STT and wakeword systems

---

## Privacy: the Vault and Private Chats

Privacy is **per-chat**, not a global toggle. The old whitelist-based privacy mode was removed in 2.8.4; there is no `/api/privacy` endpoint.

**The vault** (`core/prompt_vault.py`) is one scrypt + AES-256-GCM encrypted store at `user/prompts/prompt_vault.enc`, guarded by one passphrase. Unlocked, its prompts merge into the prompt system and private mode is armed; locked, the key is dropped from memory and its contents exist nowhere. Idle auto-lock is `VAULT_IDLE_MINUTES` (default 30). Lifecycle routes: `POST /api/vault/setup | /unlock | /lock | /rekey | /move | /delete`; `/delete` (body `confirm: "I UNDERSTAND"`) locks, purges every vaulted chat in one transaction (`purge_vaulted_chats`, no names logged), then removes the vault file and refs sidecar — a failed purge keeps the vault; state rides `vault` on `/api/status`.

**Private chats** carry `private_chat` in chat settings. Nothing stamps a chat private: with the vault unlocked, an operator turn in a public chat is refused (`private_gate`, `core/chat/chat_streaming.py`; voice hears the refusal, the web tab gets a `private_gate` SSE event and opens `shared/private-picker.js`). The picker flips the chat through the settings PUT, which encrypts it. The gate passes mode-tagged (game/story/librarian/limbo/room) chats, already-private chats, and managed mode. `lock()` flushes the private active chat while the key is present, then drops the key, then evicts with `set_active_chat(flush=False)`; every forced move lands via `ChatSessionManager._safe_landing` (eviction and deleting the active chat). Enforcement:

- **Providers** — auto mode filters to `is_local: True`; an explicitly pinned non-local provider raises. Cloud STT/TTS refuse too (`core/voice_privacy.py`).
- **Tools** — `_check_privacy_allowed` blocks any tool not flagged `is_local: True` (unflagged = blocked).
- **At rest** — message rows, chat settings, tool images, and `plugin_chat_data` rows are stored as `@enc1:` AES-256-GCM values under a random chat data key wrapped inside the vault frame (so rekey re-wraps without re-encrypting rows). Chat names stay plaintext.
- **While sealed** — `ChatSessionManager` gates every name-resolving entry point (`_vault_sealed` / `_vault_hidden`): list, search, settings, messages, export, rename, delete all answer as if the chat never existed. A private active chat is evicted at lock and at boot.
- **Plugins** — hooks are withheld from any plugin whose manifest lacks `privacy_aware: true` on a private turn (fail-closed).

User-facing guide: [PRIVACY.md](PRIVACY.md).

---

## Event Bus & SSE

Real-time UI updates via Server-Sent Events.

- Backend: `core/event_bus.py` — thread-safe pub/sub with sync and async subscribers
- Frontend: `core/event-bus.js` — EventSource client with auto-reconnect
- Boot version tracking: detects server restarts without clearing browser state
- Nothing is kept: a stream carries what is published while it is open (a tab that reconnects re-reads state from the API)
- 15-second keepalive pings

**Event types:** AI typing, messages, TTS/STT state, chat switches, settings/prompt/toolset changes, continuity tasks, wakeword detection, errors, notifications.

---

## Notification Center

What happened to the person, as rows: server-side truth, one toast renderer, every tab the same.

- Engine: `core/notify.py` — rows in `user/notifications.json` (ring of 500; active rows never pruned, the log pruned first), dedupe keys, progress rows (`begin`/`tick`/`finish`, the `progress()` context manager, `tqdm_for()` for libraries that take `tqdm_class=`), a boot sweep (active rows from a dead process become "interrupted"), and the routing table that turns `plugin_notice`, `plugin_load_error`, `plugin_reloaded`, `continuity_task_*`, `webhook_fired`, `sapphire_health_alert` and `stt_error` into rows with no change to their publishers.
- Door: `core/routes/notifications.py` — list, post, read one, read all, dismiss, clear ([API.md](API.md)).
- Browser: `shared/notify.js` (THE toast renderer + the mirror; `ui.js` and `shared/toast.js` `showToast` are re-exports), `views/notifications.js` (System > Notifications: filters, active first, opening marks all read), `features/notify-sidebar.js` (the chat sidebar row and the count on the collapsed sidebar's expand tab).
- Levels: `info` is the log (never toasts, never counts), `success` toasts, `warning` counts yellow, `error`/`critical` count red, `critical` sticks. `flash()` is a toast with no row. Settings: `NOTIFY_TOAST_SECONDS`, `NOTIFY_TOAST_MIN_LEVEL`.
- Bus events, all ephemeral (tabs fetch the list on connect): `notification`, `notification_progress`, `notification_flash`, `notification_read`, `notifications_read`, `notification_gone`, `notifications_cleared`.
- Never a private chat name, never message content, in a row.

---

## File Watchers

| Watcher | Files | Delay |
|---------|-------|-------|
| Settings | `user/settings.json` | ~2s |
| Prompts | `user/prompts/*.json` | ~2s |
| Toolsets | `user/toolsets/toolsets.json` | ~2s |
| Spice sets | `user/spice_sets/*.json` | ~2s |

---

## Chat Sessions

SQLite database `user/history/sapphire_history.db` (WAL mode). Storage is **rows-per-message**: each chat is a row in `chats`, and its messages live one-per-row in `chat_messages` keyed by `(chat_name, seq)`.

| Table | Holds |
|-------|-------|
| `chats` | One row per chat: settings JSON, `storage_format` (`blob` \| `rows`), timestamps, vault 🔒 marker |
| `chat_messages` | One row per message: `chat_name`, `seq`, `role`, `message_json` |
| `chat_messages_quarantine` | Unreadable message rows moved here verbatim by the repair tool |
| `plugin_chat_data` | Chat-scoped plugin storage — rides rename/delete/vault with its chat |
| `tool_images` | Images produced by tool calls, per chat |

Chats created before the rowify migration carry `storage_format='blob'` (messages as one JSON blob in the `chats` row) and are converted in place; a chat whose conversion hits a data-shape error latches `conversion_failed` and stays on blob.

Each chat carries per-chat settings (prompt, voice, toolset, LLM, spice, scopes) in its `chats` row — the full per-chat model is in [CHATS.md](CHATS.md).

---

## Key Source Files

| Path | Purpose |
|------|---------|
| `main.py` | Runner with restart loop |
| `sapphire.py` | VoiceChatSystem entry point |
| `config.py` | Settings proxy |
| `core/api_fastapi.py` + `core/routes/` | FastAPI server + route modules (endpoints: [API.md](API.md)) |
| `core/auth.py` | Session auth, CSRF, rate limiting |
| `core/ssl_utils.py` | Self-signed certificate generation |
| `core/settings_manager.py` | Settings merge, file watcher, restart tiers |
| `core/credentials_manager.py` | API keys, secrets, Fernet encryption |
| `core/setup.py` | Bootstrap, auth, first-run |
| `core/event_bus.py` | Real-time event pub/sub for SSE |
| `core/notify.py` | Notification center: rows, progress, the routing of old events |
| `core/chat/chat.py` | LLM orchestration |
| `core/chat/chat_streaming.py` | SSE response streaming |
| `core/chat/llm_providers/` | Claude, OpenAI, Gemini (core) + custom + plugin providers |
| `core/ghost_messages.py` | Per-turn ephemeral injection (spice, datetime, plugin context) — cache-friendly delivery rail |
| `core/hooks.py` | Plugin hook runner (pre_chat, prompt_inject, ghost_inject, etc.) |
| `core/provider_registry.py` | Base registry for TTS, STT, Embedding, LLM |
| `core/agents/` | Agent spawning, registry, lifecycle |
| `core/chat/function_manager.py` | Tool loading, scopes |
| `core/chat/history.py` | Chat session storage (rows-per-message SQLite) |
| `core/conversation/` | Conversation mode — engine, driver, manager |
| `core/net.py` | Network facade — single LAN/WAN proxy decision point ([NETWORK.md](NETWORK.md)) |
| `core/continuity/scheduler.py` | Cron-based task scheduler |
| `core/audio/device_manager.py` | Audio device handling |
| `core/single_instance.py` | Instance lock, web port bind, exit codes 43/44 |
| `core/gpu_install.py` | In-app GPU torch install, run by the runner before boot |
| `core/mcp_server.py` + `core/routes/mcp.py` | MCP server door ([MCP.md](MCP.md)) |
| `core/stt/whisper_worker.py` | faster-whisper worker process |
| `core/plugins/mindpalace/` | Mind Palace memory engine (`user/memory/mind.db` and `library.db`, [MEMORY.md](MEMORY.md)) |

---

## Reference for AI

Sapphire architecture for troubleshooting and development.

PROCESSES:
- main.py: Runner with restart loop (exit 42 = restart; 43 another instance/port held, 44 config error or a data folder this version cannot use: never restarted). Takes the one-per-user/ instance lock; applies pending update/restore/GPU torch install before spawning
- sapphire.py: Core VoiceChatSystem
- core/api_fastapi.py + core/routes/: FastAPI server (port 8073, HTTPS); MCP door POST /mcp (MCP_SERVER_ENABLED, off default; 404 when off) — see docs/MCP.md
- TTS server: Kokoro HTTP subprocess (port 5012, when the kokoro provider is selected); restarts itself past warm size +2 GB or 500 requests
- STT: faster-whisper runs in core/stt/whisper_worker.py (own process, stdin/stdout JSON, no port); fireworks-whisper / sapphire_router in process; core/stt/server.py is a compat shim
- Conversation mode: core/conversation/ (engine=turn-state machine, driver=STT->stream->TTS, manager=lifecycle+wakeword handoff) — see docs/VOICE.md
- Network: core/net.py facade — one LAN/WAN proxy decision point; LAN lane direct (trust_env off), WAN lane env-honoring/SOCKS — see docs/NETWORK.md

PORTS:
- 8073: FastAPI server (HTTPS, all routes)
- 5012: TTS server (if enabled)
- 1234: Default LLM (LM Studio)

SCOPES (ContextVar-based; only rag/private hardcoded, the rest plugin-registered):
- scope_memory, scope_people: Mind Palace (default engine), global overlay; no goal or knowledge scope (goals + Library live in the memory scope)
- scope_email, scope_bitcoin, scope_gcal, scope_telegram, scope_discord, scope_github, scope_social, scope_twilio, scope_wordpress: no overlay
- scope_rag: strict per-chat isolation
- scope_private: boolean — private chat; tools not flagged is_local refuse
- Set per-chat in sidebar Mind Scopes (private is not a dropdown — see PRIVACY)

LLM PROVIDERS:
- Core: claude, openai, gemini (in LLM_PROVIDERS)
- Custom: lmstudio default (in LLM_CUSTOM_PROVIDERS), user can add more
- Plugin-provided: any plugin can register LLM providers via capabilities.providers
- LLM_FALLBACK_ORDER controls Auto mode (default: lmstudio, claude, gemini, openai)
- Per-chat override via session settings
- API keys: ~/.config/sapphire/credentials.json or env vars
- Private chats only reach providers marked is_local (auto filters; explicit non-local raises)

PRIVACY (see docs/PRIVACY.md):
- One vault: user/prompts/prompt_vault.enc (scrypt + AES-256-GCM), one passphrase, VAULT_IDLE_MINUTES auto-lock
- Unlocked = private mode on; a public-chat operator turn is refused (private_gate), the person picks via shared/private-picker.js (skips mode-tagged chats)
- Private chat at rest: message rows, settings, tool images, plugin_chat_data as '@enc1:' values; names stay plaintext
- Sealed vault: private chats absent from list/search/settings/messages/export/rename/delete; active one evicted at lock and boot
- Plugin hooks withheld unless the manifest declares privacy_aware: true
- Routes: POST /api/vault/setup|unlock|lock|rekey|move|move-batch|delete (delete needs confirm "I UNDERSTAND"); no /api/privacy (removed 2.8.4)

CREDENTIALS:
- ~/.config/sapphire/secret_key: the login password's bcrypt hash only (never an API key); api_tokens.json beside it: the named API tokens (Bearer)
- ~/.config/sapphire/credentials.json: LLM, SOCKS, email, bitcoin, SSH, HA
- Not in user/ directory, not in backups
- Sensitive fields Fernet-encrypted (machine identity key)

SETTINGS:
- Real keys live in core/settings_defaults.json, overridden by user/settings.json
- STT_ENABLED / TTS_ENABLED are DERIVED compat values (true when STT_PROVIDER / TTS_PROVIDER != 'none') — never write them, set the provider
- Voice/pitch/speed: PER-CHAT settings (chat sidebar), no global keys
- Network: SOCKS_ENABLED/HOST/PORT/TIMEOUT, SOCKS_ROUTE_LLM, SOCKS_REMOTE_DNS, SOCKS_NO_PROXY_EXTRA, UPDATE_CHECK_ENABLED (docs/NETWORK.md)
- Streaming TTS: TTS_STREAMING_ENABLED + TTS_STREAMING_* tuning (docs/VOICE.md)
- Env overrides win over the UI every boot: STT_PROVIDER, TTS_PROVIDER, EMBEDDING_PROVIDER, WEB_UI_HOST, WEB_UI_PORT, WAKE_WORD_ENABLED, LMSTUDIO_BASE_URL (SAPPHIRE_ROUTER_* managed only)
- WEB_UI_SSL_ADHOC (default true): self-signed HTTPS; off only behind a reverse proxy; restart

PLUGIN SIGNING (docs/SIGNING.md):
- Tiers: official (baked-in key) / verified_author (authorized third-party key) / unsigned / failed (tampered — always blocked)
- ALLOW_UNSIGNED_PLUGINS=false default: only official + verified_author load; managed installs (SAPPHIRE_MANAGED, not plain Docker) add 'validated' (strict file validation)
- Self-generated signing key = failed = blocked; edited signed plugin = failed until re-signed or plugin.sig deleted

HOT RELOAD:
- Settings/prompts/toolsets: ~2s after file change
- Wakeword/STT: hot-toggle on/off at runtime
- TTS: hot provider switch; Kokoro subprocess start/stop via ProcessManager
- LLM settings, SOCKS, vault idle timeout: immediate
- Ports, models, code: require restart

API: See docs/API.md for the full endpoint list

DATABASES:
- user/history/sapphire_history.db: chats (settings + storage_format blob|rows), chat_messages (one row per message), chat_messages_quarantine, plugin_chat_data, tool_images
- user/memory/mind.db: Mind Palace (memories, entities/people, goals); user/memory/library.db: the Library (documents, chunks, vectors); user/knowledge.db: documents attached to chats (core; plus the old memory engine's knowledge and people where it ran); user/metrics/token_usage.db: token metrics
- user/notifications.json: notification center rows (ring of 500)

LOGS:
- user/logs/sapphire.log: Main log
- user/logs/kokoro.log: Kokoro TTS server
- user/logs/whisper.log: faster-whisper worker errors
- user/logs/gpu-install.log: in-app GPU torch install
