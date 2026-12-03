# tests/test_toolset_rename_migration.py - _migrate_renamed_tools (core/toolsets/toolset_manager.py)
#
# The precedent (the a365e37 meta-tool rename) never had a test. Agents v2
# (2026-10-06) made the map one-to-many: any one of the old agent / trinity /
# code_session tool names grants all four new agent tools, so a toolset that
# could only spawn can also peek and answer.
from core.toolsets.toolset_manager import ToolsetManager

FOUR = ['agent_list', 'agent_peek', 'agent_spawn', 'agent_action']


def _mgr(toolsets):
    m = ToolsetManager.__new__(ToolsetManager)
    m._toolsets = toolsets
    return m


def test_one_old_agent_tool_grants_all_four_in_order_without_repeats():
    m = _mgr({'sapphire': {'functions': ['web_search', 'spawn_agent', 'check_agents', 'save_memory', 'trinity_open']},
              'simple': {'functions': ['code_session']},
              'untouched': {'functions': ['web_search', 'custom_user_tool']}})
    assert m._migrate_renamed_tools() is True
    assert m._toolsets['sapphire']['functions'] == ['web_search'] + FOUR + ['save_memory']
    assert m._toolsets['simple']['functions'] == FOUR
    assert m._toolsets['untouched']['functions'] == ['web_search', 'custom_user_tool']


def test_the_old_one_to_one_renames_still_apply_and_a_clean_file_reports_no_change():
    m = _mgr({'t': {'functions': ['view_prompt', 'set_piece', 'remove_piece', 'web_search']}})
    assert m._migrate_renamed_tools() is True
    assert m._toolsets['t']['functions'] == ['prompt_view', 'prompt_pieces', 'web_search']
    assert m._migrate_renamed_tools() is False


def test_non_list_functions_are_left_alone():
    m = _mgr({'odd': {'functions': 'all'}, 'noneish': {}})
    assert m._migrate_renamed_tools() is False


def test_the_old_home_assistant_tools_become_the_device_tools():
    """Home Assistant 2.0 took the 13 ha_* tools away. A smarthome toolset
    seeded before it listed only those: every one dropped at resolve time, and
    a chat or a dusk task set to it could not reach the house (found before
    2.17 went to a lived-in install, 2026-12-03)."""
    m = _mgr({'smarthome': {'functions': ['ask_user', 'ha_list_scenes_and_scripts', 'ha_activate', 'ha_list_areas',
                                          'ha_area_light', 'ha_area_color', 'ha_get_thermostat', 'ha_set_thermostat',
                                          'ha_list_lights_and_switches', 'ha_set_light', 'ha_set_switch', 'ha_notify',
                                          'ha_house_status', 'library', 'read_document']},
              'looks': {'functions': ['ha_house_status', 'ha_list_areas', 'get_time']},
              'discord': {'functions': ['web_search', 'ha_notify']},
              'cam': {'functions': ['ha_get_camera_image']}})
    assert m._migrate_renamed_tools() is True
    assert m._toolsets['smarthome']['functions'] == ['ask_user', 'device_list', 'device_status', 'device_action',
                                                     'library', 'read_document']
    # what a toolset could do, and no more: one that only looked cannot switch
    assert m._toolsets['looks']['functions'] == ['device_list', 'device_status', 'get_time']
    # the phone ping alone was never the lights: device_action does both, so it is not handed out
    assert m._toolsets['discord']['functions'] == ['web_search'] and m._toolsets['cam']['functions'] == []
    assert m._migrate_renamed_tools() is False


def test_no_shipped_toolset_names_a_tool_the_rename_map_retired():
    import json
    from pathlib import Path
    shipped = json.loads((Path(__file__).resolve().parent.parent / 'core' / 'toolsets' / 'toolsets.json')
                         .read_text(encoding='utf-8'))
    for name, ts in shipped.items():
        if isinstance(ts, dict):
            assert not set(ts.get('functions') or []) & set(ToolsetManager._TOOL_RENAMES), name
