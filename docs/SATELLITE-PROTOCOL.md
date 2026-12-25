# Satellite Protocol

What a board has to speak to be a [Satellite](DEVICES.md#satellites). Any board
that speaks it is added in System > Devices with **+ Add Satellite**. It needs no
driver and no plugin. A Raspberry Pi speaks it, and so can an ESP32.

```
board    --POST /api/devices/<name>/wake---->   Sapphire   its wake word fired: may it take this one?
board    --POST /api/devices/<name>/voice--->   Sapphire   what it heard
board    --POST /api/devices/<name>/room---->   Sapphire   a piece of its room, while a capture runs
board    --POST /api/devices/<name>/text---->   Sapphire   what was typed on it
board    --GET  /api/devices/<name>/text---->   Sapphire   her reply, for its screen
board    --POST /api/devices/<name>/press--->   Sapphire   a button set to send her a message
board    --POST /api/devices/<name>/ask----->   Sapphire   work that is hers to do: stop, backup
board    --GET  /api/devices/<name>/chats--->   Sapphire   the chats its picker may show
board    --POST /api/devices/<name>/chat---->   Sapphire   the chat it picked
board    --GET  /api/devices/<name>/history->   Sapphire   its chat, read back
board    --POST /api/devices/<name>/face/shown   Sapphire   her tile came up on its screen, or left it
board    --GET  /api/devices/<name>/events-->   Sapphire   what its light should show
Sapphire --GET /health, POST /audio/speak--->   board      status, say, light, ...
```

Both directions stay on the local network. Sapphire calls the board over
plain HTTP, every request signed with the board's key (HMAC, see "What
Sapphire asks of the board"), so the key never crosses the WiFi. The board
calls Sapphire over HTTPS with her own certificate and a bearer key.

| Key | Who sends it | Setting in Devices |
|---|---|---|
| The board's key | Sapphire, with every request to the board | Key Sapphire sends |
| The voice key | The board, with every request to Sapphire | Key the satellite sends |

## The board says what it is

`GET /health` is the one address every board must answer.

```json
{"ok": true, "name": "den", "board": "waveshare-s3-audio", "firmware": "0.1.0",
 "has": ["speaker", "mic", "wake"],
 "plays": {"type": "audio/wav", "rate": 16000, "channels": 1, "codec": "pcm"},
 "volume": 85, "uptime_s": 61,
 "wakeword": {"enabled": true, "running": true, "model": "hey_sapphire", "format": "tflite"},
 "link": {"connected": true}}
```

| Field | Meaning |
|---|---|
| `has` | What this board has. The device shows these tabs and no others, also while the board is offline |
| `plays` | The one sound format it plays. Sapphire converts her voice to it. `codec` is what the WAV body holds: `pcm` (16-bit, the default when left out) or `ima_adpcm` (~4:1, for a board on a crowded link). An unknown codec gets `pcm` |
| `link.connected` | Its events stream to Sapphire is open |
| `volume`, `temp_c` | Optional readings |
| `volume_step` | A board with volume buttons: what one press changes, in percent. It then takes `step=` on `POST /volume` |
| `problems` | A list of short strings: what did not start. Each shows as a "trouble" reading |
| `reset` | Why it last started: `crash`, `task watchdog`, `interrupt watchdog`, `watchdog` or `brownout` show as "started after" |
| `last_words` | `{"reason", "when"}` (unix seconds): what the board said as it went down, shown as "last went down" |
| `free_internal_kb` | The internal RAM left (the RAM TLS needs), shown as "free RAM" |
| `camera` | `{"flash": true}` on a board with a light beside its lens (the pendant). `{"stream": true}` on a board that also gives its camera as a moving picture (`GET /camera/stream`, below) |
| `sensors` | With `sensors` in `has`: the board's own sensors as `{"name": number}` (a light sensor's raw value, a battery). Each shows as a reading on the device's page |
| `screen` | When it has one: `{"w", "h", "format": "rgb565be"}`, what `/screen/picture` takes, plus `"jpeg": true` when it also takes one JPEG and `"fps"` when JPEG frames sent one after another are painted on a beat (a stream, below); with `chat` and `background`, the chat name and scene it shows now. A touch glass whose places tile it states `"zones": [{"name", "x", "y", "w", "h"}, ...]` (glass pixels, no gap: every tap lands in one; each name is a button in `buttons.list`) and `"taps": true`: a stream may ask for the taps (`?taps=1`, below). `"door"` (a port) is where it takes frames in a task of its own, and `"av"` says it takes her voice and face as one stream ("Her voice and her face as one stream", below) |
| `firmware`, `model`, `slot` | The program's version (`"0.3.0"`), which program it is (`"ai-speaker-mic"`, `"pendant"`: the firmware source's board id, so Sapphire knows what to send it), and the slot running it (`"ota_0"`). With `firmware` in `has` the board takes a new program over the air (below). A board with one program slot (a builder who kept the whole flash for the program, a small chip) leaves `firmware` out of `has`: the device then reads "updates: over USB only" and gets no Firmware tab. The person can also turn updates off per device in Sapphire (the Status tab's switch) whatever the board says |
| `mac` | The chip's own id, `"aa:bb:cc:dd:ee:01"`. The flasher reads the same over USB: a board is known by it whatever it is called |
| `led` | `{"state", "animation", "blackout"}`, what the ring shows now. A ring that can be turned off for good adds `"off"` (true = dark through every state until it is turned on) and `"level"`, its own brightness in percent |
| `buttons` | With `buttons` in `has`: `{"list": [{"name": "boot", "short": "keyboard", "long": "clear"}], "can": {"keyboard": "Show or hide the keyboard", "clear": "Clear the chat window"}}`. `list` names each button and the job it does by itself for a short, long or double press (left out = nothing). An entry may state `"ways": ["short"]`: the only ways that button can be pressed (a place on a touch screen is tapped, never held), and the page offers no others. `can` is every job the board can do by itself, with the words the Devices page shows for it. See "A button was pressed" |
| `capture` | `{"active", "test", "sent", "dropped", "lost", "fires"}` and, while one goes on, `id`, `seconds`, `left_s`, `chunk_s`: how the room-in-pieces capture goes (`POST /capture`, below). A board with this key has the door; the Wakeword Maker's room watch asks it of an ESP32 |
| `wakeword.format` | Which model family the board runs: `tflite` (microWakeWord, an ESP32) or `onnx` (openWakeWord, a Pi). The Wakeword Maker sends that family to it. A board that leaves it out is taken for an ESP32 (`tflite`) when the flasher recorded its chip, when it has `firmware` in `has`, or when its `board` name or device id contains `esp`, `-s3`, `-c3`, `-c6` or `xiao`; otherwise for a Pi |
| `storage` | `{"free_bytes", "total_bytes", "can": ["format"]}` when the board has a card or a folder for backups. `can` names what it does beyond the four doors below: `format` on a board that can wipe its card (an ESP32); a Pi never says it. The device shows a Format button only then. A board with a slot but no card may say `{"mounted": false}` (the page then reads "card: none") and leaves `storage` out of `has` |

**`has`** takes these names: `speaker`, `mic`, `light`, `wake`, `camera`,
`power`, `storage`, `screen`, `keyboard`, `buttons`, `sensors`, `firmware`, `ir`, `picker`. A name Sapphire does not know is left out and logged.
`ir` is an infrared LED that sends remote codes (`POST /ir/blast`). `picker` is a
chat picker on its screen (the speaker board's bottom place, 0.9.1; the reader
has one too and said `keyboard` before the name existed): the Devices page then
offers *Browse chats*, and the board uses the doors in "The board picks its chat".
`storage` is said only while the card is mounted: no card, no Backup tab.
`keyboard` is a board that types at her instead of listening (a pocket
terminal, the CYD reader in `firmware/cyd`): it gets the mic's key and chat settings, and
her reply goes to its `screen` as she writes it (below).

**`plays`** has one type today, `audio/wav`: 16 bit PCM, unless the board asks for `codec: ima_adpcm` (below). `rate`
is 8000 to 48000. `channels` is 1 or 2. A small board plays this with no
decoder and almost no memory.

A board that states neither is taken as an early Pi: it has everything, and it
gets the sound as the voice engine made it (ogg, wav or mp3), as a form file.

## What a board takes

Sapphire shows a setting or an action only on a board that says it takes it
(`_takes` in the satellite driver; the engine keeps the list with the device,
so it holds while the board is off):

- each key in `/health` `screen` is a screen setting it takes (`brightness`, `dim`, `dim_after_s`, `off_after_min`, `flip`, `rotation`, `invert`, `mirror`, `home`)
- `screen` with `w`, `h` and `format`: it takes a picture
- `mic.max_s`: it takes the longest question
- `volume_step`: it takes the volume step (`volume.step`)
- `camera.flash` true: its `look` takes `flash`
- `wakeword.format` (`tflite` or `onnx`): it takes wake word models (`wake.model`: the *Listens for* setting and the `install` action)
- `screen.sleep_after_min`: it sleeps (the `sleep_after_min` setting and the `power` `sleep` action)
- `led.looks`, a list of look names: the only looks it takes. A board that lists none takes them all

## What Sapphire asks of the board

A board answers only the addresses of what it has.

Every request carries the key Sapphire sends, signed, so the key itself never crosses the network
(firmware 0.9.4, the readers 0.5.2):

```
Authorization: Sapphire ts=<unix ms>,n=<16 hex>,sig=<64 hex>
sig = hex(HMAC-SHA256(key, METHOD "\n" URI "\n" ts "\n" n "\n" X-Sha256))
```

The URI is the path with its query as sent; X-Sha256 is that header's value or empty (a program
or a backup is signed by its hash). The board takes a signature once, within 30 s of its own clock;
every 401 carries `X-Board-Time` (its unix ms) and Sapphire retries once with the difference, so a
board needs no clock of its own. A board that answers 401 without `X-Board-Time` is from before
signing and is sent `Authorization: Bearer <key>`; a board once seen signing never is. Signing
protects the key only: what is sent and answered is still plain HTTP on the LAN. A board that ran
before 0.9.4 / 0.5.2 sent its key in the clear: give it new keys (Reflash or Change WiFi in System > Devices).

