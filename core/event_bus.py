# event_bus.py - Central pub/sub event bus for real-time UI updates
import asyncio
import threading
import queue
import time
import json
import logging
import os
import sys
from typing import AsyncGenerator, Generator, Optional, Dict, Any

from core import acting

logger = logging.getLogger(__name__)


# ── Whose an event is (v3 rung 4-7b) ──
# Every event has an owner: a person, or acting.EVERYONE for what is the
# house's. It rides on the event as an ATTRIBUTE, never a key: the event is
# sent to a browser as JSON, and a key would go with it (and an owner is not a
# thing that can be written down: see acting.ONE).
#
# The NAME of an event says which kind it is. The names below are the house's
# and go to everyone whoever publishes them. Any other event is a person's:
# the one acting where it is published, unless the publisher names another
# (`owner=`: a store's, a task's, an account's, where a house thread publishes
# for someone). One published with nobody acting and no owner named is
# UNOWNED: it is still delivered to everyone, and counted (unowned()) so the
# list of such places can be driven to nothing.
#
# tests/event_table.json is the ledger with the reason for each name;
# tests/test_event_table.py holds this set to it.
EVERYONE_EVENTS = frozenset({
    # the machine: its speakers, mic and screens
    "stt_recording_start", "stt_recording_end", "stt_processing", "stt_error", "wakeword_detected",
    "tts_chunk_playing", "conversation_mode_changed", "avatar_state", "avatar_config", "plugin_notice",
    # notification rows: the house's BY NAME (a plugin's own publish of one goes to
    # everyone), and core/notify.py names the owner on each of its publishes
    "notification", "notification_progress", "notification_flash", "notification_read",
    "notifications_read", "notification_gone", "notifications_cleared",
    # the install's plumbing
    "plugin_reloaded", "plugin_load_error", "reembed_progress", "sapphire_health_alert",
    "system_warning", "wakeword_maker.job",
    # the layer everyone shares: prompts, pieces, toolsets, spices, settings.
    # A person's own layer (rung 6) names its owner at the site.
    # What is put ON a chat (a chat switch, Activate, her own switch tool) is that
    # person's and names them: `owner=acting.person() or acting.EVERYONE`.
    # The pill in the chat page takes the name from the event: sent to everyone,
    # one person's switch showed their toolset on another's page.
    "prompt_changed", "prompt_deleted", "components_changed", "toolset_changed", "spice_changed",
    "settings_changed",
})

_UNSET = object()           # "the publisher named no owner"
_unowned = {}               # "event < where it was published" -> how many times
_unowned_lock = threading.Lock()
_HERE = os.path.normcase(__file__)


class Event(dict):
    """{type, data, timestamp} as every subscriber and listener gets it, and
    whose it is: `event.owner` (a person, acting.EVERYONE, or None = unowned)."""
    __slots__ = ('owner',)


def whose(event_type, owner=_UNSET, count=True):
    """The owner of an event published here and now (see EVERYONE_EVENTS)."""
    if owner is not _UNSET:
        return owner
    if event_type in EVERYONE_EVENTS:
        return acting.EVERYONE
    owner = acting.person()
    if owner is None and count:
        _note_unowned(event_type)
    return owner


def _note_unowned(event_type):
    f, where = sys._getframe(2), '?'
    while f is not None:
        if os.path.normcase(f.f_code.co_filename) != _HERE:
            where = f"{os.path.basename(f.f_code.co_filename)}:{f.f_code.co_name}"
            break
        f = f.f_back
    key = f"{event_type} < {where}"
    with _unowned_lock:
        seen = _unowned.get(key, 0)
        _unowned[key] = seen + 1
    if not seen:
        logger.warning(f"[EVENTS] '{event_type}' was published with nobody acting and no owner named "
                       f"({where}): it goes to everyone")


def is_for(event, person) -> bool:
    """May `person`'s stream carry this event? Its own, the house's, and one
    nobody owns (unowned events are counted, not dropped: see whose()). The
    stream's own `connected` and `keepalive` lines carry no owner and pass.
    A stream with nobody behind it (person None) gets nothing that is a
    person's. Asked at the SSE door only: a listener inside the server
    (`on()`) sees every event, whoever's it is."""
    owner = getattr(event, 'owner', acting.EVERYONE)
    if owner is acting.EVERYONE or owner is None:
        return True
    return person is not None and owner == person


