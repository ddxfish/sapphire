"""Some routes have no place for an integration. They take a signed-in browser,
never an API token (v3 rung 1, 2026-12-01; the tier in rung 2).

The rule for what belongs here: the route runs code the caller supplies,
changes who can get in, or destroys or locks data. Everything else a token may
do stays open until tokens get scopes (rung 4).
"""
import asyncio
import inspect
import types

import pytest
from fastapi import HTTPException

import core.auth as auth

BEARER = {'Authorization': 'Bearer test-token'}

HASH = '$2b$12$' + 'A' * 22 + 'x' * 31          # the password in force; a session carries its first 29 characters


@pytest.fixture(autouse=True)
def _a_password_and_one_real_token(monkeypatch):
    import core.setup as setup
    from core.api_tokens import api_tokens
    monkeypatch.setattr(setup, 'get_password_hash', lambda: HASH)
    monkeypatch.setattr(api_tokens, 'known', lambda c: {'name': 't'} if c == 'test-token' else None)


def _request(headers=None, logged_in=False):
    return types.SimpleNamespace(session={'logged_in': True, 'pw': HASH[:29]} if logged_in else {},
                                 headers=headers or {})


def test_a_token_is_refused():
    with pytest.raises(HTTPException) as e:
        asyncio.run(auth.require_browser(_request(headers=BEARER), True))
    assert e.value.status_code == 403
    assert 'API token' in e.value.detail


def test_a_signed_in_browser_passes_whatever_headers_it_sends():
    assert asyncio.run(auth.require_browser(_request(logged_in=True), True)) is True
    assert asyncio.run(auth.require_browser(_request(headers=BEARER, logged_in=True), True)) is True


def test_login_still_comes_first():
    """require_login rides as a dependency: a caller with no login at all is
    turned away by it, and a test's override of require_login still applies."""
    dep = inspect.signature(auth.require_browser).parameters['_'].default
    assert dep.dependency is auth.require_login


