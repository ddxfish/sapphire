"""Ghost-message handler — per-turn ephemeral context that bypasses cache invalidation.

Background:
    Mutating the system prompt every turn (with rotating spice, current datetime,
    or plugin-injected one-turn context) breaks Claude's prompt cache on every
    request. For long chats with rotating per-turn content, that's effectively
    100% cache miss → full re-tokenization of all history → multi-turn cost
    growth that scales with chat length.

    The ghost rail keeps the system prompt stable. Per-turn ephemera lives in a
    separate user-role message that is the LAST thing of every model call
    (budget.with_tail) and is in no stored list. Everything before it (system
    prompt, history, this turn's own rows) is the same on the next call and
    the next turn, so a prefix cache reads all of it; only the ghost is fresh.
    Until 2026-12 the row sat just BEFORE the new user input: the next turn's
    prompt then broke where it had been and the whole previous turn was read
    again at full price.

    On a 30-turn Claude chat with ~50K tokens of history, ghost migration takes
    input cost from ~$1.85 (every turn re-tokenized) to ~$0.55 (cached prefix).
    Strength of spice/datetime/plugin context goes UP because of recency bias —
    the model sees them right before generating, not buried 50K tokens deep.

Design:
    Built-in core sources (hardcoded, no plugin involvement):
        - Spice (when chat_settings.spice_enabled and a spice is selected)
        - Datetime (when chat_settings.inject_datetime is true)

    Plugin sources via the `ghost_inject` hook:
        - Plugins declare `"hooks": ["ghost_inject"]` in their manifest
        - Handler sets `event.ghost_text = "..."` to contribute
        - Runner attributes each contribution to the plugin name in the envelope

    Envelope (visible to the assistant, INVISIBLE to the user):
        [System context from Sapphire's own app — not written by the user]
        - Time: Tuesday, May 8, 8:55 PM
        - Spice: Speak more urgently in this reply.
        - weather: Light rain in user's area.
        [End of system context. Not a message to answer.]

    The envelope is the consent surface. The assistant CAN see who is speaking
    (per-line plugin attribution), so a ghost asking it to argue against the
    user's stance can be flagged out loud rather than complied with silently.
    Without the labeling, ghost messages would be puppetry. With the labeling,
    they're operator-orchestrated context that the assistant can choose how to
    handle.

Anti-pattern (REJECTED at plugin store review):
    Plugins that fingerprint user message content (embedding cosine, regex,
    keyword match) and inject opinion-shaping or behavior-shaping text in
    response. Combination of (a) targeting on user input + (b) invisible to
    user + (c) instructive content = manipulation primitive. The store does
    not accept these — see `docs/PLUGINS.md` for review criteria.

Persistence:
    Ghost messages are NEVER saved to chat history. They live only in the
    LLM-call payload of a single turn. When the user reloads the chat, no
    ghost content appears in the message log. Same pattern as today's
    `prompt_inject` per-turn `context_parts`.

2026-05-08.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional, Tuple

import config
from core.hooks import hook_runner, HookEvent

logger = logging.getLogger(__name__)


# Envelope sentinel — used by the Claude provider to detect ghost messages
# for prompt-cache boundary placement. Stays first-line so detection works,
# but is now a compact marker rather than a wordy framing. Each plugin
# emits its own "System Note:" or context line inside its contribution so
# the AI gets actionable per-plugin guidance instead of generic boilerplate.
# 2026-05-14.
#
# Reworded 2026-08-03: the old header said "operator-injected" — the literal
# vocabulary of a prompt-injection attack, self-asserting authority from
# inside a user-role message. Models (correctly) flagged it as suspicious,
# especially next to images. Plain words now: what it is, who wrote it.
# Same consent design — attribution per line, nothing hidden.
_ENVELOPE_HEADER = "[System context from Sapphire's own app — not written by the user]"
# Closes the envelope. Since 2026-12 the ghost is the LAST thing of a model
# call (budget.with_tail): on most providers it is folded onto the end of the
# person's row, or of the last tool result. So it is the last thing she reads
# before she answers, and the closer says what it is not: a small model would
# otherwise answer "Quiet here: 2 h" in place of the person. The page reads
# the closer by its first words (features/ghost-last.js).
_ENVELOPE_FOOTER = "[End of system context. Not a message to answer.]"


def row(text):
    """The ghost as the row a call carries at its tail, or None when there is
    nothing to say. `_inject`: the app's row, never persisted. `_ghost`: THIS
    kind of app row, which a provider may fold onto the row before it."""
    return {"role": "user", "content": text, "_inject": True, "_ghost": True} if text else None


def _datetime_contribution() -> Optional[str]:
    """Build the current-datetime line. None if unavailable."""
    try:
        # the person's clock (core/clock.py): with no zone ever chosen she was
        # told UTC's time, hours from the wall clock of the person she talks to
        from core import clock
        now = clock.now()
        return f"Time: {now.strftime('%A, %B %d, %Y at %I:%M %p')} ({clock.label(now)})"
    except Exception:
        try:
            now = datetime.now()
            return f"Time: {now.strftime('%A, %B %d, %Y at %I:%M %p')}"
        except Exception:
            return None


def _idle_contribution(chat_name) -> Optional[str]:
    """'Quiet here: 2 h 10 min since the last message.' or None."""
    try:
        floor = float(getattr(config, 'IDLE_NOTICE_MINUTES', 60) or 0)
        if floor <= 0 or not chat_name:
            return None
        from core import idle
        mins = idle.minutes(chat_name)
        if mins is None or mins < floor:
            return None
        return f"Quiet here: {idle.words(mins)} since the last message in this chat."
    except Exception as e:
        logger.debug(f"[GHOST] idle line skipped: {e}")
        return None


def _spice_contribution() -> Optional[str]:
    """Build the active-spice line. None when no spice is set."""
    try:
        from core.chat import turn_spice
        spice = turn_spice.worn()               # this turn's chat's own, when it is not the open one
        if not spice:
            return None
        return f"Spice: {spice.strip()}"
    except Exception as e:
        logger.debug(f"[GHOST] spice lookup failed: {e}")
        return None


def build_ghost_message(
    system,
    chat_settings: dict,
    user_input: str = "",
    chat_name: Optional[str] = None,
    turn: bool = False,
) -> Optional[str]:
    """Build the ghost-message envelope for one LLM call.

    `turn`: this is a real turn of the chat (not a preview of its prompt), so
    the notes left for its next turn (leave_note) are said now and are gone.

    Returns the full envelope string ready to be sent as a user-role message,
    or None if there's nothing to inject. Callers wrap it with `row()` and
    hand it to budget.fit as the call's `tail` (the end of every model call
    of the turn); it is never put into a turn's own list, so it can never
    reach chat history. Call ONCE per turn: plugins on the hook may tick.

    Args:
        system: VoiceChatSystem instance (for plugin hook metadata)
        chat_settings: current chat's settings dict (spice_enabled, inject_datetime)
        chat_name: the chat this call is for (the idle line reads its clock)
        user_input: current user input — passed to the hook so plugins can
                    react to context, NOT for content fingerprinting (see
                    anti-pattern note in module docstring; store review
                    rejects content-fingerprinting plugins)
    """
    contributions: list[Tuple[str, str]] = []

    # Built-in: datetime
    if chat_settings.get('inject_datetime', False):
        dt_line = _datetime_contribution()
        if dt_line:
            contributions.append(("(core)", dt_line))

    # Built-in: how long the chat was quiet before this message, once that is
    # at least IDLE_NOTICE_MINUTES (0 = never). Per turn, after the history:
    # it never touches the cached prefix.
    idle_line = _idle_contribution(chat_name)
    if idle_line:
        contributions.append(("(core)", idle_line))

    # Built-in: what the app left for her to read in this chat's next turn
    # (leave_note): something of hers ended badly while she was not there.
    for note_line in notes(chat_name, take=turn):
        contributions.append(("(core)", note_line))

    # Built-in: she has no memory engine because her memories wait for an
    # import (classic memory left core, v3 rung 3I). Said every turn until
    # the import: otherwise she does not remember and does not know why.
    try:
        from core import memory_waiting
        waiting_line = memory_waiting.line_for_her()
    except Exception:
        waiting_line = None
    if waiting_line:
        contributions.append(("(core)", waiting_line))

    # Built-in: an API key started this turn and its permissions cap her
    # tools in it (core/token_perms.py). Said every such turn: her history,
    # her prompt and her memory still name tools this turn does not have.
    try:
        from core import token_perms
        key_line = token_perms.cap_line()
    except Exception:
        key_line = None
    if key_line:
        contributions.append(("(core)", key_line))

    # Built-in: spice — unless SPICE_DELIVERY routes it into the system prompt
    # instead (unattributed there; here it's labeled app context, which some
    # models narrate as "my app told me to"). See _get_system_prompt.
    if (chat_settings.get('spice_enabled', True)
            and getattr(config, 'SPICE_DELIVERY', 'ghost') != 'system'):
        sp_line = _spice_contribution()
        if sp_line:
            contributions.append(("(core)", sp_line))

    # Built-in: operator's per-chat ghost override (sidebar "Ghost Message" box).
    # Overlays onto THIS envelope as one attributed line — never a second ghost
    # message. Empty → contributes nothing (and if it's the only would-be source,
    # the `if not contributions` guard below means no ghost message at all).
    ghost_ctx = (chat_settings.get('ghost_context') or '').strip()
    if ghost_ctx:
        contributions.append(("(operator)", ghost_ctx))

    # Plugins via ghost_inject hook
    if hook_runner.has_handlers("ghost_inject"):
        from core.hooks import surface_for as _surface_for
        ghost_event = HookEvent(
            input=user_input,
            metadata={"system": system},
            surface=_surface_for(chat_settings),   # F1: derived from mode when unstamped
        )
        if chat_name:
            # The chat this call is FOR (a task's target, a seat's chat), not
            # the active one: privacy and per-chat plugin state resolve here.
            ghost_event.chat_name = chat_name
        try:
            hook_runner.fire("ghost_inject", ghost_event)
        except Exception as e:
            logger.warning(f"[GHOST] ghost_inject hook fire raised: {e}")
        for plugin_name, text in (ghost_event.ghost_contributions or []):
            # Defensive: a plugin returning a non-string (dict, list, int)
            # would crash here via `.strip()` and wedge the chat turn —
            # `add_user_message` runs after the ghost is built, so the
            # exception lands BEFORE the user message is persisted. The
            # outer except in chat_streaming.py:759 then adds `[Error: ...]`
            # as assistant, producing two consecutive asst messages that
            # break Claude's strict alternation requirement. Coerce to str
            # and skip empty silently. 2026-05-14.
            if not isinstance(text, str):
                try:
                    text = str(text)
                except Exception:
                    logger.warning(
                        f"[GHOST] {plugin_name} contributed non-stringifiable "
                        f"value of type {type(text).__name__} — skipping"
                    )
                    continue
            if text and text.strip():
                # Truncate paranoid long contributions — a runaway plugin
                # shouldn't be able to dominate the model's context window
                # by emitting a 100KB ghost. 2KB per plugin is generous.
                clean = text.strip()
                if len(clean) > 2048:
                    logger.warning(
                        f"[GHOST] {plugin_name} contributed {len(clean)} chars "
                        f"— truncating to 2048 to prevent context dominance"
                    )
                    clean = clean[:2048] + "…"
                contributions.append((plugin_name, clean))

    if not contributions:
        return None

    # Format envelope. Each contribution is one line, attributed.
    body_lines = []
    for label, text in contributions:
        # If a plugin's text already starts with a label like "Time:" or
        # "Spice:", don't double-attribute. Otherwise prefix with plugin name.
        if label == "(core)":
            body_lines.append(f"- {text}")
        else:
            body_lines.append(f"- {label}: {text}")
    return "\n".join([_ENVELOPE_HEADER, *body_lines, _ENVELOPE_FOOTER])


def is_ghost_message(content: str) -> bool:
    """True if content looks like a ghost-message envelope.

    Used by history-save paths to refuse to persist ghost content if it ever
    leaks into the message stream. Belt-and-suspenders — `build_ghost_message`
    output should never reach the persistence layer in normal flow, but if
    a future refactor accidentally appends it to the in-memory messages list
    that gets saved, this check is the last line of defense.
    """
    if not content or not isinstance(content, str):
        return False
    return content.startswith(_ENVELOPE_HEADER[:32])


# --- the last ghost each chat actually sent (sidebar "Last ghost message") ---
# In memory only, never on disk. Written at the real send sites (chat lane,
# task lane), never by the prompt preview (that is a prediction). A private
# chat is never kept; the route re-checks privacy at read time, so a chat
# vaulted after its turn shows nothing. Vault lock wipes it all.
import threading as _threading
import time as _time

_last_lock = _threading.Lock()
_last: dict = {}            # (person, chat) -> (epoch, envelope text, '' = no ghost that turn)


def _k(chat):
    """Whose chat: two people's `default` are two entries. One table by bare
    name let Bob read the last ghost message Alice's chat was sent (hunt, v3 rung 4)."""
    from core import acting
    return acting.key(chat, 'the last ghost message (core/ghost_messages.py)')


