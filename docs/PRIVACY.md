# Privacy: the Vault and Private Chats

Sapphire has one vault, protected by one passphrase. While it's **unlocked**, private mode is armed. While it's **locked**, everything inside is sealed — encrypted on disk and invisible to the app.

Two kinds of things live in the vault: **prompts** you don't want sitting in plaintext, and **private chats** — whole conversations, encrypted message by message.

This page covers privacy at rest; for the network-egress side (proxies, what leaves the machine), see [NETWORK.md](NETWORK.md).

---

## Start here: the padlock

The 🔒 button sits in the chat sidebar, right-aligned in the row with **+** and **🗑**. It does exactly one job: it toggles the vault.

| Padlock | Meaning | Click does |
|---------|---------|-----------|
| 🔒 plain | No vault yet | Asks you to pick a passphrase, then creates and unlocks it |
| 🔒 plain | Vault exists, locked | Asks for your passphrase |
| 🔓 blue | Vault unlocked — private mode armed | Locks the vault now |
| 🔒 amber | You're standing in a private chat while the vault is sealed (rare) | Unlocks so you can see it |

**There is no key recovery.** A lost passphrase is a lost vault. Write it down somewhere safe. If it's gone, Settings → Privacy → **Delete vault** starts over. That deletes every private chat with it.

The padlock never changes any individual chat's privacy — see below for how a chat becomes private.

---

## You choose which chats are private

Nothing turns private on its own. When the vault opens while you're in an ordinary chat, or you send a message in one while the vault is open, a picker asks where to talk:

- **Go to a private chat** you already have
- **Create a new private chat**
- **Make this chat private** (its whole history encrypts on the spot)
- **Cancel**

None of these sends anything. Your text stays in the box and follows you to the chat you pick. While the vault is open, an ordinary chat never takes a message, and that includes voice. A spoken message there is refused aloud: *"Private mode is on, but this chat isn't private."* To talk in an ordinary chat, lock the vault.

To release a chat, open **Chat Manager** and click the **🔓** on its row. Locking the vault doesn't un-mark anything.

