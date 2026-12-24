# auth.py - Authentication utilities for FastAPI
import json
import re
import time
import secrets
import logging
from collections import defaultdict
from typing import Optional
from fastapi import Request, HTTPException, Depends
from starlette.requests import HTTPConnection
from starlette.responses import RedirectResponse

from core import acting, token_perms

logger = logging.getLogger(__name__)

# Rate limiting state
_rate_limits: dict = defaultdict(list)
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_MAX = 5  # attempts per window
_last_prune = 0.0


def _prune_stale_keys():
    """Periodically remove stale entries from rate limit dicts (every 5 min)."""
    global _last_prune
    now = time.time()
    if now - _last_prune < 300:
        return
    _last_prune = now
    cutoff = now - max(RATE_LIMIT_WINDOW, 300)
    for d in (_rate_limits, _endpoint_limits):
        stale = [k for k, v in d.items() if not v or v[-1] < cutoff]
        for k in stale:
            del d[k]


def check_rate_limit(ip: str) -> bool:
    """Returns True if rate limited, False if OK."""
    _prune_stale_keys()
    now = time.time()
    _rate_limits[ip] = [t for t in _rate_limits[ip] if now - t < RATE_LIMIT_WINDOW]
    if len(_rate_limits[ip]) >= RATE_LIMIT_MAX:
        return True
    _rate_limits[ip].append(now)
    return False


def generate_csrf_token(request: Request) -> str:
    """Generate or retrieve CSRF token from session."""
    if 'csrf_token' not in request.session:
        request.session['csrf_token'] = secrets.token_hex(32)
    return request.session['csrf_token']


def validate_csrf(request: Request, token: Optional[str] = None) -> bool:
    """Validate CSRF token. Returns True if valid."""
    if token is None:
        return False
    session_token = request.session.get('csrf_token')
    return token is not None and token == session_token


def arrived(conn, person, door: str):
    """The caller is proven: from here on this request (or socket) acts as
    them (core/acting.py). Called at the proof, never before it, so a stale
    cookie or a made-up header names nobody. Also left on the connection's
    state, where a plugin's handler and the middleware above can read it."""
    acting.arrive(person, door)
    try:
        conn.state.acting = acting.who()
    except Exception:
        pass


async def require_login(request: Request):
    """Dependency that requires login. Raises HTTPException if not logged in.

    Two accepted auth paths, tried in order:
      1. Session cookie         — browser users (request.session.logged_in)
      2. Authorization: Bearer  — external integrations (named API tokens; 2026-05-21)
    """
    from core.setup import is_setup_complete, get_password_hash

    # One hash read per request on the normal path; the setup gate is only
    # consulted when no hash came back (it re-reads — and tests mock the two
    # independently).
    stored_hash = get_password_hash()
    if stored_hash is None and not is_setup_complete():
        raise HTTPException(status_code=307, headers={"Location": "/setup"})
    stored_hash = stored_hash or ''

    # 1. Session auth (browser users). The cookie carries the SALT of the
    #    hash it was minted under (login_submit stamps it): a password change
    #    or a delete-secret_key reset invalidates every OTHER cookie — the one
    #    "log out other devices" primitive (pre-push hunt 2026-09-08, E4#3).
    #    A stale cookie is cleared here so /login can't bounce it back to /.
    if request.session.get('logged_in'):
        if stored_hash and request.session.get('pw') == stored_hash[:29]:
            arrived(request, acting.session_owner(request), 'browser')
            return True
        request.session.clear()

    # 2. Bearer token (named API token; for external integrations like the
    #    Valheim mod, scripts, etc.). Tokens minted via Settings > System >
    #    API Keys. Match is constant-time across all tokens; on success the
    #    token's last_used_at is updated and persisted (best-effort).
    auth_header = request.headers.get('Authorization')
    if auth_header and auth_header.startswith('Bearer '):
        candidate = auth_header.split(' ', 1)[1].strip()
        if candidate:
            record = None
            try:
                from core.api_tokens import api_tokens
                record = api_tokens.verify(candidate)
            except Exception as e:
                # Don't let an api_tokens fault block auth-by-other-means
                logger.warning(f"api_tokens.verify raised: {e!r}")
            # A persona key is walled to its persona at the MCP door only;
            # anywhere else it would be a full admin key (auth scout, HDF).
            if record is not None and (not record.get('persona') or request.url.path == '/mcp'):
                arrived(request, acting.token_owner(record), 'mcp' if record.get('persona') else 'token')
                try:
                    request.state.token = record        # whose key this is: its permissions, and its own row in the key list
                except Exception:
                    pass
                token_perms.arrive(record)              # and for whatever this request starts (a turn, a tell, an agent)
                # 403 when the route's class is not ticked for this key. (The
                # MCP door is class `read`: every key comes through, and each
                # tool there is asked for by its own class, core/mcp_server.py.)
                token_may(request, record)
                return True

    # Not authenticated. The MCP door is a client's, like the API: 401, never
    # the login page (an MCP client followed the redirect to an HTML page).
    if request.url.path.startswith('/api/') or request.url.path == '/mcp':
        raise HTTPException(status_code=401, detail="Unauthorized")
    raise HTTPException(status_code=307, headers={"Location": "/login"})


