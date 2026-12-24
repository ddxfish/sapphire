# core/commands.py - slash commands: one table, two doors.
#
# The person types `/remove 2` in the chat composer (handlers/commands.js →
# POST /api/commands/run); she calls slash_command("/remove 2") (functions/
# slash_command.py). Both land in run(). A command never enters the turn engine:
# as a pre_chat hook it would stand in the inbox behind a live turn and fold
# into the text queued with it, and every door would hear it (a stranger on
# Discord typing /remove 5).
#
# A handler takes (chat, args, by) and returns {'ok': bool, 'say': words} and/or
# {'open': name}, a dialog handlers/commands.js knows how to draw, or {'do': name},
# an action only the page can run because the stream lives there. by is 'user' or
# 'ai'; only commands registered with ai=True can be called by 'ai'. A plugin adds
# its own through capabilities.commands, words only and for the person only: her
# tool's description is built before plugins load, and a plugin has tools for her.
#
# The store refuses history edits on a streaming chat, so what her own turn asks
# for waits: defer() holds it with the stream that asked, finish_turn() runs it
# once the chat's streams are done, or drops it if that stream was stopped. The
# toolset is her permission: slash_command in it means she may. /undo puts back
# what she removed.

import logging
import re
import threading

logger = logging.getLogger(__name__)

_LINE_RE = re.compile(r'^/([A-Za-z][\w-]*)(?:\s+(.*))?$', re.DOTALL)
_NAME_RE = re.compile(r'[a-z][\w-]*')
_commands = {}
_pending = {}       # (person, chat name) -> (callable, the streams that asked), waiting for the chat's streams to end
_lock = threading.Lock()


def register(name, handler, args='', description='', ai=False, plugin=None):
    """False when a plugin's name isn't usable: first come keeps it, and core's come first."""
    name = str(name or '').lower()
    held = _commands.get(name)
    if plugin and (not _NAME_RE.fullmatch(name) or (held and held['plugin'] != plugin)):
        logger.warning(f"[COMMANDS] {plugin}: can't register /{name}")
        return False
    _commands[name] = {'handler': handler, 'args': args, 'description': description, 'ai': ai, 'plugin': plugin}
    return True


def unregister_plugin(plugin):
    for name in [n for n, c in _commands.items() if c['plugin'] == plugin]:
        del _commands[name]


def plugin_of(line):
    """The plugin whose command this line names, or None (a core command, no
    command, not a command at all). A plugin's commands are for the person
    only: the route refuses a key there, whatever its ticks."""
    m = _LINE_RE.match((line or '').strip()) if isinstance(line, str) else None
    cmd = _commands.get(m.group(1).lower()) if m else None
    return cmd['plugin'] if cmd else None


def all_commands():
    return [{'name': n, 'args': c['args'], 'description': c['description']} for n, c in sorted(_commands.items())]


def ai_commands():
    """{name: {'args', 'description'}} she may call."""
    return {n: {'args': c['args'], 'description': c['description']} for n, c in _commands.items() if c['ai']}


def run(line, chat, by='user'):
    m = _LINE_RE.match((line or '').strip())
    if not m:
        return {'ok': False, 'say': 'A command looks like /remove 2.'}
    name, args = m.group(1).lower(), (m.group(2) or '').strip()
    cmd = _commands.get(name)
    if not cmd or (by == 'ai' and not cmd['ai']):
        return {'ok': False, 'say': f'No command /{name}. To send it as a message, start with //.'}
    if not chat:
        return {'ok': False, 'say': f'/{name} needs a chat, and this turn has none.'}
    if args and not cmd['args']:
        return {'ok': False, 'say': f"/{name} doesn't take anything after it."}
    try:
        out = cmd['handler'](chat, args, by)
        return {'ok': True, **out} if isinstance(out, dict) else {'ok': True}
    except Exception as e:
        logger.error(f"[COMMANDS] /{name} failed: {e}", exc_info=True)
        return {'ok': False, 'say': f'/{name} failed: {e}'}


