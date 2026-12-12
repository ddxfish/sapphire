"""One page that says why Sapphire did not start.

For a container. There, a start that is refused (exit 44: a data folder a
newer Sapphire moved or keeps in a newer form, or a configuration that cannot
work) used to end the runner, and the restart policy started it again at
once, for ever. The reason scrolled past in a log, and the browser said only
"can't connect".

So the runner stays up and answers every request on the web port with this
page, as 503 (the image's health check then reads "unhealthy", which is
true), until the container is stopped. Over TLS when the install's own
certificate is where this version keeps it, so the address the person
already uses still opens; plain HTTP otherwise.

Standard library only: it runs in the runner, on a data folder this version
must not touch. It reads the certificate and nothing else.
"""
import html
import json
import os
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sapphire is not starting</title>
<style>
body {{ font-family: system-ui, sans-serif; background: #14161a; color: #e6e6e6; margin: 0; padding: 8vh 6vw; }}
main {{ max-width: 46rem; margin: auto; }}
h1 {{ font-size: 1.5rem; }}
pre {{ white-space: pre-wrap; font: inherit; line-height: 1.5; background: #1e2127; padding: 1rem 1.2rem;
       border-left: 4px solid #d9822b; border-radius: 4px; }}
p {{ color: #a9adb5; line-height: 1.5; }}
</style></head><body><main>
<h1>Sapphire is not starting</h1>
<pre>{words}</pre>
<p>This page comes from Sapphire's runner inside the container, in place of the app. The same words are in the
container's log. It stays here until the container is stopped; starting it again without changing anything
brings this page back.</p>
</main></body></html>
"""


def _port() -> int:
    try:
        return int(os.environ.get('WEB_UI_PORT') or 8073)
    except ValueError:
        return 8073


# Where the certificate is: where this layout keeps it, and where a newer
# Sapphire that MOVED the folder keeps it (core/paths.py: `ssl` is a system
# entry, under system/ in the moved layout). A moved folder is the first
# thing this page exists for, and there the first place is empty.
CERT_HOMES = ('ssl', 'system/ssl')


def _tls(user_dir, log=lambda m: None):
    """An SSL context from the install's own certificate, or None (plain
    HTTP): the certificate is switched off, not there, or cannot be loaded
    (said: the address the person uses is https, and it will not open)."""
    if str(os.environ.get('WEB_UI_SSL_ADHOC', '')).strip().lower() in ('false', '0', 'no', 'off'):
        return None
    for home in CERT_HOMES:
        cert, key = Path(user_dir) / home / 'cert.pem', Path(user_dir) / home / 'key.pem'
        try:
            if not cert.is_file() or not key.is_file():
                continue
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            return ctx
        except Exception as e:
            log(f"The certificate in {home}/ could not be used for the page ({type(e).__name__}: {e})")
    log("No certificate could be used: the page answers over plain http, not https")
    return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False                  # a caller trickling bytes never holds the runner's stop
    allow_reuse_address = True
    tls = None

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(10)                 # one slow or silent caller holds one thread, never the page
        if self.tls is not None:
            # the handshake happens on the first read, in that caller's own thread
            sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, addr

    def handle_error(self, request, client_address):
        pass                                # a caller that hung up, or spoke plain HTTP to TLS: not ours to log


def _handler(words: str):
    page = PAGE.format(words=html.escape(words)).encode('utf-8')
    health = json.dumps({'status': 'refused', 'reason': words}).encode('utf-8')

    class Handler(BaseHTTPRequestHandler):
        server_version = 'Sapphire'
        sys_version = ''

        def _answer(self, head_only=False):
            api = self.path.startswith('/api/')
            body = health if api else page
            self.send_response(503, 'Sapphire is not starting')
            self.send_header('Content-Type', 'application/json' if api else 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Retry-After', '3600')
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def do_GET(self):
            self._answer()

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_GET

        def do_HEAD(self):
            self._answer(head_only=True)

        def log_message(self, fmt, *args):
            pass

    return Handler


def serve(words: str, user_dir, stop=lambda: False, log=print, port=None, host=None) -> bool:
    """Answer every request with the page until stop() is true. False when
    the port could not be taken (the caller then ends as it always did)."""
    port = _port() if port is None else port
    host = host or os.environ.get('WEB_UI_HOST') or '0.0.0.0'
    try:
        server = _Server((host, port), _handler(str(words)))
    except OSError as e:
        log(f"The page that says why could not take port {port} ({e})")
        return False
    server.tls = _tls(user_dir, log)
    server.timeout = 1.0
    log(f"Refusal page: answering on {'https' if server.tls else 'http'}://{host}:{port} with the reason above, "
        f"until this container is stopped")
    try:
        while not stop():
            server.handle_request()
            time.sleep(0)
    finally:
        server.server_close()
    return True
