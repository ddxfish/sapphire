# core/continuity/watchers.py - one of her tools, run on a loop until its answer changes
#
# She could wait for something only by calling a tool again and again inside a
# turn, or not at all. A watcher is that loop taken off her hands: a tool and
# its arguments, looked at every so many seconds with no model in sight, and
# ONE turn in its chat the moment the answer changes (Krem, 2026-12-24).
#
# A watcher belongs to a chat, and the chat is its brain:
#
#   the look    runs the tool as a turn of that chat would - the chat's tools
#               as its next turn builds them (core/brain.py) with the turn's
#               own fences, its scopes, the task's owner acting, the API key
#               that made it as its cap. A tool the chat no longer has is not
#               run.
#   the report  is a turn of that chat, through its inbox (core/chat/inbox.py):
#               the lane an agent's report takes. It waits behind a live turn,
#               and the chat answers with its own persona, model and tools.
#
# So a watcher has no prompt, toolset or model of its own. It is a task of
# type `watch` in the scheduler's file (the Triggers page lists it, the task
# routes make and change it, its owner and its key are the task's), and this
# file is its clock and its eyes.
#
# A WATCHER ONLY LOOKS. Nobody is there when it runs, and it runs hundreds of
# times: a tool that sends, switches, pays or saves would do that at every
# look. So a tool that declares `writes` is not watchable, unless it also
# declares `watchable` (a shell command: what it does is its argument, which
# she or the person wrote). Nor are the tools that change her or start other
# work (BLOCKED_CATEGORIES).
#
# What "changed" means (trigger_config.when):
#   changes    the answer differs from the last one seen. The first look only
#              sets what "the last one" is.
#   contains   `text` is in the answer now and was not at the last look.
#   gone       `text` is no longer in the answer.
# A look that FAILS is never a change: a tool's error, a device off the
# network, a tool the chat lost. After FAILS_TOLD in a row she is told once.
#
# Kept on disk (task["watch_state"]): a hash of the last answer, never the
# answer; whether the condition was met; how many reports went out. So a
# change while Sapphire was off is still seen at the first look after, and no
# tool output sits in the task file. The answer itself is kept in memory only,
# cut short, to show "before" beside "now".
#
# Private chats: not in this version (Krem's ruling, 2026-12-24). The task file
# is plain text, as it is for schedule_task. A watcher is refused for a private
# chat, and one whose chat BECAME private does not look, and says nothing,
# until the chat is ordinary again.
import contextvars
import copy
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime

from core import acting

logger = logging.getLogger(__name__)

WHEN = ('changes', 'contains', 'gone', 'above', 'below')
NUMBERED = ('above', 'below')     # these compare a number read from the answer; `text` is the value to cross
EVERY_MIN, EVERY_MAX, EVERY_DEFAULT = 10, 86400, 30     # seconds between two looks
PARAMS_MAX = 4000           # characters of a watcher's arguments, as JSON
TEXT_MAX = 200              # characters of what contains / gone look for
ANSWER_MAX = 200_000        # characters of an answer that are compared: its start and its end
SHOWN, SHOWN_BEFORE = 2000, 600     # characters of an answer she is shown: now, and before
FAILS_TOLD = 3              # failed looks in a row before she is told (once per run of failures)
FIRE_GAP = 60.0             # seconds between two reports of one watcher, whatever its pace
FLOOD_REPORTS, FLOOD_WINDOW = 12, 3600.0    # this many reports within this many seconds: it is switched off
LOOKS_AT_ONCE = 4           # looks running at the same moment, all watchers together
STUCK_AFTER = 120.0         # a look running longer than this (and 3 of its paces) is called stuck on the page
MAX_WATCHERS = 20           # on an install (the scheduler's cap for the type)
TICK = 1.0
BOOT_GRACE = 45.0           # seconds after a start before the first look: tools that connect late (MCP servers) are there by then

HERS = 'ai_watch'           # task["source"] of one she started with her `watcher_start` tool
HERS_MAX = 5                # running at once, per person
HERS_MINUTES = (1, 60, 15)          # how long hers lives: least, most, unasked
HERS_REPORTS = (1, 10, 1)           # how many changes hers reports before it ends
HERS_EVERY_MAX = 3600

# Not watchable: the tools that change HER (prompt, voice, model, toolset,
# scene) and the ones that start or steer other work (agents, schedule_task,
# ask_user, the watch tools). They are turns' own tools.
BLOCKED_CATEGORIES = frozenset({'meta_danger', 'agents'})

