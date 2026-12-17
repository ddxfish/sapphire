# core/plugins/mcp_client/daemon.py — MCP server lifecycle manager
#
# Connects to configured MCP servers, discovers tools, registers them
# with FunctionManager. Holds connections open for tool call proxying.

import asyncio
import hashlib
import logging
import re
import sys
import threading
import time
from core import acting

logger = logging.getLogger(__name__)

# Module state
_loop: asyncio.AbstractEventLoop = None
_thread: threading.Thread = None
_servers: dict = {}       # {name: {config, bridge, tools, status}}
_tool_map: dict = {}      # {tool_name: server_name} — for routing calls
_plugin_loader = None
_stop_event = threading.Event()


def start(plugin_loader, settings):
    """Called by plugin_loader. Connect to all configured MCP servers."""
    global _loop, _thread, _plugin_loader

    _plugin_loader = plugin_loader
    server_configs = settings.get("servers", {})

    _stop_event.clear()
    # Windows: sapphire.py pins the Selector policy process-wide (Proactor's
    # socket-cleanup noise), but Selector loops have NO asyncio subprocess
    # support on Windows — stdio_client raised NotImplementedError for every
    # npx/uvx server. A Proactor loop in this daemon's own thread needs no
    # signal handling or child watcher; the global policy stays untouched.
    _loop = asyncio.ProactorEventLoop() if sys.platform == 'win32' else asyncio.new_event_loop()
    _thread = acting.house(target=_run_loop, args=(server_configs,), daemon=True, name="mcp-daemon")
    _thread.start()
    logger.info("[MCP] Daemon thread started")


def stop():
    """Disconnect all MCP servers. The loop runs its own cleanup first (each
    stdio child's context exits, so no npx/uvx server is orphaned holding our
    stderr); stopping the loop from outside is the last resort. Stopping it
    first abandoned _main() mid-way and leaked a child per reload (2026-10-16)."""
    global _loop, _thread
    _stop_event.set()

    if _thread and _thread.is_alive():
        _thread.join(timeout=8)
    if _thread and _thread.is_alive() and _loop and _loop.is_running():
        logger.warning("[MCP] daemon did not finish its own cleanup in time; stopping the loop")
        _loop.call_soon_threadsafe(_loop.stop)
        _thread.join(timeout=3)

    _loop = None
    _thread = None
    logger.info("[MCP] Daemon stopped")


# -- Accessors for routes/tools --

def get_server(name):
    return _servers.get(name)

def get_all_servers():
    return dict(_servers)

def get_tool_server(tool_name):
    return _tool_map.get(tool_name)

def get_loop():
    return _loop


# -- Internal --

def _run_loop(server_configs):
    """Main daemon thread — single long-running coroutine."""
    asyncio.set_event_loop(_loop)

    async def _main():
        # Connect all configured servers
        for name, config in server_configs.items():
            if _stop_event.is_set():
                return
            if config.get("enabled", True):
                await _connect_server(name, config)

        # Hold the loop open — stop_event triggers exit
        while not _stop_event.is_set():
            await asyncio.sleep(1)
            if not _stop_event.is_set():
                await asyncio.gather(*(_maintain(name, server) for name, server in list(_servers.items())
                                       if server.get("auth")))

        # Clean up
        for name in list(_servers):
            await _disconnect_server(name)

    try:
        _loop.run_until_complete(_main())
    except BaseException as e:
        if not _stop_event.is_set():
            logger.error(f"[MCP] Daemon loop error: {e}")
    finally:
        # Final cleanup for any remaining async generators
        try:
            _loop.run_until_complete(_loop.shutdown_asyncgens())
        except BaseException:
            pass


async def _connect_server(name, config):
    """Connect to one MCP server, discover tools, register them."""
    from plugins.mcp_client.mcp_bridge import MCPBridge

    server = {"config": config, "bridge": None, "tools": [], "status": "connecting"}
    _servers[name] = server
    bridge = None
    try:
        bridge = MCPBridge(config, _loop)
        if config.get("auth") in ("oauth", "client_credentials"):
            from plugins.mcp_client.oauth import Bearer
            server["auth"] = bridge.auth = Bearer(name, config)
            await asyncio.to_thread(bridge.auth.current)
        await bridge.connect()
        tools = await bridge.list_tools()
        if _servers.get(name) is not server:
            await bridge.disconnect()
            return
        server.update(bridge=bridge, tools=tools, status="connected")
        _register_tools(name, tools)
        logger.info(f"[MCP] Connected: {name} ({len(tools)} tools)")
    except Exception as exc:
        if bridge:
            await bridge.disconnect()
        if config.get("auth") in ("oauth", "client_credentials"):
            status = (bridge and bridge.auth and bridge.auth.problem) or "MCP connection failed. Check URL, SDK and permissions."
        else:
            status = str(exc) if isinstance(exc, FileNotFoundError) else f"error: {exc}"
        server.update(bridge=None, tools=[], status=status)
        logger.error(f"[MCP] Failed to connect '{name}': {status}")


