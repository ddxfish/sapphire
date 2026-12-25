# Daemons

Daemons are long-running background processes that listen for external events and feed them into Sapphire's task scheduler. When an event arrives (new Telegram message, incoming email, etc.), the daemon emits it and the scheduler fires any matching tasks.

## How It Works

```
Daemon thread (your code)
  → listens for external events (polling, websocket, etc.)
  → calls plugin_loader.emit_daemon_event(source_name, json_payload)
    → scheduler finds tasks matching that source
    → task executes (LLM chat with event data as context)
    → if auto-reply: reply_handler routes response back to source
```

## Manifest Declaration

```json
{
  "capabilities": {
    "daemon": {
      "entry": "daemon.py",
      "event_sources": [
        {
          "name": "my_event",
          "label": "My Event",
          "description": "When something happens in my service",
          "filter_fields": [
            {"key": "sender", "label": "Sender Name"},
            {"key": "channel", "label": "Channel"}
          ],
          "task_fields": [
            {
              "key": "account",
              "type": "select",
              "label": "Account",
              "required": true,
              "dynamic": "/api/plugin/my-plugin/accounts",
              "help": "Which account to monitor"
            },
            {
              "key": "auto_reply",
              "type": "boolean",
              "label": "Auto-reply",
              "default": false
            }
          ]
        }
      ]
    }
  }
}
```

### Manifest Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `entry` | string | Yes | Path to daemon module (relative to plugin dir) |
| `event_sources` | array | No | Event types this daemon can emit |

