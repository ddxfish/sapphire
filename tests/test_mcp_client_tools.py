# tests/test_mcp_client_tools.py - what an MCP server's tools become before a model provider sees them
# (core/plugins/mcp_client/daemon.py), and the server's stderr log (mcp_bridge.py). No server is started
# and nothing under user/ is touched.
from unittest.mock import patch

import pytest

from plugins.mcp_client import daemon, mcp_bridge
from plugins.mcp_client.tools import mcp_tools


class _FM:
    def __init__(self):
        self.got = {}

    def register_dynamic_tools(self, module, tools, executor, plugin_name='', emoji=''):
        self.got[module] = tools

    def unregister_dynamic_tools(self, module):
        self.got.pop(module, None)


class _Loader:
    def __init__(self):
        self._function_manager = _FM()


@pytest.fixture
def mcp():
    loader = _Loader()
    with patch.object(daemon, '_plugin_loader', loader), patch.dict(daemon._servers, clear=True), \
            patch.dict(daemon._tool_map, clear=True), patch.dict(daemon._raw_names, clear=True):
        yield loader._function_manager


def _names(fm, server='files'):
    return [t['function']['name'] for t in fm.got.get(f'mcp:{server}', [])]


@pytest.mark.parametrize('raw, safe', [
    ('read_file', 'read_file'), ('fs.read', 'fs_read'), ('files/list all', 'files_list_all'),
    ('x' * 80, 'x' * 64), ('..', ''), ('', ''), (None, ''), ('日本', '')])
def test_a_tool_name_is_made_to_fit_every_provider(raw, safe):
    assert daemon._safe_name(raw) == safe


def test_a_schema_gets_an_object_at_the_top_and_loses_its_refs():
    assert daemon._clean_schema(None) == daemon._clean_schema({}) == {'type': 'object', 'properties': {}}
    assert daemon._clean_schema({'properties': {'a': {'type': 'string'}}, 'required': ['a']}) == \
        {'type': 'object', 'properties': {'a': {'type': 'string'}}, 'required': ['a']}
    made = daemon._clean_schema({
        '$schema': 'http://json-schema.org/draft-07/schema#', 'type': 'object',
        'properties': {'where': {'$ref': '#/$defs/Place', 'description': 'the place'},
                       'many': {'type': 'array', 'items': {'$ref': '#/definitions/Old'}}},
        '$defs': {'Place': {'type': 'object', 'properties': {'in': {'$ref': '#/$defs/Place'}, 'n': {'type': 'integer'}}}},
        'definitions': {'Old': {'type': 'string'}}})
    assert made == {'type': 'object', 'properties': {
        'where': {'type': 'object', 'description': 'the place',
                  'properties': {'in': {}, 'n': {'type': 'integer'}}},      # a schema that holds itself: anything
        'many': {'type': 'array', 'items': {'type': 'string'}}}}
    assert '$ref' not in str(made) and '$defs' not in str(made)


@pytest.mark.parametrize('bad', [
    {'oneOf': [{'type': 'object'}, {'type': 'object'}]}, {'type': 'string'}, {'type': ['object', 'null']},
    {'type': 'object', 'properties': []}, {'type': 'object', 'properties': {'a': {'$ref': '#/$defs/Gone'}}},
    {'type': 'object', 'properties': {'a': {'$ref': 'https://example.com/s.json'}}}])
def test_a_schema_that_cannot_be_made_to_fit_is_refused(bad):
    with pytest.raises(ValueError):
        daemon._clean_schema(bad)


def test_one_bad_tool_is_left_out_and_the_rest_are_offered(mcp):
    """One name or schema a provider refuses used to end every turn that offered the toolset with a 400."""
    daemon._servers['files'] = {'config': {}, 'tools': []}
    daemon._register_tools('files', [
        {'name': 'read_file', 'description': 'Read', 'inputSchema': {'type': 'object', 'properties': {}}},
        {'name': 'fs.read', 'inputSchema': {'properties': {'p': {'type': 'string'}}}},
        {'name': 'fs/read', 'inputSchema': {}},                                 # becomes fs_read too: taken
        {'name': 'pick', 'inputSchema': {'anyOf': [{'type': 'object'}]}},
        {'name': '...', 'inputSchema': {}}])
    assert _names(mcp) == ['read_file', 'fs_read']
    assert mcp.got['mcp:files'][1]['function']['parameters'] == {'type': 'object', 'properties': {'p': {'type': 'string'}}}
    assert daemon._servers['files']['skipped'] == ['fs/read', 'pick', '...']
    assert daemon.get_tool_server('fs_read') == 'files'
    assert daemon.get_raw_name('fs_read') == 'fs.read' and daemon.get_raw_name('read_file') == 'read_file'
    daemon._unregister_tools('files')
    assert daemon._tool_map == {} and daemon._raw_names == {}


def test_a_call_goes_to_the_server_under_the_servers_own_name(mcp):
    class Bridge:
        connected, calls = True, []

        def call_tool_sync(self, name, args):
            self.calls.append((name, args))
            return 'ok'

    bridge = Bridge()
    daemon._servers['files'] = {'config': {}, 'bridge': bridge, 'tools': []}
    daemon._register_tools('files', [{'name': 'fs.read', 'inputSchema': {}}])
    assert mcp_tools.execute('fs_read', {'p': 'a'}, None) == ('ok', True)
    assert bridge.calls == [('fs.read', {'p': 'a'})]


def test_a_second_server_with_the_same_tool_does_not_take_it(mcp):
    daemon._servers.update(one={'config': {}}, two={'config': {}})
    daemon._register_tools('one', [{'name': 'search', 'inputSchema': {}}])
    daemon._register_tools('two', [{'name': 'search', 'inputSchema': {}}, {'name': 'fetch', 'inputSchema': {}}])
    assert daemon.get_tool_server('search') == 'one' and _names(mcp, 'two') == ['fetch']


@pytest.mark.skipif(not mcp_bridge.MCP_AVAILABLE, reason='the mcp SDK is not installed')
def test_the_stderr_log_is_the_servers_own_and_is_rolled(tmp_path):
    """By its command, every `npx -y <package>` server wrote into one mcp-npx_-y.log, which never rolled."""
    with patch.object(mcp_bridge.paths, 'user', lambda *a: tmp_path.joinpath(*a)), \
            patch.object(mcp_bridge, 'ERRLOG_MAX', 10):
        kw = mcp_bridge.MCPBridge._errlog_kw('my files', 'npx', ['-y', 'pkg-a'])
        if not kw:
            pytest.skip('this mcp SDK takes no errlog')
        kw['errlog'].write('x' * 50)
        kw['errlog'].close()
        log = tmp_path / 'logs' / 'mcp-my_files.log'
        assert log.stat().st_size == 50
        other = mcp_bridge.MCPBridge._errlog_kw('web', 'npx', ['-y', 'pkg-b'])
        other['errlog'].close()
        assert (tmp_path / 'logs' / 'mcp-web.log').exists()                 # not the first server's file
        again = mcp_bridge.MCPBridge._errlog_kw('my files', 'npx', ['-y', 'pkg-a'])
        again['errlog'].close()
        assert log.stat().st_size == 0 and (tmp_path / 'logs' / 'mcp-my_files.log.1').stat().st_size == 50
        unnamed = mcp_bridge.MCPBridge._errlog_kw('', 'npx', ['-y', 'pkg-a'])  # no name: the command, as before
        unnamed['errlog'].close()
        assert (tmp_path / 'logs' / 'mcp-npx_-y.log').exists()
