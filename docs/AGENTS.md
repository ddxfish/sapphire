# Agents

Sapphire can spawn background agents that work while you keep talking. An agent runs its own
mission with its own tools, **asks her a question when it hits a fork**, and **reports back into
the chat by itself** when it is done — with or without a browser open.

## What an agent is

Both plugins that bring agents are **off by default**: turn on **Agents** (the `llm` kind) or **Claude Code** in Settings → Plugins, and give the chat's toolset the four agent tools (see below). No shipped toolset carries them.

A *kind* is a sort of agent a plugin teaches her — today two ship:

| kind | plugin | what it is | cloud? | follow-up turns? |
|---|---|---|---|---|
| `llm` | Agents | an isolated LLM + tool loop in the background | no (local-capable) | no |
| `claude_code` | Claude Code | a Claude Code coding session on the Claude Agent SDK | yes | yes — `say` continues it |

An *agent* is one running (or resting) instance of a kind, bound to the chat it was spawned from.
It has a name (Alpha, Spark, Forge…), a status, a transcript, and — when it asked something — a
pending question.

## Spawning one

Just ask Sapphire:

- "Spawn an agent to research quantum computing"
- "Have Claude Code fix the viewer test" (a `claude_code` agent in core mode)
- "Build me a plugin that…" (a `claude_code` agent in plugin mode)

Behind the scenes she has **four tools** — the same grammar as devices: list, look, start, do.

| tool | what it does |
|---|---|
| `agent_list()` | her agents in this chat (running / waiting / resting), the kinds she can spawn, what waits in the chat's inbox |
| `agent_peek(agent, what?)` | look in on one: status and progress, its pending question verbatim, the latest transcript lines, the last report (`what='report'` for all of it) |
| `agent_spawn(kind, mission, options?)` | start one. `agent_spawn(kind)` alone shows that kind's options |
| `agent_action(agent, action, value?)` | `answer` its pending question · `say` a follow-up turn · `stop` it |

Common spawn options: `name` (a workspace or session *directory* name — not what the agent is
called), `model`, `context` (extra material appended to the mission). Each kind adds its own —
`llm`: `toolset`, `prompt`, `memory`; `claude_code`: `mode` (project / plugin / core), `capabilities`, `effort`.

**What an `llm` agent carries** (`toolset`): one word or several — `'web, files'`. Each word is a
**tool category** (`web`, `memory`, `knowledge`, `people`, `goals`, `files`, `system`, `devices`,
`comms`, `media`, `meta_danger`, `agents`), a saved toolset from Persona → Toolsets, or a plugin
by name (`mindpalace`; a few stand alone on purpose — `bitcoin`, `wordpress` — and come only when
named). `agent_spawn('llm')` with no mission lists the words with what is installed in each. Tools
whose data scope the agent does not have are shed automatically — the lean `agent` no longer carries
memory, knowledge or goal tools that could only answer "scope disabled". `meta_danger` is the label on
the tools that change *her* (prompt, voice, model, toolset, scene); the name is the warning.

**Who an `llm` agent is** (`prompt`): `agent` is the lean worker — no data scopes at all. A persona
*name* is that persona in full, every scope it has. **`self`** is this chat's persona as *herself*:
her identity, her **memory** (the spawning chat's own memory scope — nothing she passes can name
another), and nothing else — goals, knowledge, people and every channel scope (email, bitcoin,
calendar, chat apps) stay closed to a background worker. `memory` says how much of it: `read-only`
(the default — `search_memory`, `read_self` and friends) · `full` (save / update / delete too) ·
`false` (identity alone). `memory` is refused on any other prompt: `agent` has none by design and a
persona name already brings its own.

## How she hears from them: the inbox

Reports and questions land in the chat through the **inbox** — a per-chat queue in front of the
turn engine. If she is mid-message, the item waits until she has finished *writing* (every tool
round included) and then runs as its own turn — in the chat it was queued on, even if you switched
chats meanwhile. Her voice is not waited for: with streaming TTS on, the next turn cuts in as it
starts speaking. When nothing is waiting, she finishes talking. Each machine return gets her own reply (only your typed turns fold). The report's row
stays in history even if you stop her reply. A question answered before its turn came up (from the
pill, say) is withdrawn from the line. A machine's item waits through a busy chat, a locked database and even a locked vault (held until the unlock); it is dropped only when the chat is gone, when it was queued while the chat was private and the chat went public (privacy rolls downhill), or on a restart. No browser needs to be open; the
queue's cap applies to machine items only — a typed or spoken turn is never refused.

What you see in the chat:

```
[Agent Spark (claude_code) — asks; not typed by the user]
Fix: Delete the obsolete test, or rewrite it against the new route?
  (a) delete — drop it
  (b) rewrite — redo it against /api/agents
Answer with agent_action('Spark', 'answer', '<a letter, a label, or your words>', question='3f9a1c2e') — or leave it while you ask the user; it waits.
```

She answers with `agent_action('Spark', 'answer', 'b', question='3f9a1c2e')` — or asks you first and
relays your word. A fork question waits ten minutes; unanswered, the agent takes the safe default and
goes on. The `question` id is what keeps a late answer off the agent's *next* question: an answer to
a fork that already timed out is refused as expired.

```
[Agent Spark (claude_code) — reports (6m02s in); not typed by the user]
Rewrote the test against /api/agents/… 3 passed.
(session 7f3a1c90)
```

> The chat's **toolset must include the four agent tools** for her to answer and steer. Toolsets
> that had the old agent tools were migrated automatically; add `agent_list`, `agent_peek`,
> `agent_spawn`, `agent_action` to any other toolset you want to run agents from.

## The Agents page and the pill bar

**Apps → Agents** is the page behind the pills: the chats that have agents down the side; for
the chosen chat, a card per agent — status colour, a progress line (`running 4m · 12 tool
calls · last: Edit core/x.py`), the pending question as lettered buttons (or your own words),
a Say box while it is idle, Stop, and the transcript; below, the agents that finished earlier
(a resting one wakes from its Say box); and a form to spawn a new agent of any loaded kind,
with that kind's own options.

Above the chat input, the **pill bar** shows the chat's agents: yellow running, **purple
pulsing waiting** — click it and answer right there — teal idle, green done (amber if the run
degraded), red failed. A finished pill lingers eight seconds. An **inbox chip** `⧗ N queued`
appears when turns are waiting for her to finish (yours, an agent's, a satellite's); click it to
see them, × takes one back out.

## Typing while she talks

Send while she is mid-message and the turn **waits its turn** — the bubble pulses until it
runs, with a × to take it back. It runs the moment her words end, not her voice. Several messages typed while she talks **fold into one turn**:
one user message (your thoughts separated by blank lines), one reply, one set of tokens — they
were continuations of one thought. Only *your* typed turns fold with each other: an agent's
report, a satellite's question, a Discord message, a MIDI take each get her own reply.

## Statuses

`running` → `waiting` (a question is out) → `idle` (a conversational agent between turns) →
`resting` (idle past its timeout; it keeps its session id and `say` wakes it) → `done` / `failed`
/ `stopped` / `lost` (it was live when Sapphire restarted and could not be resumed).

A Sapphire **restart** (even a graceful one) puts a conversational agent with a session to
`resting`, and `say` resumes it with the same workspace. A `failed` or `stopped` agent that still
has a session can be woken the same way; one without a session cannot — and not while it is still
winding down: `stop` then `say` in the same breath answers "still winding down", never a second
process on the same session. An agent that fails without reporting (its setup, a missing SDK, a session
that dies on a later turn) still tells the chat `[Spark failed: …]`; one that finishes with no answer at all (a tool loop that
ran out, an empty reply) says `[Spark finished without an answer: …]`. Names are never reused while
an agent of that name is live or resting.

## Claude Code

`claude_code` agents are Claude Code sessions. Three modes:

| mode | where it works | gets |
|---|---|---|
| `project` | `<Workspace Directory>/<name>` | a CLAUDE.md from the Base + Project instructions |
| `plugin` | `user/plugins/<name>` | the plugin-author docs injected, a structural validation pass after each turn, `activate_plugin(name)` when it passes |
| `core` | Sapphire's own root | the root's own CLAUDE.md plus the Core instructions |

**Permissions are never routed to Sapphire** — she is not asked per command. Sessions run in the
CLI's `auto` permission mode: a classifier approves or denies each tool call, and what it does not
approve is denied with a reason. Only `AskUserQuestion` forks reach her. (Settings → Plugins →
Claude Code lets you switch to bypass.) On a local model the classifier is that same local model
judging its own commands, and a verdict it cannot give is a refusal: if a local session keeps
reporting calls as not allowed, use bypass. Should the CLI start in manual because it has no `auto`
for a model, the report says so and names the bypass switch.

A session stays alive between turns: `agent_action('Spark', 'say', '…')` sends the next one.

**Speaking into a running session.** `say` also works while a `claude_code` session is still
working: a refinement from you, or a question. Claude Code queues the message and hands it to the
model at its next step, without stopping the work, and she waits up to 30 seconds for its words:

| What she gets back | Meaning |
|---|---|
| `Spark replies (it is still working): …` | it answered in time; the work goes on |
| `Spark has your message and has not answered in words yet…` | it was handed over; the answer will be in its next report |
| `Spark is in the middle of a step: your message is queued…` | one model call can outlast the wait on a slow local model; it sees the message at its next step |

