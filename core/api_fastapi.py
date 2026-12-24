# api_fastapi.py - FastAPI app setup, middleware, page routes, and router includes
import os
import asyncio
import re
import json
import time
import secrets
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Any

from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse, RedirectResponse, FileResponse
from starlette.middleware.sessions import SessionMiddleware

import config
from core.auth import (
    require_login, require_browser, require_setup, check_rate_limit,
    generate_csrf_token, validate_csrf, get_client_ip
)
from core.setup import get_password_hash, save_password_hash, verify_password, is_setup_complete
from core.event_bus import publish, Events
from core import acting, prompts
from core.fs_utils import replace_with_retry
from core import paths

logger = logging.getLogger(__name__)

# Cache-bust version — changes every server restart so browsers fetch fresh assets
BOOT_VERSION = str(int(time.time()))

# App version from VERSION file
try:
    APP_VERSION = (Path(__file__).parent.parent / 'VERSION').read_text().strip()
except Exception:
    APP_VERSION = '?'

# Project paths — defined early so _build_import_map() can use STATIC_DIR
PROJECT_ROOT = Path(__file__).parent.parent
TEMPLATES_DIR = PROJECT_ROOT / "interfaces" / "web" / "templates"
STATIC_DIR = PROJECT_ROOT / "interfaces" / "web" / "static"
USER_PUBLIC_DIR = paths.user("public")


def _is_managed():
    """Check if running in managed/Docker mode."""
    from core.settings_manager import settings
    return settings.is_managed()


def _build_import_map():
    """Build ES module import map — versions every JS file so browsers cache-bust on restart."""
    imports = {}
    for js_file in STATIC_DIR.rglob('*.js'):
        rel = js_file.relative_to(STATIC_DIR).as_posix()
        url = f"/static/{rel}"
        imports[url] = f"{url}?v={BOOT_VERSION}"

    # Bare-specifier mappings for CDN libraries used via /cdn-cache/. Lets
    # esm.sh's `?external=three` addons (GLTFLoader, OrbitControls) resolve
    # `import * from "three"` to the cached three.js — sharing one module
    # instance across all importers so instanceof checks work across them.
    # 2026-05-13.
    imports["three"] = "/cdn-cache/esm.sh/three@0.170.0?bundle&target=es2022"

    return json.dumps({"imports": imports})


IMPORT_MAP = _build_import_map()

# =============================================================================
# APP SETUP
# =============================================================================

@asynccontextmanager
async def _lifespan(app):
    from core import loop_watch
    watch = asyncio.create_task(loop_watch.run())   # logs event-loop stalls (core/loop_watch.py)
    yield
    watch.cancel()


from core.auth import token_gate as _token_gate      # an API token never reaches a private chat (core/auth.py)

app = FastAPI(
    title="Sapphire",
    lifespan=_lifespan,
    dependencies=[Depends(_token_gate)],
    docs_url=None,  # Disable swagger UI
    redoc_url=None,  # Disable redoc
    openapi_url=None  # Disable openapi.json
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Log unhandled exceptions to app logger instead of just stderr."""
    logger.error(f"Unhandled {type(exc).__name__} on {request.method} {request.url.path}: {exc}", exc_info=True)
    from starlette.responses import JSONResponse
    from core.http_words import AGAIN
    return JSONResponse(status_code=500, content={"detail": f"Something went wrong inside Sapphire. {AGAIN}"})


from fastapi.exceptions import RequestValidationError


@app.exception_handler(RequestValidationError)
async def invalid_request_handler(request: Request, exc: RequestValidationError):
    """422 as one sentence: FastAPI's list-shaped detail read "[object Object]"."""
    # loc + msg only: an error's `input` is the whole failing value (a key, a password)
    logger.warning(f"422 on {request.method} {request.url.path}: "
                   f"{[(e.get('loc'), e.get('msg')) for e in exc.errors()]}")
    from starlette.responses import JSONResponse
    from core.http_words import invalid_request
    return JSONResponse(status_code=422, content={"detail": invalid_request(exc.errors())})


# Session middleware added after HTTP middleware decorators below (outermost = LIFO)

# Static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# User assets (avatars, etc)
if USER_PUBLIC_DIR.exists():
    app.mount("/user-assets", StaticFiles(directory=str(USER_PUBLIC_DIR)), name="user-assets")

# Dashboard fonts — bootstrap on import (downloads from Google Fonts on first
# boot if missing; honors DASHBOARD_FONTS_AUTOFETCH). Mounted regardless so
# the dir exists before mount; missing files 404 cleanly and CSS falls back.
USER_FONTS_DIR = paths.user("fonts")
try:
    from core.font_bootstrap import ensure_dashboard_fonts
    ensure_dashboard_fonts(paths.user())
except Exception as _font_e:  # never block boot on font fetch
    import logging as _logging
    _logging.getLogger(__name__).warning(f"font bootstrap failed: {_font_e}")
USER_FONTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/user-fonts", StaticFiles(directory=str(USER_FONTS_DIR)), name="user-fonts")

# Dashboard built-in widgets — register with the central widget registry,
# then mount their JS render modules at /core-widgets/ so the dashboard
# host can dynamic-import them.
try:
    from core.dashboard_builtins import register_all as _register_builtin_widgets
    _register_builtin_widgets()
except Exception as _w_e:
    import logging as _logging
    _logging.getLogger(__name__).warning(f"built-in widget registration failed: {_w_e}")
CORE_WIDGETS_DIR = PROJECT_ROOT / "core" / "dashboard_builtins" / "web"
CORE_WIDGETS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/core-widgets", StaticFiles(directory=str(CORE_WIDGETS_DIR)), name="core-widgets")

# Notification center — load the store and hook the bus NOW, before sapphire.py
# runs the plugin scan, so boot-time load errors become rows (core/notify.py).
try:
    from core import notify as _notify
    _notify.init()
except Exception as _n_e:
    import logging as _logging
    _logging.getLogger(__name__).warning(f"notification center init failed: {_n_e}")

# Plugin web assets — serves <plugin dir>/web/ from either band
from core.paths import SYSTEM_PLUGINS_DIR, USER_PLUGINS_DIR as USER_PLUGINS_DIR_WEB

import mimetypes

# Windows reads MIME types from the registry (HKCR), and common installers
# rewrite .js to text/plain there — browsers hard-refuse ES modules served
# that way, blanking every module page with zero server errors. Pin the
# types the web UI ships; add_type overrides whatever the registry said.
for _ext, _mt in (('.js', 'text/javascript'), ('.mjs', 'text/javascript'),
                  ('.css', 'text/css'), ('.json', 'application/json'),
                  ('.svg', 'image/svg+xml'), ('.wasm', 'application/wasm'),
                  ('.woff2', 'font/woff2'), ('.html', 'text/html')):
    mimetypes.add_type(_mt, _ext)

_PLUGIN_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,64}')
_STORY_ART_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")


