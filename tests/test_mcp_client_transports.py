"""MCP Client compatibility tests using real SDK sessions and a local HTTP peer."""
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from core import paths, acting
from plugins.mcp_client import daemon
from plugins.mcp_client.routes import servers
from test_function_manager import _bare


class MCPHandler(BaseHTTPRequestHandler):
    """Stateless Streamable HTTP. No credentials, URLs or request bodies in logs."""

    def log_message(self, *args):
        pass

    def reply(self, status, body=None, **headers):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(405)

    def do_POST(self):
        if self.path != "/mcp":
            return self.reply(404)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = req["method"]
        auth = self.headers.get("Authorization")
        self.server.seen.append((method, auth))
        if auth != self.server.bearer:
            return self.reply(401, {"error": "unauthorized"},
                              **{"WWW-Authenticate": 'Bearer error="invalid_token"'})
        if method == "initialize":
            result = {"protocolVersion": req["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fixture", "version": "1"}}
        elif method == "notifications/initialized":
            return self.reply(202)
        elif method == "tools/list":
            result = {"tools": [{"name": "double", "description": "Double a number",
                                 "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}}}}]}
        elif method == "tools/call" and req["params"]["name"] == "double":
            number = req["params"]["arguments"]["x"]
            result = {"content": [{"type": "text", "text": str(2 * number)}]}
        else:
            return self.reply(400)
        self.reply(200, {"jsonrpc": "2.0", "id": req["id"], "result": result})


@contextmanager
def http_peer(handler=MCPHandler, bearer=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as peer:
        peer.root = f"http://127.0.0.1:{peer.server_port}"
        peer.url = peer.root + "/mcp"
        peer.seen = []
        peer.bearer = bearer
        thread = threading.Thread(target=peer.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield peer
        finally:
            peer.shutdown()
            thread.join(2)


def wait_for(predicate):
    end = time.monotonic() + 12
    while not predicate() and time.monotonic() < end:
        time.sleep(.02)
    assert predicate(), "MCP daemon did not reach the expected state"


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings_file = tmp_path / "webui/plugins/mcp_client.json"
    settings_file.parent.mkdir(parents=True)
    def settings(*args):
        return json.loads(settings_file.read_text()) if settings_file.exists() else {}
    monkeypatch.setattr(paths, "user", lambda *parts, **kw: tmp_path.joinpath(*parts))
    monkeypatch.setattr(servers, "_get_settings", settings)
    manager = _bare()
    manager._log_tool_call = lambda *a, **kw: None
    manager._get_plugin_settings_for = lambda name: {}
    loader = SimpleNamespace(_function_manager=manager, get_plugin_settings=settings)
    for key, value in dict(_servers={}, _tool_map={}, _loop=None, _thread=None, _plugin_loader=None,
                           _stop_event=threading.Event()).items():
        monkeypatch.setattr(daemon, key, value)
    # A disabled connection starts the real loop without connecting to a third party.
    daemon.start(loader, {"servers": {"disabled": {"enabled": False}}})
    wait_for(lambda: daemon.get_loop() and daemon.get_loop().is_running())
    try:
        with acting.as_(acting.ONE, "MCP test"):
            yield SimpleNamespace(fm=manager, settings=settings, loader=loader, path=settings_file)
    finally:
        daemon.stop()


def invoke(client, name, args, module="test"):
    offered = client.fm.resolve_tools("mcp:" + module, mode="assembled") or []
    allowed = {tool["function"]["name"] for tool in offered}
    assert name in allowed
    assert client.fm.resolve_tools("none") is None
    return client.fm.execute_function(name, args, allowed_tools=allowed, with_success=True)


@pytest.mark.parametrize("key", ["", "synthetic-bearer"])
def test_http_add_list_invoke_reconnect_remove(client, key):
    expected = f"Bearer {key}" if key else None
    with http_peer(bearer=expected) as peer:
        body = dict(type="http", name="Test", url=peer.url, api_key=key)
        assert servers.add_server(body=body)["status"] == "connected"
        assert servers.add_server(body=body).get("error")
        cfg = client.settings()["servers"]["test"]
        assert cfg["headers"] == ({"Authorization": expected} if key else {})
        listing = asyncio.run(servers.list_servers())
        assert listing["servers"][0]["tool_count"] == 1
        assert "synthetic-bearer" not in str(listing)
        assert asyncio.run(servers.get_server_tools(name="test"))["tools"][0]["name"] == "double"
        assert invoke(client, "double", {"x": 21}) == ("42", True)
        assert not client.fm.execute_function("double", {"x": 5}, allowed_tools=[], with_success=True)[1]
        assert servers.reconnect_server(name="test")["status"] == "connected"
        assert invoke(client, "double", {"x": 6}) == ("12", True)
        assert sum(m == "initialize" for m, _ in peer.seen) == 2
        assert sum(m == "tools/call" for m, _ in peer.seen) == 2
        assert all(auth == expected for _, auth in peer.seen)
        assert servers.remove_server(name="test")["status"] == "removed"
        assert not client.settings()["servers"]
        assert "double" not in client.fm.execution_map and not daemon.get_tool_server("double")


def test_bad_bearer_never_registers_tools(client):
    with http_peer(bearer="Bearer correct") as peer:
        result = servers.add_server(body=dict(type="http", name="test", url=peer.url, api_key="wrong-key"))
        assert result["status"] != "connected" and peer.seen == [("initialize", "Bearer wrong-key")]
        assert not client.fm.execution_map
        assert "wrong-key" not in str(asyncio.run(servers.list_servers()))


def test_stdio_bundled_server_through_toolset(client):
    script = Path(daemon.__file__).with_name("test_server.py")
    result = servers.add_server(body=dict(type="stdio", name="test", command=sys.executable,
                                          args=[str(script)], env="EXAMPLE=ok"))
    assert result["status"] == "connected" and result["tool_count"] == 3
    assert invoke(client, "add", {"a": 10, "b": 32}) == ("42", True)
    assert invoke(client, "reverse_text", {"text": "abc"}) == ("cba", True)
    assert servers.remove_server(name="test")["status"] == "removed"
    assert not client.fm.execution_map
