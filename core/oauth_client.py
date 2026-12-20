"""Outbound OAuth 2.0 for core and plugins. All network calls are synchronous.

Construct Client from trusted server-side configuration, using an immutable
account id (new on delete/re-add). Resolve the acting person on EVERY call.
A worker must enter acting.as_(owner, ...) before using a person's grant.

An authenticated, CSRF-protected route redirects to client.begin(request,
redirect_uri). The registered GET route uses pending_account(consumer, request)
to look up the still-enabled configuration and calls client.complete(request).
Provider endpoints require HTTPS. Register a fixed callback without a query.
For web or remote access, use the same HTTPS origin as the initiating Sapphire
session so the browser returns its cookie. Reserve HTTP for native loopback
redirects on the browser's machine (prefer 127.0.0.1 or [::1] to localhost).
Use distinct callbacks for multiple issuers unless they supply the checked iss
parameter. The browser never needs the client secret or tokens. Device sign-in
and client credentials need no callback. Only the consumer knows where a bearer
may be sent.

Use access_token() per request, or pass the rejected token once after a 401.
For idle renewal call access_token() when status().get('renew_at') is due. Disconnect before
replacing configuration. Consent state and refresh locks are process-local.
Run one worker per credential store. Saved grants survive a restart.
"""
import hashlib
import json
import re
import threading
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, quote_plus, urlsplit

from oauthlib.common import add_params_to_uri, generate_token
from oauthlib.oauth2 import BackendApplicationClient, DeviceClient, WebApplicationClient
from pydantic import AnyHttpUrl, TypeAdapter
from requests import RequestException

from core import acting, credentials_manager, net, paths, person


class OAuthError(Exception):
    """Safe to show to the operator. Never include remote bodies or secrets."""


class SignInRequired(OAuthError):
    """No usable grant. Background callers must never start consent."""


class Unavailable(OAuthError):
    """Temporary failure. Retain the grant for a later retry."""


_HTTP_URL = TypeAdapter(AnyHttpUrl)


def _url(url, *, query=False, allow_loopback_http=False):
    """Check syntax strictly, then apply OAuth policy to the original spelling."""
    if not isinstance(url, str) or any(c.isspace() for c in url):
        raise OAuthError("Expected an OAuth URL without whitespace.")
    try:
        _HTTP_URL.validate_python(url, strict=True)
        # Normalizing first would hide empty userinfo and expand 127.1 to 127.0.0.1.
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise OAuthError("Invalid OAuth URL.") from None

    if parts.scheme != 'https' and not (allow_loopback_http and parts.scheme == 'http'
                                       and parts.hostname in ('127.0.0.1', '::1', 'localhost')):
        raise OAuthError("OAuth requires HTTPS for this URL.")
    if parts.username is not None or port == 0:
        raise OAuthError("OAuth URLs cannot contain credentials or port zero.")
    if '#' in url or (not query and '?' in url):
        raise OAuthError("Unexpected query or fragment in OAuth URL.")
    return parts


def _origin(parts):
    """Compare origins without changing the registered issuer or redirect URI."""
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def _request(method, url, *, auth=None, **kwargs):
    # Explicit no-op auth excludes implicit .netrc credentials on the WAN lane.
    try:
        return net.request(method, url, timeout=10, allow_redirects=False,
                           auth=auth or (lambda request: request), **kwargs)
    except RequestException:
        raise Unavailable("Authorization service unavailable.") from None


def _body(response):
    if response.status_code == 429 or response.status_code >= 500:
        raise Unavailable("Authorization service unavailable.")
    try:
        data = response.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise OAuthError("Invalid authorization service response.")


