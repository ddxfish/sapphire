# Backups — automatic local backups, one-click restore, and optional encrypted offsite copies

Sapphire automatically backs up your data so you can recover from mistakes, corruption, or bad updates. Everything lives in **Settings > Backup**: create backups, watch their health, exclude what you don't need, and restore with one click.

## What it is

Backups are plain `.tar.gz` archives of the entire `user/` directory, written to `user_backups/` next to it (or any folder you pick — see [Where backups are stored](#where-backups-are-stored)). A scheduler creates them daily and rotates old ones out by tier; the Update button takes one automatically before pulling new code; and any backup — scheduled, manual, or a file you carried in from another machine — restores through the UI without touching a terminal.

One design line worth knowing: **local backups are plaintext by default.** They sit on the same disk as the live data, so encrypting them at rest protects little and costs you everything if you lose the password. Anything that *leaves* the machine — a device's SD card, a folder on another box, the offsite vault — is always encrypted first. You can turn encryption on for local backups too; see [Encryption](#encryption) below.

## Using it

### What's backed up

| Data | Location | In Backup |
|------|----------|-----------|
| Chat history | `user/history/` | Yes |
| Memory: the Mind (memories, self, entities, goals) and its Library | `user/memory/mind.db`, `user/memory/library.db` | Yes |
| Your entity templates | `user/mind_palace/templates/` | Yes |
| Chat documents' PDF originals | `user/documents/` | Yes |
| The old memory engine's databases, if you ran it (kept for the import; `knowledge.db` also holds chat documents) | `user/memory.db`, `user/knowledge.db`, `user/goals.db` | Yes |
| Prompts | `user/prompts/` | Yes |
| Personas | `user/personas/` | Yes |
| Toolsets | `user/toolsets/` | Yes |
| Spice sets | `user/spice_sets/` | Yes |
| Scheduled tasks | `user/continuity/` | Yes |
| Plugin settings | `user/webui/` | Yes |
| Plugin state | `user/plugin_state/` | Yes |
| User plugins | `user/plugins/` | Yes |
| User-created tools | `user/plugins/`, `user/tools/` (and any old loose files in `user/functions/`, which are kept but no longer loaded) | Yes |
| Hand-authored story packs | `user/story_presets/` | Yes |
| Settings | `user/settings.json` | Yes |
| SSL certs | `user/ssl/` | Yes |

Story journals and game saves live *inside* the chat database, so they ride along with `user/history/` — there's no separate saves folder any more.

### What's NOT backed up

| Data | Location | Why |
|------|----------|-----|
| API keys & credentials | `credentials.json` in the config folder (Linux `~/.config/sapphire/`, Windows `%APPDATA%\Sapphire\`, macOS `~/Library/Application Support/Sapphire/`) | Security — credentials are stored outside `user/` deliberately and are not in a backup. Beside it, `credentials.kept.json` holds what plugins and tasks keep secret: a key or token typed into a plugin's page, a Telegram bot token, WordPress application passwords, a webhook's secret, the phone rule's passphrase (each kept apart per install, so a copy of a data folder has its own). The file is readable by your user only (Linux and macOS). Account secrets (email and other account passwords, sign-in tokens, the backup password, a Bitcoin key) are scrambled with a key tied to this machine; LLM and service API keys, the SOCKS login and the Home Assistant token are stored as plain text in that file. |
| Browser plugin profiles | `user/browser/` | The browser plugin's live cookies, logins and history. Never backed up. A restore on this computer leaves them where they are; on another computer her browser starts logged out. |
| MCP inbound auth keys | `user/plugin_state/*_mcp_key.json` | Plaintext bearer keys for plugins exposing MCP servers. Re-issued from the plugin UI on restore. |
| MCP outbound bearer keys | `user/webui/plugins/mcp_client.json` | Plaintext `Authorization` headers for external MCP servers Sapphire connects to. Re-enter from the plugin's settings on restore. |
| Health-check API token | `user/sapphire-health.token` | Live credential — re-minted by the health script. |
| MCP bridge API token | `user/mcp-persona.token` | Live credential. After a restore, save a key to that file again (Settings > System > API Keys). |
| Downloaded models | `user/models/` | Rebuildable cache by contract — everything under it is re-downloaded on first use. Keeps backups from carrying hundreds of MB of model blobs. |
| Game files | `user/game-room/library/` | Files you uploaded for Game Room games from your own copies (a WAD, a ROM). A restore on this computer leaves them where they are. A backup restored on another computer does not bring them: keep the originals and upload them again. Your saves are in the chat database and are backed up. |
| What ComfyUI made | `user/comfyui/outputs/` | Pictures and videos from the ComfyUI plugin. One video can be larger than the rest of a backup, so they are left out unless you switch on **Include these in backups** in Settings > Plugins > ComfyUI. While they are out, a restore on this computer leaves them where they are, but no backup holds them: a lost disk or a restore on another computer loses them. Copy that folder yourself to keep it safe. Your workflows (`user/comfyui/workflows/`) are always backed up. |
| What other plugins made | a folder inside `user/<plugin>/` | A plugin that makes large files (the music video maker, a video avatar) can keep them out of backups the same way. Each such plugin has its own **Include in backups** switch in its settings, off by default. While it is off, a restore on this computer leaves those files where they are, but no backup holds them: copy the folder yourself to keep it safe. A plugin can only leave out a folder of its own, never your chats, memory or settings. |
| Backup files themselves | `user_backups/` | Backups don't back up other backups. |
| In-flight `.tmp` files + `.bad-*` quarantine files | various | Either half-written or corrupted-state forensics, not data. |
| Symlinks & hardlinks | various | Tar would store the target *path* (a private-location leak once backups go offsite) and they don't restore cleanly cross-platform. |

### Private chats in backups

Backups include both the chat database and the vault file (`user/prompts/prompt_vault.enc`), so a restore keeps working — but **restore them together**. The vault holds the key those encrypted chat rows were written with; pairing an old vault file with a newer chat database leaves them unreadable, and Sapphire refuses to mint a replacement key rather than orphan them silently.

Private (🔒) chats ride the archive as ciphertext, but backups taken **before** a chat went private still hold its earlier history in plaintext. Marking a chat private encrypts it from that moment on; nothing can rewrite copies that already left. See [PRIVACY.md](PRIVACY.md).

### Automatic backups

A scheduler runs daily at the hour you pick (`BACKUPS_HOUR`, default 3 AM local). A computer that was off or asleep at that hour is not skipped: when Sapphire starts and the newest backup is more than 26 hours old (or there is none), one runs five minutes later. Three tiers rotate automatically, plus two more that fill on their own:

| Tier | When created | Default retention |
|------|--------------|-------------------|
| **Daily** | Every day | 7 backups |
| **Weekly** | Every Sunday | 4 backups |
| **Monthly** | 1st of each month | 3 backups |
| **Manual** | When you click Backup Now (or via API) | 5 backups |
| **Update** | Automatically before every code update | 3 backups |

Older backups are deleted when a tier passes its retention limit. Setting a retention value to `0` **pauses** that tier — no new backups of that kind, and the existing ones are kept, never purged.

The nightly run also does database housekeeping first: an integrity check daily and a VACUUM weekly. If a database fails its integrity check, Sapphire writes a **corruption sentinel** to `user/health/` and *halts all backup creation and rotation* — a corrupt copy must never waterfall through the daily → weekly → monthly tiers and rotate out your last good backup. Fix or restore the database, then delete the `CORRUPT_*.flag` file to resume.

### Manual backups

Click **Backup Now** in Settings > Backup, or via API:

```bash
curl -k -X POST https://localhost:8073/api/backup/create \
  -H "Authorization: Bearer $SAPPHIRE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"type": "manual"}'
```

### Backup health

The top of Settings > Backup shows a health strip (backed by `GET /api/backup/health`). Green means healthy, with the newest backup's age and scheduler status. It warns loudly when something needs you:

- **Backups HALTED** — a corruption sentinel is active (with the flag filenames and how to clear them)
- The scheduler thread isn't running (scheduled backups won't fire until restart)
- The last scheduled run failed
- The newest backup is more than two days old
- No backups exist yet

### Excluding files & checking size

The **Exclude from backups** box takes one pattern per line and saves automatically. A bare folder name skips the whole subtree (`piper-voices`, `rag`); a `*` means "anything" (`*.log`, `history/*`). Your keys and passwords are not in a backup either way — the privacy floor above applies regardless of patterns. One file is always included whatever you type: `person-id.json`, the data folder's own id, which the encrypted store's entries for your plugins are filed under.

Click **Check size** for a live estimate of the uncompressed backup size with your patterns applied, plus a per-folder breakdown so you can see what's heavy. If the estimate crosses `BACKUPS_MAX_SIZE_WARN_MB` (default 500), the page flags it. The page also lists, as soon as you open it, what is left out right now and why. A finished backup says its size in the notification center: from 100 MB it names the largest folders in it, and from the warning size it is a warning.

If a pattern set would exclude *every* file, the backup refuses rather than writing a useless empty archive.

### Where backups are stored

```
sapphire/
  user/                  <-- your data (what gets backed up)
  user_backups/          <-- backup archives live here
    sapphire_2026-03-19_030000_daily.tar.gz
    sapphire_2026-03-16_120000_manual.tar.gz
    ...
```

For Docker installs, this maps to your `sapphire-backups/` volume.

**Pick your own folder.** `BACKUPS_DIR` (Settings > Backup) moves the whole folder: an absolute path (a second disk, a NAS mount, a USB stick) or one relative to the Sapphire folder; `~` expands. A folder inside `user/` is refused (backups would back up backups), and one that can't be written falls back to the default — the health strip at the top of the page always names the folder really in use.

**Where devices come from.** A satellite with a card, this computer with a folder (a USB stick, or a mounted NAS share, which is always sealed), or an SSH machine with a backup folder on its Backup tab (a Raspberry Pi, a server: `scp` carries the file, its `sha256sum` is checked). All of them appear in [Settings > Devices](DEVICES.md).

**Send to devices**, beside Backup Now, sends the newest backup to every device that holds backups right now, sealed first, and the line under it says who those devices are and how the last send went. The nightly run does the same on its own for every device that is online at the time. For a different rhythm per device — weekly to the card, nightly to a USB stick — make a **Device** task in Triggers > Scheduled ([Continuity](CONTINUITY.md)): pick the device, `storage`, `backup`, and a cron. No AI is involved.

**Open a backup without Sapphire.** Four small files sit beside the archives: `open-backup.sh` (Linux/macOS), `open-backup.bat` (Windows, double-click), `decrypt_backup.py` and a `README.txt`. Run the script, pick a backup, and it unpacks into a folder next to it — plain `.tar.gz` needs only `tar`; an encrypted `.sapphirebak` asks for your password and needs Python with `pip install cryptography`. Sapphire writes the same files onto every device and folder it backs up to, so a card pulled from a dead box restores on any PC.

You can download any backup from the list in Settings > Backup (or `GET /api/backup/download/{filename}`). Keep a copy off-machine — or let the [Remembrance plugin](#offsite-backups-remembrance-plugin) do it for you.

### Encryption

One **backup password** covers everything Sapphire seals: backups sent to devices and folders ([Device backups](DEVICES.md)), the offsite vault, and — if you turn it on — local backups. Set it in **Settings > Backup > Encryption**. It is stored scrambled in the config folder (machine-bound; `~/.config/sapphire/` on Linux), never inside a backup. **Write it down.** A sealed backup opens with this password and nothing else — not even us. On a new machine, restore-from-file asks for it.

**Encrypt local backups too** (`BACKUPS_ENCRYPT_LOCAL`, off by default) seals every new local backup as a `.sapphirebak` and keeps no plain copy. Turning it on goes through an I-UNDERSTAND confirmation. The one rule it enforces: *if encryption is on and no password is set, no backup is made* — never a plain one in its place. The health strip says so loudly, and the scheduled run publishes a health alert. Backups already in the folder stay as they are.

Everything that leaves the machine is encrypted whatever this switch says. There is no setting that sends plaintext to a device or the vault; only a folder on *this* machine (a USB stick) can opt out.

### Restoring — the one-click way

Restore happens in **Settings > Backup**, no terminal needed:

1. **From the backup list** — every backup row has a restore (↻) button. Or use **Restore from a file** at the bottom to upload a `.tar.gz` or `.sapphirebak` you carried in from another machine or downloaded from the offsite vault.
2. If the file is encrypted (`.sapphirebak`), Sapphire prompts for the backup password.
3. Confirm. Sapphire validates the archive (it must be a real backup rooted at `user/`), stages it, and restarts.
4. The actual swap happens **offline at boot**, before anything opens your data: the current `user/` is set aside as `user.old` and the backup takes its place. Then what a backup never holds (downloaded models, a plugin's media, your excluded folders, links, her browser's logins and this computer's tokens) is moved back from `user.old` into place, so a restore does not lose it. A folder the backup holds part of is merged: the backup's files are restored, and what it lacks is moved back. If anything goes wrong mid-swap, the restore rolls back and your existing data is left untouched. If Sapphire is stopped part way through the swap (a power cut, a kill), the next start finishes it from where it stopped.
5. When the page reconnects, a banner reports the outcome — restore complete (with the source named) or restore failed (with the reason, and your data untouched).

What the restore replaced stays in `user.old` until you delete it, and restoring twice in a row keeps the earlier one as `user.old.prev`. A restore that fails leaves both as they were. `user.old` is not a whole copy: the things no backup holds were moved back into `user/`. To go back by hand, stop Sapphire and copy the contents of `user.old` over `user/` (do not delete `user/` first, or you lose those). If the banner says something could not be put back, it is still in `user.old`: move it into `user/` before you delete `user.old`.

A restore never touches your login, API keys and passwords: they belong to the machine, not to the backup. (On the managed image the config folder sits inside the data folder; a backup leaves it out and a restore keeps the live one.) If you're restoring onto a *different* machine, re-enter them afterward: API keys in Settings, and each plugin's keys and tokens on that plugin's page. A Telegram bot shows "no token this computer can read" until you remove and re-add it; a webhook comes back **closed** (it refuses every caller) until you set a new secret on its task.

**In Docker** the in-app restore works only when the data folder is NOT itself the mounted volume. With the usual layout (a volume mounted at `/app/user`) a mounted folder cannot be swapped while the container runs: Sapphire says so when you click Restore, and you restore by hand with the container stopped (below).

### Download your keys

No backup holds your API keys and passwords, and the encrypted store they sit in opens on this computer only (its key is made from this machine's name and your OS user). If the computer dies, they are gone with it, a bitcoin wallet's key included. So keep your own copy: **Settings > Backup > Your keys and passwords > Download my keys**.

- It asks for your **login password** again, so a browser left open does not hand them out.
- You get one file with everything readable: LLM and service keys, mail, calendar and other accounts, wallets, the keys typed into plugin pages, webhook secrets, device passwords. A value Sapphire cannot read on this computer is named at the top of the file and marked where it sits, never left blank.
- **Passphrase (optional).** Left empty, the file is plain text (`sapphire-keys-<date>.json`): anyone who opens it reads every key. With a passphrase (10 characters or more) it is sealed (`sapphire-keys-<date>.sapphirekeys`) and opens with that passphrase: `python decrypt_backup.py sapphire-keys-<date>.sapphirekeys` (the script sits beside your backups and in Sapphire's `tools/` folder; it needs Python with the `cryptography` package, not Sapphire; a copy from before this feature does not know keys files, so take the current one). Make the passphrase long: whoever holds a sealed file can try passphrases for as long as they like. Write it down, nothing else opens the file.
- Nothing reads the file back in. On a new install you type the keys in again from it.
- Not in the file: your login password (only its hash is kept), API tokens (make new ones), and the things a backup already holds (see the next section).
- Download again after you add an account. Keep the file offline, and delete copies you no longer need.

Only a signed-in browser can do this. An API token is refused.

### What a backup can still let someone do

A backup is your data, so treat the file accordingly. Beyond chats and memories, it still holds a few things that work like keys:

- **Sign-in sessions and pairing identities:** Telegram session files (enough to act as that bot or account), the phone-pairing key, the TLS keys of the web UI and of worker doors, the keys worker doors gave their clients, and the plugin signing key. They stay in so that a restore does not make you pair everything again.
- **Secrets inside ordinary settings:** an auth header you gave an LLM provider under "extra headers", a password written into a server URL, and a remote speech server's pairing string.
- **Old archives:** a backup made before plugin keys moved to the encrypted store (before version 3) still holds those keys, webhook secrets and bot tokens in plain text. Deleting or re-encrypting old archives is up to you.
- **Old archives from the managed (hosted) image:** it keeps its config folder inside the data folder, and a backup made there before version 3 holds that folder: the keys and what unscrambles them. Newer backups leave it out. Restoring an old one does not put its keys or its password back: the live ones stay.

Turn on **Encrypt local backups** (below) if a backup file can end up somewhere you do not control.

### Restoring by hand (advanced / fallback)

If Sapphire won't start at all, the archives are standard tarballs and you can do the swap yourself:

```bash
# 1. Stop Sapphire (Ctrl+C, or: systemctl stop sapphire)
cd /path/to/sapphire

# 2. Move the current user directory aside
mv user user_broken

# 3. Extract the backup (creates a fresh user/)
tar -xzf user_backups/sapphire_2026-03-19_030000_daily.tar.gz

# 4. Start Sapphire
python main.py
```

For a **partial restore** — just one database or folder — extract individual paths:

```bash
tar -tzf user_backups/sapphire_2026-03-19_030000_daily.tar.gz   # list contents
tar -xzf user_backups/sapphire_2026-03-19_030000_daily.tar.gz user/history/
tar -xzf user_backups/sapphire_2026-03-19_030000_daily.tar.gz user/memory/mind.db
```

Docker, by hand (with the data folder mounted as a volume this is the way to restore):

```bash
docker compose down
mv sapphire-data sapphire-data-broken
mkdir sapphire-data
tar -xzf sapphire-backups/sapphire_2026-03-19_030000_daily.tar.gz -C sapphire-data --strip-components=1
# an image that keeps its config folder inside the data folder (the managed image): carry the login and keys over.
# A backup does not hold them, and without this the container comes up with its setup page open and no keys.
[ -d sapphire-data-broken/.config ] && cp -a sapphire-data-broken/.config sapphire-data/
docker compose up -d
```

### How backups stay durable

A few things make the behavior robust beyond "tar the directory":

- **Live databases are never tar'd directly.** Every SQLite database under `user/` is snapshotted through SQLite's own backup API — a consistent point-in-time copy that's safe even while chats are being written — and the snapshot rides into the archive at the live file's path, so restores stay transparent. `-wal`/`-shm` journal files are excluded; the snapshots are already complete. If a database can't be snapshotted, it's **omitted from that backup** rather than captured torn (watch the logs for a `DB snapshot failed ... DB will be OMITTED from this backup` line); the next run retries.
- **Atomic writes** — backups are written to a `.partial` file first and atomically renamed on success. A power loss mid-backup leaves a partial that's invisible to rotation; prior good backups are untouched.
- **0600 permissions** — the tarball is chmod'd user-only-readable before rename, since it contains plaintext data.
- **Health-check sentinel** — corrupt-DB integrity checks halt creation *and* rotation so a bad copy can't waterfall through the tiers.
- **Unreadable files are skipped, not fatal** — one locked file (Windows AV, an editor's exclusive lock) skips that file with a warning instead of aborting the whole backup.
- **Auto-vacuum after big deletes** — deleting a chat or pruning tool images incrementally shrinks the chat DB file, so backup sizes track actual content.

### Pre-update backups

The Dashboard's Update button automatically creates a backup before pulling new code — it lands in the **Update** tier. This one is held to a stricter standard: if any database is busy and can't be snapshotted, the backup is *refused* and the update stops, because an insurance snapshot missing your chat or knowledge database isn't insurance.

### Backup file format

```
sapphire_{date}_{time}_{type}.tar.gz
```

- **date**: `YYYY-MM-DD` · **time**: `HHMMSS` · **type**: `daily`, `weekly`, `monthly`, `manual`, or `pre_update` (listed under the Update tier)

Inside, everything is rooted at `user/`. Files ending in `.sapphirebak` are encrypted backups (shown with a 🔒 in the list) — Sapphire decrypts them on restore after asking for the password.

## Offsite backups (Remembrance plugin)

The **Remembrance** plugin (disabled by default) ships encrypted backups of `user/` to an offsite, zero-knowledge vault. This is where the encryption lives: everything that leaves the machine is encrypted *first*, on your machine, with a password only you know. The server stores ciphertext and can never read your data — and by the same token, **losing the password means the offsite backups are gone for good.** Write it down.

### Setup

1. Get a server URL, tenant ID, and API key from the vault owner.
2. Enable the plugin, then open **Settings > Plugins > Remembrance**: enter the server details → **Save** → **Test**.
3. Set your **backup password** in **Settings > Backup > Encryption** (one password for the vault, devices and local backups). Nothing uploads without it.

### Three ways to back up

- **Manual** — the "Back up now (offsite)" button on the plugin panel.
- **AI tool** — `remembrance_backup`: called with no comment it reports vault status; with a comment it creates and uploads a labeled backup (kept long-term).
- **Automatic** — with auto-backup on, it uploads once a day at your configured **Backup hour** (default 4). Cadence mirrors the local rhythm: monthly on the 1st, weekly on Sunday, daily otherwise.

### How it protects you

- Encryption is password-derived **AES-256-GCM** (scrypt key derivation) in a framed format — a multi-GB backup encrypts in flat memory, and any truncation or tampering fails loudly on decrypt. Encrypted files use the `.sapphirebak` extension.
- Every upload is preceded by a **ciphertext check** — the file must *not* open as a tar and must carry the encrypted-backup header. A plaintext slip blocks the upload and logs CRITICAL.
- Downloads are **sha256-verified** before decrypting.
- The API key and encryption password are stored scrambled in the config folder (`~/.config/sapphire/` on Linux) — never inside a backup.
- The plugin panel has its own **Offsite excludes** and size cap, layered on top of your local exclude patterns.

### Restoring from offsite

The plugin panel lists your vault backups, each with a restore (↻) button — enter the encryption password and Sapphire downloads, verifies, decrypts, and goes through the same restart-and-swap flow as a local restore (`user.old` rollback included).

**Disaster recovery without Sapphire:** `tools/decrypt_backup.py` is a standalone decryptor. Copy that one file anywhere with Python and the `cryptography` package (`pip install cryptography`), run it against your `.sapphirebak` with your password, and you get a normal `.tar.gz` back — then `tar -xzf` gives you `user/`. No running Sapphire required.

## Settings

| Key | Default | What it does | Where in UI |
|-----|---------|--------------|-------------|
| `BACKUPS_ENABLED` | `true` | Enable/disable automatic backups | Settings > Backup |
| `BACKUPS_HOUR` | `3` | Local hour (0–23) the daily scheduled run fires | Settings > Backup |
| `BACKUPS_KEEP_DAILY` | `7` | Daily backups to keep | Settings > Backup |
| `BACKUPS_KEEP_WEEKLY` | `4` | Weekly backups to keep | Settings > Backup |
| `BACKUPS_KEEP_MONTHLY` | `3` | Monthly backups to keep | Settings > Backup |
| `BACKUPS_KEEP_MANUAL` | `5` | Manual backups to keep | Settings > Backup |
| `BACKUPS_KEEP_UPDATE` | `3` | Pre-update backups to keep | settings.json / API only |
| `BACKUPS_EXCLUDE_PATTERNS` | (empty) | Glob patterns excluded from backups, one per line | Settings > Backup — "Exclude from backups" box |
| `BACKUPS_MAX_SIZE_WARN_MB` | `500` | A size check above this is flagged on the page; a finished backup file above it ends as a warning | Settings > Backup |
| `BACKUPS_DIR` | (empty) | Folder for local backups; empty = `user_backups/` | Settings > Backup |
| `BACKUPS_ENCRYPT_LOCAL` | `false` | Seal local backups with the backup password | Settings > Backup — Encryption box (I-UNDERSTAND gate) |

Any `KEEP` value set to `0` pauses that tier: nothing new is created, existing backups are kept.

## Quick Troubleshooting

**"Backups HALTED" in the health strip** — a database failed its integrity check and a corruption sentinel is protecting your last good backups. Fix or restore the affected DB, then delete the `CORRUPT_*.flag` file(s) in `user/health/` to resume.

**A backup is smaller than expected** — check your exclude patterns and the size breakdown (**Check size**), and remember `user/models/` is always excluded as rebuildable cache. Also scan the logs for `DB snapshot failed` — a busy database gets omitted from that backup and picked up next run.

**Restore failed banner after restart** — nothing was changed; your data was left untouched (or rolled back from `user.old`). The banner shows the reason. On Windows, a `PermissionError` usually means something held a file open under `user/` — close Explorer/editors and retry.

**A restore is refused: "Stop Sapphire completely and start it again"** — Sapphire was updated since it was last fully started. The part that applies a restore at boot (the runner) is still the version from before the update, and would swap your data by its older rules. Stop Sapphire (launcher Stop, or the service) and start it again, then restore.

**"This backup was made by a newer Sapphire"** — the backup is good, but the version that made it keeps the data in a form this version cannot open (a newer layout, or a newer data generation). It is refused before anything is staged; your data is untouched. Restore it with that newer version, or pick a backup this version made.

**"Wrong password or corrupted backup"** — the `.sapphirebak` password didn't match (or the file is damaged). There is no recovery path around the password — that's the zero-knowledge deal.

**Newest backup is days old / scheduler not running** — the health strip flags both. A dead scheduler thread needs a restart of Sapphire; a failed run shows the failing tier in the strip.

**Restored on a new machine and the AI has amnesia about API keys** — expected: credentials live outside `user/` and are not in the backup. Re-enter them in Settings, and each plugin's keys on its own page, from the file you made with [Download your keys](#download-your-keys) (see also [What a backup can still let someone do](#what-a-backup-can-still-let-someone-do)).

## See also

- [PRIVACY.md](PRIVACY.md) — what's plaintext where, private chats, the vault
- [DOCKER.md](DOCKER.md) — volumes and where backup files land in Docker
- [IMPORT-EXPORT.md](IMPORT-EXPORT.md) — moving individual data between machines without a full restore
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — general recovery

## Reference for AI

Local tar backups of user/ (plain by default, optionally sealed) with tiered rotation and a restore applied at the next boot. Settings tab: Backup.

YOU have no backup tool of your own. The user does it in Settings > Backup: **Backup Now** (a manual backup; the newest 5 are kept), ↻ on a row to restore, or **Restore from a file**. `remembrance_backup` is the OFFSITE copy only (Remembrance plugin, off by default): no comment = vault status, a comment = a labeled manual backup.

SETTINGS KEYS (defaults): BACKUPS_ENABLED=true, BACKUPS_HOUR=3, BACKUPS_KEEP_DAILY=7, BACKUPS_KEEP_WEEKLY=4, BACKUPS_KEEP_MONTHLY=3, BACKUPS_KEEP_MANUAL=5, BACKUPS_KEEP_UPDATE=3 (no UI field), BACKUPS_EXCLUDE_PATTERNS=[] (UI textarea, auto-saves), BACKUPS_MAX_SIZE_WARN_MB=500 (a finished backup of 100 MB or more names its largest folders in its notification; from this size the notification is a warning), BACKUPS_DIR="" (empty = user_backups/ beside user/; a folder inside user/ is refused), BACKUPS_ENCRYPT_LOCAL=false. KEEP<=0 pauses that tier.

WHAT IS IN ONE: user/ → sapphire_{YYYY-MM-DD}_{HHMMSS}_{type}.tar.gz (.sapphirebak when sealed, listed with 🔒); types daily/weekly/monthly/manual/pre_update. Databases are snapshotted, never copied live; one that is busy is OMITTED from that backup (log "DB snapshot failed … OMITTED") and caught next run.
NEVER IN ONE: credentials (API keys, passwords, and what plugins and tasks keep secret: plugin keys and tokens, webhook secrets; they live in the encrypted store in the config folder outside user/, filed per install under the id in user/person-id.json, which IS always in a backup), user/.rollback/ and user/.restore/ (the way back's own folder: the copy a later move makes, the hold on updates; a restore keeps them in place), user/models/ (re-downloaded), user/browser/ (browser logins: a restore starts her browser logged out), user/game-room/library/ (uploaded game files), user/comfyui/outputs/ unless the ComfyUI plugin's switch is on, any media folder a plugin declares in its manifest (`capabilities.backup_media`: a folder inside user/<plugin>/, out until that plugin's own setting is on), MCP keys, the health token, the MCP bridge token (user/mcp-persona.token), symlinks. WHAT A BACKUP DOES NOT HOLD, A RESTORE DOES NOT TOUCH (same computer): the restore request lists those folders and files by the backup's own rule (`core/restore.left_out_now`) and they are moved back into place after the swap (`_keep_in_place`); a FOLDER both hold is merged, a FILE both hold is restored from the archive and the newer copy stays in user.old (`left`); links stay too; half-written (.tmp) files are not kept; a store set aside as damaged (`x.bad-<stamp>`: a plugin's state, plugins.json, tasks.json, the vault) IS in a backup when it was set aside since 2.18 first ran here (it is the only whole copy of that store, and follows the rule of the file it was); one set aside BEFORE stays out (it can hold keys and tokens from when those were kept in user/) and stays in place across a restore; what could not be moved is named (`not_kept`) and is still in user.old; a keep step cut short by a stop is finished at the next start (`user_restore/pending_keep.json`). user.old is therefore NOT a whole copy of the old folder: going back by hand = copy its contents over user/, never replace user/ with it.
STILL IN ONE (treat the file like keys): Telegram session files, phone-pairing and TLS keys, the plugin signing key, an MCP server's API key or token typed into the MCP client (kept in its settings file, not yet in the encrypted store); a secret written into an ordinary setting (an LLM provider's extra headers, a URL with a password, the speech server's pairing string); archives from before version 3 hold plugin keys, bot tokens and webhook secrets in plain text; an archive made on the managed image before version 3 also holds its config folder (keys + the salt); newer ones leave user/.config out, and a restore always keeps the live user/.config (login, keys), whatever the archive holds.

THE USER'S OWN COPY OF THE KEYS: Settings > Backup > "Download my keys" (browser only; asks the login password again). One readable file of everything the store holds; an optional passphrase of 10+ characters seals it (.sapphirekeys, opened with decrypt_backup.py; only as strong as the passphrase is long). Nothing reads it back in: keys are typed again on a new install. YOU cannot make or read this file. Suggest it when the user sets up a new key, moves computers or asks how to keep keys safe.

WHEN: daily at BACKUPS_HOUR; and 5 minutes after start when the newest backup is older than 26 h (a machine that was off at 3 AM). A database check runs first every day (VACUUM on Sundays).

ENCRYPTION: one backup password (Settings > Backup > Encryption), stored scrambled on this machine, never inside a backup. A backup sent to another machine (a satellite's card, an SSH host, the offsite vault) is always sealed; a folder on this computer set up as a backup device can opt out. BACKUPS_ENCRYPT_LOCAL on + no password = NO backup is made (never a plain one in its place). A lost password = those backups cannot be opened, by anyone. Standalone recovery: tools/decrypt_backup.py (python + the cryptography package + the password).

RESTORE: ↻ or an uploaded .tar.gz / .sapphirebak → checked, staged, Sapphire restarts → at boot user/ becomes user.old (the one before it: user.old.prev) and the backup takes its place. A failed restore rolls back and keeps the current user/ and both rollback points. A swap that was stopped part way (power cut, kill) is finished at the next start from its journal (`user_restore/swap.json`), never applied again from the top. If the swap fails AND the data folder cannot be put back under its name, it stays whole as user.old, Sapphire does not start on an empty folder (console: "set aside as user.old"), and the next start goes on from the journal. Refused with "stop Sapphire completely and start it again" when the runner is still the version from before an update (it applies the restore with the code it started with). A banner says how it went. An archive says what made it (user/.stamp.json and user/.layout.json ride inside): one from a newer layout or a higher data generation is refused before staging ("made by a newer Sapphire", HTTP 409); a higher version alone restores.

FIXES: "Backups HALTED" = a database failed its daily check → fix or restore it, then delete the user/health/CORRUPT_*.flag file(s); nothing is backed up until then · "Wrong password or corrupted backup" = no way around it · a backup smaller than expected = your exclude patterns, the never-in-one list, or an omitted busy database · restored on another machine and the API keys are gone = expected, credentials never ride a backup · more: section='Quick Troubleshooting'. Routes: API.md (Backup).

OFFSITE (plugin remembrance): zero-knowledge AES-256-GCM, .sapphirebak. One run a day at offsite_cron_hour (default 4) when auto is on; cadence monthly (1st) / weekly (Sun) / daily; cap offsite_max_mb=2048. Every upload is checked to be ciphertext first; downloads are sha256-verified. A failure is shown to the user, success is silent.