BROWSER_ONLY = {
    # runs code the caller supplies, or replaces the app's own
    ('POST', '/api/workspace/run'),
    ('POST', '/api/plugins/install'),
    ('POST', '/api/system/update'),
    ('POST', '/api/system/integrity/repair'),
    # lifting a hold lets updates through again: the person's own act (2.18)
    ('DELETE', '/api/system/update-hold'),
    # ... and so is hiding a release, or showing it again: a key with the machine tick could skip one (U12)
    ('POST', '/api/system/update-skip'),
    ('DELETE', '/api/system/update-skip'),
    # a row's fix is whatever was registered for it (install packages and switch a plugin on, turn Mind
    # Palace on and start an import): each browser-only at its own route, and open here to class `shape` (H6-3)
    ('POST', '/api/notifications/{rid}/repair'),
    # the folder it serves from is a plugin setting a token can change, so a
    # token could point it anywhere and read any file (hunt, 2026-12-01)
    ('GET', '/workspace/{project}/{path:path}'),
    # can stop the house's own loops (rule 1's switch, v3 rung 4-11b)
    ('PUT', '/api/system/acting'),
    # who can get in
    ('POST', '/api/system/api-tokens'),
    ('DELETE', '/api/system/api-tokens/{token_id}'),
    ('POST', '/api/system/password'),
    # destroys or locks data
    ('POST', '/api/backup/restore'),
    ('POST', '/api/backup/restore-upload'),
    ('DELETE', '/api/backup/delete/{filename}'),
    ('PUT', '/api/backup/password'),
    # every key and password in the clear, in one file (and the login password typed again)
    ('POST', '/api/credentials/download'),
    ('DELETE', '/api/plugins/{plugin_name}/uninstall'),
    ('POST', '/api/plugins/{plugin_name}/purge'),
    ('POST', '/api/settings/reset'),
    ('POST', '/api/vault/setup'),
    ('POST', '/api/vault/rekey'),
    ('POST', '/api/vault/move'),
    ('POST', '/api/vault/move-batch'),
    ('POST', '/api/vault/delete'),
    # every chat in one call (hunt 2026-12-02; a whole memory scope in one call is
    # the same wipe: the memory engine's own route, in the plugin list below)
    ('POST', '/api/chats/bulk-delete'),
    ('POST', '/api/chats/bulk-clear'),
    # a wallet's key is in no backup: deleted, the money is gone for good
    ('DELETE', '/api/bitcoin/wallets/{scope}'),
    # firmware is code, for a device: where it comes from, and a file of one's own
    ('PUT', '/api/devices/firmware/sources'),
    ('POST', '/api/devices/firmware/own'),

    # ── part three (v3 rung 4, R4-3, 2026-12-05; Krem: "close the rest", for every token) ──
    # Five Opus scouts read every core route against the rule; tmp/v3/R4-3-SCOUTS.md.
    # runs code: a coding agent with the caller's mission (and its instructions and
    # answers), pip, a plugin's code swapped in, loaded or switched on
    ('POST', '/api/agents/spawn'),
    ('POST', '/api/agents/{agent_id}/say'),
    ('POST', '/api/agents/{agent_id}/answer'),
    ('POST', '/api/system/extras/{name}/install'),
    ('POST', '/api/plugins/{plugin_name}/install-deps'),
    ('POST', '/api/plugins/{plugin_name}/build-env'),
    ('POST', '/api/plugins/{plugin_name}/revert'),
    ('POST', '/api/plugins/{plugin_name}/reload'),
    ('POST', '/api/plugins/rescan'),
    ('PUT', '/api/webui/plugins/toggle/{plugin_name}'),
    # a stored secret read in the clear
    ('GET', '/api/bitcoin/wallets/{scope}/export'),             # the wallet's private key
    ('GET', '/api/webui/plugins/{plugin_name}/settings'),       # unmasked: API keys, an MCP server's auth header and env
    ('GET', '/api/webui/plugins/ssh/servers'),
    # a stored secret SENT where the caller says. The two Tests did it in one call:
    # a server address in the body, the stored key or password attached to it.
    ('POST', '/api/llm/test/{provider_key}'),
    ('POST', '/api/llm/test-thinking/{provider_key}'),
    ('PUT', '/api/llm/providers/{provider_key}'),
    ('POST', '/api/decision/detect'),                         # probes a saved server with its stored key
    ('POST', '/api/llm/custom-providers'),
    ('DELETE', '/api/llm/custom-providers/{provider_key}'),
    ('PUT', '/api/credentials/llm/{provider}'),                 # her key swapped for the caller's: her turns in their dashboard
    ('DELETE', '/api/credentials/llm/{provider}'),
    ('PUT', '/api/credentials/socks'),
    ('DELETE', '/api/credentials/socks'),
    ('POST', '/api/credentials/socks/test'),
    ('POST', '/api/webui/plugins/email/test'),
    ('POST', '/api/email/accounts/{scope}/test'),
    ('PUT', '/api/email/accounts/{scope}'),
    ('PUT', '/api/webui/plugins/email/credentials'),
    ('PUT', '/api/webui/plugins/ssh/servers'),
    ('POST', '/api/webui/plugins/ssh/test'),                    # the machine's own ssh keys, aimed at any host
    ('PUT', '/api/devices/{device_id}'),                        # a part's address moved while its kept secret follows
    # money
    ('PUT', '/api/bitcoin/wallets/{scope}'),
    # access that outlives the token
    ('POST', '/api/devices/provision'),                         # returns a device's keys
    ('POST', '/api/devices/found/{driver_id}/do'),              # pairs a phone
    ('POST', '/api/worker-door/{door}'),                        # returns a pairing string
    # wipes
    ('DELETE', '/api/webui/plugins/{plugin_name}/settings'),
    ('POST', '/api/prompts/reset'),
    ('POST', '/api/prompts/pieces/trash/purge'),
    ('POST', '/api/prompts/reset-chat-defaults'),
    ('DELETE', '/api/settings/chat-defaults'),

    # ── 4T-0 (2026-12-06): found by the token-permissions recon ──
    ('POST', '/api/devices'),                                   # a second "this computer" with its own backup folder = a plain
    ('POST', '/api/devices/{device_id}/connections'),           # backup anywhere; a satellite row with a chosen key = a way in
    ('GET', '/api/devices/{device_id}/camera/stream'),           # a moving picture of the inside of the house: a person at the page watches, never a key
    ('POST', '/api/vault/unlock'),                              # the passphrase, guessed with no limit
    ('POST', '/api/memory-engine/import'),                      # switches a plugin on (the toggle route is closed)
    # 4T-1: the permissions themselves, and the other half of build-env
    ('PUT', '/api/system/api-tokens/{token_id}'),               # a key that could tick its own boxes would have none
    ('DELETE', '/api/plugins/{plugin_name}/env'),
    ('GET', '/api/avatar_feed/stream'),                         # her face and voice live, for whatever chat is speaking
}

