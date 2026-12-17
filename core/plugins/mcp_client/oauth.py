"""Interactive grants belong to the signed-in browser. The daemon only renews them.

Use the MCP SDK's discovery, resource, PKCE and token primitives. Its interactive
OAuthClientProvider would start a browser flow on a background 401, and its
in-memory relative expiry does not survive a restart. Here a browser route does
consent, and requests and idle renewal share one persisted absolute deadline.
"""
import asyncio
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import quote_plus

import httpx
from mcp.client.auth.oauth2 import PKCEParameters
from mcp.client.auth import utils
from mcp.shared.auth import OAuthToken
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from mcp.types import LATEST_PROTOCOL_VERSION

from core import net, paths, plugin_settings

PLUGIN = "mcp_client"
CALLBACK = "/api/plugin/mcp_client/oauth/callback"
SIGN_IN = "Sign in required"
RETRY = "Authorization service unavailable. Reconnect to try again."
MODES = ("oauth", "client_credentials")


class AuthError(Exception):
    """Only locally authored, operator-safe messages cross the plugin boundary."""


class Refused(AuthError):
    """A rejected grant cannot be renewed unattended."""


def _url(value, *, relative_to=None, query=False):
    try:
        u = httpx.URL(value)
    except (TypeError, ValueError, httpx.InvalidURL):
        raise AuthError("Invalid OAuth endpoint.") from None
    local = u.host in ("127.0.0.1", "::1", "localhost")
    if (not u.host or u.userinfo or u.fragment or (u.query and not query)
            or u.scheme != "https" and not (local and u.scheme == "http")
            or "\\" in value or any(c.isspace() for c in value)):
        raise AuthError("Use an HTTPS URL without credentials, query or fragment. HTTP is for loopback only.")
    if relative_to:
        base = httpx.URL(relative_to)
        if (u.scheme, u.host, u.port) != (base.scheme, base.host, base.port):
            if u.scheme != "https" or net.inward(str(u)):
                raise AuthError("Discovery cannot redirect this connection to a private network.")
    return str(u)


def _metadata(client, urls, server, kind):
    for url in dict.fromkeys(urls):
        response = client.get(_url(url, relative_to=server))
        if response.status_code in (404, 405):
            continue
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict):
                return data
        raise AuthError(f"{kind} discovery failed (HTTP {response.status_code}).")
    raise AuthError(f"No {kind} metadata found. Check the MCP address and OAuth support.")


def _discover(client, server, issuer, scope):
    # A GET may be an indefinite event stream. Only read the challenge headers.
    with client.stream("GET", server, headers={"Accept": "text/event-stream"}) as response:
        hint = utils.extract_resource_metadata_from_www_auth(response)
        challenge = utils.extract_scope_from_www_auth(response)
    if not hint:
        # Streamable HTTP servers may reject GET (405) and advertise their
        # metadata only on an unauthenticated initialize. Never probe a tool.
        probe = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                            "clientInfo": {"name": "Sapphire MCP Client", "version": "1.0.0"}}}
        with client.stream("POST", server, json=probe,
                           headers={"Accept": "application/json, text/event-stream"}) as response:
            hint = utils.extract_resource_metadata_from_www_auth(response)
            challenge = utils.extract_scope_from_www_auth(response) or challenge
    resource = _metadata(client, utils.build_protected_resource_metadata_discovery_urls(hint, server),
                         server, "protected resource")
    audience = _url(resource.get("resource"), relative_to=server)
    if not check_resource_allowed(resource_url_from_server_url(server), audience):
        raise AuthError("OAuth metadata identifies a different resource.")
    issuers = resource.get("authorization_servers")
    if not isinstance(issuers, list) or not issuers or issuer and issuer not in issuers:
        raise AuthError("The protected resource did not advertise the expected issuer.")
    issuer = issuer or issuers[0]
    _url(issuer, relative_to=server)
    metadata = _metadata(client, utils.build_oauth_authorization_server_metadata_discovery_urls(issuer, server),
                         server, "authorization server")
    if metadata.get("issuer") != issuer:
        raise AuthError("The authorization server issuer did not match discovery.")
    scope = scope or challenge or " ".join(resource.get("scopes_supported") or [])
    return metadata, {"issuer": issuer, "resource": audience, "scope": scope, "server": server,
                      "token_endpoint": _url(metadata.get("token_endpoint"), relative_to=server, query=True)}


