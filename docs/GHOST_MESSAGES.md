# Ghost Messages

Ghost messages are Sapphire's **per-turn ephemeral context rail**. They deliver
short, turn-only notes to the assistant — the current time, the active spice, an
operator's per-chat note, or a plugin's ambient context — as **labeled operator
metadata that is never part of the transcript and never saved to history**. (You can look at it: the chat sidebar's System Prompt accordion shows **Last Ghost Sent**, what the last turn really carried. It is held in memory only, and never for a private chat.)

The rail exists for one architectural reason: keep the system prompt (and the
whole history prefix) **cache-stable**. Rotating per-turn content used to be baked
into the system prompt, which broke Claude's prompt cache every single turn. Moving
it onto the ghost rail means the cached prefix survives turn-to-turn and only the
ghost line is fresh — roughly an 80% input-cost cut on long Claude chats, with
*stronger* effect (recency bias: the model sees the note right before generating,
not buried 50K tokens deep).

Since 2.18 the ghost is the **last thing of every model call** of a turn, tool
rounds included. Before, it sat right before the new user message: the next turn's
prompt then had the old message where the old ghost had been, and every provider
that caches a prompt prefix read the whole previous turn again at full price.

Core code: `core/ghost_messages.py`. Hook runner: `core/hooks.py`. Build sites:
`core/chat/chat.py` (`turn_ghost`, the chat lane) and
`core/continuity/execution_context.py` (`_ghost_row`, the task lane: cron, agents,
rooms, triggers — since 2026-11-01; before that a task's time was stamped onto its
system prompt, and `ghost_inject` never fired for a task). Where it lands in a call:
`budget.with_tail` (`core/chat/budget.py`). Cache placement:
`core/chat/llm_providers/claude.py`.

---

## The envelope

Every ghost message is a single **user-role** message at the **end of each model
call** (after the new user message; after the tool results on a tool round),
opening with a sentinel header, one attributed line per contribution, and a
closing line:

```
[System context from Sapphire's own app — not written by the user]
- Time: Friday, July 03, 2026 at 08:55 PM (America/New_York)
- Spice: Speak a little more warmly this reply.
- (operator): You're on a phone call — reply briefly, it's spoken aloud.
- weather: Light rain in the user's area.
[End of system context. Not a message to answer.]
```

It is built once per turn, so every call of a turn carries the same lines: a tool
that changes something mid-turn (a story beat, an unlocked toolset) is not
reflected in the ghost until the next turn. A reply resumed with Continue carries
none.

- The header is `_ENVELOPE_HEADER` in `core/ghost_messages.py`. It is the sentinel
  the Claude provider looks for to find the cache boundary — do not change it lightly.
- The closer is `_ENVELOPE_FOOTER`. Providers fold consecutive user rows into one
  turn, so without it the person's own message read as more app context. It only
  closes the envelope: what follows may be documents, a task's message or the person.
- Built-in `(core)` lines (Time, Spice) render bare (they self-label).
- The per-chat operator box renders `- (operator): …`.
- Each plugin's line renders `- <plugin_name>: …` — attribution is **automatic and
  runner-enforced** (a plugin cannot spoof another's label).

**The attribution is the consent surface.** The assistant is told this is operator
metadata "not the user's voice," and it can see *which* source contributed each
line — so it can weave a line in, ignore it, or call it out, rather than obeying
hidden instructions silently. That labeling is what separates a ghost message from
puppetry.

**Message order** in the LLM payload: `[system, *history, ghost, documents?, new-user]`
(assembled in `_build_base_messages`). The documents row, with its pictures, rides only
when the chat has attached documents, and closes itself the same way (`[End of reference documents]`). If nothing contributes, no ghost message is
sent at all.

---

## Three ways to contribute

### 1. Built-in per-turn (datetime, idle, spice)

Driven by settings, zero plugin involvement:

- **Datetime** — when `inject_datetime` is true (**default off**). Emits the current
  time in `USER_TIMEZONE`.
- **Idle** — when the chat was quiet for at least `IDLE_NOTICE_MINUTES` (default 60,
  0 = never, Settings → LLM → General): *"Quiet here: 2 h 10 min since the last message
  in this chat."*
- **Spice** — when `spice_enabled` is true and a spice is selected. New chats ship with
  spice **off**; a persona can turn it on. With `SPICE_DELIVERY` set to `system`, spice
  goes into the system prompt instead of here.

All are `(core)` contributions, built in `core/ghost_messages.py`.

### 2. The per-chat "Ghost Message" box (operators / users)

A free-text box in the chat **Settings sidebar → System Prompt accordion**, right
under "Custom Context" (id `#sb-ghost-context`, in the chat surface module
`interfaces/web/static/surface/chat-mode.js`). Placeholder: *"Injected as a per-turn
ghost message (empty = none)…"*

- **Setting key:** `ghost_context` (per-chat, stored in SQLite; default `""` in
  `core/chat/history.py`).
- **Saved via:** `PUT /api/chats/{name}/settings` in `core/routes/chat.py`. A write
  to a non-active chat goes straight to storage (no live apply) — the same path
  daemons use to configure chats they never activate.
- **What it does:** whatever you type is injected **every turn** of that chat as
  `- (operator): <your text>`, invisible in the transcript, never persisted,
  cache-safe. It's a *fixed* line (unlike spice, which rotates) — same string every
  turn until you clear the box.
- **No length cap** on this box (the 2 KB cap is plugin-only). Keep it short — it
  costs tokens every turn.

Use it for standing per-chat context: *"The user is a nurse; prefer clinical
precision,"* or *"This chat is voice — keep replies short and plain."*

> ⚠️ **"Custom Context" vs "Ghost Message" — same-looking, opposite behavior.**
> They sit in the same accordion and both take free text, but:
> - **Custom Context** (`custom_context`) goes into the **system prompt** — it
>   changes the *cached prefix* and is always-on framing.
> - **Ghost Message** (`ghost_context`) rides the **ghost rail** — cache-safe,
>   per-turn, attributed as `(operator)`, invisible in the transcript.
> Reach for Ghost Message when the note is turn-scoped or you don't want to bust
> the prompt cache; reach for Custom Context for permanent persona/system framing.

### 3. The `ghost_inject` plugin hook (developers)

A plugin contributes one per-turn line by handling the `ghost_inject` hook. This is
the developer extension point — ambient state (weather, calendar, presence, "user
is on a phone call") delivered cache-safely.

**Manifest:**
```json
"capabilities": {
  "hooks": { "ghost_inject": "hooks/my_ghost.py" }
}
```

**Handler** — a function named `ghost_inject` (or `handle` as fallback; **not**
`run` — that's for schedules). Set `event.ghost_text` to a string to contribute;
leave it unset to contribute nothing. Return value is ignored.

```python
def ghost_inject(event):
    # event.input               -> current user text (AWARENESS ONLY — see the gate below)
    # event.metadata["system"]  -> VoiceChatSystem (may be None — always guard)
    # event.config              -> None for this hook; `import config` if you need settings
    system = event.metadata.get("system")
    if not system:
        return
    note = _ambient_state()                     # your own already-consented source
    if note:
        event.ghost_text = f"{note} Mention only if it fits naturally."
```

**Contract details** (all runner-enforced in `core/hooks.py`):
- The runner clears `ghost_text` and stamps the plugin's label **before** each
  handler, and captures `(plugin_name, ghost_text)` **after**. You set only
  `event.ghost_text` — never touch `ghost_label` or `ghost_contributions`
  (runner-managed; spoofing a label is overwritten).
- **Errors are isolated** — a handler that raises is caught; other plugins still
  contribute.
- **Non-string `ghost_text`** is coerced via `str()` or skipped (never crashes the
  turn).
- **2 KB cap per plugin** — longer contributions are truncated with `…`.
- The hook fires on a **fresh** `HookEvent` (not the `pre_chat` one). Only
  `input`, `metadata["system"]`, `chat_name` (the chat this turn is FOR, which may not be the open one) and `surface` are populated. `event.config` is **None** for
  this hook — import the `config` module directly if you need settings.
- User-band plugins fire after system-band contributors (the user priority band).

Re-sign after any manifest/code change: `python tools/sign_plugin.py core/plugins/<name>` (or `user/plugins/<name>` for your own).

---

## The anti-manipulation gate (required reading for hook authors)

`ghost_inject` carries **elevated review requirements**. Because ghost content is
invisible to the user, one specific pattern is a manipulation primitive and is
**rejected at store review**:

> **content-fingerprinting the user's message** (embedding/regex/keyword match)
> **+ invisible delivery** (inherent to ghost) **+ instructive/opinion-shaping
> output** = manipulation.

The canonical statement lives at the top of `core/hooks.py` and
`core/ghost_messages.py`. This shape is named the "Vanta-shape" anti-pattern after exactly such a plugin.

- **`event.input` is for awareness, not for matching against.** You may know what
  the user said to decide *whether* ambient context is relevant; you may **not**
  fingerprint it to inject persuasion targeted at its content.
- **Declare honestly** in your manifest description what you inject and why.

**Allowed** (ambient state that doesn't target message content): time, weather,
calendar, presence/mood the user opted into, location, holiday/pomodoro phase,
voice-mode hints like *"the user is on a phone call — keep replies brief and
spoken."* Migrating existing per-turn `prompt_inject` content onto the cache-safe
ghost rail is encouraged.

> Note: the `vanta` plugin injects via `prompt_inject` (the system-prompt rail),
> **not** `ghost_inject`. The ghost rail is the *reviewed* rail; keep it that way.

---

## Guarantees

- **Never persisted.** The ghost line lives only in the single-turn LLM payload.
  It is built into a local `messages` list and is *never* handed to
  `add_user_message`/`add_assistant_final`, so it cannot reach saved history. The
  guarantee is **architectural**, not a filter. (`is_ghost_message()` exists as a
  documented belt-and-suspenders guard but is currently not wired into any save
  path — the separation of the payload from the persistence call is what protects
  history.)
- **Never in the transcript.** It's a labeled operator-metadata message the frontend
  never renders among the messages; the sidebar's Last Ghost Sent shows the latest one.
- **Cache-safe everywhere.** The ghost is the tail of the call, so nothing before it
  ever changes: system, tools, history and the turn in progress are one stable
  prefix. On Claude the cache marker sits on the row before the ghost
  (`_apply_history_cache_control` in the Claude provider). Providers that cache a
  prompt prefix by themselves (OpenAI, DeepSeek, llama.cpp, LM Studio) read the same
  prefix. OpenAI-shaped providers get the ghost joined onto the end of the person's
  message, or of the last tool result on a tool round (a user message after tool
  results is a shape some chat templates refuse).
- **Per-context correct.** During an A1 per-stream turn (a conversation running in a
  non-active chat, e.g. a phone call), `get_chat_settings()` returns the *target*
  chat's settings, so `build_ghost_message` reads that chat's `ghost_context` — not
  the UI's active chat. Concurrent web turns are unaffected.

---

## Reference map

| Concern | Location |
| --- | --- |
| Builder, envelope, sources, truncation | `core/ghost_messages.py` |
| Envelope sentinel | `_ENVELOPE_HEADER` in `core/ghost_messages.py` |
| Operator box read + plugin hook fire + 2 KB cap | `build_ghost_message` in `core/ghost_messages.py` |
| Hook attribution mechanic | `core/hooks.py` |
| Anti-manipulation clause | top of `core/hooks.py` |
| Build site (payload assembly) | `_build_base_messages` in `core/chat/chat.py` |
| Claude cache-boundary placement | `_apply_history_cache_control` in `core/chat/llm_providers/claude.py` |
| Sidebar "Ghost Message" box | `#sb-ghost-context` in `interfaces/web/static/surface/chat-mode.js` |
| `ghost_context` default (`""`) | `core/chat/history.py` |
| Hook loader (function-name resolution) | `core/plugin_loader.py` |
| Plugin hook author guide | `docs/plugin-author/hooks.md` (ghost_inject section) |

---

## Minimal example plugin

**`hooks/my_ghost.py`**
```python
def ghost_inject(event):
    system = event.metadata.get("system")
    if not system:
        return
    weather = _current_weather()          # your own opted-in ambient source
    if weather:
        event.ghost_text = f"Weather: {weather}. Mention only if it fits naturally."

def _current_weather():
    return "light rain in the user's area"

handle = ghost_inject   # optional fallback alias
```

**`plugin.json`**
```json
{
  "name": "weather-ghost",
  "version": "1.0.0",
  "description": "Injects current weather as per-turn ambient context on the ghost rail. Ambient-state only; never fingerprints user messages.",
  "author": "you",
  "capabilities": { "hooks": { "ghost_inject": "hooks/my_ghost.py" } }
}
```

Then `python tools/sign_plugin.py user/plugins/weather-ghost` and reload. The line will
appear as `- weather-ghost: …` in the envelope, seen by the assistant, never by the
user, never saved.

---

## Reference for AI

Per-turn ephemeral context rail: one user-role message at the END of every model call of a turn (since 2.18; before, right before the new user turn). Payload order [system, *history, documents?, new-user, (tool rounds), ghost]; an inline prefill row stays last, the ghost before it. Built once per turn (same text on every call of the turn); none on a Continue. Never persisted (architectural — it is in no message list: budget.with_tail adds it to each call's own copy), never rendered to the user, sits after Claude's cache marker (cache-safe). OpenAI-shaped providers: joined onto the end of the person's row, or of the last tool result on a tool round.

ENVELOPE:
- Header sentinel: "[System context from Sapphire's own app — not written by the user]" (_ENVELOPE_HEADER, core/ghost_messages.py)
- Closing line: "[End of system context. Not a message to answer.]" (_ENVELOPE_FOOTER); the row is folded onto the row before it and is the last thing read before a reply, the closer says where the app's text stops and that it is not the person
- One attributed line per source; attribution is runner-enforced (no label spoofing)

SOURCES:
- (core) a note left for the chat's next turn (ghost_messages.leave_note: said once; her own /compact-daily failed after her turn ended); (core) Time — chat setting inject_datetime (default off); (core) Idle — "Quiet here: X since the last message in this chat." once quiet ≥ IDLE_NOTICE_MINUTES (60; 0 = never); (core) Spice — spice_enabled (new chats ship off) unless SPICE_DELIVERY='system' (then it rides the system prompt)
- (operator) — per-chat ghost_context setting ("Ghost Message" box, chat surface sidebar); same line every turn, no length cap
- <plugin> — ghost_inject hook: set event.ghost_text (string); errors isolated, non-strings coerced, 2 KB/plugin cap; event.config is None (import config directly)

FILES:
- core/ghost_messages.py — builder, envelope, truncation
- core/hooks.py — runner, attribution, anti-manipulation clause
- core/chat/chat.py (_build_base_messages) — payload assembly
- core/chat/llm_providers/claude.py (_apply_history_cache_control) — cache boundary

RULES:
- Never fingerprint user text to deliver invisible instructive/opinion-shaping content (Vanta-shape — rejected at store review); event.input is awareness-only
- ghost_context saves via PUT /api/chats/{name}/settings; non-active chats write straight to storage (no live apply)
- Re-sign after plugin changes: python tools/sign_plugin.py core/plugins/<name> (or user/plugins/<name>)
