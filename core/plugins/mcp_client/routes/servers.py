# core/plugins/mcp_client/routes/servers.py — MCP server management endpoints

import json
import logging
import secrets
from core import paths

logger = logging.getLogger(__name__)


def _get_settings():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_settings("mcp_client") or {}


import threading as _threading
from core.fs_utils import replace_with_retry
_save_lock = _threading.Lock()


def _update_servers(mutator):
    """Atomic read-modify-write for the 'servers' key in mcp_client.json.

    mutator(current_servers) -> new_servers. Holds a per-file lock across the
    full span so concurrent add_server / remove_server calls can't clobber
    each other (sibling family of the MCP save-destroys-servers bug). Unique
    tmp suffix prevents cross-writer .tmp truncation.
    """
    from pathlib import Path
    import os as _os
    from core.paths import PROJECT_ROOT
    settings_path = paths.user("webui", "plugins", "mcp_client.json")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    # The lock every writer of this file holds (the settings page's save and the
    # boot-time move of a secret take it too): a lock of this module's own let
    # the page's save and an add_server write over each other. An unreadable
    # file raises and is never rewritten as only `servers` (hunt, pass 3).
    from core import plugin_settings
    with plugin_settings.lock('mcp_client'):
        existing = plugin_settings.read_for_write(settings_path, 'mcp_client')
        existing["servers"] = mutator(existing.get("servers", {}))
        tmp_path = settings_path.with_suffix(f'.tmp.{_os.getpid()}.{id(existing):x}')
        try:
            tmp_path.write_text(json.dumps(existing, indent=2), encoding='utf-8')
            replace_with_retry(tmp_path, settings_path)
        finally:
            if tmp_path.exists():
                try: tmp_path.unlink()
                except Exception: pass


def _save_servers(servers):
    """Compatibility shim for callers that already have the full new dict.
    NEW callers should use _update_servers(mutator) for atomic RMW."""
    _update_servers(lambda _old: servers)


async def list_servers(**kwargs):
    """GET /api/plugin/mcp_client/servers — list all servers with status."""
    from plugins.mcp_client.daemon import get_all_servers

    settings = _get_settings()
    configured = settings.get("servers", {})
    live = get_all_servers()

    servers = []
    for name, config in configured.items():
        live_info = live.get(name, {})
        servers.append({
            "name": name,
            "type": config.get("type", "stdio"),
            "command": config.get("command", ""),
            "url": config.get("url", ""),
            "auth": config.get("auth", "bearer" if config.get("headers") else "none"),
            "status": live_info.get("status", "Sign in required" if config.get("oauth_id") else "disconnected"),
            "tool_count": len(live_info.get("tools", [])),
            "enabled": config.get("enabled", True),
        })

    return {"servers": servers}


