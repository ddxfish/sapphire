# core/brain.py - what a turn wears, built for that turn (v3 rung 4, R4-4).
#
# A turn's brain is its prompt and its tools. For the chat on screen they are
# the process-wide ones the chat switch left behind (core/api_fastapi.py
# apply_on_switch). Every OTHER turn builds its own from the chat's stored
# settings: a satellite or a phone call, her cadence tick, an MCP ask, a room's
# seat, a guest Sapphire, the prompt preview. That build existed as four
# copies, each a few lines, each a little different, and two of the bugs the
# turn golden caught lived in the gaps between them (tests/test_turn_golden.py).
# This is the one copy.
#
# build_brain is PURE: it reads the prompt store and the tool registry and
# writes nothing. It never raises on content: a prompt that is gone falls back
# to the default outfit and a toolset that cannot be resolved gives no tools,
# because a raise here would drop a heartbeat or a wake-word turn.
#
# Rung 4 goes on from here: the open chat's own turns build one too, first in
# shadow (compared with the live brain, nothing changed: see shadow()), then
# for real, and the switch stops writing.
import logging
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)


class Brain(NamedTuple):
    prompt_name: str            # the name asked for (the chat's `prompt` setting, or 'default')
    prompt: Optional[dict]      # what the prompt store answered: name, type, content, privacy_required...
    system_prompt: str          # its text, before the per-turn additions and the name template
    mode: Optional[str]         # 'monolith' | 'assembled': the mode of THAT prompt, which filters the tools
    tools: Optional[list]       # tool schemas in the one order, or None
    toolset: str = 'none'       # the toolset it was built for, by name: what a page shows as the chat's toolset
    dangling: Optional[str] = None   # a toolset the chat names that does not exist (it then runs with none)


def build_brain(function_manager, settings, *, missing_toolset='all', single_tools=False,
                add_tools=None, drop_tools=None, timed=False) -> Brain:
    """The brain of a turn in a chat with these settings.

    missing_toolset: what a chat with no `toolset` runs with. 'all' for a
        chat's own turn by name (a chat that never chose runs with everything,
        as it does on screen); 'none' for a room's seat and a guest.
    single_tools: honour the chat's `extra_tools` (single tools a plugin put
        on for a while, hidden ones included: a phone call's passphrase tool).
    add_tools / drop_tools: the lane's own rule about single tools (a guest's
        join tool; what a room's seat may not use).
    timed: wear the timed pieces (a mood tried on for some minutes) over an
        assembled prompt. The open chat's own turn: the mood is the person's,
        set from the chat on screen, and that chat's prompt has always worn it.
    """
    from core import prompts, prompt_vault
    settings = settings if isinstance(settings, dict) else {}
    name = settings.get('prompt') or 'default'
    prompt = None
    try:
        # Rendered FOR this chat (the vault's reader rule, core/prompt_vault.py):
        # an ordinary chat's turn gets no vault text while the vault is open.
        with prompt_vault.reading(bool(settings.get('private_chat'))):
            prompt = prompts.get_prompt(name)
            if not isinstance(prompt, dict):
                # A name that is gone: the default outfit this turn (it heals when
                # the prompt comes back), never the literal "System prompt not loaded."
                prompt = prompts.get_prompt('default')
            if timed and isinstance(prompt, dict):
                prompt = _in_her_mood(prompt)
    except Exception as e:
        logger.warning(f"[BRAIN] prompt '{name}' could not be read, running with none this turn: {e}")
    if not isinstance(prompt, dict):
        prompt = None
    mode = prompt.get('type') if prompt else None

    toolset = toolset_setting(settings, missing_toolset)
    label, dangling = toolset_name(function_manager, toolset)
    add = list(add_tools or ())
    if single_tools and isinstance(settings.get('extra_tools'), (list, tuple)):
        add += [n for n in settings['extra_tools'] if isinstance(n, str)]
    tools = None
    try:
        # warn=False: a build is also what a page reads, many times a minute. The
        # lane that RUNS a turn says a toolset is gone (chat_streaming's notice).
        tools = function_manager.resolve_tools(toolset, settings.get('extra_toolsets'), add_tools=add or None,
                                               drop_tools=drop_tools, mode=mode, warn=False)
    except Exception as e:
        logger.warning(f"[BRAIN] tools for toolset '{toolset}' could not be resolved, none this turn: {e}")
    return Brain(name, prompt, (prompt.get('content') if prompt else '') or '', mode,
                 tools if isinstance(tools, list) else None, label, dangling)