def unowned() -> dict:
    """{"event < where": count} of events published with no owner, since boot."""
    with _unowned_lock:
        return dict(_unowned)


def _hello(sub_id) -> dict:
    """What a tab is told the moment it is listening. boot_version changes at
    every start: the tab resyncs its state. app_version is the Sapphire that
    is running: a tab opened under an older one still has the OLD page (its
    scripts, its routes' names), and loads itself again when it sees this
    differ from the version it was served (main.js)."""
    boot = app = None
    try:
        from core.api_fastapi import BOOT_VERSION, APP_VERSION
        boot, app = BOOT_VERSION, APP_VERSION
    except Exception:
        pass
    return {"sub_id": sub_id, "boot_version": boot, "app_version": app}

class EventBus:
    """Thread-safe pub/sub event bus. An event reaches whoever is listening
    when it is published, and nobody after: nothing is kept.

    (It kept the last 50 events in a ring for a tab that asked for `replay`.
    No page ever asked. The ring outlived a vault lock, so the lock had to
    empty it at the seal and again at a late eviction, and every publish of
    chat content had to remember to say `ephemeral`. Gone in v3 rung 4-7.)"""

    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers: Dict[str, queue.Queue] = {}
        self._async_subscribers: Dict[str, tuple] = {}  # sub_id -> (asyncio.Queue, loop)
        self._watchers: Dict[str, Any] = {}             # sub_id -> whose stream it is (the person; see subscriber_count)
        self._subscriber_counter = 0
        self._hooks = {}                 # event type -> (fn, ...): server-side listeners, see on()
        # sub_ids whose asyncio queue overflowed (marked from the loop thread
        # in _async_put; set ops are GIL-atomic). Publish reaps them (N30).
        self._async_overflow = set()
        logger.info("EventBus initialized")

    def publish(self, event_type: str, data: Optional[Dict[str, Any]] = None,
                ephemeral: bool = False, owner=_UNSET):
        """Publish an event to all subscribers (sync and async).

        owner: whose it is, when that is not the person acting here (a store
        or a task publishing from a house thread; acting.EVERYONE). Leave it
        out everywhere else: see whose().
        ephemeral: accepted and ignored. It kept an event out of the replay
        ring; there is no ring. Core and plugin publishers still pass it."""
        owner = whose(event_type, owner)
        if _names_hidden_chat(data, event_type, owner):
            logger.debug(f"event '{event_type}' dropped — it names a chat sealed in the locked vault")
            return
        event = Event(type=event_type, data=data or {}, timestamp=time.time())
        event.owner = owner

        with self._lock:
            dead_subscribers = []

            # Sync subscribers
            for sub_id, q in self._subscribers.items():
                try:
                    q.put_nowait(event)
                except queue.Full:
                    logger.warning(f"Subscriber {sub_id} queue full, dropping event")
                except Exception as e:
                    logger.error(f"Error publishing to {sub_id}: {e}")
                    dead_subscribers.append(sub_id)

            for sub_id in dead_subscribers:
                del self._subscribers[sub_id]

            # Async subscribers — thread-safe put via event loop
            dead_async = []
            for sub_id, (aq, loop) in self._async_subscribers.items():
                if sub_id in self._async_overflow:
                    # Queue overflowed on an earlier publish (stalled tab that
                    # never drains) — reap it. Pre-fix, QueueFull raised inside
                    # the raw put_nowait callback where the bus couldn't see
                    # it: the wedged subscriber stayed registered forever and
                    # every publish scheduled another failing callback
                    # (negspace N30, 2026-08-31).
                    dead_async.append(sub_id)
                    continue
                try:
                    loop.call_soon_threadsafe(self._async_put, sub_id, aq, event)
                except RuntimeError:
                    dead_async.append(sub_id)

            for sub_id in dead_async:
                del self._async_subscribers[sub_id]
                self._watchers.pop(sub_id, None)
                self._async_overflow.discard(sub_id)
            # Drop overflow marks for subscribers that already disconnected
            # normally (their generator finally removed them) so the set
            # can't accumulate dead ids.
            self._async_overflow &= set(self._async_subscribers.keys())

        # Server-side listeners (on()): called here, outside the lock. They are
        # not subscribers: subscriber_count() means "a browser tab is listening".
        for fn in self._hooks.get(event_type, ()):
            try:
                fn(event)
            except Exception as e:
                logger.error(f"Listener for {event_type} failed: {e}")

        logger.debug(f"Published: {event_type}")

    def on(self, event_types, fn):
        """Call fn(event) whenever one of these event types is published, on
        the publisher's thread: fn must return at once (set a flag, wake a
        worker). For code inside the server that follows events; a browser
        uses subscribe(). event_types: a name, or several."""
        if isinstance(event_types, str):
            event_types = (event_types,)        # a bare name used to be listened for letter by letter
        with self._lock:
            hooks = dict(self._hooks)
            for t in event_types:
                hooks[t] = hooks.get(t, ()) + (fn,)
            self._hooks = hooks

    def off(self, event_types, fn):
        """Undo on(): a stopped daemon must not leave its listener behind
        (a plugin reload would otherwise stack a second copy)."""
        if isinstance(event_types, str):
            event_types = (event_types,)
        with self._lock:
            hooks = dict(self._hooks)
            for t in event_types:
                left = tuple(f for f in hooks.get(t, ()) if f is not fn)
                if left:
                    hooks[t] = left
                else:
                    hooks.pop(t, None)
            self._hooks = hooks

    def _async_put(self, sub_id, aq, event):
        """Runs ON the subscriber's event loop. Catches QueueFull where the
        bus can actually react: the mark is read by the next publish, which
        reaps the subscriber (negspace N30, 2026-08-31)."""
        try:
            aq.put_nowait(event)
        except asyncio.QueueFull:
            self._async_overflow.add(sub_id)

    def subscribe(self) -> Generator[Dict[str, Any], None, None]:
        """Subscribe to events. Yields events as they arrive."""
        sub_id = None
        q = queue.Queue(maxsize=100)
        
        with self._lock:
            self._subscriber_counter += 1
            sub_id = f"sub_{self._subscriber_counter}"
            self._subscribers[sub_id] = q

        logger.debug(f"New subscriber: {sub_id} — total subscribers: {len(self._subscribers)}")

        # Immediate connection event - wakes up client instantly
        yield {"type": "connected", "data": _hello(sub_id), "timestamp": time.time()}

        try:
            keepalive_count = 0
            while True:
                try:
                    event = q.get(timeout=15)
                    yield event
                except queue.Empty:
                    # Send keepalive (15s interval)
                    keepalive_count += 1
                    logger.debug(f"Keepalive #{keepalive_count} for {sub_id}")
                    yield {"type": "keepalive", "timestamp": time.time()}
        except GeneratorExit:
            logger.debug(f"Subscriber {sub_id} generator closed by client")
        finally:
            with self._lock:
                if sub_id in self._subscribers:
                    del self._subscribers[sub_id]
            logger.debug(f"Subscriber disconnected: {sub_id}")
    
    async def async_subscribe(self, person=None) -> AsyncGenerator[Dict[str, Any], None]:
        """Async subscribe to events. No threadpool thread consumed. `person`:
        whose stream it is (the stream door knows; see subscriber_count)."""
        sub_id = None
        aq = asyncio.Queue(maxsize=100)
        loop = asyncio.get_running_loop()

        with self._lock:
            self._subscriber_counter += 1
            sub_id = f"async_sub_{self._subscriber_counter}"
            self._async_subscribers[sub_id] = (aq, loop)
            self._watchers[sub_id] = person

        logger.debug(f"New async subscriber: {sub_id} — total: {len(self._subscribers) + len(self._async_subscribers)}")

        try:
            # (inside the try: a tab that left right after this first event
            # ended the generator before the block below began, and its entry
            # stayed counted as "a browser is listening" until it overflowed)
            yield {"type": "connected", "data": _hello(sub_id), "timestamp": time.time()}
            keepalive_count = 0
            while True:
                # Overflowed or reaped: events were already dropped. End the
                # stream so the tab reconnects and resyncs; keepalives would
                # otherwise hold its stall detector off forever.
                if sub_id in self._async_overflow or sub_id not in self._async_subscribers:
                    logger.warning(f"Async subscriber {sub_id} overflowed — closing stream so the tab resyncs")
                    return
                try:
                    event = await asyncio.wait_for(aq.get(), timeout=15)
                    yield event
                except asyncio.TimeoutError:
                    keepalive_count += 1
                    logger.debug(f"Keepalive #{keepalive_count} for {sub_id}")
                    yield {"type": "keepalive", "timestamp": time.time()}
        except GeneratorExit:
            logger.debug(f"Async subscriber {sub_id} generator closed by client")
        finally:
            with self._lock:
                self._async_subscribers.pop(sub_id, None)
                self._watchers.pop(sub_id, None)
            logger.debug(f"Async subscriber disconnected: {sub_id}")

    def subscriber_count(self, person=None) -> int:
        """Return current number of subscribers. With `person`: the streams
        that are THAT person's (and any whose person is not known), for "is a
        browser of theirs listening": another person's open tab is not one."""
        with self._lock:
            if person is None:
                return len(self._subscribers) + len(self._async_subscribers)
            return len(self._subscribers) + sum(1 for sub_id in self._async_subscribers
                                                if self._watchers.get(sub_id) in (None, person))