| Has | Request | What it does |
|---|---|---|
| `speaker` | `POST /audio/speak` | Plays the sound. Answers when it has taken the sound, within 150 s - a board that plays as it goes may still be sounding its last second: `{"ok": true}`, or `{"ok": true, "stopped": true}` when the board's own button cut it short |
| `speaker` | `POST /audio/stop` | Cuts what is playing and refuses the rest of that reply for a few seconds: `{"stopped": true}`, or `{"stopped": false}` when nothing was playing. A board without it answers 404; Sapphire then only stops sending. A stop made on the board (a button, a tap, the wake word said over her) cuts the sentence and answers `"stopped": true` to every sentence after it until her turn ends (`idle` on its stream) or it has sent a new question. A sentence that arrives while the board is hearing a question is answered `stopped` too. A wake claimed over her own voice (`POST .../wake`) makes Sapphire drop the rest of that reply by itself |
| `speaker` | `GET /sounds` | Its stored sounds: `{"sounds": [{"name": "ping"}]}` |
| `speaker` | `POST /audio/effect?name=ping` | Plays one stored sound |
| `speaker` | `GET /volume` | `{"volume": 85}`, 0 to 100 |
| `speaker` | `POST /volume?level=80` | Sets it, kept across restarts. A board without it answers 404. A board with volume buttons states `volume_step` in `/health` and takes `step=10` here too (1 to 50): what one press adds or takes, set per device in Settings > Devices |
| `mic` | `GET /audio/listen?vad=true&max_seconds=10` | Records until the speaker stops talking. Answers the recording as a wav. A board still saying something (its queue, Waveshare 0.7.7) waits until it is done, up to 10 s, before the mic opens. A body may also take `lead_in` (seconds before the mic opens, default its own cue) and `tone=false` (no ping): the Wakeword Maker asks for `lead_in=0&tone=false` because it tells the person itself when to speak |
| `mic` | `POST /capture?seconds=36000&chunk=30&test=false`, `GET /capture`, `DELETE /capture` | The room in pieces: for `seconds` (up to a day) the board posts every `chunk` seconds (5 to 60) of its clean microphone stream to Sapphire's room door (below), from its own task, so its other doors keep answering and it keeps hearing its wake word; the wake fires that fell in each piece ride along with their scores. With `test=true` a fire is only counted: nothing is recorded or sent, so a candidate model is judged on a day of the room without her answering the television. Answers `{"ok": true, "capture": {...}}` (the same block as `capture` in `/health`); 409 while one goes on. `DELETE` ends it: what was gathered of the last piece is sent. A board without the door answers 404; the room watch then pulls `GET /audio/listen?vad=false` a minute at a time |
| `mic` | `GET /mic`, `POST /mic?gain=36`, `POST /mic?agc=on`, `POST /mic?max_s=30` | The microphones' gain in dB (`gain_db`, `gain_max_db`), the board's automatic gain control, and `max_s`: the seconds at which a question is cut off however long the talk (5 to 60, kept). A board that takes `max_s` states it in `/health` as `mic.max_s`, and only such a board is sent it, when the device is saved. Optional: a body without the door answers 404 and the driver says so |
| `light` | `POST /led` | `{"color", "animation", "duration_s"}`, or `{"state": "off"}`, or `{"state": "idle"}`. A hex color is sent as `"r", "g", "b"` in place of `"color"`, and a look may carry `"bpm"` (10 to 120), `"speed"` (`slow`, `normal`, `fast`), `"floor"` and `"ceiling"` (0 to 1). The same shape goes to `/led/baseline` and in every look of `/led/looks` |
| `light` | `GET /led/spec` | Its colors and animations |
| `light` | `GET` and `PUT /led/baseline` | Its resting light, kept after a restart |
| `light` | `PUT /led/looks` | After a save in Settings > Devices: `{"resting", "listening", "thinking", "tool", "speaking", "nolink", "night"}`, each a look, plus `"from"` and `"until"` clock times. A look that is not sent is kept. A board without the door answers 404 and keeps its own |
| `wake` | `GET /wakeword` | `{"enabled", "running", "model", "format", "stored", "threshold"}` (`format` is `"tflite"` or `"onnx"`, `stored` a bool). `format` is required for a board that takes wake word models: Sapphire reads it HERE (not only from `/health`) and sends no model to a board that does not state it. `stored` = a sent model is on the board now. In `/health` a board may add `"paused": true`: a backup is landing on its card and it hears no wake word until that ends (the ESP32, 0.7.0) |
| `wake` | `POST /wakeword?enabled=true` | Listen for the wake word, or stop |
| `wake` | `DELETE /wakeword/model` | Drop the sent model and go back to the word built into its program; it restarts |
| `wake` | `PUT /wakeword/model?name=hey_marcus&threshold=0.97&format=tflite&phrase=hey+marcus` | A new wake word model: the bytes are the request body (`application/octet-stream`). `format` is `tflite` (microWakeWord, for an ESP32; `sliding_window` and `step_ms` ride along) or `onnx` (openWakeWord, for a Pi). The body keeps it across restarts, listens for it from then on, and answers `{"model": name, "threshold"}`; `GET /wakeword` reports the new name. Sapphire's wake word library (Settings > Wakeword) is what gets sent: the board's Wake word tab in Devices (*Listens for*) and the Wakeword Maker's Install page send it. A body without the door answers 404 and the page says to copy the files by hand |
| `camera` | `GET /camera/snap?b64=true` | `{"data_b64", "width", "height"}`, a JPEG. A board with a light beside its lens says `"flash": true` in `/health` `camera` and takes `&flash=1`: the light is on for the shot (the pendant). Her `look` action then takes the value `flash`, off unless asked |
| `power` | `POST /power?action=restart` | `restart` or `shutdown`. Answers first, then acts: `{"in_s": 3}`. A board that states `screen.sleep_after_min` in `/health` (the pendant) also takes `sleep`: its screen, camera, mic, amplifier and WiFi go off and it is offline until its own key is pressed; the Devices page offers the action only to such a board |
| `storage` | `GET /storage` | What is kept: `{"free_bytes", "total_bytes", "path", "files": [{"name", "size", "mtime"}], "can": []}`. A board that reads its backups back says `"check"` in `can`, adds `"ok": true` or `false` to each backup it holds a hash for (`false` = it no longer matches: damaged; Sapphire removes those before her next backup lands), and `"checks": {"running", "done", "of", "damaged", "unchecked"}` for the check it runs after every start. The same block, without `files`, is `storage` in `/health`, with `count`, `writing` and `failed` (the last backup sent did not land). The hash files themselves (`name.sha256`) are the board's own and never listed |
| `storage` | `PUT /storage/{name}` | A backup onto the card: the bytes are the request body (`application/octet-stream`, `Content-Length` required, `X-Sha256` optional). The board writes `name.partial`, renames when complete, answers `{"ok": true, "name", "size", "sha256"}`. It REFUSES with 400 any name not ending in `.sapphirebak`, and any body not carrying the `SAPPHIREBAK` magic in its first 12 bytes, except the four opener files (`README.txt`, `open-backup.sh`, `open-backup.bat`, `decrypt_backup.py`): plaintext backups never land on a satellite, even if Sapphire has a bug. 409 while another PUT runs, 411 without a length, 507 when it does not fit. A 70 MB backup takes a minute or two over WiFi; the board must still answer `/health` meanwhile |
| `storage` | `GET /storage/{name}` | The bytes back, for a restore |
| `storage` | `DELETE /storage/{name}` | Rotation: Sapphire keeps the counts set on the device page and drops the oldest |
| `storage` | `POST /storage/check` | Only a board whose `storage.can` lists `check`: reads every backup back now and compares it with its hash. Answers `{"ok": true, "checking": true}` at once and runs by itself (`storage.checks` in `/health` says how far); 409 while one is running |
| `storage` | `POST /storage/format` | Only a board whose `storage.can` lists `format`: wipes the card and formats it FAT32. The person at the Devices page runs it, never Sapphire |
| `storage` | `POST /storage/cancel` | Only a board whose `storage.can` lists `cancel`: the backup arriving now is dropped (the PUT is answered 409 "cancelled on the board"); 409 when none is. The Backups page on a CYD reader has the same button |
| `screen` | `POST /screen` | `{"text", "seconds"}`: a line across the top of its screen for that long (20 s if left out), or `{"clear": true}`. Answers `{"ok": true, "seconds"}`. Her `screen` / `show` action |
| `screen` | `POST /screen/calibrate` | Only a board that states `screen.calibrate` in `/health` (a resistive glass: the CYD 2.8): three crosses come up on the glass for 60 s and the calibration is kept on the board. Answers `{"ok": true, "seconds": 60}`; 400 on a glass that needs none. A board with no calibration kept shows the crosses by itself when it starts |
| `screen` | `POST /screen/picture?w=&h=&seconds=` | The whole glass: the body is `w` x `h` pixels of RGB565, big-endian (`application/octet-stream`), up to the size `/health` states in `screen: {"w", "h", "format": "rgb565be"}`; the board centres it on black and paints it as it arrives, no frame buffer needed, until a tap or `seconds` (60). Sapphire fits and packs the image (`satellite.rgb565`). Her `screen` / `picture` action. A board saying `screen.jpeg` also takes `?format=jpeg` with one JPEG as the body (`image/jpeg`; width and height multiples of 16, up to the glass), and answers `took_ms` (`recv`, `wait`, `decode`, `show`); the last picture stays up until the next is whole, so pictures sent in a row play as frames: a stream. A board saying `screen.fps` paints a stream on that beat (the speaker board: 3 a second), the newest decoded frame each beat, so frames that arrive unevenly reach the glass evenly; a frame that lands while one still waits replaces it (`"replaced": true` in its answer, counts in `screen.stream`), and the first frame of a stream paints at once. Sapphire paces its sender to `fps` (`core/devices/glass.py`). A tap on a stream while she talks hides it until her reply ends; meanwhile its frames are answered `{"ok": true, "hidden": true}` and not decoded. On a board stating `screen.taps`, frames sent `&taps=1` own the taps: every tap on the stream is posted to the press door as the raw press of the place under the finger (`{"button": "<zone name>", "how": "short"}`, never through `bound`), no tap dismisses it, and a finger held anywhere (1.2 s on the speaker board) leaves it (the board's own page is back and the stream's next `taps=1` frame is answered `hidden`, which the sender reads as "the player left"; a frame still decoding when the hold or the tap came is dropped once whole and answered the same, and a clear disarms the hold's answer). Sapphire's `glass.claim` sends such frames with `seconds=60` and again every 30 s while nothing moves. A board that states `screen.door` (a port) takes frames there instead, in a server task of its own, so a frame never waits behind her audio arriving at the main door (the pendant from 0.1.45); the door check is the same. |
| `screen` | `POST /screen/background?w=&h=&name=` | The scene behind its clock: the body is `w` x `h` pixels of RGB565, big-endian, cropped by Sapphire to fill the glass; `name` is the scene's name and comes back in `/health` as `screen.background`. `{"clear": true}` as JSON takes it away. Sapphire sends it when the board links, and when its chat or that chat's scene changes (`core/devices/glass.py`). A board that states no `screen.background` in `/health` is sent no scene (a text-only glass). |
| `screen` | `POST /screen` with `{"chat", "brain", "trim"}` | The chat the board talks in: its name, shown on the glass (`""` hides it), the name of the model that answers in it, and its trim color `"#rrggbb"` (`""` = none). They come back as `screen.chat`, `.brain`, `.trim`; only the ones a board states are compared. A board that states no `screen.chat` in `/health` is sent neither the name nor a scene. A private chat is never named or pictured. |
| `screen` | `PUT /screen/settings` | `{"brightness", "dim", "dim_after_s", "off_after_min", "sleep_after_min", "beat", "face_lag_ms", "av_buffer", "touch_dy", "flip", "home"}`, any of them (`touch_dy` is taken by the board but never sent by Sapphire's own save; `sleep_after_min`: a board that sleeps, as `power` above, after this long left alone, 0 = never; `beat`: on a board that states `screen.beat`, the frames a second its face is painted on, 1 to 25, `screen.fps` following so a sender paces to it; `face_lag_ms`: on a board that states it, how long her voice waits at the start of a reply while her face streams there, 0 to 2000, so voice and face meet; `av_buffer`: on a board that states `screen.av`, packets of her stream held before it plays, 1 to 3; `touch_dy`: pixels added to every touch's y on a glass whose chip reads high, -40 to 40, read off `screen.touches` in `/health`, the last touch-downs) (`home` is the page a board with pages opens on: `chat`, `backups`, `status`, `board`, `actions`; it comes back as `screen.home`): the backlight in use and when left alone (percent), when it dims (seconds, 0 = never) and when it goes dark (minutes, 0 = never), and `flip` (true or false) to turn the picture and its touch 180 degrees, or `rotation` (0, 90, 180 or 270, on a board that states `screen.rotation`: the CYD readers) to turn them any way, `w` and `h` in `/health` following, and `invert` and `mirror` (true or false, on a board that states them: the CYD readers from 0.5.1) for a glass variant that draws in negative or scans the other way; those two take effect at once, no restart. A board with only `flip` (the backup stick) or `rotation` answers `{"flip" or "rotation", "restarting"}` and restarts to draw that way; it refuses with 409 while its card is being written. Kept on the board across a restart; `/health` states them in `screen`. Sent when the device is saved. |
| `firmware` | `PUT /firmware` | A new program, over the air: the bytes are the body (`application/octet-stream`, `Content-Length` required, `X-Sha256` of the whole body). The board writes them into the slot not running, checks the image and the sha256, marks that slot to boot and answers `{"ok": true, "restarting": true, "slot": "ota_1", "sha256"}`, then restarts onto it. Rollback: the new program is on trial until it says it is fine (WiFi joined, or 90 s up); a program that crashes before that is replaced by the old one at the next boot. 413 when it does not fit the slot, 422 when it is not an ESP image or the sha differs (nothing is changed then), 501 on a board with one slot. Her `firmware` / `update` action sends the source's newest; the person at the Devices page runs it, never she on her own |
| `sensors` | `GET /sensors` | What it measures, now: `{"sensors": {"light": 1234, "temp_c": 23.5}}`. A name ends in its unit; a light sensor with no calibration sends its raw reading. The same object in `/health` feeds the readings on the device's page. Her `sensors` / `read` action |
| `keyboard` | nothing | Sapphire asks nothing of a keyboard. The board sends what was typed (below) and pulls her reply |
| `picker` | nothing | Sapphire asks nothing of a picker. The board asks her which chats it may show and says which one it talks in ("The board picks its chat", below) |
| `ir` | `POST /ir/blast?addr=&cmd=` | One NEC code out of its infrared LED: `addr` (16 bits) and `cmd` (8) as hex. Her `ir` / `blast` action: a name from the IR library, or the two bytes |
| `buttons` | nothing | Sapphire asks nothing of a button. The board is told on its events stream what each press is set to, does what it can by itself, and sends her the presses set to reach her (below) |

**`/audio/speak`** carries the sound as the request body, with its
`Content-Type`, when the board stated `plays`. The board can play it while it
arrives, or take it whole first and play it from memory (Waveshare 0.7.7: its
`/health` then says `sound: {"queued_kb", "late_count", "late_total_ms",
"late_last_ms", "heals", "heal_last"}`, where late is playing longer than the
sound is long, and a heal is a sound chip found reset and set up again before a
sentence). Either way it answers once the sound is taken. A board that keeps a
queue and has no room holds its answer until there is (Waveshare: while what is
queued plays, plus 10 s), so a reply made faster than she speaks waits at the
door; a stop meanwhile answers it `stopped`.

**Her reply comes one sentence at a time.** While she is still writing, each
finished sentence is rendered, trimmed to a breath of silence at each end
(a sentence rendered alone carries ~0.3 s before and ~0.4 s after; joined,
that was a hole at every joint) and sent as its own `/audio/speak`, in
order, the next one only after the board has answered the last. The first
sound arrives a second or two after her first sentence, not after her whole
reply.
A board keeps its speaker open across the sentences of one reply (the Pi
body feeds them into one `aplay`; opening a Bluetooth speaker costs half a
second, which was a hole between every two sentences) and answers each
`/audio/speak` once the sound is taken, so the next sentence is already
there before the last has finished. Between two sentences the turn is still
hers: when the sound has ended the board goes back to the brain's last cue
from the events stream (thinking, tool) and only to idle when that stream
says so. A `stopped` answer ends the rest of that reply; nothing more is
sent for it, and the board refuses what was already on its way. A board
whose driver cannot take sound this way hears the reply whole, at the end,
as before.

**A refusal** is any status from 400 up with `{"detail": "the reason"}`. The
reason is shown as it is. 401 or 403 means the key was wrong.

**What the light shows, first wins:** a state of the board (listening, thinking,
tool, speaking, error); then what she set with `/led`, held for its time, or
dark after `{"state": "off"}` until `{"state": "idle"}`; then, inside the hours,
the resting look, and outside them the `night` look, where the color `off` is
dark. A state always shows, through a blackout and at any hour, so the ring
says when she is listening. The ESP32 firmware (0.7.0) is stricter about
`off`: a ring turned off, by her or by its own button, is dark through every
state except the camera's warning, and stays off across a restart (`led.off`
in `/health`); its screen still shows the state. A backup landing on its card
shows as a soft orange pulse. The hours are by the board's own local time; the
same `from` and `until` means always on. Built in, before any save: dark from
00:00 to 08:00, tool purple, speaking cyan. The Pi body (0.7.2) and the ESP32
firmware keep this order, and both state `plays`.