def _serve_contained(file_path: Path, base: Path):
    """FileResponse for file_path only if it is truly inside base — real path
    containment, not string prefix (which lets sibling dirs sharing a name
    prefix, and any `..` that lands back under the prefix, through)."""
    try:
        if file_path.is_relative_to(base) and file_path.is_file():
            content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            return FileResponse(file_path, media_type=content_type)
    except (OSError, ValueError):
        # ValueError: embedded null byte (%00 in the path) — refuse, not 500
        pass
    return None


@app.get("/plugin-web/{plugin_name}/{path:path}")
async def serve_plugin_web(plugin_name: str, path: str, _=Depends(require_login)):
    """Serve web assets from plugin web/ and app/ directories.
    /plugin-web/{name}/foo.js     → {plugin}/web/foo.js  (existing behavior)
    /plugin-web/{name}/app/foo.js → {plugin}/app/foo.js  (app pages)
    /plugin-web/{name}/stories/…  → story-pack scene art (IMAGES ONLY)
    """
    # Plugin names are flat slugs — no dots, no separators. Anything else
    # (`..`, absolute paths) re-roots the candidate walk; refuse pre-disk.
    if not _PLUGIN_NAME_RE.fullmatch(plugin_name):
        return JSONResponse({"error": "Not found"}, status_code=404)
    # Registry first: a user-band plugin can shadow a same-named system plugin,
    # and the dir scan below (system first) would serve the shadowed copy's
    # assets. The registry knows which copy actually loaded.
    candidates = []
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(plugin_name)
        # Disable must be revocation: a known-but-not-running plugin serves
        # NOTHING — before this, a disabled theme plugin's CSS/JS kept loading
        # from disk on every boot via stale localStorage URLs (lifecycle #1).
        # Unknown names still fall through to the dir scan (registry gaps).
        if info and (not info.get("loaded") or not info.get("enabled")):
            return JSONResponse({"error": "Not found"}, status_code=404)
        if info and info.get("path"):
            candidates.append(Path(info["path"]))
    except Exception:
        pass
    candidates += [SYSTEM_PLUGINS_DIR / plugin_name, USER_PLUGINS_DIR_WEB / plugin_name]
    for plugin_dir in candidates:
        try:
            plugin_dir = plugin_dir.resolve()

            # Each lane is contained to ITS OWN subtree — `app/../` must not
            # reach the plugin root (room JSONs, engine code, keys live there).
            # Lane bases are RESOLVED like the candidate, or a symlinked lane
            # dir can never match its own base (post-fix review 2026-08-05).
            if path.startswith("app/"):
                resp = _serve_contained((plugin_dir / path).resolve(),
                                        (plugin_dir / "app").resolve())
                if resp:
                    return resp
                continue

            # Story-pack art: stories/<slug>/backdrops/*.jpg — packs are plugins
            # with a stories/ dir, and their scene art is web-facing by design.
            # IMAGES ONLY: the room JSONs beside them carry puzzle solutions and
            # stay engine-side. 2026-08-03.
            if path.startswith("stories/"):
                file_path = (plugin_dir / path).resolve()
                if file_path.suffix.lower() in _STORY_ART_SUFFIXES:
                    resp = _serve_contained(file_path, (plugin_dir / "stories").resolve())
                    if resp:
                        return resp
                continue

            # Otherwise serve from web/ subdirectory (existing behavior)
            web_dir = (plugin_dir / "web").resolve()
            resp = _serve_contained((web_dir / path).resolve(), web_dir)
            if resp:
                return resp
        except (OSError, ValueError):
            # embedded null byte / unreadable candidate — try the next one
            continue
    return JSONResponse({"error": "Not found"}, status_code=404)

# ── CDN cache proxy ─────────────────────────────────────────────────────────
# Plugins that need browser-side libraries (three.js, etc.) can import via
# /cdn-cache/<host>/<path> instead of hitting esm.sh/jsdelivr/unpkg directly.
# First request fetches + caches to user/cdn_cache/<sha256>; subsequent
# requests serve from disk. Cache is permanent — CDN URLs are version-pinned
# (e.g. three@0.170.0), so stale isn't a concern. Allowlist prevents the
# endpoint from becoming an open relay. Added 2026-05-13 — avatar was the
# only CDN consumer; drives' Chart.js dep was removed earlier today.