Nothing is lost in any case. A message that arrives during the turn's last step starts a turn of its
own, reported like any other (so its reply can show twice: as her tool result and as that report). A
session with a question card out takes the answer first. From the Agents page the Say box sends
without waiting.
Idle past the timeout it rests; the next `say` wakes it with `--resume` — history intact, same
workspace. Stop in the first seconds (before the CLI has connected) stops it before the mission
runs. On Windows the session runs on its own Proactor event loop (the app's Selector policy
cannot spawn the CLI), and the CLI starts with no console window of its own. A resume the CLI
can no longer find (its files were cleaned, the folder moved) becomes a fresh session in the same
workspace, and the transcript says it remembers nothing. A stop the CLI does not answer within 20
seconds ends the session anyway.

**Connection.** Settings → Plugins → Claude Code → *Connection* picks what a session runs on:

| Connection | Runs on | Loads |
|---|---|---|
| **Claude sign-in** (default) | your Pro / Max subscription | Claude Code's own login and nothing else of your Claude Code settings |
| **My Claude Code setup** | a local model server (Magnitude, LM Studio, Ollama, llama.cpp) or a gateway | Claude Code the way you set it up on this computer: your user-level Claude Code settings, and the endpoint variables of Sapphire's environment |

If your model server connected Claude Code for you (Magnitude's *connect Claude Code* writes its
endpoint, token and model into your Claude Code settings), picking *My Claude Code setup* is all
there is to do. On a computer where Claude Code was never set up, fill in **Local endpoint** (the
server's Anthropic-style address, for example `http://127.0.0.1:1234`, no `/v1`) and **Model** (the
name the server gives it): Sapphire points the session there, with every background model Claude
Code calls aimed at that same model. No sign-in is needed for that. The budget cap is not applied on
this connection (no dollars are spent, and the CLI's figure is a list-price estimate). Every report
names what it ran on: `(your own Claude Code setup, model qwen4 · session …)`. She is told too:
`agent_list`, the kind's screen and the spawn reply say which connection a session would run on.

Anthropic does not support models other than Claude behind Claude Code. It works as far as your
server speaks the Messages protocol; a local model is a weaker coder than Claude, asks in plain
words more than with a question card, and web search does not exist there. The kind stays *cloud*
on either connection (a private chat refuses it): Sapphire cannot prove where an endpoint is. A
session that rested on one connection starts fresh on the other, in the same workspace.

**Sign-in and billing.** On the *Claude sign-in* connection, sessions run on *your Claude Code sign-in* (Pro / Max): any
`ANTHROPIC_API_KEY` in Sapphire's environment is blanked for the session, Sapphire's own provider
keys never enter the environment at all, and the CLI reports `apiKeySource: none`. Every report
says what it ran on: `(your Claude sign-in · session …)`, or — if a key *is* being billed (a key
helper in Claude Code's own settings) — `cost so far $… (<source>)`, with a note in the agent's
transcript either way. The dollar figure is the CLI's estimate at API list price; on the sign-in it
is not a bill, so it is not shown.

A computer that never installed Claude Code still has the CLI: the SDK ships it. With **no sign-in**
the run does nothing and bills nothing — the report says so and names the command: `claude auth login`
(or the bundled binary's path when `claude` is not on PATH), run once as the user Sapphire runs as,
choosing the Claude account with your subscription; a headless box can take `CLAUDE_CODE_OAUTH_TOKEN`
from `claude setup-token` in the service environment instead. `claude auth status` shows what is
signed in. Anthropic's Help Center (updated 2026-10-07) says subscribers may use the Agent SDK and
`claude -p` within their subscription limits; the Agent SDK docs forbid *third-party developers*
from offering claude.ai login *for their products* — Sapphire offers none: it runs Claude Code's own
sign-in on your own machine.

Core mode can see what you can see: it runs at the Sapphire root with your Claude Code login and
settings. Project and plugin modes load only the workspace's own CLAUDE.md, no user-level settings
or MCP servers.

**Environment.** The CLI gets an allowlist of Sapphire's environment (PATH, HOME, the locale, the
terminal, temp dirs, the variables that describe a Windows machine, its own `CLAUDE_*` knobs; on
*My Claude Code setup* also the endpoint variables such as `ANTHROPIC_BASE_URL`, never
`ANTHROPIC_API_KEY`); everything else — a SOCKS proxy's credentials, a
service unit's secrets, any provider key — is blanked before the session starts. Its workspace is
named after the agent (`forge-1a2b3c4d`), never after the mission's words. Its report is the
session's final message, cut at 12,000 characters (the row is permanent in her history); the
narration of the turn stays in the transcript (`agent_peek`). Sapphire's own Python environment is
kept off the session's PATH; in project and plugin mode the session is told where an interpreter
is, to build a virtual environment of its own from (on Windows `python` is otherwise the Microsoft
Store stub).

## Privacy

Every action that sends content — spawn, say, answer, waking a resting agent — re-checks privacy
at that moment: the current turn, the agent's chat **now**, and the chat it was spawned from. A
private turn refuses *cloud* kinds (`claude_code`); local kinds run with local providers and
network tools blocked. A kind that does not say whether it is cloud counts as cloud.

Agents are found only from the chat they belong to; another chat sees "no agent named X here".
`agent_list` may mention agents that finished recently in *other public* chats — name, kind and
status only, never from a private chat. Missions, questions and reports are stored under the
agent's chat (encrypted with it when vaulted, gone when it is deleted); the agents file on disk
holds metadata only.

## Settings

Settings → Plugins → **Agents**: Max Concurrent (1–5, running agents only; waiting and idle ones
don't count), Default Toolset for `llm` agents, Roster (friendly model names → provider/model).

Settings → Plugins → **Claude Code**: Connection (Claude sign-in / My Claude Code setup), Local
endpoint, Permissions (auto / bypass), Workspace Directory, Model,
Effort, Budget Cap, Idle timeout, Claude Code binary (empty = the SDK's bundled one), and the four
instruction textareas (Base, Project, Plugin, Core).

## Troubleshooting

- **She says the agent tools aren't in her toolset** — add the four `agent_*` tools to the chat's toolset.
- **A cloud kind is refused** — the chat (or the turn) is private. That is the design.
- **`claude_code` refuses with "The Claude Agent SDK is not installed yet"** — Settings → Plugins → Claude Code → **Install** on the card (the SDK bundles the CLI, ~250 MB; no restart). Enabling the plugin offers the same install.
- **A `claude_code` report says "no working sign-in" and you run Claude Code on a local model** — set Connection to *My Claude Code setup* (Settings → Plugins → Claude Code). The default connection is sealed off from your Claude Code settings on purpose.
- **A local session reports calls as not allowed** — the classifier of `auto` is the local model itself; switch Permissions to Bypass.
- **A local session ends with "Connection refused"** — the model server is not running, or Local endpoint points at the wrong port.
- **An agent shows `lost`** — Sapphire restarted while it was live and it had no session to resume. Spawn again.
- **"Agent limit reached"** — Max Concurrent counts running agents; stop one or raise the limit.

## Reference for AI

TOOLS (core, all chat-local):
- agent_list() — this chat's agents + kinds + inbox depth; recently finished elsewhere (public chats only)
- agent_peek(agent, what?) — status/progress, pending question verbatim, transcript tail, last report; what='report' | 'transcript'
- agent_spawn(kind, mission, options?) — start; agent_spawn(kind) = that kind's screen. options: name (directory, not the agent's name), model, context + the kind's own
- agent_action(agent, action?, value?, question?) — answer <letter|label|text> (question = the id in the question's 'Answer with' line; a late answer is refused as expired) · say <text> (idle/resting = a follow-up turn; a RUNNING claude_code session = a message into its turn, reply returned if it answers within 30 s, else queued and in its report) · stop; no action = what it takes now

KINDS: llm (local-capable; options toolset, prompt: 'agent' lean default | 'self' = her, with her memory (memory: read-only default | full | false) | a persona name, memory: self only) · claude_code (cloud, conversational; options mode project|plugin|core, capabilities, effort; runs on the user's Claude sign-in OR their own Claude Code setup = a local model: agent_list and the spawn reply say which; a local one is a weaker coder, give it smaller missions)

RULES:
- A question arrives in chat as `[Agent X (kind) — asks; not typed by the user]` with lettered options. Answer it; or leave it pending while you ask the user — it waits 10 min.
- Reports arrive as `[Agent X (kind) — done in …]` / `— reports (… in)`. You need not reply unless there is something to do.
- say on an idle or resting agent is a follow-up turn. On a running claude_code session it is a message into the turn (a refinement or a question; the work is not stopped): you get its reply, or word that it has the message, or that it is queued. A running llm agent says "still working"; an agent with a question out wants its answer first.
- Private turn → cloud kinds refused. Agents are only visible from their own chat.
- Director rules: say WHAT to do, not how. Claude Code already has the docs, logs and reference plugins. If an agent returns with errors, say the errors back to it (agent_action say) instead of troubleshooting by hand.

EVENTS (SSE): agent_spawned, agent_waiting, agent_event, agent_completed, agent_dismissed (ids and status only — never content).
