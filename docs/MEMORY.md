# Memory — the Mind Palace

Sapphire's long-term memory: one database of layered, connected chunks, a self-sheet she writes herself, and an optional librarian that tends it all. Everything lives in the **Mind** nav group: Self, Memories, Entities, Knowledge, Goals, Daily, Import and Settings.

<img width="50%" alt="sapphire-memories" src="https://github.com/user-attachments/assets/348f1628-5f0c-4ce3-948e-2e0c1385bc75" />

---

## What it is

The Mind Palace (the `mindpalace` plugin, on by default) keeps her memories in one database, `user/memory/mind.db` (the Library has its own beside it, `library.db`), organized into layers:

| Layer | What lives there | Guide |
|---|---|---|
| Self | Who she is: the self-sheet she writes and tends | below |
| Events | Things that happened. Her memories, and the default place a save lands | below |
| Entities | People, places, projects, things, each with a card | [PEOPLE.md](PEOPLE.md) |
| Knowledge | The Library: notes, files, books, pictures | [KNOWLEDGE.md](KNOWLEDGE.md) |
| Goals | What she's working toward, with subtasks and a journal | [GOALS.md](GOALS.md) |
| Daily | One summary per finished day, kept when a chat is compacted by day | below |

A graph of connections runs through all of it. A memory that names a person links to that person's card, a goal links to the people it involves, and a search can follow those links outward.

---

## Memories

During conversation she decides what's worth keeping and saves it with `save_memory`, then finds it again with `search_memory` (meaning and exact words together) or `get_recent_memories`. You don't have to manage any of it, but you can read, edit and curate everything in **Mind → Memories**.