async def _maintain(name, server):
    """Renew while idle. Retry transient outages even when startup was offline."""
    from plugins.mcp_client.oauth import RETRY
    auth = server["auth"]
    if server["status"] == "connecting":
        return
    if auth.renew_time and auth.renew_time <= time.time():
        try:
            await asyncio.to_thread(auth.current)
        except Exception:
            pass  # current records a safe problem and retry deadline
    if _servers.get(name) is not server:
        return
    bridge = server["bridge"]
    if auth.problem or (bridge and not bridge.connected):
        server["status"] = auth.problem or "Disconnected. Reconnect to try again."
        if bridge:
            _unregister_tools(name)
            server.update(bridge=None, tools=[])
            await bridge.disconnect()
    elif not bridge and server["status"] == RETRY:
        await _connect_server(name, server["config"])


async def _disconnect_server(name):
    """Disconnect one server, unregister its tools."""
    server = _servers.pop(name, None)
    _unregister_tools(name)
    if server and server.get("bridge"):
        try:
            await server["bridge"].disconnect()
        except BaseException:
            pass


def _far_server(config) -> bool:
    """Is this server at an address off this machine and its network? A stdio
    server has no address. An address that cannot be judged counts as far."""
    if (config.get("type") or "stdio") == "stdio":
        return False
    try:
        from core.chat.llm_providers.openai_compat import near_host
        return not near_host(config.get("url") or "")
    except Exception:
        return True


def _register_tools(name, mcp_tools):
    """Convert MCP tool defs to Sapphire format, register with FunctionManager."""
    fm = _plugin_loader._function_manager if _plugin_loader else None
    if not fm:
        logger.warning(f"[MCP] No FunctionManager — cannot register tools for {name}")
        return

    module_name = f"mcp:{name}"
    sapphire_tools = []
    # A server reached at an address off this machine and its network is the
    # network, and says so: its tools are refused in a private chat. Before,
    # every MCP tool was "unflagged", so the Settings > Privacy opt-in meant
    # for local hardware also let a remote server's tools run there (bug hunt
    # 2026-11-26). A stdio process or a near address stays unflagged: what it
    # does with the words is not knowable from here, and the opt-in decides.
    far = _far_server((_servers.get(name) or {}).get('config') or {})
    server = _servers.get(name) or {}
    for t in mcp_tools:
        if server.get("auth"):
            # The same service may be signed into two different accounts.
            raw = f"{name}__{t['name']}"
            alias = re.sub(r"[^a-zA-Z0-9_-]", "_", raw)
            if len(alias) > 64 or alias != raw:
                alias = alias[:51] + "_" + hashlib.sha256(raw.encode()).hexdigest()[:12]
            server.setdefault("remote_names", {})[alias] = t["name"]
            t["name"] = alias
        # Two servers with a tool of the same name: the first keeps it. The
        # map used to be overwritten here while FunctionManager kept the first
        # server's schema, so its calls were sent to the second server.
        owner = _tool_map.get(t["name"])
        if owner and owner != name:
            logger.warning(f"[MCP] '{name}' also offers '{t['name']}', which '{owner}' already "
                           f"provides - skipped (rename it on one server to use both)")
            continue
        sapphire_tools.append({
            "type": "function",
            **({"is_local": False} if far else {}),
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
            }
        })
        _tool_map[t["name"]] = name

    from plugins.mcp_client.tools.mcp_tools import execute
    fm.register_dynamic_tools(module_name, sapphire_tools, execute, plugin_name="mcp_client", emoji="\U0001F50C")
    if sapphire_tools:
        _tools_changed()


def _tools_changed():
    """Refresh open pages after discovery, even if consent ran in a different tab."""
    if _stop_event.is_set():
        return
    try:
        from core.event_bus import Events, publish
        publish(Events.TOOLSET_CHANGED, {"action": "mcp_tools_changed"}, owner=acting.EVERYONE)
    except Exception:
        logger.debug("[MCP] Could not announce tool changes", exc_info=True)


def _unregister_tools(name):
    """Remove a server's tools from FunctionManager."""
    module_name = f"mcp:{name}"
    fm = _plugin_loader._function_manager if _plugin_loader else None
    if fm:
        fm.unregister_dynamic_tools(module_name)

    to_remove = [t for t, s in _tool_map.items() if s == name]
    for t in to_remove:
        _tool_map.pop(t, None)
    if to_remove:
        _tools_changed()


async def reconnect_server_async(name):
    """Disconnect + reconnect + re-discover tools for one server."""
    config = _get_settings().get("servers", {}).get(name)
    if not config and name in _servers and not _servers[name].get("auth"):
        config = _servers[name]["config"]
    if not config:
        logger.error(f"[MCP] Cannot reconnect '{name}' — no config found")
        return
    await _disconnect_server(name)
    await _connect_server(name, config)


def reconnect_server(name):
    """Sync wrapper for reconnect."""
    if _loop and _loop.is_running():
        future = asyncio.run_coroutine_threadsafe(reconnect_server_async(name), _loop)
        future.result(timeout=30)


def add_and_connect(name, config):
    """Add a new server and connect immediately."""
    if _loop and _loop.is_running():
        future = asyncio.run_coroutine_threadsafe(_connect_server(name, config), _loop)
        future.result(timeout=30)
    else:
        start(_plugin_loader, {"servers": {name: config}})


def disconnect_and_remove(name):
    """Disconnect and remove a server."""
    if _loop and _loop.is_running():
        future = asyncio.run_coroutine_threadsafe(_disconnect_server(name), _loop)
        future.result(timeout=10)
    else:
        _servers.pop(name, None)
        _unregister_tools(name)


def _get_settings():
    if _plugin_loader:
        return _plugin_loader.get_plugin_settings("mcp_client") or {}
    return {}