CDN_HOST_ALLOWLIST = {"esm.sh", "cdn.jsdelivr.net", "unpkg.com"}
CDN_CACHE_DIR = (paths.user("cdn_cache")).resolve()
CDN_FETCH_TIMEOUT = 30.0

# Regex: match quoted root-relative module paths inside JS bodies that look
# like CDN package references — paths that start with `/` and contain
# `@version` somewhere. Conservative — won't rewrite arbitrary `/foo/bar`
# strings, only paths with the @digit signature CDNs use for pinned versions.
import re as _re
_CDN_PATH_REWRITE_RE = _re.compile(
    r'''(["'])(/[^"'\s]*?@\d[^"'\s]*?)(["'])'''
)


def _rewrite_cdn_paths(body_bytes: bytes, host: str) -> bytes:
    """Rewrite root-relative paths in JS module responses to flow back through
    /cdn-cache/<host>/. esm.sh's `?bundle` output references internal files
    via root-relative imports (e.g. `from "/three@0.170.0/es2022/three.bundle.mjs"`)
    which would otherwise resolve against the document origin and 404.
    """
    try:
        body_str = body_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return body_bytes  # binary — don't touch
    rewritten = _CDN_PATH_REWRITE_RE.sub(
        lambda m: f'{m.group(1)}/cdn-cache/{host}{m.group(2)}{m.group(3)}',
        body_str,
    )
    return rewritten.encode("utf-8")


@app.get("/cdn-cache/{path:path}")
async def serve_cdn_cache(request: Request, path: str, _=Depends(require_login)):
    """Local cache proxy for whitelisted CDN libraries.

    Path: <host>/<remaining-url-path>, query string preserved.
    Cache key: SHA256 of full upstream URL (including query).
    JS responses get root-relative module paths rewritten so subimports
    flow back through us — necessary for esm.sh's bundle format.
    """
    import hashlib as _hashlib
    from fastapi.responses import Response as _Response

    if "/" not in path:
        host, rest = path, ""
    else:
        host, rest = path.split("/", 1)
    if host not in CDN_HOST_ALLOWLIST:
        raise HTTPException(status_code=400, detail=f"host not allowed: {host}")

    query = request.url.query or ""
    upstream_url = f"https://{host}/{rest}"
    if query:
        upstream_url = f"{upstream_url}?{query}"

    key = _hashlib.sha256(upstream_url.encode("utf-8")).hexdigest()
    cache_file = CDN_CACHE_DIR / key
    meta_file = CDN_CACHE_DIR / f"{key}.ct"

    # Cache hit
    if cache_file.exists() and meta_file.exists():
        try:
            content_type = meta_file.read_text(encoding="utf-8").strip()
        except Exception:
            content_type = "application/octet-stream"
        return _Response(content=cache_file.read_bytes(),
                         media_type=content_type or "application/octet-stream")

    # Cache miss — fetch upstream. SSRF prevention: don't follow redirects
    # blindly; resolve each hop manually so we can re-validate the target
    # host against the allowlist. A compromised or sloppily-configured CDN
    # could otherwise redirect to 127.0.0.1, metadata endpoints, or internal
    # services running on the same VPS. Hop cap = 5 (sane). 2026-05-13.
    try:
        import httpx as _httpx
        from urllib.parse import urljoin, urlparse

        current_url = upstream_url
        hops = 0
        async with _httpx.AsyncClient(timeout=CDN_FETCH_TIMEOUT) as client:
            while True:
                r = await client.get(current_url, follow_redirects=False)
                if r.status_code in (301, 302, 303, 307, 308):
                    if hops >= 5:
                        raise HTTPException(status_code=502,
                                            detail="cdn redirect chain too long")
                    location = r.headers.get("location", "")
                    if not location:
                        break
                    next_url = urljoin(current_url, location)
                    next_host = urlparse(next_url).hostname or ""
                    if next_host not in CDN_HOST_ALLOWLIST:
                        raise HTTPException(
                            status_code=502,
                            detail=f"cdn redirect to disallowed host: {next_host}",
                        )
                    current_url = next_url
                    hops += 1
                    continue
                break

        if r.status_code != 200:
            raise HTTPException(status_code=502,
                                detail=f"upstream {host} returned {r.status_code}")
        content = r.content
        content_type = r.headers.get("content-type", "application/octet-stream")

        # Rewrite root-relative module paths in JS responses so subimports
        # flow back through the proxy.
        if "javascript" in content_type.lower() or "ecmascript" in content_type.lower():
            content = _rewrite_cdn_paths(content, host)

        # Atomic write
        CDN_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_bytes(content)
        replace_with_retry(tmp, cache_file)
        meta_file.write_text(content_type, encoding="utf-8")
        return _Response(content=content, media_type=content_type)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"cdn fetch failed: {e}")


# Avatar assets (user/avatar/)
@app.get("/api/avatar/{filename}")
async def serve_avatar_asset(filename: str, _=Depends(require_login)):
    """Serve avatar files from user/avatar/."""
    avatar_dir = (paths.user("avatar")).resolve()
    file_path = (avatar_dir / filename).resolve()
    if not file_path.is_relative_to(avatar_dir) or not file_path.is_file():
        return JSONResponse({"error": "Not found"}, status_code=404)
    content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    return FileResponse(file_path, media_type=content_type)