# Which keys of an event's data name a chat. ONE list, read by the sealed-chat
# check below and by a token's wall at the stream door (core/auth.py
# token_may_see). `chat` and `chat_name` name a chat on any event; the others
# only on their own event: `name` is a chat on chat_switched and a prompt, a
# toolset, a scope, a tool or an agent on some fifty other publishes.
_CHAT_KEYS = ('chat', 'chat_name')
_CHAT_KEYS_OF = {
    'chat_switched': ('name',),
    'chat_created': ('name',),
    'chat_deleted': ('name',),
    'chat_renamed': ('old', 'new'),
    'game_state_changed': ('session',),      # a game's session is its chat
}
_RAG = '__rag__:'                             # a chat's documents: scope '__rag__:<chat>' (core/documents.py)


def chats_named(event_type, data) -> list:
    """The chat names an event's data carries, in no order that matters."""
    if not isinstance(data, dict):
        return []
    out = []
    for key in _CHAT_KEYS + _CHAT_KEYS_OF.get(event_type, ()):
        name = data.get(key)
        if isinstance(name, str) and name:
            out.append(name)
    scope = data.get('scope')
    if isinstance(scope, str) and scope.startswith(_RAG) and scope[len(_RAG):]:
        out.append(scope[len(_RAG):])
    return out


