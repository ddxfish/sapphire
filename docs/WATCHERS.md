# Watchers

A watcher runs one of Sapphire's tools on a loop, with no AI involved, and tells a chat the moment the answer changes. "Tell me when the render finishes", "say something when the bedroom lamp turns off", "let me know when the build log says FAILED": she no longer has to keep calling the tool, and neither do you.

There are two ways one comes to exist:

- **Sapphire starts one herself** with her `watcher_start` tool, in the middle of a conversation. Hers end by themselves, after an hour at most.
- **You make one** under **Triggers > Watchers**. Yours stand until you switch them off.

Both show on the same page.

## How it works

1. Every so many seconds the watcher runs its tool with its arguments. No model is called, so a look costs nothing but the tool's own work.
2. It compares the answer with the last one.
3. When the answer changed, the watcher's chat gets one message saying what changed, with the answer now and the answer before. Sapphire answers it like any other message in that chat.

**A watcher belongs to a chat, and the chat is its brain.** There is no prompt, toolset or model to pick. The tool must be one that chat has, the look uses that chat's memory scopes, and the report is answered by that chat's persona on that chat's model.

## Making one

**Triggers > Watchers > + Watcher**

| Field | What it means |
|-------|---------------|
| **Tool to run** | A tool the chat has that **reads**: a status, a list, a page, a search. Shell commands (`run_command`, `ssh_run_command`) can be watched too. Tools that act each time they run (send, switch, save, pay) cannot, nor can the ones that change her or start other work. |
| **Its arguments** | A JSON object, exactly what Sapphire would pass. `{"command": "tail -n 5 build.log"}` for `run_command`, `{"device": "bedroom-lamp"}` for `device_status`. The line under the box says what the picked tool takes. A watcher is refused when an argument the tool needs is missing or one is given that it does not have: many tools answer anyway without it (`device_status` with no device lists every device), and a watcher on that answer would wait for nothing. |
| **Only the lines with** | Optional. A word; only the lines of the answer that have it are looked at. `battery` on a device's readout watches the battery line and ignores the volume, the storage and the rest. |
| **Tell the chat when** | *it changes*: any difference from the last look. *it contains*: your text appears in the answer. *it no longer contains*: your text leaves the answer. *it reads above* / *it reads below*: the number in the answer crosses yours (with **Only the lines with**, the number right after that word: `battery: 82%` reads 82). |
| **Look every** | Seconds between looks. 10 at the least. |
| **Chat it reports to** | An ordinary chat. Not a private chat, not a chat room. |
| **Note for Sapphire** | Given to her with every report: what you want done with it. |
| **Say her answer on the speakers** | Off: her answer is text in the chat. On: it is also spoken. |

**▶** on a watcher's card looks once, now. The line under the card says how its looks are going: `watching`, `failing (2 in a row): ...`, `paused: its chat is private or sealed now`, `stuck: one look has been running for 6 min`.

A plugin's own tool that writes can say it may be watched: `"watchable": True` beside `"writes": True` in its tool definition.

### Picking a good thing to watch

*it changes* compares the whole answer. A command whose output moves by itself (a clock, an uptime, a progress counter) will report at every look. Either pick a call that holds still until the thing happens, or use *it contains* / *it no longer contains*, which only care about one piece of text.

| You want | Tool | Arguments | When |
|----------|------|-----------|------|
| A render or encode to finish | `run_command` | `{"command": "pgrep -x ffmpeg || echo finished"}` | it contains `finished` |
| A word in a log | `run_command` | `{"command": "tail -n 5 build.log"}` | it contains `FAILED` |
| A lamp, a lock, a sensor | `device_status` | `{"device": "bedroom-lamp"}` | it changes |
| A battery getting low | `device_status` | `{"device": "rover"}` | only the lines with `battery`, it reads below `20` |
| Mail from someone, or about something | `search_emails` | `{"sender": "ann"}` or `{"content": "invoice"}` | it changes |
| A page to change | `get_website` | `{"url": "https://example.com/status"}` | it changes |

The time of day at the front of every device answer is ignored when answers are compared.

A watcher sees the tool's answer and nothing behind it. An inbox list shows subjects, so a word in a mail's body never appears there: watch a search for it instead.

## Asking Sapphire

Just ask: *"watch the encode and tell me when it's done"*. She calls `watcher_start`, which looks once at once (so a wrong argument is an answer now, not a watcher failing in the dark) and tells her what the tool says right now. From then on she is free; she gets a turn in that chat when it changes.

Hers watch for 15 minutes unless she asks for longer (60 at most), report once unless she asks for more (10 at most), and she can have 5 running. `watcher_list` shows her what is running and `watcher_stop` ends one early.