### Her voice and her face as one stream

A board whose `screen` also states `av_tells` tells Sapphire when her tile is on its lit screen: `POST /api/devices/<name>/face/shown` with `{"shown": true}` or `{"shown": false}`, proven with its own key like its other doors (firmware 1.0.0). Such a board is sent nothing at all while her tile is hidden; a board that does not tell is sent a key frame every couple of seconds so it can come back. A `screen` that states `"on": false` is not offered for streams at all. When a stream ends, Sapphire clears the glass at once with `POST /screen/picture` and the body `{"clear": true}`.

A board that states `screen.av` takes her voice and her face together, as packets, through the door `screen.door` names: `POST /face/packet`, sent by core's glass service (not the driver). A packet is 4 bytes (big-endian) of head length, a JSON head `{"kind", "sr", "audio": <bytes>, "ms" (the packet's span), "frames": [{"t" (ms into the packet), "x", "y", "w", "h" (multiples of 16), "n" (bytes), "key"}]}` padded to a multiple of four, then that many bytes of 16-bit mono PCM at the board's `plays.rate`, then the frames' JPEGs in order, each the whole face (`key`) or the region that changed. The board queues three, answers `{"taken", "queued", "room", "shown"}` at once (429 while full: the sender holds, never drops audio; `shown`: her tile is up on a lit screen; `{"taken": false, "stopped": true, ...}` for a packet with her voice while the board is stopped, a few seconds after its own `/audio/stop`, or is hearing a question: the packet is dropped and the sender drops the rest of that reply, as a sentence answered `stopped` does; her idle passes either way), plays the audio and paints each frame when the audio reaches its moment: the audio is the clock, so voice and face cannot drift. `?clear=1` drops what is queued. A packet with no audio is her idle: its frames are paced on the wall over `ms`; the board takes the speaker only while packets carry her voice (those open her tile and wake a dimmed screen) and gives it back at the first packet without it; a sender keeps her idle full while the board answers `shown` and sends only a key every couple of seconds otherwise. While a stream is live there, core's own sentences to that board are skipped: her voice is in the packets. `/health screen.av_stream` says packets, holes, frames, late, queued, gap, decode and paint. (The pendant from 0.2.0, `firmware/s3sat/main/avatar.h`.)

The stream fits each board (core `avatar_feed`, 2026-11-12). Her voice comes at the board's `plays.rate` in its `plays.codec` (resampled across packets as one voice, so no click at their edges): with `ima_adpcm` the head adds `"codec": "ima_adpcm", "samples", "block"` (the block align) and the audio bytes are the WAV's IMA blocks bare (mono: int16 first sample, u8 step index, u8 0, nibbles low first), the last block cut to the samples it holds; every block decodes on its own. Her face fills the box the board states as `screen.av_w` x `screen.av_h` (multiples of 16, up to the glass; the glass's square when left out), a source of another shape letterboxed on its own background. A source that draws more than her face (a video avatar's whole body) tells the feed where her face is (`avatar_feed.packet(focus=...)`); a board that fills its glass then gets her head and shoulders, about three faces tall, instead of the middle of the picture. A frame goes as a key or as up to four boxes that changed (several entries with the same `t`). A board stating `screen.av_frames` takes that many entries a packet (32 when left out; past it a packet is refused whole). A board stating `screen.av_v: 2` takes the binary frame table: the head is `{"v": 2, "kind", "sr", "codec", "audio", "samples", "block", "ms", "nf"}` padded to four, then `nf` entries of 16 bytes big-endian (`t` u16 ms, `x`, `y`, `w`, `h` u16, `flags` u16 (bit 0 = key), `n` u32), then the audio, then the JPEGs: no JSON node per frame on the board's heap. A key goes only when the board may not have the last frames (a packet dropped or failed on the way, or an answer `{"need_key": true}` after a frame it could not paint) and at least every 10 s. A 415 (a sound the board does not play now) makes core ask the board's `/health` again at once. Each board is paced to its own `screen.fps`, never another board's.

### The camera as a moving picture

A board that says `"stream": true` in `/health` `camera` answers one more door, for a person watching on a page
(the Robotics app shows a robot's view this way):

```
GET /camera/stream?fps=5
```

It answers `multipart/x-mixed-replace; boundary=frame` and keeps sending for as long as Sapphire reads: each
part is `Content-Type: image/jpeg`, `Content-Length: N`, a blank line and N bytes of JPEG. `fps` is the most
frames a second, 1 to 10. The frames are for a busy WiFi: a board sends them small (the JetAuto: 320x240 at
JPEG quality 50, about 4 KB a frame, 20 KB a second at 5), never above 512 KB each. It lets the room know as it
does before a single picture (a tone, its light). Sapphire hangs up when the last watcher leaves; a board
without the door answers 404. In Sapphire: `GET /api/devices/<name>/camera/stream?fps=5`, a signed-in browser only.

## What the board sends to Sapphire

Sapphire's address is HTTPS with her own certificate, for example
`https://192.168.1.101:8073`.