# ── API tokens and private chats (Krem's ruling 2026-11-26) ──
# A bearer token is an integration, not the person at their own screen. It
# gets the locked-vault view: no vault prompt or piece text, and no private
# chat, even while the vault is open. Only a logged-in browser reads those.

# Routes that act on the chat the person has OPEN when no chat is named.
_POINTER_ROUTES = ('/api/history', '/api/chat', '/api/cancel', '/api/status', '/api/init',
                   '/api/commands', '/api/tts', '/api/transcribe',
                   # 4T-0 (2026-12-06): the open chat's prompt (the LIVE one holds vault text while a
                   # private chat is open), its pieces, tools and spice; and the game room, whose
                   # routes act on the open chat when they are given no session
                   '/api/system/status', '/api/system/prompt', '/api/toolsets/current', '/api/functions',
                   '/api/plugin/game-room',
                   # the status plugin's page answers about the OPEN chat (its name, its prompt, persona,
                   # model, scopes, toolset, the context meter): a key read a private chat's through it
                   # (Blue hunt, 2026-12-08)
                   '/api/plugin/status')
# The same, for routes that carry a name in the middle: each re-dresses the
# OPEN chat (its toolset, prompt, spice set, persona) and names no chat. They
# were not on the list, so a token changed the brain of a private chat that
# was open (v3 rung 4 hunt). Only these exact routes: reading the lists of
# prompts, toolsets and personas stays open to a token.
# Opening another chat takes the person's screen off the open one (and ends
# its voice), and the landing route moves where their voice lands and answers
# with both names: neither was listed (Blue hunt, the re-check of wave P5a).
_POINTER_ACTIONS = re.compile(r'^/api/(toolsets/[^/]+/activate|prompts/[^/]+/load|spice-sets/[^/]+/activate'
                              r'|personas/[^/]+/load|personas/from-chat'
                              r'|chats/[^/]+/activate|chats/[^/]+/landing)$')
# The routes on the list above that serve the chat a request NAMES in place of
# the open one, and WHERE each reads the name. Only these, and only when the
# name is given there, are spared the open-chat check. Any name anywhere used
# to spare every pointer route: a key sent `"chat": "default"` to POST
# /api/chat (which reads no name) and talked INTO the open private chat, read
# its status with `?chat=default`, and could replace its messages through
# /api/history/import (Blue hunt, 2026-12-08: the re-check of wave P1).
_SERVES_NAMED = {
    ('GET', '/api/history'): 'query', ('GET', '/api/history/raw'): 'query',
    ('DELETE', '/api/history/messages'): 'query',
    ('POST', '/api/history/messages/remove-last-assistant'): 'query',
    ('POST', '/api/history/messages/remove-from-assistant'): 'query',
    ('POST', '/api/history/messages/edit'): 'query',
    ('POST', '/api/commands/run'): 'query',
    ('POST', '/api/cancel'): 'query', ('GET', '/api/chat/queue'): 'query',
    ('POST', '/api/chat/queue/drop'): 'body', ('POST', '/api/chat/stream'): 'body',
    ('POST', '/api/chat/attach'): 'body',
    ('POST', '/api/tts'): 'body', ('POST', '/api/tts/stream'): 'body',
}


