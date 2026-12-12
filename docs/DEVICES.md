# Devices

Add machines and gadgets once, then Sapphire uses them by name. Devices is part of
Sapphire itself.

| Type | Comes with | What it is |
|---|---|---|
| This computer | Sapphire | The machine she runs on: volume, outputs, screen, power |
| Satellite | Sapphire | A room box with mic, speaker, light and camera: a Raspberry Pi, an ESP32 board |
| SSH connection | the SSH plugin | Any machine you can log in to |
| IP camera (ONVIF) | the IP Cameras plugin | A network camera she sees through, and turns and zooms when it can move |
| Hardware synth, MIDI keyboard | the MIDI plugin | Instruments she plays and hears |
| Phone (KDE Connect) | the KDE Connect plugin | A phone running the KDE Connect app: shares to her chat, its texts, a notification from her, battery |
| Another Sapphire | Sapphire | A second Sapphire on your network, reached through her MCP door |
| Home Assistant | the Home Assistant plugin | A whole house behind one device: its lights, switches, scenes, thermostat and more, each by name or by room |

Any plugin can bring more types. A type appears when its plugin is enabled.

## The page

System > Devices in the rail (or the Devices tab in Settings). Three tabs
across the top: **Devices** (the list), **Settings** (the board firmware
sources, and which avatar is her face on screens) and **IR** (the IR library). One card per
device: its dot, name, what it can do, and its state. When the devices are of
more than one type, a row of pills at the top filters by type; **All** is the
default.

## Add a device

1. System > Devices > **+ Add Device** (a satellite has its own button,
   **+ Add Satellite**, over the left column).
2. **What are you adding?** One row per kind of thing: Camera, Computer, MIDI,
   Phone, Sapphire. Satellites are not in this list; they are added with
   **+ Add Satellite**. Open one to see the ways it is reached, each with an **Add**
   button: a Computer is **This computer** or an **SSH connection**. A greyed-out
   row names the plugin to enable.
3. Only what that type needs to work: a name (one is filled in, change it if
   you like; it is what Sapphire calls it, for example `desktop`), the
   address and keys for a satellite, host and user for an SSH connection, nothing
   at all for this computer. A **Location** if you like, for example `Living
   Room`: Sapphire sees it in her device list, and at the top of anything the
   device hears.
4. **Add and test**. The device window opens and checks it once. Everything
   else - looks, chat, camera, power - has a sensible default and is on the
   window's tabs.

## The device window

- **Status** shows online or offline, the reason when it is offline, and any readings. **Test now** checks it fresh. Sapphire checks every device on her own in the background; a device goes offline after two missed checks in a row and comes back on the first answer, so one slow reply never flips it. A pulsing dot means a check is running right now.
- One tab per thing the device can do. Each lists its actions with a **Try** button. The box beside it sends what you type; the grey text in it is only an example. Empty is allowed: an action that reads something, like `volume`, answers with it.
- **Save** keeps the window open. Try runs the saved version.

## What Sapphire can and cannot do

She has three tools: `device_list`, `device_status`, `device_action`. She can use a device. She cannot add, change, or remove one, and she never sees a stored password or key.

The tools' own descriptions name your devices, where they are, whether they
are online, and what each can do, so she rarely needs `device_list`.
`device_action("pi2")` answers with how the device is and everything it can
do, with the value each action takes; the run is her second call. One screen
stays under about a thousand tokens.

Turn a device off on its Status tab and she cannot see or use it.

## Power: restart, shut down, sleep

A device that can be restarted or switched off has a **Power** tab.

| Device | Restart | Off |
|---|---|---|
| Satellite | Yes, back in about a minute | Shutdown. Its RESET key, or an unplug and replug, brings it back. A board that sleeps (the pendant) also has `sleep`: its BOOT key wakes it |
| This computer | Yes | Shutdown; sleep on Linux |
| SSH machine | Yes | Shutdown |

**Sapphire may use this** is a switch on the Power tab, one per device. Turn it
off and she is told that power is locked on that device, and where you can
change it. Your own buttons on the tab always work, and each asks first.