**Its own address is learned.** Every call below carries the board's key,
so the address it calls from is where it lives: Sapphire writes that into
the device's `url` when the device has none (a board set up from the
browser) or when the host changed (a new DHCP lease), keeping the scheme and
port it had. Only an address on the local network is believed, and a device
that still answers the health keeper at the address it has is not moved:
the keeper is asked to look again, and the new address is taken once two
probes in a row have missed (about a minute). So an address typed behind a
gateway or a proxy stays, and a caller that only holds the board's key
cannot draw Sapphire's traffic its way while the board is up. A board
therefore never needs its address typed, and a board that moves is
followed. Drivers opt in with `learns_address` in their SPEC.

**New keys take effect when the board brings them.** Setting a board up
again (`POST /api/devices/provision` for a name that exists) mints keys
that wait, in memory, for 15 minutes: the device keeps working on its old
ones. The first call that carries the new key (`voice.key_ok` →
`engine.promote`) makes them the device's keys, renames the device when
the board was given a new name, and records the board's id as its
fingerprint. A name held by a board that cannot be proven to be this one
needs `replace: true`, which the page asks for.

**Setting a board up.** Sapphire's own firmware takes its settings over
its USB console, one line in and one `>> {json}` line back: `setup {json}`
with `name`, `wifi_ssid`, `wifi_password`, `key` (the key Sapphire sends),
`voice_key` (the key the board sends), `sapphire` (her address) and `cert`
(her certificate, PEM); a field left out keeps its old value, and the board
saves and restarts. `show` answers what it has (`ready`, `ip`, `firmware`,
the names of what is set). `scan` answers `{"networks": [{"ssid", "rssi"}]}`
so a flasher can offer the WiFi as a list. The Devices page's flasher
speaks this over Web Serial after writing the firmware; `setup_board.py`
speaks it from a terminal.