# Workspace file serving — Claude Code project outputs
@app.get("/workspace/{project}/{path:path}")
async def serve_workspace(project: str, path: str, _=Depends(require_browser)):
    """Serve files from Claude Code workspace directories.
    A signed-in browser only: the folder is a plugin setting an API token can
    change, so a token could point it anywhere and read any file the app can
    (the cookie-signing secret among them)."""
    try:
        from core.plugin_loader import plugin_loader
        settings = plugin_loader.get_plugin_settings("claude-code") or {}
        ws_dir = settings.get('workspace_dir') or '~/claude-workspaces'    # an emptied box is the default, not the cwd
    except Exception:
        ws_dir = '~/claude-workspaces'
    # Real path containment, not string prefix — the same sibling-prefix bug
    # fixed in /plugin-web lived on here (verified live: %2e%2e reached a
    # sibling of the project dir; post-fix review 2026-08-05).
    try:
        # expandvars too, as the session's own resolver does (a workspace under %USERPROFILE%,
        # the Windows habit): without it the Open pill 404'd on a workspace that was there
        workspace_base = Path(os.path.expandvars(os.path.expanduser(str(ws_dir)))).resolve()
        project_dir = (workspace_base / project).resolve()
        if not project_dir.is_relative_to(workspace_base):
            return JSONResponse({"error": "Not found"}, status_code=404)
        file_path = (project_dir / path).resolve()
        if not file_path.is_relative_to(project_dir):
            return JSONResponse({"error": "Not found"}, status_code=404)
        if file_path.is_file():
            content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            return FileResponse(file_path, media_type=content_type)
    except (OSError, ValueError):
        pass
    return JSONResponse({"error": "Not found"}, status_code=404)

# Templates
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# =============================================================================
# SYSTEM INSTANCE (dependency injection)
# =============================================================================

_system: Optional[Any] = None
_restart_callback: Optional[callable] = None
_shutdown_callback: Optional[callable] = None


def set_system(system, restart_callback=None, shutdown_callback=None):
    """Set the VoiceChatSystem instance for route handlers."""
    global _system, _restart_callback, _shutdown_callback
    _system = system
    _restart_callback = restart_callback
    _shutdown_callback = shutdown_callback
    logger.info("System instance registered with FastAPI")


def get_system():
    """Dependency to get system instance."""
    if _system is None:
        raise HTTPException(status_code=503, detail="System not initialized")
    return _system


async def json_object(request: Request) -> dict:
    """The request's body as a JSON object, or 400. A route that goes on to
    `data.get(...)` or `data.pop(...)` answered a body that is a list, a string
    or not JSON at all with a 500 and a traceback in the log: the caller's
    mistake, told as ours."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="The body must be JSON.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="The body must be a JSON object.")
    return data


def get_restart_callback():
    """Get restart callback (for route modules that need it)."""
    return _restart_callback


def get_shutdown_callback():
    """Get shutdown callback (for route modules that need it)."""
    return _shutdown_callback


# =============================================================================
# REQUEST LOGGING
# =============================================================================

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log incoming requests; stamp the tab's session id into request context
    (core/request_context.py) so publishers can mark their events' origin."""
    from core.request_context import session_origin
    session_origin.set(request.headers.get('X-Session-ID'))
    logger.debug(f"REQ: {request.method} {request.url.path}")
    response = await call_next(request)
    if response.status_code >= 400 and not request.url.path.startswith('/static/'):
        logger.warning(f"RSP: {response.status_code} {request.method} {request.url.path}")
    return response


# =============================================================================
# SECURITY HEADERS
# =============================================================================

@app.middleware("http")
async def csrf_protection(request: Request, call_next):
    """Validate CSRF token on state-changing requests from browser sessions.

    The one rule: a logged-in session cookie needs the token. No header
    exempts it — a Bearer caller has no cookie, so it never lands here."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # Form-based endpoints handle their own CSRF
        if request.url.path not in ("/login", "/setup"):
            if request.session.get('logged_in'):
                csrf_header = request.headers.get('X-CSRF-Token')
                session_token = request.session.get('csrf_token')
                if not csrf_header or not session_token or csrf_header != session_token:
                    from starlette.responses import JSONResponse
                    return JSONResponse(status_code=403, content={"detail": "This page is out of date. Reload it and try again."})
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Add security headers to all responses."""
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-XSS-Protection'] = '1; mode=block'

    # Permissive CSP — defense in depth around the community-content surfaces.
    # 'unsafe-inline' on script-src and style-src is required because Sapphire's
    # templates use inline <script> and inline style="" attributes throughout
    # (see login.html, setup.html, index.html). Even with that allowance, the
    # CSP still blocks the high-impact attacks:
    #   - connect-src 'self' prevents any XSS from exfiltrating session cookie
    #     via fetch/XHR to an attacker domain
    #   - frame-ancestors 'none' blocks clickjacking
    #   - default-src 'self' blocks surprise external resource loads
    #
    # Allowed external script CDNs: esm.sh, jsdelivr, unpkg — the standard
    # ESM hosts plugin authors use to load runtime deps (e.g. avatar plugin
    # imports three.js from esm.sh). Plugins using exotic CDNs need to vendor
    # or use these.
    #
    # blob: in media-src is required for TTS playback — `URL.createObjectURL`
    # returns blob: URLs that <audio src> consumes. blob: in img-src covers
    # generated-image surfaces (image-gen plugin and similar).
    #
    # blob: in connect-src is required for three.js GLTFLoader to decode
    # embedded GLB textures: it extracts each image as a Blob, wraps it in
    # `URL.createObjectURL`, then `ImageBitmapLoader` calls `fetch(blobUrl)`
    # on it. Without `blob:` in connect-src, that fetch is silently
    # CSP-blocked, the texture never binds, and the avatar renders with
    # white surfaces (geometry + animation still work because the GLB
    # buffer load is XHR to same-origin /api/avatar/<file>). 2026-05-11.
    # blob: in worker-src is cheap insurance for any future loader that
    # spawns a worker from a blob (KTX2 transcoder, Draco mesh decoder,
    # basis-universal, etc.). blob: URLs are ephemeral and same-origin
    # by construction — no exfiltration risk added.
    #
    # 'wasm-unsafe-eval' lets a page compile WebAssembly (a Game Room emulator
    # core). It allows WASM only, never JS eval, and connect-src still pins
    # where any code may talk.
    #
    # Tightening to strict CSP requires cleaning up the inline handlers across
    # the codebase first — out of scope.
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://esm.sh https://cdn.jsdelivr.net https://unpkg.com; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https:; "
        "media-src 'self' blob:; "
        "frame-src https://www.youtube-nocookie.com; "
        "font-src 'self' data:; "
        "connect-src 'self' blob:; "
        "worker-src 'self' blob:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    # Static assets: cached 1hr, busted by ?v=BOOT_VERSION (changes every restart)
    # Import map in index.html ensures ALL JS modules get versioned URLs
    if request.url.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=3600'
    elif 'cache-control' not in response.headers:
        # API responses must never be cached — prevents stale fetch() after hard refresh
        # (Ctrl+Shift+R only bypasses cache for HTML, not JS fetch() calls)
        response.headers['Cache-Control'] = 'no-store'

    response.headers['Connection'] = 'keep-alive'
    return response