PRIVATE = ("A watcher cannot report into a private chat in this version: what it watches is kept in the task file, "
           "which is not encrypted.")
ROOM = "A watcher cannot report into a chat room or a room seat."
NOT_JSON = "The tool's arguments must be a JSON object, for example {\"device\": \"bedroom-lamp\"}."


def _now():
    try:
        from core import clock
        return clock.now()
    except Exception:
        return datetime.now().astimezone()


def _clock(when) -> str:
    return when.strftime('%I:%M %p').lstrip('0')            # no %-I: Windows has none


def _int(value, least, most, unasked):
    try:
        if isinstance(value, bool) or value in (None, ''):
            return unasked
        return max(least, min(most, int(float(value))))
    except (TypeError, ValueError, OverflowError):
        return unasked


def every(task) -> int:
    return _int((task.get('trigger_config') or {}).get('every'), EVERY_MIN, EVERY_MAX, EVERY_DEFAULT)


def until(task):
    """When this watcher ends (an aware datetime), or None: it stands."""
    raw = (task.get('trigger_config') or {}).get('until')
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(str(raw))
        return when if when.tzinfo else when.replace(tzinfo=_now().tzinfo)      # no zone given: the person's clock
    except ValueError:
        return None


def unwatchable(fm, tool) -> str:
    """Why this tool cannot be watched, or ''."""
    meta = fm.tool_meta(tool)
    if meta is None:
        return f"There is no tool named '{tool}' (is its plugin on?)."
    if not isinstance(meta, dict):
        return ''
    if meta.get('category') in BLOCKED_CATEGORIES:
        return f"'{tool}' cannot be watched: it changes her or starts other work, and a watcher only looks."
    if meta.get('writes') and not meta.get('watchable'):
        return (f"'{tool}' cannot be watched: it does something each time it runs (it sends, switches or saves), "
                "and a watcher runs it again and again with nobody there. Watch a tool that reads.")
    return ''


def takes(fm, tool) -> tuple:
    """(the arguments a tool declares, the ones it needs), each a list of
    names. Two empty lists for a tool that declares none or is not known."""
    for t in getattr(fm, 'all_possible_tools', None) or ():
        f = t.get('function') if isinstance(t, dict) else None
        if isinstance(f, dict) and f.get('name') == tool:
            schema = f.get('parameters') if isinstance(f.get('parameters'), dict) else {}
            props = schema.get('properties') if isinstance(schema.get('properties'), dict) else {}
            needs = [k for k in (schema.get('required') or ()) if isinstance(k, str)]
            return ([] if schema.get('additionalProperties') else list(props)), needs
    return [], []


def args_refusal(fm, tool, params) -> str:
    """Why a tool cannot be watched with these arguments, or ''.

    A tool called without an argument it needs often answers anyway, and says
    it worked: device_status with no device lists every device. A watcher on
    that answer looks for ever at something that will never show what was
    waited for, and nothing is ever said (the first two watchers Sapphire made
    for herself, 2026-12-25: both stood with no arguments). So what the tool
    itself declares is asked here, before the first look: an argument it needs
    is there, and none is given that it does not have."""
    has, needs = takes(fm, tool)
    missing = [k for k in needs if params.get(k) in (None, '')]
    unknown = [k for k in params if has and k not in has]
    if not missing and not unknown:
        return ''
    why = []
    if missing:
        why.append(f"'{tool}' needs {', '.join(missing)}")
    if unknown:
        why.append(f"'{tool}' has no argument named {', '.join(unknown)}")
    example = json.dumps({k: '...' for k in (needs or has[:1])})
    return ('; '.join(why) + f". Its arguments go in params, as an object: params={example}. "
            + (f"It takes: {', '.join(k + (' (needed)' if k in needs else '') for k in has)}." if has else ''))


def chat_state(system, chat) -> tuple:
    """(state, settings) of a watcher's chat, as it IS: 'ok' with its settings,
    else 'private' (private, sealed in the vault, or not readable right now),
    'room', or 'gone'. Never words for anybody: see chat_refusal."""
    sm = system.llm_chat.session_manager
    try:
        settings = sm.read_chat_settings(chat)
    except Exception:
        return 'private', None                  # cannot be read right now: nothing is run, nothing is ended
    if settings is None:
        # None is "missing", "sealed" and "kept from the API key that is acting" alike
        try:
            exists = sm.chat_exists(chat)
        except Exception:
            exists = True
        return ('private' if exists else 'gone'), None
    if not isinstance(settings, dict):
        return 'private', None
    if settings.get('private_chat'):
        return 'private', None
    if settings.get('mode') in ('room', 'seat'):
        return 'room', None
    return 'ok', settings


