"""core/settings_homes.json: where each setting lives once the data folder is
laid out by person (v3 rung 2, step D). Nothing reads it to split a file yet;
these tests keep it complete, so the split has a home for every key."""
import json
from pathlib import Path

from core.settings_manager import SettingsManager

CORE = Path(__file__).resolve().parent.parent / 'core'
HOMES = json.loads((CORE / 'settings_homes.json').read_text(encoding='utf-8'))


def _default_keys():
    nested = json.loads((CORE / 'settings_defaults.json').read_text(encoding='utf-8-sig'))
    return set(SettingsManager._flatten_dict(SettingsManager.__new__(SettingsManager), nested))


def test_every_setting_has_a_home_and_nothing_else_does():
    """A key added to the defaults without a home fails here, on the day it is
    added, not on the day the file is split."""
    keys, homes = _default_keys(), set(HOMES['homes'])
    assert not keys - homes, f"no home yet (add to core/settings_homes.json): {sorted(keys - homes)}"
    assert not homes - keys, f"a home for a key that is gone: {sorted(homes - keys)}"


def test_a_home_is_one_of_three():
    assert set(HOMES['homes'].values()) == {'system', 'house', 'person'}


def test_the_judgment_calls_are_real_keys_with_a_reason():
    for key, why in HOMES['_undecided'].items():
        assert key in HOMES['homes'] and len(why) > 10, key


def test_what_the_page_already_ships_to_a_browser_is_the_persons():
    """The init payload hands every tab these keys: one human's own taste.
    (core/routes/chat.py builds it; if one of them turns out to be the
    house's, it should not ride in every person's page data as theirs.)"""
    for key in ('DEFAULT_USERNAME', 'AVATARS_IN_CHAT', 'ICON_COLOR', 'DEFAULT_BACKGROUND', 'DEFAULT_PERSONA',
                'PERSONA_FAVORITES', 'NOTIFY_TOAST_SECONDS', 'NOTIFY_TOAST_MIN_LEVEL'):
        assert HOMES['homes'][key] == 'person', key


def test_what_names_a_machine_or_a_door_is_the_installs():
    for key in ('WEB_UI_PORT', 'WEB_UI_HOST', 'ALLOW_UNSIGNED_PLUGINS', 'PLUGIN_KEYS_URL', 'MCP_SERVER_ENABLED', 'SOCKS_ENABLED',
                'LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS', 'STT_PROVIDER', 'TTS_PROVIDER', 'EMBEDDING_PROVIDER',
                'AUDIO_INPUT_DEVICE', 'BACKUPS_DIR', 'BACKUPS_KEEP_DAILY', 'SETUP_COMPLETE'):
        assert HOMES['homes'][key] == 'system', key