def add_server(**kwargs):
    """POST /api/plugin/mcp_client/servers — add and connect a new server.
    add/remove/reconnect are plain def ON PURPOSE: they wait up to 30 s on the
    MCP loop (npx cold start). The dispatcher threads sync handlers; async here
    froze the whole UI and dropped every WebSocket past the 20 s keepalive."""
    body = kwargs.get("body", {})
    name = body.get("name", "").strip()
    server_type = body.get("type", "stdio")

    if not name:
        return {"error": "Server name required"}

    # Sanitize name
    name = "".join(c for c in name if c.isalnum() or c in "-_").lower()
    if not name:
        return {"error": "Invalid server name"}

    settings = _get_settings()
    servers = settings.get("servers", {})
    if name in servers:
        return {"error": f"Server '{name}' already exists"}

    mode = body.get("auth")
    if mode and (server_type != "http" or mode not in ("oauth", "client_credentials", "none", "bearer")):
        return {"error": "Unsupported authentication method for this transport"}

    if server_type == "stdio":
        command = body.get("command", "").strip()
        args = body.get("args", [])
        env_str = body.get("env", "").strip()

        if not command:
            return {"error": "Command required for stdio server"}

        # Parse args from string if needed
        if isinstance(args, str):
            args = args.split() if args.strip() else []

        # Parse env from "KEY=value,KEY2=value2" format
        env = None
        if env_str:
            env = {}
            for pair in env_str.split(","):
                pair = pair.strip()
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    env[k.strip()] = v.strip()

        config = {
            "type": "stdio",
            "command": command,
            "args": args,
            "env": env,
            "enabled": True,
        }
    elif server_type == "http":
        url = body.get("url", "").strip()
        api_key = body.get("api_key", "").strip()

        if not url:
            return {"error": "URL required for HTTP server"}

        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        config = {
            "type": "http",
            "url": url,
            "headers": headers,
            "enabled": True,
        }
        if mode in ("oauth", "client_credentials"):
            from plugins.mcp_client import oauth
            if api_key:
                return {"error": "Choose either a fixed API key or OAuth."}
            try:
                url = oauth._url(url)
            except oauth.AuthError as exc:
                return {"error": str(exc)}
            config = dict(type="http", url=url, auth=mode, oauth_id=secrets.token_hex(16), enabled=True)
    else:
        return {"error": f"Unknown server type: {server_type}"}

    # Save config — atomic RMW so concurrent add_server calls don't clobber each other
    def _add(srvs):
        srvs = dict(srvs or {})
        if name in srvs:
            raise ValueError(f"Server '{name}' already exists")
        srvs[name] = config
        return srvs
    try:
        _update_servers(_add)
    except Exception as e:
        return {"error": str(e)}

    if config.get("oauth_id"):
        return {"name": name, "status": "Sign in required", "tool_count": 0}

    # Connect
    try:
        from plugins.mcp_client.daemon import add_and_connect
        add_and_connect(name, config)
        from plugins.mcp_client.daemon import get_server
        server = get_server(name)
        status = server.get("status", "unknown") if server else "unknown"
        tool_count = len(server.get("tools", [])) if server else 0
        return {"status": status, "name": name, "tool_count": tool_count}
    except Exception as e:
        return {"status": "error", "name": name, "error": str(e)}


def remove_server(**kwargs):
    """DELETE /api/plugin/mcp_client/servers/{name} — disconnect and remove."""
    from plugins.mcp_client.daemon import connection_lock
    with connection_lock(kwargs.get("name", "")):
        return _remove_server(**kwargs)


def _remove_server(**kwargs):
    name = kwargs.get("name", "")
    if not name:
        return {"error": "Server name required"}

    config = _get_settings().get("servers", {}).get(name, {})
    if config.get("oauth_id"):
        # Preserve token-based management of legacy connections. Removing
        # an OAuth connection also deletes credentials, just like sign-out.
        from core.auth import token_caller
        from fastapi import HTTPException
        request = kwargs.get("request")
        if request is not None and token_caller(request):
            raise HTTPException(status_code=403, detail="Removing an OAuth connection requires a signed-in browser.")
        result = sign_out(name=name)
        if result.get("error"):
            return result
    else:
        try:
            from plugins.mcp_client.daemon import disconnect_and_remove
            disconnect_and_remove(name)
        except Exception as e:
            logger.warning(f"[MCP] Error disconnecting '{name}': {e}")

    # Remove from config — atomic RMW
    def _remove(srvs):
        srvs = dict(srvs or {})
        if srvs.get(name, {}) != config:
            raise ValueError("Connection changed during removal. Reload the server list.")
        from plugins.mcp_client.daemon import forget_catalog
        forget_catalog(name)
        srvs.pop(name, None)
        return srvs
    try:
        _update_servers(_remove)
    except Exception as e:
        return {"error": f"'{name}' was disconnected but is still in the settings file: {e}"}

    return {"status": "removed", "name": name}