# A sealed chat does not exist, and that holds on the bus too: no event may
# name it, to a live tab or to a listener. The chat store registers
# its own "is this chat hidden" answer here (history.ChatSessionManager). A
# turn that would not stop when the vault locked kept publishing its
# message_added and ai_typing_end with the private chat's name after the seal
# had emptied the ring (leak hunt, 2026-11-26).
#
# Every chat store is on the list (v3 rung 3): there was one slot, taken by
# whichever store was built last, so a second store (one per person) took the
# first one's sealed chats off the list and their events went out.
#
# WHOSE store is asked (v3 rung 4-7d): a person's event asks that person's
# store only. Asking them all, Alice's sealed `diary` hid every event about
# Bob's ordinary chat of the same name, from Bob too. An event that is
# everyone's or nobody's, and an answer with no store behind it (a test's, a
# tool's), is asked of all: hiding too much there loses a refresh, hiding too
# little shows a name. A store is held weakly: one that is gone is no longer
# asked, and the bus keeps none alive.
_hidden_chat_probes = []        # each a callable giving the probe, or None once its store is gone
_hidden_chat_probes_lock = threading.Lock()     # writers only: a reader copies the list


def set_hidden_chat_probe(fn):
    """ONE answer, replacing every other: for a test, or a tool with no chat
    store. None clears them all."""
    with _hidden_chat_probes_lock:
        _hidden_chat_probes[:] = [(lambda: fn)] if fn is not None else []