def _register(client, meta, grant, callback):
    endpoint = meta.get("registration_endpoint")
    if not endpoint:
        raise AuthError("Automatic registration is unavailable. Enter a pre-registered client ID.")
    data = {"client_name": "Sapphire MCP Client", "redirect_uris": [callback],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none"}
    if grant["scope"]:
        data["scope"] = grant["scope"]
    response = client.post(_url(endpoint, relative_to=grant["server"], query=True), json=data)
    if response.status_code not in (200, 201):
        raise AuthError(f"Client registration failed (HTTP {response.status_code}). Check the callback URL or provide a client ID.")
    reg = response.json()
    if (not reg.get("client_id") or callback not in reg.get("redirect_uris", [callback])
            or reg.get("token_endpoint_auth_method", "none") != "none"):
        raise AuthError("Registration did not return a usable public client.")
    return reg["client_id"]


def _exchange(client, grant, **params):
    data = {"resource": grant["resource"], **params}
    auth = None
    if grant["method"] == "client_secret_basic":
        auth = httpx.BasicAuth(quote_plus(grant["client_id"]), quote_plus(grant["secret"]))
    else:
        data["client_id"] = grant["client_id"]
        if grant["method"] == "client_secret_post":
            data["client_secret"] = grant["secret"]
    if grant["scope"] and params["grant_type"] == "client_credentials":
        data["scope"] = grant["scope"]
    response = client.post(grant["token_endpoint"], data=data, auth=auth)
    if response.status_code in (400, 401, 403):
        raise Refused("Authorization refused. Sign in again or check the client, callback and scopes.")
    if response.status_code != 200:
        raise AuthError(RETRY)
    try:
        token = OAuthToken.model_validate_json(response.content)
    except ValueError:
        raise AuthError("Invalid token response. Check the authorization server.") from None
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token.access_token):
        raise AuthError("Invalid bearer token response.")
    now = time.time()
    lifetime = token.expires_in
    if lifetime is not None and lifetime <= 0:
        raise AuthError("The server returned an already expired token.")
    grant.update(access=token.access_token, refresh=token.refresh_token or grant.get("refresh"),
                 expires=now + lifetime if lifetime else None,
                 renew=now + lifetime - min(60, lifetime * .15) if lifetime else None)
    return grant


