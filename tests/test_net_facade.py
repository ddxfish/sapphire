"""net facade tests (2026-09-01) — the one proxy decision point.

Born from the Prime blinds outage: LAN-bound plugin calls rode the SOCKS
proxy (a datacenter proxy can't dial into the user's LAN). core/net.py is
the fix's exact lane; these tests are deliberately paranoid because
classify() is load-bearing for privacy — a WAN host misjudged as LAN
exits the user's real IP silently. Plan: tmp/net-facade-plan.md.
"""
import re
from pathlib import Path

import pytest
import requests

from core import net
from core import socks_proxy as sp

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_state():
    """Sessions + registry + TTL cache are module globals — no residue."""
    providers = dict(sp._direct_host_providers)
    net._invalidate()
    sp._dh_cache_invalidate()
    yield
    sp._direct_host_providers.clear()
    sp._direct_host_providers.update(providers)
    sp._dh_cache_invalidate()
    net._invalidate()


# ── classify: the load-bearing 20 lines ─────────────────────────────────

LAN_HOSTS = [
    'sapphire-pi',            # single-label = LAN (Krem's ruling 2026-09-01)
    'SAPPHIRE-PI',            # case-insensitive
    'nas.',                   # trailing dot stripped -> single-label
    'localhost',
    '127.0.0.1',
    '192.168.1.5',
    '10.0.0.5',
    '172.16.0.1',
    '172.31.255.255',         # RFC1918 upper edge
    '169.254.1.1',            # link-local
    '::1',
    '[::1]',                  # bracketed v6
    'fe80::1',                # v6 link-local
    'homeassistant.local',
    'printer.lan',
    'box.home.arpa',
    '3232235777',             # dotless decimal 192.168.1.1 — private, lan
    '017700000001',           # dotless OCTAL 127.0.0.1 (inet_aton semantics)
    '192.168.001.005',        # zero-padded private quad (win-scout F6)
]

WAN_HOSTS = [
    'api.example.com',
    'example.com',
    '8.8.8.8',
    '1.1.1.1',
    '172.32.0.1',             # just OUTSIDE RFC1918 — the off-by-one trap
    '192.169.0.1',            # looks LAN-ish, is not
    'sub.deep.domain.io',
    'notlocal.localx',        # suffix near-miss
    'fe80::zz',               # invalid v6, has colon — not single-label
    '2001:4860:4860::8888',   # public v6
    '16843009',               # dotless decimal 1.1.1.1 — chaos F1 CRIT
    '0x08080808',             # dotless hex 8.8.8.8
    'evil。com',              # unicode dot lookalike counts as a dot
    '008.008.008.008',        # zero-padded PUBLIC quad
    '.',                      # normalizes to empty — fail toward proxy
]


@pytest.mark.parametrize('host', LAN_HOSTS)
def test_classify_lan(host):
    assert net.classify(host) == 'lan', host


@pytest.mark.parametrize('host', WAN_HOSTS)
def test_classify_wan(host):
    assert net.classify(host) == 'wan', host


def test_classify_empty_fails_toward_proxy():
    """Unknown shape must land on the proxy lane — fail-closed."""
    assert net.classify('') == 'wan'
    assert net.classify(None) == 'wan'


def test_classify_registry_hit():
    fn = lambda: {'ha.mydomain.com'}          # FQDN-but-LAN (split DNS)
    sp.register_direct_hosts(fn, owner='t-classify')
    assert net.classify('ha.mydomain.com') == 'lan'
    assert net.classify('other.mydomain.com') == 'wan'


def test_classify_never_resolves_dns(monkeypatch):
    """The socks5h promise: no hostname ever touches the local resolver."""
    import socket
    def boom(*a, **k):
        raise AssertionError('classify resolved DNS')
    monkeypatch.setattr(socket, 'getaddrinfo', boom)
    monkeypatch.setattr(socket, 'gethostbyname', boom)
    for host in LAN_HOSTS + WAN_HOSTS:
        net.classify(host)


def test_classify_bytes_fails_toward_proxy():
    assert net.classify(b'sapphire-pi') == 'wan'


def test_malformed_url_raises_requests_invalid_url():
    """Chaos F3: bare ValueError/AttributeError leaked where requests
    raised InvalidURL — callers' except RequestException must keep
    working (InvalidURL subclasses RequestException AND ValueError)."""
    for junk in ('http://[broken', 12345, ('http://x',)):
        with pytest.raises(requests.exceptions.InvalidURL):
            net.request('GET', junk)
        with pytest.raises(requests.exceptions.InvalidURL):
            net.session_for(junk)