def toolset_setting(settings, missing_toolset='all'):
    """The toolset a chat with these settings asks for."""
    settings = settings if isinstance(settings, dict) else {}
    if missing_toolset == 'all':
        # `ability` is the toolset key of chats from before it was renamed: the
        # switch has always read it, and a turn by name ran such a chat with `all`.
        return settings.get('toolset', settings.get('ability', 'all'))
    return settings.get('toolset') or 'none'


def toolset_name(function_manager, toolset) -> tuple:
    """(name, dangling) for a toolset setting, by the manager's one name rule
    (resolve_tool_names): the name a page shows ('all', 'none', a module, a
    saved set, a category), and the name asked for when it does not exist
    (the chat then runs with 'none')."""
    try:
        _names, label, dangling = function_manager.resolve_tool_names([toolset] if toolset else ['none'])
        return str(label), dangling
    except Exception:
        return (toolset if isinstance(toolset, str) and toolset else 'none'), None


def open_brain(llm_chat) -> Brain:
    """The brain of the chat on screen, as its next turn builds it (the same
    call, chat_streaming._wear_own_brain). What the app's pages show as
    "current" is read from this, never from anything a chat switch left in
    the process: a page and a turn cannot then disagree."""
    return build_brain(llm_chat.function_manager, llm_chat.session_manager.get_chat_settings() or {},
                       single_tools=True, timed=True)


def _names(tools) -> list:
    return [t['function']['name'] for t in (tools or []) if isinstance(t, dict) and 'function' in t]


def tools_shown(function_manager, built) -> dict:
    """A built brain's tools as a page or one of her status tools shows them."""
    names = _names(built.tools)
    try:
        cloud = bool(set(names) & set(function_manager.get_network_functions()))
    except Exception:
        cloud = False
    return {"name": built.toolset, "function_count": len(names), "enabled_functions": names,
            "prompt_mode": built.mode or 'monolith', "has_network_tools": cloud}


def turn_tools_shown(llm_chat) -> dict:
    """The same picture for the turn running in THIS context, for her own
    tools (list_tools, switch_toolset, get_self_info): the tools the model was
    given this turn and the toolset of the chat the turn runs in. Outside any
    turn, the chat on screen."""
    from core.chat import stream_brain
    from core.chat.function_manager import tool_context, turn_tools
    fm, sm = llm_chat.function_manager, llm_chat.session_manager
    given, carrier = turn_tools.get(), stream_brain.get_override()
    if carrier is None:
        carrier = stream_brain.get_own()
    if given is None and carrier is None:
        return tools_shown(fm, open_brain(llm_chat))
    if given is not None:
        # what execute_function was told the model has (the document fence and
        # the plugins' tools_filter applied), in the registry's order
        names = [n for n in _names(getattr(fm, 'all_possible_tools', ())) if n in given]
        names += sorted(set(given) - set(names))
    else:
        names = _names(carrier.get('tools'))
    task = tool_context.get() or {}
    if task.get('channel') == 'continuity' and task.get('toolset'):
        label = str(task['toolset'])                 # a task's own toolset, not its target chat's
    else:
        label, _gone = toolset_name(fm, toolset_setting(sm.get_chat_settings() or {}))
    try:
        cloud = bool(set(names) & set(fm.get_network_functions()))
    except Exception:
        cloud = False
    return {"name": label, "function_count": len(names), "enabled_functions": names,
            "prompt_mode": None, "has_network_tools": cloud}


def _in_her_mood(prompt: dict) -> dict:
    """An assembled prompt with the timed pieces laid over its own, rendered
    again (for the same reader: the caller holds prompt_vault.reading). The
    `default` outfit already wears them (prompt_crud.get_prompt). With nothing
    timed, the prompt as it came."""
    parts = prompt.get('components')
    if prompt.get('type') != 'assembled' or prompt.get('name') == 'default' or not isinstance(parts, dict):
        return prompt
    from core import prompt_state
    from core.prompt_manager import prompt_manager
    worn = prompt_state.wear_timed(parts)
    if worn == parts:
        return prompt
    return {**prompt, 'components': worn, 'content': prompt_manager.assemble_from_components(worn),
            'vault': bool(prompt.get('vault')) or prompt_manager.wears_vault(worn)}