### Its wake word fired

Two boards in one room hear the same wake word, and so does Sapphire's own
microphone. Before it has anything to send, a board may ask for the wake:

```
POST /api/devices/den/wake
Authorization: Bearer <voice key>
```

| Answer | Meaning |
|---|---|
| `{"ok": true, "yours": true}` | Record and send as usual |
| `{"ok": true, "yours": false, "taken_by": "pi2"}` | Another listener heard it first. Stop recording, send nothing, show the resting light |

Ask alongside the recording, never before it: the round trip must not delay
the start of listening. A board that does not ask is still answered once
(a repeat of what another listener heard is dropped at `/voice`). If
Sapphire's own microphone takes the wake a moment after a board was told
`yours`, the board's light stream carries `standdown` (below).

### What it heard

After its wake word, the board records until the speaker stops, then sends it:

```
POST /api/devices/den/voice
Authorization: Bearer <voice key>
Content-Type: audio/wav

<the recording>
```

A form with the file field `audio` works too.

| Answer | Meaning |
|---|---|
| `{"ok": true, "heard": "what time is it", "accepted": true}` | A turn has started. Her answer arrives later at `/audio/speak` |
| `{"ok": true, "heard": "", "accepted": false}` | No speech was in it |
| `{"ok": true, "heard": "", "accepted": false, "taken_by": "pi2"}` | Another board, or Sapphire's own microphone, heard the same words first and is answering. Show the resting light; nothing is coming |
| `{"ok": false, "error": "..."}` | The reason. With `"busy": true`, three questions already wait |
| 401 | Wrong key, or no such device |
| 413 | Larger than 20 MB |