def add_hidden_chat_probe(fn):
    """A chat store adds its own answer beside the others. Two stores built
    at once both stay on the list, and an answer that cannot be held weakly
    is held for good: a store that is not asked is a leak."""
    import weakref
    try:
        ref = weakref.WeakMethod(fn) if hasattr(fn, '__self__') else (lambda: fn)
    except TypeError:
        ref = (lambda: fn)
    with _hidden_chat_probes_lock:
        _hidden_chat_probes[:] = [r for r in _hidden_chat_probes if r() is not None] + [ref]


def _asked(probe, owner) -> bool:
    """Is this store's answer the one to ask about `owner`'s event?"""
    if owner is acting.EVERYONE or owner is None:
        return True
    store = getattr(probe, '__self__', None)
    if store is None:
        return True
    try:
        return acting.store_owner(store) == owner
    except Exception:
        return True               # cannot tell whose it is: ask it


def _names_hidden_chat(data, event_type=None, owner=acting.EVERYONE) -> bool:
    if not _hidden_chat_probes:
        return False
    names = chats_named(event_type, data)
    if not names:
        return False
    for ref in list(_hidden_chat_probes):
        probe = ref()
        if probe is None or not _asked(probe, owner):
            continue
        for name in names:
            try:
                if probe(name):
                    return True
            except Exception:
                pass      # an unreadable store is not a reason to stop the bus
    return False


# Singleton instance
_bus: Optional[EventBus] = None

def get_event_bus() -> EventBus:
    """Get or create the singleton event bus."""
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus

def publish(event_type: str, data: Optional[Dict[str, Any]] = None,
            ephemeral: bool = False, owner=_UNSET):
    """Convenience function to publish to the global bus. `owner`: see
    EventBus.publish (handed on only when the caller named one)."""
    named = {} if owner is _UNSET else {'owner': owner}
    get_event_bus().publish(event_type, data, ephemeral=ephemeral, **named)


