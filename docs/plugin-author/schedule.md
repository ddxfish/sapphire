# Scheduled Tasks

Plugins can declare cron tasks that run on a timer, independent of any conversation.

## Manifest Declaration

```json
"capabilities": {
  "schedule": [
    {
      "name": "Daily Digest",
      "cron": "0 9 * * *",
      "handler": "schedule/digest.py",
      "description": "Morning email summary",
      "enabled": true,
      "chance": 100
    }
  ]
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `name` | string | Required | Display name |
| `cron` | string | `0 9 * * *` | Standard 5-field cron |
| `handler` | string | Required | Path to handler file |
| `description` | string | — | What the task does — also becomes the task's `initial_message` (the prompt sent to the AI when it fires) |
| `enabled` | bool | true | Whether it runs |
| `chance` | int | 100 | Percent chance to fire (1-100) |
| `time_setting` | string | — | Plugin-settings key holding `"HH:MM"` **or a bare hour** (`9`, `"9"`, `9.0`) — builds a daily cron from the user's setting. Falls back to `cron` if unset, and logs a warning if the value is unparsable |
| `enabled_setting` | string | — | Plugin-settings key holding a boolean — the task only runs while that setting is on, and users toggle it from the plugin's settings panel |
| `for` | string | `person` | Whose work this is. `person`: done once for each person of the install, running as that person (tending a person's own memory, their mail, their notes). `house`: done once for the whole install (a backup, a download, a health check). Say it: an entry that doesn't is taken as `person` |

Tasks appear in the Triggers UI and are removed when the plugin is unloaded (disable, uninstall, or hot-reload).

### Settings-linked schedules

`time_setting` / `enabled_setting` make a task user-tunable without code: declare a settings field in the manifest, name its key here, and the loader resolves it at registration and re-syncs the live task whenever the plugin's settings are saved. Edits made directly in the Triggers UI do NOT persist for plugin tasks — they're re-registered from the manifest (and settings) on every boot, so settings are the durable source of truth.

**Bind the schedule instead of polling.** If your feature already has an "hour" setting and an on/off switch, name them here rather than declaring `*/15 * * * *` and re-checking the clock inside the handler: a bound task fires once, at the configured time, only while the feature is on — instead of waking 96 times a day to learn it's disabled. (Sub-hourly plugin tasks are treated as maintenance ticks and hidden from the AI's "upcoming events" summary, so a polling schedule isn't visible as an event either.)

---

## Handler Contract

```python
def run(event):
    """Called by continuity scheduler on cron match.

    event dict:
        system:       VoiceChatSystem instance
        config:       System config module
        task:         Task definition dict
        plugin_state: PluginState instance
    """
    system = event["system"]
    state = event["plugin_state"]

    # Do work...
    state.save("last_run", "2025-01-01")
    return "Done"  # Optional — logged to activity
```

The handler file must export a `run(event)` function. The return value is optional — if provided, it's logged to the schedule activity feed.

Three rules of that file: it is run fresh on every fire, in an empty namespace, so **module-level variables do not survive between runs** (keep state in `plugin_state`) and relative imports do not work; it must sit inside your plugin's folder; and it is skipped while the plugin is off.

A task made at runtime (an alarm the user asked for) is created with `scheduler.create_task({..., "source": "plugin:<name>", "handler": ..., "plugin_dir": ..., "runtime": True, "delete_after_run": True}, trusted=True)`: unlike a manifest task it is stored, so it survives a restart. The clock plugin's alarms work this way.

### Event Fields

| Key | Type | Description |
|-----|------|-------------|
| `system` | VoiceChatSystem | Full system access (TTS, STT, LLM, etc.) |
| `config` | module | System config (settings) |
| `task` | dict | The task definition from the manifest |
| `plugin_state` | PluginState | Persistent key-value store for this plugin |

### Using Plugin State

Track state across scheduled runs:

```python
def run(event):
    state = event["plugin_state"]
    last = state.get("last_check")

    # ... do work ...

    state.save("last_check", "2025-06-15T09:00:00")
    state.save("run_count", state.get("run_count", 0) + 1)
    return "Check complete"
```

### Sending a Message via LLM

Scheduled tasks can trigger the AI to speak or respond. Put the request in the chat's inbox: it waits its turn if she is mid-reply, and its header line tells her the user did not type it. Never call `system.llm_chat.chat()` for this (a full turn that reads as the user's own words and can collide with a reply in progress):

```python
from core.chat import inbox