def test_request_classifies_exactly_once(monkeypatch):
    """Chaos F4 TOCTOU: two classify calls could disagree mid-request
    and hand out a LAN session with redirects enabled. One call now
    feeds both the redirect rule and the session pick."""
    calls = []
    real = net.classify
    monkeypatch.setattr(net, 'classify', lambda h: (calls.append(h), real(h))[1])
    rec = _Recorder()
    monkeypatch.setattr(net, '_pooled', lambda lane, profile: rec)
    net.get('http://sapphire-pi:8090/x')
    assert len(calls) == 1


# ── lanes: session properties ───────────────────────────────────────────

def test_lan_session_ignores_proxy_env():
    s = net.session_for('http://192.168.1.2:8090/x')
    assert s.trust_env is False

def test_wan_session_honors_proxy_env():
    s = net.session_for('https://api.example.com/x')
    assert s.trust_env is True

def test_sessions_pooled_and_lane_separated():
    a = net.session_for('http://sapphire-pi:8090/')
    b = net.session_for('http://192.168.1.2/')
    c = net.session_for('https://api.example.com/')
    assert a is b            # same lane+profile -> same pooled session
    assert a is not c

def test_browser_profile_headers():
    b = net.session_for('https://example.com/', profile='browser')
    p = net.session_for('https://example.com/')
    assert 'Chrome' in b.headers['User-Agent']
    assert 'Sec-Ch-Ua' in b.headers
    assert 'Sec-Ch-Ua' not in p.headers      # LAN gear gets no masquerade

def test_invalidator_drops_sessions():
    a = net.session_for('https://example.com/')
    net._invalidate()
    assert net.session_for('https://example.com/') is not a

def test_invalidator_registered_on_chokepoint():
    assert net._invalidate in sp._invalidators.values()


# ── cookie policy: plain lane stateless, browser lane bounded ───────────

def _fake_cookie(name='c', domain='example.com'):
    import http.cookiejar
    return http.cookiejar.Cookie(
        0, name, 'v', None, False, domain, True, domain.startswith('.'),
        '/', False, False, None, True, None, None, {})


def test_plain_profile_blocks_all_cookies():
    # requests consults the policy's set_ok on response extraction — the
    # plain lane refuses every cookie unconditionally.
    s = net.session_for('https://api.github.com/x')
    pol = s.cookies._policy
    assert isinstance(pol, net._BlockAllCookies)
    assert pol.set_ok(_fake_cookie('sess'), None) is False


def test_browser_profile_bounds_cookie_jar(monkeypatch):
    import http.cookiejar
    # Isolate MY cap gate from the parent's standard checks.
    monkeypatch.setattr(http.cookiejar.DefaultCookiePolicy, 'set_ok',
                        lambda self, c, r: True)
    monkeypatch.setattr(net, '_BROWSER_COOKIE_CAP', 3)
    s = net.session_for('https://news.example/x', profile='browser')
    pol = s.cookies._policy
    assert isinstance(pol, net._CappedCookies)
    for i in range(3):                                   # fill to cap
        s.cookies.set_cookie(_fake_cookie(f'c{i}', f'site{i}.com'))
    assert pol.set_ok(_fake_cookie('new', 'newsite.com'), None) is False  # growth blocked
    assert pol.set_ok(_fake_cookie('c0', 'site0.com'), None) is True      # update allowed


# ── redirect rule: LAN 30x must not hop off-proxy ───────────────────────

class _Recorder:
    def __init__(self):
        self.kw = None
    def request(self, method, url, **kw):
        self.kw = kw
        return 'resp'