def _asking_streams(chat):
    """The streams still writing this chat: one of them is the turn asking. A second
    one (a turn stopped but not yet closed) only ever makes this drop, never cut."""
    from core.api_fastapi import get_system
    # an outrun stream (stopped, and a newer turn has the chat) is nobody's turn
    # any more: counted, it made every later turn's command drop while its tool ran on
    return [s for s in get_system().llm_chat.streams_for_chat(chat)
            if not s.llm_done and not getattr(s, 'outrun', False)]


def _k(chat):
    """Whose chat: Bob's `default` ending a turn ran the removal that was
    waiting on Alice's `default` (hunt, v3 rung 4)."""
    from core import acting
    return acting.key(chat, 'a command waiting for its chat (core/commands.py)')


def defer(chat, fn):
    owners = _asking_streams(chat)
    with _lock:
        _pending.setdefault(_k(chat), []).append((fn, owners))


def has_deferred(chat):
    with _lock:
        return bool(_pending.get(_k(chat)))


def finish_turn(sm, chat):
    """A turn's stream ended (chat_streaming's finally). Another stream still on
    this chat holds the work for its own end. Stopping the turn that asked takes
    its work with it; stopping some other turn doesn't."""
    if not chat or sm.is_streaming(chat):
        return
    with _lock:
        waiting = _pending.pop(_k(chat), None)
    for fn, owners in waiting or []:
        if any(s.cancel_flag for s in owners):
            logger.info("[COMMANDS] The asking turn was stopped, dropped its waiting command")
            _tell(chat, "Turn stopped, so the AI's removal was dropped")
            continue
        try:
            fn()
        except Exception as e:
            logger.error(f"[COMMANDS] Waiting command failed: {e}", exc_info=True)


def _sm():
    from core.api_fastapi import get_system
    return get_system().llm_chat.session_manager


def _tell(chat, title, level='info'):
    """A row for what she did after her turn. Never the chat's name; a private chat flashes."""
    from core import notify
    try:
        settings = _sm().read_chat_settings(chat)
        private = settings is None or bool(settings.get('private_chat'))   # unreadable: assume sealed
    except Exception:
        private = True
    from core import acting
    notify.notify(title, level, source='commands', private=private, owner=acting.person())    # after THEIR turn


def _unreadable(sm, chat):
    """export_chat gave nothing: a chat that isn't there, or one with a bad row."""
    if sm.read_chat_settings(chat) is None:
        return {'ok': False, 'say': f"Chat '{chat}' not found."}
    return {'ok': False, 'say': "This chat has a message that can't be read. /repair can check it."}


def _call_chats():
    from core.api_fastapi import get_system
    from core.routes.chat import _live_call_chats
    return _live_call_chats(get_system())


def _cut_refused(sm, chat, name):
    """The rules every cut of history keeps: a game's transcript is its tale, and a
    live phone call owns its chat. Chat Manager's routes hold the same two."""
    from core import rooms
    if rooms.is_room(chat):
        return f"/{name} doesn't work in a chat room yet."
    if (sm.read_chat_settings(chat) or {}).get('mode') == 'game':
        return f"/{name} doesn't work on a game's chat."
    if chat in _call_chats():
        return f"This chat has a live phone call. Hang up before using /{name}."
    return None


