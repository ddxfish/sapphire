# Installation

## Requirements

- Ubuntu 22.04+ or Windows 10 (1809+) / 11
- Python 3.11+
- 16GB+ system RAM
- (recommended) Nvidia GPU for TTS/STT

One Sapphire runs per `user/` folder: starting a second copy on the same folder stops at once with "Another Sapphire is already running on this user/". Two installs need two folders and two `WEB_UI_PORT`s; they share the config directory, so the same login password and API keys.

---

## Easiest: Sapphire Launcher (Windows & Linux)

A single-file GUI that installs and manages everything — no terminal needed. It sets up Git, Miniconda, a dedicated Python environment, clones Sapphire, and installs all dependencies. It also updates, launches, switches between Stable and Development branches, sets up autostart, troubleshoots, and uninstalls.

1. Download from [Sapphire Launcher releases](https://github.com/ddxfish/sapphire-launcher/releases):
   - **Windows**: `sapphire-launcher.exe` (Windows 10 1809+ or 11)
   - **Linux**: `Sapphire_Launcher-x86_64.AppImage` (`chmod +x` it first, then double-click)
2. Run it, click **Scan System** to see what's already installed, then **Go** to install anything missing
3. Click **Launch**, then **Open Browser**

The launcher can also install and run a local LLM for you (its LLM tab). Sapphire finds that model by herself: on a fresh install it becomes her first choice, with nothing to configure.

If you use the launcher, you're done — skip to [First Run](#first-run) step 2. The rest of this page is the manual path: same result, done by hand.

---

## Prerequisites

### Linux

```bash
sudo apt update
sudo apt install libportaudio2 python3-dev git
```

**Install Miniconda:**

```bash
wget https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh
bash Miniconda3-latest-Linux-x86_64.sh -b
~/miniconda3/bin/conda init
```

Close and reopen your terminal, then accept conda's Terms of Service (see [below](#accept-condas-terms-of-service-both-os)).

### Windows

Open PowerShell as Administrator:

```powershell
winget install Anaconda.Miniconda3
winget install Git.Git
& "$env:USERPROFILE\miniconda3\condabin\conda.bat" init powershell
& "$env:USERPROFILE\miniconda3\condabin\conda.bat" init cmd.exe
```

The two `init` lines put `conda` on your path: without them a new window does not know the command. Or download Miniconda manually from [miniconda.io](https://docs.conda.io/en/latest/miniconda.html)

Close and reopen PowerShell.

### Accept conda's Terms of Service (both OS)

In the new terminal, once. Since July 2025 conda refuses to create an environment until this is done:

```bash
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/main
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/r
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/msys2
```

> **Why Git?** Cloning Sapphire, and plugins whose dependencies install straight from a git commit — the Discord plugin's `py-cord` is pinned that way, so `git` has to stay on your PATH for it to install. If you ever installed `discord.py`, run `pip uninstall discord.py` first: it claims the same `discord` import name and breaks py-cord.

---

## Python Environment

Sapphire requires Python 3.11 with specific package versions for GPU acceleration and audio processing. Conda pins Python exactly and handles complex dependencies automatically. Venv can work but requires manually installing Python 3.11 system-wide first, which varies by distro and often conflicts with system Python.

```bash
conda create -n sapphire python=3.11 -y
conda activate sapphire
```

---

## Install Sapphire

### Quick Start (Recommended)

Installs everything including TTS, STT, and wake word detection:

```bash
git clone https://github.com/ddxfish/sapphire.git
cd sapphire
pip install -r requirements.txt
```

> **Windows with an NVIDIA GPU:** the default `torch` from PyPI has no CUDA, so voice would run on the CPU. Easiest: the top of Settings > TTS and Settings > STT offers **Install GPU torch and restart**, which picks the right wheel for your card and installs it on the restart, before Sapphire boots. By hand, in the same env: `pip install torch --index-url https://download.pytorch.org/whl/cu128` (GTX 10-series or older: `cu126`). On Linux the `torch` from PyPI already runs Kokoro on the card. Whisper needs one more download for the card (about 550 MB, CUDA 12 libraries): Settings > STT offers **Install Whisper GPU support**; until then her ears run on the processor. Details: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#voice-runs-on-the-cpu-gpu-found-torch-cannot-use-it).

### Minimal Install

For a lighter footprint without voice features:

```bash
git clone https://github.com/ddxfish/sapphire.git
cd sapphire
pip install -r install/requirements-minimal.txt
```

Then add features as needed:

```bash
# Claude Code agents: the Claude Agent SDK (~250 MB) is installed from Settings → Plugins → Claude Code
# (Install on the card, or the prompt when you enable the plugin) — nothing to pip here

# TTS (Kokoro voice synthesis)
pip install -r install/requirements-tts.txt

# STT (Faster Whisper transcription)
pip install -r install/requirements-stt.txt

# Wakeword (OpenWakeWord detection)
pip install -r install/requirements-wakeword.txt

# Flashing ESP32 boards from Sapphire's own computer (System > Devices > + Add Satellite > Dev board)
# Not needed to flash from the browser (Chrome/Edge): that lane has no dependency.
# Skip it: the Devices page offers to install this set the first time it is needed.
pip install -r install/requirements-flash.txt
```

Enable each in Settings after installing. The setup wizard also offers to install a missing voice set (TTS, STT, wake word) for you, no restart needed.

> **Note:** TTS, STT and wake word are the *only* difference from the full install. Two sets stay outside `requirements.txt` on purpose and install on demand from the page that needs them: `requirements-flash.txt` (board flashing) and `requirements-whisper-gpu.txt` (Linux Whisper GPU support, offered on Settings > STT). The minimal set already includes everything else — the dependencies for the Telegram and MCP plugins, EPUB and HEIC/iPhone files in the Library, and SOCKS proxy support for the LLM lane (see [NETWORK.md](NETWORK.md)).

---

## LLM Backend

Sapphire needs an LLM to talk to. The setup wizard configures this on first run.

### Option A: Local LLM (Private, Free)

Run AI models on your own hardware. No data leaves your machine.

1. Install [LM Studio](https://lmstudio.ai/)
2. Download a model (Qwen3 8B is a good start)
3. Go to Developer tab, enable "Local Server"
4. Sapphire connects to `http://127.0.0.1:1234/v1` by default

**Recommended local models:**

| Model | Strengths | Weaknesses |
|-------|-----------|------------|
| Qwen3 8B | Function calling, small | Weak stories |
| Qwen3 30B A3B | Balanced, fast | Medium RAM |
| QWQ 32B | Passionate storytelling | Bad at tools |
| Llama 3.1 | Fast output | Poor tools |

### Option B: Cloud LLM (Powerful, Not Private)

Use cloud APIs for stronger models. Your conversations go to external servers.

| Provider | Strengths | Get API Key |
|----------|-----------|-------------|
| Claude (Anthropic) | Complex tasks, conversation | [console.anthropic.com](https://console.anthropic.com/) |
| OpenAI | GPT models, well-supported | [platform.openai.com](https://platform.openai.com/) |
| Gemini (Google) | Fast, multimodal | [aistudio.google.com](https://aistudio.google.com/) |

Set your API key via environment variable or in the setup wizard:
- `ANTHROPIC_API_KEY` for Claude
- `OPENAI_API_KEY` for OpenAI
- `GOOGLE_API_KEY` for Gemini

Sapphire automatically falls back between enabled providers if one fails.

---

## First Run

```bash
python main.py
```

1. Open https://localhost:8073. Your browser warns about the certificate, because Sapphire makes her own: choose Advanced → Proceed, once.
2. Create a password (secures web UI and API)
3. Complete the setup wizard: **Easy** (one page, picked for this computer) or **Advanced** (step by step: you, LLM, voice, audio)
4. Send a test message

The first run downloads her voice, her ears and her memory model (a few hundred MB). Each shows its progress in the notification center (the bell), and a download that stops moving says why.

Sapphire creates `user/` directory with your settings and data. Run once before customizing.

### Change or reset the password

- **Change it** in Settings › System › Login Password. Enter the current one, pick a new one (10+ characters). The tab you did it from stays logged in; every other device and browser is asked to log in again once.
- **Forgot it?** Stop Sapphire, delete the `secret_key` file from the config directory, start again — you get the setup page back. Config directory: Linux `~/.config/sapphire/` (or `$XDG_CONFIG_HOME/sapphire` when that is set), macOS `~/Library/Application Support/Sapphire/`, Windows `%APPDATA%\Sapphire\`.

---

## Update Sapphire

Preserves your `user/` directory. Safe unless you modified core files.

```bash
cd sapphire
git pull
pip install -r requirements.txt
```

Launcher users: the **Update** button does both steps (and auto-stashes local changes on dirty repos).

> **Don't force-upgrade the LLM SDKs.** `requirements.txt` caps `openai<3`, `anthropic<1` and `mcp<2` — Sapphire hasn't been ported to those majors (anthropic 1.0 removed the temperature/top_p/top_k arguments, which breaks every call through the Anthropic-compatible provider; the native Claude provider is unaffected). Installing from the requirements file respects the caps; `pip install --upgrade openai anthropic mcp` steps over them. Installs that already work aren't affected — neither `git pull` + the line above nor the in-app updater upgrades a package that's already satisfied.

## Upgrading from 1.x to 2.0

Version 2.0 has new dependencies that require a fresh conda environment. Your `user/` directory is preserved.

```bash
conda deactivate
conda remove -n sapphire --all -y
conda create -n sapphire python=3.11 -y
conda activate sapphire
cd sapphire
git pull
pip install -r requirements.txt
```

## Uninstall

Remove the conda environment and optionally the project folder:

```bash
conda deactivate
conda remove -n sapphire --all -y
```

Delete the `sapphire/` folder to remove everything. Your `user/` directory inside it contains all settings and data — back it up first if needed.

---

## Running as Service (Linux)

```bash
mkdir -p ~/.config/systemd/user
vim ~/.config/systemd/user/sapphire.service
```

```ini
[Unit]
Description=Sapphire User Service
After=pipewire.service
Wants=pipewire.service

[Service]
Type=simple
# Change YOURUSERNAME to your username
WorkingDirectory=/home/YOURUSERNAME/sapphire
StandardOutput=journal
StandardError=journal

# API keys for cloud LLM providers (uncomment and set if using)
#Environment="ANTHROPIC_API_KEY=sk-ant-your-key-here"
#Environment="OPENAI_API_KEY=sk-your-key-here"
#Environment="FIREWORKS_API_KEY=fw_your-key-here"

# SOCKS proxy credentials (uncomment if using)
#Environment="SAPPHIRE_SOCKS_USERNAME=abc"
#Environment="SAPPHIRE_SOCKS_PASSWORD=123"

Environment="PYTHONUNBUFFERED=1"
# Change YOURUSERNAME twice here
ExecStart=/bin/bash -c 'source /home/YOURUSERNAME/miniconda3/etc/profile.d/conda.sh && conda activate sapphire && python3 /home/YOURUSERNAME/sapphire/main.py'
Restart=on-failure
RestartSec=90
# 43 = another Sapphire (or another program) has the port; 44 = a config error (web host,
# port or certificate) or a data folder this version cannot use (moved by a newer version,
# or not writable). Restarting can't fix either, so systemd must not loop on them.
RestartPreventExitStatus=43 44

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable sapphire
systemctl --user start sapphire
journalctl --user -u sapphire -f
```

---

## Making It Yours

At this point, try Sapphire. If you want to make it yours, continue with [QUICK-START.md](QUICK-START.md)

---

## Reference for AI

Help users install Sapphire.

EASIEST PATH — SAPPHIRE LAUNCHER (Windows & Linux):
- Single-file GUI installer/manager: https://github.com/ddxfish/sapphire-launcher/releases
- Windows: sapphire-launcher.exe (Win 10 1809+/11). Linux: Sapphire_Launcher-x86_64.AppImage (chmod +x first)
- Installs Git, Miniconda, conda env, clones repo, installs deps. Also: update, launch, branch switch (main/dev), autostart, troubleshoot tab, uninstall
- Recommend this to non-terminal users before the manual steps below

REQUIREMENTS:
- Ubuntu 22.04+ or Windows 10 (1809+) / 11
- Python 3.11+ (conda recommended, pins version easily)
- 16GB+ RAM
- Optional: Nvidia GPU for TTS/STT
- One Sapphire per user/ folder (second start exits 43 "Another Sapphire is already running on this user/"); two installs = two folders + two WEB_UI_PORTs, shared config dir (same password, API keys)

LINUX PREREQS:
```
sudo apt install libportaudio2 git
wget https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh
bash Miniconda3-latest-Linux-x86_64.sh -b && ~/miniconda3/bin/conda init
# reopen terminal
```

WINDOWS PREREQS:
```
winget install Anaconda.Miniconda3
winget install Git.Git
& "$env:USERPROFILE\miniconda3\condabin\conda.bat" init powershell   (then the same with: init cmd.exe)
# reopen PowerShell
```

CONDA TERMS OF SERVICE (both OS, once, or `conda create` refuses):
```
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/main
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/r
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/msys2
```

INSTALL (both OS):
```
conda create -n sapphire python=3.11 -y && conda activate sapphire
git clone https://github.com/ddxfish/sapphire.git && cd sapphire
pip install -r requirements.txt
python main.py
```

MINIMAL INSTALL (no voice features):
```
pip install -r install/requirements-minimal.txt
# Then add: install/requirements-tts.txt, install/requirements-stt.txt, install/requirements-wakeword.txt as needed
```
Minimal = the full set minus the voice packages, nothing else (Telegram, MCP, EPUB, HEIC, httpx[socks], tzlocal all included). A test enforces root requirements.txt == union of install/ minimal + tts + stt + wakeword. On-demand sets outside root by design (core/extras.py): requirements-flash.txt (board flashing, offered by Devices), requirements-whisper-gpu.txt (Linux Whisper cuBLAS, offered on Settings > STT). The setup wizard's Voice step installs a missing tts/stt/wakeword set, no restart.

WINDOWS GPU: PyPI torch has no CUDA on Windows. Settings > TTS / STT show "Install GPU torch and restart" (picks cu128/cu126 for the card; runs in the runner before boot; log user/logs/gpu-install.log). Manual: pip install torch --index-url https://download.pytorch.org/whl/cu128 (cu126 for GTX 10-series and older).

VERSION CAPS: openai<3, anthropic<1, mcp<2 — untested majors (anthropic 1.0 dropped temperature/top_p/top_k). Install from the requirements files; never `pip install --upgrade` those three past the cap.

OPTIONAL FEATURES (only for minimal install):
- TTS: pip install -r install/requirements-tts.txt
- STT: pip install -r install/requirements-stt.txt
- Wakeword: pip install -r install/requirements-wakeword.txt
(Enable in Settings after install; no restart needed)

LLM OPTIONS:
- Local: LM Studio on port 1234 (private, free)
- Cloud: Claude/OpenAI/Gemini (set API key via env var or Settings)
- Setup wizard configures on first run
- Auto-fallback between enabled providers

FIRST RUN:
1. python main.py
2. Open https://localhost:8073
3. Create password
4. Complete setup wizard
5. Send test message

TROUBLESHOOTING:
- "No module found": pip install in conda env
- "libportaudio": sudo apt install libportaudio2 (Linux)
- "Connection refused": LLM server not running
- LLM not responding: Check provider enabled in Settings

UPDATE: cd sapphire && git pull && pip install -r requirements.txt (or the in-app updater; preserves user/). Never git pull alone: a new release can need a new package (Email needs imapclient).
