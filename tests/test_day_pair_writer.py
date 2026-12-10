"""A summary pair says who wrote it (2.16.7 list 189; plumbing for local memory).

Daily memory recorded a day with the chat's model AT THE MOMENT OF RECORDING.
A day written by a private model and recorded later, after the chat had moved
to a cloud model, was stamped as a cloud model's and handed to every reader.
The palace's side: core/plugins/mindpalace/tests/test_daily.py."""
from datetime import date
from types import SimpleNamespace

import pytest

from core.chat import compress


class Provider:
    def __init__(self, writer=None):
        if writer is not None:
            self.writer = writer

    def chat_completion(self, msgs, generation_params=None):
        return SimpleNamespace(content='sum')


ROWS = [{'role': 'user', 'content': 'q ' * 40, 'timestamp': '2026-11-02T10:00:00'},
        {'role': 'assistant', 'content': 'a ' * 200, 'timestamp': '2026-11-02T10:00:00'}]
GLM = {'provider': 'glm-local', 'model': 'glm-5', 'private': True}


def test_both_rows_of_a_pair_carry_the_writer():
    for mode, day in (('whole', date(2026, 11, 2)), ('whole', None), ('chunked', None)):
        pair = compress.compress_messages(ROWS, mode, Provider(GLM), 2000, day=day)
        assert [m.get('compressed_by') for m in pair] == [GLM, GLM]
        assert pair[0]['compressed_by'] is not GLM                       # a copy: the provider's own dict is not a row's
    assert all('compressed_by' not in m for m in compress.compress_messages(ROWS, 'whole', Provider(), 2000))


def test_a_stamp_is_a_provider_a_model_and_a_tick_and_nothing_else():
    pair = compress._summary_pair('s', ROWS, by={'provider': 'p', 'model': None, 'private': 1, 'api_key': 'never'})
    assert pair[0]['compressed_by'] == {'provider': 'p', 'model': '', 'private': True}
    for junk in (None, {}, {'model': 'm'}, {'provider': ''}, 'glm'):
        assert 'compressed_by' not in compress._summary_pair('s', ROWS, by=junk)[0]


@pytest.mark.parametrize('local,want', [(True, True), (False, False), (RuntimeError('metadata exploded'), True)])
def test_the_provider_that_summarizes_names_itself_and_its_tick_at_that_moment(monkeypatch, local, want):
    from core.chat.llm_providers import resolve

    def is_local(key, conf=None):
        if isinstance(local, Exception):
            raise local
        return local
    sel = SimpleNamespace(key='glm-local', effective_model='glm-5', provider=SimpleNamespace())
    monkeypatch.setattr(resolve, 'resolve', lambda *a, **k: sel)
    monkeypatch.setattr(resolve, 'is_local', is_local)
    p = compress.make_provider('auto', '', conversation='c')
    assert p.writer == {'provider': 'glm-local', 'model': 'glm-5', 'private': want}      # cannot tell = the stricter reading


def test_the_stamp_never_reaches_a_model(monkeypatch):
    """It rides the stored rows. What a provider is sent keeps role, content and tool fields."""
    from core.chat.llm_providers import openai_compat as oc
    from core.chat.llm_providers.claude import ClaudeProvider
    pair = compress._summary_pair('the day', ROWS, day=date(2026, 11, 2), by=GLM)
    sent = oc.OpenAICompatProvider({'provider': 'openai', 'base_url': 'http://127.0.0.1:1/v1', 'model': 'm',
                                    'api_key': 'x'})._sanitize_messages([{'role': 'system', 'content': 's'}] + pair)
    assert all(set(m) <= {'role', 'content'} for m in sent)
    claude = ClaudeProvider({'base_url': 'https://api.anthropic.com', 'api_key': 'k', 'model': 'claude-sonnet-4',
                             'timeout': 60, 'enabled': True})
    _, out, _, _ = claude._convert_messages([{'role': 'system', 'content': 's'}] + pair)
    assert all(set(m) == {'role', 'content'} for m in out)


def test_an_extract_hands_memory_the_writer(monkeypatch, tmp_path):
    """/extract-daily writes no chat row: the day goes straight to memory,
    and its writer has to go with it."""
    from datetime import datetime, timedelta
    kept = []

    class Keeper:
        def extract_scope(self, sm, chat):
            return 'sapph', ''

        def extracted_days(self, sm, chat):
            return set()

        def keep_extracted(self, sm, chat, day):
            kept.append(day)
            return ''

    class SM:
        history_dir = str(tmp_path)

        def export_chat(self, chat):
            ts = (datetime.now() - timedelta(days=3)).replace(hour=14).isoformat()
            return {'messages': [dict(m, timestamp=ts) for m in ROWS]}

        def read_chat_settings(self, chat):
            return {'persona': ''}

    monkeypatch.setattr(compress, '_day_keeper', Keeper())
    monkeypatch.setattr(compress, 'INSTRUCTIONS_PATH', tmp_path / 'i.txt')
    monkeypatch.setattr(compress, 'DAILY_INSTRUCTIONS_PATH', tmp_path / 'd.txt')
    monkeypatch.setattr(compress, '_user_zone', lambda: None)
    monkeypatch.setattr('config.DAY_START_HOUR', 4, raising=False)
    monkeypatch.setattr(compress, 'make_provider', lambda *a, **k: Provider(GLM))
    compress._extract_stop.clear()
    compress._extract_chat(SM(), 'c', 'glm-local', 'glm-5', 2000)
    assert len(kept) == 1 and kept[0]['by'] == GLM and kept[0]['text'] == 'sum'