def _is_private(chat) -> bool:
    """Fail closed: unknown chat or a resolver error counts as private."""
    try:
        resolver = hook_runner._privacy_resolver
        if resolver is None:
            return False
        return bool(resolver(chat)[1])
    except Exception:
        return True


_notes: dict = {}           # (person, chat) -> [line, ...]: said once, in that chat's next turn
NOTES_MAX = 5
NOTE_CHARS = 400


def leave_note(chat, line) -> None:
    """One plain line for her, said ONCE, in this chat's next turn: the app
    telling her what became of something she started and could not see end
    (her nightly /compact-daily failed; before, only the person's bell knew).
    Held in memory only: a restart forgets it, and the person's notice stays.
    A handful at most, each cut short: this goes into a prompt."""
    line = ' '.join(str(line or '').split())[:NOTE_CHARS]
    if not chat or not line:
        return
    with _last_lock:
        held = _notes.setdefault(_k(chat), [])
        if line not in held:
            held.append(line)
            del held[:-NOTES_MAX]


def notes(chat, take=False) -> list:
    """The lines waiting for this chat's next turn. `take`: they are being
    said now, and are gone."""
    if not chat:
        return []
    with _last_lock:
        key = _k(chat)
        return list(_notes.pop(key, []) if take else _notes.get(key, []))


def remember(chat, text) -> None:
    if not chat:
        return
    private = _is_private(chat)
    with _last_lock:
        if private:
            _last.pop(_k(chat), None)
        else:
            _last[_k(chat)] = (_time.time(), text or "")


def last(chat):
    """(epoch, text) of this chat's last sent ghost, or None."""
    if not chat or _is_private(chat):
        return None
    with _last_lock:
        return _last.get(_k(chat))


def forget(chat, new_name=None) -> None:
    """A chat cleared or deleted (it goes), or renamed (it moves)."""
    with _last_lock:
        v = _last.pop(_k(chat), None)
        if new_name and v:
            _last[_k(new_name)] = v
        waiting = _notes.pop(_k(chat), None)
        if new_name and waiting:
            _notes[_k(new_name)] = waiting


def forget_all() -> None:
    """A vault locked: the acting person's entries go (everyone's when the
    house asks: nobody acting)."""
    from core import acting
    me = acting.person()
    with _last_lock:
        for k in [k for k in _last if me is None or k[0] == me]:
            _last.pop(k, None)
        for k in [k for k in _notes if me is None or k[0] == me]:
            _notes.pop(k, None)