def _required(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise OAuthError(f"Missing or invalid {field} in OAuth response.")
    return value


def _seconds(value):
    if not re.fullmatch(r'[0-9]{1,12}', str(value)) or int(value) <= 0:
        raise OAuthError("Invalid OAuth lifetime or polling interval.")
    return int(value)


# RFC 6749 §3.3. Scope names exclude spaces, double quotes and backslashes.
_SCOPE_TOKEN = re.compile(r'[\x21\x23-\x5B\x5D-\x7E]+')


def _validate_scope(scope):
    if not all(_SCOPE_TOKEN.fullmatch(name) for name in scope.split(' ')):
        raise OAuthError("Invalid OAuth scope.")


@dataclass(frozen=True)
class Provider:
    """Pin endpoints in trusted configuration, or discover from a trusted issuer."""
    issuer: str
    token_endpoint: str
    authorization_endpoint: str = ''
    registration_endpoint: str = ''
    device_authorization_endpoint: str = ''
    revocation_endpoint: str = ''
    secret_method: str = 'client_secret_basic'
    require_iss: bool = False
    supports_s256: bool = True

    def __post_init__(self):
        _url(self.issuer)
        _url(self.token_endpoint, query=True)
        for endpoint in (self.authorization_endpoint, self.registration_endpoint,
                         self.device_authorization_endpoint, self.revocation_endpoint):
            if endpoint:
                _url(endpoint, query=True)
        if self.secret_method not in ('client_secret_basic', 'client_secret_post', ''):
            raise OAuthError("Unsupported OAuth client authentication method.")


def discover(issuer):
    """RFC 8414, then OpenID metadata. The caller establishes issuer trust.
    Pin cross-origin token/registration endpoints explicitly with Provider.
    """
    base = _url(issuer)
    origin = f'{base.scheme}://{base.netloc}'
    path = base.path.rstrip('/')
    for url in (origin + '/.well-known/oauth-authorization-server' + path,
                origin + path + '/.well-known/openid-configuration'):
        response = _request('GET', url)
        if response.status_code in (404, 405):
            continue
        data = _body(response)
        if response.status_code != 200 or data.get('issuer') != issuer:
            raise OAuthError("OAuth discovery failed or returned a different issuer.")
        endpoints = {}
        for name in ('token_endpoint', 'authorization_endpoint', 'registration_endpoint',
                     'device_authorization_endpoint', 'revocation_endpoint'):
            if name in data:
                value = _required(data, name)
                target = _url(value, query=True)
                if _origin(target) != _origin(base):
                    raise OAuthError("Configure cross-origin OAuth endpoints explicitly.")
                endpoints[name] = value
        _required(data, 'token_endpoint')
        methods = data.get('token_endpoint_auth_methods_supported', ['client_secret_basic'])
        pkce = data.get('code_challenge_methods_supported', ['S256'])
        if not isinstance(methods, list) or not isinstance(pkce, list):
            raise OAuthError("Invalid authorization server metadata.")
        method = next((m for m in ('client_secret_basic', 'client_secret_post') if m in methods), '')
        return Provider(issuer, **endpoints, secret_method=method, supports_s256='S256' in pkce,
                        require_iss=data.get('authorization_response_iss_parameter_supported') is True)
    raise OAuthError("Authorization server metadata unavailable.")


# Serialize rotation, consent and disconnect for the same grant across Client
# instances. A bounded lock pool avoids retaining a lock per deleted account.
_locks = tuple(threading.Lock() for _ in range(64))
_pending = {}
_pending_lock = threading.Lock()


def _owner():
    who = acting.person()
    if who is None or who is acting.EVERYONE:
        raise OAuthError("OAuth requires an acting person.")
    try:
        store = credentials_manager.of(who)
    except ValueError:
        raise OAuthError("Unknown OAuth owner.") from None
    home = store.kept_home(person.person_id(), paths.user())
    if not home or store.kept_error:
        raise OAuthError("OAuth credential store unavailable.")
    return store, (who, home)


def _session(request):
    csrf = request.session.get('csrf_token')
    if not csrf or not acting.who() or acting.who().door != 'browser':
        raise OAuthError("Sign in from the same browser.")
    return hashlib.sha256(csrf.encode()).digest()


def _callback(request):
    q = request.query_params
    if any(len(q.getlist(k)) > 1 for k in ('state', 'code', 'iss', 'error')):
        raise OAuthError("Duplicate OAuth callback parameters.")
    # Browsers omit default ports. Match the origin and the exact path, then
    # send the original registered string (never the incoming URL) to the issuer.
    parts = _url(str(request.url.replace(path='', query='')), allow_loopback_http=True)
    path = request.scope.get('raw_path') or request.url.path.encode()
    return q.get('state'), _session(request), _origin(parts), path


def pending_account(consumer, request):
    """Find the account for a shared callback route. Never accept it from the query."""
    _, owner = _owner()
    binding = _callback(request)
    with _pending_lock:
        for (who, name, account), flow in _pending.items():
            if (who == owner and name == consumer and flow.get('callback') == binding
                    and flow['until'] > time.monotonic()):
                return account
    raise OAuthError("Invalid or expired sign-in.")


@dataclass(frozen=True)
class Client:
    consumer: str
    account: str
    provider: Provider
    client_id: str = ''   # empty for dynamic registration
    scope: str = ''
    resource: str = ''    # RFC 8707

    def __post_init__(self):
        if not all(isinstance(s, str) and 0 < len(s) <= 200 for s in (self.consumer, self.account)):
            raise OAuthError("A consumer and stable account id are required.")
        if not isinstance(self.client_id, str) or not isinstance(self.scope, str):
            raise OAuthError("Client id and scope must be strings.")
        if self.scope:
            _validate_scope(self.scope)
        if self.resource:
            # A resource indicator identifies the audience. This client never fetches it.
            _url(self.resource, query=True, allow_loopback_http=True)

    def _slot(self):
        store, owner = _owner()
        key = (owner, self.consumer, self.account)
        return _Slot(store, key, self)

    def _register(self, redirect_uri):
        url = self.provider.registration_endpoint
        if not url:
            raise OAuthError("Provide a registered client ID.")
        payload = dict(client_name='Sapphire ' + self.consumer, redirect_uris=[redirect_uri],
                       grant_types=['authorization_code', 'refresh_token'], response_types=['code'],
                       token_endpoint_auth_method='none')
        if self.scope:
            payload['scope'] = self.scope
        response = _request('POST', url, json=payload)
        data = _body(response)
        if (response.status_code not in (200, 201) or data.get('token_endpoint_auth_method') != 'none'
                or data.get('redirect_uris') != [redirect_uri]):
            raise OAuthError("Public client registration failed.")
        return _required(data, 'client_id')

    def _params(self):
        return {k: v for k, v in [('scope', self.scope), ('resource', self.resource)] if v}

    def begin(self, request, redirect_uri, *, secret='', extra=None):
        """Start browser consent. Extra authorization parameters can request e.g. offline access."""
        session = _session(request)
        target = _url(redirect_uri, allow_loopback_http=True)
        endpoint = self.provider.authorization_endpoint
        if not endpoint or not self.provider.supports_s256:
            raise OAuthError("Browser sign-in requires an authorization endpoint and S256 PKCE.")
        if secret and not (self.client_id and self.provider.secret_method):
            raise OAuthError("A client secret requires a registered confidential client.")
        extras = parse_qsl(urlsplit(endpoint).query, keep_blank_values=True) + list((extra or {}).items())
        reserved = {'client_id', 'client_secret', 'scope', 'resource', 'request', 'request_uri',
                    'response_type', 'response_mode', 'redirect_uri', 'state', 'code_verifier',
                    'code_challenge', 'code_challenge_method'}
        for name, value in extras:
            if not isinstance(name, str) or name in reserved or not isinstance(value, str):
                raise OAuthError("Invalid or conflicting authorization parameter.")
            reserved.add(name)
        slot = self._slot()
        with slot.lock:
            cid = self.client_id or self._register(redirect_uri)
            client = WebApplicationClient(cid)
            verifier = client.create_code_verifier(64)
            state = generate_token(43)
            params = dict(redirect_uri=redirect_uri, state=state, code_challenge_method='S256',
                          code_challenge=client.create_code_challenge(verifier, 'S256'), **self._params())
            base = add_params_to_uri(endpoint.split('?', 1)[0], extras)
            url = client.prepare_request_uri(base, **params)
            callback = (state, session, _origin(target), (target.path or '/').encode())
            slot.remember(600, callback=callback, redirect_uri=redirect_uri, verifier=verifier,
                          client_id=cid, secret=secret)
            # URL builders can strip a literal trailing semicolon from a path.
            return endpoint.split('?', 1)[0] + '?' + urlsplit(url).query

    def complete(self, request):
        """Consume a browser callback exactly once. No tokens in the return value."""
        binding = _callback(request)
        slot = self._slot()
        with slot.lock:
            flow = slot.pending('callback', binding)
            slot.cancel()
            query = request.query_params
            if (self.provider.require_iss or 'iss' in query) and query.get('iss') != self.provider.issuer:
                raise OAuthError("Unexpected OAuth issuer.")
            if 'error' in query or not query.get('code'):
                raise OAuthError("Authorization declined.")
            grant = dict(client_id=flow['client_id'], secret=flow['secret'])
            self._exchange(slot, grant, code=query['code'],
                           redirect_uri=flow['redirect_uri'], code_verifier=flow['verifier'])

    def _post(self, endpoint, grant, data):
        auth = None
        cid, secret = grant['client_id'], grant['secret']
        if not cid or (secret and not self.provider.secret_method):
            raise OAuthError("Unsupported OAuth client credentials.")
        if secret and self.provider.secret_method == 'client_secret_basic':
            auth = (quote_plus(cid), quote_plus(secret))
        else:
            data['client_id'] = cid
            if secret:
                data['client_secret'] = secret
        return _request('POST', endpoint, auth=auth, data=data)

    def authorize_service(self, secret):
        """Obtain a client credentials grant for the acting person."""
        if not secret:
            raise OAuthError("Service accounts require a client secret.")
        slot = self._slot()
        with slot.lock:
            self._exchange(slot, dict(client_id=self.client_id, secret=secret, service=True),
                           **self._params())
            slot.cancel()

    def begin_device(self, request, *, secret=''):
        """RFC 8628. Only the server holds the device code. Poll from the initiating session."""
        session = _session(request)
        endpoint = self.provider.device_authorization_endpoint
        if not endpoint:
            raise OAuthError("Device authorization is unavailable.")
        slot = self._slot()
        grant = dict(client_id=self.client_id, secret=secret)
        with slot.lock:
            response = self._post(endpoint, grant, self._params())
            data = _body(response)
            if response.status_code != 200:
                raise OAuthError("Device authorization failed.")
            url = _required(data, 'verification_uri')
            _url(url, query=True)
            user_code = _required(data, 'user_code')
            interval = _seconds(data.get('interval', 5))
            lifetime = _seconds(data.get('expires_in'))
            slot.remember(lifetime, device=session, grant=grant, code=_required(data, 'device_code'),
                          interval=interval, next_poll=time.monotonic() + interval)
            return dict(verification_uri=url, user_code=user_code, expires_in=lifetime, interval=interval)

    def poll_device(self, request):
        """Return seconds until the next poll, or zero when connected. Never sleep here."""
        session = _session(request)
        slot = self._slot()
        with slot.lock:
            flow = slot.pending('device', session)
            wait = flow['next_poll'] - time.monotonic()
            if wait > 0:
                return wait
            try:
                result = self._exchange(slot, flow['grant'], device_code=flow['code'])
            except Unavailable:
                flow['interval'] *= 2
                flow['next_poll'] = time.monotonic() + flow['interval']
                raise
            except OAuthError:
                slot.cancel()
                raise
            if result is None:
                slot.cancel()
                return 0
            if result == 'slow_down':
                flow['interval'] += 5
            flow['next_poll'] = time.monotonic() + flow['interval']
            return flow['interval']

    def _exchange(self, slot, grant, **params):
        # Keep OAuthLib's mutable protocol state local to this exchange. Client
        # authentication and the network request belong to Sapphire's _post.
        if self.resource:
            params['resource'] = self.resource
        refreshing = 'refresh_token' in params
        client_type = DeviceClient if 'device_code' in params else WebApplicationClient
        if grant.get('service'):
            client_type = BackendApplicationClient
        client = client_type(grant['client_id'])
        if refreshing:
            body = client.prepare_refresh_body(**params)
        else:
            body = client.prepare_request_body(include_client_id=False, **params)
        response = self._post(self.provider.token_endpoint, grant, dict(parse_qsl(body, keep_blank_values=True)))
        data = _body(response)
        if response.status_code != 200 or 'error' in data:
            error = data.get('error')
            if response.status_code == 400 and 'device_code' in params and error in ('authorization_pending', 'slow_down'):
                return error
            if error in ('temporarily_unavailable', 'server_error'):
                raise Unavailable("Authorization service unavailable.")
            if response.status_code == 400 and error == 'invalid_grant' and refreshing:
                slot.delete()
                raise SignInRequired("Refresh grant refused. Sign in again.")
            raise OAuthError("OAuth token request refused.")
        access = _required(data, 'access_token')
        if _required(data, 'token_type').lower() != 'bearer' or not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', access):
            raise OAuthError("Invalid bearer token.")
        # RFC 6749 §§5.1 and 6. A refresh requests the original grant, even
        # if an intervening access token carried narrower permissions.
        scope = grant.get('original_scope') if refreshing else self.scope or None
        if 'scope' in data:
            scope = _required(data, 'scope')
            _validate_scope(scope)
        if not refreshing:
            grant['original_scope'] = scope
        grant['granted_scope'] = scope
        if 'refresh_token' in data and not grant.get('service'):
            grant['refresh'] = _required(data, 'refresh_token')
        expires = renew = None
        if 'expires_in' in data:
            lifetime = _seconds(data['expires_in'])
            expires = time.time() + lifetime
            if grant.get('service') or grant.get('refresh'):
                renew = expires - min(60, lifetime * .15)
        grant.update(access=access, expires=expires, renew=renew)
        slot.save(grant)

    def status(self):
        """No network requests or secrets. Times are Unix seconds.
        Compare scope strings as sets of space-separated, case-sensitive names.
        A granted_scope of None means the provider did not specify its defaults.
        """
        slot = self._slot()
        with slot.lock:
            grant = slot.load()
            if not grant:
                return {'connected': False}
            expired = grant['expires'] is not None and time.time() >= grant['expires']
            return dict(connected=not expired or bool(grant['renew']), expires_at=grant['expires'],
                        renew_at=grant['renew'], service=bool(grant.get('service')),
                        requested_scope=self.scope, granted_scope=grant.get('granted_scope'))

    def access_token(self, *, rejected=None):
        """Renew when due or after a 401, coalescing concurrent failures for the old token."""
        return self._token(rejected=rejected)

    def refresh(self):
        """Force one renewal, leaving a valid non-renewable token alone."""
        return self._token(force=True)

    def _token(self, *, rejected=None, force=False):
        slot = self._slot()
        with slot.lock:
            grant = slot.load()
            if not grant:
                raise SignInRequired("Sign in required.")
            deadline = grant['renew'] or grant['expires']
            if force or grant['access'] == rejected or (deadline is not None and time.time() >= deadline):
                if grant.get('service'):
                    self._exchange(slot, grant, **self._params())
                elif grant.get('refresh'):
                    self._exchange(slot, grant, refresh_token=grant['refresh'])
                elif force:
                    raise OAuthError('This grant cannot be renewed.')
                else:
                    slot.delete()
                    raise SignInRequired("Sign in required.")
            return grant['access']

    def disconnect(self, *, revoke=False):
        """Cancel consent and remove local secrets even if remote revocation fails."""
        slot = self._slot()
        with slot.lock:
            slot.cancel()
            # Local removal uses the immutable account id. Sending a token
            # off-machine also requires the original provider configuration.
            try:
                grant = slot.load(for_revocation=True) if revoke else None
            finally:
                slot.delete()
            if not grant:
                return
            url = self.provider.revocation_endpoint
            if not url:
                raise OAuthError("Disconnected locally. Revocation is unavailable.")
            response = self._post(url, grant, {'token': grant.get('refresh') or grant['access']})
            if response.status_code != 200:
                raise OAuthError("Disconnected locally. Remote revocation failed.")


class _Slot:
    """One operation on one person's grant. No retained reference from Client."""
    def __init__(self, store, key, client):
        self.store = store
        self.key = key
        self.lock = _locks[hash(key) % len(_locks)]
        (_, home), consumer, account = key
        self.path = (home, 'oauth', consumer, account)
        self.binding = [asdict(client.provider), client.client_id, client.scope, client.resource]

    def load(self, *, for_revocation=False):
        try:
            value = self.store.get_kept(self.path)
            if value is None:
                return None
            grant = json.loads(value)
            if grant['binding'] == self.binding:
                return grant
            if for_revocation:
                raise OAuthError("Disconnected locally. Configuration changed, skipping remote revocation.")
        except (credentials_manager.DecryptionError, ValueError, TypeError, KeyError):
            raise OAuthError("Cannot read the saved OAuth grant.") from None
        return None

    def save(self, grant):
        value = json.dumps(dict(grant, binding=self.binding))
        try:
            if self.store.keep({self.path: value}) and self.store.kept_on_disk(self.path) == value:
                return
        except (credentials_manager.DecryptionError, OSError, ValueError):
            pass
        raise OAuthError("Cannot save OAuth credentials.")

    def delete(self):
        if not self.store.forget_kept(self.path):
            raise OAuthError("Cannot remove OAuth credentials.")

    def remember(self, lifetime, **flow):
        with _pending_lock:
            now = time.monotonic()
            for key in [k for k, f in _pending.items() if f['until'] <= now]:
                del _pending[key]
            _pending[self.key] = dict(flow, binding=self.binding, until=now + lifetime)

    def pending(self, kind, binding):
        with _pending_lock:
            flow = _pending.get(self.key)
            if flow and time.monotonic() >= flow['until']:
                del _pending[self.key]
                flow = None
            if not flow or flow['binding'] != self.binding or flow.get(kind) != binding:
                raise OAuthError("Invalid or expired sign-in.")
            return flow

    def cancel(self):
        with _pending_lock:
            _pending.pop(self.key, None)