The best recording is 16000 Hz, one channel, 16 bit. Limit: 30 requests a
minute.

### A piece of the room

While a capture goes on (`POST /capture`), the board sends every piece as it fills:

```
POST /api/devices/den/room
Authorization: Bearer <voice key>
Content-Type: audio/wav
X-Capture: 184233
X-Chunk: 7
X-Fires: [[203520,991],[371200,978]]
X-Fire-Count: 2
X-Test: 0
X-Model: hey_marcus

<the piece>
```

`X-Capture` names the capture (the board's clock at its start), `X-Chunk` the piece's number in it, `X-Fires`
the wake fires that fell in the piece as `[sample offset, score x 1000]` (up to 50; `X-Fire-Count` counts them
all), `X-Test` whether fires were only counted, `X-Model` the wake word model that was listening.

| Answer | Meaning |
|---|---|
| `{"ok": true, "accepted": true}` | Taken. Send the next piece when it fills |
| `{"ok": true, "accepted": false}` | Taken, and nobody on Sapphire's side is collecting the room: end the capture |
| `{"ok": false, "error": "..."}` | Her side had trouble with this piece. Count it lost and send the next |
| 401, 404 | Wrong key, no such device, or a Sapphire without the door: end the capture |

Who collects is `voice.room_sink`: the Wakeword Maker's room watch keeps every piece as a room take and sorts
the fires. Limit: 30 requests a minute, so pieces are 5 to 60 seconds.

### What was typed

A board with a keyboard sends the words instead of a recording:

```
POST /api/devices/pocket/text
Authorization: Bearer <voice key>
Content-Type: text/plain; charset=utf-8

what time is it
```

JSON `{"text": "..."}` works too. Up to 2000 characters.

| Answer | Meaning |
|---|---|
| `{"ok": true, "accepted": true, "chat": "default", "msg": "3f9a1c"}` | A turn has started. Her reply arrives on the screen through the stream below |
| `{"ok": false, "error": "..."}` | The reason. With `"busy": true`, three questions already wait |

### A button was pressed

A board with buttons says so in `/health` (`buttons`, above). In Settings >
Devices each way of pressing each button (`short`, `long`, `double`) is left
to the board, or set to one of the jobs the board said it `can` do, or to
`tell`: send Sapphire a message. The board learns what is set from its
events stream, when the stream opens and at every save:

```
data: {"state": "buttons", "bound": {"boot": {"short": "tell", "double": "listen"}}}
```

| A press that is | The board |
|---|---|
| not in `bound` | does its own job for it, the one `list` names |
| a name from its `can` | does that job, by itself, with no call |
| `tell` | calls the door below |
| any other word (`none`) | does nothing |

The board keeps `bound` in memory only: before its stream has opened, and
on a board Sapphire never reached, every press is the board's own. A long
press is one held 0.8 s and fires while still held. A short press fires on
release; only on a button with a `double` in `bound` does it wait 0.3 s for
a second press first. Never give a press a job that restarts the board: a
button held through a restart is the chip's download mode on an ESP32.

```
POST /api/devices/pocket/press
Authorization: Bearer <voice key>
Content-Type: application/json

{"button": "boot", "how": "short"}
```

| Answer | Meaning |
|---|---|
| `{"ok": true, "accepted": true, "chat": "default", "text": "Goodnight", "msg": "3f9a1c"}` | A turn has started with the message set for that press (`text`). Her reply goes to the board's screen when it has a keyboard (`msg`, pulled like a typed question's), else to its speaker, else it stays in the chat |
| `{"ok": true, "accepted": false}` | That press is not set to send anything |
| `{"ok": true, "accepted": true, "job": "backup", "said": "Backup is on its way"}` | The press was a job that is Sapphire's to do, and it has started. `said` is a line short enough for a small screen. No chat turn |
| `{"ok": true, "accepted": true, "taken": "glass"}` | A stream that owns the board's taps (`taps=1`, above) took the press: a game on the glass. No chat turn, whatever the press is set to; the board cues nothing and waits for the next frame |

