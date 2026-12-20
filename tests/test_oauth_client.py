"""Outbound OAuth with simulated providers and the real per-person credential files."""
import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from requests import Response, Timeout
from starlette.requests import Request

from core import acting, credentials_manager as cm, oauth_client as oauth

ISSUER = 'https://auth.example.org/team'
CALLBACK = 'https://app.example.org/callback'
PROVIDER = oauth.Provider(ISSUER, ISSUER + '/token', ISSUER + '/auth',
                          ISSUER + '/register', ISSUER + '/device', ISSUER + '/revoke')
CLIENT = oauth.Client('mcp_client', 'work', PROVIDER, 'test-id',
                      scope='list read', resource='https://tools.example.org/mcp')


def browser(query='', session='browser-a', path='/callback', host='app.example.org', scheme='https'):
    return Request(dict(type='http', scheme=scheme, path=path, headers=[(b'host', host.encode())],
                        query_string=query.encode(), session={'csrf_token': session}))


@pytest.fixture(autouse=True)
def install(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cm, 'CREDENTIALS_FILE', tmp_path / 'credentials.json')
    monkeypatch.setattr(cm, 'SCRAMBLE_SALT_FILE', tmp_path / 'salt')
    monkeypatch.setattr(cm, 'credentials', cm.CredentialsManager())
    monkeypatch.setattr(cm, '_others', {})
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    monkeypatch.setattr(oauth.person, 'person_id', lambda: 'f' * 32)
    monkeypatch.setattr(oauth, '_pending', {})
    now = SimpleNamespace(seconds=1000)
    monkeypatch.setattr(oauth, 'time', SimpleNamespace(time=lambda: now.seconds, monotonic=lambda: now.seconds))
    with acting.as_(acting.ONE, 'browser'):
        yield now


@pytest.fixture(autouse=True)
def peer(monkeypatch):
    calls, replies = [], []

    def receive(method, url, **kwargs):
        assert kwargs['allow_redirects'] is False and kwargs['timeout'] > 0
        calls.append(SimpleNamespace(method=method, url=url, **kwargs))
        status, body = replies.pop(0)
        if isinstance(body, Exception):
            raise body
        response = Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        return response

    def reply(status=200, **data):
        replies.append((status, data))

    def token(value='access-example', **data):
        reply(access_token=value, token_type='Bearer', **data)

    monkeypatch.setattr(oauth.net, 'request', receive)
    yield SimpleNamespace(calls=calls, reply=reply, token=token, replies=replies)
    assert not replies


def begin(client=CLIENT, **kw):
    url = client.begin(browser(), CALLBACK, **kw)
    params = dict(parse_qsl(urlsplit(url).query))
    return params, urlencode(dict(state=params['state'], code='sample-code', iss=ISSUER))


def connect(peer, client=CLIENT, **data):
    _, query = begin(client)
    peer.token(**data)
    assert client.complete(browser(query)) is None


def test_shared_callback_pkce_dynamic_registration_and_offline_options(peer):
    client = replace(CLIENT, client_id='')
    peer.reply(201, client_id='issued-id', token_endpoint_auth_method='none', redirect_uris=[CALLBACK])
    params, query = begin(client, extra={'access_type': 'offline', 'prompt': 'consent'})
    assert peer.calls[0].json['redirect_uris'] == [CALLBACK]
    assert params['client_id'] == 'issued-id' and params['prompt'] == 'consent'
    assert params['resource'] == CLIENT.resource and params['code_challenge_method'] == 'S256'
    assert oauth.pending_account(client.consumer, browser(query)) == 'work'
    peer.token(refresh_token='refresh-example', expires_in=600)
    client.complete(browser(query))
    form = peer.calls[-1].data
    assert form['client_id'] == 'issued-id' and form['redirect_uri'] == CALLBACK
    digest = hashlib.sha256(form['code_verifier'].encode()).digest()
    assert base64.urlsafe_b64encode(digest).decode().rstrip('=') == params['code_challenge']
    assert client.status() == dict(connected=True, expires_at=1600, renew_at=1540, service=False,
                                   requested_scope=CLIENT.scope, granted_scope=CLIENT.scope)
    with pytest.raises(oauth.OAuthError):
        client.complete(browser(query))
    with pytest.raises(oauth.OAuthError):
        oauth.pending_account(client.consumer, browser(query))


