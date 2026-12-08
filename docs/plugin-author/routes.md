# HTTP Routes

Plugins can register custom HTTP endpoints. Auth, CSRF, and rate limiting are enforced by the framework — your handler code never touches any of that.

## Manifest Declaration

```json
{
  "capabilities": {
    "routes": [
      {
        "method": "POST",
        "path": "items/{item_id}",
        "handler": "routes/items.py:handle_item"
      }
    ]
  }
}
```

The full URL becomes: `POST /api/plugin/{plugin_name}/{path}`

For the example above, in a plugin named `my-plugin`: `POST /api/plugin/my-plugin/items/abc123`

## Route Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `method` | string | No | `GET`, `POST`, `PUT`, or `DELETE` (default: `GET`) |
| `path` | string | Yes | URL path (supports `{param}` placeholders) |
| `handler` | string | Yes | `file:function` reference (default function: `handle`) |
| `media` | bool | No | `true` for a door that serves file bytes to a `<video>`, `<audio>` or `<img>` (a `FileResponse`). Its GETs skip the per-plugin rate meter: a seeking player fires Range requests in bursts and a thumbnail grid is one GET per tile. Other verbs on the route stay metered |
| `live` | bool | No | `true` for a viewer's live feed or the status a panel polls every few seconds (a face stream, its status). Its GETs skip the per-plugin rate meter like `media`: two panels and a Watch burst past 60 a minute. Other verbs stay metered |
| `browser` | bool | No | `true` for a route only a signed-in browser may call. An API token and the plugin's own bearer key both get 403. For a route that runs code the caller supplies, changes who can get in, or removes the way back (a restore, deleting backups, wiping a whole store) |
| `class` | string | No | What an API token needs to call the route: `read` (every token), `chat`, `memory` (tick: Talk to her), `shape`, `config` (Shape her), `accounts`, `outbound`, `personal` (Accounts and the outside world), `devices`, `jobs`, `files` (Devices and this machine), `data` (Backups and bulk data). Left out: a GET is `read`, anything else needs "Devices and this machine". A signed-in browser and your plugin's own bearer key are never asked. Class by what the route DOES, at its strongest: a read of the owner's mailbox is `personal`, a route that sends is `outbound` |

## Handler Signature

The framework calls your handler with **keyword arguments**: every `{name}` path param, plus `body`, `settings`, `credentials`, `query`, and `request`. Always end your signature with `**_` to absorb the ones you don't use — otherwise the call raises `TypeError` on the first request (the framework always passes all of them).

```python
def handle_item(item_id, body=None, settings=None, **_) -> dict:
    """
    Injected keyword args (declare only what you need, then **_):
        item_id:     path param extracted from {item_id}
        body:        parsed JSON body (POST/PUT/DELETE — yes, DELETE bodies
                     are parsed; empty dict for GET, multipart, or non-object JSON)
        settings:    plugin settings from user/webui/plugins/{name}.json
        credentials: the credentials manager of whoever is asking (resolve secrets server-side)
        query:       dict of URL query-string params
        request:     the raw Starlette Request object

    Returns:
        dict (JSON, HTTP 200), a (dict, status_code) tuple, or a
        FastAPI/Starlette Response object
    """
    return {"status": "ok"}
```

Path parameters arrive as keyword arguments matching the `{name}` in your path pattern. Because `body`, `settings`, `credentials`, `query`, and `request` are **always** passed, your handler must accept them by name or swallow them with `**_`.

## Return Values

A handler can return any of:

- **`dict`** — serialized to JSON with HTTP 200
- **`(dict, status_code)` tuple** — serialized to JSON with that status code. This is how you return errors: `return {"error": "no such item"}, 404`. The tuple only unpacks when it has exactly two elements and the second is an `int`
- **A FastAPI/Starlette `Response` object** — passed through untouched (files, custom headers, streaming)

Without the tuple convention a `(dict, 404)` return would serialize as a JSON *array* with HTTP 200 — the framework unpacks it so error statuses actually reach the client.

## Security

All of the following are enforced automatically — you cannot disable them:

- **Authentication**: `require_login` dependency — session or API key required
- **CSRF**: Middleware validates tokens on POST/PUT/DELETE from browser sessions
- **Rate limiting**: 60 GET requests per minute, and 30 for each other method (POST, PUT and DELETE are counted apart), per plugin (bucketed by session — or by bearer-token hash when bearer auth is used). GETs on a route declared `media: true` or `live: true` are exempt — that is the one door for streaming a file to the browser
- **Bearer-token auth (opt-in)**: a plugin may *add* (never weaken) a bearer path by writing `user/plugin_state/{plugin}_mcp_key.json` (`{"key": "..."}`). A request whose `Authorization: Bearer <key>` matches then bypasses session login — used by MCP clients. Session CSRF still cannot be disabled.

## Example: Webcam Capture Endpoint