# Plugin routes go through one dispatcher, so the same tier is a manifest
# option there. Remembrance's three were a way around core's own: the backup
# password, a restore over everything, and an offsite backup's deletion.
PLUGIN_BROWSER_ONLY = {
    ('remembrance', 'PUT', 'account'),          # the server address: a token pointed it elsewhere and "test" sent the vault's key there
    ('remembrance', 'PUT', 'password'),
    ('remembrance', 'POST', 'restore'),
    ('remembrance', 'DELETE', 'backup/{backup_id}'),
    ('mindpalace', 'DELETE', 'scopes/{name}'),
    # what removes a memory's way back (hunt 6): a key may put one in the trash and take it out, never empty it
    ('mindpalace', 'POST', 'trash/empty'), ('mindpalace', 'DELETE', 'trash/{tid}'), ('mindpalace', 'DELETE', 'days'),
    ('mcp_client', 'POST', 'servers'),             # its body names a command, and the plugin launches it
    ('status', 'GET', 'logs'),                      # the log file holds chat names (private ones too): never over a key (Blue hunt)
    ('bitcoin', 'DELETE', 'wallet/{scope}'),

    # ── part three (R4-3, 2026-12-05): all 342 manifest routes read against the rule ──
    # money
    ('bitcoin', 'PUT', 'wallet/{scope}'),                       # a new key over a wallet whose old key is in no backup
    # a stored secret sent where the caller says: a server address changes, the kept password follows
    ('calendar', 'POST', 'accounts'),                           # a CalDAV preset borrows a stored mail password for any server
    ('calendar', 'PUT', 'accounts/{account_id}'),
    ('email', 'POST', 'trust'),                                 # pins whatever certificate a host shows right now
    ('social', 'PUT', 'profiles/{profile}/connections/{conn}'),
    ('twilio-voice', 'POST', 'accounts'),
    ('twilio-voice', 'POST', 'elevate/phrase'),             # a mental key's phrase passes through it
    ('twilio-voice', 'POST', 'elevate/authenticator'),      # makes and returns an authenticator secret
    ('wordpress', 'PUT', 'accounts/{scope}'),
    ('wordpress', 'GET', 'accounts'),                           # returns each site's one-use PIN
    # an account, a bot, a browser or a phone that then acts for her and outlives the token
    ('browser', 'POST', 'pair'),
    ('calendar', 'GET', 'auth'), ('calendar', 'GET', 'callback'),
    ('social', 'GET', 'connect/{provider}/{profile}/{conn}'), ('social', 'GET', 'callback/{provider}'),
    ('discord', 'POST', 'accounts'),
    ('telegram', 'POST', 'accounts'), ('telegram', 'POST', 'accounts/bot'),
    ('telegram', 'POST', 'auth/code'), ('telegram', 'POST', 'auth/2fa'),
    # runs what the caller supplies, or reads any folder on the machine
    ('mindpalace', 'POST', 'wake-tools'), ('mindpalace', 'PUT', 'wake-tools/{wid}'),   # any enabled tool, run at every wake
    ('mindpalace', 'POST', 'library/folders'),                  # the library pointed at any folder, its files readable back
    ('mindpalace', 'POST', 'store'),                            # a memory file that failed its check: look again, or START EMPTY
    # her memory as the PERSON reads it, and the marks that keep a row from a model that is not private: a key
    # with the "shape" tick read private-model rows through the console and the librarian's previews, and could
    # release a row it is never shown (the census and the random-sample hunt, 2026-12-09)
    ('mindpalace', 'POST', 'console/peek'), ('mindpalace', 'GET', 'librarian/report'),
    ('mindpalace', 'GET', 'librarian/dedup-preview'), ('mindpalace', 'GET', 'dedup/candidates'),
    ('mindpalace', 'GET', 'librarian/preview'), ('mindpalace', 'GET', 'import/removed'),
    ('mindpalace', 'POST', 'chunks/{cid}/private'), ('mindpalace', 'POST', 'entities/{eid}/private'),
    ('mindpalace', 'POST', 'library/documents/{did}/private'), ('mindpalace', 'POST', 'days/private'),
    # wipes, and a confirmation taken off
    ('mindpalace', 'POST', 'maintenance'), ('mindpalace', 'POST', 'import/scrub'),
    ('mindpalace', 'DELETE', 'library/folders/{fid}'),
    ('calendar', 'DELETE', 'calendars/{name}'),
    ('comfyui', 'DELETE', 'outputs'),
    ('social', 'DELETE', 'profiles/{profile}'),
    ('wordpress', 'PUT', 'config'),                             # `unsupervised` removes the PIN on destructive operations
}

# Settings of a shipped plugin that an API token may not change: each names a
# program to run, lifts a sandbox or a permission, or opens a door. A token
# that could write them had a shell in two requests (hunt 2026-12-02).
PLUGIN_SETTINGS_BROWSER_ONLY = {
    'status': ['custom_status_commands'],
    'claude-code': ['claude_binary', 'permission_mode', 'workspace_dir', 'coder_instructions', 'project_instructions',
                    'plugin_instructions', 'core_instructions', 'max_budget_usd',   # + the folder, what the coder is told, its budget
                    'connection', 'endpoint_url'],                                  # + which model server its sessions talk to
    'coding-harness': ['sandbox', 'blacklist', 'working_dir'],          # + the folder its tools open in
    'browser': ['self_login', 'guard_rails'],
    'mcp_client': ['servers'],
    # part three (R4-3)
    'bitcoin': ['max_send_btc', 'max_day_btc', 'max_fee_rate', 'machine_sends'],        # the money limits
    'ssh': ['blacklist'],                                               # the ssh tool's command guard
    'calendar': ['GCAL_RELAY_URL'],                                     # where Google refresh tokens go
    'sapphire-store': ['store_url'],                                    # where her store tool installs plugins from
    'discord': ['safety.tools_stay_in_server', 'safety.allow_direct_messages', 'bot.allow_all', 'bot.allowlist_ids'],
    'email': ['allow_all_recipients', 'auto_reply_anyone'],             # who she may write to unattended
    'social': ['SOCIAL_DEFAULT_MODE', 'SOCIAL_DROP_SCP', 'SOCIAL_DROP_URL'],   # post with no approval; where images are dropped
    'mindpalace': ['private_model_filter'],                             # off: private-model memories shown to cloud models
    # 4T-0
    'twilio-voice': ['safety_rails'],                                   # the public phone line's guard prompt
    'wakeword-maker': ['data_dir'],                                     # where it writes: any folder
}


def _routes():
    """(method, path) -> the dependencies the app really runs for it."""
    import core.api_fastapi as api
    out = {}
    for r in api.app.routes:
        dependant = getattr(r, 'dependant', None)
        if dependant is None or not getattr(r, 'methods', None):
            continue

        def walk(d, seen):
            for sub in d.dependencies:
                seen.add(sub.call)
                walk(sub, seen)
            return seen
        deps = walk(dependant, set())
        for m in r.methods - {'HEAD', 'OPTIONS'}:
            # the same method and path registered twice: Starlette serves the
            # FIRST, so only checks that EVERY copy carries count
            out[(m, r.path)] = deps & out[(m, r.path)] if (m, r.path) in out else deps
    return out