class Events:
    # AI/Chat events
    AI_TYPING_START = "ai_typing_start"
    AI_TYPING_END = "ai_typing_end"
    MESSAGE_ADDED = "message_added"
    MESSAGE_REMOVED = "message_removed"
    CHAT_SWITCHED = "chat_switched"
    CHAT_CREATED = "chat_created"
    CHAT_CLEARED = "chat_cleared"
    CHAT_DELETED = "chat_deleted"
    CHAT_RENAMED = "chat_renamed"
    CHAT_TRIMMED = "chat_trimmed"
    CHAT_COMPRESSED = "chat_compressed"
    CHAT_REPAIRED = "chat_repaired"
    CHAT_ARCHIVED = "chat_archived"
    
    # TTS events
    TTS_PLAYING = "tts_playing"
    TTS_STOPPED = "tts_stopped"
    TTS_SPEAK = "tts_speak"
    
    # STT events
    STT_RECORDING_START = "stt_recording_start"
    STT_RECORDING_END = "stt_recording_end"
    STT_PROCESSING = "stt_processing"
    
    # Wakeword events
    WAKEWORD_DETECTED = "wakeword_detected"

    # Conversation mode (v3) — fired on enter/exit so the UI reflects state.
    # Payload: {enabled: bool}.
    CONVERSATION_MODE_CHANGED = "conversation_mode_changed"
    # Streaming voice turn → web UI (so a local-mic reply streams in instead of
    # blobbing). START: {message_id}. CHUNK: {message_id, text}. END: {message_id}.
    VOICE_TURN_START = "voice_turn_start"
    VOICE_TURN_CHUNK = "voice_turn_chunk"
    VOICE_TURN_TOOL = "voice_turn_tool"      # phase start|end: a tool call inside an unprompted turn, painted live
    VOICE_TURN_END = "voice_turn_end"
    
    # Tool events
    TOOL_EXECUTING = "tool_executing"
    TOOL_COMPLETE = "tool_complete"
    
    # System events
    PROMPT_CHANGED = "prompt_changed"
    PROMPT_DELETED = "prompt_deleted"
    COMPONENTS_CHANGED = "components_changed"
    TOOLSET_CHANGED = "toolset_changed"
    SPICE_CHANGED = "spice_changed"
    BACKGROUND_CHANGED = "background_changed"            # active chat background changed (render)
    BACKGROUNDS_LIBRARY_CHANGED = "backgrounds_library_changed"  # library upload/delete (tool refresh)
    SETTINGS_CHANGED = "settings_changed"
    CHAT_SETTINGS_CHANGED = "chat_settings_changed"
    # Scope CRUD — fired when memory/knowledge/goal/people scopes are created or
    # deleted, so the chat sidebar can refresh its dropdowns without a page
    # reload. Payload: {kind: "memory"|"knowledge"|"goal"|"people", action:
    # "created"|"deleted", name: "<scope_name>"}.
    SCOPE_CHANGED = "scope_changed"
    
    # Context threshold events
    CONTEXT_WARNING = "context_warning"    # 80% threshold
    CONTEXT_CRITICAL = "context_critical"  # 95% threshold
    
    # Connection events
    CONNECTED = "connected"

    # Error events
    LLM_ERROR = "llm_error"
    TTS_ERROR = "tts_error"
    STT_ERROR = "stt_error"
    
    # Continuity events
    CONTINUITY_TASK_STARTING = "continuity_task_starting"
    CONTINUITY_TASK_COMPLETE = "continuity_task_complete"
    CONTINUITY_TASK_SKIPPED = "continuity_task_skipped"
    CONTINUITY_TASK_ERROR = "continuity_task_error"
    CONTINUITY_TASK_PROGRESS = "continuity_task_progress"

    # Plugin events
    PLUGIN_RELOADED = "plugin_reloaded"
    PLUGIN_LOAD_ERROR = "plugin_load_error"
    # Generic plugin -> UI toast. Any plugin may publish this to surface a toast.
    # Payload: {plugin, message, severity} where severity in
    # {info, success, warning, error}. (Added 2026-06-16.)
    PLUGIN_NOTICE = "plugin_notice"

    # Daemon/webhook events
    DAEMON_EVENT = "daemon_event"
    WEBHOOK_FIRED = "webhook_fired"

    # Mind-data changed events — fired when the AI writes to memory/goal/
    # knowledge/people stores so the Mind view can live-refresh instead of
    # showing stale content after a save. Payload: {domain, scope, action}
    # where domain in {memory, goal, knowledge, people}, action in
    # {save, update, delete}. Without this event the user sees "done"
    # from Sapphire but their Mind tab doesn't update — can't tell the
    # difference between "tool silently failed" and "tool worked, view
    # stale." AIX-class bug. (Added 2026-04-19 after Scout 3 dispatch.)
    MIND_CHANGED = "mind_changed"

    # Re-embed pipeline progress — fired by the background worker as it
    # walks memories/knowledge_entries/people, re-generating vectors under
    # the current provider. Payload is the full status snapshot (running,
    # total, done, current_table, errors, etc). Settings UI uses this to
    # show a live progress bar without polling.
    REEMBED_PROGRESS = "reembed_progress"

    # Agent events
    AGENT_SPAWNED = "agent_spawned"
    AGENT_COMPLETED = "agent_completed"
    AGENT_DISMISSED = "agent_dismissed"
    AGENT_WAITING = "agent_waiting"        # an agent asked the director something (ids only)
    AGENT_EVENT = "agent_event"            # a transcript line landed (ids and counts only; ephemeral)
    WORKSPACE_READY = "workspace_ready"

    # Notification center (core/notify.py). A row is born or changes state:
    # NOTIFICATION; a progress tick: NOTIFICATION_PROGRESS; a toast with no
    # row: NOTIFICATION_FLASH. All ephemeral: tabs fetch the list on connect.
    NOTIFICATION = "notification"
    NOTIFICATION_PROGRESS = "notification_progress"
    NOTIFICATION_FLASH = "notification_flash"
    NOTIFICATION_READ = "notification_read"
    NOTIFICATIONS_READ = "notifications_read"
    NOTIFICATION_GONE = "notification_gone"
    NOTIFICATIONS_CLEARED = "notifications_cleared"