# Session middleware - added AFTER HTTP middleware so it's outermost (Starlette LIFO)
# Use a dedicated session secret file (not the password hash) so sessions survive
# password changes and are stable from first boot through setup completion.
def _get_session_secret():
    from core.setup import CONFIG_DIR
    secret_file = CONFIG_DIR / 'session_secret'
    if secret_file.exists():
        try:
            val = secret_file.read_text().strip()
            if val:  # Guard against empty/truncated file from crash
                return val
        except Exception:
            pass
    # Generate and persist a new secret (atomic write)
    secret = secrets.token_hex(32)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = secret_file.with_suffix('.tmp')
        tmp_path.write_text(secret)
        import sys
        if sys.platform != 'win32':
            import os as _os
            _os.chmod(tmp_path, 0o600)
        replace_with_retry(tmp_path, secret_file)
    except Exception:
        pass  # Falls back to ephemeral secret (session won't survive restart)
    return secret

app.add_middleware(
    SessionMiddleware,
    secret_key=_get_session_secret(),
    session_cookie="sapphire_session",
    max_age=30 * 24 * 60 * 60,  # 30 days
    same_site="lax",
    https_only=getattr(config, 'WEB_UI_SSL_ADHOC', False)
)


# =============================================================================
# PAGE ROUTES (HTML)
# =============================================================================

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")


def _no_cache_html(template: str, context: dict):
    """TemplateResponse with aggressive no-cache headers (bypass middleware issues)."""
    # Starlette 0.30+ requires request as first positional arg
    request = context.get("request")
    try:
        resp = templates.TemplateResponse(request, template, context=context)
    except TypeError:
        resp = templates.TemplateResponse(name=template, context=context)
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


def _default_theme():
    """Boot-fallback theme id from themes.json 'default' (was dead config —
    lifecycle #15). Template-stamped into the FOUC guard."""
    try:
        data = json.loads((STATIC_DIR / "themes" / "themes.json").read_text(encoding='utf-8'))
        d = data.get("default")
        if isinstance(d, str) and re.fullmatch(r'[a-z0-9_-]{1,50}', d):
            return d
    except Exception:
        pass
    return "dark"


@app.get("/")
async def index(request: Request, _=Depends(require_login)):
    """Main chat page."""
    csrf_token = generate_csrf_token(request)
    return _no_cache_html("index.html", {
        "request": request,
        "csrf_token": lambda: csrf_token,
        "v": BOOT_VERSION,
        "app_version": APP_VERSION,
        "managed": _is_managed(),
        "import_map": IMPORT_MAP,
        "default_theme": _default_theme(),
    })


@app.get("/setup")
async def setup_page(request: Request):
    """Initial password setup page."""
    if is_setup_complete():
        return RedirectResponse(url="/login", status_code=302)
    csrf_token = generate_csrf_token(request)
    return _no_cache_html("setup.html", {
        "request": request,
        "csrf_token": lambda: csrf_token
    })


@app.post("/setup")
async def setup_submit(request: Request):
    """Handle password setup form."""
    if is_setup_complete():
        return RedirectResponse(url="/login", status_code=302)

    # Rate limit
    client_ip = get_client_ip(request)
    if check_rate_limit(client_ip):
        return RedirectResponse(url="/setup?error=rate", status_code=302)

    form = await request.form()

    # CSRF check
    csrf_token = form.get('csrf_token')
    if not validate_csrf(request, csrf_token):
        logger.warning(f"CSRF validation failed on setup from {client_ip}")
        return RedirectResponse(url="/setup?error=csrf", status_code=302)

    password = form.get('password', '')
    confirm = form.get('confirm', '')

    if not password:
        return RedirectResponse(url="/setup?error=empty", status_code=302)
    if len(password) < 10:
        return RedirectResponse(url="/setup?error=short", status_code=302)
    if password != confirm:
        return RedirectResponse(url="/setup?error=mismatch", status_code=302)

    # Asked again, with nothing awaited between here and the write: a second
    # request that passed the check at the top while this one was reading its
    # form must not overwrite the password the first one just set.
    if is_setup_complete():
        return RedirectResponse(url="/login", status_code=302)
    if save_password_hash(password):
        logger.info("Password setup complete")
        return RedirectResponse(url="/login", status_code=302)
    else:
        logger.error("Failed to save password hash")
        return RedirectResponse(url="/setup?error=failed", status_code=302)


