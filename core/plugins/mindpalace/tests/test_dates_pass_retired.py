"""The librarian's dates pass is retired (2026-12). Krem: "the dates librarian
can go adios at this point, it will literally never work like I want, date
parsing isn't even the issue, we can't parse whether to add a date or not ...
we keep date metadata but get rid of just the librarian that tries to fix
that date stuff." What is coming up is the calendar's.

It can no longer be STARTED, by any door. What an earlier dates pass wrote,
and the undo of its runs, are untouched (the kind and its code stay for that).

Package-path imports on purpose (never re-import a plugin module in a test).
"""
from pathlib import Path

from plugins.mindpalace.tools import librarian

ROOT = Path(__file__).resolve().parents[4]


def test_no_door_starts_a_dates_pass(monkeypatch):
    monkeypatch.setattr(librarian, '_enabled', lambda: True)
    claimed = []
    monkeypatch.setattr(librarian, '_claim', lambda *a, **k: (claimed.append(a) or ('claimed', True)))
    for door in (librarian.start, librarian.run_blocking, librarian.drain):
        for kind in ('dates', 'temporal'):                    # the old name resolves to it
            msg, ok = door('default', kind=kind)
            assert ok is False and 'retired' in msg and 'calendar' in msg, (door.__name__, kind, msg)
    assert claimed == []                                      # nothing was even claimed


def test_the_nightly_round_and_a_scopes_old_pill_start_nothing(monkeypatch):
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings',
                        lambda n: {'librarian_pass_dates': True, 'librarian_pass_link': True})
    assert librarian.pass_enabled('dates') is False and librarian.pass_enabled('temporal') is False
    assert librarian.pass_enabled('link') is True             # the others are as they were
    monkeypatch.setattr(librarian, '_pt', lambda: type('P', (), {
        'scope_resident': staticmethod(lambda scope: {'passes': {'dates': True, 'link': True}})})())
    assert librarian.scope_pass_enabled('dates', 'default') is False
    assert librarian.scope_pass_enabled('link', 'default') is True


def test_what_stays_for_old_runs():
    """The kind is still known: a past run's state row, its label and the
    ledger's undo of what it dated all read it."""
    assert 'dates' in librarian.PASS_KINDS and librarian.RETIRED_KINDS == ('dates',)
    assert librarian._PASS_LABELS['dates'] == 'Dates pass'
    from plugins.mindpalace.tools import librarian_tools
    assert 'set_event_dates' in librarian_tools.AVAILABLE_FUNCTIONS or hasattr(librarian_tools, '_set_event_dates')


def test_the_pages_no_longer_offer_it():
    admin = (ROOT / 'interfaces/web/static/views/palace/admin.js').read_text(encoding='utf-8')
    assert "pass: 'dates'" not in admin and "maint: 'redate_model'" not in admin
    passes = admin[admin.index('const PASSES = ['):admin.index('const OPS = [')]
    assert "key: 'dates'" not in passes                       # no pass card, so no nightly toggle and no queue count
    ops = admin[admin.index('const OPS = ['):]
    assert "key: 'dates'" in ops and "maint: 'redate_regex'" in ops     # the upkeep that never used a model
    self_page = (ROOT / 'interfaces/web/static/views/palace/self.js').read_text(encoding='utf-8')
    pills = self_page[self_page.index('const RESIDENT_PASSES = ['):self_page.index('];', self_page.index('const RESIDENT_PASSES = ['))]
    assert "key: 'dates'" not in pills and "key: 'link'" in pills