def chat_refusal(system, chat) -> str:
    """Why `chat` cannot be given a watcher, in words for whoever asked, or ''."""
    gone = f"There is no chat named '{chat}'."
    kept = getattr(system.llm_chat.session_manager, 'kept_from_key', None)
    if callable(kept) and kept(chat) is True:
        return gone                         # a private chat, asked about by an API key: as a chat that is not there
    return {'ok': '', 'private': PRIVATE, 'room': ROOM, 'gone': gone}[chat_state(system, chat)[0]]


def check(system, data) -> dict:
    """A watch task's trigger_config, read and made clean, or ValueError in
    words for the person (the routes answer 400) or for her (the tool's
    answer). `data`: the task as it will be (type, chat_target, trigger_config)."""
    raw = data.get('trigger_config')
    raw = raw if isinstance(raw, dict) else {}
    tool = str(raw.get('tool') or '').strip()
    if not tool:
        raise ValueError("A watcher needs a tool to run.")
    why = unwatchable(system.llm_chat.function_manager, tool)
    if why:
        raise ValueError(why)
    params = raw.get('params')
    if isinstance(params, str):
        try:
            params = json.loads(params) if params.strip() else {}
        except ValueError:
            raise ValueError(NOT_JSON)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError(NOT_JSON)
    if len(json.dumps(params, ensure_ascii=False, default=str)) > PARAMS_MAX:
        raise ValueError(f"The tool's arguments are too long for a watcher ({PARAMS_MAX} characters at most).")
    why = args_refusal(system.llm_chat.function_manager, tool, params)
    if why:
        raise ValueError(why)
    when = str(raw.get('when') or 'changes').strip().lower()
    if when not in WHEN:
        raise ValueError(f"A watcher reports when the answer {' / '.join(WHEN)}, not '{when}'.")
    text = str(raw.get('text') or '').strip()[:TEXT_MAX]       # a space after "DONE" would never be found
    if when in NUMBERED:
        value = _number(text)
        if value is None:
            raise ValueError(f"'{when}' needs a number in text: the value to cross, for example text=\"20\".")
        text = f"{value:g}"
    elif when != 'changes' and not text:
        raise ValueError(f"'{when}' needs the text to look for.")
    only = str(raw.get('only') or '').strip()[:TEXT_MAX]
    chat = str(data.get('chat_target') or '').strip()
    if not chat or chat == '__locked__':
        raise ValueError("A watcher needs a chat to report to.")
    why = chat_refusal(system, chat)
    if why:
        raise ValueError(why)
    clean = {'tool': tool, 'params': params, 'when': when, 'text': text if when != 'changes' else '',
             'every': _int(raw.get('every'), EVERY_MIN, EVERY_MAX, EVERY_DEFAULT),
             'speak': raw.get('speak') is True,
             'reports': _int(raw.get('reports'), 0, 1000, 0)}
    if only:
        clean['only'] = only
    if raw.get('until'):
        ends = until({'trigger_config': {'until': raw['until']}})
        if ends is None:
            raise ValueError("A watcher's end is a date and time (ISO 8601).")
        clean['until'] = ends.isoformat()
    return clean


def watched(task) -> tuple:
    """What a watcher looks AT and where it looks from: a change to any of
    these makes it another watcher, and what was seen so far no longer applies
    (another chat has other scopes: the same call can answer differently)."""
    config = task.get('trigger_config') if isinstance(task, dict) else None
    config = config if isinstance(config, dict) else {}
    return (str((task or {}).get('chat_target') or ''), config.get('tool'),
            json.dumps(config.get('params'), sort_keys=True, default=str),
            config.get('when') or 'changes', config.get('text') or '', config.get('only') or '')


# --- one look -------------------------------------------------------------------

def _said(result) -> str:
    """A tool's answer as text (an answer with pictures: its words), no longer
    than ANSWER_MAX: a longer one is its start, its end and how much was between."""
    if isinstance(result, dict):
        if isinstance(result.get('text'), str):
            text = result['text']
        else:
            try:
                text = json.dumps(result, ensure_ascii=False, default=str, sort_keys=True)
            except Exception:
                text = str(result)
    else:
        text = '' if result is None else str(result)
    if len(text) > ANSWER_MAX:
        half = ANSWER_MAX // 2
        text = f"{text[:half]}\n[... {len(text) - ANSWER_MAX} characters left out ...]\n{text[-half:]}"
    return text