def _names_its_chat(method, path, query, body) -> bool:
    """Does this request name a chat where its route reads one? (Whether that
    chat is private was asked already: a private name is a 404.)"""
    said = lambda d, key: isinstance(d, dict) and isinstance(d.get(key), str) and bool(d[key].strip())
    where = _SERVES_NAMED.get((method, path))
    if where is None and method == 'DELETE' and path.startswith('/api/history/tool-call/'):
        where = 'query'
    if where == 'query':
        return bool((query.get('chat') or '').strip())
    if where == 'body':
        return said(body, 'chat')
    if path == '/api/plugin/game-room' or path.startswith('/api/plugin/game-room/'):
        return bool((query.get('session') or '').strip()) or said(body, 'session')      # its name for the chat a game runs in
    return False


_GATE_READS = 32 * 1024 * 1024      # the most of a body the gate holds to look for a chat's name (uploads are larger)


def _small_enough(request) -> bool:
    """May the gate hold this body to look for a chat's name? No length said = yes (it is read to see)."""
    try:
        return int(request.headers.get('content-length') or 0) <= _GATE_READS
    except (TypeError, ValueError):
        return False


async def read_body(request, cap=None, too_large=None) -> bytes:
    """The request's body, read a piece at a time and never past `cap` bytes
    (413 there), kept on the request for whoever reads it next (Starlette's
    `_body`, what Request.body() and .json() keep). `request.body()` holds
    whatever arrives, and a Content-Length is only what the caller SAYS."""
    held = getattr(request, '_body', None)
    if held is not None:
        if cap is not None and len(held) > cap:
            raise HTTPException(status_code=413, detail=too_large or "Payload too large")
        return held
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if cap is not None and size > cap:
            raise HTTPException(status_code=413, detail=too_large or "Payload too large")
        chunks.append(chunk)
    request._body = b''.join(chunks)
    return request._body


async def _gate_body(request) -> bytes:
    """The body, for the gate to look in, kept on the request for the route's
    own read (Starlette's `_body`, what Request.body() keeps).

    A body that SAYS its length is read whole when it says it is JSON, as
    before (a chat import is large, and its route holds all of it anyway),
    and not at all when it is larger than _GATE_READS and anything else (an
    upload: the caller never gets here). A body with NO length (sent in
    chunks) was read to its end, whatever its size: a key could make
    Sapphire hold any amount. It is read up to _GATE_READS and refused past
    that: it cannot be looked at, so it cannot be let through to a route
    that may read a chat's name from it."""
    held = getattr(request, '_body', None)
    if held is not None:
        return held
    cap = None if (request.headers.get('content-length') or '').strip() else _GATE_READS
    return await read_body(request, cap, f"A body sent with no Content-Length may be {_GATE_READS // (1024 * 1024)} MB "
                                         "at most. Send its length with it.")


# Keys that name a chat, in a query or a JSON body. `session` is the game
# room's name for the chat a game or story runs in: it was not read here, so a
# token named ANY chat on some fifty routes, a private one included (4T-0).
_CHAT_KEYS = ('chat', 'chat_name', 'chat_target', 'session')
TOKEN_PRIVATE_MSG = "A private chat is open, and API tokens can't read or use private chats."


def _live_session(request) -> bool:
    """A logged-in cookie minted under the CURRENT password (require_login's
    own test). A cookie from before a password change is not a browser: it
    belonged to a device that change was meant to put out."""
    try:
        if not request.session.get('logged_in'):
            return False
        from core.setup import get_password_hash
        stored = get_password_hash() or ''
        return bool(stored) and request.session.get('pw') == stored[:29]
    except Exception:
        return False


def token_caller(request) -> bool:
    """Is this request an API token's (no logged-in browser session)?
    Asked BEFORE require_login in two places (token_gate below, and the vault
    reader in core/prompt_vault.py), so the session is checked here, not
    assumed: a stale cookie sent beside a real token passed as "the person at
    the screen" and read private chats."""
    if _live_session(request):
        return False
    return (request.headers.get('Authorization') or '').startswith('Bearer ')


def _token_record(request):
    """The record of the token in the Bearer header when this install issued
    it, else None. (Off /mcp a persona key is not one, the same as in
    require_login.)"""
    try:
        from core.api_tokens import api_tokens
        candidate = (request.headers.get('Authorization') or '').split(' ', 1)[1].strip()
        record = api_tokens.known(candidate)
        return record if record is not None and not record.get('persona') else None
    except Exception:
        return None