- **Short by design.** A memory caps at 512 characters (she's told 450, on purpose, to stay under). A save that runs over isn't refused: it's trimmed at the last word and saved, and the reply shows her what was cut.
- **Timestamped automatically.** Every memory is recalled with its age (`3d ago`, then the calendar day). Her own date stamps at the head of a memory (not of a fact on an entity card) come off at save, edit and import (`strip_head_stamp`, on by default), so a written date always means the *event's* date.
- **Plans have a date.** `when=` on a save or update marks a memory as a plan for that day (an appointment, a deadline). Plans show on the Self page's **Upcoming** strip. `when='none'` clears it. For real events with a time, a place or a reminder, use the **Calendar** (see [Calendar](../core/plugins/calendar/README.md)): add `calendar_range` to the wake tools and her sheet carries the days ahead.
- **Labels** are optional and freeform, one per memory. A label filter matches the whole label exactly: a memory saved with the label `family, routines` is found by neither `family` nor `routines`, so give each memory a single label.

The Memories tab searches as you type and filters with the **🔒 Keyed**, **🏠 Private-model** and **🧹 Retired** pills; **🗑 Trash** is beside them (below). **The memory split is a switch, and it starts off** (Settings → Behavior, "Keep private-model memories from cloud models"): off, every model reads every memory; the marks below are recorded either way, so switching it on also covers what was written before. An install that already kept private-model memories when it updated to 2.18 keeps the switch on. With it on: a private-model memory was written by a model you marked private (or marked by you on its card): a cloud model is not shown it, only told how many matched, and cannot change or delete it. People, places and things follow the same rule fact by fact: a fact a private model adds to a card is private, the card and its other facts stay visible. A card a private model *made* (a person you first mention in a local chat) is private as a whole, like one you switched 🏠 private yourself. Nothing shares it by itself: release it with the 🏠 switch on its card and each fact goes back to its own mark (the private model's facts stay private, the card is visible). Until then a cloud model's fact about that name is kept as an ordinary memory, not on the card, and she is told why. In short: she uses private-model memories only in a chat that stays on private models. That is a chat set to one provider you marked private, or a chat on Auto when every provider Auto can use is marked private. A chat on Auto with a cloud provider in reach (switched on, and not left out of Auto) reads as a cloud model on every turn, the ones a local model answers too: the next turn can land on the cloud provider, and it is sent the whole chat. The rule guards her memory, not a chat's own words: what she says in a chat goes to whichever model that chat uses next, so a local chat you switch to a cloud model is read by that model. To keep a chat's words on a local model, keep the chat set to it (a private chat does that too, and refuses API keys). The same holds if you let her switch her own model (Settings, off by default) and the list you gave her has a cloud model on it. The rule follows where the words end up, not only the model that reads them: a turn started by an API key (a REST call, an MCP ask) reads as a cloud model even in a chat on a private model, because the answer goes to whoever holds the key; so does a task or an agent on a private model whose results are written into a chat set to a cloud provider, and a phone call's model is only told a private person's name when the call runs on a private model. In a chat room every line is heard by every seat, so if any seat is on a cloud model (or is another Sapphire, or a seat at the door), all seats read as cloud there. *Keep private-model memories from cloud models* turns that off: the switch is in Settings → Behavior and in Mind → Settings → ⚙ General (one setting, two places). While it is on, a private-model memory that has no vector yet is also not sent to an embedding provider off this machine or your network by the background backfill: it is found by keywords until you use a local or network embedder. **+ Add** writes one yourself, **Export / Import** moves a scope's memories as a file, and "meta" on any card shows how that memory was made. Merged and retired memories go to a recoverable archive, never deleted outright.

**This rule guards her memory, not a chat's transcript.** What she says in a chat is part of that chat, and whatever model the chat uses next reads it. If a local model says a private-model memory aloud and you then switch that chat to a cloud model, the cloud model reads her reply. To keep a whole conversation local, set the chat to one local provider (a chat set to one provider never falls back to another) or make it a private chat ([PRIVACY.md](PRIVACY.md)).

### Keyed (private) memories

A memory saved with a private key is visible only to tool calls that pass the same key. You always see the key on its card; the gate is for her tool calls, not for you. Keyed memories are also walled off from the librarian:

- **Never tended.** No pass reads them, so they're never merged, retired or promoted.
- **Ledger-safe.** The ledger records a keyed save only as `[keyed]`, with no text.
- **Not in wake pulls.** Wake-up previews pass no key, so keyed rows never surface there.

**One honest disclosure:** keyed text still goes to your embedding provider at save time. Embeddings power meaning-based search, so with a local embedder keyed text never leaves your machine, but with a remote one it's sent to that server. The key gates recall, not embedding. If fully local matters, use a local provider (Settings → Embedding).

---

## Daily: a summary of every day

When a chat is compacted by day (`/compact-daily`, by hand or from a nightly scheduled task, see [SLASH-COMMANDS.md](SLASH-COMMANDS.md#compact-daily)), each finished day becomes one summary in the chat. The chat only holds the last few days. The Daily layer keeps every one of them: the same summary is also saved to that chat's memory scope, so a day that has rolled off the chat is still found. No finished day older than those few days leaves the chat before it is here: after missed nights, the compact writes each older day straight into this layer first, and a summary not saved yet waits in the chat (as does everything older while the Mind Palace is switched on but not running). For an old chat, or one you want to keep whole, `/extract-daily` saves the same day summaries here and leaves the chat as it is ([SLASH-COMMANDS.md](SLASH-COMMANDS.md#extract-daily)).

- **She reads it, she doesn't write it.** A search shows matching days in their own block after her memories, marked as summaries. `layer='daily'` searches only the days, and `day=` asks by date: `2026-11-02`, `Nov 2`, `February 10th 2026`, `November`, `2026-11-02..2026-11-09`, `Monday` (the last one), `yesterday`, `3 days ago`, `last week`, `last month`. A date it can't read is an error, never a guess. A date written into the search itself ("what happened on February 10th 2026") brings that day's summary along, and asking for one date brings the day first, then the memories saved on it. Saving, editing and deleting there are refused for her. Nobody can edit a day: a wrong one can only be deleted whole.
- **Mind → Daily** shows one card per day: the date, the chat and persona, the day's text, how many messages it covered, the model that wrote it, the entities it is linked to and the dates its text names. The ✕ on an entity unlinks it from that day, the **+** links an entity that already has a card, and the ✕ on a date takes it off the card ("N hidden" puts them back); none of these changes the day's text. The 🏠 switch keeps a day for models marked private (Settings → LLM, "Local / private server"). ✕ deletes a whole day. A deleted day can't be brought back: it is not saved again (not by the nightly compact either, whichever way the day first got here) and an import skips it. The one way to have it written again is `/extract-daily`, while its turns are still in the chat. The same goes for *Clear ONE tab: Daily*, wiping a scope and deleting one: a deleted scope stays empty until a chat writes a new day, whatever summaries the chats set to it still hold.
- **Making a chat private, or deleting it, does not remove days already kept.** Making it private takes the chat's name off them; a deleted chat's name stays on its days. The text stays either way, like any memory saved from that chat. Delete them in Mind → Daily if they should go.
- **Where the text goes.** Day text is sent to your embedding provider like any memory; a remote one means it leaves the machine.
- **What is never recorded:** private chats, chat rooms, game chats, and chats whose memory scope is none or global. `/compact` (whole or chunked) does not feed it, only the by-day compact.
- **Two chats on one scope** each keep their own day, named by chat. A day is kept once: a chat that moves to another persona does not copy its earlier days into the new one's memory.
- **Shared by scope.** A day retells that day's whole conversation, and every chat on the same memory scope (and any model reading it) can find it. Most chats share `default`. Give a chat its own scope, or scope none, if its days should stay apart.
- **Entities.** A day links to the entities it names (people, places, things: anything with a card), once per entity per day, at the moment it is recorded. The name has to appear as it is written on the card, capitals included: a card called Will is not linked by the word "will". A person's first name links too, when only one person card has that first name ("Tomas" for the card "Tomas Reyes"); with two Miras, "Mira" alone links to neither. A card named like a month (May) is not linked by a date ("May 9", "in May"). A card made later is not linked to earlier days by itself: use the **+** on the day's card. A search that follows connections can go from a matching day to those entities; a day never counts as a memory of them, so it can't crowd their real memories out. An entity's card lists the days that retell it. Your own card is the exception: a day calls you "you", not by name, so days do not link to it.
- **What a day is written from.** The words said that day. What a tool handed back (a sheet she read, a search result) is not shown to the summary, only that the tool ran.
- **Renames and export.** A day keeps the name of the chat it was recorded in, even after that chat is renamed or deleted. Export and import move whole days, and a day you deleted is not brought back by an import.
- **The librarian never tends this layer.** Days are not merged, dated, sorted or retired.
- **Switch:** Mind → Settings → ⚙ General → *Keep each day's summary* (on by default). Off stops new days; the ones already kept stay. Turning it back on records the days still sitting in your chats. The first time a day is kept, a notice says so and points here.
- **Which clock.** A day is cut in the time zone set in your profile, the same clock her scheduled tasks run on, with your day-start hour. So it does not matter which zone the computer or its container is set to. If no time zone was ever set (it still says UTC), days are cut on the computer's own clock, and since 2.18 her scheduled tasks run on that clock too (they used to run on UTC; a notice names the tasks whose time moved, once). To use UTC on a computer that is not on it, choose `Etc/UTC` in your profile.
- **How a day is written** is its own short text: Settings → Tools → Daily Compact → *Day summary instructions*. **Mind → Daily → Dry run** writes one day of a chat with the wording in its box and changes nothing, so the wording can be tuned without waiting for a night. It can only try a day that is not summarized yet (usually today so far): once a day has its summary, its turns are no longer in the chat.

Each time Sapphire starts, it also records any day summaries still sitting in your chats that it doesn't hold yet. That is the repair for a night when recording failed or the Mind Palace was off.

## The trash

Deleting a memory, a goal or a library document does not destroy it at once. Her `delete_memory`, `delete_goal` and `delete_document`, the ✕ on any memory card and the delete on a document, move it to the trash. From that moment she cannot see, search or recall it: it is out of her memory, not merely hidden.

**Memories → 🗑 Trash** shows what was deleted in the scope you are looking at, of every layer, with who deleted it and how many days it has left:

- **↩ restore** puts it back whole, under the same number, with its links. A goal comes back with its subtasks and notes; a document with its sections, its search index and its files.
- **✕ delete for good** removes it now. **Empty the trash** does that for everything in the scope.
- After **30 days** in the trash a memory is removed for good by itself.
- **The trash does not trust the clock.** If Sapphire was stopped for more than three days, her memory was restored from a backup, or the computer's clock jumped, nothing is removed for **seven days**: the page says "Held" and for how long, so you can take things back out first. While she runs, the trash is checked twice a day.
- Everything removed for good, by you or by its 30 days, is a line in the ledger: which numbers, by whom and why. Never the words.

She can skip the trash with `permanent=true` on `delete_memory` or `delete_document`; the default is the trash. A document's files stay in place while it waits and go when it does. She cannot delete a document that comes from a watched folder (the file is yours: remove it there or stop watching the folder); if you delete one on the Knowledge page, its file is not imported again while the document waits in the trash, and is once it has left. Deleting a whole scope, wiping it or clearing a layer (Mind → Settings) takes its trash with it. A day summary and a person are deleted as before, for good.

## One number, one thing

Every memory, goal, library document and ledger entry has a number, and since 2.17 they all come off one counter: no two of them share a number. Before that, documents and ledger entries were each numbered from 1 on their own, so a document, a ledger entry and a memory could all be "12", and a number meant for one could reach another.

On the first start after the update, existing documents and ledger entries are moved onto the counter, once. Memories keep the numbers they had. A document's old number still opens it: a note or an old chat that says `[doc 12]` finds the same document, and she is told its number now; an old ledger number opens its entry the same way. Memory numbers are no longer one after another (every save also writes a ledger entry), and the first new memory after the update takes a much higher number than the last one before it, because the ledger's entries were moved above everything that existed.

## Scopes

Each chat reads and writes one **memory scope**, picked in the chat sidebar's Mind section. A scope is a separate mind: its own memories, entities, library and goals. Create one with the **+** beside the dropdown. Set it to **none** to give a chat no memory at all.

- **Global overlay.** A chat on scope `work` also sees the shared `global` scope, read-only for her. Keep common facts in `global` and specialized ones in their own scope.
- **Contacts scope.** One more selector, **contacts** (the `people` scope), picks whose person cards the email and phone tools may see. See [PEOPLE.md](PEOPLE.md).

There is no separate goal or knowledge scope: everything rides the one memory scope.

A search that suddenly returns nothing is almost always a chat pointed at the wrong scope, not lost data.

---

## The Self page and waking up

The **self-sheet** is who she says she is: short sections she writes and tends herself, each one up to 2,000 characters. Old versions are archived, never lost.

- **`read_self` is how she wakes up.** `read_self()` with no arguments is the sheet, her custom boxes, what is coming up and what just happened, and the last few changes to her memory. `read_self(depth=1)` at the start of a chat orients her in one call: the sheet, recent ledger changes, active goals, recent and important memories, who the sheet touches, and her wake tools. On a model you marked private it also lists her ten newest private-model memories that no other block already showed: in the shared recent list they are crowded out by busier cloud chats. `depth=2` walks wider after a long gap.
- **`(important)` marks.** Append `(important)` to a sheet line and waking pulls the top memories behind that item. At a normal wake (`depth=1`) that is two memories per item; `self_important_per_item` (0–10, default 5, 0 turns it off) is the count at `depth=2`.
- **Wake tools** are tool calls you arm on the Self page: a tool, its arguments and a size cap. At wake (`depth` 1 or more), each one runs and its live result is appended. Use them for things like today's calendar, the weather or a device status.
- **The ledger** is the librarian's journal: every pass verdict, merge and sheet revision. Read it on the Self page, or she reads it with `read_ledger`.
- **Upcoming / Just happened** strips show the plans she dated herself (`when=`) and recurring dates (birthdays return every year). A date that was only guessed from a memory's words is not listed.

---

## The librarian (Beta)

The librarian is an LLM that tends the mind in passes: it links memories, merges duplicates, sorts and promotes them, and revises her sheet. **It's Beta and off by default.** Turn it on in **Mind → Settings → Librarian** (the Librarian (BETA) switch). While it's off, the Run buttons, the `run_librarian` tool, the nightly schedule and the sorting verbs all refuse.

### What each pass does

| Pass | What it does |
|---|---|
| **Dates** (retired in 2.18) | No longer a pass. It tried to decide from a memory's words whether it was a plan and for when, and that could not be made reliable. Built-in rules still stamp the dates a memory clearly names, so a search by date works. The **Dates** card under Maintenance keeps **Redate all (built-in rules)** and **✂ Strip date stamps** (previewed, ledgered, undone with ↶). Runs of the old pass can still be undone from the ledger. |
| **Link** | Wires connections: memory↔memory, memory↔entity. Junk is ruled connection-free rather than force-linked. |
| **Dedup** | Clusters near-duplicates and soft-merges them (originals go to the archive). The 🔍 dry run is free (no LLM) and shows the clusters first. ⭐ favorite anything that must never merge. |
| **Sort** | The judgment pass, and the expensive one: per-item verdicts to mark, split, promote (minting new entities) or retire. Splits and promotions deliberately refill the Dates and Link queues. |
| **Self** | *First tending* writes an empty sheet from her old self-layer notes and your user bio; *tend* compresses and replaces; *verify* reads the finished sheet back to her. |

During a pass she works with the librarian verbs (`atomize_memory`, `merge_memories`, `keep_separate`, `promote_memory`, `prune_memory`, `set_links`, `set_event_dates`, `mark_processed`).

**Run now** works one batch. **⚠ Run ALL** drains the queue: it shows a token estimate first, your confirm bypasses the daily pass cap, and you can stop it between batches.

### Nightly tending

Three switches, all off by default:

1. **Librarian (BETA)**: the master switch.
2. **Nightly tending schedule**, with its time (default 03:30). Both are in Mind → Settings → Librarian.
3. **Per-scope pass toggles** on the Self page's **Resident** strip, which also picks the prompt, provider and model that tend that scope at night.

### Charters: her night instructions

Every pass is assembled from the **standing note** + the stage's **charter** + the data.

- **Charters** are the instructions for each of six stages (Link, Dedup, Sort, and the three Self stages), editable per scope with 📜 Charter on each pass card. The data slots can't be lost, a live preview shows the assembled pass, and a **test run** tries the stage on a few items and reports to the ledger. An empty charter restores the default.
- **The standing note** is one global note added to every pass.
- **She can edit her own charters** while awake with `librarian_instructions`. It's absent during passes, so instructions change between rituals, never mid-ritual.

### The shakedown (after an import)

Imported memories arrive raw. One scope at a time:

1. **Dates**: one batch, skim the verdicts, then Run ALL.
2. **Link**: same rhythm.
3. **Dedup**: dry run first and *read the clusters*. Similar-sounding is not duplicate. Favorite the unmergeables, then run.
4. **Sort**: one batch, read the verdicts in the ledger; if they read sane, Run ALL. Expect a few new entities and a small Dates/Link refill.
5. **Self ×2**: the first run writes the sheet, the second revises it. Add your own sheet sections only *after* this, because any existing section skips first tending.

Afterwards, arm the nightly toggles and the queues stay empty on their own.

---

## Mind → Settings

Sub-tabs, saved separately:

- **Librarian**: the Beta switch, nightly schedule, pass cards, charters and caps: memories per pass (20), per message (10), passes per day (3), duplicate threshold (0.9), retire at most 25% of a pass and 30 a night per scope, rewrite on merge (off), drain batches per chat (3), fresh chat per session (on), context limit (131072 tokens).
- **General**: date stamps (`strip_head_stamp`), keeping private-model memories from cloud models (`private_model_filter`, starts off, also a switch in Settings → Behavior), keeping each day's summary (`daily_enabled`), the Import tab switch (`import_finished`).
- **Recall** (search budgets): connection budgets at depth 1 and 2 (2000 / 6000 tokens), person card size (1500 chars), library chunks per document in a mixed search (2), important memories per sheet item (5).
- **Maintenance**: human dedup for memories, knowledge and entities (merging an entity keeps the loser's name as a nickname); generate missing metadata, restore retired, reopen dedup verdicts, fold promotion clones; the **Danger zone** (wipe a scope, clear the ledger, wipe dates, clear one tab), each gated by typing the scope name.
- **Debug**: the tool console.

Importance (Alpha, hidden, off) is not in the UI yet.

---

## Coming from the old memory engine

Older installs ran the classic engine, "Memory (legacy)", and some kept running it until now. It left Sapphire in 2.17: the Mind Palace is her memory, and the import below brings the old data across.

- **An upgrade changes nothing until you ask.** If the classic engine was holding your data, Sapphire starts with no memory engine and a row in [Notifications](NOTIFICATIONS.md), "Her memories are waiting to be imported", with one button: **Import into Mind Palace**. Every Mind page shows the same button. Until you click it she has no memory at all: she cannot save anything new, cannot recall the old memories, and cannot look up people for email or calls. She is told this each turn, so she can say so. The old databases are on disk, untouched. An install whose classic engine held nothing moves to the Mind Palace by itself.
- **The button** turns Mind Palace on and starts the import. It is safe to click again. Turning Mind Palace on by hand in Settings → Plugins starts the import too when the palace is still empty. A palace that already holds something is left as it is: the reminder in Notifications and the Import tab offer the import.
- **What comes across:** memories, people, knowledge and goals, with their scopes and dates. Vectors made by the embedder you use now are kept; the rest are rebuilt in the background. People keep their "Allow email" and "Allow phone calls" marks. If Mind Palace already knows someone by that name, it keeps its own details for them. Knowledge entries also become Library documents a few seconds after the next start.
- **What stays where it is:** documents attached to chats (they were never the old engine's), and anything in a scope you deleted from the palace.
- **Toolsets:** a row in Notifications offers **Repair** when your toolsets still list the old engine's tools (`save_knowledge`, `search_knowledge`, `delete_knowledge`, `save_person`). Repair swaps them for the palace's tools in every toolset, your own included. The import does this by itself.
- **Import** from **Mind → Import**. It shows each classic store per scope and what's pending, then copies it all in the background with a progress row in [Notifications](NOTIFICATIONS.md). It's additive, safe to re-run, and opens the old databases read-only. Rows you delete from the palace afterwards are **tombstoned** and never come back. **Scrub** is the one button that writes to a classic database: it removes what you already removed, on your typed confirm. When you're done, the bar at the top hides the Import tab. The tab also names two things an import cannot settle for you: scopes whose goals or knowledge **no chat reads** (the old engine gave a chat one scope per store; the palace reads everything from the chat's memory scope, so point a chat's memory scope there), and **people whose details differ** between the old book and the palace (the palace keeps its own; change them on the person's card if the old book was right).
- **Wait for embeddings** after an import: the log says when the backfill finishes. Without an embedder, search drops to exact words and dedup can't see duplicates.
- **Prune before you import** (optional): `bash tools/memory-remove.sh PHRASE` (Windows: `python tools\memory_remove.py PHRASE`) walks every classic row that mentions the phrase and asks per row. `--count` only counts, `--yes` skips asking, `--scope NAME` stays in one scope, `--user-dir DIR` works on another data folder. Documents attached to chats are never touched.
- There is no way back in the app: the old engine's pages and routes are gone. The old databases stay where they are and the import never changes them.

---

## Quick troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| Search returns nothing | Chat sidebar → Mind scope | Point the chat at the scope that holds the memories |
| Search feels exact-words only / dedup finds nothing | Is an embedding provider set? | Set one up (Settings → Embedding), wait for the backfill |
| Run buttons refuse, nightly never runs | Librarian (BETA) switch | Turn it on, then the nightly schedule, then the per-scope toggles |
| Mind pages show only an Import button, or she says her memory is not connected | Old memories are waiting | Click **Import into Mind Palace** (see below) |
| Mind pages say her memory is run by another plugin | A memory plugin you installed is on | Turn it off in Settings → Plugins, then turn Mind Palace on: one engine at a time |
| Imported memories feel raw | Ledger empty? | Run the shakedown above |
| Self pass wrote nothing | Does the sheet already have sections? | Existing sections skip first tending |
| A merge ate something precious | Memories → 🧹 Retired | Merges are soft; restore it, then ⭐ it |
| A memory or a goal was deleted by mistake | Memories → 🗑 Trash | Restore it within 30 days; it comes back under the same number |

## See also

- [KNOWLEDGE.md](KNOWLEDGE.md): the Library · [PEOPLE.md](PEOPLE.md): entities and contacts · [GOALS.md](GOALS.md): goals
- [IMPORT-EXPORT.md](IMPORT-EXPORT.md): moving memory between installs
- [plugin-author/memory-layers.md](plugin-author/memory-layers.md): plugins adding their own layers

## Reference for AI

Memory = Mind Palace (plugin `mindpalace`, default). One DB user/memory/mind.db; layers self/events/entities/knowledge/goals/daily + connection graph. The legacy plugin `memory` left core in 2.17: no legacy tools, pages or routes; old data comes in through Mind → Import (import_v2). An install whose old data still waits has NO memory engine until the user clicks Import, and you are told so each turn.

SCOPES: one per chat, memory_scope (sidebar Mind section); 'global' overlay read-only for you (memories, goals, people; the library has NO overlay, own scope only); 'none' = no memory. Goals, library and entities ride the same scope (no goal/knowledge scope). Separate `people` scope ("contacts") = which person cards email/phone tools see.

TOOLS:
- save_memory(content, layer?, entity?, label?, private_key?, when?) — 512 cap (aim 450); over-cap = trimmed + receipt shows the cut ("Skip update_memory unless it's critical"); never write today's date in the text; when= marks a plan (Upcoming): YYYY-MM-DD, YYYY-MM-DDTHH:MM or words like 'tomorrow at 3pm' (clear it with update_memory(when='none'), not on a save); layer='knowledge' saves a library note with no 512 cap; layer default events; layer='entities' needs entity=, and entity= needs layer='entities' (alone it links nothing to the person: a known shortcoming); entity= resolves nicknames, a near-name saves + asks "did you mean".
- search_memory(query, layer?, label?, day?, depth?, document_id?, limit?, private_key?) — all layers; layer='knowledge' = the library (document_id=N searches one [doc N]); depth 1-2 follows connections; limit max 50. day = only memories from then (not the library): a date (2026-11-02, Nov 2), a range of two YYYY-MM-DD dates (A..B, A to B), a month or year (2026-11, November = the last one), a weekday (the most recent, never today), today, yesterday, N days ago, a week ago, this|last|past week, this|last month, this|last year, last N days. Anything else ("tomorrow", "since Monday", "3 weeks ago") is an error that lists the accepted forms: for a vague time, leave day out.
- get_recent_memories(count?, layer?, label?, day?, private_key?), update_memory (keeps id/age/history), delete_memory(memory_id, private_key?, permanent?): to the TRASH by default (the user can restore it for 30 days in Mind > Memories > Trash; you cannot see it meanwhile); permanent=true = gone at once, no way back. delete_goal trashes the goal with its subtasks and notes the same way; delete_document(document_id, private_key?, permanent?) a library document with its file (not one from a watched folder).
- NUMBERS: one counter for the whole palace. A memory, goal, self note and day summary show as [N]; a library document as [doc N]; a ledger entry as [N] in read_ledger; no two things share a number. update_memory / delete_memory take memories only: a goal's number is refused (update_goal / delete_goal); a document's or a ledger entry's is not found and you are told what it is. A document renumbered in 2.17 still opens by the number it had before; reading it by that number says its number now.
- DAILY layer (read-only for you): one retelling per finished day, written by /compact-daily or /extract-daily and kept in the chat's scope (never from private chats, rooms, games or scope none; setting daily_enabled, default on). The memory itself stays the source; a day is a retelling, written from what was said, tool results left out.
  · An all-layer search_memory keeps days out of the main results and adds "From your days" (at most 3, tagged [daily] + date + [whole day] or [excerpt]) only when a day holds every word of the query or matches by meaning. layer='daily' = days only, matched loosely.
  · get_recent_memories(layer='daily') = an index of recent days; with day='2026-11-16' = that day whole (several days: as many as fit, the rest as index lines). A line reads "[daily] Mon 2026-11-16": that date goes straight back into day=. Plain get_recent_memories never lists days; with day= one date and no layer it gives that day whole, then the memories saved on it (a span of days: a line pointing at the days). day takes a spoken date too: 'February 10th 2026', 'on Feb 10', 'the 10th of February 2026'. A date written in a search_memory query with no day= brings that day whole ("The day you named"; with layer='daily' the day is the answer). Two chats with the same date are two entries, each headed with its chat.
  · On a cloud model, days written by a private model are counted, not shown. save_memory / update_memory / delete_memory refuse the layer; the user deletes a day in Mind › Daily and it is not recorded again. A day is recorded once, in the scope and under the chat name it had then.
- list_entities(kind?, limit?) — read-only roster; with kind, the filled-in fields. Merge/delete are UI-only.
- read_self(section?, depth?, extra_tools?) — depth 0 (default) = sheet + custom boxes + Upcoming/Just happened + a short ledger tail; depth=1 at chat start = sheet + recent ledger + active goals + recent/important memories + who the sheet touches + wake tools' live results (on a private model also "Recent private memories": the 10 newest rows cloud models are not shown, none repeated from the blocks above); depth 2 = wider. update_self edits the sheet (archived). read_ledger.
- Goals: create_goal/list_goals/update_goal/delete_goal — see GOALS.md. Library: library, read_document, memory_save_image, memory_view_image, local_view_images — see KNOWLEDGE.md.
- librarian_instructions(stage, instructions) — your per-scope charter; '' restores default; stages link, dedup, sort, self_first, self_tend, self_verify (the dates pass is retired: a `dates` charter is kept but never used); not available during passes.
- run_librarian + pass verbs (atomize_memory, merge_memories, keep_separate, promote_memory, prune_memory, set_links, set_event_dates, mark_processed): ALL refuse while librarian_enabled is off (default off, Beta). import_v2 = classic → palace import.

SELF: each sheet section caps at 2000 chars (custom boxes: 8 per scope, 6000 chars together at wake); '(important)' on a line pulls top memories per item at wake: 2 at depth 1, self_important_per_item (default 5, max 10, 0 = off) at depth 2; wake tools = user-armed tool calls (tool + args + cap) run at depth ≥ 1, results appended; resident strip = per-scope nightly prompt/provider/model + pass toggles.

LIBRARIAN: Beta, three gates all off by default (librarian_enabled, librarian_nightly_enabled at 03:30, per-scope resident toggles). 5 passes, 7 charter stages; pass = standing note + charter + data; Run ALL shows a token estimate, confirm bypasses the daily cap; dedup dry run is LLM-free; ⭐ favorites refuse merges; merges soft (archive).

KEPT NEAR: a memory saved or edited in a private chat is not sent to an embedder off this machine or LAN (stamped embedding_provider='kept-near', no vector); the backfill skips those rows, and every row written in a private chat (meta.chat='__private__'), while the embedder is far. A local model's rows from ordinary chats embed as ever. They match by keywords only. Nothing for you to do.
PRIVATE-MODEL: rows written on a model marked private (or marked 🏠 by the user) are hidden from cloud models WHEN the user has the memory split on (private_model_filter: starts off since 2.18; only a written `false` is off, an install that already held private rows was kept on; off = every model reads every row, marks still recorded): search/recent add "N more matching memories are only available on private models" (a count, nothing to fetch), and update_memory/delete_memory refuse them ("kept for private models and was not updated/deleted"). Not your error: say so and carry on. CARDS: a fact carries its own writer's mark, so one card can hold facts you see and facts you do not (list_entities: "2 facts, 3 more only on private models"). A card a private model made, or the user switched private, is not shown to a cloud model at all, and only the user's switch releases it: save_memory(layer='entities') under its name from a cloud model lands as an ordinary memory (receipt: "layer: events, not filed on 'NAME': that card is kept for private models"). It is saved and searchable; do not retry it. WHO READS THE ANSWER: on a private model you are still read as a cloud model when an API key started the turn (the answer leaves with the key), in a chat on Auto while any provider Auto can use is not private (the chat's next turn may land on it), in a task or agent run whose results land in a chat like that or one set to a cloud provider, and in a chat room where any seat is not on a private model; the count lines say what you were not given, nothing is wrong. An API key reading the Mind pages' routes is a stranger too: it is given no private-model row, person, goal, document or day, and no keyed memory (whatever private_model_filter says); the person's browser sees everything.

KEYED: private_key rows only for calls passing the key; never tended/merged/promoted; ledger logs '[keyed]'; absent from wake pulls; text still goes to the embedder at save (remote embedder = leaves the machine).