def mark(text) -> str:
    """What is kept of an answer: its hash, with a device answer's time of day
    taken off first (every device answer begins with the minute it was given:
    compared whole, a lamp would "change" every minute)."""
    try:
        from functions.devices import unstamped
        text = unstamped(text)
    except Exception:
        pass
    return hashlib.sha256(' '.join(str(text).split()).encode('utf-8', 'replace')).hexdigest()[:32]


def _fenced(fm, tools, chat, settings) -> list:
    """What the chat's own turn takes off its tools before the model sees them
    (chat_streaming's _filtered_enabled_tools): the document fence, then the
    plugins' tools_filter hook - a story's scenario fence. The same two calls.
    A turn fails OPEN there, with a model still choosing; a look has nobody
    choosing, so a fence that cannot be asked raises and the look fails."""
    from core import documents
    from core.hooks import hook_runner, HookEvent
    tools = documents.fence_tools(list(tools or []), chat, fm.all_possible_tools, settings.get('rag_context'))
    event = HookEvent(chat_name=chat, tools=list(tools))
    hook_runner.fire("tools_filter", event)
    if not isinstance(event.tools, list):
        raise TypeError(f"a tools_filter handler left tools as {type(event.tools).__name__}")
    kept = {t['function']['name'] for t in event.tools if isinstance(t, dict) and 'function' in t}
    return [t for t in tools if t.get('function', {}).get('name') in kept]


def see(system, task) -> tuple:
    """One look: ('ok', the tool's answer) | ('fail', why) | ('hold', why) |
    ('gone', why). `hold`: nothing was run and there is nothing to report (its
    chat is private now, sealed, or not readable). `gone`: its chat is no more,
    or is a room now: there is nowhere to report to. Run it through look(): it
    sets the scopes of the watcher's chat, as that chat's turn does."""
    config = task.get('trigger_config') or {}
    chat, tool = str(task.get('chat_target') or ''), str(config.get('tool') or '')
    llm = system.llm_chat
    fm, sm = llm.function_manager, llm.session_manager
    state, settings = chat_state(system, chat)
    if state == 'private':
        return 'hold', PRIVATE
    if state != 'ok':
        return 'gone', ROOM if state == 'room' else "its chat is no more"       # (no name: these words are logged)
    why = unwatchable(fm, tool)
    if why:
        return 'fail', why
    from core.brain import build_brain
    from core.chat import stream_brain
    from core.chat.function_manager import reset_scopes, set_tool_context
    from core.chat.llm_providers.resolve import read_by_cloud
    built = build_brain(fm, settings, single_tools=True)
    names = {t['function']['name'] for t in (fm.cap_tools(_fenced(fm, built.tools, chat, settings)) or [])
             if isinstance(t, dict) and 'function' in t}
    if tool not in names:
        return 'fail', f"'{tool}' is not among the tools of its chat any more."
    # The chat's scopes, as its own turn sets them (chat_streaming), in this context.
    reset_scopes()
    fm.apply_scopes(settings)
    fm.set_rag_scope(f"__rag__:{chat}")
    scopes = fm.snapshot_scopes()
    set_tool_context(scopes, chat=chat, persona=settings.get('prompt'), toolset=built.toolset,
                     # her answer to a report is read by whatever model this chat runs on later
                     reader='cloud' if settings.get('reads_as_cloud') or read_by_cloud(settings) else None,
                     channel='watcher')
    # No chat to WRITE to: a look is not a turn. The chatless carrier makes a
    # tool that would change "this chat" refuse, instead of changing the chat
    # the person has open (stream_brain's ephemeral contract).
    carried = stream_brain.set_override(sm.make_ephemeral_override(dict(settings)))
    try:
        result, ok = fm.execute_function(tool, copy.deepcopy(config.get('params') or {}), scopes=scopes,
                                         allowed_tools=names, with_success=True)
    except Exception as e:
        return 'fail', f"{type(e).__name__}: {e}"[:300]
    finally:
        stream_brain.reset_override(carried)
    text = _said(result)
    return ('ok', text) if ok else ('fail', text[:300] or 'the tool failed with no words')


def look(system, task) -> tuple:
    """see(), in a context of its own: the caller's scopes, its tool context
    and the chat it carries are as they were when this returns. A fault of
    ours on the way to the tool is a failed look, said like any other."""
    try:
        return contextvars.copy_context().run(see, system, task)
    except Exception as e:
        logger.error(f"[WATCH] a look could not be set up: {type(e).__name__}", exc_info=True)
        return 'fail', f"the watcher itself failed ({type(e).__name__})"