def _remove(chat, args, by):
    from core.chat.history import turn_spans
    sm = _sm()
    refused = _cut_refused(sm, chat, 'remove')
    if refused:
        return {'ok': False, 'say': refused}
    if not args:
        if by == 'ai':
            return {'ok': False, 'say': 'Say how many turns: /remove 2.'}
        exported = sm.export_chat(chat)
        if exported is None:
            return _unreadable(sm, chat)
        return {'ok': True, 'open': 'remove', 'turns': len(turn_spans(exported['messages']))}
    if not re.fullmatch(r'\d{1,6}', args):
        return {'ok': False, 'say': f"/remove takes a number of turns, not '{args}'."}
    count = int(args)

    if sm.export_chat(chat) is None:
        return _unreadable(sm, chat)

    if by == 'user':
        ok, plan = sm.plan_turn_cut(chat, count)
        if not ok:
            return {'ok': False, 'say': plan}
        ok, err = sm.apply_turn_cut(chat, plan)
        return {'ok': ok, 'say': f'Removed {count} turn(s).' if ok else err}

    # What the person means by "remove the last one" is that one and this request:
    # N turns before her own, and her own turn with them when it ends. Planned now
    # so the answer is honest about the count.
    if has_deferred(chat):
        return {'ok': False, 'say': 'A command is already waiting for this turn to end. Ask for one at a time.'}
    ok, plan = sm.plan_turn_cut(chat, count, keep_last=1)
    if not ok:
        return {'ok': False, 'say': "This chat doesn't have that many turns to remove."}

    def _apply():
        ok, err = _sm().apply_turn_cut(chat, plan, undo=True, with_own_turn=True)
        logger.info(f"[COMMANDS] AI /remove {count}: {'done' if ok else 'refused'}")
        _tell(chat, f'AI removed {count + 1} turn(s) from a chat, its own included. /undo there brings them back.' if ok
              else 'AI could not remove turns', 'info' if ok else 'error')

    defer(chat, _apply)
    return {'ok': True, 'say': f'When this turn ends, it and the {count} turn(s) before it will be removed.'}


def _undo(chat, args, by):
    sm = _sm()
    refused = _cut_refused(sm, chat, 'undo')
    if refused:
        return {'ok': False, 'say': refused}
    turns, err = sm.undo_turn_cut(chat)
    return {'ok': not err, 'say': err or f'Put back {turns} turn(s).'}


DAILY_TOKENS = 2000
_TOKENS_RE = re.compile(r'(\d{1,5})(k?)')
_SIZE_TRY_RE = re.compile(r'\d+[a-z]?')     # 4K, 2500, and the typos of one (4M): a size or a refusal, never words


def _daily_args(name, args):
    """(tokens, note, refusal) of /compact-daily and /extract-daily. A size
    first, when the first word is one. Every word after it is this run's
    instruction to whoever writes the days, kept as typed: the person's, or
    hers to herself."""
    from core.chat.compress import MAX_INSTRUCTIONS_CHARS
    first = args.split(None, 1)[0] if args else ''
    tokens, note = DAILY_TOKENS, args
    if _SIZE_TRY_RE.fullmatch(first.lower()):
        m = _TOKENS_RE.fullmatch(first.lower())
        tokens, note = (int(m[1]) * (1000 if m[2] else 1) if m else 0), args[len(first):]
        if not 500 <= tokens <= 20000:
            return 0, '', (f"/{name} takes a size per day from 500 to 20K tokens, like 4K, not '{first}'. "
                           f"Instructions for writing the days come after the size, or start with a word.")
    note = note.strip()
    if len(note) > MAX_INSTRUCTIONS_CHARS:
        return 0, '', f"The instructions after /{name} are capped at {MAX_INSTRUCTIONS_CHARS} characters."
    return tokens, note, None


