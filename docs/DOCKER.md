# Docker Installation

## What is Docker?

This is for beginners, by request. Advanced users just skip this.

Docker runs Sapphire in an isolated container — think of it as a lightweight virtual computer inside your computer. The container has its own operating system, Python, and all of Sapphire's dependencies pre-installed. Your data (chats, memories, settings) is stored on your real filesystem, not inside the container. When Sapphire updates, you delete the old container and create a new one — your data stays exactly where it is, untouched. Nothing critical lives inside the container. It's disposable by design.

Docker works in **layers** — the base system, Python packages, AI models, and Sapphire's code are stacked on top of each other. When you update, only the layers that changed get re-downloaded (usually just the code layer, which is tiny). The 700MB of AI models don't re-download every time.

## Why Docker?

- **Can't break your system** — Sapphire runs in its own sandbox. Bad plugins, shell commands gone wrong, experiments — they only affect the container, not your machine
- **No dependency hell** — No conda, no pip conflicts, no "works on my machine." Everything is pre-configured
- **One command install** — Pull and run. That's it
- **Clean uninstall** — Remove the container and your system is exactly how it was before
- **Built-in command line** — The container includes a full Linux environment with standard tools (curl, grep and the like; git on the CPU image only) that Sapphire's shell plugin can use safely

---

## Quick Start (CPU)

### 1. Install Docker