@app.get("/login")
async def login_page(request: Request, _=Depends(require_setup)):
    """Login page."""
    if request.session.get('logged_in'):
        return RedirectResponse(url="/", status_code=302)
    csrf_token = generate_csrf_token(request)
    return _no_cache_html("login.html", {
        "request": request,
        "csrf_token": lambda: csrf_token
    })


@app.post("/login")
async def login_submit(request: Request):
    """Handle login form."""
    if not is_setup_complete():
        return RedirectResponse(url="/setup", status_code=302)

    # Rate limit
    client_ip = get_client_ip(request)
    if check_rate_limit(client_ip):
        return RedirectResponse(url="/login?error=rate", status_code=302)

    form = await request.form()

    # CSRF check
    csrf_token = form.get('csrf_token')
    if not validate_csrf(request, csrf_token):
        logger.warning(f"CSRF validation failed from {client_ip}")
        return RedirectResponse(url="/login?error=csrf", status_code=302)

    password = form.get('password', '')
    password_hash = get_password_hash()

    if not password_hash:
        logger.error("No password hash configured")
        return RedirectResponse(url="/login?error=config", status_code=302)

    if verify_password(password, password_hash):
        # Rotate session state before promoting to authenticated. Prevents
        # session-fixation — a pre-login cookie an attacker could have planted
        # (LAN XSS on another localhost app, stale iframe, etc) gets cleared
        # before we stamp logged_in. 2026-04-22 M5 fix.
        request.session.clear()
        request.session['logged_in'] = True
        # Salt stamp: require_login accepts this cookie only while the live
        # hash still carries the same salt (password change / reset evicts
        # every other session). 2026-09-08.
        request.session['pw'] = password_hash[:29]
        request.session['username'] = getattr(config, 'AUTH_USERNAME', 'user')
        logger.info(f"Successful login from {client_ip}")
        return RedirectResponse(url="/", status_code=302)
    else:
        logger.warning(f"Failed login attempt from {client_ip}")
        return RedirectResponse(url="/login?error=invalid", status_code=302)


@app.post("/logout")
async def logout(request: Request, _=Depends(require_login)):
    """Logout endpoint."""
    username = request.session.get('username', 'unknown')
    request.session.clear()
    logger.info(f"Logout for {username}")
    return JSONResponse({"status": "success"})


from core.tts.utils import validate_voice as _validate_tts_voice, default_voice as _tts_default_voice


# SWITCH MEANS APPLY (2026-08-22): every runtime apply serializes here.
# Until now all six call sites sat inside async route handlers, so the event
# loop serialized them by accident; the on_switched hook also fires from the
# vault's idle-lock Timer thread and the stream-end worker, so the accident
# becomes a lock. RLock: reapply_if_active → _apply_chat_settings nesting is
# legal.
_apply_lock = threading.RLock()


def _apply_chat_settings(system, settings: dict):
    """Apply chat settings to the system (TTS, prompt, ability, state engine).
    Each section is isolated so one failure doesn't skip the rest.
    Serialized by _apply_lock (see above)."""
    with _apply_lock:
        _apply_chat_settings_unlocked(system, settings)


def apply_on_switch(system, name: str, settings: dict, gen: int):
    """ChatSessionManager.on_switched body — installed post-plugin-scan by
    sapphire.py. Takes the apply lock FIRST, then re-checks the store's
    switch generation: two switches racing (story entry fires two
    overlapping activates; an idle-lock eviction can land under a dropdown
    click) must apply in order or not at all — a stale apply would leave the
    store on chat B with the brain on chat A, the exact desync this hook
    exists to close. `settings` is the snapshot the store captured under its
    own lock; never re-read it here."""
    sm = system.llm_chat.session_manager
    with _apply_lock:
        if gen != getattr(sm, '_switch_gen', gen):
            logger.info(f"Switch apply for '{name}' superseded — skipped")
            return
        _apply_chat_settings_unlocked(system, settings)


def _apply_chat_settings_unlocked(system, settings: dict):
    # NO VOICE HERE (v3 rung 4-6d). This wrote the chat's voice, pitch and
    # speed onto the one shared TTS client, and every door that named no chat
    # (the open chat's own replies, the wake word, her speaking tools, the
    # test button, a chatless task) spoke in whatever was written last. Speech
    # reads the voice of the chat it belongs to now (core/tts: _own, the
    # pump's _producing), and the house voice when it belongs to none. The
    # engine is only told which voice is coming: Piper fetches one it lacks.
    try:
        if settings.get("voice"):
            system.tts.warm(_validate_tts_voice(settings["voice"]))
    except Exception as e:
        logger.error(f"Error warming the chat's voice: {e}")

    try:
        _apply_prompt_setting(system, settings)
    except Exception as e:
        logger.error(f"Error applying prompt settings: {e}")

    _apply_chat_settings_rest(system, settings)