def test_the_browser_only_tier_is_exactly_this_list():
    """Both ways: a listed route that lost the check is a door reopened, and a
    route that gained it without being listed changed what an integration can
    do without anyone deciding so."""
    routes = _routes()
    missing = sorted(k for k in BROWSER_ONLY if k not in routes)
    assert not missing, f"listed but not in the app: {missing}"
    have = {k for k, deps in routes.items() if auth.require_browser in deps}
    assert have == BROWSER_ONLY, (f"lost the check: {sorted(BROWSER_ONLY - have)}; "
                                  f"gained it unlisted: {sorted(have - BROWSER_ONLY)}")


def test_what_stays_open_to_a_token_on_purpose():
    """Decided, not forgotten (Krem 2026-12-01): a backup download and an
    event emit; the cancel of a scheduled update (the safe direction); the
    vault's lock; and the fixed-recipe installers a script drives."""
    routes = _routes()
    for key in [('POST', '/api/events/emit/{source_name}'), ('DELETE', '/api/system/update'),
                ('POST', '/api/vault/lock'), ('POST', '/api/system/gpu/install'),
                ('POST', '/api/system/restart'), ('GET', '/api/system/api-tokens')]:
        assert key in routes, key
        assert auth.require_browser not in routes[key], key
        assert auth.require_login in routes[key], key