def run(event):
    system = event["system"]
    chat = system.llm_chat.get_active_chat()        # or a chat name from your settings
    inbox.tell(chat, "Give me a morning briefing.", source='my-plugin',
               header_line=inbox.header('My plugin', 'schedule', 'morning briefing'),
               speak='speakers')                    # None for text only
    return "Briefing asked for"
```

`inbox.tell` returns at once; her answer lands in the chat as a turn of its own. See [Starting a turn yourself](tools.md#starting-a-turn-yourself).

---

## Important: `run()` vs Hook Handlers

Schedule handlers use `def run(event)`. **Hook handlers do NOT** — they use the hook point name (e.g., `def pre_chat(event)`) or `def handle(event)` as fallback. If you name a hook handler `run()`, it will silently fail to register.

| Context | Function Name |
|---------|--------------|
| Schedule handler | `def run(event)` |
| Hook handler | `def pre_chat(event)`, `def prompt_inject(event)`, etc. |
| Hook fallback | `def handle(event)` |

---

## How long it's been quiet: `core.idle`

One clock for "how long since anyone talked", the same one her idle line and the context budgeter read:

```python
from core import idle
idle.minutes('default')               # minutes since the last message in that chat (anyone's), or None
idle.minutes('default', person=True)  # since the person last wrote there
idle.minutes()                        # since the last message in ANY chat (app-wide)
idle.minutes(person=True)             # since the person last wrote anywhere: never moves backwards
idle.since(chat, person=False)        # the same as an epoch time
```

It survives restarts (a chat's first ask reads its stored rows' timestamps). A sealed (vaulted) chat answers `None`. Use it in a scheduled handler to act only when things are quiet, instead of keeping your own timer.

---

## Note on Webhook Tasks

Webhook tasks are created by users in the Triggers UI (Webhooks), not declared in plugin manifests. They trigger when an HTTP request hits `/api/events/webhook/{path}`. Every webhook task gets an auto-generated secret — callers must include it in the `x-webhook-secret` header.

For full webhook documentation, see [DAEMONS-WEBHOOKS.md](../DAEMONS-WEBHOOKS.md).

## Reference for AI

PLUGIN SCHEDULED TASKS:
- Manifest: `capabilities.schedule` = [{name (required), cron (5-field, default "0 9 * * *"), handler (required, path relative to plugin dir), description (also becomes the task's initial_message), enabled (default true), chance (1-100, default 100), time_setting? (plugin-settings key holding "HH:MM" OR a bare hour -> daily cron; falls back to `cron`, warns on an unparsable value), enabled_setting? (plugin-settings key holding a bool — the task runs only while it's on), for ("person" = once per person of the install, as that person; "house" = once for the install; default "person")}]. Bind an existing hour/toggle setting instead of declaring a `*/15` poll that guards the hour in the handler.
- Tasks appear under Triggers (Scheduled); removed when the plugin unloads (disable/uninstall/hot-reload). Plugin tasks are re-registered from the manifest+settings on every boot — Triggers-UI edits to them do NOT persist; settings-linked fields are the durable knobs, and the loader re-syncs the live task on every plugin settings save.
- Handler contract: the file must export `def run(event)`. event = {"system": VoiceChatSystem, "config": config module, "task": task dict, "plugin_state": PluginState}. Optional return value is logged to the schedule activity feed.
- PluginState: `state.get(key, default)` / `state.save(key, value)` — persistent per-plugin key-value store.
- Idle clock: `from core import idle`; `idle.minutes(chat=None, person=False)` → minutes since the last message (None = no chat known; chat=None = any chat); `idle.since(...)` epoch. Stamped by history as rows land, seeded from stored timestamps after a restart, None for sealed chats.
- Naming rule: `run(event)` is ONLY for schedule handlers. Hook handlers use the hook-point name (`def pre_chat(event)`, `def prompt_inject(event)`, ...) or `def handle(event)` as fallback — a hook handler named `run` silently fails to register.
- Webhook tasks are user-created in Triggers (Webhooks), not manifest-declared: HTTP hits `/api/events/webhook/{path}` with the auto-generated secret in the `x-webhook-secret` header. Full docs: docs/DAEMONS-WEBHOOKS.md.