@pytest.mark.parametrize('metadata', [
    {},
    {'redirect_uris': [CALLBACK]},
    {'token_endpoint_auth_method': 'none'},
    {'token_endpoint_auth_method': 'client_secret_basic', 'redirect_uris': [CALLBACK]},
    {'token_endpoint_auth_method': 'none', 'redirect_uris': [CALLBACK + '/']},
    {'token_endpoint_auth_method': 'none', 'redirect_uris': [CALLBACK, CALLBACK + '/other']},
])
def test_registration_requires_confirmed_public_client_and_exact_callback(peer, metadata):
    peer.reply(201, client_id='issued-id', **metadata)
    with pytest.raises(oauth.OAuthError, match='registration'):
        begin(replace(CLIENT, client_id=''))
    assert not oauth._pending


def test_owner_session_consumer_and_connection_checks_do_not_consume_anothers_state(peer, two_people):
    with two_people.alice('browser'):
        _, query = begin()
    with two_people.bob('browser'):
        with pytest.raises(oauth.OAuthError):
            oauth.pending_account(CLIENT.consumer, browser(query))
        with pytest.raises(oauth.OAuthError):
            CLIENT.complete(browser(query))
        CLIENT.disconnect()
    with two_people.alice('browser'):
        for req in (browser(query, 'other'), browser(query, path='/other'), browser(query + '&state=duplicate'),
                    browser(query + '&iss=other'), browser(query + '&code=duplicate')):
            with pytest.raises(oauth.OAuthError):
                CLIENT.complete(req)
        for client in (replace(CLIENT, consumer='calendar'), replace(CLIENT, account='other'),
                       replace(CLIENT, resource='https://elsewhere.example.org')):
            with pytest.raises(oauth.OAuthError):
                client.complete(browser(query))
        peer.token()
        CLIENT.complete(browser(query))
        assert CLIENT.access_token() == 'access-example'


@pytest.mark.parametrize('case', ['expire', 'disconnect', 'replace', 'deny', 'issuer', 'missing_iss'])
def test_expired_cancelled_or_wrong_callback_never_exchanges(case, install, peer):
    client = replace(CLIENT, provider=replace(PROVIDER, require_iss=True))
    params, query = begin(client)
    if case == 'expire':
        install.seconds += 600
    elif case == 'disconnect':
        client.disconnect()
    elif case == 'replace':
        begin(client)
    elif case == 'deny':
        query += '&error=access_denied'
    elif case == 'issuer':
        query += 'wrong'
    else:
        query = urlencode(dict(state=params['state'], code='sample'))
    with pytest.raises(oauth.OAuthError):
        client.complete(browser(query))
    assert not peer.calls


def test_persistence_rotation_and_isolation_across_people_and_consumers(peer, two_people, tmp_path):
    llm = replace(CLIENT, consumer='llm', resource='', scope='inference')
    with two_people.alice('browser'):
        connect(peer, refresh_token='refresh-example', expires_in=300)
        peer.token('llm-example')
        llm.authorize_service('secret-example')
        assert 'resource' not in peer.calls[-1].data
    with two_people.bob('browser'):
        assert not CLIENT.status()['connected']
        connect(peer, value='bob-example')
        with pytest.raises(oauth.SignInRequired):
            llm.access_token()
    cm._others.clear()   # reopen the files, with no cached manager
    with two_people.alice('task'):
        assert CLIENT.access_token() == 'access-example'
        assert llm.access_token() == 'llm-example'
        assert not replace(CLIENT, account='personal').status()['connected']
        assert not replace(CLIENT, scope='write').status()['connected']
        CLIENT.disconnect()
    with two_people.bob('task'):
        assert CLIENT.access_token() == 'bob-example'
    assert len(list(tmp_path.glob('*.kept.json'))) == 2
    for file in tmp_path.glob('*.json'):
        assert '-example' not in file.read_text()


