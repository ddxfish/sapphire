"""Provider endpoints always require TLS, even with a loopback callback."""
from dataclasses import replace

import pytest

from test_oauth_client import CLIENT, PROVIDER, browser, install, oauth, peer  # noqa: F401


@pytest.mark.parametrize('field', ['issuer', 'authorization_endpoint', 'token_endpoint',
                                   'registration_endpoint', 'device_authorization_endpoint',
                                   'revocation_endpoint'])
def test_no_http_provider(field):
    with pytest.raises(oauth.OAuthError, match='HTTPS'):
        replace(PROVIDER, **{field: 'http://127.0.0.1:8000/' + field})


def test_no_http_discovery(peer):
    with pytest.raises(oauth.OAuthError, match='HTTPS'):
        oauth.discover('http://localhost:8000')
    assert not peer.calls


def test_no_http_device_verification(peer):
    peer.reply(verification_uri='http://[::1]/login', user_code='CODE', device_code='example', expires_in=300)
    with pytest.raises(oauth.OAuthError, match='HTTPS'):
        CLIENT.begin_device(browser())


def test_no_http_lan_callback(peer):
    with pytest.raises(oauth.OAuthError, match='HTTPS'):
        CLIENT.begin(browser(), 'http://192.168.1.10:8074/callback')
    assert not peer.calls