def _real_token(request) -> bool:
    return _token_record(request) is not None


async def require_browser(request: Request, _=Depends(require_login)):
    """require_login, minus API tokens. For the routes with no place for an
    integration: ones that run code the caller supplies, change who can get in,
    or remove the way back (a restore, a backup's deletion, the vault, a
    wholesale wipe). The exact list is pinned in tests/test_require_browser.py;
    a plugin route asks for the same with `"browser": true` in its manifest.
    Everything else a token may do stays open until tokens get scopes.
    (require_login rides as a dependency so a test's override of it still
    applies.)"""
    if token_caller(request):
        raise HTTPException(status_code=403,
                            detail="This needs a signed-in browser, not an API token.")
    return True


# ── what a token may do (core/token_perms.py) ──

PLUGIN_DOOR = '/api/plugin/{plugin_name}/{path:path}'      # one route for every plugin's routes: its dispatcher checks
_browser_only = {}          # id(route) -> does it sit behind require_browser (asked once per route)


def _never(route) -> bool:
    """Is this route behind require_browser? Such a route has no class: every
    token is refused there, in require_browser's own words."""
    key = id(route)                 # a route object does not hash; they live as long as the app
    if key in _browser_only:
        return _browser_only[key]

    def walk(d):
        return any(sub.call is require_browser or walk(sub) for sub in d.dependencies)
    try:
        out = walk(route.dependant)
    except Exception:
        out = False
    _browser_only[key] = out
    return out


def token_may(request, record):
    """Refuse (403) a token on a core route whose class it has not been given.
    This is the one place with both the token's record and the route that was
    matched. A plugin's routes all arrive through one door and are checked by
    the dispatcher, which knows which of them it is (token_may_plugin).
    A call with no matched route (a test's stand-in request) is not checked."""
    scope = getattr(request, 'scope', None)
    route = scope.get('route') if isinstance(scope, dict) else None
    template = getattr(route, 'path', None)
    if not isinstance(template, str) or template == PLUGIN_DOOR or _never(route):
        return
    from core import token_perms
    missing = token_perms.lacks(record, token_perms.class_of(request.method, template) or '')
    if missing:
        _say_never_ticked(record, f"{request.method} {template}")
        raise HTTPException(status_code=403, detail=token_perms.refusal(missing, f"{request.method} {template}"))


def _say_never_ticked(record, what):
    """A key made before keys had permissions was just refused: one row for
    THAT key, once. The update told the owner once that such keys only read
    now; after that row was dismissed nothing in Sapphire said which
    integration had stopped working, only the integration's own error did
    (hunt, v3 rung 4). A key whose ticks the person has set is not said: its
    refusals are what they chose."""
    try:
        if not isinstance(record, dict) or record.get('permissions') is not None or record.get('persona'):
            return
        from core import notify, token_perms
        notify.notify(f"The API key{token_perms._name(record)} was refused", level='warning', source='core',
                      key=f"api-key-never-ticked:{record.get('id')}", once=True,
                      body=(f"It asked for {what}. It was made before API keys had permissions, so it can read and "
                            f"nothing more until you tick what it needs: Settings > System > API Keys."),
                      go={'view': 'settings', 'tab': 'system'},
                      owner=acting.token_owner(record))       # a key is listed to its owner alone: so is its name
    except Exception as e:
        logger.debug(f"[AUTH] refusal notice not posted: {e}")


def token_may_plugin(request, plugin_name, declared):
    """The same for one plugin route, by the class its manifest gives it. The
    plugin's own bearer key has no record and is not asked: it is that plugin's
    key to that plugin's routes."""
    record = getattr(getattr(request, 'state', None), 'token', None)
    if not isinstance(record, dict):
        return
    from core import token_perms
    missing = token_perms.lacks(record, token_perms.plugin_class(request.method, declared))
    if missing:
        _say_never_ticked(record, f"a route of the plugin '{plugin_name}'")
        raise HTTPException(status_code=403, detail=token_perms.refusal(missing, f"This route of the plugin '{plugin_name}'"))


def token_lacks(request, tick) -> bool:
    """Inside a handler: is this an API token WITHOUT that tick? For the few
    routes whose body can carry more than their class (a new chat born with
    settings). False for a browser."""
    record = getattr(getattr(request, 'state', None), 'token', None)
    if not isinstance(record, dict):
        return False
    from core import token_perms
    return tick not in token_perms.held(record)


