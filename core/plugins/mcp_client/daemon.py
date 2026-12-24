# core/plugins/mcp_client/daemon.py — MCP server lifecycle manager
#
# Connects to configured MCP servers, discovers tools, registers them
# with FunctionManager. Holds connections open for tool call proxying.

import asyncio
import logging
import re
import sys
import threading
from core import acting

logger = logging.getLogger(__name__)

# Module state
_loop: asyncio.AbstractEventLoop = None
_thread: threading.Thread = None
_servers: dict = {}       # {name: {config, bridge, tools, status}}
_tool_map: dict = {}      # {tool_name: server_name} — for routing calls
_raw_names: dict = {}     # {tool_name: the server's own name for it}, where the two differ
_plugin_loader = None
_stop_event = threading.Event()


def start(plugin_loader, settings):
    """Called by plugin_loader. Connect to all configured MCP servers."""
    global _loop, _thread, _plugin_loader

    _plugin_loader = plugin_loader
    server_configs = settings.get("servers", {})
    if not server_configs:
        logger.info("[MCP] No servers configured — daemon idle")
        return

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

def get_raw_name(tool_name):
    """The name the server knows the tool by (see _safe_name)."""
    return _raw_names.get(tool_name, tool_name)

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

    try:
        bridge = MCPBridge(config, _loop, name=name)
        await bridge.connect()
        tools = await bridge.list_tools()

        _servers[name] = {
            "config": config,
            "bridge": bridge,
            "tools": tools,
            "status": "connected",
        }
        _register_tools(name, tools)
        logger.info(f"[MCP] Connected: {name} ({len(tools)} tools)")

    except FileNotFoundError as e:
        _servers[name] = {"config": config, "bridge": None, "tools": [], "status": str(e)}
        logger.error(f"[MCP] {name}: {e}")
    except Exception as e:
        _servers[name] = {"config": config, "bridge": None, "tools": [], "status": f"error: {e}"}
        logger.error(f"[MCP] Failed to connect '{name}': {e}")


async def _disconnect_server(name):
    """Disconnect one server, unregister its tools."""
    server = _servers.pop(name, None)
    if server and server.get("bridge"):
        try:
            await server["bridge"].disconnect()
        except BaseException:
            pass
    _unregister_tools(name)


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


# What an MCP server sends is its own business; what goes to a model provider
# is not. One tool named "fs.read" or one schema with no type at the top and
# the provider answers 400 to EVERY turn that offers it, in every chat with
# the toolset. So a tool is made to fit here, or left out and said.

def _safe_name(raw) -> str:
    """The tool's name as every provider takes one: letters, digits, _ and -,
    64 at most. '' for a name with nothing usable in it."""
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', str(raw or ''))[:64]
    return safe if safe.strip('_-') else ''


def _clean_schema(schema) -> dict:
    """The tool's parameters as every provider takes them: an object at the
    top, and no $ref (each is replaced by what it points to, so $defs go).
    Raises ValueError for one that cannot be made to fit."""
    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}}
    defs = {}
    for key in ('definitions', '$defs'):
        if isinstance(schema.get(key), dict):
            defs.update(schema[key])

    def inline(node, seen=()):
        if isinstance(node, list):
            return [inline(n, seen) for n in node]
        if not isinstance(node, dict):
            return node
        ref = node.get('$ref')
        if isinstance(ref, str):
            key = ref.rsplit('/', 1)[-1]
            if not ref.startswith(('#/$defs/', '#/definitions/')) or key not in defs:
                raise ValueError(f"it points to '{ref[:60]}', which is not in it")
            if key in seen:
                return {}                       # a schema that holds itself: anything, from here down
            rest = {k: inline(v, seen) for k, v in node.items() if k != '$ref'}
            return {**inline(defs[key], seen + (key,)), **rest}
        return {k: inline(v, seen) for k, v in node.items() if k not in ('$defs', 'definitions', '$schema')}

    out = inline(schema)
    if any(k in out for k in ('oneOf', 'anyOf', 'allOf')):
        raise ValueError("its parameters are a choice of shapes at the top, which no provider takes")
    if out.get('type', 'object') != 'object':
        raise ValueError(f"its parameters are a {str(out.get('type'))[:20]}, not an object")
    if not isinstance(out.get('properties', {}), dict):
        raise ValueError("its properties are not a table")
    return {**out, 'type': 'object', 'properties': out.get('properties') or {}}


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
    skipped = []
    for t in mcp_tools:
        raw = t.get("name")
        safe = _safe_name(raw)
        try:
            if not safe:
                raise ValueError("its name has no letter or digit")
            if any(safe == made["function"]["name"] for made in sapphire_tools):
                raise ValueError(f"its name becomes '{safe}', which this server already has")
            params = _clean_schema(t.get("inputSchema"))
        except Exception as e:
            skipped.append(str(raw)[:64])
            logger.warning(f"[MCP] '{name}' offers the tool '{str(raw)[:64]}', left out: {e}")
            continue
        # Two servers with a tool of the same name: the first keeps it. The
        # map used to be overwritten here while FunctionManager kept the first
        # server's schema, so its calls were sent to the second server.
        owner = _tool_map.get(safe)
        if owner and owner != name:
            logger.warning(f"[MCP] '{name}' also offers '{safe}', which '{owner}' already "
                           f"provides - skipped (rename it on one server to use both)")
            continue
        sapphire_tools.append({
            "type": "function",
            **({"is_local": False} if far else {}),
            "function": {
                "name": safe,
                "description": t.get("description", ""),
                "parameters": params,
            }
        })
        _tool_map[safe] = name
        if safe != raw:
            _raw_names[safe] = raw
    if name in _servers:
        _servers[name]["skipped"] = skipped

    from plugins.mcp_client.tools.mcp_tools import execute
    fm.register_dynamic_tools(module_name, sapphire_tools, execute, plugin_name="mcp_client", emoji="\U0001F50C")


def _unregister_tools(name):
    """Remove a server's tools from FunctionManager."""
    module_name = f"mcp:{name}"
    fm = _plugin_loader._function_manager if _plugin_loader else None
    if fm:
        fm.unregister_dynamic_tools(module_name)

    to_remove = [t for t, s in _tool_map.items() if s == name]
    for t in to_remove:
        _tool_map.pop(t, None)
        _raw_names.pop(t, None)


async def reconnect_server_async(name):
    """Disconnect + reconnect + re-discover tools for one server."""
    old = _servers.get(name)
    config = old["config"] if old else None
    if not config:
        settings = _get_settings()
        config = settings.get("servers", {}).get(name)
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