- **Windows/Mac**: Install [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- **Linux**: Install [Docker Engine](https://docs.docker.com/engine/install/)

> The CPU image is built for both `amd64` (Intel/AMD) and `arm64`, so Apple Silicon Macs and ARM64 Linux servers run it natively — nothing extra to set. Docker picks the right one for your machine.

### 2. Create a directory and download the compose file

#### Linux / Mac (Terminal)

```bash
mkdir ~/sapphire && cd ~/sapphire
curl -fsSL https://raw.githubusercontent.com/ddxfish/sapphire/main/docker-compose.yml -o docker-compose.yml
mkdir -p sapphire-data sapphire-backups sapphire-config
```

#### Windows (PowerShell)

```powershell
mkdir $HOME\sapphire; cd $HOME\sapphire
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/ddxfish/sapphire/main/docker-compose.yml" -OutFile "docker-compose.yml"
mkdir sapphire-data, sapphire-backups, sapphire-config
```

> **Windows note**: Use PowerShell (not cmd.exe). Right-click Start → "Windows PowerShell" or search for "PowerShell."

### 3. Edit your settings (optional)

Open `docker-compose.yml` in any text editor and set:
- **Timezone** — Change `America/New_York` to yours ([timezone list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones))
- **API keys** — Uncomment and fill in whichever LLM provider you use (Claude, OpenAI, etc.)

### 4. Start Sapphire

```bash
docker compose up -d
```

### 5. Open the web UI

Go to **https://localhost:8073** in your browser and complete the setup wizard.

> **Note**: You'll see a browser security warning about the self-signed certificate. This is normal — click "Advanced" → "Proceed" to continue.

> **Permissions note (Linux only)**: If you skipped step 2's `mkdir` commands, Docker creates the data directories as root. Sapphire runs inside the container as user id 1000, so the folders must belong to that id (on most desktops that is you; on a server where you work as root it is not). Sapphire then does not start and says so: in `docker compose logs`, and on a page at **http://localhost:8073** (plain `http`: there is no certificate yet). Fix with: `sudo chown -R 1000:1000 ~/sapphire/sapphire-data ~/sapphire/sapphire-backups ~/sapphire/sapphire-config`, then `docker compose restart`.

---

## What's in the image

Voice works out of the box: Kokoro TTS, Faster Whisper STT and the Nomic embedding model are baked in and pre-downloaded, so first start doesn't wait on downloads. Use the browser mic — **wake word is not included**, since a container has no microphone of its own.

These work in the container too, once you configure them: the **Telegram** and **MCP** plugins, **EPUB files** in the Library, **HEIC/HEIF photos** (the iPhone default), and **SOCKS proxy** routing for the LLM lane. Their packages ship in the image.

Two things to know:

- **MCP servers**: HTTP servers work. `stdio` servers only work if the program they launch is inside the container — there is no Node.js/`npx` in the image, so `npx`-based servers need their own image.
- **Plugins that need extra pip packages**: the **Install** button in Settings > Plugins works, and the plugin loads at once. The packages land inside the container (in its home folder), not in the image or in your data folders, so a new container starts without them: after `docker compose pull` (or `down` and `up`), press Install again. To keep them for good, build your own image with the extra packages added.

---

## GPU Support (NVIDIA only)

If you have an NVIDIA GPU and want faster voice processing:

### Prerequisites
- NVIDIA GPU drivers installed
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) installed
- An `amd64` (Intel/AMD) host — unlike the CPU image, the GPU image is built for `amd64` only

### Use the GPU image

Edit `docker-compose.yml` and change the image line:

```yaml
image: ghcr.io/ddxfish/sapphire:gpu
```

Add GPU access under the service:

```yaml
services:
  sapphire:
    image: ghcr.io/ddxfish/sapphire:gpu
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
```

Then restart:

```bash
docker compose down
docker compose up -d
```

Kokoro TTS and Faster Whisper STT will automatically use the GPU. No settings changes needed.

---

## Common Commands

| What you want | Command |
|---|---|
| Start Sapphire | `docker compose up -d` |
| Stop Sapphire | `docker compose down` |
| View logs | `docker compose logs -f` |
| Restart | `docker compose restart` |

---

## Updating

When a new version is available:

```bash
docker compose down
docker compose pull
docker compose up -d
```

That's it. Your data in `sapphire-data/`, `sapphire-backups/`, and `sapphire-config/` is untouched. Only the container (code + models) gets replaced.

---

## Uninstalling

Remove the container and its image (use `:gpu` if that's the tag you run):

```bash
docker compose down
docker rmi ghcr.io/ddxfish/sapphire:latest
```

Your data stays in `sapphire-data/`, `sapphire-backups/`, and `sapphire-config/`, ready for a reinstall.

### Remove your data too

Delete the data directories as well — chats, memories, backups, password and API keys all go:

**Linux / Mac:**
```bash
rm -rf sapphire-data sapphire-backups sapphire-config
```

**Windows (PowerShell):**
```powershell
Remove-Item -Recurse -Force sapphire-data, sapphire-backups, sapphire-config
```

---

## Where is my data?

Everything is stored in plain folders next to your `docker-compose.yml`:

```
sapphire/                         ← ~/sapphire (Linux/Mac) or %USERPROFILE%\sapphire (Windows)
├── docker-compose.yml            ← Configuration
├── sapphire-data/                ← Chats, memories, settings, plugins
│   ├── settings.json
│   ├── history/
│   ├── memory/mind.db            ← Mind Palace memory
│   └── ...
├── sapphire-backups/             ← Automatic backups
└── sapphire-config/              ← Credentials and secrets
```

These are normal folders on your machine. You can browse them, back them up, or move them to another computer.

To restore a backup from `sapphire-backups/`: with the data folder mounted as a volume (the layout above), the one-click restore in **Settings > Backup** cannot swap a mounted folder and says so; restore by hand with the container stopped, as shown under "Restoring by hand" in [BACKUPS.md](BACKUPS.md).

---

## Using LM Studio (Local LLM)

If you run [LM Studio](https://lmstudio.ai/) on your host machine, Sapphire in Docker can connect to it.

Edit `docker-compose.yml` and uncomment the appropriate line:

```yaml
# Docker Desktop (Mac/Windows):
LMSTUDIO_BASE_URL: "http://host.docker.internal:1234/v1"

# Linux Docker:
LMSTUDIO_BASE_URL: "http://172.17.0.1:1234/v1"
```

Make sure LM Studio's server is running and set to allow network connections.

---

## Environment overrides

These variables, set under `environment:` in `docker-compose.yml`, **win over the web UI** — they're re-applied every boot, so a change made in Settings reverts on the next start while the variable is set:

| Variable | Sets |
|---|---|
| `STT_PROVIDER`, `TTS_PROVIDER`, `EMBEDDING_PROVIDER` | Voice and embedding providers (`none` turns one off) |
| `WEB_UI_HOST`, `WEB_UI_PORT` | Where the web server listens inside the container (the image sets `0.0.0.0` / `8073`) |
| `WAKE_WORD_ENABLED` | Wake word on/off (`true`/`false`) |
| `LMSTUDIO_BASE_URL` | The LM Studio provider's URL |

API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`) work the other way round: a key saved in Settings wins, the variable is the fallback. `TZ` sets the timezone.

---

## Troubleshooting

**"Permission denied" on data directories (Linux)**
```bash
mkdir -p sapphire-data sapphire-backups sapphire-config
```
Create the directories before first run so they're owned by your user, not root. If they already exist as root, or you run Docker as root or as a user whose id is not 1000: `sudo chown -R 1000:1000 sapphire-data sapphire-backups sapphire-config`, then `docker compose restart` (the container runs as user id 1000). A data folder it cannot write is a start that is refused: the container stays up, reads as *unhealthy*, and says "Sapphire cannot make files in its data folder" with the two user ids and this same command, in `docker compose logs` and on a page at `http://localhost:8073` (plain `http` when no certificate was ever made). This doesn't apply to Windows/Mac — Docker Desktop handles permissions automatically.

**Browser shows "connection refused"**
Sapphire takes 30-60 seconds to start on first run (loading AI models). Check progress with `docker compose logs -f`.

**TTS occasionally fails**
The TTS engine has automatic retry with backoff. If a single message fails, regenerate it — subsequent attempts usually succeed immediately. This is more common on CPU than GPU.

**The page says "Sapphire is not starting"**
Sapphire refused to start and is telling you why on the page itself (the same words are in `docker compose logs`). The container stays up and reads as *unhealthy* instead of restarting for ever. When the page says it **cannot make files in its data folder**, see "Permission denied" above. The other usual reason: the data folder (`./sapphire-data`) was last used by a newer Sapphire image than the one now running, which keeps its files in a form this one cannot read. Nothing in the folder was changed. Put the newer image back (`docker compose pull && docker compose up -d` with the newer tag), or restore a backup made by this version.

When the page says the folder was **moved to a newer layout**, you can also come back to this older image for good. With the older image's tag in your compose file:

```bash
docker compose stop
docker compose run --rm sapphire python tools/rollback.py
docker compose up -d
```

The tool checks the copy the newer version kept of your folder as it was, says what comes back and what does not (anything made since the move is kept in `sapphire-data/.rollback/after-<date>/`, not merged), and asks before anything changes. The next start puts the folder back. The data folder itself is never renamed, so this works on a mounted volume. More under "moved to a newer layout" in [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

**Container keeps restarting**
Check the logs for errors: `docker compose logs --tail 50`. Common causes:
- Missing API keys (configure in docker-compose.yml or via the web UI)
- Port 8073 already in use (change the port mapping in docker-compose.yml: `"8074:8073"`)

## Reference for AI

Docker install: image built from repo Dockerfile, CMD = main.py supervisor. Tags: latest/cpu = amd64 + arm64 (Apple Silicon native), gpu = amd64 only. Deps = install/requirements-minimal + -tts + -stt (no wakeword: no container mic) + onnxruntime/transformers/huggingface_hub; Kokoro, Whisper base.en and Nomic pre-baked under HF_HOME=/app/models. Telegram/MCP/EPUB/HEIC/SOCKS deps are in minimal, so those plugins run; MCP stdio needs its binary in the image (no Node/npx), HTTP MCP works; the plugin Install button works inside the container: pip falls back to the user site folder (~/.local, system Python as non-root), core/extras.py adds that folder to the running process's path so the plugin loads without a restart, and the job's last line says the packages live in the CONTAINER (gone in a new one: after `docker compose pull` or down/up, Install again). Port 8073, HEALTHCHECK curls https://localhost:8073/api/health. A REFUSED start (exit 44: a data folder a newer Sapphire moved or keeps in a newer form, a data folder that cannot be written (mounts Docker made as root: core/paths.py unwritable, words name both user ids and the chown line), or a config that cannot work) does not end the container: the runner serves one page with the reason on the web port (503 on every path, JSON on /api/*, TLS when user/ssl holds the certificate), so the health check reads unhealthy and nothing restart-loops (core/refusal_page.py). A folder a newer image MOVED (user/.layout.json layout 3) is taken back by `docker compose run --rm sapphire python tools/rollback.py` then a start (core/rollback.py: go-ahead good 1 h, copy verified by sha256, swap inside user/ so the mount is never renamed, newer tree kept in user/.rollback/after-<stamp>/, updates on hold). docker-compose bind-mounts three folders beside it: ./sapphire-data → /app/user, ./sapphire-backups → /app/user_backups, ./sapphire-config → /home/sapphire/.config/sapphire (secret_key password hash + credentials.json API keys); TZ + API-key + LMSTUDIO env vars pass through; extra_hosts maps host LLM servers. Env overrides WIN over the UI every boot: STT_PROVIDER, TTS_PROVIDER, EMBEDDING_PROVIDER, WEB_UI_HOST, WEB_UI_PORT, WAKE_WORD_ENABLED, LMSTUDIO_BASE_URL; API-key env vars are only the fallback behind a key saved in Settings. Docker sets SAPPHIRE_DOCKER only (not managed: no `validated` plugin tier). In-app Settings > Backup restore is REFUSED when user/ is a mounted volume (the compose layout above: a mount cannot be swapped; restore by hand with the container stopped, BACKUPS.md "Restoring by hand"); it works only where user/ is a plain folder inside the container. Data path answers: user/ rides the mounted volume — container replacement never loses it.