@pytest.mark.parametrize('who', [None, acting.EVERYONE, 'unknown'])
def test_no_fallback_to_first_person(peer, who):
    connect(peer)
    with acting.as_(who, 'task'):
        with pytest.raises(oauth.OAuthError):
            CLIENT.access_token()
        with pytest.raises(oauth.OAuthError):
            CLIENT.disconnect()
    assert CLIENT.access_token() == 'access-example'


def test_no_consent_from_a_token_or_background_worker():
    with acting.as_(acting.ONE, 'token'):
        with pytest.raises(oauth.OAuthError):
            begin()
        with pytest.raises(oauth.OAuthError):
            CLIENT.begin_device(browser())


def test_different_data_folder_and_unreadable_id(peer, monkeypatch):
    connect(peer)
    monkeypatch.setattr(oauth.person, 'person_id', lambda: 'e' * 32)
    assert not CLIENT.status()['connected']
    monkeypatch.setattr(oauth.person, 'person_id', lambda: None)
    with pytest.raises(oauth.OAuthError):
        CLIENT.status()


def test_reduced_scope_survives_reopen_and_omitted_refresh_scope(peer):
    connect(peer, scope='read', refresh_token='refresh-example')
    client = replace(CLIENT)
    assert client.status()['requested_scope'] == 'list read'
    assert client.status()['granted_scope'] == 'read'
    assert not replace(client, scope='read').status()['connected']
    peer.token('second')
    client.refresh()
    assert client.status()['granted_scope'] == 'read'
    peer.token('third', scope='read list')
    client.refresh()
    assert set(client.status()['granted_scope'].split()) == {'list', 'read'}
    assert client.status()['requested_scope'] == 'list read'


def test_refresh_after_narrower_token_uses_original_grant_even_after_rotation(peer):
    client = replace(CLIENT, scope='list read write')
    connect(peer, client, scope='list read', refresh_token='initial')
    peer.token('second', scope='read', refresh_token='rotated')
    client.refresh()
    assert client.status()['granted_scope'] == 'read'
    peer.token('third')
    replace(client).refresh()
    assert peer.calls[-1].data['refresh_token'] == 'rotated'
    assert client.status()['granted_scope'] == 'list read'
    assert client.status()['requested_scope'] == 'list read write'


def test_service_renewal_uses_new_request_scope_when_omitted(peer):
    peer.token(scope='list')
    CLIENT.authorize_service('example')
    assert CLIENT.status()['granted_scope'] == 'list'
    peer.token('second')
    CLIENT.refresh()
    assert peer.calls[-1].data['scope'] == CLIENT.scope
    assert CLIENT.status()['granted_scope'] == CLIENT.scope


def test_unspecified_default_permissions_are_unknown(peer):
    client = replace(CLIENT, scope='')
    connect(peer, client)
    assert client.status()['granted_scope'] is None


@pytest.mark.parametrize('scope', ['two  spaces', 'read\twrite', 'bad"quote', 'bad\\slash'])
def test_invalid_requested_scope_is_rejected(scope):
    with pytest.raises(oauth.OAuthError):
        replace(CLIENT, scope=scope)


def test_concurrent_refresh_on_expiry_and_rejected_token(peer, install):
    connect(peer, refresh_token='refresh-example', expires_in=100)
    install.seconds += 85
    peer.token('second', refresh_token='rotated', expires_in=100)

    def read(_):
        with acting.as_(acting.ONE, 'worker'):
            return replace(CLIENT).access_token()

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(read, range(6))) == ['second'] * 6
    assert peer.calls[-1].data['refresh_token'] == 'refresh-example'
    peer.token('third')
    assert CLIENT.access_token(rejected='second') == 'third'
    assert CLIENT.access_token(rejected='second') == 'third'
    assert peer.calls[-1].data['refresh_token'] == 'rotated'
    peer.token('fourth')
    assert CLIENT.refresh() == 'fourth'
    assert peer.calls[-1].data['refresh_token'] == 'rotated'
    assert len(peer.calls) == 4


def test_transient_failures_keep_grant_invalid_grant_clears_it(peer):
    connect(peer, refresh_token='refresh-example')
    for status, body in [(0, Timeout('private')), (503, {'error': 'private'}), (429, {})]:
        peer.replies.append((status, body))
        with pytest.raises(oauth.Unavailable) as exc:
            CLIENT.refresh()
        assert 'private' not in str(exc.value)
        assert CLIENT.access_token() == 'access-example'
    peer.reply(400, error='invalid_grant', error_description='private')
    with pytest.raises(oauth.SignInRequired):
        CLIENT.refresh()
    assert not CLIENT.status()['connected']


