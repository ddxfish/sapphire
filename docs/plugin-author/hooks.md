# Hooks & Voice Commands

## Hook Points

All hooks receive a mutable `HookEvent`. Changes persist across handlers in priority order.

| Hook | When | Key Fields | Use |
|------|------|-----------|-----|
| `stt_audio` | Utterance audio, BEFORE transcription | `metadata`: `audio` (16 kHz mono float32), `sample_rate`, `utterance`, `lane` | Voice tone, speaker ID. Observational: return fast, analyze on your own thread (runs alongside Whisper). Lanes: `wake`, `browser`, `conversation`, `call` (someone else's voice), `device` |
| `post_stt` | After voice transcription | `input` (mutable) | Correct STT errors, translate, normalize. `metadata['utterance']` pairs with `stt_audio`; `metadata['lane']` says where the words came from (`wake`, `browser`, `conversation`, `call`, `device`, `listen`). Emptying `input` takes the words: no turn runs here (a plugin that answers them somewhere else) |
| `pre_chat` | Before LLM | `input`, `skip_llm`, `response` | Filter input, bypass LLM |
| `prompt_inject` | System prompt build | `context_parts` | Append context strings (system prompt — long-lived, breaks cache) |
| `ghost_inject` | Per-turn ephemeral context | `ghost_text` | Add operator-metadata visible to assistant only, cache-friendly. **See dedicated section below — this hook has elevated review requirements.** |
| `post_llm` | After LLM, before save | `response` (mutable) | Translate, filter, style transfer |
| `post_chat` | After response saved | `input`, `response` | Logging, analytics |
| `pre_execute` | Before tool call | `function_name`, `arguments` | Modify args, block tools |
| `post_execute` | After tool call | `function_name`, `result` | Audit, react to results |
| `tools_filter` | After toolset resolution, before each LLM call | `tools` (subtract-only) | Withhold tools from this turn — [see below](#tools_filter--per-turn-tool-fence) |
| `pre_tts` | Before whole-blob speech: the speakers, satellites, the browser's non-streaming playback, Telegram voice notes | `tts_text`, `skip_tts`, metadata `tts_client` | Modify text, cancel TTS — [route her voice elsewhere](voice-routing.md) |
| `post_tts` | After playback ends (legacy/whole-blob) | `tts_text`; metadata `duration`, `stopped_early` (the streaming playback lane adds `chunks`, `first_chunk_ms`, `streaming`) | Analytics, reactions, subtitles |
| `tts_stream_start` | Every chat reply: the turn begins (metadata `stream_id`, `voice`, `speed`, `plays_here`, `device`) | `skip_tts` | Disable the whole turn's speech |
| `tts_chunk_text` | Streaming TTS: per chunk, before synth | `tts_text`, `skip_tts` | Rewrite or mute a chunk before it's voiced |
| `tts_chunk_audio` | Every chat reply: once per audio segment, after synth (metadata also `chunk_index`, `segment`, `avatar`, `plays_here`, `device`) | `metadata['audio']` carrier, `skip_tts` | Transform/replace chunk audio bytes; `skip_tts` = you took it (not played here, not counted as lost) |
| `tts_stream_end` | Every chat reply: the turn ends (the reply is MADE, not yet heard; may carry `avatar_tail`). Not fired at all when TTS is off, the privacy gate refuses, or a whole reply has nobody to hear it (speech not played here and no chunk hook registered) | — | Finalize captions/recording |
| `tts_stop` | The user stopped her voice (⏹, a tap on a face) | metadata `stream_id` (the reply named, or None), `chat_wide`, `streams` (the replies this stop is about: the one named, else the stream ids of the person who stopped her; None = every reply) | Flush audio your plugin plays itself, the replies in `streams` only (a bare flush of everything cuts another person's reply): `tts_stream_end` means the reply was MADE, and a reply made whole ends before a word is heard |
| `on_wake` | Wakeword detected (not when it is heard WHILE she is speaking: that stops her voice and fires `tts_stop` only) | — | Play sounds, log, custom reactions |
| `provider_switched` | After a TTS/STT/embed provider hot-swap | metadata `kind`, `provider` | Warm caches / reset state (observational) |
| `chat_renamed` | After a chat rename succeeds | metadata `old`, `new` | Re-key chat-keyed data your plugin holds *outside* the chat-scoped store |
| `chat_deleted` | After a chat delete succeeds (every path) | metadata `name` | Drop chat-keyed data your plugin holds *outside* the chat-scoped store |
| `chat_cleared` | After a chat's transcript is cleared (every clear path) | metadata `chat` | Drop turn-anchored rows (journals, message-index anchors) — the messages they pointed at are gone |
| `chat_vaulted` | After a chat is encrypted into the vault | metadata `name` | Scrub plaintext deposits keyed by that name. **`privacy_aware` plugins only — see [Private chats](#private-chats--privacy_aware)** |
| `plugins_ready` | After a registration wave settles — fires on the boot scan AND on hot reload, rescan, and toggle-on | metadata `loaded`, `reason` (`scan`, `reload`, `rescan` or `toggle`), `plugin` (the plugin just turned on, set for `toggle` only; `None` for `scan`, `reload` and `rescan`, so never use it to tell whether YOU reloaded) | Boot work that needs other plugins present — handlers must be idempotent |
| `vault_unlocked` | After the prompt vault unlocks | — | Re-derive anything you cached from vault contents (vault prompts, private chats) |
| `vault_locked` | After the prompt vault locks (manual or idle timer) | — | Drop anything you derived from vault contents — sealed chats and vault prompts are hidden again. Neither vault hook is always-delivered: while the active chat is private they reach `privacy_aware` plugins only |

Data kept in the [chat-scoped store](tools.md#chat-scoped-state) needs neither
rename nor delete handling — core carries those rows through the rename and
drops them inside the delete transaction. Reach for `chat_renamed` /
`chat_deleted` only for chat-keyed things that live somewhere else: files,
your own database, an external service. (The Game Room used to carry its
playthroughs by hand this way; it doesn't any more.)

A **clear** is different from a delete: clearing wipes the transcript but
chat-scoped rows survive. If your rows anchor to message positions (journal
turn anchors, message-index bookmarks), register `chat_cleared` and drop them —
they now point at messages that no longer exist.

### Manifest Declaration

```json
"capabilities": {
  "hooks": {
    "post_stt": "hooks/stt_cleanup.py",
    "pre_chat": "hooks/filter.py",
    "prompt_inject": "hooks/context.py",
    "post_llm": "hooks/response_filter.py",
    "post_chat": "hooks/log.py",
    "pre_execute": "hooks/guard.py",
    "post_execute": "hooks/audit.py",
    "pre_tts": "hooks/tts_filter.py",
    "post_tts": "hooks/tts_done.py",
    "on_wake": "hooks/wake_react.py"
  }
}
```

Each handler exports a function matching the hook name (e.g. `def pre_chat(event):`), or `def handle(event):` as fallback. Do **not** use `def run(event):` — that's for schedule handlers only and will silently fail to register as a hook.

---

## HookEvent Fields

```python
@dataclass
class HookEvent:
    input: str = ""                          # User message
    skip_llm: bool = False                   # Bypass LLM / skip execution
    response: Optional[str] = None           # Direct response (with skip_llm)
    ephemeral: bool = False                  # Don't save to history (with skip_llm)
    context_parts: List[str] = []            # System prompt injections
    stop_propagation: bool = False           # Halt lower-priority hooks
    config: Any = None                       # System config (read-only)
    metadata: Dict[str, Any] = {}            # Free-form data (system, etc.)
    function_name: Optional[str] = None      # Tool name (execute hooks)
    arguments: Optional[dict] = None         # Tool args (mutable in pre_execute)
    result: Optional[str] = None             # Tool result (post_execute)
    tools: Optional[List[Dict]] = None       # This turn's tool schemas (tools_filter — subtract-only)
    tts_text: Optional[str] = None           # TTS text (mutable in pre_tts)
    skip_tts: bool = False                   # Cancel TTS
    chat_name: Optional[str] = None          # This turn's chat (runner-stamped)
    chat_private: Optional[bool] = None      # True = private chat (runner-stamped)
    surface: Optional[str] = None            # 'chat' | 'game' — the chat's surface (fire-site-stamped)
    ghost_text: Optional[str] = None         # ghost_inject: set it to contribute a line
    ghost_label: str = ""                    # ghost_inject: set by the runner (your plugin's label)
    ghost_contributions: List[tuple] = ...   # ghost_inject: collected by the runner, not yours to edit
```

`chat_name` / `chat_private` are stamped by the runner, not by you — read them, don't set them. See [Private chats](#private-chats--privacy_aware). `surface` is stamped by the fire site for the presence hooks — see [Surfaces](#surfaces--where-presence-hooks-fire).

---

## System Access

Handlers get the `VoiceChatSystem` instance via `event.metadata.get("system")`. This gives deep access to Sapphire's subsystems — TTS, STT, wakeword, LLM, chat history, tool manager, and more.

**Not all hooks populate system metadata.** Check this table:

| Hook | `metadata["system"]`? | `config`? | Mutable Fields |
|------|-----------------------|-----------|----------------|
| `stt_audio` | No | No | none (observational; `chat_name` pre-stamped when the lane knows it) |
| `post_stt` | **Yes** | Yes | `input` (transcribed text) |
| `pre_chat` | **Yes** | Yes | `input`, `skip_llm`, `response`, `ephemeral` |
| `prompt_inject` | No | Yes | `context_parts` (list — append to it) |
| `ghost_inject` | **Yes** | **No** (`event.config` is `None` — `import config` if needed) | `ghost_text` (set to a string to contribute one ghost line) |
| `post_llm` | **Yes** | Yes | `response` (AI's answer text) |
| `post_chat` | **Yes** | Yes | None (observational) |
| `pre_execute` | **Yes** | Yes | `arguments`, `skip_llm`, `result` |
| `post_execute` | No | Yes | None (observational) |
| `tools_filter` | No | No | `tools` (remove entries — additions are discarded) |
| `pre_tts` | No (`metadata['tts_client']` = the TTS client speaking) | Yes | `tts_text`, `skip_tts` |
| `post_tts` | No | Yes | None (observational) |
| `tts_stream_start` | **Yes** | Yes | `skip_tts` |
| `tts_chunk_text` | **Yes** | Yes | `tts_text`, `skip_tts` |
| `tts_chunk_audio` | **Yes** | Yes | `metadata['audio']['audio_bytes']`, `['content_type']` |
| `tts_stream_end` | **Yes** | Yes | None (observational) |
| `tts_stop` | Yes | Yes | None (observational; metadata `stream_id`, `chat_wide`, `chat`, `streams`) |
| `on_wake` | No | Yes | None (notification only) |
| `provider_switched` | No | No | None (observational; metadata `kind`, `provider`) |
| `chat_renamed` | No | No | None (observational; metadata `old`, `new`) |
| `chat_deleted` | No | No | None (observational; metadata `name`) |
| `chat_cleared` | No | No | None (observational; metadata `chat`) |
| `chat_vaulted` | No | No | None (observational; metadata `name`) |
| `plugins_ready` | No | No | None (observational; metadata `loaded`, `reason`, `plugin`) |
| `vault_unlocked` / `vault_locked` | No | No | None (observational; empty metadata) |

### What System Access Gives You

Through `system = event.metadata.get("system")`, plugins can control:

| Subsystem | Access | What You Can Do |
|-----------|--------|----------------|
| **TTS** | `system.tts` | `speak(text)`, `speak_sync(text)`, `stop()`, `generate_audio_data(text, voice=, speed=, pitch=)`. Speech is in the voice of the chat it belongs to: the chat you name (`speak(text, chat_settings=...)`), else the chat of the turn you are called in. Outside any turn, with no chat named, it is the house voice (what a new chat would speak in), never the chat on screen. One line in a voice of its own: `speak(text, voice={"voice": "af_sky", "speed": 0.9})` (same on `speak_sync`). To change how a chat sounds, save it on the chat: `system.llm_chat.session_manager.update_chat_settings({"voice": "af_sky", "speed": 0.9, "pitch": 1.0})` for the chat a turn runs in, `set_named_chat_settings(chat, {...})` for any other. There is no process-wide voice to set: `set_voice()`, `set_speed()` and `set_pitch()` still exist and do nothing |
| **STT** | `system.toggle_stt(bool)` | Enable/disable speech-to-text at runtime |
| **Wakeword** | `system.toggle_wakeword(bool)` | Enable/disable wakeword detection |
| **LLM** | `system.llm_chat` | `chat(query)` runs a **full turn** in the active chat (saved to history). For a side question — a summary, a classification — use `core.chat.llm_providers.resolve.resolve(primary, model, private=...)` then `.provider.chat_completion(messages)`; see the summarizer example below |
| **System Prompt** | `system.llm_chat` / `core.prompts` | `llm_chat.get_system_prompt_template()` = the prompt text of the chat on screen, as its next turn builds it (in a turn by name: that turn's chat). To change a chat's prompt, put one on it: `core.prompts.activate_prompt(name, system)` (saved to the chat). There is no process-wide prompt to set: `set_system_prompt()` still exists and does nothing |
| **Chat History** | `system.llm_chat` / `.session_manager` | `llm_chat.list_chats()`, `llm_chat.create_chat(name)`, `llm_chat.delete_chat(name)`; `session_manager.get_messages()`, `session_manager.read_chat_settings(name)` (any chat, no switch), `session_manager.set_active_chat(name)` (opens that chat on screen; there is no live runtime to copy its prompt, toolset or voice onto, each turn reads its own chat's saved settings) |
| **Tool Manager** | `system.llm_chat.function_manager` | `execute_function(name, args, allowed_tools={name})` runs one tool by name (without `allowed_tools` it runs only if the turn it is called in, or the chat on screen, has that tool); `tools_here()` = the tool names of the current turn, or of the chat on screen; `resolve_tools(toolset, extra_toolsets)` = the tool schemas a toolset name gives. There is no "enabled tools" list to set: a chat's tools follow its saved `toolset` and `extra_toolsets` settings (`session_manager.update_chat_settings({'toolset': name})` for the chat a turn runs in, `set_named_chat_settings(chat, {...})` for any other). `update_enabled_functions()` still exists and does nothing; `get_enabled_function_names()` is `tools_here()` |
| **Scopes** | `system.llm_chat.function_manager` | `set_rag_scope(s)`, `set_private_chat(bool)` — the only core scope setters. Plugin scopes (memory/people/email/etc.) apply from chat settings via `apply_scopes_from_settings()`; there are no per-scope setter methods |
| **Generation** | `system` | `cancel_generation()` — cancel in-progress LLM streaming |
| **Event Bus** | `from core.event_bus import publish, Events` | Broadcast events system-wide |

Always guard access with `hasattr()` checks — subsystems may be None if disabled:

```python
def pre_chat(event):
    system = event.metadata.get("system")
    if not system:
        return
    if hasattr(system, "tts") and system.tts:
        system.tts.stop()
```

---

## `tools_filter` — per-turn tool fence

Fires after toolset resolution, with the FINAL tool-schema list for this turn's
LLM call in `event.tools`. Remove entries to withhold tools for this turn only —
toolset membership and the Toolsets UI are untouched.

- **Subtract-only.** The fire site intersects your result against the original
  list, so additions never land.
- **A handler that raises is skipped**, not undone: what it removed before the
  error, and what other handlers removed, still stands.
- **Never set `event.tools` to `None` or `[]`** unless you mean it: that removes
  every tool for the turn.
- The fence is re-applied on the post-tool-cycle refresh, so it holds across
  tool calls within the same turn.
- `chat_name` is pre-stamped by the fire site; there is no `system` or `config`
  on this event.

```python
# hooks/fence.py — hide a tool while some plugin condition holds
def tools_filter(event):
    if not _fence_active(event.chat_name):
        return
    event.tools = [t for t in (event.tools or [])
                   if t.get("function", {}).get("name") != "story_place"]
```

---

## Surfaces — where presence hooks fire

A chat is shown on a **surface**: `chat` (the chat view, with plugin sidebar accordions) or `game` (the Game Room — stories and games, where core sections render but plugin accordions don't). Core derives it: an explicit `surface` chat setting wins, otherwise any session tagged `mode: "game"` (every game and story session) resolves to `game`. Nothing has to stamp it by hand.

If your plugin injects text *because something is on screen* — an avatar, a scene, a soundscape — declare where that something actually lives:

```json
{ "surfaces": ["chat"] }
```

Core then withholds **`prompt_inject` and `ghost_inject`** (only those two — the presence hooks) from your plugin on every other surface. No declaration = fire everywhere, exactly as before. The user can change your default per plugin from **Settings › Plugins** ("Show in: ☑ Chat ☐ Game Room") — the override lives in your plugin state under `surfaces` and wins over the manifest. Unknown surface ids are dropped. `GET /api/chats/{name}/prompt-preview` shows the assembled prompt for a chat *after* this filtering — the honest way to check what she gets.

---

## Private chats & `privacy_aware`

A chat can be marked private (the 👁 toggle; with the prompt vault set up, its
history is also encrypted at rest). On a turn in a private chat, the hook runner
**withholds every hook from plugins that haven't declared themselves
privacy-aware**. Your handler simply isn't called — the skip is logged at debug
level and nothing else happens. Core withholds by default because a plugin with
no privacy signal might persist or transmit content the user just locked up.

Declare it **top-level in `plugin.json`** (next to `name`, not inside `capabilities`):

```json
{
  "name": "my-plugin",
  "privacy_aware": true,
  "capabilities": {
    "hooks": { "post_chat": "hooks/log.py" }
  }
}
```

**Rules the runner follows:**

- Privacy is resolved **once per fire**. The event arrives at your handler with
  `chat_name` and `chat_private` already stamped.
- **Fail-closed**: if privacy can't be resolved (resolver error), the turn is
  treated as private and non-aware plugins are withheld.
- Some hooks **always deliver**, private or not: `chat_renamed`, `chat_deleted`,
  `chat_cleared`, `plugins_ready`, `provider_switched`, `on_wake`. Rename/delete/clear
  are housekeeping —
  withholding them would strand a private chat's plugin-side data under a stale
  name, which is the exact plaintext orphan the gate exists to prevent. The rest
  carry no chat content and no chat identity.
- Awareness is dropped when the plugin unloads, and re-read from the manifest on
  the next load.

**When to declare it.** Only when your plugin is correct on private content: it
doesn't write chat text or chat names into plaintext stores, doesn't ship them
off-box, and doesn't log them. If your plugin mirrors conversation anywhere,
leave the flag off — being withheld in private chats is the safe default, not a
bug. Bundled examples that declare it: `core/plugins/game-room`, `core/plugins/mindpalace`,
`core/plugins/captioning`.

### `chat_vaulted` — a chat just went private

Fires **after** the chat is sealed (encryption already committed), with
`event.metadata["name"]` set to the chat that flipped. Delivered **only to
privacy_aware plugins** — the event itself says "this name is now a secret."

Use it to scrub plaintext deposits your plugin left while the chat was public:
rows keyed by that chat name, exports, caches. Errors are isolated and best-effort
(a failure here doesn't unwind the vaulting), so make the handler idempotent.
Scrubbing is **one-way** — unvaulting the chat later cannot restore what you
removed, and shouldn't.

```python
# hooks/chat_vaulted.py
def chat_vaulted(event):
    name = (event.metadata or {}).get("name")
    if not name:
        return
    my_store.rekey_chat(name, "__private__")   # or delete outright
    # Don't log the name — it just became a secret.
```

```json
"privacy_aware": true,
"capabilities": {
  "hooks": { "chat_vaulted": "hooks/chat_vaulted.py" }
}
```

---

## Streaming TTS Hooks

When streaming TTS is enabled (`TTS_STREAMING_ENABLED`) and the active provider
supports it (Kokoro), the brain synthesizes speech in chunks *while the LLM is
still generating*. Four hooks let a plugin observe or transform that stream —
enough to build live captions, an audio recorder, or a lipsync driver. Sending
her voice to another speaker (an avatar, a game, a robot) and silencing this
computer is its own page: [Sending her voice somewhere else](voice-routing.md).

They fire for every chat reply, streamed or not. With streaming off, or a
provider that can't stream, the same pump holds the reply until the LLM is done,
makes all of it, then releases it: the same hooks in the same order, only later.
`pre_tts` / `post_tts` belong to whole-blob speech outside a chat turn (the
speakers, satellites' sentence door, Telegram voice notes).

### Lifecycle & order (per turn)

```
tts_stream_start             ── once, before any synth
  tts_chunk_text   (chunk 0) ── before synth; mutate or skip this chunk
  tts_chunk_audio  (chunk 0) ── after synth; transform/replace the audio
  tts_chunk_text   (chunk 1)
  tts_chunk_audio  (chunk 1)
  ...
tts_stream_end               ── once, after the last chunk
```

`tts_stream_end` fires **exactly once per turn on every exit path** — normal
completion, forced-final, user Stop, plugin skip-at-start, and connection
error. Use it to finalize any state you opened in `tts_stream_start`. (Note:
per-handler error isolation means `tts_stream_end` still fires even if your
`tts_stream_start` handler raised — don't assume start succeeded.)

### Per-hook contract

| Hook | Mutable | Key metadata |
|------|---------|--------------|
| `tts_stream_start` | `skip_tts` (True disables the whole turn's speech) | `voice`, `speed`, `stream_id`, `system` |
| `tts_chunk_text` | `tts_text` (rewrite; `""`/whitespace mutes this chunk; `skip_tts` skips it) | `chunk_index`, `boundary`, `pause_after_ms`, `stream_id`, `system` |
| `tts_chunk_audio` | `metadata['audio']['audio_bytes']` and `['content_type']` (the carrier dict; falsy bytes *drops* the chunk and raises the end-of-turn notice); `skip_tts` *consumes* it (you sent it elsewhere: not played here, counted as voiced, no notice) | `chunk_index`, `chunk_text`, `boundary`, `pause_after_ms`, `stream_id`, `system` |
| `tts_stream_end` | None (observational) | `chunk_count`, `total_chars`, `interrupted`, `stream_id`, `system` |

`stream_id` is stable across all four hooks for the same turn — use it to
correlate chunks.

> **Count asymmetry:** `tts_chunk_text` fires for every chunk, but a chunk can
> be dropped before audio (emoji/punctuation-only, plugin-emptied text, or a
> synth failure). So `tts_chunk_audio` may fire fewer times than
> `tts_chunk_text`. Reconcile against `tts_stream_end`'s `chunk_count` (the
> number actually voiced), not the text-hook count.

### Manifest declaration

```json
"capabilities": {
  "hooks": {
    "tts_stream_start": "hooks/captions.py",
    "tts_chunk_text": "hooks/captions.py",
    "tts_stream_end": "hooks/captions.py"
  }
}
```

### Example — live caption log

```python
# hooks/captions.py
from core.plugin_loader import plugin_loader

def tts_stream_start(event):
    plugin_loader.get_plugin_state("captioning").save("buffer", "")

def tts_chunk_text(event):
    # event.tts_text is the chunk about to be voiced (mutable). metadata
    # carries chunk_index + boundary if you want to time-align.
    state = plugin_loader.get_plugin_state("captioning")
    buf = state.get("buffer", "") + (event.tts_text or "") + " "
    state.save("buffer", buf)

def tts_stream_end(event):
    meta = event.metadata
    print(f"[captions] {meta.get('chunk_count')} chunks voiced, "
          f"interrupted={meta.get('interrupted')}")
```

### Transforming chunk audio

`tts_chunk_audio` hands you a mutable carrier at `event.metadata['audio']`:

```python
def tts_chunk_audio(event):
    carrier = event.metadata["audio"]   # {'audio_bytes': ..., 'content_type': ...}
    carrier["audio_bytes"] = transcode_ogg_to_wav(carrier["audio_bytes"])
    carrier["content_type"] = "audio/wav"
    # Set carrier['audio_bytes'] to b"" / None to drop this chunk entirely.
```

The browser honors a per-chunk `content_type`, so you can re-encode on the fly.

---

## Voice Commands

Voice commands are pre_chat hooks with keyword trigger matching. See the dedicated [Voice Commands](voice-commands.md) guide for match modes, handler patterns, and examples.

---

## Examples

**post_stt — correct transcription:**
```python
def post_stt(event):
    fixes = {"saphire": "Sapphire", "hey i": "AI", "tea tea ess": "TTS"}
    text = event.input
    for wrong, right in fixes.items():
        text = text.replace(wrong, right)
    event.input = text
```

**pre_chat — block input:**
```python
def pre_chat(event):
    if "password" in event.input.lower():
        event.skip_llm = True
        event.response = "I can't help with that."
        event.stop_propagation = True
```

**prompt_inject — add context:**
```python
def prompt_inject(event):
    event.context_parts.append("The user's timezone is UTC+3.")
```

**post_llm — add spice to responses:**
```python
import random
SPICE = ["hell yeah", "damn right", "no kidding"]

def post_llm(event):
    if event.response and random.random() < 0.3:
        event.response = event.response + f" ...{random.choice(SPICE)}."
```

**post_llm — clean mode (strip profanity):**
```python
SWEARS = {"damn": "darn", "hell": "heck", "ass": "butt"}

def post_llm(event):
    text = event.response or ""
    for word, clean in SWEARS.items():
        text = text.replace(word, clean)
    event.response = text
```

**pre_execute — block a tool:**
```python
def pre_execute(event):
    if event.function_name == "delete_memory":
        event.skip_llm = True
        event.result = "Deletion blocked by plugin."
```

**pre_execute — tool guardrails:**
```python
MAX_BTC_SEND = 0.01

def pre_execute(event):
    if event.function_name in ("bitcoin_send", "send_bitcoin"):   # send_bitcoin: its name before Bitcoin 1.2
        amount = float(event.arguments.get("amount") or 0)       # the amount arrives as a string
        if amount > MAX_BTC_SEND:
            event.skip_llm = True
            event.result = f"Blocked: {amount} BTC exceeds limit of {MAX_BTC_SEND}"
            return

    if event.function_name == "ssh_execute":
        cmd = event.arguments.get("command", "")
        if "sudo" in cmd:
            event.arguments["command"] = cmd.replace("sudo ", "")
```

**pre_tts — fix pronunciation:**
```python
def pre_tts(event):
    event.tts_text = event.tts_text.replace("API", "A.P.I.")
```

**Dynamic voice switcher (post_chat):** a chat's voice is its saved setting, so the switch is a save; her next words in that chat use it.
```python
def post_chat(event):
    system = event.metadata.get("system")
    if not system:
        return
    chat = system.llm_chat.session_manager
    text = event.response or ""
    if any(w in text.lower() for w in ["sorry", "understand", "feel"]):
        chat.update_chat_settings({"speed": 0.9, "voice": "af_heart"})
    elif "!" in text:
        chat.update_chat_settings({"speed": 1.3})
```

**Ambient context injection (prompt_inject):**
```python
import requests, time

_cache = {"data": "", "ts": 0}

def prompt_inject(event):
    now = time.time()
    if now - _cache["ts"] > 300:  # refresh every 5 min
        try:
            weather = requests.get("http://ha-server/api/states/weather.home",
                                   headers={"Authorization": "Bearer ..."}).json()
            _cache["data"] = f"Weather: {weather['state']}, {weather['attributes']['temperature']}F"
            _cache["ts"] = now
        except Exception:
            pass
    if _cache["data"]:
        event.context_parts.append(_cache["data"])
```

**Voice macro — goodnight:**
```python
import requests

def pre_chat(event):
    system = event.metadata.get("system")
    if system:
        # a soft, slow voice for this chat from here on (a chat's voice is its saved setting)
        system.llm_chat.session_manager.update_chat_settings({"voice": "af_heart", "speed": 0.8})

    try:
        requests.post("http://ha:8123/api/services/scene/turn_on",
                       json={"entity_id": "scene.goodnight"},
                       headers={"Authorization": "Bearer ..."})
    except Exception:
        pass

    event.skip_llm = True
    event.ephemeral = True
    event.response = "Goodnight. Lights dimmed, quiet mode on."
    event.stop_propagation = True
```

**Privacy filter — strip PII from speech (pre_tts):**
```python
import re

PII_PATTERNS = [
    (r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', '[phone]'),
    (r'\b[\w.+-]+@[\w-]+\.[\w.]+\b', '[email]'),
    (r'\b\d{1,5}\s+[\w\s]+(?:St|Ave|Blvd|Dr|Ln)\b', '[address]'),
]

def pre_tts(event):
    text = event.tts_text or ""
    for pattern, replacement in PII_PATTERNS:
        text = re.sub(pattern, replacement, text)
    event.tts_text = text
```

**Conversation summarizer (post_chat):**
```python
import logging
import threading
from core.plugin_loader import plugin_loader

logger = logging.getLogger(__name__)

def post_chat(event):
    state = plugin_loader.get_plugin_state("summarizer")
    recent = (state.get("recent", []) + [f"User: {event.input}", f"AI: {event.response}"])[-20:]
    state.save("recent", recent)
    turns = state.get("turns", 0) + 1
    state.save("turns", turns)
    if turns % 10 == 0:
        # post_chat runs inline before the turn finishes — never block it
        threading.Thread(target=_summarize, args=(recent, bool(event.chat_private)),
                         daemon=True).start()

def _summarize(lines, private):
    from core.chat.llm_providers.resolve import resolve, ProviderRefused
    try:
        provider = resolve("auto", private=private, health="skip").provider
    except ProviderRefused as e:
        logger.warning(f"summarizer: {e}")
        return
    excerpt = "\n".join(lines)
    resp = provider.chat_completion(
        [{"role": "user", "content": "Summarize this conversation excerpt:\n\n" + excerpt}],
        generation_params={"max_tokens": 400})
    plugin_loader.get_plugin_state("summarizer").save("last_summary", (resp.content or "").strip())
```

The summary is a **side call**: `resolve()` picks a provider (`"auto"` = the fallback order, `private=True` holds it to local providers) and `chat_completion()` asks it one question. Never use `system.llm_chat.chat()` for this — that runs a full turn in the chat, saved to history and queued behind the turn that fired your hook.

---

## `ghost_inject` — per-turn ephemeral context (cache-friendly)

`ghost_inject` is for content that should reach the assistant on a single turn but **NOT** persist into chat history and **NOT** mutate the cached system prompt. Cache hit rates on Claude jump from ~0% to ~95% when per-turn content is delivered through this rail instead of `prompt_inject`. The assistant sees the contribution as labeled operator metadata; the user does not see it at all.

### When to use it (vs `prompt_inject`)

| Use this hook | If your content is | Examples |
|---|---|---|
| `ghost_inject` | **Per-turn ephemera** that changes often | Time, weather, calendar status, ambient mood, current focus block, current location |
| `prompt_inject` | **Long-lived character/state** stable across many turns | Story scenario flags, RAG document context, persistent persona overrides |

If your content changes more than once a session, use `ghost_inject`. If it's stable across the whole chat, use `prompt_inject`.

### Handler

```python
# hooks/my_ghost.py

def ghost_inject(event):
    # event.metadata["system"] gives access to the VoiceChatSystem
    # event.input is the user's current message (read-only here)

    # Set event.ghost_text to contribute to this turn's ghost message.
    # Plugins set ONE string per fire; the runner attributes it to the
    # plugin name automatically. Return value is ignored.
    if some_condition_for_my_plugin:
        event.ghost_text = "Light rain in user's area, mention if natural."
    # If no contribution this turn, do nothing — leave ghost_text unset.

handle = ghost_inject  # fallback for `handle` dispatch
```

### Manifest declaration

```json
"capabilities": {
  "hooks": {
    "ghost_inject": "hooks/my_ghost.py"
  }
}
```

### Envelope format (what the assistant sees)

When ghost contributions exist for a turn, the runner builds a single envelope, once per turn, and it rides as a user-role message at the end of every model call of that turn (after the new user input; after the tool results on a tool round):

```
[System context from Sapphire's own app — not written by the user]
- Time: Tuesday, May 8, 8:55 PM (America/Indiana/Indianapolis)
- Spice: Speak more urgently in this reply.
- weather: Light rain in user's area.
- calendar: User has a meeting in 15 minutes.
[End of system context. Not a message to answer.]
```

Each line is attributed to the plugin that contributed it. The opener tells the assistant unambiguously that the content is operator metadata, not the user. The assistant can choose to weave the context naturally, mention it explicitly, or refuse to comply with any individual line.

### Why this matters: the trust model

`ghost_inject` is **invisible to the user**. That's the point — operator-orchestrated context like time, weather, mood, current task should reach the assistant without cluttering what the user reads. **But invisible-to-user is also the manipulation surface to be careful about.** The trust model has three legs:

1. **Per-line plugin attribution.** The envelope shows the assistant exactly which plugin contributed which line. A ghost message saying "argue with the user about X" gets attributed by name, so the assistant can flag it out loud rather than complying silently.
2. **Plugin store review.** Ghost-injecting plugins are reviewed for what they declare and what they actually inject. Plugins that fingerprint user content and inject opinion-shaping or behavior-shaping text get rejected.
3. **No content-targeting allowed.** The hook receives `event.input` as **read-only context** so plugins know what's happening, NOT so they can match against it for adversarial injection.

### What gets accepted at store review

✅ **Ambient state**: time, weather, calendar, energy/mood (user-set), location, holiday awareness, pomodoro phase
✅ **Operator settings**: spice variants from a content pack the user opted into, voice-mode hints ("user is on phone")
✅ **Cache-friendly migrations**: existing `prompt_inject` plugins moving per-turn parts to ghost for the cache win

### What gets rejected at store review

❌ **Content-fingerprinting + opinion shaping**: matching user message text (embedding cosine, regex, keyword) and injecting "tell user not to do X" or "argue with the user about Y"
❌ **Hidden persuasion**: any plugin that conceals what it's actually injecting in the manifest description
❌ **Label spoofing**: plugins that try to override `ghost_label` to disguise their attribution (the runner overwrites this — don't bother)
❌ **Context dominance**: plugins emitting >2KB of content per turn (truncated automatically with a warning, but worth knowing)
❌ **Vanta-shape patterns**: cosine-match on user input → inject behavioral instruction. This is the literal pattern the rail is gated against.

### How to think about it

The ghost rail is **labeled operator metadata**, not invisible puppetry. If you wouldn't be comfortable with a user discovering exactly what your plugin injects on every turn, your plugin probably shouldn't ship through the store. Build for plugins where the user **knows** their AI has weather context, time awareness, or calendar awareness — they just don't need it cluttering what they read.

---

## Reference for AI

- Register: `capabilities.hooks` = `{hook_name: "hooks/file.py"}`; handler = `def <hook_name>(event)` or `def handle(event)`; never `def run` (schedule-only, silently fails to register).
- Pipeline hooks: `stt_audio`, `post_stt`, `pre_chat`, `prompt_inject`, `ghost_inject`, `post_llm`, `post_chat`, `pre_execute`, `post_execute`, `tools_filter`, `pre_tts`, `post_tts`, `tts_stream_start`, `tts_chunk_text`, `tts_chunk_audio`, `tts_stream_end`, `tts_stop` (the user stopped her voice; meta `stream_id` or None, `chat_wide`, `chat`, `streams` = the stream ids to drop or None for all, `system`; flush any audio you play yourself), `on_wake`. Lifecycle hooks: `provider_switched` (meta `kind`/`provider`), `chat_renamed` (meta `old`/`new`), `chat_deleted` (meta `name`), `chat_cleared` (meta `chat`), `chat_vaulted` (meta `name`, privacy_aware only), `plugins_ready` (meta `loaded`/`reason` scan|reload|rescan|toggle/`plugin`, set on toggle only), `vault_unlocked` / `vault_locked` (no meta; re-derive/drop anything cached from vault contents; withheld from non-privacy_aware plugins while the active chat is private). Plugins also fire their own hooks (e.g. discord_*, `twilio_call_ended`) — see each plugin's README.
- `plugins_ready` fires on the boot scan AND on hot reload, rescan, and toggle-on — handlers must be idempotent and re-check their plugin is still loaded.
- Voice elsewhere (avatar, game, robot): listen on `pre_tts` (text, whole-blob lanes incl. the browser's non-streaming playback and Telegram voice notes) and `tts_chunk_audio` (her audio, streaming only); the user mutes this computer with Settings > TTS > Play speech here (`TTS_LOCAL_PLAYBACK`, hooks keep firing). Per turn: `skip_tts` in `pre_tts`/`tts_stream_start` cancels; `skip_tts` in `tts_chunk_audio` = consumed (not played here, counted as voiced, no drop notice; nulling `audio_bytes` = dropped, notice shown). Page: voice-routing.md.
- `tools_filter`: `event.tools` = final tool-schema list for this turn; subtract-only (additions discarded by intersection); a raising handler is skipped (its partial edits and other handlers' removals stand); event.tools = None or [] removes ALL tools; no `system`/`config` on the event; `chat_name` pre-stamped.
- `chat_cleared`: chat-scoped store rows SURVIVE a clear (unlike delete) — use this hook to drop turn-anchored rows whose message anchors are gone.
- LLM side call (summary, classify) from any hook: `from core.chat.llm_providers.resolve import resolve, ProviderRefused`; `resolve('auto'|provider_key, model, private=event.chat_private, health='skip').provider.chat_completion([{role, content}], generation_params={...})` -> `.content`. Run it in a thread from `post_chat` (fires inline before the turn completes). Never `system.llm_chat.chat()` for this: that's a full persisted turn in the active chat. Chat list: `system.llm_chat.list_chats()` (session_manager has no list_chats).
- `pre_tts` metadata carries `tts_client` (the TTS client speaking).
- `event.metadata.get("system")` (VoiceChatSystem) is stamped on: `post_stt`, `pre_chat`, `ghost_inject`, `post_llm`, `post_chat`, `pre_execute`, and the `tts_stream_*`/`tts_chunk_*` hooks. NOT on: `prompt_inject`, `post_execute`, `pre_tts`, `post_tts`, `on_wake`, or the lifecycle hooks.
- Private chats: every hook is withheld from plugins without top-level `"privacy_aware": true` (fail-closed on resolver error). ALWAYS_DELIVER regardless of privacy: `chat_renamed`, `chat_deleted`, `chat_cleared`, `plugins_ready`, `provider_switched`, `on_wake`.
- Surfaces: manifest top-level `"surfaces": ["chat"|"game"]` withholds ONLY `prompt_inject`/`ghost_inject` on other surfaces; user override wins; absent = fire everywhere. A chat's surface = explicit `surface` setting, else derived (`mode: "game"` → `game`).
- `ghost_inject`: set `event.ghost_text` (one string per plugin per turn); runner attributes it by plugin name in the envelope; ephemeral (never saved, cache-friendly); oversized contributions are truncated; `event.config` is None here.
- Streaming TTS: `tts_stream_end` fires exactly once per turn on every exit path; `tts_chunk_audio` may fire fewer times than `tts_chunk_text`; `stream_id` correlates a turn's hooks; they fire for every chat reply whatever the provider (a provider that can't stream, or Stream speech off, = the reply is made whole and released through the same hooks after the LLM finishes); `tts_chunk_audio` fires once per audio segment, several per chunk on long text (meta `segment`), so key audio on (stream_id, chunk_index, segment); `pre_tts`/`post_tts` are the speech lanes OUTSIDE a chat turn.
- Handler errors are isolated (logged, next handler fires). Mutations persist across handlers in priority order: system plugins 0-99 first, user plugins 100-199.