def _compact_daily(chat, args, by):
    """One labelled summary per day, the last COMPACT_DAILY_DAYS days, in the
    background with the chat's own model. Hers waits for her turn to end, so
    her request is in the history it summarizes."""
    from core.chat import compress
    from core.personas import persona_manager
    sm = _sm()
    refused = _cut_refused(sm, chat, 'compact-daily')
    if refused:
        return {'ok': False, 'say': refused}
    tokens, note, bad = _daily_args('compact-daily', args)
    if bad:
        return {'ok': False, 'say': bad}
    settings = sm.read_chat_settings(chat)
    if settings is None:
        return {'ok': False, 'say': f"Chat '{chat}' not found."}
    persona = settings.get('persona') or ''
    if persona and not persona_manager.exists(persona):
        persona = ''
    told = ' Each day is written with your instructions.' if note else ''

    def _start():
        # The chat's model as it is NOW: hers starts when her turn ends, or
        # hours later when the slot frees. A chat moved onto a private
        # provider meanwhile was still summarized by the one it had left.
        now = sm.read_chat_settings(chat)
        if now is None:
            return False, "The chat's settings could not be read just now."
        who = now.get('persona') or ''
        if who and not persona_manager.exists(who):
            who = ''
        return compress.start_compress_job(
            sm, chat, mode='daily', provider_key=now.get('llm_primary') or 'auto',
            model=now.get('llm_model') or '', target_tokens=tokens, keep_last_turns=1,
            backup=not now.get('private_chat'), persona=who, note=note,
            tell_her=by != 'user')

    if by == 'user':
        if sm.is_streaming(chat):
            return {'ok': False, 'say': 'Wait for the reply to finish, then /compact-daily.'}
        ok, err = _start()
        return {'ok': ok, 'say': 'Compacting by day in the background.' + told if ok else err}

    if has_deferred(chat):
        return {'ok': False, 'say': 'A command is already waiting for this turn to end.'}
    nothing = compress.nothing_to_compact(sm, chat)
    if nothing:
        return {'ok': True, 'say': f'{nothing}. Nothing was started.'}

    def _apply():
        ok, err = _start()
        logger.info(f"[COMMANDS] AI /compact-daily: {'started' if ok else err}")
        if ok:
            return
        if _slot_taken(err) or compress.get_job_status().get('running'):
            # Another compact holds the one slot: two chats with a nightly task
            # in the same minute. She had been told "when this turn ends", the
            # start was refused, and nothing tried again: one of the two chats
            # was never compacted. It waits for the slot instead.
            _wait_for_the_slot(chat, _start)
        else:
            _tell(chat, 'AI could not start the daily compact: see the log.', 'error')

    defer(chat, _apply)
    return {'ok': True, 'say': f'When this turn ends, the chat will be compacted into one summary '
                               f'per finished day (at most about {tokens} tokens each); today stays as it is.' + told}


def _slot_taken(err) -> bool:
    """Is this refusal "another compress job holds the slot" (compress._start_job's two wordings)?"""
    return 'compress job is' in (err or '')


SLOT_WAIT_SECONDS = 3 * 3600        # a night's backlog on a local model can hold the slot for a long while
SLOT_WAIT_STEP = 20
_slot_waiters = set()               # (person, chat) with a compact waiting for the slot


def _wait_for_the_slot(chat, start):
    """Her /compact-daily, refused because another compact was running: try
    again when that one has ended. One waiter per chat. It gives up after
    SLOT_WAIT_SECONDS, and then both the person and she are told."""
    from core import acting
    key = _k(chat)
    with _lock:
        if key in _slot_waiters:
            return
        _slot_waiters.add(key)

    def gave_up(why):
        _tell(chat, f'AI could not start the daily compact: {why}', 'error')
        try:
            from core import ghost_messages
            ghost_messages.leave_note(chat, f"The /compact-daily you started here did not run: {why}. "
                                            f"This chat was left exactly as it was.")
        except Exception as e:
            logger.warning(f"[COMMANDS] She could not be told her compact did not run: {type(e).__name__}")

    def wait():
        import time
        from core.chat import compress
        try:
            deadline = time.monotonic() + SLOT_WAIT_SECONDS
            while time.monotonic() < deadline:
                time.sleep(SLOT_WAIT_STEP)
                if compress.get_job_status().get('running'):
                    continue
                sm = _sm()
                if sm.read_chat_settings(chat) is None:
                    logger.info("[COMMANDS] The chat a compact was waiting for is gone or sealed: dropped")
                    return
                if sm.is_streaming(chat) or _cut_refused(sm, chat, 'compact-daily'):
                    continue                # a reply is running there, or a call: after it
                ok, err = start()
                if ok:
                    logger.info("[COMMANDS] AI /compact-daily: started after waiting for the slot")
                    return
                if not _slot_taken(err):
                    logger.info(f"[COMMANDS] AI /compact-daily after waiting: {err}")
                    return gave_up('see the log.')      # refused for another reason than the slot
            gave_up('it could not start within three hours (another compact was running, or this chat '
                    'was busy). Run it again later.')
        except Exception as e:
            logger.error(f"[COMMANDS] Waiting for the compact slot failed: {e}", exc_info=True)
        finally:
            with _lock:
                _slot_waiters.discard(key)

    _tell(chat, 'The daily compact waits for another compact to finish, then runs')
    acting.spawn(target=wait, daemon=True, name='compact-wait').start()