def _age(task, live) -> float:
    """Seconds this watcher has been watching (since it was made: a restart
    does not start the count again)."""
    try:
        made = datetime.fromisoformat(str(task.get('created')))
        made = made if made.tzinfo else made.replace(tzinfo=_now().tzinfo)
        return max(0.0, (_now() - made).total_seconds())
    except (TypeError, ValueError):
        return time.monotonic() - live.began


_NUMBER = re.compile(r'-?\d+(?:\.\d+)?')


def _number(text):
    """The first number in a piece of text, or None."""
    found = _NUMBER.search(str(text))
    return float(found.group()) if found else None


def part(config, text) -> str:
    """The part of an answer a watcher looks at: all of it, or with `only`
    the lines that have that word in them. A device's readout has ten
    readings and one of them is the one waited for: compared whole, the
    watcher reports the volume when it was asked about the battery. The time
    of day in front of a device answer is not part of it."""
    try:
        from functions.devices import unstamped
        text = unstamped(str(text))
    except Exception:
        text = str(text)
    only = str(config.get('only') or '').lower()
    if not only:
        return text
    return '\n'.join(line.strip() for line in text.splitlines() if only in line.lower())


def reading(config, text):
    """The number `above` / `below` compare: the first one after the `only`
    word on its line ("battery: 82%" -> 82), or with no `only` the first in
    the answer. None: there is no number there."""
    looked, only = part(config, text), str(config.get('only') or '').lower()
    if only:
        at = looked.lower().find(only)
        looked = looked[at + len(only):] if at >= 0 else ''
    return _number(looked)


def _is_met(config, text):
    """Is what a contains / gone / above / below watcher waits for true of
    this answer? None: above / below, and no number could be read."""
    when = config.get('when')
    if when in NUMBERED:
        now, value = reading(config, text), _number(config.get('text'))
        if now is None or value is None:
            return None
        return now > value if when == 'above' else now < value
    there = str(config.get('text') or '').lower() in part(config, text).lower()
    return there if when == 'contains' else not there


def waits_for(config, now=None) -> str:
    """What a watcher reports, in words: "now contains ...", "is below 20 (it reads 17)"."""
    when, text = config.get('when') or 'changes', config.get('text')
    if when in NUMBERED:
        return f"is {when} {text}" + (f" (it reads {now:g})" if now is not None else '')
    return {'contains': f"now contains \"{text}\"", 'gone': f"no longer contains \"{text}\""}.get(when, 'changed')


def _cut(text, room) -> str:
    """An answer cut to `room` characters, its start and its end kept."""
    text = str(text).strip()
    if len(text) <= room:
        return text
    head = room * 2 // 3
    return f"{text[:head]}\n[... {len(text) - room} characters left out ...]\n{text[-(room - head):]}"


def _call(config) -> str:
    """tool(arguments), short: what a report says was watched."""
    args = json.dumps(config.get('params') or {}, ensure_ascii=False, default=str)
    only = f" [only \"{config['only']}\"]" if config.get('only') else ''
    return f"{config.get('tool')}({args if len(args) <= 160 else args[:157] + '...'}){only}"


def _how_long(seconds) -> str:
    seconds = int(max(0, seconds))
    if seconds < 90:
        return f"{seconds} s"
    return f"{seconds // 60} min" if seconds < 5400 else f"{seconds / 3600:.1f} h"


class _Live:
    """A watcher's state in memory: gone at a restart, rebuilt at the first look."""
    __slots__ = ('next_at', 'looking', 'look_began', 'pace', 'ending', 'looks', 'fails', 'told_fail', 'before',
                 'last_at', 'fired_at', 'recent', 'words', 'began')

    def __init__(self, first_look_in=3.0):
        self.began = time.monotonic()
        self.looking = self.ending = False
        self.look_began, self.pace = 0.0, EVERY_DEFAULT
        self.afresh(first_look_in)

    def afresh(self, first_look_in=3.0):
        """As a watcher that has seen nothing yet (it was made, or WHAT it
        looks at was changed). A look still running stays counted as running."""
        self.next_at = time.monotonic() + first_look_in
        self.told_fail = False
        self.looks = self.fails = 0
        self.before = self.last_at = None
        self.fired_at, self.recent = 0.0, []
        self.words = 'waiting for its first look'