def test_service_grants_basic_post_renewal_and_revocation(peer, install):
    for method in ['client_secret_basic', 'client_secret_post']:
        client = replace(CLIENT, provider=replace(PROVIDER, secret_method=method))
        peer.token('service1', expires_in='60')
        client.authorize_service('service secret')
        req = peer.calls[-1]
        assert req.data['scope'] == CLIENT.scope and req.data['grant_type'] == 'client_credentials'
        if method == 'client_secret_basic':
            assert req.auth == ('test-id', 'service+secret') and 'client_secret' not in req.data
        else:
            assert req.data['client_secret'] == 'service secret'
        install.seconds += 60
        peer.token('service2')
        assert client.access_token() == 'service2'
        peer.reply()
        client.disconnect(revoke=True)
        assert peer.calls[-1].url == PROVIDER.revocation_endpoint
        assert peer.calls[-1].data['token'] == 'service2'
        assert not client.status()['connected']


@pytest.mark.parametrize('revoke', [False, True])
def test_disconnect_after_metadata_change_clears_only_local_account(peer, revoke):
    other = replace(CLIENT, account='other')
    connect(peer, refresh_token='refresh-example')
    connect(peer, other, value='other-example')
    changed = replace(CLIENT, provider=replace(PROVIDER, revocation_endpoint=ISSUER + '/new'))
    assert not changed.status()['connected']
    if revoke:
        with pytest.raises(oauth.OAuthError, match='Disconnected locally'):
            changed.disconnect(revoke=True)
    else:
        changed.disconnect()
    assert len(peer.calls) == 2
    assert not CLIENT.status()['connected']
    assert other.access_token() == 'other-example'
    changed.disconnect(revoke=True)  # already gone


def test_revocation_failure_still_disconnects(peer):
    connect(peer, refresh_token='refresh-example')
    peer.reply(500)
    with pytest.raises(oauth.OAuthError):
        CLIENT.disconnect(revoke=True)
    assert peer.calls[-1].data['token'] == 'refresh-example'
    assert not CLIENT.status()['connected']


def test_discovery_with_path_and_openid_fallback(peer):
    peer.reply(404)
    peer.reply(issuer=ISSUER, token_endpoint=PROVIDER.token_endpoint,
               authorization_endpoint=PROVIDER.authorization_endpoint,
               device_authorization_endpoint=PROVIDER.device_authorization_endpoint,
               token_endpoint_auth_methods_supported=['client_secret_post'],
               authorization_response_iss_parameter_supported=True)
    provider = oauth.discover(ISSUER)
    assert [req.url for req in peer.calls] == [
        'https://auth.example.org/.well-known/oauth-authorization-server/team',
        ISSUER + '/.well-known/openid-configuration']
    assert provider.require_iss and provider.secret_method == 'client_secret_post'
    assert provider.device_authorization_endpoint == PROVIDER.device_authorization_endpoint


@pytest.mark.parametrize('patch', [dict(issuer='https://other.example.org'),
                                   dict(token_endpoint='https://other.example.org/token'),
                                   dict(registration_endpoint='http://127.0.0.1/private'),
                                   dict(authorization_endpoint='https://user:password@auth.example.org/'),
                                   dict(token_endpoint_auth_methods_supported='none')])
def test_discovery_cannot_redirect_credentials(peer, patch):
    peer.reply(**{**dict(issuer=ISSUER, token_endpoint=PROVIDER.token_endpoint), **patch})
    with pytest.raises(oauth.OAuthError):
        oauth.discover(ISSUER)


@pytest.mark.parametrize('url', ['http://auth.example.org', 'ftp://localhost', 'https://bad host',
                                 'https://app.example.org/#data', 'https://app.example.org:invalid'])
def test_endpoint_validation(url):
    with pytest.raises(oauth.OAuthError):
        replace(PROVIDER, token_endpoint=url)