def _key(name, config):
    # A delete and re-add, even at the same URL, is a different connection.
    identity = [name, config["url"], config["auth"], config["oauth_id"]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _load(key):
    value = plugin_settings.account_secret(PLUGIN, key, "grant")
    return json.loads(value) if value else None


def _save(key, grant, generation=None):
    # Reset takes this same lock. A refresh that finishes after reset, purge
    # or unload must not recreate the credentials that were just cleared.
    with plugin_settings.lock(PLUGIN):
        if generation is not None and generation != _generation:
            raise AuthError(SIGN_IN)
        path = paths.user("webui", "plugins", "mcp_client.json")
        config = plugin_settings.read_for_write(path, PLUGIN).get("servers", {}).get(grant["name"])
        if not config or not config.get("oauth_id") or _key(grant["name"], config) != key:
            raise AuthError(SIGN_IN)
        if not plugin_settings.keep_account_secret(PLUGIN, key, "grant", json.dumps(grant)):
            raise AuthError("Could not save OAuth credentials. Check the credential store.")


def cancel_pending():
    global _generation
    with plugin_settings.lock(PLUGIN), _pending_lock:
        _generation += 1
        _pending.clear()


# Browser handlers and the daemon run on different threads. Keep refresh,
# rotation, callback and sign-out serialized per connection, including reloads.
_locks = tuple(threading.RLock() for _ in range(64))
_generation = 0
_pending = {}
_pending_lock = threading.Lock()


def _lock(key):
    return _locks[int(key[:2], 16) % len(_locks)]


def _discard(key):
    with _pending_lock:
        for state, flow in list(_pending.items()):
            if flow["key"] == key or flow["until"] <= time.monotonic():
                del _pending[state]


def forget(name, config):
    key = _key(name, config)
    with _lock(key):
        _discard(key)
        if not plugin_settings.drop_account(PLUGIN, key):
            raise AuthError("Could not delete OAuth credentials. Check the credential store.")


def _browser(request):
    csrf = request.session.get("csrf_token")
    if not csrf:
        raise AuthError("Reload Sapphire and sign in again.")
    callback = _url(str(request.base_url).rstrip("/") + CALLBACK)
    return callback, hashlib.sha256(csrf.encode()).digest()


def begin(name, config, body, request):
    generation = _generation
    callback, session = _browser(request)
    server = _url(config["url"])
    key = _key(name, config)
    service = config["auth"] == "client_credentials"
    client_id = body.get("client_id", "").strip()
    secret = body.get("client_secret", "")
    issuer = body.get("issuer", "").strip()
    if service and not secret:
        raise AuthError("Service accounts require a client ID and secret.")
    if secret and not (client_id and issuer):
        raise AuthError("Enter the registered client ID and trusted issuer before using a secret.")
    with _lock(key), httpx.Client(timeout=10, follow_redirects=False) as client:
        _discard(key)
        meta, grant = _discover(client, server, issuer, body.get("scope", "").strip())
        method = "none"
        if secret:
            if httpx.URL(grant["token_endpoint"]).netloc != httpx.URL(issuer).netloc:
                raise AuthError("Client secrets require a token endpoint on the trusted issuer host.")
            methods = meta.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
            method = next((m for m in ("client_secret_basic", "client_secret_post") if m in methods), None)
            if not method:
                raise AuthError("This issuer does not accept client secrets.")
        grant.update(name=name, client_id=client_id, secret=secret, method=method, service=service)
        if service:
            _save(key, _exchange(client, grant, grant_type="client_credentials"), generation)
            return None
        if "S256" not in (meta.get("code_challenge_methods_supported") or []):
            raise AuthError("The issuer must advertise PKCE S256 support.")
        auth_url = _url(meta.get("authorization_endpoint"), relative_to=server, query=True)
        if not client_id:
            grant["client_id"] = _register(client, meta, grant, callback)
        state = secrets.token_urlsafe(32)
        pkce = PKCEParameters.generate()
        params = {"response_type": "code", "client_id": grant["client_id"], "redirect_uri": callback,
                  "state": state, "resource": grant["resource"], "code_challenge": pkce.code_challenge,
                  "code_challenge_method": "S256"}
        if grant["scope"]:
            params["scope"] = grant["scope"]
        with _pending_lock:
            if generation != _generation:
                raise AuthError(SIGN_IN)
            _pending[state] = dict(generation=generation, key=key, name=name, grant=grant, callback=callback, session=session,
                                   require_iss=meta.get("authorization_response_iss_parameter_supported"),
                                   verifier=pkce.code_verifier, until=time.monotonic() + 600)
        return str(httpx.URL(auth_url).copy_merge_params(params))


def complete(request, settings):
    callback, session = _browser(request)
    query = request.query_params
    if any(len(query.getlist(k)) > 1 for k in ("state", "code", "iss", "error")):
        raise AuthError("Duplicate OAuth callback parameters.")
    state = query.get("state", "")
    with _pending_lock:
        flow = _pending.get(state)
        if not flow or flow["session"] != session or callback != flow["callback"]:
            raise AuthError("Invalid sign-in session. Start sign-in again in the same browser.")
    key, name, grant = flow["key"], flow["name"], flow["grant"]
    with _lock(key):
        with _pending_lock:
            if _pending.pop(state, None) is not flow or time.monotonic() >= flow["until"]:
                raise AuthError("This sign-in expired. Start again.")
        if (flow["require_iss"] or "iss" in query) and query.get("iss") != grant["issuer"]:
            raise AuthError("Authorization response came from the wrong issuer.")
        if "error" in query or not query.get("code"):
            raise AuthError("Authorization was declined or cancelled. You can sign in again.")
        config = settings().get("servers", {}).get(name)
        if not config or not config.get("enabled", True) or config.get("auth") not in MODES or _key(name, config) != key:
            raise AuthError("The connection changed during sign-in. Start again.")
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            _save(key, _exchange(client, grant, grant_type="authorization_code", code=query["code"],
                                 redirect_uri=callback, code_verifier=flow["verifier"]), flow["generation"])
    return name, config


class Bearer(httpx.Auth):
    """One connection. All requests, including SSE and session cleanup, use this grant."""

    def __init__(self, name, config):
        self.generation = _generation
        self.key = _key(name, config)
        self.url = _url(config["url"])
        self.renew_time = None
        self.problem = None
        self.retry_at = 0

    def current(self, rejected=None):
        with _lock(self.key):
            grant = None
            try:
                grant = _load(self.key)
                if not grant or grant["server"] != self.url:
                    raise AuthError(SIGN_IN)
                now = time.time()
                if now < self.retry_at:
                    raise AuthError(RETRY)
                renewable = grant["service"] or grant.get("refresh")
                deadline = grant["renew"] if renewable else grant["expires"]
                if (deadline and now >= deadline) or grant["access"] == rejected:
                    if not renewable:
                        raise AuthError(SIGN_IN)
                    params = (dict(grant_type="client_credentials") if grant["service"]
                              else dict(grant_type="refresh_token", refresh_token=grant["refresh"]))
                    with httpx.Client(timeout=10, follow_redirects=False) as client:
                        _exchange(client, grant, **params)
                    _save(self.key, grant, self.generation)
                    deadline = grant["renew"]
                self.renew_time = deadline
                self.problem = None
                return grant["access"]
            except Exception as exc:
                message = str(exc) if isinstance(exc, AuthError) else RETRY
                self.problem = message
                if message == RETRY:
                    if time.time() >= self.retry_at:
                        self.retry_at = time.time() + 30
                    self.renew_time = self.retry_at
                else:
                    self.renew_time = None
                    if self.generation == _generation and (isinstance(exc, Refused) or (message == SIGN_IN and grant)):
                        plugin_settings.drop_account(PLUGIN, self.key)
                        self.problem = SIGN_IN
                raise AuthError(self.problem) from None

    async def async_auth_flow(self, request):
        if request.url != httpx.URL(self.url):
            raise AuthError("Refusing to send credentials to another resource.")
        token = await asyncio.to_thread(self.current)
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            # httpx drains the first response before resending the request.
            token = await asyncio.to_thread(self.current, token)
            request.headers["Authorization"] = f"Bearer {token}"
            response = yield request
            if response.status_code == 401:
                await asyncio.to_thread(self._reject, token)

    def _reject(self, token):
        with _lock(self.key):
            grant = _load(self.key)
            if grant and grant["access"] == token:
                plugin_settings.drop_account(PLUGIN, self.key)
                self.problem = SIGN_IN
                self.renew_time = None

    async def _no_redirect(self, response):
        # The SDK can independently follow same-origin redirects to another path.
        if response.is_redirect:
            await response.aclose()
            raise AuthError("Use the final MCP URL. OAuth redirects are disabled.")

    def client(self):
        return httpx.AsyncClient(auth=self, follow_redirects=False, timeout=httpx.Timeout(30, read=300),
                                 event_hooks={"response": [self._no_redirect]})
