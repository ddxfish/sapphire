"""OAuth lifecycle against a loopback issuer and real Streamable HTTP MCP sessions."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest
from starlette.datastructures import QueryParams

from core.credentials_manager import CredentialsManager
from core.plugin_settings import home as folder_home
from core import credentials_manager as cm, person, plugin_settings
from plugins.mcp_client import daemon, oauth
from plugins.mcp_client.routes import servers
from test_mcp_client_transports import client, http_peer, invoke, MCPHandler, wait_for


class Issuer(MCPHandler):
    def do_GET(self):
        p = self.server
        if self.path == "/mcp":
            if p.fallback or p.post_only:
                return self.reply(405)
            return self.reply(401, **{"WWW-Authenticate": f'Bearer resource_metadata="{p.root}/metadata", scope="read"'})
        if self.path in ("/metadata", "/.well-known/oauth-protected-resource/mcp"):
            if p.post_only and self.path != "/metadata":
                return self.reply(404)
            scopes = ["read", "write"] if p.post_only else ["read"]
            return self.reply(200, dict(resource=p.resource, authorization_servers=[p.root], scopes_supported=scopes))
        if self.path == "/.well-known/oauth-authorization-server":
            return self.reply(200, dict(issuer=p.root, token_endpoint=p.root + "/token",
                                        authorization_endpoint=p.root + "/authorize",
                                        registration_endpoint=p.root + "/register",
                                        code_challenge_methods_supported=["S256"],
                                        authorization_response_iss_parameter_supported=True,
                                        token_endpoint_auth_methods_supported=[p.method]))
        if self.path.startswith("/authorize?"):
            args = dict(parse_qsl(urlsplit(self.path).query))
            assert args["resource"] == p.url and args["code_challenge_method"] == "S256"
            assert args["response_type"] == "code" and args["scope"] == "read"
            p.challenge = args["code_challenge"]
            p.callback = args["redirect_uri"]
            params = urlencode(dict(state=args["state"], iss=p.root, code="private-code"))
            return self.reply(302, Location=p.callback + "?" + params)
        self.reply(404)

    def do_POST(self):
        p = self.server
        if self.path == "/mcp":
            if not self.headers.get("Authorization") and p.post_only:
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert msg["method"] == "initialize" and msg["params"]["protocolVersion"]
                assert "text/event-stream" in self.headers["Accept"]
                p.probes += 1
                return self.reply(401, **{"WWW-Authenticate": f'Bearer resource_metadata="{p.root}/metadata", scope="read"'})
            if p.redirect:
                return self.reply(307, Location=p.root + "/unrelated")
            if self.headers.get("Authorization") in p.valid:
                p.bearer = self.headers["Authorization"]
            return super().do_POST()
        if self.path == "/unrelated":
            p.leaks.append(self.headers.get("Authorization"))
            return self.reply(400)
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/register":
            registration = json.loads(data)
            p.registrations.append(registration)
            assert registration["token_endpoint_auth_method"] == "none"
            return self.reply(201, dict(registration, client_id="dynamic"))
        if self.path != "/token":
            return self.reply(404)
        args = dict(parse_qsl(data.decode()))
        p.exchanges.append(args)
        assert args["resource"] == p.url
        if p.failure:
            return self.reply(p.failure, dict(error="invalid_grant", error_description="private-text"))
        grant = args["grant_type"]
        if grant == "authorization_code":
            assert args["code"] == "private-code" and args["redirect_uri"] == p.callback
            challenge = hashlib.sha256(args["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(challenge).decode().rstrip("=") == p.challenge
        elif grant == "refresh_token":
            assert args["refresh_token"] == p.refresh
        else:
            assert grant == "client_credentials" and args["scope"] == "read"
        if p.method == "client_secret_basic":
            expected = base64.b64encode(b"app:private-secret").decode()
            assert self.headers["Authorization"] == "Basic " + expected
            assert "client_secret" not in args
        elif p.method == "client_secret_post":
            assert args["client_secret"] == "private-secret" and args["client_id"] == "app"
        else:
            assert args["client_id"] in ("dynamic", "registered")
        n = len(p.exchanges)
        result = dict(access_token=f"private-access-{n}", token_type="Bearer", expires_in=p.lifetime)
        if grant != "client_credentials" and p.rotate:
            p.refresh = result["refresh_token"] = f"private-refresh-{n}"
        if not p.reject:
            p.valid.add("Bearer " + result["access_token"])
        self.reply(200, result)


def setup_peer(p):
    p.post_only, p.probes = False, 0
    p.lifetime = 3600
    p.registrations, p.exchanges, p.valid, p.leaks = [], [], set(), []
    p.method, p.resource, p.rotate = "none", p.url, True
    p.failure, p.redirect, p.reject, p.fallback = None, False, False, False


@pytest.fixture
def peer(client, monkeypatch, tmp_path):
    client.store = tmp_path / "oauth-credentials.json"
    store = CredentialsManager(client.store, migrate=False)
    monkeypatch.setattr(cm, "credentials", store)
    # Exercise the same data-folder identity and .kept.json path as the app.
    monkeypatch.setattr(person, "person_id", lambda: "a" * 32)
    monkeypatch.setattr(plugin_settings, "home", folder_home)  # conftest disables it by default
    monkeypatch.setattr(plugin_settings, "_no_home_at", 0.0)
    with http_peer(Issuer) as p:
        setup_peer(p)
        yield p


def credential_files(client):
    # Kept secrets must survive writes by older installations.
    files = list(client.store.parent.glob("oauth-credentials*.json"))
    assert client.store.with_suffix(".kept.json") in files
    return "".join(path.read_text() for path in files)


def browser(params=None, session="session"):
    return SimpleNamespace(base_url="https://lan-host.local:8074/", session={"csrf_token": session},
                           query_params=QueryParams(params or {}))


def add(peer, name="test", auth="oauth"):
    result = servers.add_server(body=dict(type="http", name=name, url=peer.url, auth=auth))
    assert result["status"] == oauth.SIGN_IN


def authorize(peer, name="test", **body):
    result = servers.start_oauth(name=name, request=browser(), body=body)
    assert "authorization_url" in result, result
    location = httpx.get(result["authorization_url"], trust_env=False).headers["Location"]
    assert location.startswith(str(browser().base_url).rstrip("/") + oauth.CALLBACK + "?")
    return dict(parse_qsl(urlsplit(location).query))


def login(peer, name="test", **body):
    add(peer, name)
    result = servers.oauth_callback(request=browser(authorize(peer, name, **body)))
    assert result.status_code == 200 and b"Connected." in result.body, result.body
    return daemon.get_server(name)["auth"]


def due(auth):
    grant = oauth._load(auth.key)
    grant.update(renew=time.time()-20, expires=time.time()-10)
    oauth._save(auth.key, grant)


def test_consent_toolsets_two_accounts_and_signout(client, peer, caplog):
    first = login(peer)
    assert invoke(client, "test__double", {"x": 3}) == ("6", True)
    other = login(peer, "other", client_id="registered")
    assert len(peer.registrations) == 1
    assert servers.reconnect_server(name="test")["status"] == "connected"
    assert len(peer.exchanges) == 2
    assert first.current() != other.current()
    assert servers.sign_out(name="test")["status"] == oauth.SIGN_IN
    assert not oauth._load(first.key) and "test__double" not in client.fm.execution_map
    assert invoke(client, "other__double", {"x": 9}, "other") == ("18", True)
    assert peer.seen[-1][1] == "Bearer private-access-2"
    assert "private-" not in (str(asyncio.run(servers.list_servers())) + client.path.read_text()
                              + credential_files(client) + caplog.text)
    assert servers.remove_server(name="other")["status"] == "removed"
    assert not oauth._load(other.key)


def test_restart_concurrency_rotation_and_idle(client, peer, monkeypatch):
    auth = login(peer)
    daemon.stop()
    due(auth)
    store = CredentialsManager(client.store, migrate=False)
    monkeypatch.setattr(cm, "credentials", store)
    daemon.start(client.loader, client.settings())
    wait_for(lambda: daemon.get_tool_server("test__double"))
    assert peer.exchanges[-1]["refresh_token"] == "private-refresh-1"
    auth = daemon.get_server("test")["auth"]
    assert oauth._load(auth.key)["refresh"] == "private-refresh-2"
    peer.rotate = False
    due(auth)
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(lambda _: auth.current(), range(12))) == {"private-access-3"}
    assert len(peer.exchanges) == 3 and oauth._load(auth.key)["refresh"] == "private-refresh-2"
    due(auth)
    auth.renew_time = time.time()-1
    wait_for(lambda: len(peer.exchanges) == 4)
    assert invoke(client, "test__double", {"x": 3}) == ("6", True)
    assert peer.seen[-1][1] == "Bearer private-access-4"


def test_callback_validation_and_retry(client, peer):
    add(peer)
    params = authorize(peer)
    for request in [browser(dict(params, state="wrong")), browser(params, "different"),
                    browser(list(params.items()) + [("code", "duplicate")])]:
        assert servers.oauth_callback(request=request).status_code == 400
    for field in [dict(iss="wrong"), dict(error="access_denied")]:
        assert servers.oauth_callback(request=browser(dict(authorize(peer), **field))).status_code == 400
    assert not peer.exchanges and not client.fm.execution_map
    params = authorize(peer)
    assert servers.oauth_callback(request=browser(params)).status_code == 200
    assert servers.oauth_callback(request=browser(params)).status_code == 400
    assert len(peer.exchanges) == 1


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
def test_service_account(client, peer, method):
    peer.method = method
    add(peer, auth="client_credentials")
    creds = dict(client_id="app", client_secret="private-secret")
    assert "error" in servers.start_oauth(name="test", request=browser(), body=creds)
    result = servers.start_oauth(name="test", request=browser(), body=dict(creds, issuer=peer.root))
    assert result["status"] == "connected", result
    due(daemon.get_server("test")["auth"])
    assert invoke(client, "test__double", {"x": 9}) == ("18", True)
    assert [a["grant_type"] for a in peer.exchanges] == ["client_credentials"] * 2
    assert "private-" not in client.path.read_text() + credential_files(client)


def test_401_refresh_once_then_stop(client, peer):
    auth = login(peer)
    peer.valid.clear()
    peer.bearer = None
    assert invoke(client, "test__double", {"x": 11}) == ("22", True)
    assert len(peer.exchanges) == 2
    peer.valid.clear()
    peer.bearer = None
    peer.reject = True
    assert not invoke(client, "test__double", {"x": 11})[1]
    wait_for(lambda: not daemon.get_tool_server("test__double"))
    assert not oauth._load(auth.key)
    assert servers.reconnect_server(name="test")["status"] == oauth.SIGN_IN
    assert len(peer.exchanges) == 3


def test_transient_recovery_then_revoked(client, peer, caplog):
    auth = login(peer)
    due(auth)
    peer.failure = 503
    auth.renew_time = time.time()-1
    wait_for(lambda: not daemon.get_tool_server("test__double"))
    assert oauth._load(auth.key) and auth.problem == oauth.RETRY
    with pytest.raises(oauth.AuthError):
        auth.current()
    assert len(peer.exchanges) == 2
    peer.failure = None
    auth.retry_at = auth.renew_time = time.time()-1
    wait_for(lambda: daemon.get_tool_server("test__double"))
    assert invoke(client, "test__double", {"x": 12}) == ("24", True)
    auth = daemon.get_server("test")["auth"]
    due(auth)
    peer.failure = 400
    auth.renew_time = time.time()-1
    wait_for(lambda: not daemon.get_tool_server("test__double"))
    assert not oauth._load(auth.key) and auth.problem == oauth.SIGN_IN
    assert servers.reconnect_server(name="test")["status"] == oauth.SIGN_IN
    assert len(peer.exchanges) == 4 and "private-" not in caplog.text


def test_resource_binding_and_redirects(client, peer):
    add(peer)
    peer.resource = peer.root + "/wrong"
    assert "different resource" in servers.start_oauth(name="test", body={}, request=browser())["error"]
    assert not peer.exchanges and not peer.registrations
    peer.resource = peer.url
    params = authorize(peer)
    peer.redirect = True
    assert b"Connected." not in servers.oauth_callback(request=browser(params)).body
    assert not peer.leaks and not client.fm.execution_map
    peer.redirect = False
    assert servers.reconnect_server(name="test")["status"] == "connected"
    config = client.settings()["servers"]["test"]
    assert not oauth._load(oauth._key("test", dict(config, url=peer.root + "/unrelated")))
    pending = authorize(peer)
    servers.remove_server(name="test")
    add(peer)
    assert servers.oauth_callback(request=browser(pending)).status_code == 400
    assert len(peer.exchanges) == 1


def test_no_refresh_token(client, peer):
    peer.rotate = False
    auth = login(peer)
    assert invoke(client, "test__double", {"x": 4}) == ("8", True)
    due(auth)
    with pytest.raises(oauth.AuthError, match=oauth.SIGN_IN):
        auth.current()
    assert len(peer.exchanges) == 1 and not oauth._load(auth.key)


def test_well_known_discovery_confidential_browser_client(client, peer):
    peer.fallback = True
    peer.method = "client_secret_post"
    auth = login(peer, client_id="app", issuer=peer.root, client_secret="private-secret")
    assert not peer.registrations
    due(auth)
    assert invoke(client, "test__double", {"x": 10}) == ("20", True)
    assert peer.exchanges[-1]["grant_type"] == "refresh_token"
    assert "private-secret" not in client.path.read_text() + credential_files(client)


def test_expired_flow_and_bad_setup(client, peer):
    for url in ["http://remote.example/mcp", "https://user:pw@remote.example", peer.url + "?key=private"]:
        result = servers.add_server(body=dict(name="test", type="http", auth="oauth", url=url))
        assert "error" in result
    add(peer)
    assert "error" in servers.start_oauth(name="test", request=browser(),
                                         body={"issuer": peer.root + "/wrong"})
    params = authorize(peer)
    oauth._pending[params["state"]]["until"] = time.monotonic()-1
    assert servers.oauth_callback(request=browser(params)).status_code == 400
    assert not peer.exchanges and not client.fm.execution_map


def test_tools_changed_announces_registry_changes_without_account_data(client, peer, monkeypatch):
    from core import event_bus, acting
    changes = []

    def capture(event, data, **kwargs):
        if event == event_bus.Events.TOOLSET_CHANGED:
            changes.append((data, kwargs.get("owner")))

    monkeypatch.setattr(event_bus, "publish", capture)
    login(peer)
    assert servers.reconnect_server(name="test")["status"] == "connected"
    assert servers.sign_out(name="test")["status"] == oauth.SIGN_IN
    # Register, remove and rediscover on reconnect, then sign out.
    assert changes == [({"action": "mcp_tools_changed"}, acting.EVERYONE)] * 4


def test_post_only_discovery_honors_challenge_url_and_scope(client, peer):
    peer.post_only = True
    login(peer)
    assert peer.probes == 1 and peer.registrations[0]["scope"] == "read"
    assert invoke(client, "test__double", {"x": 3}) == ("6", True)


def test_grants_isolated_by_data_folder_and_purge(client, peer, monkeypatch, tmp_path):
    import core.api_fastapi
    import core.plugin_loader as pl
    from pathlib import Path
    auth = login(peer)
    daemon.stop()
    first = oauth._load(auth.key)
    monkeypatch.setattr(person, "person_id", lambda: "b" * 32)
    assert not oauth._load(auth.key)
    oauth._save(auth.key, dict(first, access="different"))
    manifest = json.loads(Path(daemon.__file__).with_name("plugin.json").read_text())
    monkeypatch.setitem(pl.plugin_loader._plugins, "mcp_client", dict(manifest=manifest, loaded=False))
    monkeypatch.setattr(pl, "PLUGIN_STATE_DIR", tmp_path)
    monkeypatch.setattr(pl.plugin_loader, "_plugin_state_cache", {})
    monkeypatch.setattr(core.api_fastapi, "get_system", lambda: None)
    pl.plugin_loader.purge_plugin_data("mcp_client")
    assert not oauth._load(auth.key)
    monkeypatch.setattr(person, "person_id", lambda: "a" * 32)
    assert oauth._load(auth.key) == first


def test_reset_clears_grants_pending_login_and_live_tools(client, peer, monkeypatch):
    import core.api_fastapi
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    from pathlib import Path
    auth = login(peer)
    params = authorize(peer)
    manifest = json.loads(Path(daemon.__file__).with_name("plugin.json").read_text())
    info = dict(manifest=manifest, daemon_module=daemon, loaded=True)
    monkeypatch.setattr(pr, 'USER_PLUGIN_SETTINGS_DIR', client.path.parent)
    monkeypatch.setattr(pr, 'get_system', lambda: None)
    monkeypatch.setattr(pl, 'plugin_loader', SimpleNamespace(
        get_plugin_info=lambda name: info, _plugins={"mcp_client": info},
        resync_plugin_schedules=lambda name: None, get_plugin_settings=client.settings))
    assert asyncio.run(pr.reset_plugin_settings("mcp_client", None))["status"] == "success"
    assert not oauth._load(auth.key)
    assert not daemon.get_server("test") and "test__double" not in client.fm.execution_map
    assert params["state"] not in oauth._pending
    assert servers.oauth_callback(request=browser(params)).status_code == 400


def test_oauth_delete_requires_browser_at_dispatch(client, peer, monkeypatch):
    import core.api_fastapi
    import core.auth
    from core.routes import plugins as pr
    import core.plugin_loader as pl
    from fastapi import HTTPException
    from pathlib import Path
    auth = login(peer)
    routes = json.loads(Path(daemon.__file__).with_name("plugin.json").read_text())["capabilities"]["routes"]
    opts = next(r for r in routes if r["method"] == "DELETE")
    loader = SimpleNamespace(get_route_handler=lambda *a: (servers.remove_server, {"name": "test"}, opts),
                             get_plugin_settings=client.settings, get_credentials=lambda: None)
    monkeypatch.setattr(pl, "plugin_loader", loader)
    monkeypatch.setattr(pr, "_check_plugin_bearer", lambda *a: False)
    monkeypatch.setattr(core.auth, "check_endpoint_rate", lambda *a, **kw: None)

    async def login_ok(request):
        return True

    monkeypatch.setattr(pr, "require_login", login_ok)
    request = SimpleNamespace(method="DELETE", headers={"Authorization": "Bearer test-key"}, session={},
                              query_params={}, state=SimpleNamespace(), client=SimpleNamespace(host="127.0.0.1"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(pr.plugin_route_dispatch("mcp_client", "servers/test", request))
    assert exc.value.status_code == 403
    assert oauth._load(auth.key) and daemon.get_tool_server("test__double")


def test_disabled_tools_survive_restart_but_removal_retires_selections(client, peer, monkeypatch, tmp_path):
    import core.plugin_loader as pl
    from core import toolsets
    from test_toolset_once_adds import _mgr

    monkeypatch.setattr(pl, "PLUGIN_STATE_DIR", tmp_path / "state")
    state = pl.PluginState("mcp_client")
    monkeypatch.setattr(client.loader, "get_plugin_state", lambda name: state, raising=False)
    manager = _mgr(tmp_path)
    monkeypatch.setattr(toolsets, "toolset_manager", manager)
    previous = ["keep", "test__double"]
    assert manager.save_toolset("old", previous)
    assert manager.save_toolset("other", ["test__double"])
    auth = login(peer)
    assert daemon.offline_tool_modules() == {}
    settings = client.settings()
    settings["servers"]["test"]["enabled"] = False
    servers._save_servers(settings["servers"])
    daemon.on_settings_saved(settings)
    assert "test__double" not in client.fm.execution_map
    assert oauth._load(auth.key)
    assert "error" in servers.reconnect_server(name="test")
    assert daemon.offline_tool_modules() == {"mcp:test": ["test__double"]}
    daemon.stop()
    state = pl.PluginState("mcp_client")
    daemon.start(client.loader, client.settings())
    assert daemon.offline_tool_modules() == {"mcp:test": ["test__double"]}
    assert manager.get_toolset_functions("old") == previous
    assert servers.remove_server(name="test")["status"] == "removed"
    assert not oauth._load(auth.key)
    assert not daemon.offline_tool_modules()
    assert not pl.PluginState("mcp_client").get("tools:test")
    assert manager.save_toolset("old", previous, expected=previous) is None
    assert manager.get_toolset_functions("old") == ["keep"]
    assert manager.get_toolset_functions("other") == []
    assert json.loads((tmp_path / "toolsets.json").read_text())["old"]["functions"] == ["keep"]
    add(peer)
    assert not daemon.offline_tool_modules()
    assert manager.get_toolset_functions("old") == ["keep"]


@pytest.fixture
def saved_sets(client, monkeypatch, tmp_path):
    import core.plugin_loader as pl
    from core import toolsets
    from core.chat import function_manager
    from test_toolset_once_adds import _mgr

    monkeypatch.setattr(pl, "PLUGIN_STATE_DIR", tmp_path / "state")
    state = pl.PluginState("mcp_client")
    monkeypatch.setattr(client.loader, "get_plugin_state", lambda name: state, raising=False)
    manager = _mgr(tmp_path)
    monkeypatch.setattr(toolsets, "toolset_manager", manager)
    monkeypatch.setattr(function_manager, "toolset_manager", manager)
    return manager


def test_fresh_persona_toolset_uses_only_selected_oauth_account(client, peer, saved_sets):
    from core import brain

    saved_sets._load()  # fresh install with default toolsets
    login(peer)
    login(peer, "second")
    assert saved_sets.save_toolset("mine", ["second__double"])
    persona = {"toolset": "mine"}
    turn = brain.build_brain(client.fm, persona)
    allowed = {tool["function"]["name"] for tool in turn.tools}
    assert turn.toolset == "mine" and allowed == {"second__double"}
    assert client.fm.execute_function("second__double", {"x": 4}, allowed_tools=allowed, with_success=True) == ("8", True)
    assert peer.seen[-1][1] == "Bearer private-access-2"
    assert not client.fm.execute_function("test__double", {"x": 4}, allowed_tools=allowed, with_success=True)[1]
    servers.sign_out(name="second")
    assert brain.build_brain(client.fm, persona).tools is None
    assert saved_sets.get_toolset_functions("mine") == ["second__double"]


def test_removal_retires_previously_discovered_tools_and_respects_new_owner(client, saved_sets):
    with http_peer() as peer:
        body = dict(type="http", name="test", url=peer.url)
        assert servers.add_server(body=body)["status"] == "connected"
        assert saved_sets.save_toolset("mine", ["double", "shared", "keep"])
        # Simulate a release with a different inventory, then a new owner
        # registering one of the names before this connection is removed.
        daemon._unregister_tools("test")
        daemon._register_tools("test", [{"name": "shared"}])
        daemon._unregister_tools("test")
        daemon._register_tools("test", [{"name": "current"}])
        client.fm.register_dynamic_tools("another", [{"function": {"name": "shared"}}], lambda: None)
        daemon.disconnect_and_remove("test")
        assert daemon.offline_tool_modules() == {"mcp:test": ["current"]}
        assert servers.remove_server(name="test")["status"] == "removed"
        assert saved_sets.get_toolset_functions("mine") == ["shared", "keep"]
        assert servers.add_server(body=body)["status"] == "connected"
        assert [t["function"]["name"] for t in client.fm.resolve_tools("mine", mode="assembled")] == ["shared"]


def test_reconnect_during_removal_cannot_leave_live_tools(client, saved_sets, monkeypatch):
    import threading

    with http_peer() as peer, ThreadPoolExecutor(2) as pool:
        assert servers.add_server(body=dict(type="http", name="test", url=peer.url))["status"] == "connected"
        assert saved_sets.save_toolset("mine", ["double"])
        paused, resume = threading.Event(), threading.Event()
        update = servers._update_servers

        def pause_before_commit(change):
            paused.set()
            assert resume.wait(5)
            update(change)

        monkeypatch.setattr(servers, "_update_servers", pause_before_commit)
        removing = pool.submit(servers.remove_server, name="test")
        try:
            assert paused.wait(5)
            reconnecting = pool.submit(servers.reconnect_server, name="test")
            # With serialization the reconnect waits for removal, then reads
            # the new settings. Without it, it can open another transport.
            from concurrent.futures import wait
            wait([reconnecting], timeout=1)
        finally:
            resume.set()
        assert removing.result()["status"] == "removed"
        assert "error" in reconnecting.result()
        assert not daemon.get_server("test") and "double" not in client.fm.execution_map
        assert not saved_sets.get_toolset_functions("mine")


def test_copied_folder_cannot_sign_out_original_or_restore_grant_on_restart(client, peer, tmp_path, monkeypatch):
    from core import paths

    auth = login(peer)
    daemon.stop()
    original = oauth._load(auth.key)
    marker = json.dumps({"v": 1, "id": person.person_id()})
    (tmp_path / "person-id.json").write_text(marker)
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "person-id.json").write_text(marker)
    with monkeypatch.context() as patch:
        patch.setattr(paths, "user", lambda *parts, **kw: copy.joinpath(*parts))
        # Upstream carries kept secrets to a copy once, then isolates them.
        assert oauth._load(auth.key) == original
        oauth.forget("test", client.settings()["servers"]["test"])
        patch.setattr(cm, "credentials", CredentialsManager(client.store, migrate=False))
        assert not oauth._load(auth.key)
    assert oauth._load(auth.key) == original