def kept_from_token(request, chat_name) -> bool:
    """For an API token: is this a chat it is never shown (a private one)?
    Always False for a browser. For the lists that name chats without being
    asked about one (agents, rooms, the compress job), which the gate below
    cannot see into. Cannot tell = kept."""
    if not getattr(getattr(request, 'state', None), 'api_token', False) or not chat_name:
        return False
    try:
        from core.api_fastapi import get_system
        sm = get_system().llm_chat.session_manager
        # A private chat sealed in the locked vault has no readable settings
        # (get_settings_for answers None, as for a chat that is gone). Read
        # as "not private", a key was given a private chat's name, and the
        # result of its compact, from the moment the vault locked: the store
        # is asked whether the chat is hidden first (task_kept's own rule).
        if sm.is_chat_hidden(chat_name):
            return True
        s = sm.get_settings_for(chat_name)
        return bool(s is not None and s.get('private_chat'))
    except Exception:
        return True


def open_chat_kept(request) -> bool:
    """For an API token: is the chat on screen one it is never shown (a private
    one)? Always False for a browser. For the lists a token may read that also
    say what the open chat wears as `current` (prompts, spices, spice sets):
    they are not refused whole as the routes on _POINTER_ROUTES are, so they
    answer as if the open chat wore the defaults. Cannot tell = kept."""
    if not getattr(getattr(request, 'state', None), 'api_token', False):
        return False
    try:
        from core.api_fastapi import get_system
        return bool((get_system().llm_chat.session_manager.get_chat_settings() or {}).get('private_chat'))
    except Exception:
        return True


def token_may_see(event, reader=None) -> bool:
    """The same wall for a token's EVENT STREAM, which the gate below only sees
    open: no event that names a private chat, and none at all while the open
    chat is private (an event with no chat name is about the open one, and
    "cannot tell = refused"). Spoken-turn chunks and settings changes carried a
    private chat's text and name to any token listening while the vault was
    open. Keepalives always pass.

    reader: whose stream it is (the route takes it when the stream opens; the
    generator that asks here runs on after the request). The store asked is the
    event OWNER's when a person owns it, else the reader's. The names are read
    by the bus's own list (event_bus.chats_named): a private chat created,
    switched to, deleted or renamed is named under `name` / `old` / `new`,
    which this wall did not read."""
    if not isinstance(event, dict) or event.get('type') == 'keepalive':
        return True
    from core.event_bus import chats_named
    try:
        from core.api_fastapi import get_system
        chat = get_system().llm_chat
        whose = getattr(event, 'owner', None)
        if whose is None or whose is acting.EVERYONE:
            whose = reader if reader is not None else acting.person()
        of = getattr(chat, 'manager_for', None)
        sm = of(whose) if callable(of) else chat.session_manager
    except Exception:
        return True                           # no chat store yet (setup, boot): nothing private to carry
    try:
        data = event.get('data') if isinstance(event.get('data'), dict) else {}
        if data.get('private') is True:       # it says so itself (spoken words with no chat to name)
            return False
        # a scheduled task's events carry its id; the same event type with none
        # is not a task's (a telegram session, the wake word, a chat save, which
        # says `private` itself when the chat is)
        if (str(event.get('type') or '').startswith('continuity_task') and data.get('task_id')
                and task_kept(data.get('task_id'), sm)):
            return False
        if event.get('type') == 'notification_flash':
            return False                      # a passing toast for the person's own page: private-context words become one (core/notify.py)
        for name in chats_named(event.get('type'), event.get('data')):
            s = sm.get_settings_for(name)
            if s is not None and s.get('private_chat'):
                return False
        return not (sm.get_chat_settings() or {}).get('private_chat')
    except Exception:
        return False


def task_kept(task_id, sm) -> bool:
    """For the wall above, and for the notification rows made from the same
    events (core/notify.py): a scheduled task's own events (starting,
    complete, error, progress) name the task and carry its error text, never a
    chat. Is the task one a token is not shown (core/routes/system._kept_task:
    marked private, or answering in a private chat)? The list hid it while its
    events and its rows went out (Blue hunt). `sm`: the chat store of the
    task's person. A task that is gone cannot be judged = yes."""
    from core.api_fastapi import get_system
    task = get_system().continuity_scheduler.get_task(task_id)
    if not isinstance(task, dict) or task.get('privacy_required'):
        return True
    target = task.get('chat_target')
    if not target:
        return False
    return bool(sm.is_chat_hidden(target) or (sm.get_settings_for(target) or {}).get('private_chat'))


