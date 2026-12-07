"""Regression guard for 2026-04-23 Remmi/Zeebs field report.

Bug class: saving edits to a toolset/prompt/persona that's ACTIVE in the
current chat writes the file but doesn't refresh in-memory runtime state.
The user's edits appeared to take effect (file saved, UI updated) but the
chat continued to use stale data until re-Activate.

Fix: `reapply_if_active` in core/api_fastapi.py — called from the three
save endpoints. If the active chat's `toolset`/`prompt`/`persona` setting
matches the just-saved name, push the fresh content into runtime.
"""
from unittest.mock import MagicMock, patch


def _make_system(chat_settings):
    """Build a mock system where session_manager.get_chat_settings()
    returns `chat_settings`. llm_chat subsystems are MagicMocks so the
    test can assert on calls without a real DB/function_manager."""
    system = MagicMock()
    system.llm_chat.session_manager.get_chat_settings.return_value = chat_settings
    return system


def test_toolset_save_hot_reloads_active_chat():
    """Active chat uses toolset 'X'. User edits 'X'. The pages are told; the
    chat's next turn resolves 'X' from the saved file (nothing to re-apply:
    tests/test_pages_show_what_the_turn_wears.py)."""
    from core.api_fastapi import reapply_if_active
    system = _make_system({"toolset": "my-dnd"})
    with patch("core.api_fastapi.publish") as mock_publish:
        reapply_if_active(system, "toolset", "my-dnd")
    # TOOLSET_CHANGED must fire so sidebars + listeners refresh
    assert any(
        call.args and call.args[1].get("name") == "my-dnd"
        for call in mock_publish.call_args_list
    ), "Expected TOOLSET_CHANGED publish with name='my-dnd'"


def test_prompt_save_hot_reloads_active_chat():
    """Active chat uses prompt 'P'. User edits 'P'. An assembled preset's
    pieces are put on the person again and the pages are told. No text is
    pushed anywhere: the chat's next turn builds its prompt from what was
    saved (tests/test_brain.py, tests/test_pages_show_what_the_turn_wears.py)."""
    from core.api_fastapi import reapply_if_active, Events
    system = _make_system({"prompt": "sapphire"})
    with patch("core.api_fastapi.prompts") as mock_prompts, \
         patch("core.api_fastapi.publish") as mock_publish:
        mock_prompts.get_prompt.return_value = {"content": "you are sapphire v2"}
        mock_prompts.prompt_manager.full_scenario_presets.return_value = {"sapphire": {}}
        mock_prompts.apply_scenario.return_value = True
        reapply_if_active(system, "prompt", "sapphire")
    mock_prompts.apply_scenario.assert_called_once_with("sapphire")
    mock_publish.assert_called_once_with(Events.PROMPT_CHANGED, {"name": "sapphire", "action": "reapplied"})
    system.llm_chat.set_system_prompt.assert_not_called()


def _wearing(persona="anita", **chat):
    """A system whose open chat `desk` wears a persona; update_chat_settings
    merges into it, as the store does."""
    saved = {"persona": persona, "voice": "af_heart", "memory_scope": "mine", "toolset": "hand-picked", **chat}
    system = _make_system(saved)
    sm = system.llm_chat.session_manager
    sm.get_active_chat_name.return_value = "desk"
    sm.update_chat_settings.side_effect = lambda fields, expected_active=None: saved.update(fields) or True
    return system, saved


def test_a_persona_edit_writes_only_the_changed_fields_to_the_open_chat_wearing_it():
    """Krem's ruling (2026-12-06). It applied the persona's WHOLE bundle to the
    live state and saved nothing: the chat showed the edit until the next chat
    switch. A whole-bundle SAVE would be worse: every scope the persona does
    not name stamped off, and the chat's hand-tuned fields overwritten."""
    from core.api_fastapi import reapply_if_active
    system, saved = _wearing()
    with patch("core.api_fastapi._apply_chat_settings") as mock_apply, \
         patch("core.api_fastapi.publish") as mock_publish:
        reapply_if_active(system, "persona", "anita", changed={"voice": "bf_emma"})
    sm = system.llm_chat.session_manager
    sm.update_chat_settings.assert_called_once_with({"voice": "bf_emma"}, expected_active="desk")
    assert saved == {"persona": "anita", "voice": "bf_emma", "memory_scope": "mine", "toolset": "hand-picked"}
    mock_apply.assert_called_once_with(system, saved)            # applied as any saved chat setting is
    event, payload = mock_publish.call_args.args
    assert payload == {"chat": "desk", "settings": {"voice": "bf_emma"}, "origin": None}


