# core/brain.py - what a turn wears, built for that turn (v3 rung 4, R4-4).
#
# A turn's brain is its prompt and its tools. Every turn builds its own from
# its chat's stored settings: the chat on screen, a satellite or a phone call,
# her cadence tick, an MCP ask, a room's seat, a guest Sapphire, the prompt
# preview. The pages that show a chat's tools read the same build. That build
# existed as four copies beside a process-wide one the chat switch wrote, each
# a little different, and two of the bugs the turn golden caught lived in the
# gaps between them (tests/test_turn_golden.py). This is the one copy.
#
# build_brain is PURE: it reads the prompt store and the tool registry and
# writes nothing. It never raises on content: a prompt that is gone falls back
# to the default outfit and a toolset that cannot be resolved gives no tools,
# because a raise here would drop a heartbeat or a wake-word turn.
#
# Nothing else holds a turn's prompt or tools (R4-6d): the process-wide prompt
# cache the chat switch wrote is gone, as the tool list and the spice went
# before it. While both existed, every typed turn compared the two (`shadow`,
# a `[BRAIN] drift` log line); with one source there is nothing to compare.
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
    missing_prompt: Optional[str] = None   # a prompt the chat names that is not there (it then wears `default`)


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
    prompt = missing = None
    try:
        # Rendered FOR this chat (the vault's reader rule, core/prompt_vault.py):
        # an ordinary chat's turn gets no vault text while the vault is open.
        # `default` is the outfit the person wears, and in an ordinary chat
        # only while that outfit is ordinary (prompts.default_for).
        private = bool(settings.get('private_chat'))
        with prompt_vault.reading(private):
            prompt = prompts.get_prompt(name)
            if name == 'default':
                prompt = prompts.default_for(private, prompt)
            if not isinstance(prompt, dict):
                # A name that is not there: the default outfit this turn, never
                # the literal "System prompt not loaded.". Usually it is not
                # there YET (a plugin's costume between a reload and its
                # re-registration, a vault prompt while the vault is locked):
                # the chat's setting is the person's, it stays, and the turn
                # says so (`missing_prompt`).
                missing = name
                prompt = prompts.default_for(private, prompts.get_prompt('default'))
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
                 tools if isinstance(tools, list) else None, label, dangling, missing if prompt else None)


def prompt_shown(built) -> dict:
    """A built brain's prompt as a page shows it. `name`: the prompt the chat
    WEARS (`default` when the one it names is not there); `asked`: the name in
    the chat's settings. `privacy_required` answers for every reader (a vault
    prompt this chat may not read still says it is private)."""
    prompt = built.prompt if isinstance(built.prompt, dict) else {}
    if built.mode == 'assembled':
        parts = prompt.get('components')
        pieces = {k: v for k, v in (parts if isinstance(parts, dict) else {}).items() if not str(k).startswith('_')}
    else:
        pieces = {'character': 'monolith', 'location': 'n/a', 'goals': 'n/a'} if prompt else {}
    return {"name": 'default' if built.missing_prompt else built.prompt_name,
            "asked": built.prompt_name, "missing": built.missing_prompt,
            "mode": built.mode, "components": pieces,
            "char_count": len(built.system_prompt or ''),
            "privacy_required": bool(prompt.get('privacy_required'))}


def may_name(prompt_name) -> bool:
    """May a missing prompt's NAME be said (a notice, a log line)? Not while
    the vault is locked and may hold a prompt of that name: a sealed name is
    not ours to print."""
    try:
        from core import prompt_vault
        state = prompt_vault.vault_status()
        if state.get('exists') and not state.get('unlocked'):
            return prompt_vault.sealed_prompt(prompt_name) is False
        return True
    except Exception:
        return False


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
    sm = llm_chat.session_manager
    settings = sm.get_chat_settings() or {}
    kept = getattr(sm, 'open_kept_from_key', None)
    if callable(kept) and kept(carried=True) is True:        # (a key's own turn by name carries its chat: its brain, as ever)
        # An API key asks what the open chat wears, and the open chat is private. The store hands it
        # the flag alone, and a brain built from the flag alone is "a private chat on `default`": the
        # worn outfit, vault pieces rendered. So /api/system/prompt, /api/system/status and /api/init
        # gave a key the private chat's persona whenever the door's own list missed them. It is shown
        # what an ordinary chat with no settings wears.
        settings = {}
    return build_brain(llm_chat.function_manager, settings, single_tools=True, timed=True)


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
