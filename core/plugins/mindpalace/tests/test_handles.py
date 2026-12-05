"""The ids she types (tools/handles.py): one reading for every tool that takes
a memory, goal, document or ledger number. v3 rung 3, step 3C."""
import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import goal_tools, handles, librarian_tools, library_tools, self_tools
from plugins.mindpalace.tools import palace_tools as pt

S = 'sapph'


# ── the parser itself ──

@pytest.mark.parametrize('raw', [12, '12', ' 12 ', '[12]', '#12', '(12)', '[ #12 ]', 12.0, '12.0'])
def test_the_forms_a_model_sends_all_read_as_the_number(raw):
    for what in ('memory', 'goal', 'document', 'ledger'):
        assert handles.parse(raw, what) == (12, None), (raw, what)


@pytest.mark.parametrize('raw', ['doc 5', '[doc 5]', 'doc:5', 'DOC #5', 'document 5', 5, '5'])
def test_a_document_id_reads_with_or_without_its_word(raw):
    assert handles.parse(raw, 'document') == (5, None)


@pytest.mark.parametrize('raw', ['doc 5', '[doc 5]', 'the doc'])
def test_a_document_id_given_to_a_memory_tool_is_named_as_one(raw):
    n, err = handles.parse(raw, 'memory')
    assert n is None and 'library DOCUMENT id' in err


@pytest.mark.parametrize('raw', ['abc', '12abc', '1 2', '-3', 0, -1, True, False, 12.5, [12], {'id': 12}, '1e9'])
def test_what_is_not_a_number_is_refused_in_words_never_raised(raw):
    for what in ('memory', 'goal', 'document'):
        n, err = handles.parse(raw, what)
        assert n is None and err and 'Traceback' not in err and 'literal' not in err, (raw, what, err)


def test_missing_is_said_by_the_parameters_name_or_let_through():
    assert handles.parse(None, 'memory') == (None, "Missing memory_id parameter.")
    assert handles.parse('', 'goal') == (None, "Missing goal_id parameter.")
    assert handles.parse(None, 'goal', param='parent_id') == (None, "Missing parent_id parameter.")
    assert handles.parse(None, 'document', required=False) == (None, None)
    assert handles.parse('abc', 'memory')[1] == "Invalid memory ID. Use the number shown in brackets [N]."


@pytest.mark.parametrize('raw', [0, 0.0, '0', ' 0 '])
def test_an_optional_id_filled_with_zero_is_not_given(raw):
    """No row is numbered 0. A model fills an optional number with it: a
    picture asked for by its words was refused over document_id=0."""
    for what in ('memory', 'goal', 'document'):
        assert handles.parse(raw, what, required=False) == (None, None)
        assert handles.parse(raw, what)[0] is None and handles.parse(raw, what)[1]      # required: still refused
    assert handles.parse(False, 'document', required=False)[1]


def test_several_ids_as_a_list_or_one_string():
    assert handles.parse_many([12, '13', '[14]', 12], 'memory') == ([12, 13, 14], None)
    assert handles.parse_many('12, 13 14', 'memory') == ([12, 13, 14], None)
    assert handles.parse_many('[12, 13]', 'memory') == ([12, 13], None)
    assert handles.parse_many(None, 'memory') == (None, None) and handles.parse_many([], 'memory') == (None, None)
    ids, err = handles.parse_many([12, 'abc'], 'memory')
    assert ids is None and 'Invalid memory ID' in err
    assert handles.parse_many([1, 'x', 2, 3], 'ledger', limit=2, skip_bad=True) == ([1, 2], None)
    assert handles.parse_many(1234, 'ledger', skip_bad=True) == ([1234], None)


def test_shared_rows_start_at_the_floor_and_a_persons_own_never_get_there():
    assert handles.FLOOR == 1_000_000_000
    assert handles.shared(handles.FLOOR) and not handles.shared(handles.FLOOR - 1) and not handles.shared('1000000000')
    assert handles.parse(str(handles.FLOOR + 7), 'memory') == (handles.FLOOR + 7, None)      # still just a number


# ── at each tool's door ──

class _NoEmbedder:
    provider_id, available = 'test:none', False

    def embed(self, texts, prefix='search_document'):
        return None


