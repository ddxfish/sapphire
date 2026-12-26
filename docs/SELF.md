# Sapphire Features

## Core
### Chat
SSE streaming
Tool call loop
Per-chat loadout
Ghost messages
Idle clock
Thinking blocks
Image upload vision
CLIP describe fallback
Chat documents row
PDF, EPUB, text
Scan pages pictures
Document budget levels
read_attachment
search_attachments
Picture turn countdown
Multi-bot chat rooms
Remote Sapphire guests
Message queue coalesce
Fix-it error help
Setup wizard
Easy setup mode
Setup sound test
### History
SQLite message rows
Edit regen delete
Trim compress
Fit model window
Old results shortened
Import export
Content search
### LLM
Claude OpenAI Gemini
LMStudio Ollama Fireworks
OpenRouter Groq DeepSeek
Many provider presets
Custom OpenAI-compat
Plugin LLM providers
Auto fallback order
Per-chat model
Prompt caching
Token metrics
### Decisions
Decision engine door
SystemOne/OpenAI/Gemini
LLM-provider ⚖ tick
Cloud caps, log
### TTS
Kokoro local
Sentence streaming
Play speech here
Per-chat voice/pitch/speed
Plugin providers
### STT
faster-whisper local
Fireworks cloud
Silero VAD
Hallucination filter
### Wakeword
openWakeWord
Custom models
Wakeword library
Per-listener switch
Hot swap
### Conversation
Hands-free speech
Barge-in
Browser phone WebSocket
### Prompts
Assembled pieces
Monolith
Self-edit tools
Persona loadout presets
Persona PNG cards
Spice prompt randomizer
### Tools
Toolsets per-chat
Web search fetch
Wikipedia research
Web image view
Notepad
Net checks
ask_user question card
slash_command slash commands
Composer /help /status
/context token breakdown
/retry /continue /replay
/remove /trim /compact
/compact-daily day summaries
/extract-daily old chats
/undo her last /remove
slash_command: toolset only
/prompt /repair
schedule_task
watcher_start watcher_list watcher_stop
set_scene set_motion
set_voice
list_tools
search_help_docs
switch_model switch_toolset
agent_spawn agent_action
device_list device_action
open_stage
chatroom_join
### Scopes
Per-chat data scopes
Global overlay
### Triggers
Heartbeat
Idle heartbeat
Cron tasks
Daemons event listeners
Webhooks
Realtime rules
Watchers tool loops
Background agents
### Devices
Computer vol/screen/power
Satellites Pi ESP32
Satellite mic/speaker/light/cam
Other Sapphire instances
Presence tracking
Dual-wake arbiter
Speak all devices
Infrared remote library
ESP32 firmware flasher
IP cameras ONVIF
KDE Connect phone
Pendant face stream
### Privacy
Vault passphrase
Encrypted private chats
Local-only providers
Voice privacy gate
SOCKS5 proxy
LAN/WAN split
### Safety
Local backup rotation
Backup folder choice
Sealed backups option
One-click restore
Restore resumes
Login API tokens
Encrypted credentials
Keys download
Core integrity check
### UI
Web UI :8073
Themes fonts
Scenes motions
Dashboard widgets
Mind view
Chat manager
Notification center
Stage beside chat
Apps menu pins
### System
Settings hot reload
Auto-updater
Release-pointer updates
Major-update opt-in
Update hold
Newer-data refusal
Go-back tool
Docker
REST API
MCP server
MCP persona keys

## Plugins
### Mind
Mind Palace memory
Daily day summaries
Keyed memories
Entity contacts
Goals subtasks journal
Identity self sheet
Entity cards
Librarian passes (Beta)
Library docs images
### Voice
Twilio VOIP
ElevenLabs TTS
gTTS TTS
Piper local TTS
Voice commands
TTS captions
Wakeword maker
### Comms
Email IMAP/SMTP
Discord bot
Telegram bot/client
Email page
Calendar page
Google/CalDAV/ICS calendar links
Calendar accounts panel
Social media profiles
Bluesky social provider
### Build
Claude Code
Coding harness
GitHub repos issues
SSH remote commands
MCP client
WordPress admin
### Media
ComfyUI images, video
SD server images
Blender bpy control
Webcam
Screenshot
Own Chromium browser
Browse together viewer
User's browser, paired
MIDI synth music
3D avatar
### Life
Home Assistant
Clock timers alarms
Bitcoin wallet
### Games
Game Room host
Story packs
Texas Hold'em
Piano practice game
### System
Status dashboard
Plugin store
Remembrance offsite backups
Widget samples

## Plugin API
### Capabilities
tools
hooks
voice_commands
commands slash
routes HTTP
settings UI
web scripts
app full page
app stage place
sockets WebSocket
sidebar_accordion
widgets dashboard
themes
motions
providers TTS/STT/LLM/embed/decision
daemon event sources
schedule cron
scopes
devices drivers
social providers
games
prompts packs
memory_layers
services conda env
agents kinds
requires_plugins add-ons
### Hooks
stt_audio post_stt
pre_chat post_chat
prompt_inject ghost_inject post_llm
tools_filter pre_execute post_execute
pre_tts post_tts on_wake
tts_stream_start tts_stream_end
tts_chunk_text tts_chunk_audio
tts_stop
chat_renamed chat_deleted chat_cleared
chat_vaulted provider_switched plugins_ready
vault_locked vault_unlocked
### Runtime
Plugin state KV
Chat-scoped state
Reply handlers
Dynamic tool descriptions
Cadence unprompted turns
Perception next-turn frames
Tools attach files
privacy_aware flag
Plugin signing ed25519
Live toggle
user/plugins dir
Store publishing

## Reference for AI

Sapphire: self-hosted AI companion app, the system you run in. Local-first, private, voice-first, plugin-extensible. github.com/ddxfish/sapphire
search_help_docs — Search: query='plain words'. Read: doc_name='voice'; + section='<heading>' = one part, full=true = the human doc.
Doc map: doc_name='mastery-guide'. Features: doc_name='self', full=true. Plugin README: doc_name='plugin/<folder>'.
Fixing: section='Quick Troubleshooting' on the topic's doc, else doc_name='troubleshooting'.
What's new: doc_name='changelog', full=true.
Build: plugin-author/ai-reference (plugins)