@pytest.mark.parametrize('url', [
    'https://app.example.org/%QQ', 'https://bad|host.example.org', 'https://192.0.2.300/',
    'https://@app.example.org', 'https://app.example.org:0', 'https://app.example.org/#',
    'http://127.1/', 'https://app.example.org/with space', 'https://app.example.org/with\\slash',
    'https://app.example.org/with\u00a0space', None,
])
def test_reject_invalid_or_ambiguous_oauth_urls(url):
    with pytest.raises(oauth.OAuthError):
        replace(PROVIDER, token_endpoint=url)


def test_discovery_compares_origins_but_preserves_exact_issuer(peer):
    token_url = 'https://AUTH.example.org:443/token?tenant=a'
    peer.reply(issuer=ISSUER, token_endpoint=token_url)
    assert oauth.discover(ISSUER).token_endpoint == token_url
    peer.reply(issuer=ISSUER + '/', token_endpoint=token_url)
    with pytest.raises(oauth.OAuthError):
        oauth.discover(ISSUER)
    peer.reply(issuer=ISSUER, token_endpoint='https://auth.example.org:9443/token')
    with pytest.raises(oauth.OAuthError):
        oauth.discover(ISSUER)


@pytest.mark.parametrize('uri,host', [
    ('https://app.local:8074/callback', 'app.local:8074'),
    ('http://[::1]:8000/callback', '[::1]:8000'),
    ('https://APP.example.org:443/callback', 'app.example.org'),
    ('http://localhost:80/callback', 'localhost'),
])
def test_original_redirect_uri_is_preserved(peer, uri, host):
    url = CLIENT.begin(browser(), uri)
    params = dict(parse_qsl(urlsplit(url).query))
    assert params['redirect_uri'] == uri
    with pytest.raises(oauth.OAuthError):
        CLIENT.begin(browser(), uri + '?')
    query = urlencode(dict(state=params['state'], code='example'))
    request = browser(query, host=host, scheme=urlsplit(uri).scheme)
    assert oauth.pending_account(CLIENT.consumer, request) == CLIENT.account
    peer.token()
    CLIENT.complete(request)
    assert peer.calls[-1].data['redirect_uri'] == uri


@pytest.mark.parametrize('changes', [dict(host='app.example.org:8443'), dict(host='other.example.org'),
                                     dict(path='/callback/'), dict(scheme='http')])
def test_callback_must_match_origin_and_exact_path(changes):
    _, query = begin()
    with pytest.raises(oauth.OAuthError):
        CLIENT.complete(browser(query, **changes))
    assert oauth.pending_account(CLIENT.consumer, browser(query)) == CLIENT.account


def test_callback_checks_raw_path_even_if_decoded_path_matches():
    _, query = begin()
    request = browser(query)
    request.scope['raw_path'] = b'/call%62ack'
    with pytest.raises(oauth.OAuthError):
        CLIENT.complete(request)
    request.scope['raw_path'] = b'/callback'
    assert oauth.pending_account(CLIENT.consumer, request) == CLIENT.account


def test_no_pkce_downgrade_or_overrides(peer):
    peer.reply(issuer=ISSUER, token_endpoint=PROVIDER.token_endpoint,
               authorization_endpoint=PROVIDER.authorization_endpoint,
               code_challenge_methods_supported=['plain'])
    with pytest.raises(oauth.OAuthError):
        begin(replace(CLIENT, provider=oauth.discover(ISSUER)))
    with pytest.raises(oauth.OAuthError):
        begin(extra={'redirect_uri': 'https://elsewhere.example.org'})
    with pytest.raises(oauth.OAuthError):
        begin(replace(CLIENT, provider=replace(PROVIDER, authorization_endpoint=ISSUER + '/auth?state=bad')))


