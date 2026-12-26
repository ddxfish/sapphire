# Continuity Mode

Your AI doesn't have to wait for you to talk first. Continuity lets Sapphire wake up on a schedule and do things on its own—greet you in the morning, check the weather, run a dream sequence while you sleep, or remind you about something important.

<img width="50%" alt="sapphire-heartbeat" src="https://github.com/user-attachments/assets/4f12989f-96d2-4407-bf0a-5309738415ad" />


## What's It For?

- **Morning greeting** — "Good morning! Here's what's happening today..."
- **Dream mode** — Let the AI ramble to itself at 3 AM with a creative prompt
- **Home automation** — "Turn on the lights at sunset" (with Home Assistant tools)
- **Alarm clock** — Wake up to a personalized message instead of a beep
- **Random hellos** — 20% chance every hour to say something unexpected
- **Scheduled research** — Check news on a topic every morning
- **Journaling prompts** — Daily nudge to write
- **Nightly compact** — She runs `/compact-daily` on her own chat so each finished day becomes one summary ([recipe](SLASH-COMMANDS.md#every-night))

## How It Works

1. Create a task with a schedule (cron format)
2. When the time hits, Sapphire sends your "initial message" to the AI
3. AI responds using whatever prompt, tools, and voice you configured
4. Optionally speaks the response out loud via TTS

The message is labeled for her, so she can tell a task's turn from you typing. You don't add tags yourself:

```
[Task "Morning check" (heartbeat); not typed by the user]
Good morning! Anything on the calendar?
[End of task message]
```

In a named chat that is also what the chat shows and keeps. A task set off by an event (a Telegram message, an email, a webhook) puts the event's text after the closing line, outside the label: only the task's own words are marked as the app's.

The **Chat Name** field decides where that happens. Name a chat and the task runs inside it with saved history—she remembers previous runs, and you can read the conversation later. The UI never switches chats on its own. Leave it blank and the task runs in an invisible, ephemeral background context that leaves no chat behind.

**A task can skip the AI entirely.** The editor's **Runs** radio has two settings: **Chat** (the default, everything above) and **Device**. A Device task runs one device action from [Settings > Devices](DEVICES.md) on its schedule with no model in the loop — back up to a satellite's SD card every Sunday at 4 AM, or a folder on a USB stick nightly. Pick the device, the capability and the action from what the device offers; the message and AI sections hide because nobody reads them. Actions that ask for an "I UNDERSTAND" on the Devices page (formatting a card) are never offered on a schedule. The device's answer becomes the task's last response; a failed run shows the same error toast as any other task.

Time-based tasks are half the picture: Sapphire can also react to outside events—Discord messages, email, live phone calls, HTTP requests. Those lanes (daemons, realtime rules, webhooks) share the same task machinery and are covered in [Daemons & Webhooks](DAEMONS-WEBHOOKS.md).

## Task Fields

**Schedule and firing**

| Field | What it does |
|-------|--------------|
| **Name** | Label for the task. Shows in the list and activity log. |
| **Schedule** | When to run (cron format—see below). Heartbeats use a simple interval ("beats every 30 minutes") instead. |
| **Active hours** | Only fire inside an hour window—cron matches outside it are skipped. Overnight windows work (e.g. 8 PM–4 AM). |
| **Chance %** | Probability the task actually fires. 100 = always, 50 = coin flip. Good for random variety. |
| **Max runs** | Auto-disable after this many runs. 1 = one-shot task, 0 = unlimited. The editor shows progress toward the cap. |
| **Delete after run** | Remove the task itself once it finishes its runs—for one-shots that should leave no trace. |

**AI and chat**

| Field | What it does |
|-------|--------------|
| **Persona** | Auto-fills prompt, voice, toolset, model, scopes, and more from a persona profile. You can still override individual settings. |
| **Prompt** | Which prompt preset to use. |
| **Toolset** | Which tools the AI can access. "none" disables tools entirely. |
| **Which clock** | Schedules and Active Hours follow the time zone in your profile. If you never set one (the list shows *Not set (this computer's clock)*), they follow this computer's own clock, the same one the daily compact and the calendar use. Before 2.18 an unset zone meant UTC for tasks; the update tells you once which tasks moved. For UTC on a computer that is not on it, choose the entry named *UTC* in the list. A zone name the computer does not know (a typo in the settings file) falls back to the computer's clock and is named once in the log. |
| **LLM Provider** | Which AI backend. "Auto" uses your default. A task that runs in a chat set to one provider you marked "Local / private server" runs on that chat's provider and model instead, unless the task's own provider is a private one too: the task is handed the chat's whole history, and a local-only chat's words stay on private models. The same goes for a chat on Auto when every provider Auto can use is private: a task there that names a cloud provider runs on Auto. |
| **Model** | Specific model override (optional). |
| **Private** | Force this task onto local providers only. Auto-checked when the pinned prompt requires privacy. |
| **Chat Name** | Blank = invisible background run, no chat saved. Filled = run in that chat and keep history. |
| **Initial Message** | What gets sent to the AI when the task triggers. "Good morning!" or "Continue the story." |
| **Inject datetime** | Tell the AI the current date and time on each run, so it knows when it is. |

**Voice**

| Field | What it does |
|-------|--------------|
| **Speak on server speakers** | Play the response through TTS on the machine Sapphire runs on. |
| **Play in browser** | Send the TTS audio to open browser tabs instead—one tab claims and plays it. |
| **Voice / Pitch / Speed** | Override the TTS voice for this task. Pitch and speed range 0.5–2.0; blank = current defaults. |

**Mind and limits**

| Field | What it does |
|-------|--------------|
| **Mind scopes** | Per-task memory and contacts scopes (plus any plugin scopes). Default "none"—isolated unless you say otherwise. |
| **Context window** | Token budget for the whole request — system prompt, tool schemas, history and the reply. 0 = the app's `CONTEXT_LIMIT`. See [CONTEXT.md](CONTEXT.md). |
| **Max parallel tools / Max tool rounds** | Per-task tool execution limits. 0 = app default. |

If a task targets a private chat and the vault is locked, the Chat Name shows **🔒 locked vault** instead of the name — saving the task keeps the real target, or type a name to retarget. A task that fires at a sealed chat fails loudly rather than creating a plaintext chat with the same name. See [PRIVACY.md](PRIVACY.md).

## Cron Basics

Cron format: `minute hour day month weekday`

| Pattern | When it runs |
|---------|--------------|
| `0 9 * * *` | 9:00 AM every day |
| `30 7 * * 1-5` | 7:30 AM weekdays only |
| `0 */2 * * *` | Every 2 hours |
| `0 0 * * *` | Midnight |
| `*/15 * * * *` | Every 15 minutes |
| `0 22 * * 0` | 10 PM on Sundays |

Use `*` for "any value". Use `*/N` for "every N". Use `1-5` for ranges (1=Monday, 0 or 7=Sunday).

## The UI

**Triggers** on the nav rail is a group of six views:

| View | What lives there |
|------|------------------|
| 💓 **Heartbeat** | Recurring self-pulses on a simple interval ("beats every 30 minutes"), and beside them **Idle Heartbeats** that wake her once you have been quiet a while (below). Vitals cards plus a heartbeat timeline. |
| 📅 **Scheduled** | Tasks at set times—one-off or recurring. Two columns: what **you** scheduled, and what **Sapphire** scheduled herself (via her `schedule_task` tool) or her plugins declared. |
| 📡 **Daemons** | Event listeners (Discord, email, Telegram) that wake her when something happens. |
| ⚡ **Realtime** | Live inbound session rules—phone lines she answers and holds open. |
| 🔗 **Webhooks** | HTTP triggers so outside services can poke her. |
| 👁 **Watchers** | One tool on a loop, no AI: a chat is told the moment its answer changes. Hers (her `watcher_start` tool) and yours. See [Watchers](WATCHERS.md). |

Heartbeat and Scheduled are the time-driven views this doc covers. Each item can be toggled, edited, exported, run manually (▶), stopped mid-run (⏹ appears on a running card; toggling off stops it too), or deleted, and a timeline strip shows what ran and what's coming up, with chance percentages. Daemons, Realtime, and Webhooks fire on incoming events rather than the clock—see [Daemons & Webhooks](DAEMONS-WEBHOOKS.md).

### Idle Heartbeats

An Idle Heartbeat (Triggers › Heartbeat › **+ Idle**) is a heartbeat that waits for your quiet: once you have said nothing to her, anywhere, for its **Time To Activate** (default 60 min), she gets its message. Her own replies and her scheduled tasks never count as you, so she can't keep herself awake.

- **Looks every** N minutes is how often it checks the quiet (5 is plenty).
- **Back off** (on by default): she beats at 1x, 2x and 4x the quiet (60, 120, 240 min), then rests until you speak. A quiet already past a rung when she first looks (overnight, outside active hours) counts as that rung: one beat, not three in a row. Off: she beats on every look while you stay quiet.
- **Chance** is rolled on each look, so a miss is just a later beat.
- **Active hours** still apply: an idle beat at 3 AM waits for the window.
- Put `{quiet}` in the message and it becomes how long it's been ("It's been quiet for {quiet}." becomes "It's been quiet for 2 h 10 min.").
- A laptop asleep counts as quiet: open it after a night away and she may greet you.
- They have their own column and their own 4 slots.

Separate from idle heartbeats: when you write after a chat has been quiet at least **`IDLE_NOTICE_MINUTES`** (Settings › Behavior, "Idle awareness", default 60; 0 = never), she's told how long it was ("Quiet here: 2 h 10 min since the last message in this chat.") in the per-turn note beside the time — see [GHOST_MESSAGES.md](GHOST_MESSAGES.md).

### A task an API key made

A task that an API key created or edited (through the API, or because you let a key talk to her and she scheduled something in that turn) shows a 🔑 chip with the key's name. Such a task runs with **that key's permissions**, whatever its toolset says: with "Talk to her" alone she can read, talk and remember in it, and nothing else; a Device task runs only while the key holds "Devices and this machine"; if the key is revoked the task only reads. Open the task and **save it here** to make it yours: it then runs as any task of yours does. Flipping its on/off switch alone does not.

## Tips

- Start with infrequent schedules while testing to avoid spam
- Use the ▶ Run now button to test without waiting for the schedule
- ⏹ stops a run that's already going. It lands at the next safe point — between the model's rounds — so a task waiting on a slow LLM call finishes that one call before it stops. Anything queued behind the run is dropped, and the task stays enabled for its next schedule.
- Background tasks (blank Chat Name) are great for things you don't need to see
- Combine with Home Assistant tools for smart home automation
- Low chance % + frequent schedule = occasional surprises
- Max runs 1 + Delete after run = a clean fire-and-forget reminder

## Reference for AI

Continuity runs scheduled autonomous tasks. UI: **Triggers** nav group with six views — Heartbeat, Scheduled, Daemons, Realtime, Webhooks, Watchers (WATCHERS.md).

A TASK AN API KEY MADE OR EDITED (also one YOU scheduled in a turn a key started) keeps that key (`by_key` in the task as served: name, gone, may): every run of it has only the tools the key's permissions cover, and the turn's API-key line says so; a Device task needs the key's "Devices and this machine"; a revoked key's task only reads. The person makes it theirs by saving it from Triggers. If such a task cannot do its job, say which permission the key lacks.

TASK CREATION (UI):
- Triggers > Scheduled > "+ Task" (heartbeats: Triggers > Heartbeat > "+ Heartbeat"; idle heartbeats: "+ Idle")
- Idle Heartbeat = a heartbeat with `idle_minutes` > 0: fires once the person has been quiet that long app-wide (core/idle.py, person=True); `idle_backoff` (default on) = 1x/2x/4x then rest until they speak (a long quiet at the first look jumps to its rung: one beat); `{quiet}` in the message = the quiet in words
- IDLE_NOTICE_MINUTES (Settings > Behavior, default 60, 0 = never): a message after that much quiet in a chat tells her "Quiet here: X since the last message in this chat." in the ghost message — not a heartbeat, no turn of her own
- Set schedule (cron or simple time picker), initial message, prompt, toolset; picking a Persona auto-fills prompt/voice/toolset/model/scopes

SELF-SCHEDULING (tool):
- schedule_task(description, time): '5pm'/'17:00'/'1700' = ONCE, at the next such time (today, else tomorrow), then the task deletes itself. No dates: "next Tuesday at 5" cannot be a one-shot (a weekday needs cron, and cron repeats). A 5-field cron = recurring, at least 5 minutes apart. Errors: "Could not parse time…", "…too frequent for a recurring task", "Invalid cron expression".
- schedule_task in a PRIVATE chat is refused (its words would be stored unencrypted and shown on the Schedule page): tell the user to add it in Schedule, or ask again from an ordinary chat
- It fires in a blank background chat, NOT this one (no memory of this conversation: put everything needed in description), spoken on the server's speakers, with the date and time given. Made in a private chat = a private task (local models only).
- Max 10 of yours ("Maximum AI-scheduled tasks reached (10)"). You have no tool to list, edit or delete them: the user does that in Triggers > Scheduled, "Sapphire scheduled" column.

KEY FIELDS:
- type: task | heartbeat | daemon | webhook | watch (a watcher: never run as a task, see WATCHERS.md). Realtime rules are daemon tasks whose event source is realtime — they gate live sessions instead of firing; see DAEMONS-WEBHOOKS.md
- schedule: cron (minute hour day month weekday) — time-based types
- chance: 1-100 probability to actually run
- active_hours_start/end: hour integers; cron matches outside the window are skipped; overnight wrap supported (e.g. 20→4)
- chat_target: blank = ephemeral background, named = persistent chat history (never switches the UI); '__locked__' = display mask for a private chat sealed in the locked vault (saving keeps the real target)
- persona: persona name; resolved at run time to fill prompt/voice/toolset/model/scopes
- initial_message: what the AI receives when the task fires; sent and saved as `[Task "<name>" (<type>); not typed by the user]` / the message / `[End of task message]` (the type is left out for a plain task). An event's text follows after the closing line, unlabeled. Built in `ContinuityExecutor._message`
- inject_datetime: true = the date and time ride the per-turn ghost note in front of the task's message (never the system prompt, so a cached prompt stays cached); the old value 'date' means the same as true
- tts_enabled: server speakers; browser_tts: an open browser tab instead; voice / pitch / speed: overrides (0.5-2.0, null = current default)
- privacy_required: local providers only; auto-set when the pinned prompt requires privacy
- the clock: core/clock.py is the one rule (scheduler, Active Hours, the ghost Time line, a task's "Current time", schedule_task, the compact, the calendar): USER_TIMEZONE when chosen; the default "UTC" = not chosen = this computer's own clock; `Etc/UTC` = UTC chosen
- chat_target on a chat PINNED to a provider ticked private (is_local): the task runs on the chat's provider+model, whatever the task or its persona names, unless the task's own provider is private too (the task reads the chat's whole history). A chat on Auto whose every provider in Auto's reach is private (on, and not left out of Auto): a task naming a cloud provider runs on Auto. A chat on Auto with a cloud provider in reach, or pinned to a cloud provider: the task's own brain, as before
- context_limit: whole-request token budget (system + tools + history + reply), 0 = CONTEXT_LIMIT; max_parallel_tools / max_tool_rounds: per-task execution limits, 0 = app default
- max_runs: auto-disable after N runs (0 = unlimited); delete_after_run: delete the task once its runs finish
- *_scope keys (memory_scope, people_scope, plugin scopes): per-task mind scopes, default 'none'

MANUAL TRIGGER:
- ▶ Run now on any task in the Heartbeat/Scheduled views

CANCEL A RUN:
- ⏹ on a running card → POST /api/continuity/tasks/{id}/cancel; toggling the task off cancels implicitly, as does deleting it
- Lands at the next cancel point (each round, and between an LLM reply and its tool batch) — a blocking LLM call in flight completes its round first; queued fires behind the run are dropped; the task stays enabled

TROUBLESHOOTING:
- Task not running: check enabled toggle, cron syntax, active-hours window
- Skipped (chance): random roll failed, will try next scheduled time
- Task went quiet after N runs: max_runs reached — it auto-disabled (editor shows runs done)
