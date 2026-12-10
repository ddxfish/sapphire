# Game Room — play games and interactive stories with your AI

## What it is

The Game Room is where you sit down at a table with your AI — card games on a live board, or interactive stories where she plays a character and a rules engine referees the world. Everything happens inside ordinary chats: every game session and story playthrough **is a chat**, so progress saves itself, survives restarts, and can even be private. The Game Room ships empty — games and stories arrive as plugins (Hold'em and Piano Protagonist ship with Sapphire as plugins of their own, on by default; story packs install separately) and appear as tiles in the library.

---

## Using it

### Opening the library

Find **🎲 Game Room** in the nav rail's Chat group flyout (hover or tap the Chat entry). The library shows every installed game and story as a wide tile with art, a description, and a stats line. Use the **search box** and **type chips** (card, arcade, story, ...) in the sidebar to filter. **More Info ▾** on a tile expands pack-authored details.

Each tile shows how many sessions or playthroughs you already have ("2 sessions" / "new table"). Clicking a tile resumes your newest session — or starts a fresh one if you have none.

Games and stories are bookmarkable: the address bar carries a deep link while you're inside one, so a browser bookmark drops you straight back at the table.

### Sessions are chats — the chat is the save

This is the core idea worth internalizing:

- Starting a game creates a **chat** tagged as a game session. Chips, board state, table talk, story progress — all of it lives with that chat.
- Progress **survives restarts**. Come back tomorrow, click the tile, and you're exactly where you left off.
- The session picker at the top of the room sidebar switches between sessions of the same game — each is its own world.
- Game and story chats are hidden from the normal chat dropdown, so they don't clutter your chat list.
- **Deleting a session deletes its save.** The 🗑 button removes the chat *and* all game state stored with it — this is by design, there is no separate save file to recover. The ✕ clear button is gentler: it resets the game (fresh chips, empty history) but keeps the chat name.

### Playing a game

Click Play on a game tile. You get:

- **The board** in the main pane, with your action buttons below it.
- **The chat** on the right — the real chat rail, not a separate log. **One table, one transcript:** every move lands on the session chat as a pair of rows (your move, `↳ raise to 20`, then her lines), so reading the chat back is reading the whole game.
- **The composer** rides your move — type a line, click a move button, and the two go together (the buttons wear a 💬 while your text is waiting). Press Send instead and it's an ordinary chat turn: she answers, the game doesn't move.
- **🔊 Speak** in the sidebar toggles her table talk out loud (when TTS is on).
- **Sidebar** — session picker, new/clear/delete session, the same per-chat settings (persona, model, voice) any chat has, and this game's own room settings (see [Settings](#settings)). The persona you pick is who sits across the table.

In a hidden-information game like Hold'em she plays through a sealed seat: the engine shows her exactly what a player in her seat could see — never your hidden cards. Games with nothing to hide (a board you both watch) skip the seat and simply play in the chat. Either way the rules engine validates every move, hers and yours, so nobody can cheat — including her.

The ← back button returns you to the library; leaving the Game Room entirely hands the Chat view back to your regular chats, so a game session is never left sitting as your active conversation.

### Game settings (⚙)

The gear on a tile (or **Game Settings** in the room sidebar) opens that game's settings — the schema comes from the game itself. Hold'em, for example, exposes her playing style instructions, temperature, starting chips, and blinds. These are **per-game, not per-session**: your poker settings follow you across every poker session.

The Game Room's own settings (her turns, voice route, costume line…) are not in that gear — they're accordions in the sidebar, and they inherit. See [Settings](#settings).

### Her own turns

Some games want her watching, not only answering. **her turns** in a game room's sidebar decides how that works:

- **none** — she never speaks unprompted.
- **per move** — she answers each of your moves and messages through her seat (Hold'em).
- **per event** — the game posts its own moments (a wave cleared) and every Nth one is her turn. A game's final moments always come through.
- **on a timer** — her turns come on a random clock between a min and max number of seconds.

With **show screen** on, those turns carry frames of the board so she can see what's happening — the frames reach her for that turn only and are never kept in the chat; her words are. A pill in the stage bar says what's coming ("her turn every 3rd wave", "her turn in 40s") and its **⏸** pauses her turns for this session. Leaving the room stops them, and with **end summary** on she writes the session up in her own words as it closes.

### Playing a story

Story tiles (📖) open a playthrough chat in the story room: the real chat rail and composer, floating over a full-bleed stage. You just talk — describe what you do, and she narrates. Behind the scenes a referee engine rules on every action: exits, hidden objects, puzzles, and items are tracked in the engine, and she narrates its verdicts. Solutions never enter her context, so she's genuinely surprised alongside you.

The story room gives you:

- **Scene panel** (sidebar) — room art, title, description, exit chips, visible objects (🧩 unsolved puzzle, ✓ solved), what you're carrying, mood/stats, and turn-gated 💡 hints you reveal by clicking — never auto-spoiled. Tap a verb chip to draft that action into the composer.
- **Backdrops** — each room can paint the chat background with its own art, so moving through the story changes the scenery. An earned ending card lingers on the stage after THE END.
- **Controls** — ⏸ pause / ▶ resume and the ⚙ story gear. Pause is an intermission: the chat returns to your regular persona (configurable) until you resume. Ending the story is deliberate — it lives inside the gear's State tab.
- **Identity modes** — the sidebar's identity dropdown picks how she plays: fully become the story's lead (**story**), stay herself (**local**), or blend both (**combined**). The 👁 preview shows the exact assembled prompt. An **include story tools** checkbox controls whether story tools ride along with whatever toolset the chat uses.

### Story setup — scenarios and slots

Stories that declare fill-in-the-blank **slots** (names, places, twists) show a setup form before room one — Mad-Libs style. The **scenario bar** on that form saves and loads named presets of your answers (💾), so you can keep a "canon run" and an "everything goes wrong" run side by side. Plain stories skip setup and start instantly.

### Sealed blanks — write the surprises yourself

Some stories leave reveals deliberately blank *for you to write* — a letter's contents, what's in the chest. When she reaches for one that isn't written yet, a popup appears: **"✍ The story left this blank for you."** What you type goes straight into the engine — **it never passes through her** — so when she opens the letter, the surprise is real.

- If you're at the keyboard when she reaches, a **live countdown** runs — she waits inside her turn while you write. **⏳ More time** extends the wait.
- If the moment passes (or you weren't there), she gets an **honest hold**: she learns a surprise exists, never what it is, and finds your words on her next try.
- **Skip** uses the author's fallback line instead (only offered when the pack ships one).
- ✍ chips in the scene panel let you fill or edit blanks early, on your own initiative.
- Some setup forms include sealed slots — those are written before turn one, same machinery.

### Shaping the world mid-run

Both of you can add to the world:

- **She** can author objects into rooms with her `story_place` tool — a note she leaves, a gift she hides — and they become part of the tracked world.
- **You** can edit through the story gear's world tabs (Rooms, Characters, items): place objects, edit room text, add exits, stock the house. Some stories unlock this progressively — you'll get a toast when "the house is open" and the Rooms panel goes live.
- Dice, effects, and puzzle outcomes are journaled by the engine as they happen — chance rolls once and history keeps it, so a replay never re-rolls your luck. The gear's read-only **State** tab is the inspector if you want to peek at the machinery.

### GM settings

The story gear also carries the storyteller's conduct — all user-editable, nothing hidden:

- **This story** — role backstory, premise, and player role (pack defaults shown; edit freely). Slot-driven stories edit these through the setup form instead.
- **GM style** — a shared narration style used by all stories, with a per-story on/off toggle, plus a per-story DM guide.
- **Max one move per turn** — the engine refuses a second room-move until your next message, so she can't sprint through scenes you haven't seen.
- **AI tools fence** (in-game gear, per playthrough) — untick story tools you don't want her using this run; fenced tools vanish from her toolset entirely. The referee tool itself always stays.

Saved GM settings apply on her very next turn — a live tuning loop.

### Private playthroughs

With the vault set up and **unlocked**, every Play button grows a ▾ menu with **🗝 Play Private**: a new session born private. When the vault locks, the session seals — it vanishes from the library, its save rows and rendered story prompt seal with it, and the room bounces you back to the library. Unlock and it's all back. Private sessions also refuse cloud models: her seat runs local-only there.

### Ending a story

⚙ → State → **⏹ End story**. The journal is kept. What the chat becomes afterward follows your return settings (see below) — by default the story costume stays wearable, so you can keep chatting with the character after the tale closes.

---

## Settings

Room settings **inherit**. They live in the library sidebar as accordions (Room, Cadence, Voice, Identity) and every game starts from them. Inside a game, the same rows appear in that room's sidebar pre-filled with what the game inherited — change one there and it becomes that game's own, across all its sessions: a ● marks it, and **↺** hands it back to the inherited value. A game can ship its own defaults too, sitting between your room defaults and your per-game edits. (A game's nature — how her turns work — is set inside the game, never in the library, so "on a timer" can't mean "this applies to poker".)

| Setting | What it does |
|---------|--------------|
| player name | Your seat name in new sessions |
| model | Stamped onto game/story sessions as you enter them; blank leaves each chat on its persona's model |
| return prompt | Who the chat becomes when you ⏸ pause a story, and the default after it ends; blank = stay in the story costume |
| her turns | none / per move / per event / on a timer — shown inside a game, not in the library |
| min gap, max gap | Timer mode only: the random wait between her unprompted turns |
| every N events | Event mode only: she takes a turn on every Nth moment the game posts |
| show screen | Send her frames of the screen with her unprompted turns (with frames/turn and frame size) |
| end summary | She writes the session up in her own words when it ends |
| plays on | Her voice out of this browser or the machine's speakers (sits in the room's Voice section) |
| costume line | A sentence or two she wears in this game's sessions, on top of the persona |
| game toolset | The toolset new sessions of this game are born with (library only — existing sessions keep theirs) |

Per-game rules (chips, blinds, her playing style) live behind each tile's ⚙ — that schema comes from the game itself. Per-session persona/voice/model live in the room sidebar like any chat; the session's only spine setting is the pause button. Story conduct lives in the story gear (GM tabs).

---

## Quick Troubleshooting

| Symptom | Check | Fix |
|---------|-------|-----|
| Story character wrong after a restart (she's herself, not the role) | The story prompt re-registers shortly after boot — give it a minute | Reopen the playthrough from the library; entering re-asserts the costume |
| Game or story tile missing from the library | Settings → Plugins: is the plugin that ships it enabled, and signed (or are unsigned plugins allowed)? | Enable it. Editing a signed plugin's files breaks its signature and blocks it; a keyholder re-signs. The engine only runs games from signed plugins, so an unsigned game won't play even with unsigned plugins allowed |
| Library says no games installed | The game-room plugin itself may be disabled/unsigned | Same check — the host plugin must load for any tiles to appear |
| Saves gone after deleting a chat | Did you 🗑 the session? | That's by design — the chat IS the save; deleting it deletes chips, journals, everything. Use ✕ clear to reset without deleting |
| Story tools missing mid-run | Sidebar: "include story tools" checkbox; gear → Setup: the AI tools fence | Re-tick the checkbox, or unfence the tool; a ⏸ paused story also runs without story context until resumed |
| She talks too often (or never) while you play | Sidebar → Cadence: **her turns**, and the gap / every-N under it | Change the mode, widen the gap, raise every-N — or ⏸ on the stage pill to silence this session |
| Private session vanished | Vault locked? | Unlock the vault — sealed sessions return untouched |
| Clearing a story chat restarted the tale | Expected — journals die with the transcript | Your placed objects and settings survive; the story replays from the top |

---

## See also

- [plugin-author/games.md](plugin-author/games.md) — build and ship your own game plugin
- [plugin-author/stories.md](plugin-author/stories.md) — author a story pack (rooms, puzzles, sealed blanks, backdrops)
- [PERSONAS.md](PERSONAS.md) — who sits across the table
- [PLUGINS.md](PLUGINS.md) — installing and signing plugins
- [PRIVACY.md](PRIVACY.md) — the vault and private chats
- [TOOLSETS.md](TOOLSETS.md) — toolsets and the extra-toolsets union

## Reference for AI

GAME ROOM (plugin `game-room`, host only — games and stories ship as separate plugins; Hold'em and Piano Protagonist ship with Sapphire and are on by default, no story pack ships):
- Start: nav rail Chat flyout → Game Room → a tile's Play (Play Private needs the vault open). YOUR TOOLS in a story: story_act (the only way the world changes), story_place (author a new object), story_end; story_status is for plain chats only.
- Library: nav Chat-group flyout → Game Room app; tiles from GET /api/games (capabilities.games) + story scan; Play resumes newest session else creates one.
- Sessions ARE chats: mode='game', game_id='<id>' or 'story:<slug>'; hidden from normal chat picker; state in chat-scoped plugin storage (plugin_chat_data) — survives restarts, DIES WITH THE CHAT on delete (by design, warn users). Clear chat = game reset; for stories only journals die (costumes/objects survive, tale restarts).
- Games: engine validates all moves (server-side, gameroom_core); a sealed AI seat (hidden-info games only) sees view_for_ai — no hidden opponent info; public-board games have no seat. Per-game settings = engine SETTINGS schema, stored per-game not per-session (routes play/{game}/settings).
- ONE TABLE, ONE TRANSCRIPT: the room transplants the real chat rail; composer text rides the clicked move (💬 badge), Send alone = a normal chat turn. Every seat call appends one pair to the session chat — player row `↳ <move> — <words>`, her row (dealer lines + quip); silent `_` verbs log nothing.
- Settings spine: effective = shipped ⊕ room defaults (library sidebar accordions Room/Cadence/Voice/Identity) ⊕ the game's manifest room_defaults ⊕ per-game overrides (same accordions in the game room's sidebar) ⊕ session. Fields show the inherited value; ● = overridden, ↺ = inherit again. Session layer = the ⏸ pause only. Her unprompted turns: cadence_mode off | turn | event | timer.
- While a game room is open she may take unprompted turns (the mode above); a picture of the board is shown to the model for that turn only and never saved; leaving the room stops them and writes the end summary. The stage pill shows the mode or countdown, and ⏸ silences this session.
- Stories: referee engine rules, AI narrates (story_act tool = only world-mutation door; story_place authors new objects; story_end closes; story_status for plain chats only — in-story context already carries state). Ghost block injects live room state per turn; solutions never in AI context.
- Identity modes story/local/combined (sidebar dropdown); "include story tools" = extra_toolsets union of module plugin_game-room_story_tools; 👁 = exact prompt preview.
- Sealed blanks: player-written reveals, never pass through the AI; reach → popup with live countdown (extendable, capped) → honest hold if unfilled (AI knows a surprise exists, not what); Skip → author fallback only if pack ships one; ✍ chips = early fill; journaled at write, replay never re-prompts.
- Setup: slot (Mad-Libs) form pre-start; scenario bar = named slot snapshots (💾 save/load).
- GM settings: shared GM style + per-story DM guide + one-move-per-turn law, all user-editable, live next turn; per-playthrough AI tools fence via tools_filter hook (story_act never fenceable).
- Backdrops: per-room, client-side paint of chat background; ending card persists post-END.
- Private: Play Private (vault unlocked only); vault lock seals session + save rows + rendered prompt, evicts open room; private seat = local providers only.
- Pause = intermission (chat returns to room-config return_prompt persona; no story context/fence while paused). End keeps journal; return_prompt setting rules the post-story costume (blank = costume stays wearable).
- FIXES: a tile is missing, or a game says Unknown game = the plugin that ships it is off or NOT SIGNED (a game or story pack runs from a signed plugin, or from an unsigned one while Settings > Plugins > Allow unsigned plugins is on; a plugin whose signature no longer matches its files never runs) · she talks too often or never = Sidebar › Cadence › her turns, or ⏸ on the stage pill · saves gone = the session chat was deleted (the chat IS the save; ✕ clear resets without deleting) · story tools missing = "include story tools", or a paused story · wrong character after a restart = reopen the playthrough · a private session vanished = unlock the vault · more: section='Quick Troubleshooting'.