def test_lan_redirects_refused_by_default(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(net, '_pooled', lambda lane, profile='plain': rec)
    net.get('http://sapphire-pi:8090/audio/speak')
    assert rec.kw['allow_redirects'] is False

def test_wan_redirects_untouched(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(net, '_pooled', lambda lane, profile='plain': rec)
    net.get('https://api.example.com/x')
    assert 'allow_redirects' not in rec.kw

def test_lan_redirect_opt_in(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(net, '_pooled', lambda lane, profile='plain': rec)
    net.get('http://sapphire-pi:8090/x', allow_redirects=True)
    assert rec.kw['allow_redirects'] is True


# ── guard rail: no new raw requests callers in first-party code ─────────

# Allowlist — phase-2 WAN migration + C fold + alias sweep landed
# 2026-09-01; the irreducible few remain (worker_door joined 2026-10). user/plugins is
# NOT scanned (third-party band rides the env belt by design).
_ALLOWED = {
    'core/net.py',                            # the facade itself
    'core/plugins/remembrance/tests/test_ops.py',  # test double
    'core/plugins/email/daemon.py',                # out-of-process daemon — can't
                                              # import core; env belt lane
    'core/worker_door.py',                         # no Sapphire imports (plugins' standalone
                                              # servers carry copies); pinned TLS to a paired worker
}
_CALL = re.compile(r'\brequests\.(get|post|put|patch|delete|head|request|Session)\s*\(')
_ALIAS = re.compile(r'\bimport requests as (\w+)')
_VERBS = r'\.(get|post|put|patch|delete|head|request|Session)\s*\('
# root band (sapphire.py) is scanned too — a scout found the original guard
# blind to it. interfaces/ is templates/JS, no HTTP callers.
_BANDS = ('core', 'functions')   # the shipped plugins live under core/

# httpx is a SECOND lane the guard was blind to — it produced the
# sapphire_router gap AND the embeddings twin (both LAN-capable, CIDR-blind).
# These are the legitimate httpx users (cloud-only or their own async lane):
_HTTPX_ALLOWED = {
    'core/api_fastapi.py',                       # CDN fetch (cloud)
    'core/routes/store.py',                      # store CDN (cloud)
    'core/routes/videos.py',                     # video metadata (cloud)
    'core/chat/llm_providers/openai_compat.py',  # LLM SDK lane (own pool + invalidator)
    'core/chat/llm_providers/call.py',           # one call's own client to a NEAR model, so Stop can hang it up: trust_env=False, never the proxy
    'core/stt/providers/fireworks_whisper.py',   # cloud STT SDK
    'core/plugins/twilio-voice/daemon.py',            # out-of-process daemon
    'core/plugins/elevenlabs/provider.py',            # cloud TTS SDK
}
_HTTPX_CALL = re.compile(r'\bhttpx\.(get|post|put|patch|delete|head|request|Client|AsyncClient|stream)\s*\(')


def _iter_first_party():
    for py in (ROOT / 'sapphire.py',):
        if py.exists():
            yield py, py.relative_to(ROOT).as_posix()
    for band in _BANDS:
        for py in (ROOT / band).rglob('*.py'):
            if '__pycache__' in py.parts:
                continue
            yield py, py.relative_to(ROOT).as_posix()


def test_no_raw_requests_outside_allowlist():
    """New first-party HTTP callers must go through core.net (or be added
    here consciously). This is what keeps the Prime-blinds class from
    quietly returning with the next plugin. Aliased imports (`import
    requests as req`) are hunted too — the original sweep missed six of
    those in routes/plugins.py, including HA test routes (the exact
    blinds class, hiding in an alias)."""
    offenders = []
    for py, rel in _iter_first_party():
        if rel in _ALLOWED:
            continue
        try:
            text = py.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        hit = bool(_CALL.search(text))
        if not hit:
            for alias in set(_ALIAS.findall(text)):
                if re.search(r'\b' + re.escape(alias) + _VERBS, text):
                    hit = True
                    break
        if hit:
            offenders.append(rel)
    assert not offenders, (
        f'raw requests.* calls outside core.net in: {offenders} — '
        f'use `from core import net` (tmp/net-facade-plan.md) or extend '
        f'the allowlist consciously')


def test_no_raw_httpx_outside_allowlist():
    """httpx is the lane that CIDR-blindly rode the proxy for LAN gear
    (sapphire_router + embeddings twins). A new httpx caller to a
    possibly-LAN endpoint must be conscious — cloud-only SDK lanes are
    allowlisted; anything else routes through net or joins the list with
    a reason."""
    offenders = []
    for py, rel in _iter_first_party():
        if rel in _HTTPX_ALLOWED:
            continue
        try:
            text = py.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        if _HTTPX_CALL.search(text):
            offenders.append(rel)
    assert not offenders, (
        f'raw httpx.* calls outside the cloud-SDK allowlist in: {offenders} '
        f'— a LAN-capable endpoint over httpx rides the proxy (CIDR-blind). '
        f'Route through core.net or add to _HTTPX_ALLOWED with a reason')
