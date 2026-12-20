"""Provider interoperability checks shared across OAuth implementations."""
import traceback
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

import pytest

from test_oauth_client import CLIENT, ISSUER, browser, cm, connect, install, oauth, peer  # noqa: F401


@pytest.mark.parametrize('error,description,delay', [
    ('authorization_pending', 'En attente…', 5),
    ('slow_down', 'Please "wait"', 10),
])
def test_poll_handles_localized_description(peer, install, error, description, delay):
    peer.reply(verification_uri=ISSUER, user_code='CODE', device_code='example', expires_in=300)
    CLIENT.begin_device(browser())
    install.seconds += 5
    peer.reply(400, error=error, error_description=description)
    assert CLIENT.poll_device(browser()) == delay
    install.seconds += delay
    peer.token()
    assert CLIENT.poll_device(browser()) == 0


def test_refresh_ignores_provider_description(peer):
    connect(peer, refresh_token='refresh-example')
    peer.reply(400, error='temporarily_unavailable', error_description='Try again…')
    with pytest.raises(oauth.Unavailable):
        CLIENT.refresh()
    assert CLIENT.status()['connected']
    peer.reply(400, error='invalid_grant', error_description='Expired\n')
    with pytest.raises(oauth.SignInRequired):
        CLIENT.refresh()
    assert not CLIENT.status()['connected']


def test_failed_cleanup_never_chains_provider_description(peer, monkeypatch):
    connect(peer, refresh_token='refresh-example')
    monkeypatch.setattr(cm.credentials, 'forget_kept', lambda path: False)
    marker = f'private-{id(peer)}'
    peer.reply(400, error='invalid_grant', error_description=marker)
    with pytest.raises(oauth.OAuthError, match='Cannot remove') as exc:
        CLIENT.refresh()
    assert marker not in ''.join(traceback.format_exception(exc.value))


@pytest.mark.parametrize('base', [ISSUER, 'https://127.0.0.1:8075'])
def test_preserve_authorization_endpoint_path_and_extras(base):
    endpoint = base + '/authorize;?tenant=a%2Bb'
    client = replace(CLIENT, provider=replace(CLIENT.provider, authorization_endpoint=endpoint))
    url = client.begin(browser(), 'https://app.example.org/callback', extra={'prompt': 'consent'})
    assert url.split('?', 1)[0] == base + '/authorize;'
    query = dict(parse_qsl(urlsplit(url).query))
    assert query['tenant'] == 'a+b'
    assert query['prompt'] == 'consent'
    assert query['code_challenge_method'] == 'S256'
    assert query['response_type'] == 'code'


def test_token_response_uses_declared_encoding(monkeypatch):
    from requests import Response

    response = Response()
    response.status_code = 200
    response.encoding = 'iso-8859-1'
    response._content = '{"access_token":"test","token_type":"Bearer","label":"café"}'.encode('latin-1')
    monkeypatch.setattr(oauth.net, 'request', lambda *args, **kwargs: response)
    CLIENT.authorize_service('example')
    assert CLIENT.access_token() == 'test'


def test_ipv4_loopback_callback(peer):
    uri = 'http://127.0.0.1:8100/callback'
    url = CLIENT.begin(browser(), uri)
    params = dict(parse_qsl(urlsplit(url).query))
    assert params['redirect_uri'] == uri
    peer.token()
    CLIENT.complete(browser('state=' + params['state'] + '&code=sample', host='127.0.0.1:8100', scheme='http'))
    assert peer.calls[-1].data['redirect_uri'] == uri