# ── the doors that ask for no login at all ──
# Nothing pinned this class (rung 4 recon, 2026-12-05). A new route written
# without `Depends(require_login)` is open to the network, and no test said
# so. Each door here has its own guard, named beside it; where the guard is a
# call inside the handler, the test below looks for that call.
DEVICE = "the device's own key"
NO_LOGIN = {
    # open on purpose: the pages you reach before you can log in, and files with no secrets
    ('Mount', '/static'): 'open: the web UI files',
    ('Mount', '/user-assets'): 'open: pictures and sounds the person added to the UI',
    ('Mount', '/user-fonts'): 'open: fonts',
    ('Mount', '/core-widgets'): 'open: widget files',
    ('GET', '/favicon.ico'): 'open',
    ('GET', '/login'): 'open: the login page',
    ('POST', '/login'): 'open: checks the password; rate limited',
    ('GET', '/setup'): ('open until a password exists', 'is_setup_complete'),
    ('POST', '/setup'): ('open until a password exists', 'is_setup_complete'),
    ('GET', '/api/health'): 'open: says only that the server is up',
    # a caller with a secret of its own
    ('GET', '/api/events/webhook/{path:path}'): ("the task's webhook secret", 'compare_digest'),
    ('POST', '/api/events/webhook/{path:path}'): ("the task's webhook secret", 'compare_digest'),
    ('PUT', '/api/events/webhook/{path:path}'): ("the task's webhook secret", 'compare_digest'),
    ('POST', '/api/devices/{device_id}/wake'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/voice'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/room'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/text'): (DEVICE, '_device_key('),
    ('GET', '/api/devices/{device_id}/text'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/press'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/ask'): (DEVICE, '_device_key('),
    ('GET', '/api/devices/{device_id}/chats'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/chat'): (DEVICE, '_device_key('),
    ('POST', '/api/devices/{device_id}/face/shown'): (DEVICE, '_device_key('),
    ('GET', '/api/devices/{device_id}/history'): (DEVICE, '_device_key('),
    ('GET', '/api/devices/{device_id}/events'): (DEVICE, '_device_key('),
    # the login is asked inside, because the door has a second key or is a socket
    ('GET', '/api/plugin/{plugin_name}/{path:path}'): ("login, or the plugin's own key", 'await require_login(request)'),
    ('POST', '/api/plugin/{plugin_name}/{path:path}'): ("login, or the plugin's own key", 'await require_login(request)'),
    ('PUT', '/api/plugin/{plugin_name}/{path:path}'): ("login, or the plugin's own key", 'await require_login(request)'),
    ('DELETE', '/api/plugin/{plugin_name}/{path:path}'): ("login, or the plugin's own key", 'await require_login(request)'),
    ('APIWebSocketRoute', '/ws/plugin/{plugin_name}/{path:path}'): ("a logged-in browser, or a device's proof", 'require_login_ws'),
    ('APIWebSocketRoute', '/ws/conversation'): ('a logged-in browser', 'require_login_ws'),
}


def _doors():
    """Every door of the app, sockets and file mounts too: (method or kind, path) -> (dependencies, handler)."""
    import core.api_fastapi as api
    out = {}
    for r in api.app.routes:
        dependant = getattr(r, 'dependant', None)

        def walk(d, seen):
            for sub in d.dependencies:
                seen.add(sub.call)
                walk(sub, seen)
            return seen
        deps = walk(dependant, set()) if dependant is not None else set()
        for m in (getattr(r, 'methods', None) or {type(r).__name__}) - {'HEAD', 'OPTIONS'}:
            key = (m, r.path)
            out[key] = (deps & out[key][0] if key in out else deps, getattr(r, 'endpoint', None))
    return out


def test_the_doors_that_ask_for_no_login_are_exactly_these_and_each_has_its_guard():
    doors = _doors()
    have = {k for k, (deps, _) in doors.items() if auth.require_login not in deps}
    have.add(('Mount', '/user-assets'))        # mounted only when the folder exists at boot: here it may not
    assert have == set(NO_LOGIN), (f"a door with no login that is not listed (add `Depends(require_login)`, or list it "
                                   f"here with its guard): {sorted(have - set(NO_LOGIN))}; "
                                   f"listed but gone or now behind a login: {sorted(set(NO_LOGIN) - have)}")
    for key, guard in NO_LOGIN.items():
        if isinstance(guard, tuple):
            assert guard[1] in inspect.getsource(doors[key][1]), f"{key}: its guard ({guard[0]}) is no longer called"


def test_every_door_has_a_method_or_a_kind_we_know():
    """A kind of route this file has never seen (a new mount class, a host
    route) would sit outside both lists: fail until someone looks."""
    kinds = {k[0] for k in _doors()}
    assert kinds <= {'GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'Mount', 'APIWebSocketRoute'}, kinds


CORE_SETTINGS_BROWSER_ONLY = {
    'ALLOW_UNSIGNED_PLUGINS', 'PLUGIN_KEYS_URL', 'STORE_URL', 'PRIVATE_ALLOW_UNFLAGGED_TOOLS',
    'BACKUPS_DIR', 'BACKUPS_ENABLED', 'BACKUPS_ENCRYPT_LOCAL', 'BACKUPS_EXCLUDE_PATTERNS', 'BACKUPS_KEEP_DAILY',
    'BACKUPS_KEEP_MANUAL', 'BACKUPS_KEEP_MONTHLY', 'BACKUPS_KEEP_UPDATE', 'BACKUPS_KEEP_WEEKLY',
    'DEVICE_FIRMWARE_SOURCE', 'DEVICE_FIRMWARE_SOURCES', 'DEVICE_FIRMWARE_SOURCES_OFF',
    'MCP_ROOM_INVITES', 'MCP_ROOM_LOBBY', 'MCP_ROOM_PERSONA', 'MCP_ROOM_SHARE_TOOLS',
    'MCP_SERVER_ENABLED', 'MCP_SERVER_MIC', 'MCP_SERVER_TOOLS',
    'TTS_SHARE_ENABLED', 'TTS_SHARE_PORT', 'VAULT_IDLE_MINUTES',
    'WEB_UI_HOST', 'WEB_UI_PORT', 'WEB_UI_SSL_ADHOC',
    # part three (R4-3): a server that a stored key or her words are then sent to
    'LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS',                    # base_url keeps the key; is_local opens private chats; api_key_env reads any env var
    'EMBEDDING_API_URL', 'SAPPHIRE_ROUTER_URL', 'SAPPHIRE_ROUTER_TENANT_ID',
    'TTS_PRIMARY_SERVER', 'TTS_FALLBACK_SERVER',                # every sentence she speaks, private chats included
    'SOCKS_HOST', 'SOCKS_PORT',                                 # the stored proxy login goes there
    # the owner's proxy taken off, a door opened on the LAN
    'SOCKS_ENABLED', 'SOCKS_REMOTE_DNS', 'SOCKS_ROUTE_LLM', 'SOCKS_NO_PROXY_EXTRA',
    'TTS_SERVER_HOST', 'TTS_SERVER_PORT',
    # what her own tools may switch
    'AI_TOOLSET_SWITCH_ENABLED', 'AI_MODEL_SWITCH_ENABLED', 'AI_MODEL_SWITCH_ROSTER', 'AI_MODEL_SWITCH_RATCHET',
    'SETUP_PENDING',                                            # makes the next boot install and switch on a plugin
    # 4T-0: three credentials that are plain settings (a swapped key puts her speech in the caller's account)
    'STT_FIREWORKS_API_KEY', 'TTS_ELEVENLABS_API_KEY', 'EMBEDDING_API_KEY',
    'LOCAL_MIC_PERSON',                                         # R4-8c: whose voice turns this computer's mic's are
    # core decisions: where decision states go, its key, and the log of them on disk
    'DECISION_PROVIDER', 'DECISION_API_URL', 'DECISION_API_KEY', 'DECISION_LOG',
    'DECISION_SOFT_CAP', 'DECISION_HARD_CAP',      # the cost caps: a key could have lifted them
}


def test_the_core_settings_closed_to_tokens_are_exactly_these():
    """The list lives in core/settings_homes.json and the test beside this one
    checked five of its keys: a key dropped from the file reopened that setting
    to every token and nothing failed (rung 4 recon). Both ways, like the routes."""
    import json
    from pathlib import Path
    import core.settings_manager as sm
    homes = json.loads((Path(sm.__file__).parent / 'settings_homes.json').read_text(encoding='utf-8'))
    have = set(homes['browser_only'])
    assert have == CORE_SETTINGS_BROWSER_ONLY, (f"reopened to tokens: {sorted(CORE_SETTINGS_BROWSER_ONLY - have)}; "
                                                f"closed without being listed: {sorted(have - CORE_SETTINGS_BROWSER_ONLY)}")


def test_the_shipped_plugin_routes_in_the_tier_are_exactly_these():
    import json
    from core.paths import SYSTEM_PLUGINS_DIR
    have = set()
    for manifest in sorted(SYSTEM_PLUGINS_DIR.glob('*/plugin.json')):
        data = json.loads(manifest.read_text(encoding='utf-8'))
        for r in (data.get('capabilities') or {}).get('routes') or []:
            if isinstance(r, dict) and r.get('browser'):
                have.add((manifest.parent.name, r.get('method'), r.get('path')))
    assert have == PLUGIN_BROWSER_ONLY


def _dispatch(monkeypatch, opts, headers=None, session=None, plugin_key=False):
    import core.api_fastapi  # noqa: F401
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    ran = []

    def handler(**kw):
        ran.append(1)
        return {'ok': True}
    fake = types.SimpleNamespace(get_route_handler=lambda name, method, path: (handler, {}, opts),
                                 get_plugin_settings=lambda name: {}, get_credentials=lambda: None)
    monkeypatch.setattr(pl, 'plugin_loader', fake)
    monkeypatch.setattr(pr, '_check_plugin_bearer', lambda name, request: plugin_key)
    monkeypatch.setattr(pr, 'check_endpoint_rate', lambda *a, **k: None, raising=False)
    import core.auth as a
    monkeypatch.setattr(a, 'check_endpoint_rate', lambda *a_, **k: None)

    async def _login(request):
        return True
    monkeypatch.setattr(pr, 'require_login', _login)

    async def _json():
        return {}
    request = types.SimpleNamespace(method='POST', headers=headers or {}, session=session or {}, json=_json,
                                    query_params={}, client=types.SimpleNamespace(host='10.0.0.9'),
                                    state=types.SimpleNamespace())
    return asyncio.run(pr.plugin_route_dispatch('p', 'restore', request)), ran


LIVE = {'logged_in': True, 'pw': HASH[:29]}


def test_a_plugin_route_marked_browser_refuses_a_token_and_the_plugins_own_key(monkeypatch):
    for kw in ({'headers': BEARER}, {'headers': {'Authorization': 'Bearer the-plugin-key'}, 'plugin_key': True}):
        with pytest.raises(HTTPException) as e:
            _dispatch(monkeypatch, {'browser': True}, **kw)
        assert e.value.status_code == 403 and 'signed-in browser' in e.value.detail


def test_a_plugin_route_marked_browser_serves_the_person_at_the_screen(monkeypatch):
    out, ran = _dispatch(monkeypatch, {'browser': True}, session=LIVE)
    assert out == {'ok': True} and ran == [1]


def test_a_plugin_route_not_marked_still_takes_a_token(monkeypatch):
    out, ran = _dispatch(monkeypatch, {'browser': False}, headers=BEARER)
    assert out == {'ok': True} and ran == [1]


# ── settings a token may not change (hunt 2026-12-02) ──

def test_the_shipped_plugin_settings_closed_to_tokens_are_exactly_these():
    import json
    from core.paths import SYSTEM_PLUGINS_DIR
    have = {}
    for manifest in sorted(SYSTEM_PLUGINS_DIR.glob('*/plugin.json')):
        caps = json.loads(manifest.read_text(encoding='utf-8')).get('capabilities') or {}
        if caps.get('browser_only_settings'):
            have[manifest.parent.name] = caps['browser_only_settings']
            declared = {f.get('key') for f in caps.get('settings') or []}
            if manifest.parent.name not in ('mcp_client', 'ssh'):  # `servers`, and the ssh tool's `blacklist`, are kept beside the declared settings
                assert set(caps['browser_only_settings']) <= declared, manifest.parent.name
    assert have == PLUGIN_SETTINGS_BROWSER_ONLY


def _save_plugin_settings(monkeypatch, tmp_path, body, headers=None, session=None, closed=('custom_status_commands',)):
    import core.api_fastapi  # noqa: F401
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    fake = types.SimpleNamespace(get_plugin_info=lambda name: {'manifest': {'capabilities': {'browser_only_settings': list(closed)}}})
    monkeypatch.setattr(pl, 'plugin_loader', fake)
    monkeypatch.setattr(pr, '_require_known_plugin', lambda name: None)
    monkeypatch.setattr(pr, 'USER_PLUGIN_SETTINGS_DIR', tmp_path)
    monkeypatch.setattr(pr, '_propagate_settings_change', lambda name, merged: None)

    async def _json():
        return {'settings': body}
    request = types.SimpleNamespace(headers=headers or {}, session=session or {}, json=_json)
    return asyncio.run(pr.update_plugin_settings('status', request, True))


def test_a_token_cannot_write_a_plugin_setting_that_runs_a_program(monkeypatch, tmp_path):
    with pytest.raises(HTTPException) as e:
        _save_plugin_settings(monkeypatch, tmp_path, {'custom_status_commands': 'x ::: id', 'refresh_seconds': 5}, headers=BEARER)
    assert e.value.status_code == 403 and 'custom_status_commands' in e.value.detail
    assert not (tmp_path / 'status.json').exists(), "nothing of that save was written"
    out = _save_plugin_settings(monkeypatch, tmp_path, {'refresh_seconds': 5}, headers=BEARER)
    assert out['settings'] == {'refresh_seconds': 5}, "its other settings stay a token's to change"
    out = _save_plugin_settings(monkeypatch, tmp_path, {'custom_status_commands': 'uptime ::: uptime'}, session=LIVE)
    assert out['settings']['custom_status_commands'] == 'uptime ::: uptime', "the person at the screen still can"


def _core_setting_request(monkeypatch, headers=None, session=None):
    import core.api_fastapi  # noqa: F401
    from core.routes import settings as sr
    return sr, types.SimpleNamespace(headers=headers or {}, session=session or {})


def test_core_settings_closed_to_tokens_come_from_the_homes_file(monkeypatch):
    import json
    from pathlib import Path
    sr, token = _core_setting_request(monkeypatch, headers=BEARER)
    homes = json.loads((Path(sr.__file__).parent.parent / 'settings_homes.json').read_text(encoding='utf-8'))
    assert set(homes['browser_only']) <= set(homes['homes']), "every closed key is a real setting"
    for key in ('ALLOW_UNSIGNED_PLUGINS', 'BACKUPS_KEEP_DAILY', 'MCP_SERVER_TOOLS', 'WEB_UI_HOST', 'PRIVATE_ALLOW_UNFLAGGED_TOOLS'):
        assert key in homes['browser_only']
        with pytest.raises(HTTPException) as e:
            sr._refuse_token(token, [key, 'DEFAULT_USERNAME'])
        assert e.value.status_code == 403 and key in e.value.detail and 'DEFAULT_USERNAME' not in e.value.detail
    sr._refuse_token(token, ['DEFAULT_USERNAME', 'TTS_PROVIDER'])                # everyday settings stay open
    _sr, browser = _core_setting_request(monkeypatch, session=LIVE)
    sr._refuse_token(browser, ['ALLOW_UNSIGNED_PLUGINS'])                        # a signed-in browser is never asked


def test_all_three_settings_doors_ask(monkeypatch):
    """The batch save, the single save and the remove each refuse before they
    read or write anything."""
    import inspect as _inspect
    from core.routes import settings as sr
    for door in (sr.update_settings_batch, sr.update_setting, sr.delete_setting):
        body = _inspect.getsource(door)
        assert '_refuse_token(request' in body, door.__name__
        assert body.index('_refuse_token(request') < body.index('settings.set(') if 'settings.set(' in body else True


def test_a_keys_browser_lane_gets_no_login_to_this_sapphire_without_the_browser_tick(monkeypatch):
    """With the "Log in to this Sapphire" switch on, every lane got a fresh
    session cookie, a plain API token's included: a token driving that browser
    had every route a token is refused. Then every PERSONA key's lane still
    did. Now a key's lane is signed in only while the key holds the `browser`
    tick (v3 rung 4T-3e; core/plugins/browser/tests/test_key_lanes.py has the
    rest)."""
    import core.api_tokens as tokens_mod
    from plugins.browser import engine
    monkeypatch.setattr(engine, 'settings', {'self_login': True})
    monkeypatch.setattr(engine, '_key_of', {})
    keys = {'k-plain': {'id': 'k-plain', 'persona': None, 'permissions': ['talk', 'outside', 'machine', 'shape', 'chats', 'bulk']},
            'k-persona': {'id': 'k-persona', 'persona': 'claude', 'permissions': ['talk'], 'door_ticks': True},
            'k-ticked': {'id': 'k-ticked', 'persona': 'claude', 'permissions': ['browser'], 'door_ticks': True}}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: keys.get(key_id))
    assert engine.lane_name('client') == engine.PLAIN_TOKEN_LANE and engine.lane_name(None) != engine.PLAIN_TOKEN_LANE
    assert engine.wants_login(engine.lane_name(None)) is True                    # her own lane
    assert engine.wants_login(engine.lane_name('client')) is False               # a caller at the door that is no key
    assert engine.wants_login(engine.key_lane('k-plain')) is False               # every tick but the browser's
    assert engine.wants_login(engine.key_lane('k-persona')) is False             # a persona is not a reason
    assert engine.wants_login(engine.key_lane('k-ticked')) is True               # the person ticked it for this key
    monkeypatch.setattr(engine, 'settings', {'self_login': False})
    assert engine.wants_login(engine.lane_name(None)) is False and engine.wants_login(engine.key_lane('k-ticked')) is False


def test_a_closed_setting_cannot_ride_inside_an_object(monkeypatch):
    """`PUT /api/settings/ZZ {"value": {"ALLOW_UNSIGNED_PLUGINS": true}}`: the
    key is not on the closed list, the value was saved as it came, and the
    next load took it apart into settings. One request and a reload set every
    closed key. An object under a key the file does not keep whole is refused
    at all three doors, for a browser as well: it was never a value."""
    import inspect as _inspect
    sr, token = _core_setting_request(monkeypatch, headers=BEARER)
    from core.settings_manager import settings
    for items in ({'ZZ': {'ALLOW_UNSIGNED_PLUGINS': True}}, {'plugins': {'ALLOW_UNSIGNED_PLUGINS': True}},
                  {'backups': None}):
        with pytest.raises(HTTPException) as e:
            sr._refuse_shape(settings, items)
        assert e.value.status_code == 400
    sr._refuse_shape(settings, {'DEFAULT_USERNAME': 'Sam', 'LLM_PROVIDERS': {'x': {}}, 'PERSONA_FAVORITES': ['a']})
    for door in (sr.update_settings_batch, sr.update_setting, sr.delete_setting):
        body = _inspect.getsource(door)
        assert '_refuse_shape(settings' in body, door.__name__
        for write in ('settings.set(', 'settings.persist(', 'settings.remove_user_override('):
            if write in body:
                assert body.index('_refuse_shape(settings') < body.index(write), (door.__name__, write)


# ── part three, the settings doors (R4-3) ──

def test_a_token_changes_only_settings_that_exist(monkeypatch):
    """The save doors take ANY key name. `BASE_DIR` is no setting, and written
    it decided at the next boot where backups go and what they hold. A token
    writes keys from the homes list; a signed-in browser is not asked."""
    sr, token = _core_setting_request(monkeypatch, headers=BEARER)
    with pytest.raises(HTTPException) as e:
        sr._refuse_token(token, ['BASE_DIR', 'DEFAULT_USERNAME'])
    assert e.value.status_code == 403 and 'BASE_DIR' in e.value.detail and 'DEFAULT_USERNAME' not in e.value.detail
    _sr, browser = _core_setting_request(monkeypatch, session=LIVE)
    sr._refuse_token(browser, ['BASE_DIR'])


def test_a_token_cannot_ask_a_provider_pick_to_install_and_switch_on_a_plugin(monkeypatch):
    """`wake_providers` is a flag in the batch body, not a key: the key list never saw it."""
    sr, _ = _core_setting_request(monkeypatch)
    monkeypatch.setattr(sr, '_writable', lambda: None)

    async def _json():
        return {'settings': {'TTS_PROVIDER': 'piper'}, 'wake_providers': True}
    with pytest.raises(HTTPException) as e:
        asyncio.run(sr.update_settings_batch(types.SimpleNamespace(headers=BEARER, session={}, json=_json), True))
    assert e.value.status_code == 403 and 'wake_providers' in e.value.detail


def test_a_token_reads_a_mask_where_a_setting_can_hold_a_secret(monkeypatch):
    """A provider record can carry an auth header, and a speech server given as
    a pairing string carries its key. The suffix rule sees neither."""
    sr, _ = _core_setting_request(monkeypatch)
    from core.settings_manager import settings
    held = {'LLM_PROVIDERS': {'claude': {'extra_headers': {'X-Gateway': 'secret'}}},
            'LLM_CUSTOM_PROVIDERS': {'box': {'base_url': 'http://u:p@box'}},
            'TTS_PRIMARY_SERVER': 'https://voice:5013/#key=secret&pin=ab', 'TTS_FALLBACK_SERVER': 'https://v2/#key=s',
            'DEFAULT_USERNAME': 'Tester'}
    monkeypatch.setattr(settings, 'get_all_settings', lambda: dict(held))
    monkeypatch.setattr(settings, 'get', lambda key, default=None: held.get(key, default))
    as_token = types.SimpleNamespace(headers=BEARER, session={})
    as_browser = types.SimpleNamespace(headers={}, session=LIVE)
    got = asyncio.run(sr.get_all_settings(as_token, True))['settings']
    assert all('secret' not in str(got[k]) and got[k] == '••••••••' for k in sr._TOKEN_NEVER_READS)
    assert got['DEFAULT_USERNAME'] == 'Tester'
    assert asyncio.run(sr.get_all_settings(as_browser, True))['settings']['TTS_PRIMARY_SERVER'].endswith('pin=ab')
    for key in sr._TOKEN_NEVER_READS:
        assert asyncio.run(sr.get_setting(key, as_token, True))['value'] == '••••••••'
        assert asyncio.run(sr.get_setting(key, as_browser, True))['value'] == held[key]
    assert sr._TOKEN_NEVER_READS <= CORE_SETTINGS_BROWSER_ONLY, "a mask a token could write back would become the value"


# ── a plugin's slash command is for the person only (H6-3, 2026-12-24) ──

def test_a_key_may_run_cores_commands_and_never_a_plugins(monkeypatch):
    """POST /api/commands/run is class `chats`: it ran a store plugin's commands for any key with that tick,
    whatever that plugin's own routes would ask of a caller."""
    from core import commands
    from core.routes import commands as routes
    ran = []
    monkeypatch.setattr(commands, '_commands', {})
    commands.register('tidy', lambda chat, args, by: ran.append(('tidy', chat)) or {'say': 'tidied'})
    commands.register('shop', lambda chat, args, by: ran.append(('shop', chat)) or {'say': 'bought'}, plugin='a-store-plugin')
    assert commands.plugin_of('/shop now') == 'a-store-plugin' and commands.plugin_of('/SHOP') == 'a-store-plugin'
    assert commands.plugin_of('/tidy') is None and commands.plugin_of('/nope') is None
    assert commands.plugin_of('hello') is None and commands.plugin_of(None) is None and commands.plugin_of(['/shop']) is None
    monkeypatch.setattr(routes, '_edit_target', lambda request, system: 'desk')

    def ask(line, **kw):
        req = _request(**kw)

        async def body():
            return {'line': line}
        req.json = body
        return asyncio.run(routes.run_command(req, system=None))

    with pytest.raises(HTTPException) as e:
        ask('/shop', headers=BEARER)
    assert e.value.status_code == 403 and "plugin's" in e.value.detail and ran == []
    assert ask('/tidy', headers=BEARER) == {'ok': True, 'say': 'tidied'}        # a chat edit: the key's `chats` tick decides
    assert ask('/shop', logged_in=True) == {'ok': True, 'say': 'bought'}         # the person at their screen
    assert ask('/shop', headers=BEARER, logged_in=True)['ok'] is True            # a browser, whatever headers it sends
    assert ran == [('tidy', 'desk'), ('shop', 'desk'), ('shop', 'desk')]