def _extract_daily(chat, args, by):
    """This chat's finished days into memory as day summaries, the chat left as
    it is (core/chat/compress.py, extract). It starts at once and its answer
    says what it is saving: the chat is not written, each day is kept as it is
    made, `stop` ends it, and a day can be deleted in Mind > Daily. (Until
    2026-11-26 the bare command only reported and a second line, `go`,
    started it.)"""
    from core.chat import compress
    from core.personas import persona_manager
    sm = _sm()
    if args.lower().split() == ['stop']:
        ok = compress.stop_extract()
        return {'ok': ok, 'say': 'Stopping after the day being written. The days already saved stay.' if ok
                else 'No extract is running.'}
    tokens, note, bad = _daily_args('extract-daily', args)
    if bad:
        return {'ok': False, 'say': bad}
    try:
        plan = compress.extract_plan(sm, chat)
    except ValueError as e:
        return {'ok': False, 'say': str(e)}
    settings, days = plan['settings'], plan['days']
    left = []
    if plan['held']:
        left.append(f"{plan['held']} day{'s' if plan['held'] != 1 else ''} already kept in memory "
                    f"{'are' if plan['held'] != 1 else 'is'} left alone.")
    if plan['today']:
        left.append('Today is left out until it ends.')
    if plan['blends']:
        left.append(f"{plan['blends']} older compress summar{'ies are' if plan['blends'] != 1 else 'y is'} left out: "
                    f"one covers more than a day.")
    if not days:
        return {'ok': True, 'say': ' '.join(['No finished day of this chat is waiting to be saved.'] + left)}
    n, first, last = len(days), days[0][0].isoformat(), days[-1][0].isoformat()
    persona = settings.get('persona') or ''
    if persona and not persona_manager.exists(persona):
        persona = ''
    model = ' / '.join(x for x in (settings.get('llm_primary') or 'auto', settings.get('llm_model') or '') if x)

    def _start():
        return compress.start_extract_job(
            sm, chat, provider_key=settings.get('llm_primary') or 'auto',
            model=settings.get('llm_model') or '', target_tokens=tokens, persona=persona, note=note)

    started = ' '.join([
        f"Saving {n} finished day{'s' if n != 1 else ''} of this chat to memory in the background, oldest first: "
        + (first if first == last else f"{first} to {last}") + '.',
        f"{'Each is' if n != 1 else 'It is'} written by this chat's model ({model}), "
        f"at most about {tokens} tokens a day" + (', with your instructions' if note else '')
        + f", and kept in the memory scope '{plan['scope']}' as it is written. The chat itself is not changed."]
        + left + ['/extract-daily stop ends it early.'])
    if by == 'user':
        if sm.is_streaming(chat):
            return {'ok': False, 'say': 'Wait for the reply to finish, then /extract-daily.'}
        ok, err = _start()
        return {'ok': ok, 'say': started if ok else err}

    if has_deferred(chat):
        return {'ok': False, 'say': 'A command is already waiting for this turn to end.'}

    def _apply():
        ok, err = _start()
        logger.info(f"[COMMANDS] AI /extract-daily: {'started' if ok else err}")
        if not ok:
            # The refusal's own words name the chat that holds the slot, which
            # may be a private one: never those.
            busy = compress.get_job_status().get('running')
            _tell(chat, 'AI could not start saving days to memory: ' + (
                'a compact was still running. Nothing was queued; run it again later.' if busy
                else 'see the log.'), 'error')

    defer(chat, _apply)
    return {'ok': True, 'say': 'When this turn ends: ' + started[0].lower() + started[1:]}