### Event Source Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Unique event identifier (used in `emit_daemon_event`) |
| `label` | string | Yes | Human-readable name (shown in the Triggers UI) |
| `description` | string | No | Tooltip/help text |
| `filter_fields` | array | No | Fields users can filter on when creating tasks |
| `task_fields` | array | No | Per-task configuration fields shown in the Triggers UI |
| `realtime` | bool | No | Gate-only source — its events never fire one-shot tasks (see [Realtime sources](#realtime-sources-gate-only)) |

### Filter Fields

Filter fields let users narrow which events trigger their task. Each filter is matched against the event payload JSON.

```json
{"key": "username", "label": "Username"}
```

The scheduler ANDs all filters — every filter must match for the task to fire.

### Task Fields

Task fields are per-task configuration shown in the Triggers UI (Daemons) when creating a daemon task. They support these types:

| Type | Description | Extra Properties |
|------|-------------|-----------------|
| `select` | Dropdown | `options` (static — strings or `{value, label}` objects) or `dynamic` (API URL for async loading) |
| `boolean` | Toggle | `default` |
| `number` | Number input | `min`, `max`, `default` |
| `string` | Text input (the default for any other type) | `default`, `placeholder`; add `"widget": "password"` to mask the input |

Every field also takes `key`, `label`, `required` (marks the field required), and `help` (rendered as a tooltip).

The `dynamic` property fetches options from an API endpoint at render time — useful for account lists that change. The endpoint answers `{"options": [...]}` or `{"accounts": [...]}`: each entry a string, or an object with `value` and `label` (`id` or `name` are read when `value` is missing).

### Realtime sources (gate-only)

Declare `"realtime": true` on an event source when your daemon handles
sessions **live** (a voice line, a persistent socket) rather than handing
discrete events to the scheduler. For a realtime source, tasks are **gates,
not triggers**: `emit_daemon_event()` deliberately fires nothing — a one-shot
task would double-handle on top of your live session. Instead, your daemon
reads its matching tasks to decide whether and how to answer:

- `plugin_loader.active_daemon_accounts(source)` — which accounts are armed.
- `plugin_loader.get_enabled_daemon_task(source, account, payload)` — the
  winning task's config (chat target, persona, toolset). With a `payload`
  (e.g. `{"caller": "+1555..."}`), selection is most-specific-wins: a task
  whose filter matches beats the no-filter catch-all; a failing filter
  excludes the task; no match returns `None` and the daemon should decline
  the session.

The rule editor (Triggers > Realtime) shows your source's first `dynamic`
select as the rule's main choice (an account, a number, an avatar) and draws
the rest of your `task_fields` under it: boolean, number, text, a select with
static `options`, or a select with `dynamic`. A dynamic select there starts
with an empty row named by the field's `placeholder` ("Her own chat"), so
"none picked" can be a choice with a meaning of its own. Unless your source
is a phone line (it declares `ephemeral`), the rule carries a session and no
chat: a prompt, a toolset (none by default), a provider and model, read by
your daemon from the task it gets back (`task["prompt"]`, `task["toolset"]`,
`task["provider"]`, `task["model"]`).

---

## Daemon Module

Your `daemon.py` must export `start()` and `stop()`:

```python
# daemon.py — Minimal daemon skeleton

import logging
import threading

logger = logging.getLogger(__name__)

_thread = None
_stop_event = threading.Event()
_plugin_loader = None


def start(plugin_loader, settings):
    """Called by plugin_loader when the plugin loads."""
    global _thread, _plugin_loader
    _plugin_loader = plugin_loader
    _stop_event.clear()

    _thread = threading.Thread(target=_run, daemon=True, name="my-daemon")
    _thread.start()

    # Register reply handler if you support auto-reply
    plugin_loader.register_reply_handler("my-plugin", _reply_handler)
    logger.info("[MY-PLUGIN] Daemon started")


def stop():
    """Called by plugin_loader when the plugin unloads."""
    global _thread
    _stop_event.set()
    if _thread and _thread.is_alive():
        _thread.join(timeout=5)
    _thread = None
    logger.info("[MY-PLUGIN] Daemon stopped")
```

### start(plugin_loader, settings)

| Param | Type | Description |
|-------|------|-------------|
| `plugin_loader` | `PluginLoader` | The plugin loader instance — used for emitting events and reading state |
| `settings` | `dict` | Plugin settings (merged manifest defaults + user overrides) |

Called once when the plugin loads. If the scheduler isn't ready yet (early boot), the call is deferred automatically — you don't need to handle this.

### stop()

Called when the plugin unloads (toggle off, hot-reload, shutdown). Clean up threads, close connections.

### on_settings_saved(settings) — optional

Called after the user saves this plugin's settings, with the full effective settings dict. Without it, a value your daemon read in `start()` stays frozen until the next reload. Errors are logged, never raised into the save.

---

## Emitting Events

When your daemon detects something interesting, emit an event:

```python
import json

def _run():
    while not _stop_event.is_set():
        events = poll_my_service()
        for event in events:
            payload = json.dumps({
                "account": "main",
                "sender": event.sender,
                "channel": event.channel,
                "text": event.text,
            })
            _plugin_loader.emit_daemon_event("my_event", payload)
        _stop_event.wait(60)  # poll interval
```

**`emit_daemon_event(source_name, event_data, owner=None)`**

| Param | Type | Description |
|-------|------|-------------|
| `source_name` | `str` | Must match an `event_sources[].name` from your manifest |
| `event_data` | `str` | JSON string — the event payload passed to matching tasks |
| `owner` | a person | Optional. Whose event it is. When given, only that person's tasks hear it. Leave it out today: every task on the source hears the event. It is passed beside the payload, never inside it (the payload is what the outside world sent). |

The payload keys should include anything declared in your `filter_fields` so the scheduler can match filters. Include enough context for the LLM to understand what happened.

### Sending images (vision)

A daemon event can carry images so a vision-capable model *sees* them (e.g. a
Discord message with an attached screenshot). Add an **`images`** key to the
payload — a list of `{"data": <base64>, "media_type": ...}` objects:

```python
import base64

payload = json.dumps({
    "account": "main",
    "sender": event.sender,
    "text": event.text,
    "images": [
        {
            "data": base64.b64encode(image_bytes).decode(),  # raw base64, NOT a data: URI
            "media_type": "image/png",                        # png | jpeg | gif | webp
        },
    ],
})
_plugin_loader.emit_daemon_event("my_event", payload)
```

Contract and behavior:

- **Field name must be exactly `images`**, each entry exactly `{"data", "media_type"}`.
  `data` is plain base64 (no `data:image/...;base64,` prefix). Anything else is ignored.
- **Validated at the boundary:** non-image `media_type`, undecodable base64, or images
  over 10 MB are dropped with a log; max 8 images per event. Malformed entries never
  reach the model or the chat — they're skipped, not stringified.
- **Vision gate:** the image is sent to the model only if the task's provider supports
  vision. For OpenAI-compatible / Anthropic-compatible custom providers, enable the
  **Vision model — can see images** checkbox on the provider (Settings → LLM). Non-vision providers get a
  text description of the image instead (local, no network).
- **Persistence:** the image is stored once in the chat DB and shown in history via a
  marker — the base64 is *not* re-sent every turn, so it won't bloat the chat.

---

## Reply Handlers

If your daemon supports auto-reply (sending the AI's response back to the source platform), register a reply handler in `start()`:

```python
plugin_loader.register_reply_handler("my-plugin", _reply_handler)
```

The handler is called when an event-triggered task completes:

```python
def _reply_handler(task, event_data, response_text):
    """Route LLM response back to the source.

    Args:
        task: The task dict that was triggered
        event_data: The original event payload (dict, already parsed)
        response_text: The LLM's response text
    """
    channel = event_data.get("channel")
    send_to_my_service(channel, response_text)
```

The reply handler name in `register_reply_handler` must match your plugin name, and the source name must be registered by your plugin — the system uses this to look up the correct handler.

**Tell her what becomes of her answer.** If your handler sends her answer somewhere a person will read it (a mail, a post), pass `note=`:

```python
def _reply_note(task, event_data):
    if not task.get("trigger_config", {}).get("auto_reply"):
        return None                      # nothing is sent: nothing to say
    return "Your final answer to this turn is posted to the channel. Put <<PASS>> in it to post nothing."

plugin_loader.register_reply_handler("my-plugin", _reply_handler, note=_reply_note)
```

The note is one or two plain sentences (it is cut at 400 characters). It is put inside the task's own labeled instructions for that run, above the event's text, so she reads it as the app's word and not as something the sender wrote. Say only what is sure. Without a note she knows where her answer goes only if the person wrote it into the task's prompt.

---

## Account-Aware Daemons

If your daemon manages multiple accounts, use `active_daemon_accounts()` to only connect accounts that have active tasks:

```python
active = plugin_loader.active_daemon_accounts("my_event")
# Returns: {"account1", "account2"} — only accounts with enabled daemon tasks
```

This avoids connecting to accounts nobody is listening on.

---

## Lifecycle

1. Plugin loads → `start(plugin_loader, settings)` called
2. If scheduler not ready → start is deferred until scheduler registers
3. Daemon thread runs, polling/listening for events
4. Event detected → `emit_daemon_event()` → scheduler fires matching tasks
5. Task completes with auto-reply → reply handler routes response back
6. Plugin unloads → `stop()` called → clean up threads/connections

Daemons survive hot-reload — `stop()` is called before unload, then `start()` again after reload.

---

## Real Examples

| Plugin | Event Source | What It Does |
|--------|------------|--------------|
| `core/plugins/telegram/` | `telegram_message` | Telethon client, listens for incoming messages via asyncio event loop |
| `core/plugins/discord/` | `discord_message` | py-cord bot, listens for channel messages (also voice, presence, proactive schedules) |
| `core/plugins/email/` | `email_message` | IMAP polling (configurable interval), checks for UNSEEN mail |
| `core/plugins/mcp_client/` | — | MCP server connections (daemon without event sources) |

---

## Threads: who the work is for

Every turn, tool call and request in Sapphire is done for someone, and a new thread starts with nobody. Today an install has one person and nothing is refused, but work that reaches a turn, a tool or a person's data with nobody acting is logged (`nobody is acting at ...`), and a later Sapphire with more than one person will refuse it. Start your threads with `core.acting` and your plugin is ready for that day:

```python
from core import acting

# In a tool or a route (someone asked for this): the thread acts as whoever is acting now.
acting.spawn(_render, args=(job,), name="my-plugin-render").start()

# In a daemon's start(): the house's own loop, acting as nobody.
_thread = acting.house(_run, name="my-daemon")
_thread.start()

# Inside that loop, when one item is somebody's (a message on an account, a reading from a device):
with acting.unless_someone(acting.account_owner("my-plugin", account), "my-plugin"):
    plugin_loader.emit_daemon_event("my_source", payload)
```

- `acting.spawn(target, args=(), kwargs=None, name=None, daemon=True)` and `acting.house(...)` return a `threading.Thread` that is not started yet. `acting.spawn_timer(interval, fn)` and `acting.house_timer(interval, fn)` are the `threading.Timer` forms.
- Only who is acting is carried into the thread. The memory scope, the private flag and the tool context are not: pass what the thread needs as arguments.
- `acting.as_(person, door)` acts as someone for a block; `acting.unless_someone(person, door)` does so only when nobody is acting yet (a place reached both from a request and from your own loop). The owner helpers say whose a thing is: `account_owner(plugin, account)`, `device_owner(row)`, `task_owner(task)`, `chat_owner(chat)`. On a one-person install they all answer that person.
- `acting.by_token()` is true when an API key is the caller, not the person at their own screen and not a turn of hers. A route that returns a person's data to the app's own pages should check it before answering a key.
- Never save what `acting.person()` returns: it is not an id yet and refuses to be written to JSON or a database.

A plain `threading.Thread` still works in 2.18. It is the thread that will stop working first.

## Firing one task of your own

`emit_daemon_event` hands an event to every task listening to a source. To fire ONE task you own (a clock inside your daemon reaching a task's own time), use `plugin_loader.fire_task(task_id, payload, plugin="<your name>")`: it skips the message filter, refuses a realtime rule, and routes the answer to your reply handler. `plugin_loader.tasks_for_source(source)` lists the tasks on one of your sources; `tasks_matching(source, event)` those whose filter passes.

## Reference for AI

THREADS (core.acting): a new thread has nobody acting. `acting.spawn(target, args=(), kwargs=None, name=None, daemon=True)` = a Thread (not started) acting as whoever acts NOW (a tool, a route); `acting.house(...)` = the house's loop, nobody acting (a daemon's start()); `spawn_timer` / `house_timer(interval, fn)` likewise. Only the person is carried (not scope, not the private flag, not the tool context). In a house loop, per item: `with acting.unless_someone(acting.account_owner(plugin, account), '<door>'):` (also `device_owner(row)`, `task_owner(task)`, `chat_owner(chat)`; `as_(person, door)` sets it outright). `acting.by_token()` = an API key is calling. 2.18: one person, nothing refused, a "nobody is acting at ..." log line marks a spot to fix; never store `acting.person()`.
DAEMON SYSTEM:
- Plugin declares `capabilities.daemon` with `entry` (module path) and `event_sources` (what events it emits)
- Module exports `start(plugin_loader, settings)` and `stop()`; optional `on_settings_saved(settings)` runs after each settings save (full effective dict) — else values read in start() stay frozen until reload
- Event source entry: `{name, label, description?, filter_fields?, task_fields?, realtime?}` (description = help text in the Triggers UI)
- Daemon thread listens for external events, calls `plugin_loader.emit_daemon_event(source_name, json_payload)`
- Scheduler finds tasks matching source, fires them with event data as context
- Reply handlers route LLM responses back to source platform
- `active_daemon_accounts(source_name)` returns set of accounts with active tasks
- Filter fields: AND-matched against event payload
- Task fields: per-task config — select (static `options` or `dynamic` API URL), boolean (`default`), number (`min`/`max`), string default (`placeholder`, `widget: "password"` masks); all take key/label/required/help
- `realtime: true` on an event source = gate-only: `emit_daemon_event` fires NO tasks; the daemon reads gates via `active_daemon_accounts(source)` + `get_enabled_daemon_task(source, account, payload)` (most-specific filter wins, no match => decline the session); the Realtime rule editor draws the source's other task_fields too (boolean, number, text, static select, dynamic select whose empty first row is named by `placeholder`); a non-phone source's rule holds a session (prompt, toolset default none, provider, model) and `chat_target: ''`
- Lifecycle: start on load, stop on unload, survives hot-reload
- Images: add `"images": [{"data": <base64>, "media_type": "image/png"}]` to the payload — sent to vision-capable providers (gated on the provider's vision support), stored once in the chat DB via a marker (no per-turn replay bloat); max 8 images, 10 MB each, png/jpeg/gif/webp
- `plugin_loader.fire_task(task_id, payload, plugin=name)` fires one task of your own (no filter, never a realtime rule); `tasks_for_source(source)`, `tasks_matching(source, event)` list them.
