# API Reference

Sapphire runs a single FastAPI server on port 8073 (HTTPS). Almost every endpoint needs a login: a browser session or an API token. The exceptions are listed under [Open routes](#open-routes).

Routes are split across modules under `core/routes/`, plus a few app-level routes in `core/api_fastapi.py` (pages, avatar files, plugin web assets, static mounts). Plugins add their own under `/api/plugin/{plugin}/…` and `/ws/plugin/{plugin}/…`.

## Authentication

### Browser Session
Log in at `/login` with your password. Sessions last 30 days. A password change logs out every other session.

### Named API Tokens (Programmatic Access)
For scripts, external tools, and integrations, mint a named token at **Settings > System > API Keys** and send it as a Bearer header:

```bash
curl -k https://localhost:8073/api/status \
  -H "Authorization: Bearer $SAPPHIRE_TOKEN"
```

The full token value is shown **once** at creation — copy it then. Listing shows only the last 4 characters; each token is individually revocable there. Minting and revoking need a signed-in browser: a token cannot make or remove tokens.

**What a token may do: its permissions.** A new token can **read** (chats that are not private, her memory, lists, status) and nothing more. Open its row under Settings > System > API Keys and tick what else it may do:

| Tick | Opens |
|------|-------|
| Talk to her | A turn of hers (`/api/chat`, `/api/chat/stream`, cancel), running or stopping an existing task, her voice and hearing (TTS, transcribe, voice mode), saving or changing one memory, `ask` and `tell` at the MCP door |
| Manage chats | Create, rename, delete, clear or trim a chat; edit, delete or import its messages; slash commands |
| Shape her | A chat's settings, chat defaults, personas, prompts and pieces, toolsets, spices, scheduled tasks, rooms and seats, a person's contact rights in Mind Palace; Sapphire's own settings and plugin settings |
| Accounts and the outside world | Account records (Google Calendar, GitHub, deletes), mail and posts sent as her, calendar events, forged daemon events (`/api/events/emit`), and reading your own mailbox and calendar |
| Devices and this machine | Device actions, discovery and flashing, the microphone and camera plugins, long jobs (renders, training), files, restart, shutdown, GPU install, logs and the Status plugin |
| Backups and bulk data | Backup create, list and download, offsite backup, bulk chat export, Mind Palace export and import |
| Logged-in browser lane | The token's own browser (the Browser plugin, at the MCP door or in a turn the token started) opens this Sapphire's web UI already signed in as you, while the plugin's "Log in to this Sapphire" switch is on. **Everything you can do**, whatever else is ticked: tick it only for a key you would hand your password |

A route the token's ticks do not cover answers **403** and names the tick. A token made before 2.17 had no permissions and could do everything not on the never-list below: it reads now, until you tick it (a notification says so once). Creating a chat WITH `settings` needs "Shape her" as well as "Manage chats"; inviting another Sapphire into a room needs "Accounts and the outside world". **Her tools follow the same ticks.** Whatever a token starts (a turn, a task it runs, an agent that turn spawns, the seats of a room answering its line) is given only the tools the token's own ticks cover, by each tool's class: with "Talk to her" alone she can search the web, read and save her memory and talk, and she cannot send mail, run a command, use a device, edit her prompt or schedule a task. She is told so in that turn, and a call to such a tool is refused naming the tick. Running a Device task or a plugin's task needs "Devices and this machine". At the MCP door a token is listed, and may call, only the ticked tools its ticks cover. A persona key is held to its ticks the same way, at the MCP door and in the turns it starts. **A task a token makes or edits keeps that token**: every later run of it (the schedule, an event, your own Run button) is what the token started, with her tools capped by the token's ticks as they are then (a revoked token's task only reads), and a Device task it made runs only while the token holds "Devices and this machine". The task's row shows a 🔑 chip with the token's name; open the task and save it from your browser to make it yours. A token's Device task is not the device's owner (a capability you locked stays locked). A token's event task sends its answer back to the event's source (a mail, a Discord or Telegram message) only while the token holds "Accounts and the outside world". A token neither makes nor changes a **live rule** (a phone line, a voice channel: 403), and changes a plugin's own task only with "Devices and this machine". An event a token emits (`/api/events/emit`, "Accounts and the outside world") is answered by YOUR event tasks, as theirs, like a webhook. Know what "Shape her" is: a token that holds it can edit the prompts, personas and toolsets your own tasks and chats use, and those then run as yours. A token sees only its own row in `GET /api/system/api-tokens`.

**What no token may do.** Everything below answers **403** to every token, whatever is ticked, and needs a signed-in browser.