The shipped `core/plugins/webcam` plugin, trimmed: the `capture_webcam` tool blocks while the open browser tab polls for a pending capture, snaps a frame, and POSTs it back.

```
core/plugins/webcam/
  plugin.json
  routes/capture.py
  tools/webcam.py
  web/main.js
```

**plugin.json:**
```json
{
  "name": "webcam",
  "version": "1.0.0",
  "capabilities": {
    "tools": ["tools/webcam.py"],
    "routes": [
      {"method": "GET",  "path": "pending", "handler": "routes/capture.py:get_pending"},
      {"method": "POST", "path": "capture", "handler": "routes/capture.py:handle_capture"}
    ]
  }
}
```

### Sharing state between files

Route, hook and socket files are **exec'd, each into its own namespace** — they are not importable modules, relative imports don't work in them, and a module-level dict in `routes/capture.py` is invisible to `tools/webcam.py`. (Handlers from the *same* file do share that file's namespace, within one capability: a file used both as a hook and as a route is run twice, with two separate states.) To share state across files, park it in a named module in `sys.modules`; both files run the same helper:

```python
import sys, threading, types

STATE_KEY = '_sapphire_webcam_state'

def _get_shared_state():
    if STATE_KEY not in sys.modules:
        mod = types.ModuleType(STATE_KEY)
        mod.lock = threading.Lock()
        mod.pending = {"event": None, "nonce": None, "image": None}
        sys.modules[STATE_KEY] = mod
    return sys.modules[STATE_KEY]
```

**tools/webcam.py** (the waiting half):
```python
import secrets

def _capture():
    state = _get_shared_state()
    event, nonce = threading.Event(), secrets.token_urlsafe(16)
    with state.lock:
        state.pending.update(event=event, nonce=nonce, image=None)
    event.wait(timeout=15)
    with state.lock:
        image = state.pending["image"]
        state.pending.update(event=None, nonce=None, image=None)
    if not image:
        return "Webcam capture timed out — is the web UI open?", False
    return {"text": "Webcam snapshot captured", "images": [image]}, True
```

**routes/capture.py** (the delivering half):
```python
def get_pending(**_):
    """GET /api/plugin/webcam/pending — the browser polls this."""
    state = _get_shared_state()
    with state.lock:
        event = state.pending["event"]
        if event and not event.is_set():
            return {"pending": True, "nonce": state.pending["nonce"]}
    return {"pending": False}

def handle_capture(body, **_):
    """POST /api/plugin/webcam/capture — body {nonce, data (base64), media_type}."""
    state = _get_shared_state()
    with state.lock:
        event = state.pending["event"]
        if not event or event.is_set():
            return {"error": "No pending capture request"}
        if body.get("nonce") != state.pending["nonce"]:
            return {"error": "Invalid nonce"}
        state.pending["image"] = {"data": body.get("data"),
                                  "media_type": body.get("media_type", "image/jpeg")}
        event.set()
    return {"status": "ok"}
```

The real plugin also validates image size and type, and lets the browser report errors (permission denied, insecure context) through the same POST.

## Notes

- Request bodies are parsed for POST, PUT, **and DELETE** (multipart is left for the handler to read from `request` directly; a non-object JSON body arrives as `{}`)
- Routes are registered on plugin load and removed on unload
- Hot reload (`POST /api/plugins/{name}/reload`) re-registers routes
- Handlers can be sync or async — async handlers are awaited directly, sync handlers run in a threadpool
- Path parameters only match single path segments (no slashes)

## WebSockets

For a live two-way channel (a stream of frames down, a stream of input up) a
route is the wrong shape: the rate meter would stop it. Declare a socket:

```json
"capabilities": {
  "sockets": [{"path": "view", "handler": "routes/view.py:view"}]
}
```

It mounts at `/ws/plugin/{plugin_name}/view` (`wss://` when the UI is https).
Core checks the login (session cookie and same Origin, like conversation mode),
accepts, and calls your handler, which must be `async`:

```python
async def view(websocket, settings):
    await websocket.send_json({"hello": True})
    while True:
        msg = await websocket.receive_json()
        ...
```

- Return (or let `WebSocketDisconnect` rise) to end it; core closes the socket.
- Unloading or reloading the plugin cancels every open socket's handler
  (close code 4410). Clean up in `try/finally`.
- At most 8 open sockets per plugin; more close with 4429.
- Close codes from core: 4401 not logged in, 4404 no such socket, 4410 the
  plugin went away, 1011 the handler raised.
- No bearer tokens and no CSRF token: the Origin check is the CSRF guard.
- A socket handler file is its own namespace, separate from your routes'
  files; share state through `sys.modules` ([Sharing state between files](#sharing-state-between-files)).

### A socket a device opens

A device that calls in on its own (a browser extension, a board) has no login
session. Mark its socket and core lets the device in by its own key:

```json
"sockets": [{"path": "pipe", "handler": "routes/pipe.py:pipe", "door": "device"}]
```

```python
async def pipe(websocket, settings, device):     # device = the id of the device that proved itself
    ...
```

- The device must be one of YOUR plugin's [device drivers](devices.md), enabled,
  with a secret field named `socket_key` holding `<key id>.<key>` (4 to 32 and
  at least 32 characters; letters, digits, `-`, `_`). The device makes both and
  the user pastes them in when adding it. Core never mints one.
- The caller offers two WebSocket subprotocols: `sapphire-device` and a proof,
  `sapphire.v1.<key id>.<unix seconds>.<nonce>.<hex HMAC-SHA256>`, signed with
  the key over `<plugin>/<path>\n<key id>\n<seconds>\n<nonce>`. The key never
  crosses the wire. A proof opens this one socket, once, within 5 minutes of
  its timestamp.
- Nothing is read from the caller before the proof is checked. Every refusal
  is the same: accepted, then closed 4401 with the reason `t=<server unix
  seconds>`, so a device with a wrong clock can correct it and try once more.
  30 proofs a minute per key id and address.
- While the socket is open core looks at the device every 20 seconds:
  disabled, removed, or given a new code, the socket closes 4401.
- A login session does not open such a socket, and a proof does not open a
  login socket. Any other `door` value: the entry is skipped. One path may be
  declared once.
- Devices are off on a hosted Sapphire, so this door is too.

The reference is the Browser plugin: `core/plugins/browser/routes/pipe.py`
and the extension's `pipe.js`.

## Reference for AI

- Declare: `capabilities.routes` = `[{method: GET|POST|PUT|DELETE (default GET), path (supports {param}, single-segment match only), handler: "file.py:function" (default function: handle), media: bool (optional; a file door for <video>/<audio>/<img> — its GETs skip the rate meter)}]`. Mounted at `/api/plugin/{plugin_name}/{path}`.
- Handler kwargs ALWAYS passed: every path param + `body` + `settings` + `credentials` + `query` + `request` — end the signature with `**_` or the first request raises TypeError.
- `body`: parsed JSON dict for POST/PUT/DELETE (DELETE bodies ARE parsed — confirm tokens ride them); `{}` for GET, multipart requests, unparseable JSON, or a non-object JSON body.
- Returns: `dict` → JSON 200; `(dict, int)` 2-tuple → JSON with that status code; `Response` object → passed through; anything else → FastAPI default serialization.
- Sync handlers run in a threadpool; async handlers are awaited directly.
- Enforced, not disableable: session auth (`require_login`), CSRF on POST/PUT/DELETE from browser sessions, rate limit 60 GET and 30 per other method per minute per plugin (GETs on `media: true` or `live: true` routes exempt — serve the file with a `FileResponse`, which does HTTP Range).
- `browser: true` on a route: a signed-in browser only; an API token or the plugin's bearer key gets 403.
- `class` on a route: the permission an API token needs (read|chat|memory|shape|config|accounts|outbound|personal|devices|jobs|files|data); none = GET read, else `machine`. Shipped plugins must class every route.
- Bearer opt-in: `user/plugin_state/{plugin}_mcp_key.json` = `{"key": "..."}` lets a matching `Authorization: Bearer` header bypass session login (rate-bucketed by token hash). Additive only — session CSRF can't be weakened.
- Routes register on load, drop on unload, re-register on hot reload.
- Route, hook and socket files are exec'd, one namespace per file and per capability (handlers in the same file share it; a file used as both hook and route runs twice with separate state): not importable, no relative imports, no module state shared across files. Share state via a named module in `sys.modules` (the webcam plugin: `_sapphire_webcam_state`). Tool files are installed in sys.modules as `plugins.<name>.tools.<file>`.
- Sockets: `capabilities.sockets` = `[{path, handler: "file.py:async_fn"}]` -> `/ws/plugin/{plugin_name}/{path}`; handler `async def fn(websocket, settings)` gets an ACCEPTED Starlette WebSocket; core does login+Origin, cap 8/plugin (4429), 4404 unknown, 4410 on plugin unload (handler task cancelled), 1011 on raise. No bearer, no CSRF header.
- Device socket: entry `"door": "device"` -> handler `async def fn(websocket, settings, device)`; no session: `core/devices/door.py` `prove()` checks subprotocols `sapphire-device` + `sapphire.v1.<kid>.<unix s>.<nonce>.<hex hmac-sha256(key, "<plugin>/<path>\n<kid>\n<s>\n<nonce>")>` against the enabled device of this plugin whose secret `socket_key` is `<kid>.<key>` (key >= 32 chars); window 300 s, single use, 30/min per (address, kid); refusal = accept + close 4401 reason `t=<now>`; `door.still()` rechecked every 20 s on the open socket (4401); unknown `door` or a path declared twice = entry skipped; `plugin_loader.get_socket(name, path)` -> (handler, door).