**Jobs that are Sapphire's.** Some work a press asks for cannot be done on
the board: a backup is made by Sapphire. The board lists such a job in `can`
like any other, and when the press is that job it posts
`{"button": "boot", "how": "short", "job": "backup"}`. What the Devices page
set for the press wins; `job` counts only for a press left to the board. The
one job so far is `backup`: a fresh backup, sealed, onto that device's own
card (it needs `storage`). Any other word is `accepted: false`.

### The board asks for a job

A board may ask for such work without a press behind it:

```
POST /api/devices/pocket/ask
Authorization: Bearer <the key the satellite sends>

{"job": "stop"}
```

answered `{"ok": true, "accepted": true, "job": "stop", "said": "Stopped"}`.
`said` is a line short enough for a small screen. The jobs:

- `stop`: she was stopped at the board (a tap, a button) while her turn was
  going on. Sapphire ends that turn, spoken and written, and drops the
  questions from that board still waiting behind it. A board whose speak
  answers once the sound is taken (a play queue) asks too when it cut sound
  with no turn going on (an announcement): that sound was answered long ago,
  so nothing else would tell Sapphire. A board that answers when the sound has
  played needs no ask for that: the sentence it answers `stopped` says the same. The wake word said over her needs no ask either:
  claiming the wake ends her turn.
- `backup`: a fresh backup, sealed, onto that board's own card.

An unknown job is `{"ok": false, "error": "..."}`. A Sapphire without the door
answers 404. A new job is one function and one name in `voice.ASKS`.

**Her reply, for a screen.** Her words never ride the events stream: a
stream that falls behind drops a line, and a dropped line of prose is garbage
on a screen. The stream carries a doorbell, `{"state": "text", "msg", "rev",
"have", "done"}`: which reply, its revision, how many characters there are,
whether she is finished. The board pulls what it lacks:

```
GET /api/devices/pocket/text?msg=3f9a1c&from=120&max=700
Authorization: Bearer <voice key>

{"msg": "3f9a1c", "rev": 0, "from": 120, "text": "...", "have": 410, "done": false}
```

Her words reach a screen with the common emoji turned into the faces they
came from (`:)`, `<3`, `+1`) and the rest left out (`voice.small_screen`):
a small board's font has none. A doorbell comes at most four times a second
while she writes, and once more with `done`. A missed doorbell is made good by the next one. `rev` goes up
when her final text differs from what streamed (a tool round joined, thinking
stripped): the board starts that reply over from `from=0`. `max` is held to
2000. With no `msg`, the latest reply: what a board that just connected
should show. Sapphire keeps the last four replies per board, so pulls stay honest;
an older `msg` answers with the latest, whose id the board will not match.

### The board picks its chat

A board with a picker on its screen (`picker` in `has`: the reader's bar, the
speaker board's bottom place from firmware 0.9.1) asks which chats it may show,
and says which one it talks in:

```
GET /api/devices/pocket/chats
Authorization: Bearer <the key the satellite sends>

{"ok": true, "chat": "default", "chats": ["default", "kitchen", "trinity"]}
```

```
POST /api/devices/pocket/chat
Authorization: Bearer <the key the satellite sends>

{"name": "kitchen"}
```

answered `{"ok": true, "chat": "kitchen"}`. The pick is the device's **Talks
in chat** setting, the same as typing it in Settings > Devices: what the board
sends lands there from now on, and the name comes back to its screen through
`POST /screen {"chat"}` for a board that states `screen.chat` in `/health`.
The chat open in the browser is not touched. The list is the one chat the
board talks in unless **Browse chats** is on for the device in Settings >
Devices (off by default, so a board's key reaches no chat but its own; a pick
of another name is then `{"ok": false}`). With it on: newest first, at most
40 plus the one it talks in, plain chats only: no private chat (not even as
`chat`, which is then `""`), nothing archived, no game or story session. A
name that is not in the list is `{"ok": false, "error": "..."}`. A Sapphire
without the doors answers 404; a board then shows the one name it is sent.

### The board reads its chat

A board with a screen opens on the conversation, not on a blank page:

```
GET /api/devices/pocket/history?before=&max=1500
Authorization: Bearer <the key the satellite sends>

{"ok": true, "chat": "kitchen", "before": 38, "total": 41,
 "messages": [{"who": "her", "text": "Soup, and the bread from yesterday."},
              {"who": "you", "text": "what's for dinner"}, ...]}
```

Newest first, whole messages, at least one, until `max` bytes (200 to 8000;
1500 if left out); each message is cut to 3000 bytes with `...`. `before` in
the answer is the cursor for the next older pull (`?before=38`); `0` means
nothing older. The words only: her thinking, file markers and the line that
names the device are left out, as are tool rounds. A private chat reads back
as `{"chat": "", "messages": [], "before": 0}`. The reader (`firmware/cyd`)
pulls this when it links, when its chat changes, and when you page back past
what it holds.

### What its light should show

The board holds one stream open:

```
GET /api/devices/den/events
Authorization: Bearer <voice key>
```

It answers server-sent events. Each is one line of JSON after `data: `.

| `state` | Meaning |
|---|---|
| `connected` | The stream is open. `now` is the time in seconds since 1970 and `tz` the zone as a POSIX string (`EST5EDT,M3.2.0,M11.1.0`): a board keeps local time from them |
| `thinking` | She is working on what this board heard |
| `standdown` | Sapphire's own microphone took the wake this board is recording: end the recording, send nothing, resting light |
| `tool` | She is using a tool. `tool_name` names it |
| `idle` | The turn is over |
| `error` | This board got no answer |
| `text` | A doorbell for a board with a keyboard: `msg`, `rev`, `have`, `done`. Pull the words, see "What was typed". Not a light state |
| `buttons` | What each press is set to: `bound`, see "A button was pressed". With `labels` (`{"a": "Lights off"}`) when a press is set to send her a message: its first words, for a board that draws its buttons on a screen. Sent only to a board that said it has buttons. Not a light state |

A line that starts with `:` arrives every 20 seconds and means nothing. When
the stream ends, open it again. A board only ever hears about its own turns.

## Reference for AI

This page is the wire protocol between Sapphire and her ESP32 / Pi satellites, for people writing firmware. To OPERATE a satellite (speak there, lights, screen, camera, IR) use DEVICES.md and your device_action / device_status tools.

- Pairing and flashing: System › Devices › + Add Satellite, then Flash (from the browser over Web Serial in Chrome/Edge, or from Sapphire's own computer). A board's chat is its "chat" setting on the Devices page.
- Trust: from firmware 0.9.4 (readers 0.5.2) Sapphire signs every call to a board (HMAC-SHA256 with an X-Board-Time header, never a Bearer token); an older board is sent its key as Bearer and asked signed again every 10 minutes. A board calls Sapphire's 12 device doors (/api/devices/{id}/wake, voice, room, text, press, ask, chats, chat, face/shown, history, events) with its own key.
- `GET /wakeword` must state `format` ("tflite" on an ESP32, "onnx" on a Pi) or no wake word model is ever sent to that board.
- Her voice is converted for a board in core/devices/voice.py only (fit for sentences, fit_pcm for the face stream): 16-bit PCM wav unless the board asks for ima_adpcm.
- Her face: a board whose screen states `av_tells` posts {"shown": bool} to /face/shown and is sent nothing while her tile is hidden.
- Backups onto a board's card are always sealed, never plaintext (checked by Sapphire and by the board).
- The glass (a board's screen): chat name and scene sync, frame streams paced to the board's fps, one JPEG per frame (256 KB cap).
- IR: a name from the IR library (user/ir/library.json), or two hex bytes.
- Full spec, every address and field: full=true. tests/test_docs_satellite_protocol.py runs this page's health example through the real driver and checks every address in the table.