def _plugins_own_key(request) -> bool:
    """Is the Bearer header the key a plugin keeps for its own door
    (user/plugin_state/<plugin>_mcp_key.json), on that plugin's own routes?"""
    try:
        path = request.url.path
        if not path.startswith('/api/plugin/'):
            return False
        plugin = path[len('/api/plugin/'):].split('/', 1)[0]
        from core.routes.plugins import _check_plugin_bearer
        return bool(plugin) and _check_plugin_bearer(plugin, request)
    except Exception:
        return False


async def token_gate(request: HTTPConnection):
    """App-wide dependency. For a token caller: a request that names a
    private chat answers 404, the same as a chat that does not exist, and one
    that would act on the open chat while that chat is private answers 403.
    Cannot tell = refused. A person's browser passes untouched.
    Typed HTTPConnection, not Request: an app-wide dependency also runs for
    websocket routes, which have no Request to give (they are session-cookie
    only, core/auth.require_login_ws, so no token ever reaches one)."""
    if request.scope.get('type') != 'http':
        return
    if not token_caller(request) or request.url.path == '/mcp':      # the MCP door has its own rules (core/mcp_server.py)
        return
    # This runs before the route's require_login. A header that is not a real
    # token gets nothing said here: it used to be told 404 for a private chat's
    # name and 403 while a private chat was open, where anyone else gets 401,
    # so a made-up "Bearer x" could ask which private chats exist.
    record = _token_record(request)
    if record is None and not _plugins_own_key(request):
        return
    # (a plugin's own bearer key has no record: it is the one person's, and it IS a key. It used to
    # leave here as "not a token", so nothing below ran and every `request.state.api_token` check read
    # it as the person at their screen: a private chat named to it answered.)
    request.state.api_token = True
    try:
        from core.api_fastapi import get_system
        chat = get_system().llm_chat
        # The private chats to guard are the TOKEN OWNER's. Nobody is acting
        # yet (the login check comes after this), and asking "the chat store"
        # there answered with the one store by fallback.
        of = getattr(chat, 'manager_for', None)
        sm = of(acting.token_owner(record)) if callable(of) else chat.session_manager
    except Exception:
        return                                # no chat store yet (setup, boot): nothing private to reach
    named = set()

    def name(value):
        """A chat name as it was sent AND as a route may clean it. The gate
        looked a name up byte for byte while routes strip it: `?chat=%20diary`
        named no chat here and the private one there, so a key read a private
        chat's whole history; a number (`"session": 123`) was not read at all
        (the random-sample hunt of 2026-12-09)."""
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            value = str(value)
        if isinstance(value, str) and value:
            named.add(value)
            if value.strip():
                named.add(value.strip())

    params = request.path_params
    for key in ('chat_name', 'chat'):
        name(params.get(key))
    q = request.query_params
    for key in ('chat', 'session'):
        for value in q.getlist(key):            # every one sent: a route reads one of them, not always the one read here
            name(value)
    for value in q.getlist('scope'):
        if value.strip().startswith('__rag__:'):
            name(value.strip()[8:])
    body = None
    # The body is read WHATEVER its content type says: a route's
    # `request.json()` never asks, so a key sent `{"chat": "diary"}` labelled
    # text/plain, the gate read nothing, and the key talked into a private
    # chat and was answered. A body too big to hold (an upload) is not read
    # unless it says it is JSON.
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH') and (
            'json' in request.headers.get('content-type', '') or _small_enough(request)):
        raw = await _gate_body(request)         # 413 past the cap: never the whole of a body of any size
        try:
            body = json.loads(raw) if raw else None
            if isinstance(body, dict):
                for key in _CHAT_KEYS:          # chat_target: the chat a scheduled task answers in
                    name(body.get(key))
        except Exception:
            body = None
    try:
        for name in named:
            s = sm.get_settings_for(name)
            if s is not None and s.get('private_chat'):
                raise HTTPException(status_code=404, detail="Chat not found")
        path = request.url.path
        pointer = (path == '/api/chats/active' or any(path == p or path.startswith(p + '/') for p in _POINTER_ROUTES)
                   or bool(_POINTER_ACTIONS.match(path)))
        if (pointer and (sm.get_chat_settings() or {}).get('private_chat')
                and not _names_its_chat(request.method, path, q, body)):
            raise HTTPException(status_code=403, detail=TOKEN_PRIVATE_MSG)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"token gate could not check a chat's privacy, refusing: {type(e).__name__}")
        raise HTTPException(status_code=403, detail="Could not check whether that chat is private.")