**The picker never asks about:** game, story, and librarian chats (they belong to plugin surfaces and stay public), chat rooms (a private room turns away its guest and door seats, so that's the key icon in Chat Manager), and anything in managed mode.

You can tell a private chat by the glow on the chat area border, the 🗝 next to its name in the chat picker, and its badge in Chat Manager.

---

## What "private" actually enforces

| Rule | What happens |
|------|--------------|
| **Local models only** | Auto mode only picks providers ticked *Local / private server*. Pinning a cloud provider refuses the turn with a message. |
| **Local tools only** | Any tool that reaches the network refuses and tells the AI why — including the ones that feel personal but hand text to a service: email, phone calls, Telegram, the plugin store. Tools that declare no locality at all (many older plugins predate the flag) are blocked too, fail-closed — if your unflagged plugins only talk to local hardware, **Settings > Privacy > "allow tools with no locality flag"** lets them run; explicitly network tools stay blocked regardless. |
| **Voice stays local** | Cloud STT and TTS refuse — you get a short notice instead of speech. The check follows the chat the speech belongs to, so a background turn (a scheduled task, a voice session) is judged on *its* chat, not on whichever chat you happen to have open. The same goes for the microphone and the wake word: they are judged on the chat your words are for (a private room on screen, the chat voice lands in), and a reply is judged on the chat that wrote it. A local voice pointed at a server off your network (Kokoro's primary or fallback address) is refused like a cloud one. |
| **Embeddings stay local** | A memory, a note or a document saved in a private chat is not sent to an embedder off this machine or your local network, at save time or later by any background job. It is saved without a vector, and search falls back to keywords for it. A local or network embedder works as usual, and embeds those rows once you switch to one. In Mind Palace the same goes for every memory a private model wrote (see [MEMORY.md](MEMORY.md)). |
| **No device actions** | From a private chat she can list her devices and read them, but not act on one: an action can speak in another room, send a message from the phone, or hand words to another Sapphire. She says so and asks you to use an ordinary chat. (Lights and switches are refused too for now; a finer rule is planned.) SSH, the image server, Blender and tools that fetch an image by address refuse an address outside your network. |
| **Devices use ordinary chats** | A satellite, a phone or a keyboard only talks in an ordinary chat. Pointed at a private chat (or following the open chat while that one is private) it is refused, and says to pick another chat in Devices. One set to an ordinary chat keeps working while the vault is open: you can sit in a private chat and still talk to her in her main chat through the speaker. A device's setting that names a private chat is kept, and while the vault is locked the Devices page shows **🔒 locked vault** there instead of the name. |
| **Voice stays with its chat** | Speech remembers the chat it was started in: the wake word, the mic button and hands-free conversation mode. If the chat changes while you are speaking (the vault idle-locks mid-sentence, a restart, another tab), those words are dropped, not sent to the chat now open, and you are told. Hands-free mode that was talking in a private chat stops when that chat is gone, and does not come back on by itself after a restart. |
| **Encrypted at rest** | Messages, chat settings, tool images, and plugin data are stored as AES-256-GCM values (`@enc1:` prefixed) under the vault's key. |
| **Invisible when sealed** | Lock the vault and the chat is gone from the picker, Chat Manager, chat search, and the API — it answers exactly like a chat that never existed. |

---

## Locking

The vault locks when you click the blue open padlock, press **Lock now** in Settings → Privacy, or when it goes idle. Idle timeout is `VAULT_IDLE_MINUTES` (default 30, minimum 1); using the app resets the clock, and changing the setting applies to the running timer immediately.

If you're sitting in a private chat when it locks, Sapphire moves you out first — to `default`, or the freshest ordinary chat, or a blank scratch chat if nothing else is safe. Your private chat isn't changed, just hidden until you unlock.

**A reply in progress in a private chat:**

- **You lock it** (the padlock, **Lock now**, or deleting the vault): the vault does not stay open. Every private reply in progress is stopped, the same as pressing Stop: what she had written so far is saved, the rest is cut. That includes ones you can't see, such as a task running on a private chat, a seat in a private room, or an agent started from a private chat. The vault locks once they have stopped, usually within a second or two, and after 15 seconds regardless. A reply that is stuck (a model that never answers, a tool that hangs) can't be interrupted from outside: the key is dropped anyway, nothing it writes afterwards is saved, and until it ends that chat's messages and settings are not shown. **Deleting the vault** waits for such a reply: the vault locks, the delete says a private chat is still answering, and you try again once it has ended.
- **The idle timer locks it:** it waits for a private reply in progress to finish, then locks. If that reply runs for another whole idle period, it is stopped.

Talking to her resets the idle clock from anywhere: typing, the wake word, a satellite, a phone call. Her own activity does not: a scheduled task on a private chat won't keep the vault open, and after the idle lock that task fails with an error until you unlock.

---

## Prompts in the vault

Vault membership *is* the privacy flag for prompts. There's no separate "private only" checkbox any more.

- While the vault is unlocked, the prompt editor shows **🗝 Keep in vault**. Tick it to encrypt that prompt; new prompts you create in the editor while unlocked go straight into the vault.
- Un-ticking it writes the prompt back out as plaintext, so it asks first.
- **Unlocked is not the same as visible.** Vault prompts and pieces are read only by private chats and by you in the editor. Every other turn sees what it would see with the vault locked: a scheduled task, a phone call, a satellite, a room seat or a game seat on an ordinary chat, and anything connected over MCP.
  - An ordinary prompt that wears a vault piece (a vault mood on your everyday persona) runs in an ordinary chat **without that piece**. Nothing is refused and nothing warns; the piece is simply absent there, and present again in a private chat.
  - An ordinary chat set to a whole vault prompt is still refused, as before.
  - The AI's prompt tools follow the same rule. In an ordinary chat she can't list, view, wear, edit or delete vault pieces or prompts, and what she creates there is saved as plaintext. If she picks a name the vault already holds, she is told the name is taken.
  - **In a private chat she can't rewrite your everyday pieces.** A piece or prompt that is not in the vault is shared with every ordinary chat, so its text can't be changed from a private chat: she is told to create a new one, which is saved in the vault. She can still choose which pieces a prompt wears, and she can edit anything already in the vault. You can edit everything in the prompt editor, as always.
- Vault prompts (and any assembled prompt that uses a vault piece) refuse to export — content doesn't leave the vault.
- Lock the vault and vault prompts vanish from the selector. If one was active, the active prompt falls back to `default`.
- A chat that still points at a sealed prompt shows **🗝 vault prompt (locked)** where the name would be — chat sidebar, persona editor, trigger editors. The name is never rendered while sealed, and the chat heals back to the real prompt on unlock.
- While it's sealed, that name can't be written onto *any* chat: the save is refused with *"That prompt is asleep in the locked vault — unlock it, or pick another prompt."* This is what stops a private prompt's name from being copied onto a public chat when the vault locks under you. A new prompt can't take a sealed prompt's name either, whether or not anything uses that prompt.
- Older prompts flagged before the vault existed still show a 🔒 and still refuse cloud providers. Move them into the vault when convenient.
- **A piece's name is kept for it while the vault is locked.** Creating, renaming, importing or restoring a piece under a name the locked vault already uses is refused: *"…belongs to a piece asleep in the locked vault — unlock it or pick another name."* Otherwise the new plaintext piece would hide the vault's own after you unlock. A factory reset leaves those names alone for the same reason. (This starts working after the first unlock on this version.)
- **Moving something into the vault never replaces what is there.** If the vault already holds an item with that name, the move is refused and both copies stay as they are; rename or delete one first.

**When the vault locks under you**

- A message you were writing in a private chat is cleared from the box. If it is sent anyway, the server refuses it: words written in a private chat are not sent into an ordinary one.
- A message you had already **sent** and that was still waiting behind her reply is kept: it is written into the private chat as your line, encrypted with the rest, and not answered. You find it there at the next unlock. Pictures or files sent with it are not kept.
- The chat sidebar repaints for the chat you were moved to, even with the cursor still in Custom Context. A change made while the sidebar still shows another chat's values is not saved.
- **New…** persona from a private chat leaves that chat's Custom Context out, and says so. Personas are one unencrypted file shown in every chat; paste the text into the persona yourself if you want it there.

See [PROMPTS.md](PROMPTS.md) for prompt authoring itself.

---

## Chat Manager

Chat Manager gains a **🗝 Private** tab while the vault is unlocked (it hides when there's nothing in it, and while the vault is sealed there is nothing to show). Private chats can also be archived — Archive wins the tab, and the row keeps its 🗝 badge.

Per-row actions while unlocked:

- **🗝** — mark a chat private. Its whole history encrypts on the spot, so you can retro-protect an old conversation.
- **🔓** — release it: everything decrypts back to normal storage.
- **⬇️** — export one chat. This writes a plaintext file on purpose; it's the deliberate escape hatch, and it only works while the vault is unlocked.

Compressing a private chat needs a provider marked local, and the "back up full JSON first" step is forced off — nothing readable leaves the database. If the vault locks while a compress or trim dialog is open, the dialog says so instead of failing with a confusing error.

---

## Games and stories

Story journals, game saves, and rendered story prompts live in a chat-scoped store inside the chat database rather than in loose files. They travel with their chat: renamed with it, encrypted with it, and **deleted with it**. Deleting a chat deletes that playthrough for good.

---

## Scheduled tasks and daemons

A task can target a chat by name. While the vault is sealed, a task pointing at a private chat shows **🔒 locked vault** instead of the name; saving that task keeps the real target intact. A task that fires at a sealed chat fails loudly rather than quietly creating a plaintext chat with the same name, and its error never names the chat.

**What you have open does not change what your other chats do.** While you sit in a private chat on a private or vault persona, an ordinary chat set to the `default` prompt still answers: the speaker in the kitchen talking into your main chat, a phone call, a room, a key. Its turn wears the plain default outfit, with nothing of the private persona in it. When you open an ordinary chat yourself, the private outfit comes off (the plain default outfit is worn until that chat's own preset, or you, put another on). A chat that *names* a private preset as its prompt is still refused until you make the chat private.

**Nor what a task does.** A task or an agent set to the `default` prompt wears the outfit you are wearing now, but only while that outfit is an ordinary one. While you sit in a private chat on a private or vault persona, it wears the plain default outfit instead and runs as on any other day: its usual model, its usual delivery, nothing of the private persona in it. A task never opens the vault because of what is on your screen. (A task you mark **Private** yourself still runs private: local model only, and its reply is not stored on the Schedule page, sent out, or shown to an API key.)

---

## Backups

Backups include the chat database and the vault file (`user/prompts/prompt_vault.enc`), so a restored backup keeps working — but restore **both together**. The vault file holds the key that the encrypted chat rows were written with; pairing an old vault file with a newer chat database makes those rows unreadable, and Sapphire refuses to mint a replacement key rather than orphan them silently.

Local backups are plain `.tar.gz` by default. Turn on `BACKUPS_ENCRYPT_LOCAL` (Settings > Backup) and each one is sealed as a `.sapphirebak` with your backup password — lose that password and those backups are gone. Backups that go to another machine (a satellite's card, an SSH host, the offsite vault) are always encrypted. A plain folder on this computer set up as a backup device (a USB stick, a second disk) can be switched to unencrypted copies; see [BACKUPS.md](BACKUPS.md).

**A gap worth knowing:** backups taken *before* a chat went private still contain that chat's earlier history in plaintext. Marking a chat private encrypts it from that moment on; nothing can rewrite copies that already left. Prune old backups if that matters to you.

See [BACKUPS.md](BACKUPS.md).

---

## Plugins

On a private-chat turn, core **withholds every hook** from plugins that haven't declared `"privacy_aware": true` in their manifest — fail-closed, so a plugin that mirrors conversation somewhere can't do it behind a locked vault. Housekeeping hooks (rename, delete) always deliver so plugin-side data never strands under a stale name.

Plugin authors: see [Private chats & `privacy_aware`](plugin-author/hooks.md#private-chats--privacy_aware).

---

## Other doors

- **MCP server** — an `ask` or `tell` into a private chat is refused: a reply would leave over the wire. With a cloud transcriber, `listen` is refused while the open chat is private. A tool you ticked for the MCP door runs with no chat at all while a private chat is open, so it can't name that chat or read what its agents did. See [MCP.md](MCP.md).
- **API tokens** — a bearer token (Settings > System > API Keys) is an integration, not you at your own screen. It gets the locked-vault view even while the vault is open: no vault prompt or piece text, private chats missing from the chat list and search, a private chat named in a request answers *not found*, and a request that would act on the open chat is refused while that chat is private. The lists a token may still read then answer as if the open chat wore the defaults (the current prompt and spice set), a private task is missing from the Schedule's list, activity and timeline, a private room that has your voice is not named, and a token's "stop everything" leaves a private chat's reply running. A token pointed at an ordinary chat keeps working. Only a logged-in browser reads the vault and private chats.
- **MCP servers you connect to** — a server at an address off this machine and your network is the network: its tools refuse in a private chat. A local process or a server on your network stays under the "allow unflagged tools" switch.
- **Phone calls and voice channels** — a call rule or a Discord voice channel pointed at a private chat is refused, like a device. They use ordinary chats.
- **Notifications** — rows never carry a chat name. Anything raised from a private context is a passing toast, never a stored row ([NOTIFICATIONS.md](NOTIFICATIONS.md)).
- **Model switching** — with the privacy ratchet on (Settings > Tools > AI Self-Management, `AI_MODEL_SWITCH_RATCHET`), the AI's `switch_model` only moves down the roster (top = least private), never back up. You can still change the model yourself in the sidebar.

---

## Honest limits

- **No vault means no encryption.** If you never create a vault, a chat marked private still refuses cloud models and network tools — but it isn't encrypted and it doesn't hide. Create the vault first. (Chats marked private before you had a vault are swept in automatically at the next unlock.)
- **Documents attached to a private chat are not encrypted.** The file and its extracted text sit in plaintext on disk (`user/documents/` and the knowledge database), and they stay there while the vault is locked; attaching one says so. Their text is not sent to an embedder off this machine or your network, but the files are only as private as your disk.
- **Her own notes and memory are not the vault's.** In a private chat she can still use the tools that chat has, and what those tools write is stored outside the vault:
  - **Notepad**: one plain file, readable from every chat.
  - **Self sheet**: read by every model, cloud ones included, so she cannot write it from a private chat: `update_self` is refused there and she tells you why (you can write it yourself in Mind › Self, or ask her from an ordinary chat). The same goes for the librarian's instructions.
  - **Memories and goals** (Mind Palace): kept away from cloud models by the private-model rule ([MEMORY.md](MEMORY.md)), but they are plaintext on disk.
  - To have a private chat write none of this, give it the **`memory_read_only`** toolset in the chat sidebar: she can read her memory, her sheet and her notepad, and has no tool that writes.
- **Scheduled tasks can't be made from a private chat.** A task's words are stored unencrypted and shown on the Schedule page, so `schedule_task` is refused there and she says so. Add the task yourself in Schedule. Her `watcher_start` tool is refused there the same way, and a watcher whose chat becomes private stops looking ([WATCHERS.md](WATCHERS.md)).
- **ComfyUI clips and audio are plain files**, even when made in a private chat (`user/comfyui/outputs/`). Stills are encrypted with the chat; clips are not. The file's name ends in `-pv`, she is told it is not protected, and Sapphire's own pages (Apps > ComfyUI, the player) don't list or play it while the vault is locked. Anyone who can open the folder can still open the file.
- **The ledger keeps old text, and stops showing it.** Edits made to a piece or prompt before you moved it into the vault stay recorded with their before and after text. Once the vault holds it, that text is withheld from her `read_ledger` outside a private chat, and from the Ledger page while the vault is locked. The record itself is never changed.
- **Chat names are plaintext at rest** in the database and in the log file (`user/logs/`). Content, settings, and images encrypt; the name does not. Keep names neutral. The log never holds a private chat's words: errors and tool problems there are logged by kind and size only. Short labels can still appear (a memory's label, a knowledge tab's name).
- **A private chat's name can be guessed at, never read.** Chat names are unique. An API key that may create or rename chats is refused a name a private chat already holds, and a request that names a private chat is answered *not found* in the gate's own words, which are not always the words a chat that never existed gets. While the vault is locked, your own browser is told a sealed chat is sealed. None of this shows anything in the chat or lists its name, but someone who tries a name can learn that it is taken. Another reason to keep names neutral.
- **Old log files may hold spoken replies.** Until late November 2026 the log recorded the first 80 characters of every sentence Sapphire spoke aloud, private chats included. Logs are kept 30 days. If you used voice in a private chat, delete the files in `user/logs/` (and clear the system journal if Sapphire runs as a service) after updating. Backups made in that window hold the same log files. The same versions wrote each web request's address to the system journal, including the words typed into chat search; that is off now.
- **Nothing decrypts while locked** — not the app, not a tool, not you. That's the point, and it's also why there's no recovery.
- **Old backups and old exports** made while a chat was public stay plaintext.
- **Managed mode** (hosted/Docker-managed installs) disables the vault and private chats entirely.
- A corrupted vault file is quarantined beside itself as `prompt_vault.enc.bad-<timestamp>` rather than deleted — restore from a backup.
- **Your own browser, paired.** With the Sapphire extension (a Browser device), Sapphire reads and uses the tabs you share from your own Brave or Chrome, with the logins that browser has. What she reads there goes to the model of the chat she is in, as any page she reads does: a cloud model sees it. The extension decides what she can reach (nothing, the "Sapphire" tab group, or all tabs; sites you never share; pages on your own network only when you share that tab by hand; never a private window), and it forwards only the commands needed to read, click, type, navigate and take a picture: no cookies, no site storage, no file uploads, and the browser's network log is never turned on. She can still see what a shared page's own script could see. Only a turn you started yourself reaches that browser, never an agent or a turn a message from outside started. Scheduled tasks reach it only if you turn on "Scheduled tasks may use this browser" for that device (off by default), and never a task that a message or a webhook sets off. The browser tools are absent from private chats, and this Sapphire's own page is not readable through your browser unless the Browser plugin's "Log in to this Sapphire" switch is on. Details: [Devices](DEVICES.md#your-own-browser).
- **A picture from another site is not loaded in a private chat.** When her reply holds a remote picture (`![](https://…)`), your browser would fetch it the moment it is drawn, and the address can carry text. In a private chat it is shown as a line naming the site, and it loads only if you click it. Ordinary chats draw such pictures as before.
- **A private task or agent that fails says what kind of error it was, not its words**, in the log, the Schedule's activity and the notification row. A model server's error can quote what it was sent. The task's own reasons (its chat is sealed, it was refused) are still said whole.
- **Web image searches run server-side.** `web_view_images` queries the search engine through the app's network facade (your SOCKS settings apply) — your browser never talks to it. The tiles you see are thumbnails the server already fetched and stored with the chat; anything that still has to load from outside (a lightbox original, a tile whose thumbnail failed) goes through `external-content.duckduckgo.com` with no referrer, so your browser never hot-links the source host either.

---

## Reference for AI

One vault, one passphrase (`user/prompts/prompt_vault.enc`, scrypt + AES-256-GCM). Unlocked = private mode armed. Locked = sealed and invisible.

VAULT LIFECYCLE:
- Padlock (chat sidebar; 🔒 sealed / 🔓 open, blue while armed, amber when standing in a private chat while sealed) = vault toggle only: no vault → setup, locked → unlock, unlocked → lock
- Settings → Privacy: create / unlock / lock now / change passphrase / delete vault (+ all private chats, typed confirm); `VAULT_IDLE_MINUTES` (default 30, min 1)
- Idle timer auto-locks; the PERSON's turns reset it (typed, wake word, satellite, phone), her own lanes (tasks, agents, cadence) do not; rekey preserves lock state; no key recovery
- A private chat's turn in flight: a clicked lock or delete-vault STOPS it (rows so far saved), then seals, 15 s at most; the idle lock waits for it, one more idle period at most
- WHAT YOU SEE if the vault locked under your turn: "[Cancelled...]" rows, and a prompt or piece you try to create answers "The vault locked during this turn, so nothing was saved." Do not retry; tell the user it needs an unlock
- A task whose messages could not be saved to its chat (locked, deleted, busy) ends as an ERROR, not a success
- Disabled in managed mode

PRIVATE CHATS:
- Never automatic: with the vault UNLOCKED, a turn typed in a public chat is REFUSED; the page offers switch / create / make private
- WHAT YOU SEE in a private chat: a refused tool answers "Tool 'X' requires network access and is blocked in this private chat. Inform the user." (or "…is blocked in this private chat" for a tool with no locality flag). Tell the user which tool and why; never retry it. Cloud models and cloud STT/TTS are refused the same way
- Gate passes: mode-tagged chats (game/story/librarian/limbo/room), already-private, managed mode
- Release only via Chat Manager 🔓 (decrypts back to plaintext storage)
- Enforcement: local-only LLM providers, network tools refuse, cloud STT/TTS refuse, a remote embedder is skipped (the memory saves unembedded, search uses keywords)
- At rest: message rows, chat settings, tool images, and plugin chat data stored as `@enc1:` AES-256-GCM under a chat data key wrapped inside the vault frame
- Chat NAMES stay plaintext at rest (database, log file)
- LOG: a private turn's words are not logged. Spoken sentences log counts only (any chat); malformed tool arguments, tool exceptions and model-server error bodies log size or kind only in a private turn (`core/log_safe.py`); the opt-in tool trace file skips private turns. Names still log: chat names, memory labels, knowledge tab names. `[TTS-STREAM]` lines carried sentence text before the 2026-11-26 fix; old logs keep it for 30 days
- Chat DOCUMENTS of a private chat: plaintext at rest (`user/documents/`, knowledge db); chunks are embedded only by a local or LAN embedder
- KEPT NEAR: a row whose text a private turn held back from a far embedder is stamped `embedding_provider = 'kept-near'` (no vector). Backfills and the re-embed job skip those rows while the embedder is far. The durable mark of a row written in a private chat is `meta.chat = '__private__'` (Mind Palace): the sweep and the librarian's rewrites skip marked rows too, so a row embedded under a local embedder is not sent out after a switch to a far one, and what the librarian makes from such a row carries the mark. The private-MODEL mark is not part of this: a local model in an ordinary chat embeds as ever. A private chat's documents are left out of the knowledge backfill and the re-embed job while the embedder is far. Rows imported from the old memory engine carry no private-chat mark; rows it had held back from a far embedder come in as private-model rows and keep that. The Re-embed button walks chat documents only: the old engine's own rows in `knowledge.db` are never sent anywhere by it. Kept-near rows are found by keywords, not by meaning. A plugin's cloud embedder gets the same private-turn gate as the built-in remote ones
- DEVICES: a device's turn (voice, typed, button, a phone's document) is refused when its chat is private, open vault or locked; the refusal never names the chat. A device set to a public chat is not gated by the open vault. A `local_chat` device setting naming a sealed chat is served as `🔒 locked vault` (engine `SEALED_CHAT`); sent back on a save it keeps the stored name
- Speech gates judge the chat the words belong to: `/api/transcribe` takes `chat` (the chat on screen) and also checks the landing chat; the wake word checks the landing chat; `/api/tts` file mode takes `chat` (the chat that wrote the reply). A chat that cannot be read fails closed
- NO vault = pre-vault meaning: local-only enforcement, no encryption, no hiding. Legacy private chats are encrypted by a sweep at the next unlock

WHILE SEALED (vault exists + locked):
- Private chats absent from chat list, chat picker, Chat Manager, chat search, and by-name API reads (404, same as nonexistent)
- Active private chat is evicted at lock and at boot → `default` → freshest non-private, non-mode chat → blank scratch chat
- Single-chat export 404s; task `chat_target` masks to `__locked__` (saving keeps the real target); cron at a sealed chat fails loudly, never auto-creates
- Plugin hooks withheld unless the plugin manifest declares `privacy_aware: true` (always-deliver: chat_renamed, chat_deleted, chat_cleared, plugins_ready, provider_switched, on_wake)

EXPORT / COMPRESS:
- Bulk export and export-zip skip private chats entirely
- Per-chat export works only while unlocked and is a deliberate plaintext copy
- Compress requires a local provider; the plaintext JSON backup step is forced off

PROMPTS:
- Vault membership is the privacy flag; new prompts saved in the editor or in a private chat while unlocked go into the vault
- READER RULE: unlocked vault content is read only by a private chat's turns and by the user in the editor. Any other turn (task, call, satellite, room or game seat on a public chat, MCP) gets the locked-vault view: no vault names, no vault text
- A public chat's prompt renders without its vault pieces (no refusal, no notice); a public chat set to a whole vault prompt is refused
- Prompt tools in a public chat: vault items are not listed, viewed, worn, edited or deleted; new items save as plaintext; a name the vault holds answers "taken"
- Prompt tools in a PRIVATE chat: new items go into the vault; vault items edit normally; the TEXT of a plaintext piece or monolith is not yours to change there. WHAT YOU SEE: "'emotions/x' is a shared piece: ordinary chats use it too... Create a new piece" (or "...is an ordinary prompt... Create a new prompt with prompt_create"). Do that: create under another key, then `set` it. `set` / `remove` on any preset still work
- A turn on a chat that is not the open one: `prompt_view()` and `prompt_switch()` show that chat's own prompt, never the open chat's
- Vault prompts and prompts using vault pieces refuse export; locked vault hides them and resets the active prompt to `default`
- Legacy `privacy_required` prompts still refuse cloud providers until moved into the vault
- VOICE: where speech lands is read when it STARTS (`core/voice_privacy.voice_lands`) and checked again before the turn (`voice_moved`): changed = dropped with "The chat changed while you were speaking, so that was not sent." Hands-free in a private chat that is no longer open ends the session; local hands-free is not resumed at boot when the chat open at shutdown was private
- API TOKENS: a bearer caller (no browser session) gets the closed vault reader and never a private chat: named = 404, the open chat while private = 403 on /api/history, /api/chat*, /api/status, /api/init, /api/cancel, /api/commands, /api/tts, /api/transcribe; the chat list and search leave private chats out (`core/auth.token_gate`). Lists a token may read beside a private open chat answer with defaults (`auth.open_chat_kept`: prompts `current`, spices, spice sets); `default` reads as `prompts.task_default()`; a private task is absent from the Schedule's list, status, activity, timelines and from the token's event stream; a private playthrough's story costume does not exist (`prompt_crud._kept_costume`); an event that says `private: true` is not sent (`auth.token_may_see`). /mcp keeps its own rules
- MAKING A CHAT PRIVATE is refused (409) while a turn or a held task is running on it: "This chat is answering right now. Make it private once it has finished."
- CALLS: `conversation.start_external` (Twilio, Discord voice) refuses a private or unreadable chat. The desk's own conversation mode in a private chat is fine with local speech
- DELETE VAULT while a private turn will not stop: the vault LOCKS and the delete answers busy; nothing is purged until the turn has ended
- A TASK answering into an ordinary chat never opens the vault, whatever its prompt: a vault prompt on an ordinary chat's task is refused ("A vault prompt only runs in a private chat"); a task whose chat can't be read does not run
- SEALED PROMPT NAMES: the same sidecar holds a salted hash of every vault prompt's name (monoliths and presets, referenced or not). While locked, a new prompt under such a name is refused ("asleep in the locked vault") and the name can't be set on a chat
- LEDGER: rows written before a piece or prompt moved into the vault keep their before/after text. `read_ledger(id=...)` shows `[withheld: this is in the prompt vault now...]` for them unless the turn is a private chat's and the vault is unlocked. Rows are never rewritten
- SHARED STORES from a private chat: notepad_* writes one plain file every chat reads; update_self (the sheet every model reads) and a librarian_instructions rewrite are REFUSED in a private turn (self_tools.PRIVATE_SHEET_MSG: say why, do not retry; the person's editor still writes); palace memories and goals are private-model rows (not shown to cloud readers, plaintext on disk). The notepad and memories are not refused: the chat's toolset decides. `memory_read_only` is the shipped toolset with no writers
- schedule_task in a private chat: REFUSED ("Nothing was scheduled: this chat is private..."). Tell the user to add it in Schedule or ask from an ordinary chat. set_alarm is refused the same way (an alarm's name is a stored task)
- watch in a private chat: REFUSED ("Nothing is being watched: this chat is private..."): what a watcher looks at is kept in the plain task file. Call the tool yourself when you want to know. A watcher whose chat turned private does not look until it is ordinary again
- device_action in a private chat: REFUSED ("Devices are not used from a private chat..."). device_list and device_status still read. Tell the user to ask from an ordinary chat
- reset_chat(chat_name=...) on a private chat from any other chat answers as for a chat that does not exist; a private chat resets only itself
- ssh_run_command, generate_image (SD server), blender_* and any tool given an image by web address: refused in a private chat when the address is outside this network
- TASKS AND `default`: a task or agent on the `default` prompt wears the worn outfit only while it is ordinary; while a private or vault outfit is worn it wears the factory outfit and is an ordinary run (`prompts.task_default`). A task marked Private by the person runs private: no stored reply, no reply out, no browser speech, nothing returned to an API key
- A chat marked private is encrypted before anything more is written to it; if it cannot be, the turn is refused ("This chat is marked private, but it could not be encrypted...") and nothing is saved. The unlock never decrypts a chat: only the key icon in Chat Manager releases one
- ComfyUI in a private chat: stills go to the chat's encrypted image store; clips and audio are plain files named `...-pv.<ext>` in user/comfyui/outputs, and your result says so. Apps > ComfyUI and the file route hide them while the vault is locked
- SEALED PIECE KEYS: `user/prompts/vault_refs.json` holds salted hashes of the vault's own piece keys (no names, no text). While locked, a NEW piece under such a key is refused in every writer: your `prompt_pieces create`, rename, import, trash restore, factory reset, first-run seeding. WHAT YOU SEE: "'emotions/x' belongs to a piece asleep in the locked vault — unlock it or pick another name". Pick another key; do not retry
- Move-in refuses when the vault already holds the name (never overwrites the vault's copy)
- A typed message carries the chat it was written in (`draft_chat`); written in a private chat and sent into a public one is refused (409 `private_draft`)
- Persona from a private chat (`/api/personas/from-chat`): `custom_context` is left out, the response lists it in `left_out`
- A sealed name never renders: chat sidebar, persona editor and trigger editors show `🗝 vault prompt (locked)` while keeping the stored value, so the chat heals on unlock. Setting a chat or persona to a sealed prompt is refused (409) without naming it

BACKUPS:
- Chat DB and vault file are both backed up — restore them together (the vault holds the chat data key)
- Backups made before a chat went private still hold its earlier plaintext history
- BACKUPS_ENCRYPT_LOCAL (default off, Settings > Backup): local backups sealed as .sapphirebak with the backup password; on + no password = no backup made. Backups sent to another machine (a satellite, an SSH host, offsite) always encrypted; a folder on this computer can opt out

OTHER DOORS:
- MCP server: ask/tell into a private chat refused ("is private; it does not take messages over MCP"); listen refused while the active chat is private and STT is cloud
- Notification rows never carry a chat name; private=True callers get a flash (toast, no stored row)
- AI_MODEL_SWITCH_RATCHET (Settings > Tools > AI Self-Management): switch_model only moves DOWN AI_MODEL_SWITCH_ROSTER (top = least private); 'auto' or off-roster current counts as the top rung; the user can still change models in the sidebar