def test_device_browser_never_gets_device_secret_and_poll_respects_slowdown(peer, install):
    peer.reply(verification_uri=ISSUER + '/verify', device_code='private-device-code',
               user_code='CODE', expires_in=300)
    details = CLIENT.begin_device(browser())
    assert details == dict(verification_uri=ISSUER + '/verify', user_code='CODE', interval=5, expires_in=300)
    assert CLIENT.poll_device(browser()) == 5
    install.seconds += 5
    with pytest.raises(oauth.OAuthError):
        CLIENT.poll_device(browser(session='other'))
    peer.reply(400, error='authorization_pending')
    assert CLIENT.poll_device(browser()) == 5
    install.seconds += 5
    peer.reply(400, error='slow_down')
    assert CLIENT.poll_device(browser()) == 10
    install.seconds += 7
    assert CLIENT.poll_device(browser()) == 3
    install.seconds += 3
    peer.token('device-token', scope='read')
    assert CLIENT.poll_device(browser()) == 0
    assert peer.calls[-1].data['device_code'] == 'private-device-code'
    assert CLIENT.access_token() == 'device-token'
    assert CLIENT.status()['granted_scope'] == 'read'
    with pytest.raises(oauth.OAuthError):
        CLIENT.poll_device(browser())


def test_device_poll_backoff_expiry_and_denial(peer, install):
    for expire in (True, False):
        peer.reply(verification_uri=ISSUER, user_code='CODE', device_code='private', expires_in=20)
        CLIENT.begin_device(browser())
        install.seconds += 5
        peer.replies.append((0, Timeout()))
        with pytest.raises(oauth.Unavailable):
            CLIENT.poll_device(browser())
        assert CLIENT.poll_device(browser()) == 10
        if expire:
            install.seconds += 15
        else:
            install.seconds += 10
            peer.reply(400, error='access_denied')
        for _ in range(2):
            with pytest.raises(oauth.OAuthError):
                CLIENT.poll_device(browser())


@pytest.mark.parametrize('data', [dict(token_type='mac'), dict(access_token='bad\nheader'),
                                  dict(expires_in=-1), dict(scope=[]), dict(scope='read\nwrite'),
                                  dict(refresh_token=[]), dict(expires_in=True)])
def test_invalid_response_does_not_replace_working_grant(data, peer):
    connect(peer)
    _, query = begin()
    peer.reply(**{**dict(access_token='example', token_type='Bearer'), **data})
    with pytest.raises(oauth.OAuthError):
        CLIENT.complete(browser(query))
    assert CLIENT.access_token() == 'access-example'


def test_grant_without_refresh_never_starts_interactive_consent(peer, install):
    connect(peer, expires_in=60)
    install.seconds += 55
    assert CLIENT.access_token() == 'access-example'
    install.seconds += 5
    assert not CLIENT.status()['connected']
    with pytest.raises(oauth.SignInRequired):
        CLIENT.access_token()
    assert len(peer.calls) == 1 and not oauth._pending


def test_failed_persistence_does_not_report_success(peer, monkeypatch):
    _, query = begin()
    peer.token()
    monkeypatch.setattr(cm.credentials, 'keep', lambda values: False)
    with pytest.raises(oauth.OAuthError):
        CLIENT.complete(browser(query))
    assert not CLIENT.status()['connected']


def test_failed_readback_is_reported_without_store_details(monkeypatch, peer):
    def unreadable(path):
        raise cm.DecryptionError('private details')

    monkeypatch.setattr(cm.credentials, 'kept_on_disk', unreadable)
    with pytest.raises(oauth.OAuthError, match='Cannot save OAuth credentials') as error:
        connect(peer)
    assert 'private' not in str(error.value)


def test_disconnect_during_renewal_does_not_resurrect_grant(peer, monkeypatch):
    from threading import Event
    started, resume, disconnecting = Event(), Event(), Event()
    connect(peer, refresh_token='refresh-example')
    peer.token('renewed', refresh_token='rotated')
    receive = oauth.net.request

    def delay(*args, **kwargs):
        started.set()
        assert resume.wait(5)
        return receive(*args, **kwargs)

    def disconnect():
        disconnecting.set()
        replace(CLIENT).disconnect()

    monkeypatch.setattr(oauth.net, 'request', delay)
    with ThreadPoolExecutor(max_workers=2) as pool:
        renewal = pool.submit(acting.carry(CLIENT.refresh))
        assert started.wait(5)
        removal = pool.submit(acting.carry(disconnect))
        assert disconnecting.wait(5)
        resume.set()
        assert renewal.result(timeout=5) == 'renewed'
        removal.result(timeout=5)
    assert not CLIENT.status()['connected']