def _apply_prompt_setting(system, settings: dict):
    """Opening a chat puts its outfit on the PERSON. That is all that is left
    of the prompt leg (v3 rung 4-6d): a chat's turn builds its prompt from the
    chat's saved settings (core/brain.py), and the pages and her tools read the
    chat. What stays is the person's own wardrobe (core/prompt_state.py): the
    pieces they last wore, which a chat on `default` renders (Krem's vote 1).

    - an ordinary chat is being put on: a PRIVATE outfit comes off (the
      pieces of a private or vault preset, and any timed mood over them: the
      factory outfit is worn until the chat's own preset, below, or the
      person dresses again), and no vault piece stays worn or timed from the
      private chat that was open before it. Krem 2026-12-09: "we wear the
      factory outfit". Before, the private outfit stayed on, and the person's
      own ordinary chat on `default` was refused until they dressed again;
    - the chat wears an assembled preset: its pieces go on (a preset that
      fails validation leaves the outfit as it was);
    - a monolith, or a prompt that is not there: the outfit is untouched.
      (The turn itself says when its chat's prompt is not there.)
    The pages are told to look again, as they always were."""
    if not (settings or {}).get('private_chat'):
        from core import prompt_state
        try:
            worn = prompts.get_prompt('default')
            if isinstance(worn, dict) and worn.get('privacy_required'):
                prompt_state.reset_to_defaults()
                prompt_state.clear_transients()
                logger.info("The private outfit came off: the chat now open is an ordinary one")
        except Exception as e:
            logger.warning(f"could not tell whether the worn outfit is private, it stays on: {e}")
        try:
            if prompt_state.drop_vault_pieces():
                logger.info("Vault pieces left the worn outfit: the chat now open is an ordinary one")
        except Exception as e:
            logger.warning(f"could not clear vault pieces from the worn outfit: {e}")
    if "prompt" not in (settings or {}):
        return
    prompt_name = settings["prompt"]
    if prompt_name in prompts.prompt_manager.full_scenario_presets():
        if prompts.apply_scenario(prompt_name):
            logger.info(f"Outfit put on: {prompt_name}")
        else:
            logger.error(f"Preset '{prompt_name}' failed to apply — the outfit worn is kept")
        if not (settings or {}).get('private_chat'):
            # ...and again AFTER it: putting the preset on wears every key it
            # lists, the vault's among them (the full view), which undid the
            # drop above for an ordinary chat on a preset with a vault piece
            # (Blue hunt, the P2 re-check). Their text never rendered there;
            # their names rode the outfit.
            try:
                from core import prompt_state
                prompt_state.drop_vault_pieces()
            except Exception as e:
                logger.warning(f"could not clear vault pieces after the outfit was put on: {e}")
    # Vault names and names a locked vault may hold stay off the bus (every
    # open tab receives it): the pages only need to know to look again.
    from core.brain import may_name
    said = '' if (prompts.is_vault_prompt(prompt_name) or not may_name(prompt_name)) else prompt_name
    publish(Events.PROMPT_CHANGED, {"name": said, "action": "loaded"},
            owner=acting.person() or acting.EVERYONE)       # put on THIS person's chat


def _apply_chat_settings_rest(system, settings: dict):
    # NO SCOPES HERE (v3 rung 4-6d). A scope is a context variable: one written
    # from a route, a timer or boot is gone with that request or thread, and no
    # turn ever read it. Each turn resets and applies its own chat's scopes at
    # its start (chat_streaming.py, continuity/execution_context.py). Written
    # here inside a turn (a plugin reload re-running the voice apply) it also
    # pointed a by-name turn's documents at the OPEN chat.
    # tests/test_turn_sets_its_own_scopes.py
    # NO SPICE HERE (v3 rung 4-6d). A chat's spice is its own: its line comes
    # from its own set when its turn runs (core/chat/turn_spice.py). This leg
    # rewrote a process-wide list of disabled categories from the chat's set,
    # and saved the spices file to disk, on every chat switch.

    # NO TOOLS HERE (v3 rung 4-6d). Nothing is "enabled" in the process any
    # more: a turn builds its tools from its chat's settings, and the pages read
    # the same build (core/brain.py). The pages are only told to look again.
    try:
        toolset_key = "toolset" if "toolset" in settings else "ability" if "ability" in settings else None
        if toolset_key:
            publish(Events.TOOLSET_CHANGED, {"name": settings[toolset_key]},
                    owner=acting.person() or acting.EVERYONE)       # this person's chat, their pages
    except Exception as e:
        logger.error(f"Error announcing the toolset: {e}")


def _persona_edited(system, name, changed):
    """A persona was edited while the open chat wears it: the fields the edit
    CHANGED are written to that chat and saved, then applied as any saved chat
    setting is. Nothing else of the persona is written: a field the person
    tuned by hand in the chat stays theirs, and a scope the edit did not touch
    is never restamped (a whole-persona stamp would turn off every scope the
    persona does not name).

    This applied the persona's WHOLE bundle to the process-wide state and
    saved nothing: the chat showed the edit until the next chat switch, then
    fell back to its saved copy. A turn builds from the chat's saved settings
    now (core/brain.py), so "shown, not saved" would be shown and not worn."""
    from core.chat.request_keys import from_a_request
    from core.chat.history import sealed_prompt_name
    # Privacy belongs to the chat and the name is already there: never from an edit.
    fields = {k: v for k, v in (from_a_request(dict(changed or {})) or {}).items()
              if k not in ('private_chat', 'persona')}
    if 'prompt' in fields and sealed_prompt_name(fields['prompt']):
        logger.info("Persona edit: its new prompt is asleep in the locked vault, not put on the open chat")
        fields.pop('prompt')
    if not fields:
        return
    sm = system.llm_chat.session_manager
    active = sm.get_active_chat_name()
    # expected_active: a vault eviction between the edit and this write must
    # refuse, never merge the fields into the landing chat (R5).
    if not sm.update_chat_settings(fields, expected_active=active):
        logger.warning(f"Persona '{name}' edited: the open chat changed meanwhile, nothing was written to it")
        return
    if not set(fields) <= {"motion", "background", "rag_context"}:      # the cosmetic keys need no re-apply
        _apply_chat_settings(system, sm.get_chat_settings())
    publish(Events.CHAT_SETTINGS_CHANGED, {"chat": active, "settings": fields, "origin": None})
    logger.info(f"Persona '{name}' edited: {sorted(fields)} written to the open chat wearing it")