async def require_login_ws(websocket) -> bool:
    """WS analogue of require_login — session-cookie only (a browser-mic channel
    has no business with Bearer/API-key callers). SessionMiddleware populates
    sessions for websocket scopes too, so the cookie check is the same; the
    Origin header must match Host (CSRF tokens don't cover WS handshakes —
    same-origin fills that hole). Accepts then closes 4401 on failure so the
    client gets a readable close code instead of a raw handshake reject."""
    from urllib.parse import urlparse
    from core.setup import get_password_hash

    ok = False
    try:
        stored = get_password_hash()
        if stored and websocket.session.get('logged_in') \
                and websocket.session.get('pw') == stored[:29]:
            origin = websocket.headers.get('origin', '')
            host = websocket.headers.get('host', '')
            ok = bool(host) and urlparse(origin).netloc == host
    except Exception as e:
        logger.warning(f"WS auth check failed: {e!r}")
    if not ok:
        await websocket.accept()
        await websocket.close(code=4401)
        return False
    arrived(websocket, acting.session_owner(websocket), 'browser')
    return True


async def require_setup(request: Request):
    """Dependency that requires setup to be complete."""
    from core.setup import is_setup_complete

    if not is_setup_complete():
        raise HTTPException(status_code=307, headers={"Location": "/setup"})

    return True


def mint_session_cookie() -> Optional[str]:
    """A logged-in `sapphire_session` cookie value, as /login would stamp it -
    for this machine's own browser (the browser plugin's self-login switch).
    It dies with the password like any other. None before setup."""
    import json
    from base64 import b64encode
    from itsdangerous import TimestampSigner
    from core.setup import get_password_hash
    from core.api_fastapi import _get_session_secret
    stored = get_password_hash()
    if not stored:
        return None
    import config
    data = {'logged_in': True, 'pw': stored[:29], 'username': getattr(config, 'AUTH_USERNAME', 'user')}
    signed = TimestampSigner(str(_get_session_secret())).sign(b64encode(json.dumps(data).encode('utf-8')))
    return signed.decode('utf-8')


def get_client_ip(request: Request) -> str:
    """Get client IP from request. Uses direct connection IP only (X-Forwarded-For is spoofable)."""
    return request.client.host if request.client else '127.0.0.1'


# ── Endpoint rate limiting (per-session sliding window) ──────────────────────

_endpoint_limits: dict = defaultdict(list)

# The `identity` of every door that checks the LOGIN password again (the
# password change, the keys download): one bucket for all of them and for
# every session. The default bucket is the session's own, and a caller who
# asks for a new session gets a new bucket: five tries, again and again.
LOGIN_PASSWORD_TRIES = 'the-login-password'


def check_endpoint_rate(request: Request, endpoint: str, max_calls: int,
                        window: int = 60, identity: str = None) -> None:
    """Raise 429 if identity exceeds max_calls within window seconds.

    Identity precedence (scout #13, 2026-04-20):
      1. Explicit `identity` arg — callers that authenticated via bearer
         token pass a hash of the token so MCP clients don't all collapse
         into one IP-based bucket when multiple tools hammer the same
         endpoint (MCP `initialize` + `tools/list` + first `tools/call`
         is 3 calls at session start alone).
      2. Session CSRF token if present (standard web flow).
      3. Client IP as last resort.
    """
    _prune_stale_keys()   # was only run from /login — this dict never shrank (E4#6)
    session_id = identity or request.session.get('csrf_token') or get_client_ip(request)
    key = f"{session_id}:{endpoint}"
    now = time.time()
    _endpoint_limits[key] = [t for t in _endpoint_limits[key] if now - t < window]
    if len(_endpoint_limits[key]) >= max_calls:
        raise HTTPException(status_code=429, detail=f"Rate limited — max {max_calls} requests per {window}s")
    _endpoint_limits[key].append(now)