class Watchers:
    """The clock and the eyes of every `watch` task. One per scheduler."""

    def __init__(self, scheduler):
        self.s = scheduler
        self._live = {}
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._began = None              # when its clock started (None: not started, as in a test)
        self._slots = threading.Semaphore(LOOKS_AT_ONCE)

    # --- its clock ---

    def start(self):
        if self._running:
            return
        self._running = True
        self._began = time.monotonic()
        self._thread = acting.house(target=self._loop, daemon=True, name='Watchers')
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def _loop(self):
        while self._running:
            try:
                self.tick()
            except Exception as e:
                logger.error(f"[WATCH] tick failed: {type(e).__name__}: {e}", exc_info=True)
            time.sleep(TICK)

    def _tasks(self):
        from core.continuity.scheduler import task_type
        with self.s._lock:
            return [dict(t) for t in self.s._tasks.values() if task_type(t) == 'watch']

    def tick(self):
        """Start the look of every watcher whose time has come: the one that
        has waited longest first. One whose end has come is ended here, with
        no look and no slot: looks that hang must not keep it alive."""
        now, there, due = time.monotonic(), set(), []
        # A failed look at a tool that is not loaded YET would count towards "its check is failing".
        wait = 3.0 if self._began is None else max(3.0, BOOT_GRACE - (now - self._began))
        for task in self._tasks():
            tid = task['id']
            if not task.get('enabled', True):
                continue                        # off: its memory goes below, what it saw (on disk) stays
            there.add(tid)
            ends = until(task)
            with self._lock:
                live = self._live.setdefault(tid, _Live(wait))
                if ends is not None and _now() >= ends:
                    if live.ending:
                        continue
                    live.ending = True
                elif live.looking or now < live.next_at:
                    continue
                else:
                    due.append((live.next_at, tid, task, live))
                    continue
            self._begin(tid, slot=False)
        for _at, tid, task, live in sorted(due, key=lambda d: d[0]):
            if not self._slots.acquire(blocking=False):
                live.words = 'waiting: every look is busy'
                continue
            with self._lock:
                live.looking, live.look_began, live.pace = True, now, every(task)
                live.next_at = now + live.pace
            self._begin(tid, slot=True)
        with self._lock:
            for tid in set(self._live) - there:
                if not self._live[tid].looking:
                    self._live.pop(tid, None)

    def _begin(self, task_id, slot):
        try:
            acting.house(target=self._look, args=(task_id, slot), daemon=True, name=f"watch-{task_id[:8]}").start()
        except Exception:                       # no thread to be had: give back what this look was holding
            with self._lock:
                live = self._live.get(task_id)
                if live is not None:
                    live.looking = live.ending = False
            if slot:
                self._slots.release()
            raise

    def adopt(self, task_id, text, state, pace):
        """A watcher that was looked at once as it was made (her tool): what
        that look saw is where it starts, and its next look is a pace away."""
        live = _Live(first_look_in=pace)
        live.before, live.looks, live.last_at, live.words = _cut(text, SHOWN_BEFORE), 1, _now().isoformat(), 'watching'
        with self._lock:
            self._live[task_id] = live
        self.s.watch_keep(task_id, **state)

    def afresh(self, task_id):
        """What it looks at was changed: it has seen nothing yet."""
        with self._lock:
            live = self._live.get(task_id)
            if live is not None:
                live.afresh()

    def look_now(self, task_id) -> dict:
        """The Run button: one look at once, on the caller's thread."""
        with self.s._lock:
            task = self.s._tasks.get(task_id)
            on = bool(task and task.get('enabled', True))
            pace = every(task) if task else EVERY_DEFAULT
        if not on:
            return {"success": False, "error": "It is switched off." if task else "Task not found"}
        with self._lock:
            live = self._live.setdefault(task_id, _Live())
            if live.looking:
                return {"success": False, "error": "It is being looked at right now."}
            live.looking, live.look_began, live.pace = True, time.monotonic(), pace
        if not self._slots.acquire(timeout=10):
            with self._lock:
                live.looking = False
            return {"success": False, "error": "Every look is busy right now. Try again in a moment."}
        self._look(task_id, True)
        return {"success": True, "responses": [self.status(task_id).get('words', '')], "errors": []}

    def status(self, task_id) -> dict:
        with self._lock:
            live = self._live.get(task_id)
            if live is None:
                return {}
            words, running = live.words, time.monotonic() - live.look_began
            if live.looking and running > max(STUCK_AFTER, 3 * live.pace):
                words = f"stuck: one look has been running for {_how_long(running)}"
            return {'words': words, 'looks': live.looks, 'last_look': live.last_at, 'fails': live.fails,
                    'looking': live.looking}

    def forget(self, task_id):
        with self._lock:
            self._live.pop(task_id, None)

    # --- one look, and what it means ---

    def _look(self, task_id, slot=True):
        """slot=False: its end has come (tick): it is ended and nothing is run."""
        live = None
        try:
            with self.s._lock:
                task = copy.deepcopy(self.s._tasks.get(task_id))
            if not task or not task.get('enabled', True):
                if not task:
                    self.forget(task_id)        # removed while this look was on its way
                return
            with self._lock:
                live = self._live.setdefault(task_id, _Live())
            from core.continuity.executor import ContinuityExecutor
            # As its owner, capped by the API key that made it (a task's run: executor.run).
            with acting.as_(acting.task_owner(task), 'task'), ContinuityExecutor._as_its_key(task):
                if slot:
                    self._step(task, live)
                else:
                    self._expire(task, live)
        except Exception as e:
            # a fault of ours is a failed look on the page too, never a silent "watching"
            logger.error(f"[WATCH] a look failed in our own code: {type(e).__name__}: {e}", exc_info=True)
            if live is not None:
                live.fails += 1
                live.words = f"failing ({live.fails} in a row): the watcher itself failed ({type(e).__name__})"
        finally:
            with self._lock:
                now = self._live.get(task_id)
                if now is not None:
                    if slot:
                        now.looking = False
                    else:
                        now.ending = False
            if slot:
                self._slots.release()

    def _current(self, task) -> bool:
        """Is this still the watcher the look began with: there, on, and
        looking at the same thing? A look can outlive an edit, a switch-off
        or a delete, and what it found is then nobody's."""
        with self.s._lock:
            now = self.s._tasks.get(task['id'])
            return bool(now and now.get('enabled', True) and watched(now) == watched(task))

    def _keep(self, task, **seen) -> bool:
        return self.s.watch_keep(task['id'], of=watched(task), **seen)

    def _step(self, task, live):
        config = task.get('trigger_config') or {}
        state = task.get('watch_state') if isinstance(task.get('watch_state'), dict) else {}
        ends = until(task)
        if ends is not None and _now() >= ends:
            return self._expire(task, live)
        kind, text = look(self.s.system, task)
        if not self._current(task):
            return                                      # changed, switched off or removed meanwhile
        live.looks += 1
        live.last_at = _now().isoformat()
        if kind == 'hold':
            live.words = 'paused: its chat is private or sealed now'
            return
        if kind == 'gone':
            live.words = text
            return self._end(task, text)
        when = config.get('when') or 'changes'
        if kind == 'ok' and when in NUMBERED and reading(config, text) is None:
            where = f"the \"{config['only']}\" line of the answer" if config.get('only') else 'the answer'
            kind, text = 'fail', f"there is no number to read in {where}:\n{_cut(part(config, text) or text, SHOWN_BEFORE)}"
        if kind == 'fail':
            live.fails += 1
            live.words = f"failing ({live.fails} in a row): {text}"
            if live.fails >= FAILS_TOLD and not live.told_fail:
                live.told_fail = self._tell(task, 'its check is failing', (
                    f"{_call(config)} has failed {live.fails} looks in a row, so nothing can be said about a change:\n"
                    f"{_cut(text, SHOWN_BEFORE)}\n{self._goes_on(task, state)}"))
            return
        live.fails, live.told_fail = 0, False
        looked = part(config, text)                     # what it looks at: the answer, or its `only` lines
        seen = mark(looked)
        if when == 'changes':
            if not state.get('seen'):
                self._keep(task, seen=seen)             # the first look: what later ones are compared with
            if not state.get('seen') or state['seen'] == seen:
                live.before, live.words = _cut(looked, SHOWN_BEFORE), 'watching'
                return
            what, kept = 'changed', {'seen': seen}
        else:
            met, was = bool(_is_met(config, text)), state.get('met')
            if not met or was is True:
                if was is None or bool(was) != met:
                    self._keep(task, met=met)           # armed (or armed again): the next time it is met is news
                live.before, live.words = _cut(looked, SHOWN_BEFORE), 'watching'
                return
            what = waits_for(config, reading(config, text) if when in NUMBERED else None)
            kept = {'met': True}
        now = time.monotonic()
        if live.fired_at and now - live.fired_at < FIRE_GAP:
            live.words = 'changed again within a minute: reported at the next look after it'
            return                                      # nothing kept: the next look sees the same change
        fired = int(state.get('fired') or 0) + 1
        last = bool(config.get('reports')) and fired >= _int(config.get('reports'), 0, 1000, 0)
        recent = [t for t in live.recent if now - t < FLOOD_WINDOW] + [now]
        flood = not last and len(recent) >= FLOOD_REPORTS
        lines = [f"{_call(config)} {what}, {_how_long(_age(task, live))} into the watch."]
        if config.get('only'):
            lines += ["The part it watches says now:", _cut(looked, SHOWN_BEFORE) or '(no line has it any more)']
            if live.before is not None:
                lines += ["Before:", live.before or '(no line had it)']
            lines += ["The whole answer:", _cut(text, SHOWN_BEFORE)]
        else:
            lines += ["Now it answers:", _cut(text, SHOWN)]
            if when == 'changes' and live.before is not None:
                lines += ["Before:", live.before]
        if last:
            lines.append("This watcher has ended: that was its last report.")
        elif flood:
            lines.append(f"This watcher has been switched off: it has reported {len(recent)} times within an hour, so "
                         "its answer moves by itself. One line of it (only), a piece of text (contains / gone) or a value to "
                         "cross (above / below) holds still.")
        else:
            lines.append(self._goes_on(task, {**state, 'fired': fired}))
        if not self._tell(task, what, '\n'.join(lines)):
            return                                      # not taken (her inbox is full): the next look tries again
        live.before, live.fired_at, live.recent, live.words = _cut(looked, SHOWN_BEFORE), now, recent, f"reported: {what}"
        self._keep(task, fired=fired, ran=True, **kept)
        if last or flood:
            self._end(task, 'its last report went out' if last else 'it reported too often')

    def _goes_on(self, task, state) -> str:
        config, ends = task.get('trigger_config') or {}, until(task)
        left = _int(config.get('reports'), 0, 1000, 0) - int(state.get('fired') or 0)
        more = f", {left} more report{'s' if left != 1 else ''} at most" if config.get('reports') else ''
        if task.get('source') == HERS:
            where = f"until {_clock(ends)}" if ends else 'until it is stopped'
            return f"It goes on watching {where}{more}. End it early: watcher_stop(id=\"{task['id'][:8]}\")."
        return f"It goes on watching{more}: Triggers > Watchers."

    def _expire(self, task, live):
        """Its time is up. One that never reported says so, in its chat, unless
        the chat is private now: then it ends without a word (a watcher says
        nothing into a private chat)."""
        config = task.get('trigger_config') or {}
        state = task.get('watch_state') if isinstance(task.get('watch_state'), dict) else {}
        if not state.get('fired') and chat_state(self.s.system, str(task.get('chat_target') or ''))[0] == 'ok':
            seen = f"\nThe last answer it saw:\n{live.before}" if live.before is not None else ''
            self._tell(task, 'ended with nothing to report', (
                f"{_call(config)} was watched for {_how_long(_age(task, live))} "
                f"and never met what it was waiting for ({config.get('when') or 'changes'}). The watcher has ended.{seen}"))
        self._end(task, 'its time was up')

    def _tell(self, task, what, text) -> bool:
        """One turn in the watcher's chat. False: the chat did not take it."""
        from core.chat import inbox
        config = task.get('trigger_config') or {}
        note = str(task.get('initial_message') or '').strip()
        if note:
            text = f"{text}\n\nThe note left with this watcher: {note}"
        try:
            inbox.tell(str(task.get('chat_target') or ''), text, source='watcher',
                       # hers is named after its call, which the report's first line says in full
                       header_line=inbox.header('Watcher', '' if task.get('source') == HERS else task.get('name'), what),
                       speak='speakers' if config.get('speak') is True else None)
            return True
        except inbox.InboxRefused as e:
            logger.warning(f"[WATCH] a report was not taken by its chat ({type(e).__name__})")
            with self._lock:
                live = self._live.get(task['id'])
                if live is not None:
                    live.words = "its report was not taken: the chat's inbox is full, or the chat is closed to it"
            return False

    def _end(self, task, why):
        """Hers is removed; the person's own is switched off and stays on the page."""
        tid = task['id']
        logger.info(f"[WATCH] a watcher ended: {why}")
        try:
            self.s._log_activity(tid, task.get('name', 'watcher'), 'complete', {'trigger': 'watch', 'ended': why})
            if task.get('source') == HERS:
                self.s.delete_task(tid)
            else:
                self.s.update_task(tid, {'enabled': False}, upkeep=True)
        except Exception as e:
            logger.error(f"[WATCH] a watcher could not be ended: {type(e).__name__}: {e}")
        self.forget(tid)