def reconnect_server(**kwargs):
    """POST /api/plugin/mcp_client/servers/{name}/reconnect — re-discover tools."""
    from plugins.mcp_client.daemon import connection_lock
    with connection_lock(kwargs.get("name", "")):
        return _reconnect_server(**kwargs)


def _reconnect_server(**kwargs):
    name = kwargs.get("name", "")
    if not name:
        return {"error": "Server name required"}

    try:
        config = _get_settings().get("servers", {}).get(name)
        if not config or not config.get("enabled", True):
            return {"error": "Choose an enabled MCP server."}
        from plugins.mcp_client.daemon import reconnect_server as _reconnect
        _reconnect(name)
        from plugins.mcp_client.daemon import get_server
        server = get_server(name)
        status = server.get("status", "unknown") if server else "error"
        tool_count = len(server.get("tools", [])) if server else 0
        return {"status": status, "name": name, "tool_count": tool_count}
    except Exception as e:
        return {"status": "error", "name": name, "error": str(e)}


async def get_server_tools(**kwargs):
    """GET /api/plugin/mcp_client/servers/{name}/tools — cached tool list."""
    name = kwargs.get("name", "")
    if not name:
        return {"error": "Server name required"}

    from plugins.mcp_client.daemon import get_server
    server = get_server(name)
    if not server:
        return {"tools": [], "error": f"Server '{name}' not found"}

    tools = server.get("tools", [])
    return {"tools": [{"name": t["name"], "description": t.get("description", "")} for t in tools]}


def _connect_authorized(name, config):
    from plugins.mcp_client import daemon
    with daemon.connection_lock(name):
        if _get_settings().get("servers", {}).get(name) != config:
            return {"error": "Connection changed during sign-in."}
        daemon.disconnect_and_remove(name)
        daemon.add_and_connect(name, config)
        server = daemon.get_server(name) or {}
    return {"status": server.get("status", "connecting"), "tool_count": len(server.get("tools", []))}


def start_oauth(name, body, request, **kwargs):
    from plugins.mcp_client import oauth
    config = _get_settings().get("servers", {}).get(name, {})
    if not config.get("oauth_id") or not config.get("enabled", True):
        return {"error": "Choose an enabled OAuth connection."}
    try:
        url = oauth.begin(name, config, body, request)
        if _get_settings().get("servers", {}).get(name) != config:
            oauth.forget(name, config)
            return {"error": "Connection changed during sign-in."}
        if url:
            return {"authorization_url": url}
        return _connect_authorized(name, config)
    except oauth.AuthError as exc:
        return {"error": str(exc)}
    except Exception:
        return {"error": oauth.RETRY}


def oauth_callback(request, **kwargs):
    from starlette.responses import HTMLResponse
    from plugins.mcp_client import oauth
    try:
        name, config = oauth.complete(request, _get_settings)
        result = _connect_authorized(name, config)
        message = ("Connected. You can close this tab and return to Sapphire."
                   if result.get("status") == "connected" else
                   "Sign-in completed. Check the connection in Sapphire and try reconnecting.")
        status = 200
    except oauth.AuthError as exc:
        message, status = str(exc), 400
    except Exception:
        message, status = oauth.RETRY, 503
    from html import escape
    return HTMLResponse('<meta name="viewport" content="width=device-width"><title>Sapphire MCP</title>'
                        '<h1>Sapphire MCP</h1><p>' + escape(message) + '</p>', status_code=status,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"})


def sign_out(name, **kwargs):
    from plugins.mcp_client import daemon, oauth
    config = _get_settings().get("servers", {}).get(name, {})
    if not config.get("oauth_id"):
        return {"error": "Choose an OAuth connection."}
    try:
        with daemon.connection_lock(name):
            oauth.forget(name, config)
            daemon.disconnect_and_remove(name)
        return {"status": oauth.SIGN_IN}
    except oauth.AuthError as exc:
        return {"error": str(exc)}
    except Exception:
        return {"error": "Could not finish sign-out. Retry or check the credential store."}