The `watcher_start`, `watcher_list` and `watcher_stop` tools are in the **agents** group on the Toolsets page. A chat on the `all` toolset has them; add them to any other toolset you want her to have them in.

## What a watcher will not do

- **Act.** A watcher only looks. It runs its tool hundreds of times with nobody there, so `send_email`, `device_action`, `save_memory` and the like are refused. A shell command is allowed because what it does is the command you wrote: write one that only reads.
- **A failed look is never a change.** A tool error, a device off the network, a tool the chat no longer has: nothing is reported as "changed". After three failures in a row she is told once that the check itself is failing.
- **Private chats.** A watcher cannot be made for a private chat, and one whose chat becomes private stops looking until the chat is ordinary again. What a watcher looks at is kept in the task file, which is not encrypted.
- **Floods.** One watcher reports at most once a minute, however fast it looks. A change inside that minute is reported at the first look after it. One that reports 12 times within an hour switches itself off and says so: its answer moves by itself.
- **Keep answers on disk.** Only a fingerprint of the last answer is saved, so a change that happened while Sapphire was off is still noticed at the first look after she starts.

## Limits

| | |
|---|---|
| Watchers on an install | 20 |
| Hers at once | 5 |
| Shortest pace | 10 seconds |
| Hers: longest life | 60 minutes |
| Looks running at the same moment | 4 |

## Troubleshooting

**"'x' is not among the tools of its chat any more"**: the watcher's chat lost the tool (its toolset changed, a plugin was switched off). Put the tool back in that chat's toolset, or point the watcher at another chat.

**It reports at every look**: the answer moves by itself. Use *it contains* or *it no longer contains*.

**It never reports**: press ▶ and read the line under the card. For *it changes*, the first look only sets what later looks are compared with.

**Sapphire says she has no `watcher_start` tool**: her chat's toolset does not list it (see above), or the turn was started by an API key without the "Shape her" permission.

---

## Reference for AI

WATCHERS (core/continuity/watchers.py; a task of type `watch`; her door: functions/watch_tool.py):
- watcher_start(tool, params, when, text, only, every, minutes, reports, note, aloud): runs `tool` with `params` (a JSON object, as a string) on a loop with no model. You get ONE turn in the chat you called it from when the answer changes, headed `[Watcher — changed; not typed by the user]`, with "Now it answers:" and, for `changes`, "Before:".
- params: the watched tool's OWN arguments, an object: params={"device": "rover"}. Refused when one it needs is missing or one is given that it does not have ("'device_status' needs device ... It takes: device (needed).").
- when: `changes` (default; any difference, so pick a call whose answer holds still) | `contains` (`text` appears) | `gone` (`text` leaves) | `above` / `below` (the number in the answer crosses `text`). Text match ignores case.
- only: a word. Only the answer's lines that have it are looked at, for every `when`. With above / below the number read is the first one after that word ("battery: 82% (7.9 V)" reads 82); with no `only`, the first number in the answer. The answer to watcher_start says "The part it looks at:" and "It reads 82 now.": check them.
- It sees the tool's answer and nothing behind it. get_inbox lists subjects, never a body: for a word in a mail, watch search_emails(content=...) with `changes`.
- every: seconds, 10 to 3600, default 30. minutes: 1 to 60, default 15. reports: 1 to 10, default 1. note: given back with each report. aloud: speak your answer to a report.
- It looks ONCE as you call it and answers "Right now it answers: ...". An argument error or a failing tool is told then, and nothing is made. A contains/gone condition already met is answered, not watched.
- After calling watcher_start there is nothing to do: do not poll. End of life is said: the last report says "This watcher has ended"; one that ran out of time with no change says so in a turn.
- watcher_list(): your running watchers with ids. watcher_stop(id="<id>"): end one (the first 8 characters are enough).
- Refused: a private chat ("Nothing is being watched: this chat is private..."), a tool not in this chat's tools, a tool that WRITES (send_email, device_action, save_memory...: "it does something each time it runs") except run_command and ssh_run_command, tools of the meta_danger and agents groups, a sixth watcher, a chat room.
- Watching a shell command: write one that only reads. It runs at every look.
- A failed look is not a change; after 3 in a row you get one turn "its check is failing".
- At most one report a minute per watcher; 12 reports within an hour switch it off (its last report says so).
- The person's own are made at Triggers > Watchers (fields: tool, arguments, when, every, chat, note, speak) and stand until switched off. Task fields: type `watch`, chat_target, initial_message (the note), trigger_config {tool, params, when, text, only, every, speak, reports, until}.
- Kept on disk: a hash of the last answer (watch_state), never the answer.
