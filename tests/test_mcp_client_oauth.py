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
from plugins.mcp_client import daemon, oauth
from plugins.mcp_client.routes import servers
from test_mcp_client_transports import client, http_peer, invoke, MCPHandler, wait_for


class Issuer(MCPHandler):
    def do_GET(self):
        p = self.server
        if self.path == "/mcp":
            if p.fallback:
                return self.reply(405)
            return self.reply(401, **{"WWW-Authenticate": f'Bearer resource_metadata="{p.root}/metadata", scope="read"'})
        if self.path in ("/metadata", "/.well-known/oauth-protected-resource/mcp"):
            return self.reply(200, dict(resource=p.resource, authorization_servers=[p.root], scopes_supported=["read"]))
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
    p.lifetime = 3600
    p.registrations, p.exchanges, p.valid, p.leaks = [], [], set(), []
    p.method, p.resource, p.rotate = "none", p.url, True
    p.failure, p.redirect, p.reject, p.fallback = None, False, False, False


@pytest.fixture
def peer(client, monkeypatch, tmp_path):
    client.store = tmp_path / "oauth-credentials.json"
    monkeypatch.setattr(oauth, "credentials", CredentialsManager(client.store, migrate=False))
    with http_peer(Issuer) as p:
        setup_peer(p)
        yield p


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
                              + client.store.read_text() + caplog.text)
    assert servers.remove_server(name="other")["status"] == "removed"
    assert not oauth._load(other.key)


def test_restart_concurrency_rotation_and_idle(client, peer, monkeypatch):
    auth = login(peer)
    daemon.stop()
    due(auth)
    monkeypatch.setattr(oauth, "credentials", CredentialsManager(client.store, migrate=False))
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
    assert "private-" not in client.path.read_text() + client.store.read_text()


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
    assert "private-secret" not in client.path.read_text() + client.store.read_text()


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
