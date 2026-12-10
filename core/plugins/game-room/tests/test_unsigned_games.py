"""An unsigned game or story plugin runs while unsigned plugins are allowed
(Krem, 2026-12-10: "it's time to open up game room").

The Game Room executes another plugin's files long after that plugin loaded
(a game's engine at first Play, a story pack when the library is read), so it
asks the loader again. It asked for `verified` alone: an unsigned game never
ran, even with Settings > Plugins > Allow unsigned plugins on. It now asks the
loader's own rule (plugin_loader.may_run_code): signed and verified, or
unsigned with the switch on; a signature that does not match never runs."""
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from core.plugin_loader import plugin_loader  # noqa: E402

CASES = [
    # (enabled, verified, verify_msg, verify_tier, unsigned allowed) -> may it run
    ((True, True, 'verified', 'official', False), True),
    ((True, False, 'unsigned', 'unsigned', True), True),           # the switch is on
    ((True, False, 'unsigned', 'unsigned', False), False),         # the switch is off
    ((True, False, 'hash mismatch: engine.py', 'unsigned', True), False),      # edited after signing: never
    ((True, False, 'unsigned', 'validated', False), True),         # managed mode: its files passed validation at load
    ((False, True, 'verified', 'official', True), False),          # switched off
]


def _known(monkeypatch, name, case, path=None):
    enabled, verified, msg, tier, allow = case
    monkeypatch.setitem(plugin_loader._plugins, name,
                        {'enabled': enabled, 'verified': verified, 'verify_msg': msg, 'verify_tier': tier,
                         'loaded': enabled, 'manifest': {}, 'path': path or Path('.'), 'band': 'user'})
    monkeypatch.setattr('config.ALLOW_UNSIGNED_PLUGINS', allow, raising=False)


@pytest.mark.parametrize('case, may', CASES)
def test_the_loaders_rule_for_running_a_plugins_code(monkeypatch, case, may):
    _known(monkeypatch, 'zz-game', case)
    assert plugin_loader.may_run_code('zz-game') is may
    assert plugin_loader.may_run_code('nobody-has-this') is False


@pytest.mark.parametrize('case, may', CASES)
def test_a_games_engine_resolves_by_that_rule(monkeypatch, tmp_path, case, may):
    import gameroom_core
    from core import games_registry
    engine = tmp_path / 'zz-game' / 'games' / 'zz-dice'
    engine.mkdir(parents=True)
    (engine / 'engine.py').write_text('# a game', encoding='utf-8')
    _known(monkeypatch, 'zz-game', case, path=tmp_path / 'zz-game')
    monkeypatch.setattr(gameroom_core, 'GAMES_DIR', tmp_path / 'no-local-games')
    monkeypatch.setattr(games_registry, 'list_games', lambda: [{'id': 'zz-dice', 'plugin_name': 'zz-game'}])
    assert gameroom_core._game_dir('zz-dice') == (engine if may else None)


@pytest.mark.parametrize('case, may', CASES)
def test_a_story_pack_is_listed_by_that_rule(monkeypatch, tmp_path, case, may):
    from gameroom_story import rooms
    band = tmp_path / 'user-plugins'
    pack = band / 'zz-game' / 'stories'
    pack.mkdir(parents=True)
    (band / 'zz-game' / 'plugin.json').write_text('{}', encoding='utf-8')
    _known(monkeypatch, 'zz-game', case, path=band / 'zz-game')
    monkeypatch.setattr('core.paths.SYSTEM_PLUGINS_DIR', tmp_path / 'no-system-plugins')
    monkeypatch.setattr('core.paths.USER_PLUGINS_DIR', band)
    assert (pack in rooms._story_roots()) is may


def test_a_story_pack_in_a_folder_the_loader_does_not_know_is_not_played(monkeypatch, tmp_path):
    """A folder with no manifest (or one that would not read) is no plugin to
    the loader. Its pack used to skip the question and play."""
    from gameroom_story import rooms
    band = tmp_path / 'user-plugins'
    pack = band / 'zz-stray' / 'stories'
    pack.mkdir(parents=True)
    plugin_loader._plugins.pop('zz-stray', None)
    monkeypatch.setattr('config.ALLOW_UNSIGNED_PLUGINS', True, raising=False)
    monkeypatch.setattr('core.paths.SYSTEM_PLUGINS_DIR', tmp_path / 'no-system-plugins')
    monkeypatch.setattr('core.paths.USER_PLUGINS_DIR', band)
    assert pack not in rooms._story_roots()