def test_a_persona_edit_that_changed_no_setting_touches_no_chat():
    """A tagline, an avatar, a rename; or a save that changed nothing."""
    from core.api_fastapi import reapply_if_active
    for changed in (None, {}):
        system, saved = _wearing()
        with patch("core.api_fastapi._apply_chat_settings") as mock_apply, patch("core.api_fastapi.publish"):
            reapply_if_active(system, "persona", "anita", changed=changed)
        system.llm_chat.session_manager.update_chat_settings.assert_not_called()
        mock_apply.assert_not_called()


def test_a_persona_edit_never_reaches_a_chat_that_does_not_wear_it():
    from core.api_fastapi import reapply_if_active
    system, saved = _wearing(persona="cobalt")
    with patch("core.api_fastapi._apply_chat_settings") as mock_apply, patch("core.api_fastapi.publish"):
        reapply_if_active(system, "persona", "anita", changed={"voice": "bf_emma"})
    system.llm_chat.session_manager.update_chat_settings.assert_not_called()
    assert saved["voice"] == "af_heart"


def test_a_persona_edit_never_writes_the_chats_privacy_its_name_or_a_code_only_key():
    from core.api_fastapi import reapply_if_active
    from core.chat.request_keys import CODE_ONLY
    system, saved = _wearing()
    code_only = sorted(CODE_ONLY)[0]
    with patch("core.api_fastapi._apply_chat_settings"), patch("core.api_fastapi.publish"):
        reapply_if_active(system, "persona", "anita",
                          changed={"private_chat": True, "persona": "someone-else", code_only: "x", "speed": 1.1})
    system.llm_chat.session_manager.update_chat_settings.assert_called_once_with({"speed": 1.1}, expected_active="desk")


def test_a_persona_edit_to_a_prompt_asleep_in_the_vault_is_not_put_on_the_chat():
    from core.api_fastapi import reapply_if_active
    system, saved = _wearing()
    with patch("core.api_fastapi._apply_chat_settings"), patch("core.api_fastapi.publish"), \
         patch("core.chat.history.sealed_prompt_name", lambda name: name == "sleeping"):
        reapply_if_active(system, "persona", "anita", changed={"prompt": "sleeping", "pitch": 1.0})
    system.llm_chat.session_manager.update_chat_settings.assert_called_once_with({"pitch": 1.0}, expected_active="desk")


def test_a_cosmetic_persona_edit_is_saved_without_the_full_reapply():
    from core.api_fastapi import reapply_if_active
    system, saved = _wearing()
    with patch("core.api_fastapi._apply_chat_settings") as mock_apply, patch("core.api_fastapi.publish"):
        reapply_if_active(system, "persona", "anita", changed={"background": "forest"})
    assert saved["background"] == "forest"
    mock_apply.assert_not_called()


def test_a_chat_that_moved_meanwhile_gets_nothing():
    from core.api_fastapi import reapply_if_active
    system, saved = _wearing()
    system.llm_chat.session_manager.update_chat_settings.side_effect = None
    system.llm_chat.session_manager.update_chat_settings.return_value = False     # the store refused (expected_active)
    with patch("core.api_fastapi._apply_chat_settings") as mock_apply, patch("core.api_fastapi.publish") as mock_publish:
        reapply_if_active(system, "persona", "anita", changed={"voice": "bf_emma"})
    mock_apply.assert_not_called()
    mock_publish.assert_not_called()


def test_the_persona_route_hands_over_what_the_edit_changed():
    import inspect
    from core.routes import content
    src = inspect.getsource(content)
    assert "changed = {k: v for k, v in after.items() if before.get(k) != v}" in src
    assert "reapply_if_active(system, 'persona', final_name, changed=changed)" in src