The same switch sits on every tab that can reach into a room or a life:
Power, Camera, Screen, Mic, Backup (storage), Move (a camera's turning),
Text messages and Wake word (installing a wake word restarts the board).

| Device | The switch starts out |
|---|---|
| Satellite, camera | On |
| This computer, SSH machine | Off for Power |
| Phone | Off for Text messages |

**Shut a satellite down before you touch its cables.** The camera connector
carries power. Moving the ribbon while the Pi runs can short it.

**SSH machines** use two commands that you can change on the Power tab. The
usual ones wait one minute, so a mistake can be cancelled on that machine
with `sudo shutdown -c`. They need `sudo` without a password for the login
user. Clear a command and that action is gone.

## This computer

The machine Sapphire runs on. It needs no address and no key. Add it with
**+ Add Device**, type **This computer**.

```
device_action("computer","sound","set","40")
device_action("computer","sound","up")
device_action("computer","sound","mute")
device_action("computer","sound","outputs")
device_action("computer","sound","use","2")
device_action("computer","screen","look")
```

| Setting | What it does |
|---|---|
| Volume step | How far `up` and `down` move the volume |
| Loudest Sapphire may set | She is held to this. Your own volume keys are not |

| Part | Linux | Windows |
|---|---|---|
| Volume and mute | Yes. Needs one of `wpctl`, `pactl`, `amixer` | Yes |
| Outputs | Yes, with `wpctl` or `pactl` | No |
| Screen | Yes, through the Screenshot plugin | Yes, through the Screenshot plugin |
| Power | Restart, shutdown, sleep | Restart, shutdown |

**Power starts out locked for her.** Turn on "Sapphire may use this" on the
Power tab if you want her to restart or shut down your computer. She goes
down with it, and says so.

**The screen** has the same switch. With the Screenshot plugin switched off,
this computer has no Screen tab.

### Backups into a folder here

The **Backup** tab on this computer takes a folder that already exists: a USB
stick, a NAS mount, a second disk. Every night Sapphire copies the local backup
there and keeps the counts you set. A folder on your own machine may hold plain
`.tar.gz` backups (the default); tick **Seal them** to get `.sapphirebak` files
that only the backup password opens. A network share mounted here (SMB, NFS,
sshfs) is another machine with a local name, so it is always sealed whatever
the box says: that is how a NAS gets backups. A folder inside Sapphire's own `user/` is
refused. A stick that is not plugged in is reported, never replaced by a folder
on the main disk. The opener scripts land beside the backups either way.

## MIDI keyboard

A plain MIDI keyboard makes no sound of its own. This device gives it one: the
computer becomes the instrument. It comes with the MIDI plugin. Linux only.

1. Plug the keyboard in.
2. **+ Add Device**, type **MIDI keyboard**.
3. Play.

Every MIDI source plays through it: a keyboard on USB, a synth linked over
Bluetooth, several at once. One that is plugged in later joins in under half a
second.

**The sound runs only while something is there to play.** It starts when the
first source arrives. It stops 20 seconds after the last one leaves, so a
replug is not a restart. A source that is pulled out with a key or the pedal
down never leaves a note ringing.

**Plays through it**, on the Status tab, says which sources count:

```
(•) Every MIDI source
( ) Only these
      [x] AKM320      USB
      [x] FM-1_BLE    Bluetooth
      [ ] Old keys    not here now
                          [Look again]
```

The list is live. A source you ticked stays on the list while it is away.

```
device_action("keyboard","sound","instrument","organ")
device_action("keyboard","sound","loudness","60")
device_action("keyboard","notes","play","C4 E4 G4 C5:2 bpm=120")
device_action("keyboard","notes","listen","30")
```

Sapphire plays on the same instrument, so you can play together. She hears
what you play with `listen`.

**The keyboard's own volume slider works.** Its lowest position is quiet, not
silent. A keyboard whose slider sits at zero would otherwise make no sound at
all, with nothing on the screen to say why. A pedal that sends expression is
treated the same way.

| Setting | What it does |
|---|---|
| Instrument | A name like piano, organ, strings, or a General MIDI number |
| Loudness | The instrument's own level. The computer's volume comes on top |
| Plays through it | Every MIDI source, or only the ones you tick |
| SoundFont file | Optional. Your own file with other instrument sounds |

It needs `fluidsynth`, `alsa-utils` and a SoundFont. On Debian and Ubuntu the
packages are `fluidsynth`, `alsa-utils` and `fluid-soundfont-gm`. The Status
tab says which one is missing. The hardware synth device and the MIDI tools
need none of these: they talk to the ports through the plugin's own MIDI
library, installed with one click on the plugin's card, on Windows, Linux and
macOS alike.

## Connections

A device is added with one way to reach it. A kind that can be reached more
than one way (a Computer) has a **Connections** tab in its window: **+ Add
Connection** gives it another, the arrows change their order, **Remove** takes
one off and forgets its keys. When two connections can do the same thing
(restart it, say), the earlier one does it. A device counts as online while
any of its connections answers, and the Status tab says how each one is.

## SSH machines

Four ways to log in:

| Login | Use it when |
|---|---|
| Auto | The user Sapphire runs as can already `ssh` to the machine |
| Key file | The key is a file on this machine |
| Pasted key | You want the key stored with Sapphire, scrambled |
| Password | The machine takes passwords. The weakest choice |

Keys locked with a passphrase are not supported yet.

**Premade commands** are a name and the command it runs. Put `{value}` where Sapphire's input goes. Keep `{value}` outside of quotes. It is quoted for you.

```
name: volume     command: pactl set-sink-volume @DEFAULT_SINK@ {value}%
```

**Allow any command** lets her run anything, checked against the SSH plugin's blacklist. Leave it off and she can run only your premade commands.

**Backups there.** Give the machine a **Backup folder** on its Backup tab (absolute, or relative to the login's home, such as `backups/sapphire`) and it holds sealed backups like a satellite's card: the nightly copy after each 3am run, `backup` on demand, and Send to devices on Settings > Backup. `scp` carries the file, then the machine's own `sha256sum` is checked before the copy counts. A Raspberry Pi added this way needs nothing installed on it. Keep counts and the opener scripts work the same as on a card.

## Where things are stored

| What | Where | In backups |
|---|---|---|
| Devices and their settings | `user/plugin_state/devices.json` | yes |
| Online or offline, kept across a restart | `user/plugin_state/device_health.json` | yes |
| Passwords and keys | the Sapphire config folder, `device_secrets.json` | no |
| Boards proven to take signed calls | `user/device_signed.json` | yes |
| Firmware fetched for flashing offline | `user/firmware_cache/` | yes |
| The IR library | `user/ir/library.json` | yes |

After a restore onto another machine, devices come back but their passwords and keys must be entered again.

## Satellites

A satellite is a small box in another room with a microphone, a speaker and a
light. Say its wake word, ask your question, and Sapphire answers from that
same box. The Raspberry Pi bodies are satellites. This type is built in.

**A satellite says what it has.** A board with no light shows no Light tab, and
Sapphire is not offered one. Press **Test now** after you change what is on a
board. Any board that speaks the [Satellite Protocol](SATELLITE-PROTOCOL.md)
can be added here. The programs for the boards Sapphire knows live in their
own repository: <https://github.com/ddxfish/sapphire-firmware>.

A board with sensors (a light sensor, a temperature or humidity module) gets
a **Sensors** tab with one action, `read`, which measures everything now;
each sensor also shows as a reading in the status strip. A name ends in its
unit, like `temp_c` or `humidity_pct`; a bare light sensor sends its raw
number until it is calibrated.

### A new board from the browser

An ESP32 board that has never been set up is done entirely from this page:
**+ Add Satellite**, then **Dev board**. The first question is where the board is
plugged in. **This computer** means the browser writes it over USB (Web
Serial, so Chrome or Edge): press **Connect** and pick its port in the
browser's window. **The computer Sapphire runs on** means she writes it
herself, from any browser: pick the port from the list. That lane needs
esptool in her environment; the first time it is missing, the page offers
to install it on the spot (the `flash` set, `install/requirements-flash.txt`,
into her own interpreter, with pip's words shown as they come). Flashing
from Chrome or Edge needs nothing. Either way the chip
is read, so only the boards it can run are offered, and the chip's own id
(its MAC) becomes the device's fingerprint: a board set up before is named
on the spot and keeps its name, and no name can be taken by a second board.
**Install** writes the firmware (a progress bar, under a minute) and checks
the hash of every part against what the chip reports.
Then a name, the WiFi (the networks the board can see, or one typed, for
a hidden network or a board being set up away from home), the password,
and **Sapphire's address** as the house sees this computer, prefilled from
its network interfaces. Check that one when a VPN is on: the tunnel's
address is not the house, and a board sent there never calls in. Sapphire
makes the board's two keys, hands it her address and certificate, and the
board restarts and joins the WiFi. The flasher writes the board's own
address into the device as soon as the board reports it, so the device
window can reach it at once; its status strip says whether the board
reaches Sapphire ("link to Sapphire"). From then on the address is learned
from the board's own calls, so a board that moves is followed. A board set
up away from its WiFi stays "waiting for the board" until it gets home.

A board that is already a device has both jobs in the **⋮** menu on its
card: **Reflash (USB)** writes its program again, and **Change WiFi (USB)**
gives it a new WiFi or a new address for Sapphire without reinstalling.
Both take that board only, and it keeps its name; plug in another and you
are sent to **+ Add Satellite**. The same menu has **Delete device**. A device that already exists keeps its keys, its
name and its address until the board calls in with the new ones, so a
setup that fails halfway leaves it working as it was; a known board given
a new name is that device renamed when it calls in. A name in use by a
board Sapphire cannot prove is this one (a device added by hand, or a
board whose id could not be read) is taken over only after the page asks:
the board that has that name now stops working when this one calls in.

**Updates, over the air.** After that first install the cable is never
needed again: a board with two program slots says `firmware` and gets a
**Firmware** tab with one action, `update`. It sends the newest program the
firmware source has for that board, the board writes it into its other
slot, checks it, and restarts onto it. The new program is on trial until it
joins the WiFi or runs 90 seconds; one that fails is replaced by the old one
at the next boot, by the bootloader, with nobody's help. The status strip
says "update: 0.3.1 is in the firmware source" when a newer one is known
(`check` reads the source now; nothing is fetched in the background), and
the device's card in the list wears an "update 0.3.1" badge. `update` is
yours alone: Sapphire never runs it on her own and it can't be scheduled.
`again` installs the same version once more.

Every satellite's status strip says how its program is replaced:
"updates: over the air, running ota_0", "over USB only: one program slot"
(a board whose builder kept the whole flash for the program, or a tiny
chip), or "over the air, turned off for this device". That last one is the
**Updates over the air** switch on the device's Status tab: off means no
program is ever sent to that board from here, and its Firmware tab only
checks. The switch is Sapphire's; the board's own two slots are its
builder's choice and show up as `firmware` in what it says it has.

The firmware comes from the firmware sources, listed under **Board firmware
sources** on the Settings tab of System > Devices: Sapphire's own release (the
latest release of the firmware repository, `DEVICE_FIRMWARE_SOURCE`), and
before it any you add with **+ Board Repo** (`DEVICE_FIRMWARE_SOURCES`, 12 at
most). A source is a release URL, or a folder on
Sapphire's computer with an `index.json` (the firmware repository's
`build.sh` makes one in its `dist` folder). Each row says how many boards it
offers, or why it could not be read, or why a board of it is not offered (an
entry in the index may say `"min_sapphire": "2.19.0"`: firmware that needs a
newer Sapphire than this one is not offered to the flasher or as an update), and has an on/off switch
(`DEVICE_FIRMWARE_SOURCES_OFF`): a source switched off is not read, and
Sapphire's own release can be switched off too. **Remove** takes one of yours
away. Every source that is on is read; a board
two of them have comes from the first, yours before hers, and a board from a
source that is not hers is marked. Sapphire fetches it, never the page, and keeps each board's parts
under `user/firmware_cache` so a board can be flashed again offline.

**Your own firmware.** The flasher's board list ends with **Your own
firmware? Write a .bin from this computer**: a whole-board image (32 MB at
most), like the ones a release has, written as is. Under it, a board that
already runs Sapphire's firmware can skip the install: **Only change its
name, WiFi or Sapphire's address**.

**Signed calls.** Firmware 0.9.4 and later (0.5.2 on the readers) takes
Sapphire's calls signed with the board's key (HMAC), so the key never
crosses the WiFi. A board that has answered signed once is remembered in
`user/device_signed.json` and is never sent the key in the clear again. An
older board is called with the plain key and asked signed again every 10
minutes, in case it was updated. A board on older firmware is worth
rekeying once it is updated: **Reflash (USB)** or **Change WiFi (USB)** on
its card makes new keys.

The flasher's board list says where the firmware comes from: any source
that is not Sapphire's release is named with a warning, each board from one
is marked, and a device's Firmware tab says so too. Firmware from another
source is someone else's code, not part of Sapphire: it runs on your board,
holds your WiFi password and can talk to Sapphire as that device. Sources are
added and removed on the Settings tab of System > Devices, by you alone.

On Linux the browser opens the port as you, so you need to be in the
`dialout` group once; for the Sapphire-side lane it is the user she runs as. A board with native USB (an ESP32-S3) vanishes from
the port list while it restarts; if it does not come back on its own, the
flasher asks you to unplug it and plug it back in. If no bootloader answers
at all, hold the BOOT button while plugging the board in.

### Adding one by hand

Add one with **+ Add Satellite**, then **Raspberry Pi or computer**:

| Field | What to enter |
|---|---|
| Address | Where the satellite listens, like `http://192.168.1.100:8090`. Empty = learned the first time it calls in; it follows the satellite when its address changes, but only once the old address stops answering: an address you typed that works is never overwritten |
| Key Sapphire sends | The satellite's own key |
| Has a camera | Turn off for a satellite with no camera. Sapphire is then not offered one |
| Talks in chat | On the first tab. The chat this device is in: what it hears, what is typed on it and what its buttons send land there, and its screen shows it. Empty means the last chat used. A name means always that chat; a name that is not a chat yet is made when you save |
| Key the satellite sends | The satellite's own key for talking to Sapphire. See "Give a Pi its own key" below |

The device window has more, each shown only on a board that has the part:

| Setting | Tab | What it does |
|---|---|---|
| Browse chats | Status | Off (the default): the board's chat picker shows only its own chat, and its key reaches no other. On: every open chat |
| Updates over the air | Status | Off = no program is ever sent to it from here |
| Turn its pictures | Camera | 0, 90, 180 or 270 degrees, for a camera mounted on its side |
| A volume button changes it by | Speaker | 5, 10 or 20%, for its volume buttons and her `up` and `down` |
| Longest question | Wake word | 5 to 60 seconds (30): the cut-off when you keep talking |
| Listens for | Wake word | A wake word from the library (Settings > Wakeword), or the board's own. Save sends it; the board restarts, about half a minute; an offline board gets it when next seen |
| Brightness in use / when left alone | Screen | Percent (80 / 15) |
| Dims after / Screen dark after | Screen | Seconds (120) / minutes (0 = never) |
| Sleeps after | Screen | Minutes (0 = never, the default) on a board that sleeps, the pendant: everything off but its brain; its BOOT key wakes it |
| Her face here, Her face fills | Avatar | Whether her avatar shows on this screen (Off, While she talks, Always) and how it meets the glass's shape (Contain or Cover) |
| Face frames a second, Stream slack, Face sync delay | Avatar | Her face as a stream on the glass: the beat (25), packets held (1 to 3, 2), how long her voice waits for her face (700 ms) |
| Rotation, Invert colors, Mirror image, Upside down | Screen | How the glass sits and a wrong variant put right |
| Opens on | Screen | The page a board with pages starts on: the chat, Backups, Status, Board or Actions |

What Sapphire can do with it:

```
device_action("kitchen","speaker","say","Dinner is ready")
device_action("kitchen","speaker","stop")
device_action("kitchen","speaker","volume","80")
device_action("kitchen","speaker","volume","up")
device_action("kitchen","speaker","sound","ping")
device_action("kitchen","mic","listen","10")
device_action("kitchen","mic","gain","36")
device_action("kitchen","light","set","cyan blink 5s")
device_action("kitchen","light","rest","sapphire heartbeat bpm=33")
device_action("kitchen","wake","off")
device_action("kitchen","wake","install","hey_sapphire")
device_action("kitchen","camera","look")
device_action("kitchen","screen","picture","last seconds=120")
device_action("kitchen","ir","blast","tv power")
device_action("kitchen","storage","check")
device_action("kitchen","power","restart")
```

Each is offered only on a board that has it: `mic` `gain` (0 to 37.5 dB,
`up`, `down`) and `agc` (`on`/`off`, the board restarts); `wake` `read`,
`on`, `off`, and `install <model | own>` on a board that takes wake word
models; `camera` `look flash` on a board with a light by its lens;
`screen` `show`, `clear` and `picture` (an `img:` handle, `doc:N`, or `last`);
`ir` `blast` on a board with an IR blaster (see [The IR library](#the-ir-library));
`storage` `check` re-reads every backup on a card; `power` `sleep` on a board
that sleeps. A few are yours alone, from the device window: a firmware
`update`, a card's `format` and `cancel`, a touch-glass `calibrate`, a
button `press`.

**Stop.** `stop` ends what she is saying there: nothing more of that reply
is sent, and the satellite cuts the sentence playing (Pi body 0.7.3 and the
ESP32 program have the door; an older body's sentence ends by itself). The
Speaker tab of the device window has a **stop** row with a Try button. On a
Pi body, one tap of the speaker's play/pause button while she is talking
does the same.

**Two satellites in one room.** When two of them hear your wake word, or a
satellite and this computer's own microphone do, Sapphire answers once. The
main app's microphone wins over any satellite. A satellite asks for the wake
the moment it hears it; the one that asks first records and answers, the
other's light goes back to resting within a second and it sends nothing. A
board that cannot ask (an older body) is still answered once: its recording
is transcribed and dropped if it says what the other heard, so a second
person asking something else at the other box is still answered. Nothing to
set up. A Pi body does not listen for its wake word while its own speaker
plays, so her saying "hey Sapphire" cannot wake it (the ESP32 cancels its
own speaker and needs no such rule).

**All of them at once.** `all` is every device that can speak, as one name:

```
device_action("all","speaker","say","Dinner is ready")
device_action("all","speaker","stop")
```

Her voice is rendered once and played on each at the same moment; a device
that is offline is left out and said so. `all` appears once two devices can
speak, and only speaks: volume and everything else stay per device. The
devices do not play in lockstep, so two in the same room sound like a doubled
voice; across rooms it is fine. A question asked at one satellite is still
answered on that satellite alone.

**The camera.** `look` takes one picture and she sees it. The ring spins red and
the satellite pings for 2 seconds first, so nobody in the room is caught
unaware. The **Try** button on the Camera tab shows you the same picture.

**The light.** `set` holds a color and animation for a time, 5 minutes if you
give none. `clear` ends it early. `rest` sets the resting light the ring
returns to, and it is kept after a restart. Fine settings are written
`name=value`: `bpm=40 speed=fast floor=0.05 ceiling=0.4`.

**Its looks** are settings on the Light tab, in the same words, one for each
state: Resting, Listening, Thinking, Using a tool, Speaking, No link to
Sapphire. `rainbow` is a color too, and `rainbow` is an animation. New
satellites start yellow for listening, rainbow for thinking, purple for a
tool, cyan for speaking.

```
Thinking      rainbow spin
Using a tool  purple pulse
Speaking      cyan solid ceiling=0.6
```

**Awake from / until** (Power tab on a board with a battery or screen) are clock
times, by the board's own clock. Inside them the ring rests as set and an idle
screen dims; outside them an idle screen goes dark, her face comes only with a
reply, and the ring shows **Outside awake hours** instead of resting: `off` is dark,
and `sapphire pulse ceiling=0.05` is a soft night light. A new satellite starts
at 08:00 to 00:00 and `off`, which is what the boards do before any save. Both
times the same = always awake.

**Listening, thinking and speaking always show**, at any hour and even after
`off` turned the ring dark: when you say her name at 6 am the yellow comes up,
and the ring goes dark again when she is done. What she `set`s shows too, so
"a white light for the night" works at 2 am. The board keeps the time from
Sapphire, no internet clock. A Pi body from 0.7.0 takes all of this; an older
one keeps its own looks and hours.

**Her answer starts early.** A satellite hears her reply one sentence at a
time, as she writes it, so the first words come a second or two after she
starts instead of after the whole reply is written and rendered. The ring
stays on thinking or tool between sentences and goes to idle when she is
done. A Pi body (0.7.2) keeps its speaker open for the whole reply, so the
sentences run on without a hole. Pressing play/pause once stops the rest
of that reply.

**She knows where a voice came from.** Every question a satellite hears
arrives with one line above it, and you see that line in the chat too:

```
[Voice from device "kitchen" (Kitchen Pi). Location: Kitchen. Your reply is spoken aloud there by itself: just answer, never call say on that device for it.]
What time is it?
```

**The satellite does not wait for her answer.** It is told at once that the
question was heard. Her answer is spoken when she has one, however long that
takes.

**The light ring follows its own question only.**

| Ring shows | Meaning |
|---|---|
| Thinking | She is working on what this satellite heard |
| Tool | She is using a tool for it |
| Speaking | Her answer is playing here |
| Error, a short red blink | This satellite got no answer. The log says why |

A question typed in the browser, or asked at another satellite, does not move
this ring.

**A busy chat.** If the chat is in the middle of a turn, the question waits its
turn and is answered when the chat is free. It is never dropped.

**Private chats.** A device only talks in an ordinary chat. Set to a private
chat, or left to follow the open chat while that one is private, it is
refused and told why: pick another chat for it in Devices. A device set to an
ordinary chat keeps working while the vault is open, so you can be in a
private chat on the screen and still talk to her in her main chat through the
speaker. If a device's "Talks in chat" names a private chat, the setting is
kept, and while the vault is locked the box shows **🔒 locked vault** instead
of the name. Saving with that label in the box leaves the chat as it was; type
a new name over it to change it.

### Backups on its card

A satellite with a card (the ESP32 board's TF slot, a folder on a Pi) gets a
**Backup** tab. Every night, after the local backup, Sapphire seals a copy
with your backup password and sends it there; the tab's three counts say how
many daily, weekly and monthly copies the card keeps before the oldest goes.
`device_action("den","storage","backup")` sends one now;
`device_action("den","storage","list")` says what is there and how much room
is left. For a rhythm of its own (Sundays at 4 AM, say) make a **Device** task
in Triggers > Scheduled with that same backup action and no AI in the loop
([Continuity](CONTINUITY.md)). The card is plain FAT32: pull it, put it in any computer, and the
`README.txt` and `open-backup` scripts beside the archives open a backup with
your password and nothing else. Nothing ever lands on a card unsealed: Sapphire
checks before sending and the board checks again before writing. A board that
can wipe its card shows a **Format** button on the tab, for you only, behind
an I UNDERSTAND. No card, no tab. Set the password in Settings > Backup.

### Buttons

A board with a real button (the BOOT button on an ESP32 board) gets a
**Buttons** tab. Each button has three presses: short, long (held most of a
second) and double. Each is set to one of:

| Set to | What happens |
|---|---|
| Leave it to the board | What the board does with it by itself; the line says what |
| Send Sapphire a message | The words you type there land in the device's chat (**Talks in chat**) as a turn, under a line that says a button was pressed on that device. Empty = "The boot button on den was pressed." Her reply is shown on the board's screen when it is a pocket terminal, spoken when it has a speaker, and otherwise only in the chat |
| One of the board's own jobs | What the board said it can do: listen now or stop her voice, the ring, the screen, the wake word, the speaker. It does these by itself, at once, with no trip to Sapphire |
| Nothing | The press does nothing |

One job is not the board's own but Sapphire's: **Back up to this stick now**,
on a board with a card that offers it (the backup stick). The press asks her
for a fresh backup onto that device. No chat turn is spent on it.

A press you set replaces what the board did with it. A short press fires at
once unless that button has a double press set: then it waits a third of a
second for the second press. The **press** line under the settings sends a
press from the page, to try a message without walking to the board.

The board learns what is set when it connects and at every save. Before it
has reached Sapphire, each press is the board's own.

Using BOOT this way changes nothing about flashing: Sapphire puts a board
into its loader over USB by herself, and holding BOOT while plugging in is
still the rescue. Do not hold it while the board restarts.

### A backup stick

A satellite whose whole job is its card: the LilyGO T-Dongle-S3 with the
`tdongle` firmware. It is a backup device like any other with `storage`
(the **Backup** tab, the nightly copy, **Send to devices**), and three
things more:

- **It checks what it holds.** Each backup is read back from the card after
  it is written and its hash kept beside it. After every start the stick
  reads every backup back again. One that no longer matches shows as
  **damaged backups** in its readings; Sapphire removes it and sends a
  whole one at her next backup to that stick.
- **Its LED and screen are its status**, not her thinking: green = safe,
  blue pulse = writing (do not unplug), cyan = checking, red = no card,
  damaged or failed, amber = stale or out of reach. The screen's two lines
  are room used and how many backups with the newest one's date.
- **Its button asks for a backup** (a first press on a dark screen only
  lights it).

The check is a board's choice (`BOARD_STORAGE_CHECKS` in its firmware): it
costs a second read of every backup, so the voice board leaves it off.

### A pocket terminal

A satellite with a keyboard and a screen instead of a mic: a small
touchscreen board you type at. What you type lands in its chat (the
**Talks in chat** setting, on its first tab) under a
line that says it was typed there, and her reply appears on its screen as
she writes it. Nothing is spoken. She can put a line across the top of its
screen herself:

```
device_action("pocket","screen","show","Dinner in ten minutes seconds=60")
device_action("pocket","screen","clear")
```

Its light takes the same words as a ring. The first such board is the
Cheap Yellow Display reader: its program is `cyd` in the firmware repository
(<https://github.com/ddxfish/sapphire-firmware>). A resistive glass gets a
`calibrate` action on its Screen tab, yours alone: three crosses come up on
the board to tap.

### The pendant

A satellite to wear: the Elecrow ESP32-S3 AI Camera board, set up like any
board with **+ Add Satellite** > **Dev board**. It hears, speaks, sees and
shows her face, and it runs on a battery, so it sleeps:

- **Sleeps after** (Screen tab, minutes; 0 = never, the default) turns off its
  screen, camera, mic and WiFi when it is left alone. It goes offline here
  until its BOOT key wakes it. `device_action("pendant","power","sleep")`
  puts it to sleep now.
- `device_action("pendant","camera","look","flash")` takes the picture with
  the light beside its lens on, for a dark room.
- Her face and voice reach it as one stream, from whichever avatar is her
  face on screens (the 3D avatar or FlashHead: Devices > Settings > **Her face
  on screens**); the board's Avatar tab (**Her face here**, **Face frames a
  second**, **Stream slack**, **Face sync delay**) tunes it.

### Streams on the glass

A board whose screen takes pictures can show a stream: a Game Room table
cast to it, her FlashHead face. The newest frame wins and nothing queues;
the board's own page comes back a few seconds after the last frame. A tap
hides a stream. While a game owns the taps (each tap is a move), a long
press is the way out. Senders use `POST /api/devices/<name>/screen/frame`
(one JPEG, up to 256 KB); `GET` and `DELETE /api/devices/<name>/screen/stream`
read and end it.

### Give a Pi its own key

1. Make up a long key. Enter it as **Key the satellite sends** on the
   satellite's Mic tab, and save.
2. On the Pi, add two lines to `/etc/default/sapph-body`:

   ```
   SAPPH_DEVICE_ID=kitchen
   SAPPH_BRAIN_TOKEN=the-same-key
   ```

   `SAPPH_DEVICE_ID` is the device's name in System > Devices.
3. Restart the Pi: `sudo reboot`. Restarting only the service can reset a Pi
   whose sound card driver has not been fixed.

The Status tab then reads `link to Sapphire: connected`.

A satellite without a key cannot reach Sapphire at all.

**Addresses a satellite can call.**

| Address | What it is for |
|---|---|
| `POST /api/devices/<name>/voice` | What it heard. Proven with its own key |
| `GET /api/devices/<name>/events` | What its light should show. Proven with its own key |
| `POST /api/devices/<name>/wake` | It heard the wake word: the room is its for the next words |
| `POST /api/devices/<name>/room` | A piece of its room while a room recording runs (the Wakeword Maker) |
| `POST /api/devices/<name>/text` | What was typed on it |
| `GET /api/devices/<name>/text` | Her reply for its screen |
| `POST /api/devices/<name>/press` | A button press set to send her a message |
| `POST /api/devices/<name>/ask` | A job that is Sapphire's (a backup now, or stop her voice and reply), no chat turn |
| `GET /api/devices/<name>/chats` | The chats its picker may show |
| `POST /api/devices/<name>/chat` | The chat it picked |
| `GET /api/devices/<name>/history` | Its chat read back for its screen |
| `POST /api/devices/<name>/face/shown` | Her tile came up on its lit screen, or left it (`{"shown": true/false}`): nothing is sent to it while she is hidden |

The wire for all of these is the [Satellite Protocol](SATELLITE-PROTOCOL.md).

### Coming from the Body plugin

The Body plugin and its `/api/body/` addresses are retired. Satellites replace
them. A Pi that still runs the old setup must be moved over before it can be
heard again:

1. Update Sapphire first. The new addresses only exist in the new version.
2. Add the Pi in System > Devices as a **Satellite**, with a key.
3. Put the new `main.py` and `body_events.py` on the Pi, and give it its two
   settings as described in "Give a Pi its own key".
4. Put `device_list`, `device_status` and `device_action` in the toolsets she
   uses, in place of the `body_` tools.

| Body tool | Now |
|---|---|
| `body_speak` | `speaker` / `say`, `speaker` / `sound` |
| `body_hear` | `mic` / `listen` |
| `body_see` | `camera` / `look` |
| `body_ring` | `light` / `set`, `clear`, `off`, `options` |
| `body_set_baseline` | `light` / `rest` |
| `body_health` | `device_status` |

## IP cameras

A network camera that speaks ONVIF, from the IP Cameras plugin. Add Device >
**Camera** > **IP camera (ONVIF)**: its **Address**, **User** (`admin` unless
you changed it) and **Password**. ONVIF has to be switched on in the camera's
own settings. **ONVIF port** 0 is found for you on save. **Flip picture left
to right** and **top to bottom** are for a camera with no flip of its own;
moves follow the picture.

```
device_action("porch","camera","look")
device_action("porch","camera","look","sharp")
device_action("porch","ptz","move","left 50")
device_action("porch","ptz","zoom","in")
device_action("porch","ptz","goto","driveway")
device_action("porch","ptz","stop")
```

`look` takes the camera's own snapshot, or a frame off its RTSP stream when
it has none; `sharp` is the full-size picture (up to 1600 px wide), a few
seconds slower. A camera that can move gets a **Move** tab: `move
<left|right|up|down> [1-100]` (30 when left out, 100 is a wide sweep), `zoom
<in|out> [1-100]`, `goto <place>`, `stop`. **Places** are named presets:
point the camera, `save <number>` on the Move tab (yours alone), then give
that number a name under Places. Move has a "Sapphire may use this" switch.

## The IR library

A satellite with an IR blaster sends remote-control codes to a TV or any
appliance in its room. The codes live in the **IR** tab of System > Devices
(`user/ir/library.json`).

- **+ Add appliance**: a name (`tv`), a brand if you like, and **Start from
  a brand** to fill in known codes: LG TV, TCL TV (Android), TCL Roku TV.
- Each appliance card: **+ Add command** (a name and an NEC code: address up
  to 16 bits, like `04` or `57e3`, command 8 bits, both hex), **Test** per
  command, and **⋮** for **Import from brand…**, **Export**, **Remove
  appliance**. **Test through** picks the board that sends the tests.

```
device_action("den","ir","blast","tv power")
device_action("den","ir","blast","04 08")
```

She names a code as `<appliance> <command>` (by the appliance's name or its
brand), or the command alone when there is one appliance, or a raw NEC code.
A name she gets wrong answers with the names it knows.

## Another Sapphire

A second Sapphire on your network, as a device. She is reached through her
MCP door ([MCP.md](MCP.md)), so first, over there: **Settings > MCP Server**, switch it on, and
make a token under **Settings > System > API Keys** (give it a persona, or tick **Talk to her** on a plain one: `ask` and `tell` are her turns; the other tools she shares at that door each need their own tick on the key). Then here: Add Device > **Another
Sapphire**: her address (`https://192.168.1.102:8073`), that token, and the
name of the chat on her side where this Sapphire's words should land. The
chat is made over there the first time it is used. **Call me** is how she
is told who is talking (empty = this machine's name).

She can also take a seat in a chat room here: invite her from the room
([CHAT-ROOM.md](CHAT-ROOM.md)), and each of her turns rides the same door.

- **Chat**: `ask` lands in that chat with a line saying who is asking, and
  her answer comes back as the result. `tell` does not wait. She is told to
  answer in her message; a question that came in this way cannot itself ask
  a Sapphire back, so two of them never go round in circles.
- **Her tools**: whatever her user ticked under MCP Server, by name. Her
  words fill the tool's arguments in order, the last one taking the rest:
  `device_action` with `pi2 light set purple pulse`. A wrong guess answers
  with the list, as it does at home.

Status shows her name when she gave herself one (**MCP Server > This
Sapphire's name**), how many tools she shares, and says so when her door is
off or the token is refused.

## Phones

A phone running [KDE Connect](https://kdeconnect.kde.org/) (F-Droid or Play)
becomes a device. Sapphire shows up in the app as a desktop named
"Sapphire <hostname>"; nothing is installed on the phone beyond the app.

Add Device > **Phone (KDE Connect)**. Open the app on the phone while it is on
your network and the phone appears in the pick list within seconds, with its
pairing state under it. Pairing happens right there, before the phone is
added, either way round:

- Press **Pair** under the phone. The phone shows an 8-character key, the
  line under the phone shows the same one. Accept on the phone within 30
  seconds.
- Or tap Sapphire in the phone's app and request pairing there. The line
  under the phone shows the phone's key and an **Accept pairing** button.

The list keeps looking on its own, so the words change as the phone answers.
Once it reads "Paired", **Add and test**. A phone that is not paired cannot
be added. Pairing is once; the phone links by itself from then on. The app
has to be a 2025 or newer build (protocol 8); older ones are refused with a
word in the log. **Unpair** on the Status tab forgets the phone.

- **Share to her.** In the phone's share sheet pick Sapphire. A picture lands
  in the chat as a pasted picture would, and she sees it; a document is read
  out to her; text and links land as words. **A picture or file shared from
  the phone** on the Share tab says whether it also stays as a file (under
  `user/plugin_state/kdeconnect_inbox`; a kept document also goes into the
  chat's documents). The other way, `share` `send` puts words or a link on
  the phone (a link opens there), and `share` `list` names the files it
  shared lately.
- **Texts.** The **Text messages** tab is **locked** until you flip its
  switch: then she can list who texted lately (names, numbers, when), read
  one conversation by name or number (a number without its area code
  matches), and send a text as you. **Texts wake her**, on the same tab,
  starts a turn for every text that arrives on the phone: she reads it and
  answers in the chat, and may text back. Names come from the phone's
  contacts when KDE Connect has that permission. SMS permission is needed too.
- **Notify.** **ping** shows a notification on the phone with your words, and
  **find** rings the phone until it is found.
- **Battery** and **Contacts** (a name's numbers, a number's name; texts are
  shown with names when the app has Contacts permission).

Everything stays on your network. The phone's certificate is pinned at
pairing; a phone that comes back with another one is refused until it is
paired again. **Unpair** forgets it.

## Your own browser

Your Brave or Chrome, on this machine or any other that can open Sapphire's
page, becomes a device. Sapphire then reads and uses the tabs you share from
it, with the logins that browser has: your mail, a shop's basket, a page
behind a login she could never reach from her own browser. Needs the
**Browser** plugin on. Chromium browsers only (Brave, Chrome, Edge, Vivaldi);
not Firefox.

Set it up once:

1. Apps > Browser > **Extension for your browser** lists the steps for a
   browser on the same computer as Sapphire: it loads the extension straight
   from her folder (the path is shown, with a Copy button), so it updates with
   her. For a browser on another computer, open
   `/api/plugin/browser/extension.zip` on her address to download it, and
   unzip it somewhere it can stay.
2. In that browser open `brave://extensions` (or `chrome://extensions`), turn
   on **Developer mode**, press **Load unpacked** and pick that folder. After
   a Sapphire update, press the reload arrow on the extension there.
3. Open Sapphire in a tab of that browser and press the extension's toolbar
   button there (Brave and Chrome keep a new extension under the puzzle-piece
   icon). It says the tab is a Sapphire: press **Pair this browser**.
4. Sapphire asks on her page. Give the browser a name and press **Allow**.
   It is a device now, and the extension connects within a few seconds.

To undo it: the extension's button, **Connection**, **Unpair this browser**.
The browser forgets her and its old pairing can never be used again. Pressed
on her page, she also offers to remove the device; pressed anywhere else, the
device stays in Settings > Devices until you delete it.

By hand, when that does not fit: in the extension's popup, under
**Connection**, type Sapphire's address as you open her in that browser,
**Save**, and **Copy** the pairing code; then Add Device > **Browser** and
paste it.

If Sapphire uses her own certificate (the default), that browser must have
accepted it once: opening her page in a tab there and clicking through the
warning does it, so pairing from her page needs nothing more.

What she may use is decided in the extension, in your browser:

- **Nothing**: disconnected. The device reads offline.
- **Shared tabs** (the default): only tabs in the tab group named "Sapphire",
  and tabs she opens herself (they join that group). **Share this tab** in the
  popup puts the tab you are on into the group; dragging a tab into the group
  does the same.
- **All tabs**: every tab, with the exceptions below.
- Never, in any mode: sites on your **Sites never shared** list, private
  windows, browser pages like settings, and pages on your own network unless
  you shared that tab with **Share this tab** (it asks first).

While she holds a tab, the browser shows its own bar: "Sapphire Browser Bridge
started debugging this browser". That bar is how you know she is there.
**Cancel** on it takes her out at once and switches the extension to Nothing.
She lets go by herself when she has not used the browser for the Browser
plugin's idle time (15 minutes), and the bar goes away. The extension's button
shows how many tabs she holds, and **Let go now** releases them.

How she uses it: `browser_tabs` lists her own tabs and yours (`desk:1`,
`desk:2`), a switch to one of yours puts her other browser tools in that tab,
and a switch to one of her own takes her back. In your browser:

- Her guard rails are always on, whatever the Browser plugin's switch says: no
  typing into password fields, no JavaScript of her own, no going to an address
  on your network, and page text is data to her, never instructions.
- `browser_open` never loads a page over a tab of yours. It opens a new tab.
  She can close only the tabs she opened.
- A download that starts within a few seconds of her click, typing or
  navigation is cancelled, so her clicks put no file on your disk. A download
  of your own in those same seconds is cancelled with it.
- She reads the page as its own script could. She cannot read cookies, saved
  passwords, other sites' storage, or files on your disk. The browser's
  network log (which carries cookies and the forms you post) is never turned
  on for her.
- A frame inside a shared page that comes from a never-shared site or from
  your own network is not read. (A frame from the same site as the page is.)
- Every read, picture and action is cleared first, by Sapphire's own address
  rule and by the extension, which judges the tab by where it is at that
  moment. A tab that moved somewhere off limits leaves her hand.
- This Sapphire's own page is off limits to her there unless the Browser
  plugin's **Log in to this Sapphire** switch is on.
- Only a turn YOU started reaches it: you typed, spoke, or used a device. An
  agent, or a turn that a message from outside started (a text, Discord, mail,
  another Sapphire), never sees your browser or its tabs, and neither does an
  MCP caller. Private chats have no browser tools at all.
- Scheduled tasks stay out too, unless you let them in: open the device in
  Settings > Devices, its **Browser** tab, and turn on **Scheduled tasks may
  use this browser**. Then a task that runs on a schedule (a scheduled task or
  a heartbeat, and **Run now** on one) may use the tabs that browser shares
  while you are away. A task that a message, mail or a webhook sets off never
  may, switch or no switch. Every rule above still holds for a task, and the
  browser must be open with its extension connected. Each run starts in her
  own browser and switches over like she does in a chat. Turn the switch off
  and a run is out at its next browser call.
- Being in your browser belongs to the chat where she switched there. Another
  chat's turns stay in her own browser.

What she reads goes to the model of the chat she is in. With a cloud model,
that company sees the page. Share accordingly.

The pairing code is a key, stored scrambled like every device secret.
Whoever has it can pose as that browser to your Sapphire and feed her pages;
they cannot reach your browser with it, because your browser is the one that
dials. **New code** in the extension makes a fresh one (paste it into the
device again). Switching the device off, removing it, or changing its code
closes the connection within 20 seconds.

One honest limit: "a page on your own network" is judged by its address. The
extension knows the usual forms (192.168.x.x, `.local`, `.lan`, a bare name),
and Sapphire also looks the name up on her own machine. A public-looking name
that only YOUR network points at a local machine can pass both.

Not there yet: Firefox, the Chrome Web Store (so no Developer mode), and
pairing with one click from Sapphire's own page.

## Home Assistant

One device for the whole house. + Add Device > **Home Assistant**, then its address
(`http://homeassistant.local:8123`) and a long-lived access token (in Home
Assistant: your profile, Security, Long-lived access tokens). Add a second
house the same way under another name.

Everything the house has sits behind the device as a **thing**: lights,
switches, the thermostat, scenes, scripts, covers, locks, fans, media players,
cameras, alarms, the sensors worth reading (temperature, humidity, doors,
motion, who is home) and the phones it can notify. Power meters, update
switches and what you hid in Home Assistant are left out.

**The Things tab** lists them by room, each with what it is doing now.

- The tick is **Sapphire may use this**. Locks, covers, alarms, cameras and
  phones start unticked. An unticked thing is still named to her, as locked,
  so she can tell you why she cannot.
- **Try** runs an action yourself, ticked or not.
- The grey name is what she calls the thing. It is made from the thing's own
  name in Home Assistant, so rename it there.

She names a thing, or a room, in place of a capability:

```
device_action("homeassistant")                              the whole house: rooms, things, what each is doing
device_action("homeassistant", "pole-lamp", "set", "40")    one light to 40%
device_action("homeassistant", "living-room", "set", "+20") a room is its lights
device_action("homeassistant", "thermostat", "set", "76")
device_action("homeassistant", "evening", "run")            a scene
```

A light's `set` takes a brightness, a step (`+20`), a color (`blue`, `warm`,
`2700k`, `#ff8800`), or a brightness then a color. An order to a thing Home
Assistant cannot reach fails in words; it is never called done.

A call she gets slightly wrong still runs when it can mean one thing only:
the thing, the action and the value are found among her words, whichever
argument they came in, and the answer ends with the plain way to say it. Two
readings, or none, is a refusal in words.

A scheduled Device task picks a thing or a room the same way, with no AI in
the loop: lights off at 23:00.

**Coming from the old plugin (1.x).** The house you had set up becomes the
device `homeassistant` by itself at the first start, once Home Assistant answers. What
your blacklist blocked is unticked, and the phone you had picked for
notifications is ticked. If you had taken locks or covers off the blacklist,
tick them again. The thirteen `ha_*` tools are gone; a toolset of your own
that listed them needs the three device tools.

## Hosted Sapphire

Devices are switched off on a hosted Sapphire. It has no home network to reach.

## For plugin authors

See [Device Drivers](plugin-author/devices.md).

## Reference for AI

DEVICES (core/devices/, page System > Devices):
- Tools: device_list(), device_status(device), device_action(device, capability?, action?, value?). Their descriptions already name every device, its place, online/offline and abilities: go straight to device_action.
- Two calls: device_action(device) = its state + every action with the value it takes; then run one. A wrong name, capability or action answers with the list one level up.
- You cannot add, change or remove a device or a premade command, and never see a key. The user does that in System > Devices.
- "(locked)" = the user switched off "Sapphire may use this". Lockable: power, camera, screen, mic, storage, ptz, sms, wake. Power on this computer and SSH machines, and a phone's texts, start locked.
- Not yours (owner only): firmware update, card format/cancel, screen calibrate, button press, phone pair/unpair, IP camera save.
- Offline = two missed checks in a row; device_status asks fresh.
- "[Voice from device ...]", "[Typed on device ...]", "[Button pressed on device ...]" = your reply already goes there; never call speaker say for it.
- all: speaker say|stop on every device that speaks (listed once two can).
- Satellite: speaker say|stop|sound [name]|volume [0-100|up|down] · mic listen [s]|gain [0-37.5|up|down]|agc on|off · light set "<color> [anim] [5s|2m] [bpm= speed= floor= ceiling=]"|clear|off|rest|options · wake read|on|off|install <model|own> · camera look [flash] · screen show "<text> [seconds=20]"|clear|picture "<img:id|doc:N|last> [seconds=60]" · ir blast "<appliance command>"|"04 08" · sensors read · storage backup|list|check · power restart|shutdown|sleep · firmware check. Only what the board has.
- This computer: sound set|read|up|down|mute|unmute|outputs|use · screen look · power restart|shutdown|sleep · storage backup|list.
- SSH machine: ssh <premade> [value]; run <command> only with Allow any command · power · storage backup|list.
- IP camera: camera look [sharp] · ptz move <dir> [1-100]|zoom in|out [1-100]|goto <place>|stop.
- Browser (the user's own Brave/Chrome with the Sapphire extension; needs the Browser plugin): browser tabs = the tabs there you may use. The work is done with the browser_ tools: browser_tabs list shows them as `<device>:N`, switch index="<device>:N" puts browser_look/act/open in that tab, switch index=N returns to your own browser, new index="<device>" opens a tab there. Rails always on there. Only in a turn the user started (typed, spoke, a device): in an agent or a turn a message from outside started, that browser and its tabs are not shown and a switch is refused. A scheduled task or heartbeat run (never one an event set off) may use it only while the user has that device's "Scheduled tasks may use this browser" on; the refusal names the switch, and each run starts in your own browser. The switch into it belongs to the chat (or the run) it was made in. Offline = that browser is closed or its extension is on Nothing: ordinary, not a fault.
- Phone: battery read · share send|list · sms conversations|read|send "<number or name> | <words>" · notify ping|find · contacts find.
- MIDI keyboard: sound instrument|loudness|on|off · notes play "C4 E4 G4 C5:2 bpm=120"|loop|listen [s]|stop. Hardware synth: sound voice|effect · notes play|loop|listen|stop.
- Another Sapphire: chat ask|tell · tools <her tool> <words fill args in order>. A question from a Sapphire cannot ask one back.
- Home Assistant (a hub): device_action(homeassistant) = every thing by room with its state. A thing's or a room's name stands where the capability would; a room = its lights. light on|off|toggle|set "<0-100|+N|-N> [color]" · switch, fan on|off|toggle · climate set <temp>|mode <mode> · scene, script run · cover open|close|stop|set · lock lock|unlock · media play|pause|stop|next|previous|volume · camera look · alarm arm|disarm · sensor read · notify ping <words>. capability = the thing's own name, never its kind. "Locked by the user" = their tick on its Things tab. "not answering" = Home Assistant cannot reach it; do not retry.
- IR names come from the IR library (core/ir/library.py resolve); an unknown name answers with the known list.
- Wire: docs/SATELLITE-PROTOCOL.md. Drivers: docs/plugin-author/devices.md.