def tools_changed(system, action=None):
    """Tell the pages that the tools of the chat on screen may have changed (a
    plugin came or went, a toolset was saved, she switched). Nothing is
    applied: the next turn builds its tools from the chat's settings, and the
    pages read the same build (core/brain.py). Never raises."""
    try:
        from core import brain
        shown = brain.tools_shown(system.llm_chat.function_manager, brain.open_brain(system.llm_chat))
        data = {"name": brain.toolset_setting(system.llm_chat.session_manager.get_chat_settings() or {}),
                "function_count": shown["function_count"]}
        if action:
            data["action"] = action
        # The name and the count are the chat on THIS person's screen: theirs.
        # A plugin that came or went is everyone's news: the others are told
        # to look again, with nobody's chat in it.
        me = acting.person()
        publish(Events.TOOLSET_CHANGED, data, owner=me or acting.EVERYONE)
        if me is not None and len(acting.people()) > 1:
            publish(Events.TOOLSET_CHANGED, {"action": action} if action else {})
    except Exception as e:
        logger.debug(f"tools_changed not announced: {e}")


def reapply_if_active(system, domain: str, name: str, changed=None):
    """Hot-reload a saveable thing into the active chat's runtime state.

    A persona is different (Krem's ruling, 2026-12-06): `changed` is the
    settings the edit CHANGED, and those fields are written into the open chat
    wearing it, saved (_persona_edited). The chat keeps everything the edit
    did not touch.

    When a user edits an assembled prompt that the active chat is wearing,
    the pieces the person wears (core/prompt_state.py) are put on again from
    the saved preset. The prompt TEXT has no runtime copy to refresh, and
    neither has a toolset: the next turn builds both from what was saved.
    The pages are told to look again.

    No-op when the active chat doesn't reference `name`. Wrapped in a broad
    try/except so a hot-reload failure never breaks the save response.

    Remmi/Zeebs field report 2026-04-23: editing an active toolset to add a
    newly-registered plugin tool looked like it worked (file saved) but the
    tool call returned "not currently available" until re-Activate. This
    makes the edit land on the first save, as users reasonably expect.
    """
    try:
        chat_settings = system.llm_chat.session_manager.get_chat_settings() or {}
        if chat_settings.get(domain) != name:
            return
        if domain == 'toolset':
            publish(Events.TOOLSET_CHANGED, {"name": name},
                    owner=acting.person() or acting.EVERYONE)       # the chat on this person's screen wears it
        elif domain == 'prompt':
            # Existence is "it is there", not "its content is truthy": the
            # 'blank' prompt is empty on purpose (2026-04-27 fix).
            if not isinstance(prompts.get_prompt(name), dict):
                return
            # An assembled preset: the pieces the person wears are a copy of
            # it, put on again from what was just saved (left on the OLD
            # pieces, `default` and her piece listing showed the edit undone).
            # A bad edit keeps the outfit as it was (C-5).
            if name in prompts.prompt_manager.full_scenario_presets():
                if not prompts.apply_scenario(name):
                    logger.error(f"Hot-reload: edited preset '{name}' failed "
                                 f"validation — the outfit worn is kept")
                    return
            publish(Events.PROMPT_CHANGED, {"name": name, "action": "reapplied"})
        elif domain == 'persona':
            _persona_edited(system, name, changed)
            return
        logger.info(f"Hot-reload: re-applied {domain} '{name}' to active chat")
    except Exception as e:
        logger.warning(f"Hot-reload {domain}='{name}' failed: {e}")


# =============================================================================
# ROUTE MODULES
# =============================================================================

from core.routes.chat import router as chat_router
from core.routes.tts import router as tts_router
from core.routes.settings import router as settings_router
from core.routes.content import router as content_router
from core.routes.knowledge import router as knowledge_router
from core.routes.decisions import router as decisions_router
from core.routes.system import router as system_router
from core.routes.plugins import router as plugins_router
from core.routes.media import router as media_router
from core.routes.perception import router as perception_router
from core.routes.agents import router as agents_router
from core.routes.docs import router as docs_router
from core.routes.store import router as store_router
from core.routes.dashboard import router as dashboard_router
from core.routes.videos import router as videos_router
from core.routes.backgrounds import router as backgrounds_router
from core.routes.fonts import router as fonts_router
from core.routes.conversation import router as conversation_router
from core.routes.vault import router as vault_router
from core.routes.devices import router as devices_router
from core.routes.wakeword import router as wakeword_router
from core.routes.ir import router as ir_router
from core.routes.mcp import router as mcp_router
from core.routes.rooms import router as rooms_router
from core.routes.commands import router as commands_router
from core.routes.worker_door import router as worker_door_router
from core.routes.notifications import router as notifications_router
from core.routes.setup import router as setup_router

app.include_router(chat_router)
app.include_router(notifications_router)
app.include_router(setup_router)
app.include_router(tts_router)
app.include_router(settings_router)
app.include_router(content_router)
app.include_router(knowledge_router)
app.include_router(decisions_router)
app.include_router(system_router)
app.include_router(plugins_router)
app.include_router(media_router)
app.include_router(perception_router)
app.include_router(agents_router)
app.include_router(docs_router)
app.include_router(store_router)
app.include_router(dashboard_router)
app.include_router(videos_router)
app.include_router(backgrounds_router)
app.include_router(fonts_router)
app.include_router(conversation_router)
app.include_router(vault_router)
app.include_router(devices_router)
app.include_router(wakeword_router)
app.include_router(ir_router)
app.include_router(mcp_router)
app.include_router(rooms_router)
app.include_router(commands_router)
app.include_router(worker_door_router)