@pytest.fixture
def palace(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, '_db_path', tmp_path / 'mind.db', raising=False)
    monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    monkeypatch.setattr(pt, '_backfill_done', True, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    monkeypatch.setattr(pt, '_get_embedder', lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, '_backfill_embeddings', lambda background=False: None)
    monkeypatch.setattr(pt, '_get_current_scope', lambda: S)
    monkeypatch.setattr(librarian_tools, '_note_attempt', lambda: None)
    tok = fm.tool_context.set({'provider': 'test', 'model': 'm', 'chat': 'c'})
    yield
    fm.tool_context.reset(tok)


def _clean(result):
    text, ok = result
    assert ok is False, result
    assert 'error:' not in text.lower() and 'literal' not in text and 'NoneType' not in text, text
    return text


@pytest.mark.parametrize('module,tool,args,says', [
    (pt, 'update_memory', {'memory_id': 'abc', 'content': 'x'}, 'Invalid memory ID'),
    (pt, 'delete_memory', {}, 'Missing memory_id'),
    (pt, 'update_memory', {'memory_id': 'doc 3', 'content': 'x'}, 'library DOCUMENT id'),
    (pt, 'search_memory', {'query': 'kettle', 'document_id': 'the blue one'}, 'Invalid document_id'),
    (goal_tools, 'update_goal', {'goal_id': 'abc', 'title': 't'}, 'Invalid goal_id'),
    (goal_tools, 'update_goal', {'title': 't'}, 'Missing goal_id'),
    (goal_tools, 'delete_goal', {'goal_id': None}, 'Missing goal_id'),
    (goal_tools, 'list_goals', {'goal_id': 'x7'}, 'Invalid goal_id'),
    (goal_tools, 'create_goal', {'title': 't', 'parent_id': 'top'}, 'Invalid parent_id'),
    (librarian_tools, 'prune_memory', {'memory_id': 'abc'}, 'Invalid memory ID'),
    (librarian_tools, 'prune_memory', {}, 'Missing memory_id'),
    (librarian_tools, 'atomize_memory', {'memory_id': 'doc 2', 'parts': ['a', 'b']}, 'library DOCUMENT id'),
    (librarian_tools, 'promote_memory', {'memory_id': '', 'layer': 'self'}, 'Missing memory_id'),
    (librarian_tools, 'mark_processed', {'memory_id': 'nine'}, 'Invalid memory ID'),
    (librarian_tools, 'merge_memories', {'memory_ids': [3, 'abc']}, 'Invalid memory ID'),
    (librarian_tools, 'keep_separate', {'memory_ids': ['x', 4]}, 'Invalid memory ID'),
    (library_tools, 'read_document', {'document_id': 'abc'}, 'Invalid document_id'),
    (library_tools, 'read_document', {}, 'Missing document_id'),
    (library_tools, 'memory_view_image', {'document_id': 'abc'}, 'Invalid document_id'),
])
def test_an_id_that_cannot_be_read_is_answered_in_words_at_every_tool(palace, module, tool, args, says):
    assert says in _clean(module.execute(tool, args, None))


def test_ids_that_can_be_read_reach_the_tools_as_numbers(palace):
    text, ok = pt.execute('save_memory', {'content': 'the kettle is blue'}, None)
    assert ok, text
    with pt._get_connection() as conn:
        mid = conn.execute("SELECT id FROM chunks WHERE content = 'the kettle is blue'").fetchone()[0]
    for form in (f'[{mid}]', f'#{mid}', float(mid)):
        text, ok = pt.execute('update_memory', {'memory_id': form, 'content': 'the kettle is red'}, None)
        assert ok, (form, text)
    text, ok = goal_tools.execute('create_goal', {'title': 'learn the rig'}, None)
    assert ok, text
    with pt._get_connection() as conn:
        gid = conn.execute("SELECT id FROM chunks WHERE layer = 'goals'").fetchone()[0]
    text, ok = goal_tools.execute('update_goal', {'goal_id': f'[{gid}]', 'progress_note': 'half way'}, None)
    assert ok, text
    text, ok = goal_tools.execute('create_goal', {'title': 'a step', 'parent_id': str(gid)}, None)
    assert ok, text
    text, ok = goal_tools.execute('list_goals', {'goal_id': gid}, None)
    assert ok and 'learn the rig' in text


def test_a_number_from_the_shared_range_is_simply_not_found_today(palace):
    """Nothing is numbered from the floor yet. Such an id must miss cleanly:
    it must never land on one of her own rows."""
    pt.execute('save_memory', {'content': 'her own row'}, None)
    high = handles.FLOOR + 1
    for module, tool, args in ((pt, 'update_memory', {'memory_id': high, 'content': 'x'}),
                               (pt, 'delete_memory', {'memory_id': str(high)}),
                               (goal_tools, 'update_goal', {'goal_id': high, 'title': 't'}),
                               (goal_tools, 'delete_goal', {'goal_id': high}),
                               (library_tools, 'read_document', {'document_id': high})):
        text = _clean(module.execute(tool, args, None))
        assert str(high) in text or 'not found' in text.lower() or 'no ' in text.lower(), text
    with pt._get_connection() as conn:
        assert conn.execute("SELECT content FROM chunks WHERE layer = 'events'").fetchall() == [('her own row',)]


def test_the_ledger_takes_what_it_always_took():
    assert self_tools._parse_ledger_ids('1234') == [1234]
    assert self_tools._parse_ledger_ids('1234,1235') == [1234, 1235]
    assert self_tools._parse_ledger_ids([1234, '1235', 'x']) == [1234, 1235]
    assert self_tools._parse_ledger_ids(list(range(1, 30))) == list(range(1, 11))
    assert self_tools._parse_ledger_ids(None) is None and self_tools._parse_ledger_ids('x') is None


def test_no_tool_door_turns_an_argument_into_a_number_by_itself():
    """Each execute() hands ids to handles.parse; a new id parameter read with
    arguments.get(...) and passed straight on is the old habit coming back."""
    import inspect
    import re
    for module in (pt, goal_tools, librarian_tools, library_tools):
        src = inspect.getsource(module.execute)
        taken = re.findall(r"(\w[\w.]*)\(\s*arguments\.get\(['\"](\w*_ids?|document_id|parent_id)['\"]\)", src)
        stray = [(fn, name) for fn, name in taken if fn not in ('handles.parse', 'handles.parse_many', '_parse_memory_id')]
        assert stray == [], (module.__name__, stray)
        loose = re.findall(r"=\s*arguments\.get\(['\"](\w*_ids?|document_id|parent_id)['\"]\)", src)
        assert loose == [], (module.__name__, loose)