def _dialog(name, games=True):
    """The dialog does the rest: its route holds every rule. A game's transcript is
    the tale and its journal points into it, so Chat Manager offers no trim or
    compress there and neither do these."""
    def handler(chat, args, by):
        settings = _sm().read_chat_settings(chat)
        if settings is None:
            return {'ok': False, 'say': f"Chat '{chat}' not found."}
        if not games and settings.get('mode') == 'game':
            return {'ok': False, 'say': f"/{name} doesn't work on a game's chat."}
        return {'ok': True, 'open': name, 'chat': chat}
    return handler


def _action(name):
    return lambda chat, args, by: {'ok': True, 'do': name}


def _help(chat, args, by):
    rows = all_commands()
    if args:
        want = args.lstrip('/').lower()
        rows = [c for c in rows if c['name'] == want]
        if not rows:
            return {'ok': False, 'say': f'No command /{want}.'}
    return {'ok': True, 'open': 'help', 'commands': rows}


def _status(chat, args, by):
    from core.chat import budget
    from core.chat.history import turn_spans
    sm = _sm()
    settings, exported = sm.read_chat_settings(chat), sm.export_chat(chat)
    if settings is None or exported is None:
        return _unreadable(sm, chat)
    rows = exported['messages']
    return {'ok': True, 'open': 'status', 'chat': chat, 'persona': settings.get('persona'),
            'prompt': settings.get('prompt'), 'toolset': settings.get('toolset'),
            'provider': settings.get('llm_primary') or 'auto', 'model': settings.get('llm_model') or '',
            'private': bool(settings.get('private_chat')), 'streaming': bool(sm.is_streaming(chat)),
            'messages': len(rows), 'turns': len(turn_spans(rows)), 'context': budget.report(chat, rows)['meter']}


def _context(chat, args, by):
    from core.chat import budget
    sm = _sm()
    exported = sm.export_chat(chat)
    if exported is None:
        return _unreadable(sm, chat)
    return {'ok': True, 'open': 'context', 'chat': chat, **budget.report(chat, exported['messages'])}


register('compact', _dialog('compact', games=False), description='summarize older history (opens the compress dialog)')
register('compact-daily', _compact_daily, args='[tokens] [instructions]', ai=True,
         description='summarize history into one labelled summary per day for the last few days, today left as it is. '
                     'The size is a cap on each written day (default 2K tokens, 500 to 20K; thinking is not counted). '
                     'Any words after it are instructions to the writer for this run, on top of the usual wording: '
                     '/compact-daily 6K keep November 25 in full detail. Each day is written on its own, so name a day by its date')
register('extract-daily', _extract_daily, args='[tokens] [instructions]', ai=True,
         description="save this chat's finished days to memory as day summaries, the chat left as it is, old chats too. "
                     "It starts at once and says what it is saving; days already kept are left alone. "
                     "Size and instructions as for /compact-daily: /extract-daily 8K February 10 matters most, keep its details. "
                     "/extract-daily stop ends it")
register('context', _context, description="what's taking up this chat's context, biggest first")
register('continue', _action('continue'), description='keep writing the last reply')
register('help', _help, args='[command]', description='list the slash commands')
register('prompt', _dialog('prompt'), description='show the prompt the next turn would send')
register('repair', _dialog('repair'), description='check for unreadable messages (opens the repair dialog)')
register('replay', _action('replay'), description='read the last reply aloud again')
register('retry', _action('retry'), description='redo the last reply')
register('status', _status, description="this chat's persona, model, toolset and size")
register('trim', _dialog('trim', games=False), description='keep the first and last turns (opens the trim dialog)')
register('undo', _undo, description="put back the turns the AI last removed")
register('remove', _remove, args='N', ai=True,
         description='remove the last N turns (a turn: one user message and every reply to it)')