- **Runs code, or changes hers.** Installing, uninstalling, purging, reverting, reloading, rescanning or switching a plugin on or off; installing packages (`install-deps`, `build-env`, `extras/.../install`); applying an update or a repair; the workspace runner and its files; spawning a coding agent, and answering or instructing one.
- **Reads a stored secret.** A wallet's private key (`/api/bitcoin/wallets/{scope}/export`); a plugin's settings file (`GET /api/webui/plugins/{name}/settings` is unmasked); the SSH server list. In `GET /api/settings` a token reads a mask in place of `LLM_PROVIDERS`, `LLM_CUSTOM_PROVIDERS`, `TTS_PRIMARY_SERVER` and `TTS_FALLBACK_SERVER`.
- **Sends a stored secret somewhere.** Anything that changes a server address while the stored key or password is kept: LLM provider records and custom providers, both provider Test routes, the stored LLM and SOCKS credentials and the SOCKS test, email accounts and their Test routes, the SSH servers and their Test, a device's parts (`PUT /api/devices/{id}`).
- **Moves money.** Setting or deleting a Bitcoin wallet.
- **Changes who can get in, or makes access that outlives the token.** Making or revoking tokens; the login password; provisioning a device (it returns the device's keys); a driver's pairing action; adding a worker-door client.
- **Destroys or locks data.** The backup password, deleting a backup and any restore; creating, rekeying, deleting or moving into the vault; resetting all settings, a plugin's settings file, the prompts, the chat defaults; emptying the prompt-piece trash; deleting a whole memory scope, emptying Mind Palace's trash, deleting a trashed memory for good or forgetting a whole day (a token may still put a memory in the trash and take one back out), or deleting or clearing chats in bulk; a device's firmware sources and your own firmware file.

Each is marked in its table below. Some SETTINGS are closed to a token too, changed from a signed-in browser only: a value that lets code run (`ALLOW_UNSIGNED_PLUGINS`, `PLUGIN_KEYS_URL`, `STORE_URL`, the firmware sources, `SETUP_PENDING`), opens a door (`WEB_UI_HOST`, `WEB_UI_PORT`, `WEB_UI_SSL_ADHOC`, the `MCP_SERVER_*` and `MCP_ROOM_*` keys, `TTS_SHARE_*`, `TTS_SERVER_HOST`, `TTS_SERVER_PORT`), decides what backups exist (`BACKUPS_ENABLED`, `BACKUPS_DIR`, `BACKUPS_EXCLUDE_PATTERNS`, `BACKUPS_ENCRYPT_LOCAL`, the `BACKUPS_KEEP_*` counts), lowers a privacy guard (`PRIVATE_ALLOW_UNFLAGGED_TOOLS`, `VAULT_IDLE_MINUTES`, the `SOCKS_*` routing keys), names a server that a stored key or her words are sent to (`LLM_PROVIDERS`, `LLM_CUSTOM_PROVIDERS`, `EMBEDDING_API_URL`, `SAPPHIRE_ROUTER_URL`, `SAPPHIRE_ROUTER_TENANT_ID`, `TTS_PRIMARY_SERVER`, `TTS_FALLBACK_SERVER`, `SOCKS_HOST`, `SOCKS_PORT`), or decides what her own tools may switch (`AI_TOOLSET_SWITCH_ENABLED`, the `AI_MODEL_SWITCH_*` keys). The list is `browser_only` in `core/settings_homes.json`. A token also writes only keys Sapphire knows (an unknown key name is refused), and cannot send `wake_providers` with a settings save (it installs packages and switches a plugin on). Which model a chat uses is the chat's own setting and stays open. Plugins list their own closed settings (`capabilities.browser_only_settings`): Status's custom commands; Claude Code's binary, permission mode, workspace folder, instructions and budget; the coding harness's sandbox, blacklist and working folder; the SSH blacklist; the browser's login and guard rails; the MCP client's servers; Bitcoin's send limits; the calendar's relay address; the store address; Discord's safety switches; email's "anyone" switches; social's default mode and drop target; Mind Palace's private-model filter. With the browser plugin's "Log in to this Sapphire" switch on, a token's own browser at the MCP door is signed in only while the token holds the **Logged-in browser lane** tick: that browser then has your session, so it reaches everything on this list and everything else you can do, whatever else is ticked. A plugin's own routes can ask for the same (`"browser": true` in its manifest): adding or re-pointing an account, a bot, a phone line or a paired browser (calendar, discord, telegram, twilio, social, wordpress, browser), every OAuth connect, replacing a wallet, Mind Palace's wake tools, watch folders, maintenance and scrub, and the wholesale deletes (a calendar, a social profile, ComfyUI's kept outputs). Private chats are closed to tokens as well.

**Persona keys.** A token made with a `persona` works at `/mcp` only. Anywhere else it counts as no key (401 on an `/api/*` route), so a persona key can never act as a full admin key. It carries ticks like any token: made with "Talk to her", and each tool at the door asks for its own (see [MCP.md](MCP.md)). Deleting its persona leaves it a plain token with no ticks.

### Open routes
No login needed:

| Route | Guard |
|-------|-------|
| `GET /api/health` | none; says only status, instance name, MCP on |
| `GET/POST/PUT /api/events/webhook/{path}` | the webhook task's own secret (`X-Webhook-Secret` or GitHub-style `X-Hub-Signature-256`) when it has one; a task whose secret was cleared answers anyone who knows the path, unless it lets the caller pick the chat: that answers 403 until it has a secret. 1 MB cap |
| `GET /login`, `POST /login`, `GET /setup`, `POST /setup` | form CSRF field, 5 attempts per 60 s per IP |
| `GET /favicon.ico`, `/static/*`, `/user-assets/*` (`user/public/`), `/user-fonts/*`, `/core-widgets/*` | static files |
| The 12 device doors under `/api/devices/{id}/…` | the device's own key as Bearer (see [Devices](#devices)) |

### CSRF
A browser session sends `X-CSRF-Token` on every POST/PUT/PATCH/DELETE. It must equal the session's token, which the server stamps into the page it serves (there is no API to fetch it). A missing or wrong token is **403** "This page is out of date. Reload it and try again." `/login` and `/setup` carry it as the form field `csrf_token`. Bearer-token callers have no cookie and need no CSRF header.

### WebSockets
`/ws/conversation` and `/ws/plugin/{plugin}/{path}` accept the session cookie only (no Bearer), and the `Origin` must match `Host`. A refused handshake is accepted and closed with **4401**. One exception: a plugin socket declared for a device (`"door": "device"`, today the Browser plugin's `pipe`) takes no session; a paired device opens it with a signed proof in the WebSocket subprotocol ([plugin-author/routes.md](plugin-author/routes.md#a-socket-a-device-opens)). `/ws/conversation` also closes 4409 (local conversation mode is on) and 4500 (the session could not start). Plugin sockets also close 4404 (no such socket), 4429 (that plugin already holds 8), 4410 (the plugin unloaded), 1011 (its handler crashed).

### Status codes
- **401**: no login on an `/api/*` route or at `/mcp`, or a persona key used on an `/api/*` route.
- **307**: no login on a page route, **or on `/mcp`**, redirects to `/login` (an MCP client with a missing or wrong token gets this redirect, not a 401). Before setup is done every route, `/api/*` included, redirects to `/setup`.
- **403**: CSRF failure, a wrong vault passphrase, a wrong webhook secret. Never "not logged in".

### Rate Limiting
`/login` and `/setup`: 5 attempts per 60 s per IP. Other buckets count per session (its CSRF token), else per IP, and answer **429**:

| Bucket | Limit per minute |
|--------|------------------|
| `/api/chat` + `/api/chat/stream` | 30 |
| `/api/tts`, `/api/tts/stream`, `/api/tts/preview` (shared) | 30 |
| `/api/transcribe` | 20 |
| `/api/stt/vad-test` | 10 |
| `/api/system/password` + `/api/credentials/download` (shared; ONE bucket for every session: both check the login password) | 5 |
| Devices (login routes) | 240 reads, 60 writes, 1200 glass frames |
| IR codes, wake word library | 60 writes |
| Device doors | 30 per door per caller address; `text` reads and `history` 600 |
| Plugin routes `/api/plugin/*` | 60 GET, 30 other, per plugin per verb (`media: true` and `live: true` GETs unmetered) |
| `/api/setup/easy/hello` | 10 |
| `/api/setup/easy/say`, `listen`, `wake` (shared) | 30 |

---

## Endpoints

### Core

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/health` | Health check, open. `name` when the instance has one, `mcp: true` when the MCP door is on |
| GET | `/api/status` | Unified UI state (prompt, context, spice, TTS/STT readiness) |
| GET | `/api/init` | Mega initialization (all toolsets, prompts, personas, spices, settings) |

### MCP (Model Context Protocol)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/mcp` | Streamable HTTP MCP server, tools only, JSON answers, no session. Off until Settings > MCP Server turns it on (404). Bearer API token (a persona key works here and only here) or the browser session |
| GET | `/mcp` | 405: the door opens no stream of its own |
| DELETE | `/mcp` | 200: there is no session to end |
| GET | `/api/mcp/tools` | Every tool with its state for the settings page: `{enabled, tools: [{name, description, module, plugin, emoji, scoped, exposed, own}]}` |

The door speaks `initialize`, `ping`, `tools/list` and `tools/call`; notifications get 202. It always offers two tools of its own: `ask` (`text`, `chat`, `from`: a turn in that chat, made if missing, her answer as the result) and `tell` (the same without waiting). While Settings > MCP Server takes room invitations (`MCP_ROOM_INVITES`) it adds `room_invite`, `room_reset` and `room_update`. The rest are the tools ticked in settings; tools of plugins that declare scopes are not offered yet. Clients: another Sapphire added as a device, or `claude mcp add --transport http sapphire https://host:8073/mcp --header "Authorization: Bearer <token>"`. Full guide: [MCP.md](MCP.md).

**Persona keys.** An API token made with a persona (`POST /api/system/api-tokens` with `persona`, or the picker under Settings > System > API Keys) is that persona at this door. The client never names a voice or a scope; both come from the persona. These tools are for the client outside and are not in her own toolkit:

| Tool | What it does |
|------|--------------|
| `speak` (`text`) | Says the words on this machine's speakers in the persona's voice, pitch and speed. Returns when said. Waits for her own voice to end, holds the wake word off, and never changes her voice |
| `ding` | Plays a short chime on this machine's speakers |
| `listen` (`seconds`, 3 to 60) | Offered only when `MCP_SERVER_MIC` is on. A chime, then this machine's microphone records until the speaker stops; returns `Heard: "..."`. The wake word's stream is closed for the length of it and brought back after. Refused during a voice turn of her own, a live conversation, or a private chat with a cloud transcriber |
| `memory_save`, `memory_search`, `memory_recent`, `memory_delete` | The persona's own memory scope and no other. Not offered when the persona's memory scope is `default`, `global` or unset: no key holds her scope |
| `room_read`, `room_wait`, `room_post` | A seat at a chat room's door here (a seat added with `door: true`): read the room, wait up to 120 s for the turn, post the line. See [CHAT-ROOM.md](CHAT-ROOM.md) |

`tools/mcp-bridge.py` is a stdio bridge to this door for clients that will not take a self-signed cert (Claude Code). It reads the token from `user/mcp-persona.token` (or `SAPPHIRE_MCP_TOKEN`, or the file named by `SAPPHIRE_MCP_TOKEN_FILE`, so two clients can each hold their own key), answers the handshake itself while she restarts, and serves the last tool list it saw.

### Chat

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/chat` | Send `{text}`, get `{response, notices?}`. Always the active chat: `chat` in the body is ignored (use the stream for a named chat) |
| POST | `/api/chat/stream` | Streaming SSE response. The first line is `{type:"ticket", ticket, chat}`. A send while a turn is live on that chat is **queued** in the chat's inbox, not refused: the body says `{type:"queued", ticket, chat, position}` and closes; the tab rejoins by ticket (`/api/chat/attach`) when the bus says `inbox_ticket`. Typed sends waiting together fold into one turn (`merged`); a dropped one hears `queued_dropped`. Optional `chat` addresses a chat BY NAME (a room's rail bound to its session): the active chat runs as before; any other chat runs pinned to its own stored settings, never the active pointer. Sealed or an inbox refusal → 409, missing → 404. `continue_from` (an assistant turn's timestamp) resumes the chat's last reply in place: no user row is sent or saved, the row is edited on success and untouched on Stop |
| POST | `/api/chat/attach` | Rejoin a turn after losing the feed (`{ticket?, chat?, since?, audio?}`). Turns are server-owned: the engine runs on its own thread and a viewer leaving never ends it. By **ticket** (the stream's first line names it): still queued → **202** `{state:"queued", position}`; live or just finished → replays the ring exact-once after `since` (every SSE line carries `seq`, first line `{type:"attached", audio}`), then follows live; **204** = it ran and is gone; 404 unknown ticket (a restart); 409 sealed chat. `audio: true` asks to hear her — granted only while nothing has been spoken yet. By chat alone: **204** = no live turn; 404 unknown chat; 409 sealed |
| POST | `/api/cancel` | Cancel active stream (`?chat=` scopes to one chat) |
| GET | `/api/events` | SSE event stream (real-time UI updates). A browser's stream ends within about 20 s of a password change. An API token's stream carries no event that names a private chat, and none while the open chat is private |
| GET | `/api/history` | Get chat message history (`?chat=` reads a chat by name; absent = active) |
| GET | `/api/chat/queue` | What waits in a chat's inbox (`?chat=`, else active): ids, sources, lanes, ages, never text |
| POST | `/api/chat/queue/drop` | `{ticket, chat?}`: take a waiting typed turn out of the inbox (the live turn is Stop's job) |

### Perception & cadence

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/perception/{chat}` | `{frames: [{data, media_type}], text, source}`: what she should see next for `chat` (a game board, an mpv watcher). Latest wins; frames are model-only for the next unprompted turn, never persisted. 404 for an unknown or sealed chat |
| POST | `/api/cadence/{chat}/hold` | `{held, ttl?}`: stop her timer's clock where it is, or let it run again. A lease of `ttl` seconds (10-300, default 60) the holder renews; nothing is saved, so a holder that died lets go. On release she waits what was left (30 s at least). A pending moment still fires. Returns the record |
| GET | `/api/cadence/{chat}` | The cadence record for `chat`: `armed, mode (event\|timer), paused, held, next_in, last_at, skips, pending, fired, every, pokes, ttl_in` (event mode fires on every Nth poke). Arming is the room host plugin's business (`/api/plugin/game-room/room/cadence/*`) |

### Slash Commands

See [SLASH-COMMANDS.md](SLASH-COMMANDS.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/commands` | The composer's command menu `{commands}` |
| POST | `/api/commands/run` | `{line}`: run one slash command on `?chat=` (else the active chat). Never enters the turn engine |

### Chat Rooms

A room is a chat with several speakers. Not a room → 404 (except `stop` and `state`, which do not check); a bad request → 400. See [CHAT-ROOM.md](CHAT-ROOM.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/rooms` | List rooms `{rooms}` |
| POST | `/api/rooms` | `{name, purpose?}`: make one; answers its description |
| GET | `/api/rooms/{chat}` | Purpose, rules, seats |
| PUT | `/api/rooms/{chat}` | Purpose and rules (`human_every`, `pause_s`, `max_rounds`, `bots_enabled`, `shuffle`) |
| POST | `/api/rooms/{chat}/seats` | `{persona, name?, door?}` seats a persona (`door: true` = answered at the MCP door by a key that speaks as her); `{device, name?, instructions?}` invites another Sapphire and waits for her decision (minutes) → `{joined, said, seat?}` |
| PUT | `/api/rooms/{chat}/seats/{seat_id}` | Change a seat |
| DELETE | `/api/rooms/{chat}/seats/{seat_id}` | Remove a seat |
| POST | `/api/rooms/{chat}/say` | `{text, images?}` (up to 8 `{data, media_type}`): the person's line, lands between seat turns → `{ticket, state}`; 409 when the inbox refuses |
| POST | `/api/rooms/{chat}/clear` | Wipe the transcript; seats, rules and purpose stay |
| POST | `/api/rooms/{chat}/import` | `{messages?, room?}` from a chat export |
| POST | `/api/rooms/{chat}/start` | Run one more round; `{rounds}` = N rounds before the human rule asks again |
| POST | `/api/rooms/{chat}/stop` | Stop the rounds |
| GET | `/api/rooms/{chat}/state` | The runner's state |
| POST | `/api/rooms/{chat}/voice` | The open room tab's heartbeat (about every 20 s): renews the voice landing lease → `{ok}`. The body is ignored; rounds never wait on the reading |

### Chat Sessions

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/chats` | List all chats |
| POST | `/api/chats` | Create new chat (`{name, settings?}`). Settings keys only code writes are dropped, for every caller: `twilio_hold`, `extra_tools`, `room`, `seat`, `room_guest`, `room_sync`, `surface`, and `mode` = `room`/`seat`/`librarian` |
| GET | `/api/chats/search` | Search chat content (private chats excluded while the vault is sealed) |
| DELETE | `/api/chats/{name}` | Delete chat (also deletes its plugin/playthrough data) |
| POST | `/api/chats/{name}/activate` | Switch active chat |
| GET | `/api/chats/active` | `{active_chat, landing}`: the active chat, and where voice lands right now |
| POST | `/api/chats/{name}/landing` | `{on}`: where voice (wake word, satellites, browser conversation) lands while a room is open; `on: false` clears it. Typed turns stay on the active chat → `{landing, active_chat}`; 404 unknown chat. A landing is a 90 s lease: renew it with `POST /api/rooms/{chat}/voice` about every 20 s, or voice goes back to the active chat without a word |
| GET | `/api/chats/{name}/settings` | Get chat settings |
| PUT | `/api/chats/{name}/settings` | Update chat settings (the same code-only keys are dropped; the stored ones stay) |
| POST | `/api/chats/{name}/rename` | Rename a chat (carries tool images, message rows, and RAG scope along) |
| POST | `/api/chats/{name}/archive` | `{archived: bool}` (default true): set a chat's archived flag; it does not toggle (UI shade — chat stays fully functional) |
| GET | `/api/chats/{name}/export` | Full raw export of one chat (name, settings, messages) |
| POST | `/api/chats/bulk-export` | Export many chats as one JSON document |
| POST | `/api/chats/bulk-export-zip` | Export many chats as a zip, one JSON file per chat |
| POST | `/api/chats/bulk-delete` | Delete many chats in one call (per-chat results). Browser session only: an API token gets 403 |
| POST | `/api/chats/bulk-clear` | Clear messages in many chats (chats survive, histories wiped) Browser session only: an API token gets 403 |
| POST | `/api/chats/{name}/trim` | Turn-snapped middle trim — keep the first A and last B turns |
| POST | `/api/chats/{name}/repair` | Diagnose/repair a chat's unreadable message rows |
| POST | `/api/chats/{name}/compress` | Start the background compress job (summarize history) |
| GET | `/api/chats/compress/status` | Status of the one-at-a-time compress job (UI polls this) |
| GET/PUT | `/api/chats/compress/instructions` | Read or save the compress instructions override; `?kind=daily` reads or saves the `/compact-daily` day wording instead. GET also returns the `default` |
| GET | `/api/chats/{name}/prompt-preview` | The exact system prompt + ghost envelope the next turn would send |
| GET | `/api/chats/compress/preview` | `?chat=`: the days of a chat the daily-summary wording can be tried on (still raw turns, today included), newest first → `{days}`. No model call; 400 bad chat |
| POST | `/api/chats/compress/preview` | `{chat, instructions?, day?}`: what `/compact-daily` would write for one day, nothing saved. One or more real model calls on the chat's own model; 400, 404 unknown chat |
| GET | `/api/chats/{name}/ghost-last` | The ghost envelope the last turn actually sent (in memory since boot) → `{chat, private, ghost, at}`; ghost null = no turn since boot, "" = none; private chats are never kept; 404 sealed/unknown |

### Message History

| Method | Endpoint | Purpose |
|--------|----------|---------|
| DELETE | `/api/history/messages` | Remove messages (by count, user message, or clear all with count=-1) |
| POST | `/api/history/messages/remove-last-assistant` | Remove last assistant message |
| POST | `/api/history/messages/remove-from-assistant` | Remove from last assistant message onward |
| DELETE | `/api/history/tool-call/{id}` | Delete specific tool call |
| POST | `/api/history/messages/edit` | Edit a message. The message-edit routes act on `?chat=` by name when given (a room's rail), else the active chat |
| GET | `/api/history/raw` | Export raw chat history |
| POST | `/api/history/import` | `{messages}`: REPLACE the active chat's messages with these (not an append); 409 while a reply is streaming |

### TTS / STT / Audio

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/tts` | `{text, output_mode: "play"\|"file", voice?, speed?, pitch?, format?}`. `play` (the default) speaks on this machine's speakers and returns JSON; only `file` returns audio bytes (`format`: `mp3` or `wav` to re-encode). 204 nothing to play on purpose, 403 privacy gate, 413 text too long, 503 no audio made; with TTS off, 200 `"TTS disabled"` |
| POST | `/api/tts/stream` | Streaming TTS for known text, as SSE (`tts_stream_start`, `tts_chunk`, `tts_stream_end`). With streaming off or a provider that can't stream, the text is made whole first, then sent the same way. 503 only with TTS off or no engine: fall back to `/api/tts` |
| POST | `/api/tts/preview` | Preview voice sample |
| GET | `/api/tts/status` | Whether her voice is playing now → `{playing, tts_playing}` |
| POST | `/api/tts/stop` | Stop TTS playback |
| POST | `/api/tts/test` | Test TTS provider connectivity |
| GET | `/api/tts/voices` | List voices for active TTS provider |
| POST | `/api/tts/voices` | List voices (with optional api_key for pre-save browsing) |
| POST | `/api/transcribe` | Transcribe audio file |
| GET | `/api/stt/vad-status` | Silero VAD warmup status |
| POST | `/api/stt/vad-test` | Test mic input against the VAD threshold |
| POST | `/api/mic/active` | Set web mic active state (suppresses wakeword) |
| POST | `/api/upload/image` | Upload image for chat |
| GET | `/api/audio/devices` | List audio devices |
| POST | `/api/audio/test-input` | Test input device |
| POST | `/api/audio/test-output` | Test output device |

### Settings

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/settings` | Get all settings |
| GET | `/api/settings/{key}` | Get a single setting |
| PUT | `/api/settings/{key}` | Update a single setting. A key on the browser-only list (see "What a token cannot do") answers 403 to an API token |
| DELETE | `/api/settings/{key}` | Reset a setting to default. A key on the browser-only list answers 403 to an API token |
| PUT | `/api/settings/batch` | Batch update multiple settings. `wake_providers: true` lets a provider switch first install and turn on what the provider needs (a core engine's package set, or a plugin that is off) |
| POST | `/api/settings/reload` | Force reload from disk |
| POST | `/api/settings/reset` | Reset all settings to defaults. Browser session only: an API token gets 403 |
| GET | `/api/settings/help` | Get setting descriptions |
| GET | `/api/settings/help/{key}` | Get help for a specific setting |
| GET | `/api/settings/tiers` | Get hot vs restart-required status |
| GET | `/api/settings/tool-settings` | Get tool-specific settings |
| GET | `/api/settings/chat-defaults` | Get chat default settings |
| PUT | `/api/settings/chat-defaults` | Update chat defaults (the same code-only keys are dropped) |
| DELETE | `/api/settings/chat-defaults` | Reset chat defaults to factory. Browser session only: an API token gets 403 |
| GET | `/api/settings/wakeword-models` | List available wakeword models |

Provider switches are jobs. `STT_PROVIDER`, `TTS_PROVIDER`, `EMBEDDING_PROVIDER`, `WAKE_WORD_ENABLED`, `WAKEWORD_MODEL` (and the legacy `STT_ENABLED` / `TTS_ENABLED` toggles, which map onto their provider key) come back as `"status": "started"` with a notification row id per key (`job`, and `jobs` on the batch). The switch runs in the background under that row; the key lands in config and on disk only when the provider is really ready; `settings_changed` fires on finish with the live value and `ok: true|false`. A request for a key already switching to a different value is refused with `409`. Save an API key or model size in the same batch as its provider and it is written first.

### Credentials & SOCKS Proxy

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/credentials` | List configured credential keys |
| POST | `/api/credentials/download` | `{password, passphrase?}`: every stored key and password in ONE readable file, as a download (JSON; with a passphrase of 10+ characters, sealed in the backup format as `.sapphirekeys`). `password` is the login password, typed again (wrong = 403; 5 tries a minute, counted together with the password change and across every session). Headers `X-Keys-Unreadable` and `X-Keys-Problems` count what the file names as not readable. Nothing reads the file back in. Browser session only: an API token gets 403 |
| PUT | `/api/credentials/llm/{provider}` | Set LLM API key. Browser session only: an API token gets 403 |
| DELETE | `/api/credentials/llm/{provider}` | Remove LLM API key. Browser session only: an API token gets 403 |
| GET | `/api/credentials/socks` | Get SOCKS proxy config |
| PUT | `/api/credentials/socks` | Set SOCKS proxy config. Browser session only: an API token gets 403 |
| DELETE | `/api/credentials/socks` | Remove SOCKS proxy config. Browser session only: an API token gets 403 |
| POST | `/api/credentials/socks/test` | Test SOCKS proxy connection. Browser session only: an API token gets 403 |
| GET | `/api/socks/status` | Trust-strip truth: what the proxy env actually covers right now |

### LLM Providers

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/llm/providers` | List LLM providers |
| PUT | `/api/llm/providers/{key}` | Update provider config. Browser session only: an API token gets 403 |
| PUT | `/api/llm/fallback-order` | Set LLM fallback order |
| POST | `/api/llm/test/{provider}` | Test LLM connection. Browser session only: an API token gets 403 |
| POST | `/api/llm/test-thinking/{provider}` | Probe whether the provider's 'disable thinking' switch actually works. Browser session only: an API token gets 403 |
| POST | `/api/llm/custom-providers` | Add a custom LLM provider. Browser session only: an API token gets 403 |
| DELETE | `/api/llm/custom-providers/{key}` | Remove a custom LLM provider. Browser session only: an API token gets 403 |
| GET | `/api/llm/custom-providers/{key}/models` | Fetch models from a custom provider |
| GET | `/api/llm/presets` | List LLM provider presets |
| GET | `/api/llm/generation-params` | `?provider=&model=`: the `temperature`, `top_p`, `max_tokens` a blank provider-card field inherits for that model |
| POST | `/api/llm/launcher/check` | The wizard's Brain step: add the Sapphire Launcher's LLM if it came up after boot (once), then its status + `added_now`; 409 while settings.json is unreadable |

### Provider Registry (TTS / STT)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/tts/providers` | List TTS providers (core + plugin; a provider of a plugin that is off is listed too, marked `plugin_enabled: false`, with `missing_deps`) |
| GET | `/api/stt/providers` | List STT providers (core + plugin) |

### Embeddings

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/embedding/test` | Test embedding provider |
| GET | `/api/embedding/providers` | List available embedding providers |
| GET | `/api/embedding/integrity` | How the vectors of chat documents and of Mind Palace are stamped, compared with the current provider. A store that could not be read is marked `error` (uncounted), not zero |
| POST | `/api/embedding/reembed` | Re-embed the vectors of chat documents after a provider or model change. Mind Palace re-embeds its own rows |
| GET | `/api/embedding/reembed/status` | Re-embed progress |
| POST | `/api/embedding/reembed/cancel` | Cancel an in-progress re-embed |

### Privacy Vault

Vault state (`{exists, unlocked}`) rides the top-level `vault` key on `GET /api/status`. Wrong passphrase returns **403**, never 401. See [PRIVACY.md](PRIVACY.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/vault/setup` | Create the vault and unlock it (409 if one exists). Browser session only: an API token gets 403 |
| POST | `/api/vault/unlock` | Unlock with the passphrase (idempotent) Browser session only: an API token gets 403 |
| POST | `/api/vault/lock` | Lock now — synchronous; evicts a private active chat first |
| POST | `/api/vault/rekey` | Change the passphrase (needs the current one; lock state preserved). Browser session only: an API token gets 403 |
| POST | `/api/vault/move` | Move a prompt or piece in/out of the vault. Browser session only: an API token gets 403 |
| POST | `/api/vault/move-batch` | Move many at once (`{direction, items:[{kind:'prompt',name}|{kind:'piece',comp_type,key}]}`) — one request, per-item receipts, one change event; 409 if the vault is locked. Browser session only: an API token gets 403 |
| POST | `/api/vault/delete` | `{confirm: "I UNDERSTAND"}`: delete the vault AND every private chat it encrypts (the forgotten-passphrase exit); 400 without the words, 404 no vault, 409 a private chat still answering; 403 in managed mode. Browser session only: an API token gets 403 |

Chat privacy is per-chat: `PUT /api/chats/{name}/settings` with `private_chat`. Membership changes need the vault unlocked (403 otherwise); while sealed, private chats answer as nonexistent on every by-name route.

### System Prompt

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/system/status` | System status (detailed) |
| GET | `/api/system/prompt` | Get current system prompt |
| POST | `/api/system/merge-updates` | Merge missing prompts + personas from app updates |

### Personas

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/personas` | List all personas |
| GET | `/api/personas/{name}` | Get persona details |
| POST | `/api/personas` | Create persona |
| PUT | `/api/personas/{name}` | Update persona |
| DELETE | `/api/personas/{name}` | Delete persona |
| POST | `/api/personas/{name}/duplicate` | Clone persona |
| POST | `/api/personas/{name}/load` | Activate persona on current chat. An API token gets 403 while the open chat is private (the same for `/api/toolsets/{n}/activate`, `/api/prompts/{n}/load`, `/api/spice-sets/{n}/activate`) |
| POST | `/api/personas/from-chat` | Create persona from current chat settings |
| POST | `/api/personas/{name}/avatar` | Upload avatar (max 4MB) |
| DELETE | `/api/personas/{name}/avatar` | Remove avatar |
| GET | `/api/personas/{name}/avatar` | Get avatar image |
| PUT | `/api/personas/default` | Set default persona for new chats |
| DELETE | `/api/personas/default` | Clear default persona |
| GET | `/api/personas/{name}/export.png` | Export persona as a PNG character card (avatar image + full bundle in a `sapphire_persona` tEXt chunk) |
| POST | `/api/personas/import-card` | Import persona from an uploaded PNG character card (multipart; `overwrite_prompt`/`overwrite_avatar`/`overwrite_persona` flags; JSON bundles go through `/api/personas/import`) |
| POST | `/api/personas/import` | Import persona from a portable JSON bundle (legacy format) |
| POST | `/api/personas/release-phantom-scopes` | `{lists: {scope_key: [values]}}`: one-time migration, account scopes saved as a non-existent `default` become none → `{done, changed}`; idempotent |

### Prompts

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/prompts` | List prompts (pack entries with `kind` != `user` are omitted; a `hidden` {name: kind} map rides along for dropdown labels) |
| GET | `/api/prompts/{name}` | Get prompt details |
| PUT | `/api/prompts/{name}` | Create or update prompt |
| DELETE | `/api/prompts/{name}` | Delete prompt |
| POST | `/api/prompts/{name}/load` | Activate prompt on current chat |
| POST | `/api/prompts/reload` | Reload from disk |
| POST | `/api/prompts/reset` | Reset to defaults. Browser session only: an API token gets 403 |
| POST | `/api/prompts/merge` | Merge defaults into current |
| POST | `/api/prompts/reset-chat-defaults` | Reset chat defaults to factory. Browser session only: an API token gets 403 |
| GET | `/api/prompts/components` | List prompt components (hidden pack scaffolding omitted; `hidden_keys` carries their names for missing-ref checks) |
| PUT | `/api/prompts/components/{type}/{key}` | Save prompt component |
| DELETE | `/api/prompts/components/{type}/{key}` | Delete prompt component |
| GET | `/api/prompts/piece-usage` | Usage index: which prompts use each piece (+ dangling refs, vault flags) |
| POST | `/api/prompts/pieces/rename` | Safe rename: moves a piece in its store and repoints every reference |
| POST | `/api/prompts/pieces/strip-danglers` | Strip all references to missing pieces (409 while vault locked) |
| GET | `/api/prompts/pieces/trash` | List trashed pieces (plaintext + unlocked-vault stores) |
| POST | `/api/prompts/pieces/trash` | Soft-delete pieces into the trash |
| POST | `/api/prompts/pieces/trash/restore` | Restore trashed pieces (never overwrites a live key) |
| POST | `/api/prompts/pieces/trash/purge` | Empty the piece trash (both stores while unlocked) Browser session only: an API token gets 403 |
| POST | `/api/prompts/import` | `{name, prompt: {type, content or components, privacy_required}, components?, overwrite?, keep_components?}`: same funnel as persona cards; 409 taken name unless overwrite |
| POST | `/api/prompts/{name}/rename` | `{new_name}`: moves the prompt in its store and repoints chats, personas and continuity tasks; 409 name taken |

### Toolsets

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/toolsets` | List toolsets (?filter=sidebar to exclude module-level) |
| GET | `/api/toolsets/current` | The open chat's toolset and the tools its next turn is given, built from the chat's saved settings: `name`, `function_count`, `enabled_functions`, `prompt_mode`, `has_network_tools` |
| POST | `/api/toolsets/{name}/activate` | Activate toolset |
| POST | `/api/toolsets/custom` | Save custom toolset |
| DELETE | `/api/toolsets/{name}` | Delete toolset |
| POST | `/api/toolsets/{name}/emoji` | Set toolset emoji |
| GET | `/api/functions` | List all available functions |

### Spices

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/spices` | List all spices. A category's `enabled` = it is in the open chat's spice set |
| POST | `/api/spices` | Add a new spice to a category |
| PUT | `/api/spices/{category}/{index}` | Update a spice |
| DELETE | `/api/spices/{category}/{index}` | Delete a spice |
| POST | `/api/spices/category` | Create spice category |
| PUT | `/api/spices/category/{name}` | Rename spice category |
| DELETE | `/api/spices/category/{name}` | Delete spice category |
| POST | `/api/spices/category/{name}/emoji` | Set category emoji |
| POST | `/api/spices/reload` | Reload spices from disk |

### Spice Sets

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/spice-sets` | List spice sets |
| GET | `/api/spice-sets/current` | The open chat's spice set (its `spice_set` setting) |
| POST | `/api/spice-sets/{name}/activate` | Put a spice set on the open chat (saved to the chat) |
| POST | `/api/spice-sets/custom` | Save custom spice set |
| DELETE | `/api/spice-sets/{name}` | Delete spice set |
| POST | `/api/spice-sets/{name}/emoji` | Set spice set emoji |

### Memory

> Her memory is the Mind Palace plugin, which serves its own routes under `/api/plugin/mindpalace/` (see its README in Help → Plugins and [MEMORY.md](MEMORY.md)). The legacy engine's routes (`/api/memory/…`, `/api/knowledge/…`, `/api/goals/…`) left with it in 2.17 and answer 404.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/memory-engine` | What her memory is right now: the engine that runs, `classic-waiting` (old data waits for its import, with the row count) or `none` |
| POST | `/api/memory-engine/import` | Turn Mind Palace on and start the import of the old data. If Mind Palace already runs, the import starts again and copies only what is new. 409 with the reason when there is no memory engine and nothing to import, when another memory engine runs, or when Mind Palace could not be turned on. Browser session only: an API token gets 403 |

### Per-Chat Documents (RAG)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/chats/{name}/documents` | Upload document to chat |
| GET | `/api/chats/{name}/documents` | List chat documents |
| DELETE | `/api/chats/{name}/documents/{file}` | Remove document |
| GET | `/api/chats/{name}/images-in-view` | Pictures she can still see, with turns left |
| POST | `/api/chats/{name}/images-in-view/{id}/hide` | Stop replaying a picture |

### Heartbeat (Scheduled Tasks)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/continuity/tasks` | List scheduled tasks. To an API token: no `trigger_config.secret` or `elevate_key` (the keys are absent), and a private chat's name in `chat_target` reads `__locked__` |
| POST | `/api/continuity/tasks` | Create task → `{status, task_id: <the task>}`. An API token gets 403 if `trigger_config` sets `secret`, `elevate_key`, `allow_elevation`, `elevate_toolset` or `chat_from_payload`, 404 if `chat_target` is a private chat, and is not shown a new webhook's secret |
| GET | `/api/continuity/tasks/{id}` | Get task (an API token: as in the list) |
| PUT | `/api/continuity/tasks/{id}` | Update task. An API token's `trigger_config` keeps the stored secret, passphrase and the three switches above (send back what you read); changing one, or sending `privacy_required: false` on a private task, is 403. For anyone: the privacy flag stays on while the task's prompt cannot be read (asleep in the locked vault) |
| DELETE | `/api/continuity/tasks/{id}` | Delete task |
| POST | `/api/continuity/tasks/{id}/run` | Run task now (the answer carries her reply). An API token gets 403 for a task that answers in a private chat or wears a private prompt |
| POST | `/api/continuity/tasks/{id}/cancel` | Stop a task's in-flight run (the ⏹ on a running card). Ends at the next cancel point — between LLM rounds — and drops queued fires behind it; the task stays enabled. Toggling a task off cancels implicitly |
| GET | `/api/continuity/status` | Scheduler status |
| GET | `/api/continuity/activity` | Recent activity log |
| GET | `/api/continuity/timeline` | Upcoming schedule (future only) |
| GET | `/api/continuity/merged-timeline` | Past activity + future schedule with NOW marker |

### Daemon Events

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/events/sources` | List daemon event sources from loaded plugins |
| POST | `/api/events/emit/{source}` | Emit a daemon event to trigger matching tasks. It is the caller's event: only the caller's own tasks hear it |
| GET/POST/PUT | `/api/events/webhook/{path}` | **No login.** Fires the webhook task matching path + method. A task with a secret needs `X-Webhook-Secret` or `X-Hub-Signature-256` (403 otherwise); 1 MB cap (413); 404 no such webhook → `{status:"triggered", task, queued}`. See [DAEMONS-WEBHOOKS.md](DAEMONS-WEBHOOKS.md) |

### Notifications

See [NOTIFICATIONS.md](NOTIFICATIONS.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/notifications` | Rows (active first, newest first) + counts; `?level=error,warning&source=piper&unread=true&limit=200` |
| POST | `/api/notifications` | A row from the browser `{title, body?, level?, source?, go?, key?}` (that tab painted its toast already) |
| POST | `/api/notifications/read` | Mark everything read (opening the page does this) |
| POST | `/api/notifications/{id}/read` | Mark one row read |
| DELETE | `/api/notifications/{id}` | Remove one row; 409 while it is active |
| DELETE | `/api/notifications` | Remove every row that is not active |
| POST | `/api/notifications/{id}/repair` | Run the row's one-click fix (Try again on a failed download, Repair on a toolset fix) → `{ok, message, row, counts}`; 404 no such row or nothing to repair, 409 already running |

### Backup

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/backup/list` | List backups |
| POST | `/api/backup/create` | Create backup |
| DELETE | `/api/backup/delete/{name}` | Delete backup. Browser session only: an API token gets 403 |
| GET | `/api/backup/download/{name}` | Download backup archive (tar.gz) |
| GET | `/api/backup/health` | Backup trust at a glance: scheduler liveness, newest backup age, sentinel halt |
| POST | `/api/backup/estimate` | Estimate backup size with the given exclude patterns (per-folder breakdown) |
| POST | `/api/backup/restore` | Restore an existing backup over user/ (validates, decrypts if needed, restarts). Browser session only: an API token gets 403 |
| POST | `/api/backup/restore-upload` | Restore from an uploaded backup file. Browser session only: an API token gets 403 |
| GET | `/api/backup/restore-result` | Outcome of the last restore, for the post-reboot banner |
| DELETE | `/api/backup/restore-result` | Dismiss the restore-result banner |
| POST | `/api/backup/send` | `{filename?}` (newest by default): send one backup, sealed, to every device that holds backups → `{status:"sending", filename, targets}`; 409 already sending. `/api/backup/health` says when it landed |
| PUT | `/api/backup/password` | `{password}` (`''` clears): THE backup password (encrypted backups, device/path targets, Remembrance). Stored machine-bound, outside `user/` → `{ok, status}`. Browser session only: an API token gets 403 |

### Agents

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/agents/status` | List agents (?chat=name to filter) |
| GET | `/api/agents/kinds` | the agent kinds plugins declared (available, cloud, conversational, spawn_schema) |
| GET | `/api/agents/chats` | chats with agents (live / kept) — hidden chats left out |
| GET | `/api/agents/list?chat=` | one chat's agents: live (progress, pending question, transcript tail) + rows; chat-local, hidden = 404 |
| POST | `/api/agents/spawn` | `{chat, kind, mission, options}` — the privacy gate reads the chat's own settings. Browser session only: an API token gets 403 |
| GET | `/api/agents/{id}/transcript?chat=` | an agent's transcript ring (chat-local) |
| POST | `/api/agents/{id}/answer` · `/say` · `/stop` | `{chat, value}` — resolve its question · a follow-up turn · end it. `answer` and `say` are browser session only (an API token gets 403); `stop` takes a token |
| GET | `/api/agents/providers` | List available LLM providers for agents |
| POST | `/api/agents/{id}/dismiss` | Dismiss an agent |

### Workspace Runner

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/workspace/run` | Run a command in a workspace project. Browser session only: an API token gets 403 |
| POST | `/api/workspace/stop` | Stop a running workspace process |
| GET | `/api/workspace/status` | Get status of all running workspaces |

### Plugins — Listing & Lifecycle

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/webui/plugins` | List all plugins (loaded, enabled, manifest info) |
| PUT | `/api/webui/plugins/toggle/{name}` | Enable/disable a plugin (live load/unload) Browser session only: an API token gets 403 |
| POST | `/api/plugins/rescan` | Discover newly added plugins without restart. Browser session only: an API token gets 403 |
| POST | `/api/plugins/{name}/reload` | Hot-reload a plugin (unload + load) Browser session only: an API token gets 403 |
| GET | `/api/plugins/{name}/check-deps` | Check a plugin's pip dependencies |
| GET | `/api/system/extras` | The optional package sets core knows (`flash`, …): label, note, installed, the install job in flight |
| GET | `/api/system/extras/{name}` | One set's install state (`idle`/`running`/`done`/`failed`, pip's last lines) — `plugin:{plugin}` for a plugin's own set |
| POST | `/api/system/extras/{name}/install` | Install a set in the background (core/extras.py); one at a time; refused on hosted installs. Browser session only: an API token gets 403 |
| POST | `/api/plugins/{name}/install-deps` | Install a plugin's declared packages (`pip_dependencies` and the optional `extra`) in the background through core's one pip engine; returns the job state, poll `GET /api/system/extras/plugin:{name}`; the plugin reloads when pip is done. conda/venv only; refused on hosted installs. Browser session only: an API token gets 403 |
| PUT | `/api/plugins/{name}/surfaces` | Set where the plugin's presence injections show up |
| POST | `/api/plugins/{name}/build-env` | Build (or rebuild) a plugin's dedicated conda env in the background. Browser session only: an API token gets 403 |
| GET | `/api/plugins/{name}/env-status` | Env build/readiness status + build log tail (UI polls this) |
| DELETE | `/api/plugins/{name}/env` | Remove a plugin's conda env (services stop; rebuild any time) |

### Plugins — Install & Uninstall

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/api/plugins/install` | Install plugin from GitHub URL or zip upload. Browser session only: an API token gets 403 |
| DELETE | `/api/plugins/{name}/uninstall` | Uninstall user plugin (unload + delete). Browser session only: an API token gets 403 |
| GET | `/api/plugins/{name}/check-update` | Check for updates from install source |
| POST | `/api/plugins/{name}/revert` | Swap a plugin back to the version retained by its last update. Browser session only: an API token gets 403 |
| POST | `/api/plugins/{name}/purge` | Delete everything the plugin stores about you (its state files + its per-chat data rows + the accounts you connected in it, with their stored passwords); it stays installed and configured. A running plugin is stopped first and started again after. Sealed chats' rows are skipped and counted. Browser session only: an API token gets 403 |

### Plugin Routes & Sockets

What a plugin declares in its manifest. See [plugin-author/routes.md](plugin-author/routes.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET/POST/PUT/DELETE | `/api/plugin/{plugin}/{path}` | The plugin's own HTTP routes. Session login, or a Bearer matching the key the plugin keeps in `user/plugin_state/{plugin}_mcp_key.json`. A non-object JSON body arrives as `{}`; 404 no such route |
| WS | `/ws/plugin/{plugin}/{path}` | The plugin's own WebSocket (`capabilities.sockets`). Session cookie + same origin, or a paired device's proof for a socket declared `"door": "device"`; 8 per plugin; close codes under [WebSockets](#websockets) |

### Store (read-only proxy of sapphireblue.dev catalog)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/store/status` | Whether the store is on, its base URL and cache TTL → `{enabled, base, cache_ttl}` (nothing is probed) |
| GET | `/api/store/categories` | List plugin categories with counts |
| GET | `/api/store/plugins/list` | List/search store plugins (`q`, `category`, `featured`, `sort`, `page`, `per_page`) |
| GET | `/api/store/plugins/{slug}` | Single plugin detail (description, screenshots, version, author) |
| GET | `/api/store/personas/list` | List/search store personas (same query params as plugins) |
| GET | `/api/store/personas/categories` | Persona categories with counts |
| GET | `/api/store/personas/{slug}` | Detail page for one persona |
| POST | `/api/store/personas/{slug}/install` | Download a persona's PNG card and import it (the same overwrite flags as import-card, here as query parameters) |

### Dashboard

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/dashboard/system-info` | Mem usage, thread count, uptime, disk stats, display name |
| GET | `/api/dashboard/component-status` | TTS/STT/wakeword/LLM readiness states |
| GET | `/api/dashboard/widgets` | List active widget panels for the user's dashboard |
| PUT | `/api/dashboard/widgets` | Save the user's panel layout (order, sizes, settings) |
| GET | `/api/dashboard/widgets/available` | List widgets registered by enabled plugins |

### Plugin Settings

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/webui/plugins/{name}/settings` | Get plugin settings. Browser session only: an API token gets 403 |
| PUT | `/api/webui/plugins/{name}/settings` | Save plugin settings. A key the plugin lists under `browser_only_settings` answers 403 to an API token |
| DELETE | `/api/webui/plugins/{name}/settings` | Reset plugin settings. Browser session only: an API token gets 403 |
| GET | `/api/webui/plugins/config` | Get plugin config metadata |

### Apps, Games & Themes

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/apps` | List plugin apps (plugins with an app/ directory) |
| PUT | `/api/apps/pins` | `{name, pinned}`: pin or unpin an app on the Apps menu; answers like `GET /api/apps`. 400 for an app with a place in the rail, 404 unknown |
| GET | `/api/games` | List games registered via `capabilities.games` (empty unless game plugins are enabled) |
| GET | `/api/themes` | List all themes (core + plugin manifest themes) |
| GET | `/api/motions` | List motion themes (animation layer) |

### Scene Backgrounds

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/backgrounds` | List the scene library (`[{name, url, thumb}]`) |
| GET | `/api/backgrounds/{name}` | Serve a scene image (`?thumb=1` for thumbnail) |
| POST | `/api/backgrounds` | Upload a scene (re-encoded to webp, full + thumb) |
| DELETE | `/api/backgrounds/{name}` | Delete a scene (full + thumb) |

### Fonts

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/fonts` | Font registry + downloaded state (Visual tab's Type cards) |
| GET | `/api/fonts/file/{family}` | Serve a downloaded font file |
| POST | `/api/fonts/download` | Fetch a pinned font (SOCKS-aware), verify sha256, install atomically |

### Video Guide

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/videos` | Multi-channel video feed for the in-app Video Guide (cached; `?refresh=1` re-fetches) |

### Home Assistant Plugin

No routes of its own since 2.0.0. A Home Assistant is a device: `/api/devices` adds, tests and runs it, and `GET /api/devices/{id}/things` lists what is behind it, each with what it is doing now.

### Email Plugin

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/webui/plugins/email/credentials` | Get email credentials |
| PUT | `/api/webui/plugins/email/credentials` | Save email credentials. Browser session only: an API token gets 403 |
| DELETE | `/api/webui/plugins/email/credentials` | Remove email credentials |
| POST | `/api/webui/plugins/email/test` | Test email connection. Browser session only: an API token gets 403 |
| GET | `/api/email/accounts` | List email accounts (multi-scope) |
| PUT | `/api/email/accounts/{scope}` | Set email account for scope. Browser session only: an API token gets 403 |
| DELETE | `/api/email/accounts/{scope}` | Remove email account for scope |
| POST | `/api/email/accounts/{scope}/test` | Test email account (older route; the Email page tests through the plugin route below) Browser session only: an API token gets 403 |

The four `/api/webui/plugins/email/…` rows above are the older single-account form: they act on the account named `default`. The Email page (Apps > Email) and the account editor use the plugin's own routes, under `/api/plugin/email/`:

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/plugin/email/folder` | `?scope=&folder=&page=&q=&unread=`: one folder's page of mail, newest first, with the folder list and its counts |
| GET | `/api/plugin/email/counts` | `?scope=`: the folder list with message counts |
| GET | `/api/plugin/email/message` | `?scope=&id=&read=1`: one mail, for reading (`id` is `folder:uid`) |
| GET | `/api/plugin/email/attachment` | `?scope=&id=&n=`: one attachment, always as a download |
| POST | `/api/plugin/email/move` | `{scope, ids, to}`: to a role (archive, spam, trash, inbox…) or a folder name |
| POST | `/api/plugin/email/mark` | `{scope, ids, mark}`: read, unread, starred, unstarred |
| POST | `/api/plugin/email/send` | `{scope, mode, id, to, cc, bcc, subject, body, draft}`: send, reply, forward, or save a draft |
| POST | `/api/plugin/email/test` | Log in for reading and for sending with what is in the form (certificates checked); no mail is sent, each half answers for itself |
| GET | `/api/plugin/email/certs` | The certificates the person has trusted; with `?scope=`, where that account's two servers stand now |
| POST | `/api/plugin/email/trust` | `{host, port, which, fingerprint}`: trust that exact certificate for that server. Browser session only: an API token gets 403 |
| POST | `/api/plugin/email/untrust` | `{host, port}`: check that server the normal way again |

### GitHub Plugin

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/github/accounts` | List GitHub accounts (multi-scope) |
| PUT | `/api/github/accounts/{scope}` | Set GitHub account (PAT) for scope |
| DELETE | `/api/github/accounts/{scope}` | Remove GitHub account for scope |

### Bitcoin Plugin

| Method | Endpoint | Purpose |
|--------|----------|---------|
Write a wallet through the plugin's own routes: they ask before a key is replaced and let go of everything that named a deleted wallet. A replaced key is money gone for good.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/bitcoin/wallets` | List bitcoin wallets (scope, label, address; never a key) |
| PUT | `/api/plugin/bitcoin/wallet/{scope}` | `{wif?, label?, generate?, replace?}`: make a wallet, rename one, or put a new key in one. A key already there is replaced only when `replace` names it (the wallet's current address, or `"unreadable"` for a key this machine cannot decrypt); without it the answer is 409 with `needs_replace`, `old_address` and `new_address`. `generate` never replaces a key (409). No answer ever repeats a key. Browser session only: an API token gets 403 |
| DELETE | `/api/plugin/bitcoin/wallet/{scope}` | Delete the wallet and release every chat, persona and task that named it; 404 unknown |
| POST | `/api/plugin/bitcoin/check/{scope}` | Balance → `{scope, address, balance_sat, balance_btc, coins}`; 409 no readable key, 502 the block explorers did not answer |
| GET | `/api/plugin/bitcoin/sends/{scope}` | The last 20 rows of the send ledger for that wallet, newest first → `{scope, sends: [{ts, to, btc, fee, txid, status, why, chat}]}` |
| GET | `/api/plugin/bitcoin/qr/{scope}` | `?amount=` optional: a pay-me QR → `{address, uri, png}` (png is base64); 404 no wallet, 503 the QR package is missing |
| GET | `/api/bitcoin/wallets/{scope}/export` | Export one wallet **including its private key** (for your own backup file) Browser session only: an API token gets 403 |
| PUT | `/api/bitcoin/wallets/{scope}` | Older core route, kept for old clients. `{wif?, label?, generate?}`: makes a wallet or renames one. It never replaces a key: 409 when the wallet exists and the key differs, or on `generate` for a wallet that exists. Browser session only: an API token gets 403 |
| DELETE | `/api/bitcoin/wallets/{scope}` | Older core route: removes the wallet but does NOT release the chats, personas and tasks that named it. Use the plugin route. Browser session only: an API token gets 403 |
| POST | `/api/bitcoin/wallets/{scope}/check` | Older core route: balance → `{success, address, balance_btc, balance_sat}` |

### Calendar Plugin

The Google account of a calendar is kept by core (one per calendar name); everything else is the plugin's own.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/gcal/accounts` | List Google accounts, one per calendar name |
| PUT | `/api/gcal/accounts/{scope}` | Set a calendar's Google account (own client ID, or blank for Easy Connect) |
| DELETE | `/api/gcal/accounts/{scope}` | Remove a calendar's Google account |
| GET | `/api/plugin/calendar/calendars` | List calendars (also the chat sidebar's calendar dropdown) |
| PUT / DELETE | `/api/plugin/calendar/calendars/{name}` | Add / delete a calendar |
| GET | `/api/plugin/calendar/events?start=&end=&calendar=` | Events in a range, repeats expanded, with links and refresh state |
| POST | `/api/plugin/calendar/events` | Add an event (`to`: `local` or a link id) |
| PUT / DELETE | `/api/plugin/calendar/events/{id}` | Change / delete an event (`day`: one occurrence) |
| GET / POST | `/api/plugin/calendar/links` | List a calendar's links / link an ICS address, a Google calendar, or a calendar of a CalDAV account |
| PUT / DELETE | `/api/plugin/calendar/links/{id}` | Rename or recolour / unlink |
| GET / POST | `/api/plugin/calendar/accounts` | `?calendar=`: its CalDAV accounts / add one: `{calendar, preset, server?, username, password? or email_account?, label?}` (iCloud, Fastmail, Nextcloud, Yahoo, any CalDAV server) |
| PUT / DELETE | `/api/plugin/calendar/accounts/{account_id}` | Change an account (a blank password keeps the stored one) / remove it: its links and their copies go, the server is untouched |
| GET | `/api/plugin/calendar/config` | The plugin's own settings and their form |
| POST | `/api/plugin/calendar/target` | Where a calendar's new events go |
| POST | `/api/plugin/calendar/sync` | Refresh linked calendars now |
| GET | `/api/plugin/calendar/auth` `callback` `status` | Google sign-in |
| POST | `/api/plugin/calendar/disconnect` | Forget a calendar's Google tokens |

### SSH Plugin

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/webui/plugins/ssh/servers` | Get configured SSH servers. Browser session only: an API token gets 403 |
| PUT | `/api/webui/plugins/ssh/servers` | Replace SSH servers list. Browser session only: an API token gets 403 |
| POST | `/api/webui/plugins/ssh/test` | Test SSH connection. Browser session only: an API token gets 403 |

### Avatars

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/avatars` | Get avatar paths for user/assistant |
| POST | `/api/avatar/upload` | Upload avatar (max 4MB) |
| GET | `/api/avatar/check/{role}` | Check if avatar exists for role |
| GET | `/api/avatar/{filename}` | Serve avatar file |

### Devices

Login required, except the 12 doors a device opens with its own key (marked **Device key**: `Authorization: Bearer <device key>`; 401 says the same for a wrong key and an unknown device). Devices routes answer 404 on a hosted install (all but `GET /api/devices/face-feed`). See [DEVICES.md](DEVICES.md) and [Satellite Protocol](SATELLITE-PROTOCOL.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/devices` | Every device with its status, and the device types |
| POST | `/api/devices` | Add a device. Browser session only: an API token gets 403 |
| GET | `/api/devices/{id}` | One device: settings, status, what it can do |
| PUT | `/api/devices/{id}` | Change a device. `locked` is a map `{capability: bool}` and changes only the capabilities it names. Browser session only: an API token gets 403 |
| GET | `/api/devices/found/{driver}` | What that driver can see right now, for a pick list: `{found: [{id, name, kind}]}`. `?device=<id>` lends a saved device's settings to the look |
| POST | `/api/devices/found/{driver}/do` | `{id, do, config}`: a button under a pick-list entry (a phone's Pair), before it is a device. Browser session only: an API token gets 403 |
| POST | `/api/devices/provision` | `{label, driver?, location?, mac?, replace?, sapphire?}`: a board set up from the browser: the device row, two fresh keys, Sapphire's LAN address and cert. The page carries them to the board over USB. Browser session only: an API token gets 403 |
| GET | `/api/devices/here` | This machine's likely LAN addresses `{sapphire, addresses}` |
| DELETE | `/api/devices/{id}` | Remove a device and its stored secrets |
| POST | `/api/devices/{id}/connections` | `{driver, config}`: add a connection (a part) to a device. Browser session only: an API token gets 403 |
| DELETE | `/api/devices/{id}/connections/{driver}` | Remove one connection |
| POST | `/api/devices/{id}/test` | Check the device now. Answers `{status, device}`: a device may have just said what it has |
| POST | `/api/devices/{id}/run` | Run one action. Answers `{text, ok, images?}` |
| GET | `/api/devices/{id}/screen/stream` | What the board's glass takes, who has claimed it, the stream's status |
| POST | `/api/devices/{id}/screen/frame` | Body = one JPEG frame for the glass (newest wins, paced to the board) |
| DELETE | `/api/devices/{id}/screen/stream` | End the cast |
| POST | `/api/devices/{id}/wake` | Device key. Its wake word fired: may it take this one? → `{yours}` |
| POST | `/api/devices/{id}/voice` | Device key. A satellite sends what it heard, as the body with an `audio/*` Content-Type or as the form file `audio` |
| POST | `/api/devices/{id}/room` | Device key. A piece of room audio during a capture; headers `X-Capture`, `X-Chunk`, `X-Fires`, `X-Fire-Count`, `X-Test`, `X-Model`. `accepted: false` tells the board to stop |
| POST | `/api/devices/{id}/text` | Device key. Typed text (`text/plain` or `{text}`, 16 KB); her reply reaches the screen through `text` events |
| GET | `/api/devices/{id}/text` | Device key. A piece of her reply: `?msg=&from=&max=` (no `msg` = the latest) |
| POST | `/api/devices/{id}/press` | Device key. `{button, how: short\|long\|double, job?}`: a button press set to reach her |
| POST | `/api/devices/{id}/ask` | Device key. `{job: stop\|backup}`: work with no chat turn → `{ok, accepted, job, said}` |
| GET | `/api/devices/{id}/chats` | Device key. The chats it may pick from `{ok, chat, chats}`; a private chat is never named |
| POST | `/api/devices/{id}/chat` | Device key. `{name}`: the chat it talks in |
| GET | `/api/devices/{id}/history` | Device key. That chat read back: `?before=&max=`, newest first, with a cursor |
| GET | `/api/devices/{id}/events` | Device key. SSE stream of what that satellite's light and screen should show |
| GET | `/api/devices/face-feed` | Her face as a feed: which avatar, on which boards, what went to each |
| PUT | `/api/devices/face-feed/source` | `{source: "<avatar>" or "off"}`: which avatar is her face on her screens; 422 unknown avatar |
| POST | `/api/devices/{id}/face/shown` | Device key. `{shown: bool}`: her tile came up on, or left, the board's lit screen (firmware 1.0.0) → `{ok}` |

### Firmware & Flasher

Login, the Devices limits, 404 on a hosted install.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/devices/firmware` | `{boards, sources: [{source, official, on, error, boards}], error}` |
| PUT | `/api/devices/firmware/sources` | `{sources: [...], off: [...]}`: your firmware sources in order, and the ones switched off; 422 bad. Browser session only: an API token gets 403 |
| POST | `/api/devices/firmware/own` | Multipart `file`: your own firmware, kept as board `own`; 413 too large. Browser session only: an API token gets 403 |
| GET | `/api/devices/firmware/{board}/{path}` | One part's bytes (fetched and cached on first ask) |
| GET | `/api/devices/flash/ports` | Serial ports on this machine `{ports}` |
| POST | `/api/devices/flash/chip` | `{port}`: what chip is there |
| POST | `/api/devices/flash/start` | `{port, board}`: flash in the background, one at a time |
| GET | `/api/devices/flash/status` | `{state: idle\|getting\|writing\|done\|failed, percent, text, error}` |
| POST | `/api/devices/flash/ask` | `{port, line, wait?}` (1-60 s): send a line to the board's console → its answer |
| POST | `/api/devices/flash/close` | `{port}`: let go of the port |

### IR Codes

Writes 60/min; a library error is 400.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/ir/library` | `{appliances, brands}`: every appliance and its named codes, plus built-in brands |
| POST | `/api/ir/appliance` | `{name, brand?}`: a new, empty appliance |
| POST | `/api/ir/import` | `{brand, appliance?}`: seed an appliance from a brand's built-in codes |
| POST | `/api/ir/command` | `{appliance, command, protocol: "nec", addr, cmd}` (hex bytes): add or replace a code |
| DELETE | `/api/ir/library/{appliance}` | Remove an appliance |
| DELETE | `/api/ir/library/{appliance}/{command}` | Remove one command |

### Wake Word Library

Writes 60/min. See [VOICE.md](VOICE.md).

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/wakeword/library` | `{models, listeners, families}` (no file paths) |
| POST | `/api/wakeword/library` | Multipart `file` (`.onnx` or `.tflite`), `manifest?`, `name?`, `phrase?`, `overwrite?`; 409 name taken, 413 too large |
| DELETE | `/api/wakeword/library/{family}/{name}` | Remove; allowed while in use, answers `used_by` |
| GET | `/api/wakeword/library/{family}/{name}/file` | The model's bytes |
| POST | `/api/wakeword/switch` | `{listener, model}`: listener `this computer` or a device id; model a name, `''` or `own` |

### Shared Worker Doors

Who may use this computer's shared workers. A door is `kokoro`, or a loaded plugin with a client mode.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/worker-door/{door}` | `{clients, seen, address}` |
| POST | `/api/worker-door/{door}` | `{name, address?}` → `{name, pairing}`: the pairing string to paste on the client, shown once. Browser session only: an API token gets 403 |
| DELETE | `/api/worker-door/{door}/{name}` | Remove a client |

### Conversation Mode

| Method | Endpoint | Purpose |
|--------|----------|---------|
| WS | `/ws/conversation` | Browser conversation-mode WebSocket — connecting starts the mode; a deliberate close ends it, while a dropped connection is held for a short grace period so the tab can resume (session-cookie auth only) |
| GET | `/api/runtime/true-speech` | Current true-speech (conversation) mode state — ephemeral, for UI load-state |
| PUT | `/api/runtime/true-speech` | Enter/exit true-speech mode (continuous listen, no wakeword) |

### Setup Wizard

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/setup/state` | Where setup stands: `complete`, the `step` to resume at, `consent` time, the `mode` picked (`easy`, `advanced` or empty) and the `modes` offered, the `steps` of that mode that apply here, `managed`, `docker`, and `packages` (tts/stt/wakeword sets installed) |
| PUT | `/api/setup/state` | `{complete?: bool, mode?: 'easy'\|'advanced', step?: id, consent?: true}`; the server stamps the consent time; a step that is not one of the mode's is a 400 |
| GET | `/api/setup/easy` | What Easy setup picks for this computer: `rows` (voice, ears, wake word: `text`, `why`, `note`, `was`, and the `settings` Finish saves), `gpu` (`state`, `name`, `usable`, and `free_mib`: what is free on the card now, which decides whether her voice and ears go on it), and `labels` (provider names by key under `tts` and `stt`, and each wake word's phrase by model under `wakeword`). `rerun` is true once setup was finished: then nothing is staged, and a row whose setting differs from the pick carries `current` (what is set, shown with the pick offered). `sound`: this computer has a sound system of its own to test, with `speakers` and `mic` (a real input, not only the sound server's own) saying which test to offer, and `sound_why` saying why not when it should have one and cannot be reached |
| POST | `/api/setup/easy/say` | The Easy page's speaker test, on this computer's speakers: `{ok, kind, device, why, busy, error}`. `kind` is `voice` (her line reached the speakers: the route waits for playback to start) or `tone` (she cannot yet, or made no sound, `why` says so, a test tone played). One test at a time. Installs nothing |
| POST | `/api/setup/easy/listen` | The Easy page's microphone test, on this computer's microphone: JSON lines `{warn, spoken}` (she is saying she will listen; `spoken` false = she has no voice yet and only the beeps play), `{count: 3..1}` with each beep, `{mic}`, `{level}`..., `{clear}` (the microphone is closed again; a ping and "Done" play on this computer), `{thinking}`, then one with `done`: `{error}`, `{heard: false, why?}` (`why` = the microphone sent pure silence: muted or blocked), or `{heard: true, text, ears, busy}` (`ears` = why there are no words when her ears are not ready). This computer warns the room before its microphone opens: "I am going to listen to your microphone in 3 seconds" in her voice (skipped when she has none), then a beep a second for three seconds. Up to 6 s, ends after speech and a second of quiet; the wake word is paused for the take. A browser session only: an API token gets 403 |
| GET | `/api/setup/easy/status` | The light on each Easy row, for what is live now: `{voice, ears, wake}`, each `{state, why, busy}` with state `ok`, `loading` (being set up, or its engine is still starting), `blocked` (it works, and a setting keeps it from this computer, such as Play speech here), `failed` (its last switch failed and nothing is set, or it did not load) or `off`. `busy`: its switch job runs now. The page polls only while something is `loading` |
| POST | `/api/setup/easy/hello` | The Brain row's test: the LLM Auto would use says hello. `{ok, text, name, why}` |
| POST | `/api/setup/easy/wake` | The Wake row's test: waits up to 8 s for the wake phrase and says only whether it was heard, `{ok, heard, why, busy}`. Nothing is recorded |
| GET | `/api/setup/easy/brain` | The Easy page's Brain row `{state, text, hint}`: `running` (the launcher's LLM), `ok` (another provider answers), `loading` (starting, or still downloading: the text carries the percent), `stopped` (installed, not running), `none`. When nothing answers on the launcher's port the launcher itself is asked (`--llm-status`, only when its `llm.json` names it). `?light=true` is the page's poll (the launcher only) Side effect: each call adds the Sapphire Launcher's LLM as a provider if it came up since boot (once) |
| GET | `/api/setup/featured` | The plugins the wizard offers `{featured: [{name, group, title, blurb, description, icon, enabled, loaded, missing_deps}]}` |

The wizard itself is the `#setup` view: it hosts the real Settings tabs, so provider readiness and model downloads are the provider switch jobs and their notification rows (above). Provider status and package checks have no routes of their own any more.

### Metrics (Token Usage)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/metrics/enabled` | Check if metrics tracking is enabled |
| PUT | `/api/metrics/enabled` | Toggle metrics tracking |
| GET | `/api/metrics/summary` | Aggregate token usage summary (?days=30) |
| GET | `/api/metrics/breakdown` | Usage broken down by model (?days=30) |
| GET | `/api/metrics/daily` | Daily usage for charting (?days=30) |

### System Updates & Integrity

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/system/update-check` | Check for Sapphire updates |
| POST | `/api/system/update` | Apply update. Browser session only: an API token gets 403 |
| DELETE | `/api/system/update` | Cancel a scheduled update that hasn't applied yet |
| GET | `/api/system/last-update-result` | Result of the most recent deferred update attempt (read-once, then cleared) |
| GET | `/api/system/integrity` | Verify the core install against the shipped manifest (SHA256) |
| POST | `/api/system/integrity/repair` | Restore files that don't match the manifest (git installs), per-file status. Browser session only: an API token gets 403 |
| GET | `/api/system/gpu` | Whether torch can use the NVIDIA card: the boot probe's verdict, the `install` plan, `pending`, `last_install`, `whisper`. `?refresh=1` re-probes in the background |
| POST | `/api/system/gpu/install` | Queue the GPU torch install and restart (pip runs before Sapphire loads). 400 nothing to install, 503 no restart in this run mode |
| POST | `/api/system/restart` | Restart Sapphire |
| POST | `/api/system/shutdown` | Shutdown Sapphire |

### API Tokens

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/system/api-tokens` | List API tokens → `{tokens: [{id, name, persona, last4, created_at, last_used_at, permissions, permissions_set}], ticks: [{id, label, words}]}`. An API token is shown its own row only |
| PUT | `/api/system/api-tokens/{token_id}` | `{permissions: [tick, ...]}`: set what the key may do (ticks: `talk`, `chats`, `shape`, `outside`, `machine`, `bulk`, `browser`); 400 unknown tick, 404 unknown key. Browser session only: an API token gets 403 |
| POST | `/api/system/api-tokens` | Create a named API token. Optional `persona`: the persona it speaks as at the MCP door (400 when there is no such persona). Browser session only: an API token gets 403 |
| DELETE | `/api/system/api-tokens/{token_id}` | Revoke an API token. Browser session only: an API token gets 403 |
| POST | `/api/system/password` | Change the login password (`{current, new}`; verifies the current one, 5/min, 10+ chars and ≤72 bytes). The calling tab stays logged in; **every other session is logged out**. Named bearer tokens are unaffected. Browser session only: an API token gets 403 |

### Media (Tool-Generated Images)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/tool-image/{id}` | Serve tool-generated image |

### Docs

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/docs` | List documentation tree |
| GET | `/api/docs/search` | Search across all docs (?q=query) |
| GET | `/api/docs/{path}` | Get raw markdown content of a doc |

### Pages, Static Assets & Plugin Web

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/` | The app (login) |
| GET/POST | `/login` | Login page and form (**no login**; form CSRF field, 5/60 s per IP) |
| GET/POST | `/setup` | First-run password page and form (**no login**; same guards) |
| POST | `/logout` | End this session |
| GET | `/favicon.ico` | **No login** |
| GET | `/static/*`, `/user-assets/*`, `/user-fonts/*`, `/core-widgets/*` | **No login.** App files, `user/public/`, downloaded fonts, built-in dashboard widgets |
| GET | `/plugin-web/{name}/{path}` | Serve plugin web/app assets |
| GET | `/workspace/{project}/{path}` | Serve Claude Code workspace files. Browser session only: an API token gets 403 |
| GET | `/cdn-cache/{path}` | Serve locally cached third-party assets |

---

## Reference for AI

Sapphire API reference for programmatic access. Single FastAPI server, `https://localhost:8073`; login-gated except the open routes below.

AUTH:
- Browser: session cookie via /login (30-day sessions). Mutations (POST/PUT/PATCH/DELETE) need header `X-CSRF-Token` = the session token stamped into the page; wrong/missing = 403
- Programmatic: `Authorization: Bearer <token>` — named API tokens minted at Settings > System > API Keys (full value shown ONCE at creation; list shows last-4; minting and revoking need a browser session)
- Browser session only (a token gets 403): plugin install/uninstall/purge; system update and integrity repair; api-tokens POST/DELETE; system password; backup password, delete, restore, restore-upload; vault setup/rekey/move/move-batch/delete; settings reset; DELETE of a memory/goals/knowledge/people scope; workspace run and /workspace files; plugin routes declared `"browser": true` (remembrance account/password/restore/backup delete, mindpalace scope delete, trash empty, trash delete-for-good and day delete)
- Also browser only since 2.17 (v3 rung 4): plugin toggle/reload/rescan/revert/install-deps/build-env, extras install; agents spawn/say/answer; bitcoin wallet PUT and export; GET and DELETE of a plugin's settings file; llm providers PUT, custom-providers POST/DELETE, llm test and test-thinking; credentials llm and socks (PUT/DELETE) and socks test; email account PUT and both email tests; ssh servers GET/PUT and ssh test; devices PUT {id}, provision, found/do; worker-door POST; prompts reset, pieces trash purge, chat-defaults reset (both doors)
- A token: writes only known setting keys; cannot send `wake_providers`; reads a mask for LLM_PROVIDERS, LLM_CUSTOM_PROVIDERS, TTS_PRIMARY_SERVER, TTS_FALLBACK_SERVER
- The model a chat uses = that chat's `llm_primary`/`llm_model` (chat settings): open to a token
- Tasks for a token: secrets (`secret`, `elevate_key`) never served, never set; grants (`allow_elevation`, `elevate_toolset`, `chat_from_payload`) not settable; `chat_target` private = 404; `/run` of a private task = 403; privacy flag not removable
- Chat settings, any caller: code-only keys dropped (twilio_hold, extra_tools, room, seat, room_guest, room_sync, surface, mode room/seat/librarian)
- A token cannot re-dress the open chat while it is private (toolset activate, prompt load, spice-set activate, persona load, functions enable = 403)
- TOKEN PERMISSIONS (2.17, core/token_perms.py): every token reads; ticks per key: talk, chats, shape, outside, machine, bulk (browser = later). Core routes classed in core/token_classes.json by `METHOD /template`; plugin routes by `"class"` in plugin.json (read, chat, memory, shape, config, accounts, outbound, personal, devices, jobs, files, data); no class = refused to every token (a plugin not shipped: GET = read, other = needs `machine`). 403 names the tick. Checked in require_login and the plugin dispatcher. A key with no `permissions` field (made before) = read only. New keys store the secret under `key` (an older install refuses them)
- What a key READS (2.17): Mind Palace's page routes give a key the stranger's view: no private-model memory, person, goal, document or day, no keyed memory (the person's browser sees all); its workbench reads (dedup candidates, librarian preview/report/dedup-preview, import removed, console peek) need `shape`; ComfyUI lists and serves no private-chat clip to a key; `/api/tool-image/{id}` 404s a private chat's picture; `/api/avatar_feed/stream` is browser only; a key's `/api/events` stream ends within ~20 s of its revoke
- Also browser only (4T-0): POST /api/devices, devices connections POST, vault unlock, memory-engine import; settings STT_FIREWORKS_API_KEY, TTS_ELEVENLABS_API_KEY, EMBEDDING_API_KEY, DECISION_API_KEY; update-skip (POST and DELETE); a notification's repair button (POST /api/notifications/{id}/repair); a plugin's slash command through POST /api/commands/run (core's commands stay class chats)
- For a token: a private task does not exist (not listed, 404 by id); `POST /api/devices/{id}/run` runs WITHOUT owner rights (the device's locks and owner-only/danger rules apply); backup create = `manual` only; a plugin settings PUT answers with the keys sent, not the file; a room import drops guest and door seats; the game room's `session` names a chat like `chat` does (private = 404); `/api/system/status`, `/api/system/prompt`, `/api/toolsets/current`, `/api/functions`, `/api/personas/from-chat` and the game room with no session = 403 while the open chat is private; the agents, rooms and compress-status lists leave private chats out; the palace ledger gives the locked-vault view
- Bearer auth needs no CSRF token
- Persona key (token made with `persona`): works ONLY at /mcp; on any other route it counts as no key (401 on /api/*)
- Open (no login): GET /api/health; /api/events/webhook/{path} (the task's own secret, when it has one: a webhook with none is open); /login, /setup (form CSRF, 5/60s per IP); /favicon.ico; static mounts /static /user-assets /user-fonts /core-widgets; the 12 device doors /api/devices/{id}/{wake,voice,room,text (POST+GET),press,ask,chats,chat,face/shown,history,events} (device key as Bearer)
- WebSockets /ws/conversation and /ws/plugin/{plugin}/{path}: session cookie only + Origin == Host; refused = close 4401. A plugin socket with manifest `"door": "device"` (browser/pipe): no session, a paired device's HMAC proof in the subprotocol (core/devices/door.py)
- 429 buckets per session/IP: chat 30/min, TTS 30/min, transcribe 20, plugin routes 60 GET/30 other, devices 240 reads/60 writes
- 401 = not logged in on /api/* (a persona key there too); 401 also for an unknown key at /mcp; 307 = no login on a page route → /login, and before setup every route → /setup; 403 = a refusal by rule (CSRF, a wrong passphrase / password / webhook secret, managed mode, the privacy gate), never "not logged in"

MCP DOOR (POST /mcp, off until Settings > MCP Server; see MCP.md):
- JSON-RPC: initialize, ping, tools/list, tools/call. Own tools: ask, tell; with MCP_ROOM_INVITES: room_invite, room_reset, room_update; plus the tools ticked in settings
- Persona key adds: speak, ding, listen (MCP_SERVER_MIC), memory_* on the persona's own scope, room_read/room_wait/room_post (a door seat in a room here)

YOU have no HTTP tool: this section is for helping a user script against Sapphire. The full list of routes, by area, is the human half: full=true, or section='<area heading>' (Chat, Chat Sessions, Settings, Backup, Devices, Plugins — Listing & Lifecycle, Privacy Vault …).

EXAMPLE: curl -k -H "Authorization: Bearer $TOKEN" "https://localhost:8073/api/history?chat=default" · curl -k -N -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"text":"hi","chat":"work"}' https://localhost:8073/api/chat/stream (SSE). Token: Settings > System > API Keys (shown once). The certificate is self-signed: -k, or pin it.

MEMORY ROUTES: her memory is Mind Palace, at /api/plugin/mindpalace/…. The legacy /api/memory, /api/goals and /api/knowledge routes are gone (404). GET /api/memory-engine = which engine runs (or classic-waiting / none).

KEY ENDPOINTS:
- GET /api/status — unified UI state (prompt, context, spice, streaming, TTS/STT readiness, vault state)
- GET /api/init — mega endpoint (all toolsets, prompts, personas, spices, settings in one call)
- POST /api/chat/stream — SSE streaming chat response (a busy chat queues the send; 409 only sealed chat or inbox refusal)
- GET /api/events — SSE event stream for real-time UI updates

CHAT FLOW:
1. POST /api/chat/stream with {"text": "message", "chat": "optional chat name"} — `chat` names the target chat; the active chat runs as before, another chat runs pinned to its own stored settings (never the active pointer). POST /api/chat ignores `chat` and runs the active chat, answering {response, notices?}
2. Response streams as SSE lines: first `ticket`, then the turn's lines, each carrying `seq` — stream_started, iteration_start, content, thinking, tool_pending, tool_start, tool_end, tool_result, image, file, notice, llm_done, reload, tts_* (plus attached, resync on a rejoin); the last line is {done}, {cancelled} or {error} (no type)
3. POST /api/cancel (?chat= to scope) to abort; a send on a busy chat is QUEUED in the chat's inbox — the body says `queued {ticket, chat, position}` and closes, the bus says `inbox_ticket {ticket, state}` when it starts; waiting typed sends fold into one turn (`merged`); a dropped one hears `queued_dropped`. Turns are server-owned: dropping the SSE socket does NOT cancel — POST /api/chat/attach {ticket, since?} rejoins your turn (202 still queued, 204 = it already finished). GET /api/chat/queue?chat= peeks the inbox; POST /api/chat/queue/drop {ticket} removes a waiting turn
4. GET /api/history?chat=<name> reads any chat by name; GET /api/chats?kind=game&slim=1 lists game/story sessions with trimmed settings; POST /api/chats {"name", "settings"} stamps settings at birth (private_chat refused there — use the vault flip)

PLUGIN MANAGEMENT:
- POST /api/plugins/install — GitHub URL or zip upload
- DELETE /api/plugins/{name}/uninstall — user plugins only
- POST /api/plugins/{name}/revert — roll back to the version retained by the last update
- POST /api/plugins/{name}/reload — hot-reload
- POST /api/plugins/rescan — discover new plugins
- PUT /api/webui/plugins/toggle/{name} — live enable/disable
- POST /api/plugins/{name}/purge — delete the plugin's stored user data, keep it installed
- Plugin routes: GET/POST/PUT/DELETE /api/plugin/{plugin}/{path} (manifest-declared; session, or Bearer matching user/plugin_state/{plugin}_mcp_key.json); sockets WS /ws/plugin/{plugin}/{path} (8 per plugin; close 4401/4404/4429/4410/1011)

DEVICES (see DEVICES.md, SATELLITE-PROTOCOL.md):
- Login routes under /api/devices (list, add, provision, connections, test, run, glass screen stream/frame, firmware, flash); 404 on a hosted install
- Device doors take the DEVICE's key as Bearer, no login: wake, voice, room, text (POST + GET), press, ask, chats, chat, history, events (SSE)

ROOMS (see CHAT-ROOM.md):
- /api/rooms CRUD, /seats (persona, door seat, or invite another Sapphire by device), /say, /start, /stop, /clear, /import, /state, /voice
- POST /api/chats/{name}/landing {on} — where voice lands while a room is open

WEBHOOKS (see DAEMONS-WEBHOOKS.md):
- GET/POST/PUT /api/events/webhook/{path} — no login; fires the matching webhook task; secret via X-Webhook-Secret or X-Hub-Signature-256; 1 MB cap

MULTI-ACCOUNT CREDENTIALS (email/gcal/github):
- GET /api/{type}/accounts — list all scoped accounts
- PUT /api/{type}/accounts/{scope} — set account for scope
- DELETE /api/{type}/accounts/{scope} — remove
- Bitcoin differs: wallets, not accounts. List: GET /api/bitcoin/wallets; key export: GET /api/bitcoin/wallets/{scope}/export. WRITES go through the plugin: PUT/DELETE /api/plugin/bitcoin/wallet/{scope} (replace a key only with `replace` naming the old address, else 409 needs_replace), POST …/check/{scope}, GET …/sends/{scope}, GET …/qr/{scope}. The old core PUT /api/bitcoin/wallets/{scope} only makes or renames a wallet and never replaces a key (409)

COMMON PATTERNS:
- Scoped endpoints use ?scope=name query param
- File uploads use multipart/form-data
- Toolsets: /api/toolsets (not /api/abilities — legacy name removed)
- Most endpoints return JSON
- 200/201 success, 202 queued/notification, 204 nothing live, 400 validation, 401 not logged in, 403 CSRF/vault passphrase/webhook secret, 404 not found (or hidden/sealed), 409 conflict (sealed chat, inbox refusal, existing vault, switch in flight), 413 too large, 429 rate limited, 503 system not ready
- Perception: POST /api/perception/{chat} {frames, text, source} deposits what she sees next; GET /api/cadence/{chat} reads the cadence record; POST /api/cadence/{chat}/hold {held} stops her timer where it is (a lease, renewed by the holder)
- Slash commands: GET /api/commands, POST /api/commands/run {line} (?chat=); see SLASH-COMMANDS.md
