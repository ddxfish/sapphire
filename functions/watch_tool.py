"""Watch tools - she hands a tool call to a loop and is told when its answer changes.

`watcher_start` starts a watcher on the chat this turn runs in: one of the
tools she has now, with the arguments she gives, looked at every so many
seconds with no model in sight. When the answer changes she gets ONE turn in
this chat saying what changed. `watcher_list` lists hers, `watcher_stop` ends
one. (One prefix, so the three sit together in a tool list: Krem 2026-12-25.
They were `watch` and `watchers` for two days on the dev branch only.)

The loop, what "changed" means and what is kept are core/continuity/watchers.py.
This file is the door from a turn: it reads the caller's chat and tools, looks
ONCE at once (so a wrong argument is an answer now, not a watcher that fails in
the dark), and makes the task.
"""
import logging
from datetime import timedelta

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = "\U0001F441"
TOOL_CATEGORY = 'agents'
AVAILABLE_FUNCTIONS = ['watcher_start', 'watcher_list', 'watcher_stop']

TOOLS = [
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "watcher_start",
            "description": (
                "Leave one of your tools that READS running on a loop in the background and be told in this chat when "
                "its answer changes: a command's output, a device's status, a search. Use it instead of calling the "
                "tool again and again. Only that tool's answer is looked at, so watch a call whose answer would show "
                "what you wait for (an inbox list shows subjects, never a mail's body: search for it). "
                "when: 'changes' (default) any difference; 'contains' / 'gone' `text` appears / leaves; 'above' / "
                "'below' the number in the answer crosses `text`. `only` narrows all of them to the answer's lines "
                "that have a word in them, the way to watch ONE reading of a device. "
                "Examples: device_status {device: rover}, only 'battery', below 20. search_emails {sender: ann}, "
                "changes. run_command {command: 'tail -n 3 build.log'}, contains 'DONE'. "
                "It ends after `reports` reports or `minutes`, whichever comes first. The tool runs at every look: a "
                "shell command must only read."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "description": "A tool you have now"},
                    "params": {"type": "object", "description": "That tool's own arguments, e.g. {\"device\": \"desk-lamp\"}. Omit only for a tool that needs none"},
                    "when": {"type": "string", "enum": ["changes", "contains", "gone", "above", "below"]},
                    "text": {"type": "string", "description": "contains / gone: the text. above / below: the number"},
                    "only": {"type": "string", "description": "Look only at the answer's lines that have this in them, e.g. battery"},
                    "every": {"type": "integer", "description": "Seconds between looks, 10 to 3600 (default 30)"},
                    "minutes": {"type": "integer", "description": "How long to watch, 1 to 60 (default 15)"},
                    "reports": {"type": "integer", "description": "Changes to report before it ends, 1 to 10 (default 1)"},
                    "note": {"type": "string", "description": "A line to yourself, given back with each report"},
                    "aloud": {"type": "boolean", "description": "Say your answer to a report on the speakers"}
                },
                "required": ["tool"]
            }
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "watcher_list",
            "description": "Your running watchers, with their ids.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "watcher_stop",
            "description": "End one of your watchers before its time.",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "From watcher_list or the watcher's own report"}},
                "required": ["id"]
            }
        }
    },
]

PRIVATE_CHAT_MSG = ("Nothing is being watched: this chat is private, and what a watcher looks at is kept in the task "
                    "file, which is not encrypted. Call the tool yourself when you want to know, or ask again from an "
                    "ordinary chat.")


def _chat() -> str:
    """The chat THIS turn runs in ('' on a turn with no chat)."""
    try:
        from core.api_fastapi import get_system
        return get_system().llm_chat.session_manager._effective_chat_name() or ''
    except Exception:
        return ''


def _mine(system, watchers, shown=True) -> list:
    """The acting person's own running watchers that she started. shown=True:
    only the ones she may be TOLD of from here - not one whose chat is private
    or sealed now (its name would be said in this chat, to this chat's model),
    nor one an API key's turn cannot see. The cap counts them all."""
    from core import acting
    from core.continuity.scheduler import task_type
    me = acting.person()
    return [t for t in system.continuity_scheduler.list_tasks()
            if task_type(t) == 'watch' and t.get('source') == watchers.HERS and t.get('enabled', True)
            and (me is None or acting.task_owner(t) == me)
            and not (shown and watchers.chat_refusal(system, str(t.get('chat_target') or '')))]


def _line(task, watchers) -> str:
    config = task.get('trigger_config') or {}
    ends = watchers.until(task)
    live = task.get('watch_live') or {}
    return (f"{task['id'][:8]}  {watchers._call(config)}  {config.get('when')}"
            + (f" {config.get('text')}" if config.get('when') in watchers.NUMBERED
               else f" \"{config.get('text')}\"" if config.get('text') else '')
            + f", every {config.get('every')} s, in '{task.get('chat_target')}'"
            + (f", until {watchers._clock(ends)}" if ends else '')
            + (f"  [{live['words']}]" if live.get('words') else ''))