def test_save_does_not_reapply_when_not_active():
    """Saving a toolset the active chat doesn't use must NOT re-apply.
    Proves the domain-match check gates the hot-reload and there's no
    cross-chat collateral."""
    from core.api_fastapi import reapply_if_active
    system = _make_system({"toolset": "currently-active"})
    with patch("core.api_fastapi.publish") as mock_publish:
        reapply_if_active(system, "toolset", "some-other-toolset")
    # Should NOT fire TOOLSET_CHANGED — this save doesn't touch any
    # active chat's runtime state.
    assert not any(
        call.args and call.args[1].get("name") == "some-other-toolset"
        for call in mock_publish.call_args_list
    )


def test_save_survives_reapply_exception():
    """If the re-apply call raises, reapply_if_active must swallow it
    (log + return). Save response must not get hijacked by hot-reload
    plumbing bugs. We don't re-raise, we log and move on."""
    from core.api_fastapi import reapply_if_active
    system = _make_system({"toolset": "boom"})
    with patch("core.api_fastapi.publish", side_effect=RuntimeError("simulated hot-reload failure")):
        # Must NOT raise
        reapply_if_active(system, "toolset", "boom")


def test_empty_chat_settings_is_safe():
    """get_chat_settings() returning None (fresh boot, no active chat)
    must be handled — `or {}` guards the lookup."""
    from core.api_fastapi import reapply_if_active
    system = MagicMock()
    system.llm_chat.session_manager.get_chat_settings.return_value = None
    # Must NOT raise AttributeError on None.get(...)
    reapply_if_active(system, "toolset", "anything")


def test_prompt_with_empty_content_is_a_prompt_not_a_missing_one():
    """An existing prompt with empty content is a valid state — the user's
    'blank' prompt is intentionally empty. Existence is "it is there", not
    "its content is truthy": the save is hot-reloaded like any other (the
    pages are told). Pre-2026-04-27, falsy content was treated as "missing"
    and the previous prompt stayed on, making 'blank' a no-op; the build a
    turn makes has the same rule (core/brain.py: `isinstance(prompt, dict)`)."""
    from core.api_fastapi import reapply_if_active, Events
    from core import brain
    system = _make_system({"prompt": "blank"})
    with patch("core.api_fastapi.prompts") as mock_prompts, \
         patch("core.api_fastapi.publish") as mock_publish:
        mock_prompts.get_prompt.return_value = {"content": ""}
        mock_prompts.prompt_manager.full_scenario_presets.return_value = {}
        reapply_if_active(system, "prompt", "blank")
    mock_publish.assert_called_once_with(Events.PROMPT_CHANGED, {"name": "blank", "action": "reapplied"})
    with patch("core.prompts.get_prompt", side_effect=lambda n: {"name": n, "type": "monolith", "content": ""}
               if n == "blank" else {"name": n, "type": "monolith", "content": "THE DEFAULT ONE"}):
        built = brain.build_brain(MagicMock(), {"prompt": "blank"})
    assert built.prompt_name == "blank" and built.system_prompt == "", "blank is worn, not replaced by the default"


def test_prompt_with_none_get_result_is_silent_noop():
    """When prompts.get_prompt returns None (truly missing prompt),
    skip set_system_prompt rather than pushing garbage into runtime."""
    from core.api_fastapi import reapply_if_active
    system = _make_system({"prompt": "ghost"})
    with patch("core.api_fastapi.prompts") as mock_prompts, \
         patch("core.api_fastapi.publish"):
        mock_prompts.get_prompt.return_value = None
        reapply_if_active(system, "prompt", "ghost")
    system.llm_chat.set_system_prompt.assert_not_called()


def test_a_persona_edit_with_nothing_said_about_what_changed_is_a_silent_noop():
    """An old caller, or a persona that vanished mid-edit: nothing to write."""
    from core.api_fastapi import reapply_if_active
    system = _make_system({"persona": "ghost"})
    with patch("core.api_fastapi._apply_chat_settings") as mock_apply:
        reapply_if_active(system, "persona", "ghost")
    mock_apply.assert_not_called()
