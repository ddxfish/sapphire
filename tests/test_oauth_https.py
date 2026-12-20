"""Exercise discovery through Sapphire's real HTTPS transport on loopback."""
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core import net, oauth_client as oauth, ssl_utils


def test_local_provider_requires_trusted_certificate(monkeypatch, tmp_path):
    monkeypatch.setattr(ssl_utils, 'SSL_DIR', tmp_path)
    monkeypatch.setattr(ssl_utils, 'CERT_FILE', tmp_path / 'cert.pem')
    monkeypatch.setattr(ssl_utils, 'KEY_FILE', tmp_path / 'key.pem')
    ssl_utils._generate_self_signed_cert()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ssl_utils.CERT_FILE, ssl_utils.KEY_FILE)

    class Provider(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/.well-known/oauth-authorization-server':
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(dict(issuer=issuer, token_endpoint=issuer + '/token')).encode())

    with ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
        issuer = f'https://127.0.0.1:{server.server_port}'
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Keep both the trust bundle and pooled connections local to this test.
            monkeypatch.setattr(net, '_sessions', {})
            with net.session_for(issuer) as session:
                with pytest.raises(oauth.Unavailable):
                    oauth.discover(issuer)
                session.verify = str(ssl_utils.CERT_FILE)
                assert oauth.discover(issuer).token_endpoint == issuer + '/token'
        finally:
            server.shutdown()
            thread.join()