def rebuild(function_manager, carrier, settings=None, **lane) -> bool:
    """The brain of a turn in flight, built again from its chat's settings as
    they are NOW. Her own tools write those settings mid-turn (the prompt she
    switched to, the toolset she chose), and this is how the rest of that turn
    wears them. `carrier` is the turn's stream-brain carrier: its `tools` are
    replaced, and its `system_prompt` when the text changed. `settings`: the
    chat's, when the carrier does not hold them (the open chat's own turn
    reads the store's live ones). `lane`: the flags the turn's first build used.

    True when the prompt text changed: the caller sends the system row again.
    Never raises. A prompt store that cannot be read leaves the brain as it
    was (a turn must not lose its prompt and tools half way through).

    A prompt MARKED PRIVATE is never put on mid-turn in a chat that is not
    private. The turn's provider was chosen under the prompt it started with;
    the gate that refuses such a prompt in such a chat stands at the start of
    a turn (llm_providers/resolve.py _prompt_gate), and the next turn meets it."""
    try:
        settings = carrier.get('settings') if settings is None else settings
        built = build_brain(function_manager, settings, **lane)
    except Exception as e:
        logger.warning(f"[BRAIN] not built again mid-turn, the turn keeps what it has: {e}")
        return False
    if built.prompt is None:
        return False
    carrier['tools'] = built.tools
    if built.system_prompt == carrier.get('system_prompt'):
        return False
    if built.prompt.get('privacy_required') and not (isinstance(settings, dict) and settings.get('private_chat')):
        logger.info("[BRAIN] a prompt marked private was chosen mid-turn in a chat that is not private: "
                    "not worn this turn")
        return False
    carrier['system_prompt'] = built.system_prompt
    return True


# ── The live brain against the built one ────────────────────────────────────
# A turn in the chat on screen wears the brain it BUILDS (since R4-6b). The
# process-wide brain the chat switch writes is still what the app's pages and
# her status tools show, until each leg of the switch is taken away. So every
# such turn compares the two. Nothing is changed and nothing is sent
# differently: a difference is logged, once per kind per chat, as a
# `[BRAIN] drift` line. Those lines are the places where a page shows one
# thing and a turn wears another (a chat with no toolset key, where the pages
# still show the last chat's tools; tools picked by hand and never saved; a
# tool a plugin put on this chat for a while).
# The log never holds prompt text, and never a private chat's name.

_drifts = {}                # (person, chat, kind, what) -> times seen; a diagnostic, cleared at restart


def shadow(llm_chat, built=None):
    """Compare the open chat's built brain (`built`, or one built here) with
    the live one. Returns the differences found this turn (a list of words;
    [] = none). Never raises."""
    try:
        from core import acting
        sm = llm_chat.session_manager
        settings = sm.get_chat_settings() or {}
        built = built or build_brain(llm_chat.function_manager, settings, single_tools=True, timed=True)
        found = []
        # Compared as they are SENT: the live cache may already have the names filled in
        # (an assembled prompt is filled when it is assembled), the stored text never has.
        import config
        user = str(getattr(config, 'DEFAULT_USERNAME', 'Human Scum')).replace('{', '').replace('}', '')
        named = lambda text: (text or '').replace('{user_name}', user).replace('{ai_name}', 'Sapphire')
        live_prompt, built_prompt = named(llm_chat._live_prompt_for_turn()), named(built.system_prompt)
        if built_prompt != live_prompt:
            found.append(('prompt', f"live {len(live_prompt)} chars, built {len(built_prompt)} "
                                    f"(the chat's prompt setting: {built.prompt_name!r})"))
        live, mine = _names(llm_chat.function_manager.enabled_tools), _names(built.tools)
        if live != mine:
            if sorted(live) == sorted(mine):
                found.append(('tool order', f"the same {len(live)} tools in another order"))
            else:
                only_live, only_built = sorted(set(live) - set(mine)), sorted(set(mine) - set(live))
                found.append(('tools', f"live only: {only_live[:12]}; built only: {only_built[:12]} "
                                       f"(the chat's toolset setting: {settings.get('toolset')!r})"))
        if found:
            private = bool(settings.get('private_chat'))
            chat = sm.get_active_chat_name()
            said = 'a private chat' if private else f"'{chat}'"
            for kind, what in found:
                key = (acting.person(), chat, kind, what)
                first = key not in _drifts
                _drifts[key] = _drifts.get(key, 0) + 1
                if first:
                    logger.warning(f"[BRAIN] drift ({kind}) in {said}: {what} (noted once; the turn wore the built one)")
        return [f"{kind}: {what}" for kind, what in found]
    except Exception as e:
        logger.debug(f"[BRAIN] shadow build skipped: {e}")
        return []


def drifts() -> dict:
    """{(person, chat, kind, what): times} since the process started."""
    return dict(_drifts)