def _start(a, system):
    from core.chat.function_manager import turn_tools
    from core.continuity import watchers
    from functions.schedule_tool import _private_chat
    if _private_chat():
        return PRIVATE_CHAT_MSG, False
    scheduler = system.continuity_scheduler
    chat = _chat()
    if not chat:
        return "This turn has no chat a watcher could report to.", False
    tool = str(a.get('tool') or '').strip()
    given = turn_tools.get()
    if given is None:
        given = set(system.llm_chat.function_manager.tools_here())
    if tool not in given:
        return f"'{tool}' is not one of your tools in this chat, so it cannot be watched here.", False
    if len(_mine(system, watchers, shown=False)) >= watchers.HERS_MAX:
        return (f"You have {watchers.HERS_MAX} watchers running, the most at once. "
                "End one first: watcher_list() shows them, watcher_stop(id) ends one."), False

    least, most, unasked = watchers.HERS_MINUTES
    ends = watchers._now() + timedelta(minutes=watchers._int(a.get('minutes'), least, most, unasked))
    least, most, unasked = watchers.HERS_REPORTS
    task = {
        "type": "watch", "chat_target": chat, "source": watchers.HERS, "emoji": EMOJI,
        "initial_message": str(a.get('note') or '').strip()[:500],
        "trigger_config": {
            "tool": tool, "params": a.get('params'), "when": a.get('when'), "text": a.get('text'), "only": a.get('only'),
            "every": watchers._int(a.get('every'), watchers.EVERY_MIN, watchers.HERS_EVERY_MAX, watchers.EVERY_DEFAULT),
            "reports": watchers._int(a.get('reports'), least, most, unasked),
            "speak": a.get('aloud') is True, "until": ends.isoformat(),
        },
    }
    try:
        task["trigger_config"] = config = watchers.check(system, task)
    except ValueError as e:
        return f"Nothing is being watched: {e}", False

    # One look now, the way every later look will run. A wrong argument or a
    # tool that fails is told here, and what it answers is where the watch starts.
    kind, text = watchers.look(system, task)
    if kind != 'ok':
        return f"Nothing is being watched: the first look did not work.\n{text}", False
    # What it will look at, said back to her: the whole answer, or the lines `only` leaves, and for
    # above / below the number read from them. A watcher pointed at nothing is refused here, in words.
    looked, shown = watchers.part(config, text), watchers._cut(text, watchers.SHOWN_BEFORE)
    if config.get('only') and not looked.strip():
        return (f"Nothing is being watched: no line of the answer has \"{config['only']}\" in it.\n{shown}"), False
    state, reads = {'seen': watchers.mark(looked)}, None
    if config['when'] in watchers.NUMBERED:
        reads = watchers.reading(config, text)
        if reads is None:
            return (f"Nothing is being watched: there is no number to compare in what it would look at. "
                    f"Name the reading with only, e.g. only=\"battery\".\n{shown}"), False
    if config['when'] != 'changes':
        if watchers._is_met(config, text):
            is_now = (f"already reads {reads:g}, {config['when']} {config['text']}," if reads is not None
                      else f"already contains \"{config['text']}\"" if config['when'] == 'contains'
                      else f"does not contain \"{config['text']}\"")
            return f"Nothing is being watched: the answer {is_now} right now.\n{shown}", True
        state['met'] = False

    task["name"] = watchers._call(config)[:60]
    try:
        made = scheduler.create_task(task, trusted=True)        # trusted: "she started this one" (its source) is hers to say
    except ValueError as e:
        return f"Nothing is being watched: {e}", False
    scheduler.watchers.adopt(made['id'], looked, state, config['every'])
    waits = {'changes': 'that changes', 'contains': f"it contains \"{config['text']}\"",
             'gone': f"\"{config['text']}\" is gone from it",
             'above': f"it reads above {config['text']}", 'below': f"it reads below {config['text']}"}[config['when']]
    # contains / gone: the text is looked for in an answer like the one below and nowhere else. Said, because
    # a list that never shows it (an inbox's subjects, for a word in a mail's body) is watched for nothing.
    where = ''
    if config['when'] in ('contains', 'gone'):
        where = (f" Only an answer like the one below is searched for \"{config['text']}\": if it could not show "
                 f"there, end this one (watcher_stop) and watch a call that would.")
    if reads is not None:
        where = f" It reads {reads:g} now."
    now = (f"The part it looks at:\n{watchers._cut(looked, watchers.SHOWN_BEFORE)}\nThe whole answer:\n{shown}"
           if config.get('only') else f"Right now it answers:\n{shown}")
    return (f"Watching {watchers._call(config)} every {config['every']} s until {watchers._clock(ends)} "
            f"(id {made['id'][:8]}). You will be told in this chat when {waits}; nothing more to do until then.{where}\n"
            f"{now}"), True


def _list(system):
    from core.continuity import watchers
    mine = _mine(system, watchers)
    if not mine:
        return "You have no watchers running.", True
    return "Your watchers:\n" + "\n".join(_line(t, watchers) for t in mine), True


def _stop(a, system):
    from core.continuity import watchers
    stop = str(a.get('id') or '').strip().lower()
    if not stop:
        return "Which one? Give its id: watcher_list() shows them.", False
    hits = [t for t in _mine(system, watchers) if t['id'].lower().startswith(stop)]
    if len(hits) != 1:
        return (f"No watcher of yours has the id '{stop}'." if not hits
                else f"'{stop}' fits {len(hits)} watchers: give more of the id."), False
    system.continuity_scheduler.delete_task(hits[0]['id'])
    return f"Ended: {_line({**hits[0], 'watch_live': None}, watchers)}", True       # not "[watching]" on one just ended


def execute(function_name, arguments, config_obj=None):
    a = arguments if isinstance(arguments, dict) else {}
    try:
        from core.api_fastapi import get_system
        system = get_system()
        if not system or not getattr(system, 'continuity_scheduler', None):
            return "Watchers are not up yet. Is Sapphire fully started?", False
        if function_name == 'watcher_start':
            return _start(a, system)
        if function_name == 'watcher_list':
            return _list(system)
        if function_name == 'watcher_stop':
            return _stop(a, system)
        return f"Unknown function: {function_name}", False
    except Exception as e:
        logger.error(f"{function_name} failed: {type(e).__name__}: {e}", exc_info=True)
        return f"{function_name} failed: {type(e).__name__}", False
