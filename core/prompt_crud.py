import json
import logging
import time
from .prompt_manager import prompt_manager
from . import prompt_state
from core import acting
from core.name_problem import Problem, TAKEN, ASLEEP

logger = logging.getLogger(__name__)


def list_prompts():
    """List all available prompts (monoliths + scenario presets)."""
    all_prompts = []

    # Get monolith prompts
    if prompt_manager.monoliths:
        all_prompts.extend(list(prompt_manager.monoliths.keys()))

    # Get scenario presets (assembled prompts)
    if prompt_manager.scenario_presets:
        all_prompts.extend(list(prompt_manager.scenario_presets.keys()))

    # Remove duplicates and filter out internal keys
    all_prompts = [p for p in set(all_prompts) if not p.startswith('_')]

    hidden = hidden_prompt_kinds()
    if hidden:
        all_prompts = [p for p in all_prompts if p not in hidden]

    return sorted(all_prompts)


def hidden_prompt_kinds():
    """{name: kind} for pack prompts hidden from pickers (kind != 'user'),
    minus any shadowed by a user or vault entry — a shadow is the user's own
    copy and stays visible. LIST-level only: get_prompt/activation resolve
    the full merge, so the story engine keeps activating costumes by exact
    name. UI payloads carry this map so dropdown synthesizers can label a
    chat still pointing at a hidden name (e.g. a story costume) honestly."""
    from core import prompt_packs, prompt_vault
    hidden = {n: k for n, k in prompt_packs.get_kinds().items() if k != 'user'}
    if not hidden:
        return hidden
    shadow = set(prompt_manager._monoliths) | set(prompt_manager._scenario_presets)
    if prompt_vault.reader_ok():     # a vault shadow exists only for a reader who sees it
        shadow |= set(prompt_vault.overlay_monoliths()) | set(prompt_vault.overlay_presets())
    return {n: k for n, k in hidden.items() if n not in shadow}


def costume_kept(name) -> bool:
    """Is this the story costume of a PRIVATE chat's playthrough? A rendered
    costume is a row on its chat (it seals with the chat) and an entry in the
    one pack every chat can name, called `<role>@<chat>`. With the vault open
    an API token read a private playthrough's costume text, and the chat's
    name in the costume's, from the prompt list (Blue hunt).

    Judged on the chat's privacy NOW: the flag stored on the costume is the
    chat's privacy when it was rendered, and a chat made private afterwards
    kept an "ordinary" costume until its next story action. A costume that
    names no chat (rendered before the pack carried it) goes by its flag.
    Cannot tell = kept. An ORDINARY chat's costume is never kept, whatever
    persona it embeds: a story a token itself runs in an ordinary chat reads
    its own costume as ever."""
    try:
        from core import prompt_packs
        entry = prompt_packs.overlay_monoliths().get(name)
        if not isinstance(entry, dict) or entry.get('kind') != 'story':
            return False
        chat = entry.get('chat')
        if not chat:
            return bool(entry.get('privacy_required'))
        from core.api_fastapi import get_system
        s = get_system().llm_chat.session_manager.get_settings_for(chat)
        return not (isinstance(s, dict) and not s.get('private_chat'))
    except Exception:
        return True


def for_token(name):
    """A prompt as an API token reads it (get_prompt is what every other lane
    reads). Two things differ:
    - `default` is no stored prompt: it is the outfit the person wears now,
      which is a private chat's persona while they sit in one, and after,
      until they dress again. A token gets what a task wears (task_default):
      the outfit while it is ordinary, else the factory one.
    - the costume of a private chat's playthrough does not exist."""
    if name == 'default':
        return dict(task_default())
    if costume_kept(name):
        return None
    return get_prompt(name)


def visible_components():
    """Merged components minus hidden pack pieces (kind != 'user',
    unshadowed) — the UI/tool view of the piece library. Rendering must keep
    reading the full prompt_manager.components merge; this filter is
    list-level only."""
    from core import prompt_packs, prompt_vault
    merged = prompt_manager.components
    kinds = prompt_packs.component_kinds()
    if not kinds:
        return merged
    user = prompt_manager._components
    vault = prompt_vault.overlay_components() if prompt_vault.reader_ok() else {}
    out = {}
    for ctype, entries in merged.items():
        drop = {k for k, kind in kinds.get(ctype, {}).items()
                if kind != 'user'
                and k not in user.get(ctype, {})
                and k not in vault.get(ctype, {})}
        out[ctype] = {k: v for k, v in entries.items() if k not in drop} if drop else entries
    return out


def _monolith_result(name: str, mono, vault: bool = False) -> dict:
    if not isinstance(mono, dict):
        mono = {'content': str(mono)}
    return {
        'name': name,
        'type': 'monolith',
        'content': mono.get('content', ''),
        'privacy_required': mono.get('privacy_required', False),
        'vault': vault
    }


def _preset_result(name: str, components: dict, vault: bool = False) -> dict:
    privacy_required = components.get('_privacy_required', False)
    # Filter out metadata for assembly
    clean_components = {k: v for k, v in components.items() if not k.startswith('_')}
    return {
        'name': name,
        'type': 'assembled',
        'components': clean_components,
        'content': prompt_manager.assemble_from_components(clean_components),
        'privacy_required': privacy_required,
        # 'vault': this TEXT holds vault material (a vault prompt, or a plain
        # preset wearing a vault piece, rendered for a reader who may see it).
        # Never folded into privacy_required: that flag is the user's stored
        # choice and the editor saves it back.
        'vault': vault or prompt_manager.wears_vault(clean_components)
    }


def _withheld_result(name: str, ptype: str) -> dict:
    """A vault prompt, asked for by a reader who may not see it. The name's
    type and privacy answer honestly - 24 files read privacy_required off this
    result, and a None here would read as "not private" at every gate. The
    text and the piece list stay in the vault."""
    out = {'name': name, 'type': ptype, 'content': '',
           'privacy_required': True, 'vault': True, 'withheld': True}
    if ptype == 'assembled':
        out['components'] = {}
    return out


def _wears_a_vault_key() -> bool:
    """Is any piece the person wears now (a timed mood included) one the vault
    holds? Asked of the KEYS, on the full view: a closed reader's `vault`
    answer is always False (it renders no vault text), so an ordinary preset
    wearing a vault piece read as ordinary and a task wore it with holes in
    it: no character at all when the vault piece was the character (the
    re-check of the ruling). Any doubt reads as yes."""
    try:
        from core import prompt_vault
        for comp, cur in (prompt_state.live_state() or {}).items():
            if comp == 'active_preset' or str(comp).startswith('_'):
                continue
            for key in (cur if isinstance(cur, list) else [cur]):
                if isinstance(key, str) and key and prompt_vault.holds_piece(comp, key):
                    return True
        return False
    except Exception:
        return True


def task_default() -> dict:
    """`default` for a run that is NOT the chat on a person's screen: a
    scheduled task, an agent (core/continuity/execution_context.py).

    `default` means "the outfit the person wears now". For such a run it is
    that outfit only while it is an ORDINARY one. When what they wear is
    private (the pieces of a private or vault preset: they are sitting in a
    private chat), the run wears the FACTORY outfit instead, which is nobody's
    secret, and is an ordinary run: its usual model, its usual delivery.

    Krem's ruling, 2026-12-09 ("B sounds like less risk of chat bleed"): a
    task never wears a private outfit. It replaces the 2026 ruling that
    `default`'s privacy follows the outfit FOR THESE RUNS: that made a
    heartbeat render the vault persona because of what was on the person's
    screen, then (delivery fixed) left it speaking aloud, saving unmarked
    memories, failing every run with no local model up, and silencing every
    event task while they were in private mode (Blue hunt). What a task does
    no longer depends on what the person has open. A task the person marked
    Private themselves still runs private (the stored flag), and a chat's own
    turn is not this function's business. Never raises: any doubt is the
    factory outfit."""
    try:
        worn = get_prompt('default')
        if isinstance(worn, dict) and not worn.get('privacy_required') and not _wears_a_vault_key():
            return worn
    except Exception as e:
        logger.warning(f"[PROMPTS] the worn outfit could not be read for a task, the factory one is used: {type(e).__name__}")
    return _factory_outfit()


def _factory_outfit() -> dict:
    """The outfit a fresh install wears (prompt_state._STATE_DEFAULTS), as a
    prompt. Nobody's secret. Never raises."""
    components = {k: (list(v) if isinstance(v, list) else v) for k, v in prompt_state._STATE_DEFAULTS.items()}
    try:
        content = prompt_manager._replace_templates(prompt_manager.assemble_from_components(components))
    except Exception as e:
        logger.error(f"[PROMPTS] the factory outfit could not be assembled: {e}")
        content = ''
    return {'name': 'default', 'type': 'assembled', 'components': components, 'content': content,
            'privacy_required': False, 'vault': False, 'factory': True}


_UNREAD = object()


def default_for(private, worn=_UNREAD) -> dict:
    """`default` for a turn of a CHAT: the outfit the person wears now, and
    in an ORDINARY chat only while that outfit is an ordinary one, else the
    factory outfit (task_default: the one rule, for a chat's turn as for a
    task's).

    Krem's ruling for the chat lane, 2026-12-09 ("B, sure, we wear the factory
    outfit"). `default`'s privacy followed the outfit, so while the person sat
    in a private chat on a private persona every turn into an ORDINARY chat on
    `default` was refused by the prompt gate: the kitchen speaker into the
    main chat, a phone call, the cadence tick, a room seat, an MCP ask, and
    their own ordinary chat after the vault locked over a private preset.
    Such a turn now answers, in the factory outfit, which is nobody's secret.
    A private chat's turn wears what the person wears, as ever. The gate, the
    build and her prompt tools all ask here, so they cannot disagree; the
    editor's own read of the outfit stays get_prompt('default').

    worn: get_prompt('default') as the caller has just read it (the build
    and the gate read it for their own reader, through core.prompts); not
    given, it is read here. A store that cannot be read raises as get_prompt
    does (a task's outfit never does): a turn in flight keeps the prompt it
    has, and the gate blocks (core/brain.py, resolve._prompt_gate)."""
    if worn is _UNREAD:
        worn = get_prompt('default')
    if private or not isinstance(worn, dict):
        return worn
    if not worn.get('privacy_required') and not _wears_a_vault_key():
        return worn
    return _factory_outfit()


def get_prompt(name: str):
    """Resolve a prompt name to {name, type, content, privacy_required, ...}.

    THE single resolver — every consumer (activation, boot prime, stream
    brains, continuity tasks, previews, char counts, exports) resolves
    through here. Handles the 'default' sentinel that five consumers used
    to each fumble their own way (stream brains ran with the literal text
    "System prompt not loaded.", boot wore a hardcoded fallback all
    session). Content is un-templated except for the sentinel (which
    renders through the live assembler); live paths apply
    _replace_templates / the chat-layer replace, which is idempotent.

    Lookup order (C-10, Krem's ruling 2026-08-09): USER entries win — even
    across types. Private dicts are checked before the pack-merged views so
    a pack shipping name X of the OTHER type can't shadow the user's X.

    The vault's reader rule (core/prompt_vault.py): the TEXT is rendered for
    the current reader. Resolving for a turn, wrap the call in
    `with prompt_vault.reading(<that chat's private flag>):` so the render is
    judged by the chat it is for. Name, type and privacy_required answer for
    every reader; a vault prompt asked for by a closed reader comes back
    'withheld' (no text, still private). 'vault' is True when the returned
    text holds vault material.
    """
    from core import prompt_vault
    if name in prompt_manager._monoliths:
        return _monolith_result(name, prompt_manager._monoliths[name])
    if name in prompt_manager._scenario_presets:
        return _preset_result(name, prompt_manager._scenario_presets[name])

    # Pack and vault entries, as this reader sees them (the user hits are
    # above). A closed reader sees packs only, the same world as a locked vault.
    monos = prompt_manager.monoliths
    presets = prompt_manager.scenario_presets
    if name in monos or name in presets:
        # A private chat's story costume (costume_kept: judged on the chat NOW).
        # Whatever asks through an API token's door gets nothing: the routes
        # that read a prompt, and the ones that put one on a chat, a task or a
        # persona, which a token used to wear the costume on an ordinary chat
        # and read it back in a turn (Blue hunt, the second re-check of P5a).
        # Everyone else gets it marked private: the flag stored on it is the
        # chat's privacy when it was rendered, so a chat made private since
        # had a costume any ordinary lane could wear to a cloud model.
        costume = name in monos and costume_kept(name)
        if costume and acting.by_token():
            return None
        vault = prompt_vault.reader_ok() and prompt_vault.vault_has_prompt(name)
        if name in monos:
            if costume:
                return dict(_monolith_result(name, monos[name], vault=vault), privacy_required=True)
            return _monolith_result(name, monos[name], vault=vault)
        return _preset_result(name, presets[name], vault=vault)
    if prompt_vault.vault_has_prompt(name):
        # It exists, and this reader may not see it.
        return _withheld_result(name, 'monolith' if name in prompt_vault.overlay_monoliths()
                                else 'assembled')

    if name == 'default':
        # 'default' is the assembled-mode SENTINEL, not a stored name — it
        # means "run the current assembled state". Resolving it here (instead
        # of returning None) is what keeps stream brains, boot prime, and
        # continuity tasks on the same text the main chat runs.
        components = {k: (list(v) if isinstance(v, list) else v)
                      for k, v in prompt_state._assembled_state.items()
                      if k != 'active_preset' and not str(k).startswith('_')}
        # Its privacy is that of the OUTFIT (hunt 21, Krem 1a): a task or a
        # stream brain resolving 'default' while the pieces of a private (or
        # vaulted) preset are worn ran that persona's text on a cloud model
        # with privacy forced off. The outfit carries where it came from and
        # whether that was private (core/prompt_state.py), so this follows
        # the PIECES. It followed "the active prompt's name", which was a
        # monolith's whenever the chat on screen wore one: a private preset's
        # pieces read as public, and a private monolith made public pieces
        # read as private. Fail closed.
        active = prompt_state.get_active_preset_name()
        try:
            private = bool(prompt_state.is_current_prompt_private()) or (
                active != 'default' and is_vault_prompt(active))
        except Exception:
            private = True
        return {
            'name': 'default',
            'type': 'assembled',
            'components': components,
            'content': prompt_state.assemble_prompt()['content'],
            'privacy_required': private,
            # timed moods count: they render, so they are part of the text
            'vault': prompt_manager.wears_vault(prompt_state.live_state())
        }

    return None


VAULT_LOCKED_MSG = "Vault is locked — unlock the vault to save this item."
# A writer who may not read the vault (the reader rule, core/prompt_vault.py)
# met a name the vault holds. Refused: its plaintext copy would shadow the
# vault's. The words say "taken" and nothing about where.
VAULT_TAKEN_MSG = "That name is taken — pick another."


# A private chat's turn outlived the seal and is writing something new. Its
# words came from a private chat: plaintext is the one place they must not go.
VAULT_SEALED_TURN_MSG = ("The vault locked during this turn, so nothing was saved. "
                         "Save it again in this chat once the vault is unlocked.")


# Krem's ruling 2026-11-26 (the hunt's ruling 6): a private chat's turn does
# not change the TEXT of a plaintext piece or prompt. The words it writes came
# from a private chat, and a plaintext item is shared with every ordinary
# chat, cloud ones included. Refused with the way forward: a new item, which
# is saved in the vault. (Which pieces a preset WEARS is keys, not text, and
# is not refused.)
SHARED_PIECE_MSG = ("'{piece}' is a shared piece: ordinary chats use it too, and this chat is "
                    "private, so its text can't be changed from here. Create a new piece "
                    "(prompt_pieces action='create', another key): it is saved in the vault. "
                    "Then use that one.")
SHARED_PROMPT_MSG = ("'{name}' is an ordinary prompt and this chat is private, so its text "
                     "can't be changed from here. Create a new prompt with prompt_create: "
                     "it is saved in the vault.")


def _private_turn_sealed() -> bool:
    """Is a PRIVATE CHAT's turn writing while the vault's key is gone? Only a
    turn that outlived the seal can be (one that would not stop when the vault
    locked): a new prompt or piece from it used to land in the plaintext
    store (isolation hunt C1, 2026-11-23)."""
    from core import prompt_vault
    return not prompt_vault.vault_unlocked() and _private_chat_turn()


def _private_chat_turn() -> bool:
    """Is the writer a turn in a PRIVATE CHAT, on an install that has a vault
    to keep its words in? The chat's own flag decides, not the turn's private
    flag alone: a legacy 🔒 prompt on a public chat runs its turn private, and
    its saves are plaintext as before. The person at the editor is not a
    turn. A chat that cannot be read counts as private (fail closed)."""
    from core import prompt_vault
    if not prompt_vault.vault_exists():
        return False
    try:
        from core.chat.function_manager import scope_private
        if not scope_private.get():
            return False
    except Exception:
        return False
    try:
        from core.api_fastapi import get_system
        sm = get_system().llm_chat.session_manager
        return bool(sm.get_chat_settings().get('private_chat'))
    except Exception:
        return True


# The sealed-key check for pieces (prompt names have theirs in
# prompt_name_problem). A plaintext piece planted under a key the LOCKED
# vault holds shadowed the vault's piece after unlock, with no vault badge
# (isolation hunt C2, 2026-11-23).
PIECE_ASLEEP_MSG = ("'{piece}' belongs to a piece asleep in the locked vault — "
                    "unlock it or pick another name")


def _piece_asleep(comp_type, key) -> bool:
    try:
        from core import prompt_vault
        return prompt_vault.sealed_piece(comp_type, key) is True
    except Exception:
        return False


def _vault_open() -> bool:
    """May THIS writer use the vault? Unlocked AND an open reader. A public
    turn's save behaves exactly as it does with the vault locked: before the
    rule her new piece in a public chat went INTO the vault, where that chat
    could never see it again, and her edit could overwrite a vault piece."""
    from core import prompt_vault
    return prompt_vault.vault_unlocked() and prompt_vault.reader_ok()


PIECE_TYPES = ('character', 'location', 'relationship', 'goals', 'format',
               'scenario', 'emotions', 'extras')
# Single-segment GET/POST routes under /api/prompts/ — a prompt wearing one
# of these names can't be fetched, renamed or edited (scout S4, 2026-11-08).
_ROUTE_NAMES = ('pieces', 'components', 'piece-usage')


def _name_shape_problem(name, what) -> Problem | None:
    if not isinstance(name, str) or not name.strip():
        return Problem(f"{what} name required")
    if name != name.strip():
        return Problem(f"{what} names can't start or end with spaces")
    if name.startswith('_'):
        return Problem(f"{what} names starting with '_' are reserved")
    if '/' in name or '\\' in name:
        return Problem(f"{what} names can't contain / or \\")
    return None


def prompt_name_problem(name) -> Problem | None:
    """Why `name` can't become a NEW prompt, or None. THE check for every
    lane that mints a prompt name — editor New/Duplicate, rename, both
    imports, the AI's create. Taken means anywhere visible (user, pack,
    unlocked vault) or a referenced name asleep in the locked vault: a
    plaintext copy there shadowed the private prompt after unlock (four
    scouts, hunt 2026-11-08). The locked vault answers for every name it
    holds, referenced or not, from salted hashes (prompt_vault.sealed_prompt):
    nothing readable is stored, only someone who already has the name can ask."""
    bad = _name_shape_problem(name, "Prompt")
    if bad:
        return bad
    if name in ('default', 'assembled'):
        return Problem(f"'{name}' is a reserved name — it refers to the current assembled state")
    if name in _ROUTE_NAMES:
        return Problem(f"'{name}' is reserved by the app — pick another name")
    if ',' in name:
        # Same rule as piece keys: a new assembled prompt gets pieces named
        # after it, and a comma name left the prompt pointing at pieces the
        # piece check refused (ultrareview 2026-11-08).
        return Problem("Prompt names can't contain commas")
    if get_prompt(name):
        return Problem(f"A prompt named '{name}' already exists", TAKEN)
    try:
        from core.chat.history import sealed_prompt_name
        if sealed_prompt_name(name):
            return Problem(f"'{name}' belongs to a prompt asleep in the locked vault — "
                           f"unlock it or pick another name", ASLEEP)
    except Exception:
        pass
    return None


def piece_key_problem(comp_type, key) -> Problem | None:
    """Why `comp_type/key` can't become a NEW piece, or None. Taken checks
    the FULL merge (hidden pack scaffolding included — a blank user shadow
    of one blanked the story engine's character)."""
    if comp_type not in PIECE_TYPES:
        return Problem(f"Unknown piece type '{comp_type}'")
    bad = _name_shape_problem(key, "Piece")
    if bad:
        return bad
    if ',' in key:
        return Problem("Piece names can't contain commas")
    # full view, whoever asks: on the reader's view a vault key looks free to
    # a public turn, and the plaintext piece it then creates shadows it
    if key in prompt_manager.full_components().get(comp_type, {}):
        return Problem(f"'{comp_type}/{key}' already exists", TAKEN)
    if _piece_asleep(comp_type, key):
        return Problem(PIECE_ASLEEP_MSG.format(piece=f"{comp_type}/{key}"), ASLEEP)
    return None


def save_prompt(name: str, data: dict, allow_overwrite: bool = True,
                reason: str = None, audit: bool = True,
                origin: str = None) -> tuple[bool, str]:
    """
    Save a prompt - updates user JSON files (monoliths or scenario_presets)
    or the vault, per the write-routing rule below.

    Args:
        name: Prompt name
        data: Prompt data with 'type' and 'content'/'components'
        allow_overwrite: False refuses to replace an existing same-type USER
            prompt (pack prompts don't count — shadowing them is the intended
            edit path). Accepted-but-ignored until 2026-08-09; persona import
            passed it believing it worked and silently overwrote. Vault
            entries DO count as existing while unlocked.
        reason: optional why — rides the prompt-ledger audit event
        audit: False when a higher-level event already describes this save
            (piece activations) — the audit snapshot still refreshes
        origin: 'vault' when the CLIENT knows the content came from the vault
            (editor origin stamp). While locked that save is REFUSED with
            VAULT_LOCKED_MSG — the stale-editor guard (recon finding 6): an
            editor holding decrypted vault content must never splash it into
            the regular plaintext store after an idle-lock. 'regular' forces
            the user store (import lanes: installing shared content must not
            depend on invisible lock state). None = natural routing.

    Vault write routing (v1, no per-item toggle):
        exists in USER store → regular (user wins the merge, so the user
        copy is what you see and therefore what you edit); exists in VAULT
        (unlocked) → vault; pack-shadow edit → regular (customizing shipped
        prompts keeps identical semantics regardless of vault state); truly
        NEW: vault unlocked → vault, locked → regular.

    Returns:
        (success: bool, message: str)
    """
    try:
        # Reserved sentinels: 'default' means "the outfit the person wears"
        # (the resolver renders it live) and 'assembled' was a mode word. A
        # stored prompt wearing either name would make the sentinel ambiguous
        # — blocked at the write door (ruling 2026-08-09).
        if name in ('default', 'assembled'):
            msg = (f"'{name}' is a reserved name — it refers to the current "
                   f"assembled state. Pick another name.")
            logger.warning(f"Refused to save prompt under reserved name '{name}'")
            return False, msg

        prompt_type = data.get('type', 'monolith')

        # Cross-type collision checks read the PRIVATE dicts (DR-7): a pack
        # shipping the same name must not block the user's save — user
        # entries win the merge, shadowing packs is the intended edit path.
        if prompt_type == 'monolith':
            if name in prompt_manager._scenario_presets:
                msg = f"Name '{name}' already exists as assembled prompt"
                logger.warning(msg)
                return False, msg

        elif prompt_type == 'assembled':
            if name in prompt_manager._monoliths:
                msg = f"Name '{name}' already exists as monolith prompt"
                logger.warning(msg)
                return False, msg

        from core import prompt_vault
        if not allow_overwrite:
            existing = (name in prompt_manager._monoliths if prompt_type == 'monolith'
                        else name in prompt_manager._scenario_presets) \
                or prompt_vault.vault_has_prompt(name)
            if existing:
                msg = f"Prompt '{name}' already exists (overwrite not allowed)"
                logger.warning(msg)
                return False, msg

        # Shape guards — a persisted content:null once took the whole UI
        # down (/api/init 500 on len(None)); non-string/dict shapes detonate
        # in the renderer later. Reject at the write door.
        if prompt_type == 'monolith' and not isinstance(data.get('content'), str):
            return False, "Prompt content must be a string"
        if prompt_type == 'assembled':
            comps = data.get('components')
            if not isinstance(comps, dict):
                return False, "Assembled prompt requires a components dict"
            bad = [k for k, v in comps.items() if not isinstance(v, (str, list))]
            if bad:
                return False, f"Component values must be strings or lists (bad: {', '.join(bad)})"

        # ── Vault write routing (see docstring) ──
        if origin == 'vault' and not _vault_open():
            logger.warning(f"Refused vault-origin save of '{name}' while locked")
            return False, VAULT_LOCKED_MSG
        in_user = (name in prompt_manager._monoliths
                   or name in prompt_manager._scenario_presets)
        if not in_user and _private_turn_sealed():
            logger.warning("Refused a new prompt from a private turn that outlived the seal")
            return False, VAULT_SEALED_TURN_MSG
        if prompt_type == 'monolith' and name in prompt_manager._monoliths and _private_chat_turn():
            logger.warning("Refused a private chat's edit to a plaintext prompt's text")
            return False, SHARED_PROMPT_MSG.format(name=name)
        if not in_user and not _vault_open() and prompt_vault.vault_has_prompt(name):
            logger.warning("Refused a save over a vault prompt name from a reader "
                           "who may not see the vault")
            return False, VAULT_TAKEN_MSG
        if not in_user and _vault_open() and origin != 'regular':
            from core import prompt_packs
            pack_shadow_edit = (name in prompt_packs.get_sources()
                                and not prompt_vault.vault_has_prompt(name))
            if origin == 'vault' or not pack_shadow_edit:
                if prompt_type == 'monolith':
                    ok, code = prompt_vault.set_monolith(name, data['content'])
                else:
                    ok, code = prompt_vault.set_preset(name, data['components'].copy())
                if not ok:
                    if code == 'cross_type':
                        return False, (f"Name '{name}' already exists as the other "
                                       f"prompt type in the vault")
                    return False, f"Vault save refused ({code})"
                logger.info(f"Saved {prompt_type} '{name}' (vault)")
                return True, f"Saved {'monolith' if prompt_type == 'monolith' else 'assembled'} '{name}' (vault)"
            if prompt_type == 'monolith' and _private_chat_turn():
                # a built-in prompt: her edit would become a plaintext copy of it
                logger.warning("Refused a private chat's edit to a built-in prompt's text")
                return False, SHARED_PROMPT_MSG.format(name=name)

        # Mutate + save inside the manager lock: unlocked mutation raced the
        # file watcher's reload() dict REBIND — the write landed in an
        # abandoned dict and the save persisted the reloaded one (silent
        # loss with a success response). Savers propagate refusal (the
        # load-failed latch) instead of returning None.
        if prompt_type == 'monolith':
            with prompt_manager._lock:
                prompt_manager._monoliths[name] = {
                    'content': data['content'],
                    'privacy_required': data.get('privacy_required', False)
                }
                saved = prompt_manager.save_monoliths(reason=reason, audit=audit)
            if not saved:
                return False, ("Save refused — the prompt store failed to load earlier. "
                               "Fix user/prompts/prompt_monoliths.json and reload.")
            logger.info(f"Saved monolith '{name}'")
            return True, f"Saved monolith '{name}'"

        elif prompt_type == 'assembled':
            components = data['components'].copy()
            # Store privacy_required at top level of preset
            components['_privacy_required'] = data.get('privacy_required', False)
            with prompt_manager._lock:
                prompt_manager._scenario_presets[name] = components
                saved = prompt_manager.save_scenario_presets(reason=reason, audit=audit)
            if not saved:
                return False, ("Save refused — the prompt store failed to load earlier. "
                               "Fix user/prompts/prompt_pieces.json and reload.")
            logger.info(f"Saved assembled prompt '{name}'")
            return True, f"Saved assembled '{name}'"

        else:
            msg = f"Unknown prompt type: {prompt_type}"
            logger.error(msg)
            return False, msg
            
    except Exception as e:
        logger.error(f"Failed to save prompt '{name}': {e}")
        import traceback
        traceback.print_exc()
        return False, str(e)


def delete_prompt(name: str, reason: str = None) -> bool:
    """Delete a prompt from storage.

    If it is the preset the person's outfit came from, the outfit is handed
    off to 'default' (the pieces stay on, under no name; a private preset's
    pieces stay private) and SETTINGS_CHANGED is published. A chat still
    pointing at the deleted name wears `default` from its next turn and says
    so (core/brain.py). H3 fix 2026-04-22: never a silent stale state.
    """
    try:
        deleted = False

        # Is this the preset the person's outfit came from? Then the outfit
        # is handed off to `default` below: the pieces stay on, under no name.
        try:
            was_active = prompt_state.get_active_preset_name() == name and name != 'default'
        except Exception:
            was_active = False

        # Delete from monoliths if present — PRIVATE dict membership, not the
        # merged property: pack-shipped prompts are read-only (mirror-only
        # rule). Deleting a user entry that shadows a pack prompt makes the
        # pack version show through again — intended.
        if name in prompt_manager._monoliths:
            with prompt_manager._lock:
                del prompt_manager._monoliths[name]
                prompt_manager.save_monoliths(reason=reason)
            logger.info(f"Deleted monolith '{name}'")
            deleted = True

        # Delete from scenario_presets if present
        if name in prompt_manager._scenario_presets:
            with prompt_manager._lock:
                del prompt_manager._scenario_presets[name]
                prompt_manager.save_scenario_presets(reason=reason)
            logger.info(f"Deleted assembled prompt '{name}'")
            deleted = True

        # Vault entries (only visible — and deletable — while unlocked).
        # Only when no user entry was deleted: removing a user shadow
        # reveals the vault version underneath, same shadow-reveal
        # semantics as packs. Sealed names fall through to not-found.
        if not deleted:
            from core import prompt_vault
            if _vault_open():      # the reader rule: only who may see it may delete it
                for _deleter, _kind in ((prompt_vault.delete_monolith, 'monolith'),
                                        (prompt_vault.delete_preset, 'assembled')):
                    ok, _code = _deleter(name)
                    if ok:
                        logger.info(f"Deleted {_kind} '{name}' (vault)")
                        deleted = True
                        break

        # Hand off active state loudly if we just deleted the active prompt.
        if deleted and was_active:
            try:
                prompt_state.set_worn_name('default')
                logger.warning(
                    f"Deleted prompt '{name}' was the outfit worn — it is "
                    f"'default' now. Chats still pointing at '{name}' wear "
                    f"`default` from their next turn (and say so)."
                )
                # (A settings_changed for a key `active_prompt` went out here.
                # No page read it, it was no setting, and its `reason` carried
                # the deleted prompt's name, a vault preset's included.)
            except Exception as e:
                logger.error(f"Active-preset reset after delete failed: {e}")
        
        if not deleted:
            from core import prompt_packs
            if name in prompt_packs.get_sources():
                logger.warning(
                    f"Prompt '{name}' is shipped by plugin "
                    f"'{prompt_packs.get_sources()[name]}' — read-only, not "
                    f"deleted. Disable the plugin to remove it, or save a "
                    f"user prompt with the same name to shadow it."
                )
            else:
                logger.warning(f"Prompt '{name}' not found in any storage")
            return False
        
        return True
        
    except Exception as e:
        logger.error(f"Failed to delete prompt '{name}': {e}")
        return False


def save_component(comp_type: str, key: str, value: str,
                   reason: str = None, origin: str = None) -> tuple[bool, str]:
    """Item-level save funnel for a single prompt piece (create or update).

    THE single write path for pieces — the web route and the AI meta tool
    both land here (phase 0 of the prompt vault: per-item write routing
    needs item identity, which save_components() doesn't have). Writes the
    PRIVATE dict under the manager lock (watcher-reload rebind race),
    propagates a refused save, publishes COMPONENTS_CHANGED.

    Vault routing mirrors save_prompt: existing user piece stays regular,
    existing vault piece stays vault, pack-shadow edits stay regular, NEW
    pieces follow the lock state (unlocked → vault). origin='vault' while
    locked is refused with VAULT_LOCKED_MSG (stale-editor guard, finding 6).
    Vault-routed events are NAME-FREE — every open tab receives them, and a
    vault name must never ride the bus.
    """
    if not isinstance(value, str):
        return False, "Component value must be a string"
    from core import prompt_vault
    if origin == 'vault' and not _vault_open():
        logger.warning(f"Refused vault-origin piece save '{comp_type}/{key}' while locked")
        return False, VAULT_LOCKED_MSG
    in_user = key in prompt_manager._components.get(comp_type, {})
    if not in_user and _private_turn_sealed():
        logger.warning("Refused a new piece from a private turn that outlived the seal")
        return False, VAULT_SEALED_TURN_MSG
    if in_user and _private_chat_turn():
        logger.warning("Refused a private chat's edit to a plaintext piece's text")
        return False, SHARED_PIECE_MSG.format(piece=f"{comp_type}/{key}")
    if not in_user and not _vault_open() and prompt_vault.vault_has_piece(comp_type, key):
        logger.warning("Refused a save over a vault piece key from a reader "
                       "who may not see the vault")
        return False, VAULT_TAKEN_MSG
    if not in_user and _piece_asleep(comp_type, key):
        # the funnel's own check: a writer that skipped piece_key_problem
        # (an update of a key that is not here) still cannot shadow it
        logger.warning("Refused a new plaintext piece under a sealed vault key")
        return False, PIECE_ASLEEP_MSG.format(piece=f"{comp_type}/{key}")
    if not in_user and _vault_open() and origin != 'regular':
        from core import prompt_packs
        pack_shadow_edit = (prompt_packs.piece_source(comp_type, key) is not None
                            and not prompt_vault.vault_has_piece(comp_type, key))
        if origin == 'vault' or not pack_shadow_edit:
            ok, code = prompt_vault.set_piece(comp_type, key, value)
            if not ok:
                return False, f"Vault save refused ({code})"
            try:
                from core.event_bus import publish, Events
                publish(Events.COMPONENTS_CHANGED, {"action": "vault_changed"})
            except Exception:
                pass
            _revalidate_if_active_uses([(comp_type, key)])
            return True, f"Saved {comp_type}/{key} (vault)"
        if _private_chat_turn():
            # a built-in piece: her edit would become a plaintext copy of it
            logger.warning("Refused a private chat's edit to a built-in piece's text")
            return False, SHARED_PIECE_MSG.format(piece=f"{comp_type}/{key}")
    with prompt_manager._lock:
        prompt_manager._components.setdefault(comp_type, {})[key] = value
        saved = prompt_manager.save_components(reason=reason)
    if not saved:
        return False, ("Save refused — the prompt store failed to load earlier. "
                       "Fix user/prompts/prompt_pieces.json and reload.")
    try:
        from core.event_bus import publish, Events
        publish(Events.COMPONENTS_CHANGED, {"type": comp_type, "key": key})
    except Exception:
        pass
    _revalidate_if_active_uses([(comp_type, key)])
    return True, f"Saved {comp_type}/{key}"


def delete_component(comp_type: str, key: str,
                     reason: str = None) -> tuple[bool, str]:
    """Item-level delete funnel for a prompt piece (user entries only).

    Returns (ok, code): code is '' on success, else one of
    'not_found' | 'pack_owned' | 'store_latch' — callers keep their own
    HTTP-status mapping / tool wording. Membership is checked UNDER the
    lock (the old route grabbed the dict reference before locking — a
    watcher reload between check and lock could rebind it and the delete
    landed in an abandoned dict).
    """
    with prompt_manager._lock:
        user_components = prompt_manager._components
        present = comp_type in user_components and key in user_components[comp_type]
        if present:
            del user_components[comp_type][key]
            saved = prompt_manager.save_components(reason=reason)
    if not present:
        # Vault piece? (Only reachable while unlocked — delete_piece answers
        # 'locked'/'not_found' otherwise and we fall through.) User-shadow
        # deletes stay in the branch above and reveal the vault version.
        from core import prompt_vault
        # the reader rule: only who may see a vault piece may delete it
        ok_vault = _vault_open() and prompt_vault.delete_piece(comp_type, key)[0]
        if ok_vault:
            try:
                from core.event_bus import publish, Events
                publish(Events.COMPONENTS_CHANGED, {"action": "vault_changed"})
            except Exception:
                pass
            return True, ''
        from core import prompt_packs
        if prompt_packs.piece_source(comp_type, key):
            return False, 'pack_owned'
        return False, 'not_found'
    if not saved:
        return False, 'store_latch'
    try:
        from core.event_bus import publish, Events
        publish(Events.COMPONENTS_CHANGED,
                {"type": comp_type, "key": key, "action": "deleted"})
    except Exception:
        pass
    return True, ''


def is_vault_prompt(name: str) -> bool:
    """True when NAME currently resolves from the vault (present in the
    unlocked vault and not shadowed by a user entry). Routes use this for
    event hygiene: vault-resolved names never ride the event bus."""
    from core import prompt_vault
    return (prompt_vault.vault_has_prompt(name)
            and name not in prompt_manager._monoliths
            and name not in prompt_manager._scenario_presets)


# ── v1.1 store toggle: move items between the vault and the regular store ──
# Sequencing rule (both directions): WRITE the destination before DELETING
# the source — a crash mid-move leaves the item duplicated (user copy
# shadows vault), never lost. Plaintext-side saves run audit=False: the
# move itself is names-only in the ledger (the vault side's own row tells
# the story); past ledger history of a moved-in prompt is history.

# Move-in used to write straight over a vault item of the same name: with a
# plaintext copy shadowing it, ticking "in vault" replaced the vault original
# with the shadow's text (isolation hunt C3, 2026-11-23). The mirror of the
# move-out refusal below.
VAULT_HAS_IT_MSG = ("{item} is already in the vault, under this copy. Moving this one in "
                    "would replace it — rename or delete one of the two first")


def _vault_refusal(code: str) -> str:
    """'locked' must surface as VAULT_LOCKED_MSG — move_batch stops the loop
    on that exact string (E3#9)."""
    return VAULT_LOCKED_MSG if code == 'locked' else f"Vault refused the move ({code})"


def _try_save(saver, what: str) -> bool:
    """A store save that RAISES (disk full, replace failure) is a failed save,
    not an exception the mover leaks past its restore."""
    try:
        return bool(saver(reason=f"moved '{what}' into the vault", audit=False))
    except Exception as e:
        logger.error(f"Store save failed moving '{what}' into the vault: {e}")
        return False


def move_prompt_to_vault(name: str, publish: bool = True) -> tuple[bool, str]:
    """Regular store → vault. Privacy becomes True by construction.
    publish=False: caller batches many moves and publishes once (move_batch)."""
    from core import prompt_vault
    if not prompt_vault.vault_unlocked():
        return False, VAULT_LOCKED_MSG
    # IN movers pop-and-restore like the OUT twins (pre-push hunt 2026-09-08,
    # E3#1): deleting from memory and then failing the plaintext save left a
    # "ghost move" — 🗝 in the UI, plaintext still on disk, restart reverts.
    with prompt_manager._lock:
        if (name in prompt_manager._monoliths or name in prompt_manager._scenario_presets) \
                and prompt_vault.vault_has_prompt(name):
            return False, VAULT_HAS_IT_MSG.format(item=f"'{name}'")
        if name in prompt_manager._monoliths:
            entry = prompt_manager._monoliths[name]
            content = entry.get('content', '') if isinstance(entry, dict) else str(entry)
            ok, code = prompt_vault.set_monolith(name, content)
            if not ok:
                return False, _vault_refusal(code)
            prompt_manager._monoliths.pop(name)
            saved = _try_save(prompt_manager.save_monoliths, name)
            if not saved:
                prompt_manager._monoliths[name] = entry
        elif name in prompt_manager._scenario_presets:
            entry = prompt_manager._scenario_presets[name]
            preset = {k: v for k, v in entry.items() if k != '_privacy_required'}
            ok, code = prompt_vault.set_preset(name, preset)
            if not ok:
                return False, _vault_refusal(code)
            prompt_manager._scenario_presets.pop(name)
            saved = _try_save(prompt_manager.save_scenario_presets, name)
            if not saved:
                prompt_manager._scenario_presets[name] = entry
        else:
            return False, f"Prompt '{name}' not found in the regular store"
    if not saved:
        return False, (f"'{name}' is in the vault, but the regular-store delete "
                       f"failed to persist (store latch) — the plaintext copy "
                       f"still shadows it. Fix the store and retry.")
    # Referrers may already point at the name (it was a public prompt) —
    # stamp the refs index only if something actually references it.
    if _vault_name_still_referenced(name):
        prompt_vault.refs_stamp(name)
    if publish:
        _publish_vault_changed()
    logger.info(f"Moved prompt '{name}' into the vault")
    return True, f"Moved '{name}' into the vault"


def move_prompt_from_vault(name: str, publish: bool = True) -> tuple[bool, str]:
    """Vault → regular store. Leaving the vault CLEARS privacy_required
    (Krem's ruling 2026-08-12: vault membership IS the privacy bit)."""
    from core import prompt_vault
    if not prompt_vault.vault_unlocked():
        return False, VAULT_LOCKED_MSG
    if name in prompt_manager._monoliths or name in prompt_manager._scenario_presets:
        return False, (f"'{name}' also exists in the regular store — the user "
                       f"copy already shadows the vault copy; delete one first")
    monos = prompt_vault.overlay_monoliths()
    presets = prompt_vault.overlay_presets()
    if name in monos:
        with prompt_manager._lock:
            prompt_manager._monoliths[name] = {
                'content': monos[name].get('content', ''), 'privacy_required': False}
            saved = prompt_manager.save_monoliths(
                reason=f"moved '{name}' out of the vault", audit=False)
            if not saved:
                prompt_manager._monoliths.pop(name, None)
        if not saved:
            return False, "Regular store refused the save (store latch) — nothing moved"
        ok, code = prompt_vault.delete_monolith(name)
    elif name in presets:
        preset = {k: v for k, v in presets[name].items() if k != '_privacy_required'}
        preset['_privacy_required'] = False
        with prompt_manager._lock:
            prompt_manager._scenario_presets[name] = preset
            saved = prompt_manager.save_scenario_presets(
                reason=f"moved '{name}' out of the vault", audit=False)
            if not saved:
                prompt_manager._scenario_presets.pop(name, None)
        if not saved:
            return False, "Regular store refused the save (store latch) — nothing moved"
        ok, code = prompt_vault.delete_preset(name)
    else:
        return False, f"'{name}' is not in the vault"
    if not ok:
        return False, (f"Copied out, but the vault-side delete failed ({code}) — "
                       f"the regular copy shadows the vault copy")
    if publish:
        _publish_vault_changed()
    logger.info(f"Moved prompt '{name}' out of the vault")
    return True, f"Moved '{name}' to the regular store (now public — privacy flag cleared)"


def move_piece_to_vault(comp_type: str, key: str, publish: bool = True) -> tuple[bool, str]:
    from core import prompt_vault
    if not prompt_vault.vault_unlocked():
        return False, VAULT_LOCKED_MSG
    with prompt_manager._lock:
        if key not in prompt_manager._components.get(comp_type, {}):
            return False, f"Piece '{comp_type}/{key}' not found in the regular store"
        if prompt_vault.vault_has_piece(comp_type, key):
            return False, VAULT_HAS_IT_MSG.format(item=f"'{comp_type}/{key}'")
        ok, code = prompt_vault.set_piece(comp_type, key,
                                          prompt_manager._components[comp_type][key])
        if not ok:
            return False, _vault_refusal(code)
        value = prompt_manager._components[comp_type].pop(key)
        saved = _try_save(prompt_manager.save_components, f"{comp_type}/{key}")
        if not saved:
            prompt_manager._components[comp_type][key] = value
    if not saved:
        return False, (f"'{comp_type}/{key}' is in the vault, but the regular-store "
                       f"delete failed to persist — the plaintext copy still shadows it")
    if publish:
        _publish_vault_changed(components=True)
    logger.info(f"Moved piece '{comp_type}/{key}' into the vault")
    return True, f"Moved '{comp_type}/{key}' into the vault"


def move_piece_from_vault(comp_type: str, key: str, publish: bool = True) -> tuple[bool, str]:
    from core import prompt_vault
    if not prompt_vault.vault_unlocked():
        return False, VAULT_LOCKED_MSG
    if key in prompt_manager._components.get(comp_type, {}):
        return False, f"'{comp_type}/{key}' also exists in the regular store — delete one copy first"
    if not prompt_vault.vault_has_piece(comp_type, key):
        return False, f"'{comp_type}/{key}' is not in the vault"
    value = prompt_vault.overlay_components().get(comp_type, {}).get(key, '')
    with prompt_manager._lock:
        prompt_manager._components.setdefault(comp_type, {})[key] = value
        saved = prompt_manager.save_components(
            reason=f"moved '{comp_type}/{key}' out of the vault", audit=False)
        if not saved:
            prompt_manager._components[comp_type].pop(key, None)
    if not saved:
        return False, "Regular store refused the save (store latch) — nothing moved"
    ok, code = prompt_vault.delete_piece(comp_type, key)
    if not ok:
        return False, (f"Copied out, but the vault-side delete failed ({code}) — "
                       f"the regular copy shadows the vault copy")
    if publish:
        _publish_vault_changed(components=True)
    logger.info(f"Moved piece '{comp_type}/{key}' out of the vault")
    return True, f"Moved '{comp_type}/{key}' to the regular store (plaintext)"


def move_batch(direction: str, items: list) -> dict:
    """Bulk store toggle (the roster's multi-check Move In/Out). Runs the
    per-item movers — same battle-tested paths, same write-before-delete
    sequencing — with their per-item SSE publish OFF, then publishes ONCE.
    Before this the client looped /api/vault/move and every success fired an
    event that made the same tab reload the whole Prompts view (N fetches),
    throttling a 150-item batch to ~1 item / 2s, blind, for five minutes
    (Krem, 2026-09-08). Pieces first, then prompts (a prompt's move never
    cascades its pieces). Returns per-item receipts; a mid-batch seal (idle
    timer / another tab) stops the loop instead of 100 identical refusals."""
    from core import prompt_vault
    if not prompt_vault.vault_unlocked():
        return {'moved': 0, 'failed': len(items), 'locked': True,
                'results': [{'item': it, 'ok': False, 'msg': VAULT_LOCKED_MSG} for it in items]}
    order = sorted(items, key=lambda it: 0 if it.get('kind') == 'piece' else 1)
    results, moved, any_piece = [], 0, False
    for i, it in enumerate(order):
        kind = it.get('kind')
        try:
            if kind == 'piece':
                fn = move_piece_to_vault if direction == 'in' else move_piece_from_vault
                ok, msg = fn(str(it.get('comp_type') or ''), str(it.get('key') or ''), publish=False)
                any_piece = True
            elif kind == 'prompt':
                fn = move_prompt_to_vault if direction == 'in' else move_prompt_from_vault
                ok, msg = fn(str(it.get('name') or ''), publish=False)
            else:
                ok, msg = False, "kind must be 'prompt' or 'piece'"
        except Exception as e:
            logger.error(f"Vault batch item failed {it}: {e}", exc_info=True)
            ok, msg = False, str(e)
        results.append({'item': it, 'ok': bool(ok), 'msg': msg})
        moved += 1 if ok else 0
        if msg == VAULT_LOCKED_MSG:
            results.extend({'item': rest, 'ok': False, 'msg': VAULT_LOCKED_MSG}
                           for rest in order[i + 1:])
            break
    _publish_vault_changed(components=any_piece)
    logger.info(f"Vault batch ({direction}): {moved} moved, {len(results) - moved} failed")
    return {'moved': moved, 'failed': len(results) - moved, 'results': results}


def _publish_vault_changed(components=False):
    """Name-free refresh nudge for both stores' listeners."""
    try:
        from core.event_bus import publish, Events
        publish(Events.PROMPT_CHANGED, {"name": "", "action": "vault_changed"})
        if components:
            publish(Events.COMPONENTS_CHANGED, {"action": "vault_changed"})
    except Exception:
        pass


def vault_ref_sync(new_name=None, old_name=None):
    """References-index bookkeeping (ruling C amendment) — called by the
    three referrer funnels (chat settings, personas, continuity tasks)
    whenever a prompt reference changes hands.

    Stamp: only lands for names in the UNLOCKED vault (refs_stamp no-ops
    otherwise) — locked names aren't offered anywhere, so the index can
    never grow while sealed. Release: any lock state, and only when the
    ground-truth scan says NO referrer still pins the name."""
    try:
        from core import prompt_vault
        if new_name and new_name != old_name:
            prompt_vault.refs_stamp(new_name)
        if old_name and old_name != new_name \
                and old_name in prompt_vault.refs_names() \
                and not _vault_name_still_referenced(old_name):
            prompt_vault.refs_drop(old_name)
    except Exception as e:
        logger.warning(f"Vault ref sync failed: {e}")


def _vault_name_still_referenced(name: str) -> bool:
    """Ground-truth scan across the three referrer classes. Fail-SAFE per
    source: an unreadable source counts as still-referenced — a stale name
    lingering in the index is a smaller sin than dropping a live reference
    (the name was already leaked by the referrer that created it)."""
    try:
        from core.api_fastapi import get_system
        system = get_system()
    except Exception:
        return True
    try:
        # every person's chats, each store asked for by name: this runs after a
        # task deleted itself (nobody acting), and a refusal there read as
        # "still referenced" for good
        from core import acting
        for who in acting.people():
            if name in system.llm_chat.manager_for(who).get_all_prompt_settings():
                return True
    except Exception:
        return True
    try:
        from core.personas.persona_manager import persona_manager
        for p in persona_manager.get_all().values():
            if (p.get('settings') or {}).get('prompt') == name:
                return True
    except Exception:
        return True
    try:
        sched = getattr(system, 'continuity_scheduler', None)
        if sched is not None:
            with sched._lock:
                if any(t.get('prompt') == name for t in sched._tasks.values()):
                    return True
    except Exception:
        return True
    return False


def save_components_batch(items: dict, keep=frozenset(), overwrite: bool = True,
                          reason: str = None) -> tuple[bool, str]:
    """Bulk piece writer (persona-card import): one lock, one disk save,
    one COMPONENTS_CHANGED — not N of each.

    Deliberately NOT vault-routed: importing a shared persona card is
    "install shipped content", not "create private material" — routing it
    by invisible global lock state would be a many-worlds surprise, and
    vaulted pieces would break the card's own re-export. Vault entries are
    created via the item-level funnels or a future per-item toggle (v1.1).

    items: {comp_type: {key: value}}. Non-dict groups and non-string values
    are skipped with a warning (card bundles are third-party data — a
    persisted non-string detonates the renderer later). keep: set of
    (comp_type, key) tuples the user chose to keep local. overwrite False
    skips keys already present in the MERGED view (pack pieces count —
    matches the import UI's "existing" notion).
    """
    from core import prompt_vault
    wrote, written, held = 0, [], 0
    with prompt_manager._lock:
        for comp_type, defs in (items or {}).items():
            if comp_type not in PIECE_TYPES or not isinstance(defs, dict):
                logger.warning(f"Skipping piece group '{comp_type}' in batch")
                continue
            for key, value in defs.items():
                if not isinstance(value, str) or not isinstance(key, str) \
                        or _name_shape_problem(key, "Piece") or ',' in key:
                    logger.warning(f"Skipping malformed piece {comp_type}/{key!r} in batch")
                    continue
                if (comp_type, key) in keep:
                    continue
                # KEY MEMBERSHIP, never text truthiness: an empty local piece
                # is still a piece, and "don't overwrite" must keep it.
                if not overwrite and key in prompt_manager.full_components().get(comp_type, {}):
                    continue
                # A key the vault holds (open or sealed) and this store does
                # not: writing it here would shadow the vault's piece.
                if key not in prompt_manager._components.get(comp_type, {}) \
                        and prompt_vault.holds_piece(comp_type, key):
                    logger.warning("Skipping an imported piece: the vault holds a piece under its key")
                    held += 1
                    continue
                prompt_manager._components.setdefault(comp_type, {})[key] = value
                written.append((comp_type, key))
                wrote += 1
        saved = prompt_manager.save_components(reason=reason) if wrote else True
    if not saved:
        return False, ("Save refused — the prompt store failed to load earlier. "
                       "Fix user/prompts/prompt_pieces.json and reload.")
    if wrote:
        # The old import loop published nothing — imported pieces sat stale
        # in every open tab until a manual refresh.
        try:
            from core.event_bus import publish, Events
            publish(Events.COMPONENTS_CHANGED, {"action": "imported", "count": wrote})
        except Exception:
            pass
        _revalidate_if_active_uses(written)
    return True, (f"Wrote {wrote} pieces" + (
        f"; {held} left out (the vault holds a piece with the same name)" if held else ""))


def activate_prompt(name: str, system) -> tuple[bool, str]:
    """Activate a prompt: persist it to the chat's settings (its turns build
    their prompt from that), put an assembled preset's pieces on the person,
    track the active preset.

    Single implementation shared by the /api/prompts/{name}/load route and
    the meta tools (which previously duplicated this via loopback HTTP).
    Publishes PROMPT_CHANGED `loaded` for UI consumers.

    Stream-aware: during a phone/driver stream (brain override installed for
    a non-active chat) a prompt switch stamps THAT chat's settings only —
    the global live prompt belongs to the UI's active chat and stays put.
    Before this, a mid-call prompt_switch costumed the operator's web chat.
    """
    data = get_prompt(name)
    if not data:
        return False, f"Prompt '{name}' not found"

    try:
        from core.chat.stream_brain import get_override
        _o = get_override()
        stream_chat = _o.get('chat') if _o else None
    except Exception:
        _o = None
        stream_chat = None
    if _o and _o.get('ephemeral'):
        # Chatless background turn: no chat to costume, and the operator
        # branch below is a LIVE recostume of the user's open chat.
        return False, ("You're not in a chat right now (background task) — "
                       "prompt unchanged")
    if stream_chat and stream_chat != system.llm_chat.session_manager.get_active_chat_name():
        # update_chat_settings routes to the effective (stream) chat.
        system.llm_chat.session_manager.update_chat_settings(
            {"prompt": name}, expected_active=stream_chat)
        return True, f"Activated '{name}' for chat '{stream_chat}' (takes effect next turn)"

    _sm = system.llm_chat.session_manager
    # Stamp FIRST (hunt 2026-09-04 S5-08): the old order ran the live
    # recostume, then the refusable write — a refused stamp (vault eviction
    # retargeted the active chat) left the landing chat WEARING an unstamped
    # persona while reporting failure. Refusal now precedes every mutation.
    _active = _sm.get_active_chat_name()
    _prev = (_sm.get_chat_settings() or {}).get('prompt') or 'default'
    if not _sm.update_chat_settings({"prompt": name}, expected_active=_active):
        return False, (f"Active chat changed mid-activation — '{name}' not "
                       f"applied")
    # C-5 still holds: a preset that fails validation aborts with the worn
    # pieces AND tracker untouched — and restores the stamp it took.
    if name in prompt_manager.full_scenario_presets():
        if not prompt_state.apply_scenario(name):
            _sm.update_chat_settings({"prompt": _prev}, expected_active=_active)
            return False, (f"Preset '{name}' failed validation — activation "
                           f"aborted, previous prompt kept")
    try:
        from core import acting
        from core.event_bus import publish, Events
        publish(Events.PROMPT_CHANGED, {"name": name, "action": "loaded"},
                owner=acting.person() or acting.EVERYONE)       # put on THIS person's chat
    except Exception:
        pass
    return True, f"Activated '{name}'"


def _revalidate_if_active_uses(pairs) -> None:
    """Put the outfit on again when a piece of the preset it came from just
    changed (a piece renamed or removed from that preset: scout S2,
    2026-11-08)."""
    try:
        active = prompt_state.get_active_preset_name()
        preset = prompt_manager.full_scenario_presets().get(active) if active else None
        if not isinstance(preset, dict):
            return
        for t, k in pairs:
            v = preset.get(t)
            if v == k or (isinstance(v, list) and k in v):
                revalidate_active(reason=f"piece {t}/{k} changed")
                return
    except Exception as e:
        logger.debug(f"[PROMPTS] active re-render check skipped: {e}")


def revalidate_active(system=None, reason: str = "") -> bool:
    """revalidate_mine for whoever is acting; for the house (the prompt file
    watcher, a pack leaving), for each person as them. What a person wears is
    their own (core/prompt_state.py): asked as nobody, under rule 1, a disk
    edit no longer re-dressed anyone (hunt, v3 rung 4 pass 3)."""
    from core import acting
    if acting.person() is not None:
        return revalidate_mine(system, reason)
    ok = True
    for who in acting.people():
        with acting.as_(who, 'house'):
            ok = revalidate_mine(system, reason) and ok
    return ok


def revalidate_mine(system=None, reason: str = "") -> bool:
    """Put the ACTIVE prompt's pieces on again after storage changed
    underneath them: file-watcher reload, pack unregister, delete-active,
    active-preset edit, a vault lock. The pieces the person wears are a COPY
    of the preset's (core/prompt_state.py), and this is what keeps the copy
    true; a name that no longer resolves hands off to `default`. (It also
    re-rendered a process-wide prompt text. That is gone: a turn builds its
    prompt from the store when it runs, core/brain.py.)
    """
    try:
        if system is None:
            # get_system RAISES (503) before the system is up — quiet no-op,
            # not an error: a file save during the boot window is normal.
            try:
                from core.api_fastapi import get_system
                system = get_system()
            except Exception:
                return False
        if system is None or not getattr(system, 'llm_chat', None):
            return False

        name = prompt_state.get_active_preset_name()
        if name == 'default':
            return True                 # the outfit came from no preset: nothing to put on again

        if name in prompt_manager.full_scenario_presets():
            if not prompt_state.apply_scenario(name):
                # The preset went bad under us (disk edit) — loud handoff to
                # default: the pieces stay on, under no name.
                logger.warning(f"[PROMPTS] Worn preset '{name}' failed to "
                               f"re-apply — handing off to assembled default")
                prompt_state.set_worn_name('default')
                name = 'default'
        else:
            # The preset the outfit came from is gone from storage (FULL view:
            # a vault preset this reader may not see is not gone) — loud
            # handoff to default, same H3 discipline as delete_prompt.
            logger.warning(f"[PROMPTS] Worn preset '{name}' no longer resolves — "
                           f"the outfit is 'default' now")
            prompt_state.set_worn_name('default')
        logger.info(f"[PROMPTS] Revalidated active prompt '{name}'"
                    + (f" — {reason}" if reason else ""))
        return True
    except Exception as e:
        logger.warning(f"[PROMPTS] revalidate_active failed: {e}")
        return False

# ── cleanup & bulk tools (usage index + piece trash) ──────────────────────
# Two primitives the delete-modal and cleanup tools ride on. Trash is the
# safety net for bulk deletes: plaintext pieces move to a sidecar store
# instead of dying, and the vault-unlock reconcile restores anything a
# hidden vault prompt still referenced. Vault/pack pieces never land here —
# vault deletes stay inside the vault funnel, pack pieces are read-only.

def piece_usage() -> dict:
    """{type: {key: [prompt names]}} across ALL assembled prompts — user +
    packs + vault overlay. Vault prompts are visible only while unlocked;
    destructive callers must gate on vault state (or the piece-refs hashes)."""
    usage = {}
    # full view: the delete tools act on this, and "unused" must be true for
    # every reader. It carries vault prompt names - editor routes only.
    for name, comps in prompt_manager.full_scenario_presets().items():
        if not isinstance(comps, dict):
            continue
        for ctype, val in comps.items():
            if ctype.startswith('_'):
                continue
            keys = val if isinstance(val, list) else ([val] if val else [])
            for k in keys:
                if isinstance(k, str) and k:
                    usage.setdefault(ctype, {}).setdefault(k, []).append(name)
    return usage


def _trash_path():
    return prompt_manager.USER_DIR / "prompt_pieces_trash.json"


def _load_trash() -> list:
    path = _trash_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        items = data.get('items', []) if isinstance(data, dict) else []
        return [it for it in items if isinstance(it, dict)
                and isinstance(it.get('type'), str)
                and isinstance(it.get('key'), str)]
    except Exception as e:
        logger.error(f"Trash store unreadable — treating as empty: {e}")
        return []


def _save_trash(items) -> bool:
    try:
        prompt_manager._write_json_atomic(
            _trash_path(), {"version": 1, "items": items}, ensure_ascii=False)
        return True
    except Exception as e:
        logger.error(f"Trash store save failed: {e}")
        return False


def _publish_components_changed(action):
    try:
        from core.event_bus import publish, Events
        publish(Events.COMPONENTS_CHANGED, {"action": action})
    except Exception:
        pass


def trash_pieces(items, reason=None) -> tuple:
    """Soft-delete pieces: items = [(type, key)]. Plaintext pieces move into
    the sidecar trash store; pieces living in the UNLOCKED vault move into
    the vault's own encrypted trash (content never lands on plaintext disk).
    Returns (trashed, skipped) — trashed rows carry 'store', skipped a 'why'.
    Plaintext ordering is fail-safe: trash persists BEFORE the store delete,
    and a store-save failure rolls both back — a piece is never in neither
    place. Lock order is pm→pv, same as the move funnels."""
    from core import prompt_vault
    vault_ok = []
    vault_skipped = []
    plain_items = []
    for ctype, key in items:
        if key in prompt_manager._components.get(ctype, {}):
            plain_items.append((ctype, key))
        elif prompt_vault.vault_unlocked():
            ok, code = prompt_vault.trash_piece(ctype, key)
            if ok:
                vault_ok.append({'type': ctype, 'key': key, 'store': 'vault'})
            else:
                vault_skipped.append({'type': ctype, 'key': key,
                                      'why': 'not in the plaintext store or unlocked vault'})
        elif prompt_vault.vault_exists():
            # Sealed vault: can't tell a vault piece from a typo — honest skip.
            vault_skipped.append({'type': ctype, 'key': key,
                                  'why': 'vault is locked'})
        else:
            vault_skipped.append({'type': ctype, 'key': key,
                                  'why': 'not in the plaintext store'})
    with prompt_manager._lock:
        trash = _load_trash()
        original = list(trash)
        pending, skipped = [], list(vault_skipped)
        for ctype, key in plain_items:
            store = prompt_manager._components.get(ctype, {})
            if key not in store:
                skipped.append({'type': ctype, 'key': key,
                                'why': 'not in the plaintext store'})
                continue
            trash.append({"type": ctype, "key": key, "text": store[key],
                          "deleted_at": time.time()})
            pending.append((ctype, key))
        if not pending:
            if vault_ok:
                _publish_components_changed('pieces_trashed')
            return vault_ok, skipped
        if not _save_trash(trash):
            return vault_ok, skipped + [{'type': t, 'key': k,
                                         'why': 'trash save failed'}
                                        for t, k in pending]
        removed = {}
        for ctype, key in pending:
            removed[(ctype, key)] = prompt_manager._components[ctype].pop(key)
        if not prompt_manager.save_components(
                reason=reason or f"trashed {len(pending)} piece(s)"):
            for (ctype, key), text in removed.items():
                prompt_manager._components.setdefault(ctype, {})[key] = text
            _save_trash(original)
            return vault_ok, skipped + [{'type': t, 'key': k,
                                         'why': 'store save failed'}
                                        for t, k in pending]
    _publish_components_changed('pieces_trashed')
    logger.info(f"Trashed {len(pending)} plaintext piece(s): "
                + ", ".join(f"{t}/{k}" for t, k in pending)
                + (f" + {len(vault_ok)} vault piece(s)" if vault_ok else ""))
    return (vault_ok
            + [{'type': t, 'key': k, 'store': 'plain'} for t, k in pending]), skipped


def list_trash() -> list:
    """Trash entries newest-first, both stores: plaintext sidecar entries
    carry store='plain'; the vault's encrypted trash (store='vault') joins
    only while unlocked — sealed content stays invisible."""
    from core import prompt_vault
    merged = [{**it, 'store': 'plain'} for it in _load_trash()] \
        + [{**it, 'store': 'vault'} for it in prompt_vault.trash_list()]
    return sorted(merged, key=lambda it: it.get('deleted_at', 0), reverse=True)


def restore_pieces(items) -> tuple:
    """Restore trashed pieces (latest entry per type/key wins; all entries
    for a restored key drop). Never overwrites a live piece — skipped with
    'live piece exists' instead. items: (type, key) or (type, key, store) —
    store 'vault' routes through the vault's encrypted trash (unlocked only),
    default 'plain' hits the sidecar store."""
    from core import prompt_vault
    plain_items, vault_ok, vault_skipped = [], [], []
    for it in items:
        ctype, key = it[0], it[1]
        store = it[2] if len(it) > 2 else 'plain'
        if store != 'vault':
            plain_items.append((ctype, key))
            continue
        ok, code = prompt_vault.trash_restore(ctype, key)
        if ok:
            vault_ok.append({'type': ctype, 'key': key, 'store': 'vault'})
        else:
            why = {'locked': 'vault is locked',
                   'exists': 'live piece exists'}.get(code, 'not in trash')
            vault_skipped.append({'type': ctype, 'key': key, 'why': why})
    with prompt_manager._lock:
        trash = _load_trash()
        restored, skipped, added = [], list(vault_skipped), {}
        for ctype, key in plain_items:
            entries = [it for it in trash
                       if it['type'] == ctype and it['key'] == key]
            if not entries:
                skipped.append({'type': ctype, 'key': key,
                                'why': 'not in trash'})
                continue
            if key in prompt_manager._components.get(ctype, {}):
                skipped.append({'type': ctype, 'key': key,
                                'why': 'live piece exists'})
                continue
            if prompt_vault.holds_piece(ctype, key):
                # restored as plaintext it would shadow the vault's piece
                skipped.append({'type': ctype, 'key': key,
                                'why': 'a vault piece has this name'})
                continue
            latest = max(entries, key=lambda it: it.get('deleted_at', 0))
            prompt_manager._components.setdefault(ctype, {})[key] = \
                latest.get('text', '')
            added[(ctype, key)] = True
            restored.append((ctype, key))
            trash = [it for it in trash
                     if not (it['type'] == ctype and it['key'] == key)]
        if not restored:
            if vault_ok:
                _publish_components_changed('pieces_restored')
            return vault_ok, skipped
        if not prompt_manager.save_components(
                reason=f"restored {len(restored)} piece(s) from trash"):
            for ctype, key in added:
                prompt_manager._components.get(ctype, {}).pop(key, None)
            return vault_ok, skipped + [{'type': t, 'key': k,
                                         'why': 'store save failed'}
                                        for t, k in restored]
        _save_trash(trash)
    _publish_components_changed('pieces_restored')
    logger.info(f"Restored {len(restored)} plaintext piece(s) from trash: "
                + ", ".join(f"{t}/{k}" for t, k in restored)
                + (f" + {len(vault_ok)} vault piece(s)" if vault_ok else ""))
    return (vault_ok
            + [{'type': t, 'key': k, 'store': 'plain'} for t, k in restored]), skipped


def purge_trash() -> int:
    """Empty the trash — both stores while the vault is unlocked; a locked
    vault's trash survives untouched (sealed content can't be purged blind).
    Returns how many entries died. Hard delete — the one place cleanup is
    allowed to be final, and the user asked."""
    from core import prompt_vault
    with prompt_manager._lock:
        trash = _load_trash()
        if trash and not _save_trash([]):
            return 0
    ok, v = prompt_vault.trash_purge()
    vault_n = v if ok and isinstance(v, int) else 0
    total = len(trash) + vault_n
    if total:
        logger.info(f"Purged {total} piece(s) from trash "
                    f"({len(trash)} plaintext, {vault_n} vault)")
    return total


def reconcile_trash_with_vault() -> int:
    """After unlock: restore any trashed piece a vault prompt still
    references. Live-key collisions are skipped inside restore_pieces —
    a live piece already satisfies the reference."""
    from core import prompt_vault
    pairs = prompt_vault.piece_ref_pairs()
    if not pairs:
        return 0
    in_trash = {(it['type'], it['key']) for it in _load_trash()}
    want = [(t, k) for t, k in pairs if (t, k) in in_trash]
    if not want:
        return 0
    restored, _skipped = restore_pieces(want)
    return len(restored)


# ── ref-rewrite primitive + safe rename + dangler detection ──────────────
# The rewrite is THE engine: safe rename and dangler-strip are thin wrappers.
# It covers all three ref surfaces — user presets, unlocked-vault presets,
# and the runtime assembled state — so a rename can't mint danglers.

def _rewrite_assembled_ref(ctype, old_key, new_key=None) -> bool:
    with prompt_state._state_lock:
        st = prompt_state._assembled_state
        val = st.get(ctype)
        if isinstance(val, list):
            if old_key not in val:
                return False
            if new_key and new_key not in val:
                st[ctype] = [new_key if k == old_key else k for k in val]
            else:
                st[ctype] = [k for k in val if k != old_key]
            return True
        if val == old_key:
            st[ctype] = new_key or ''
            return True
    return False


def rewrite_piece_refs(ctype, old_key, new_key=None, reason=None) -> dict:
    """Repoint (new_key) or strip (None) every reference to ctype/old_key.
    Repointing onto a key a list already holds just drops the old one.
    Returns {'changed': [user prompt names], 'vault_changed': [names],
    'assembled': bool, 'vault_locked': bool} — vault_locked means a sealed
    vault MIGHT still reference the old name (hash says yes or unknown)."""
    from core import prompt_vault
    changed = []
    with prompt_manager._lock:
        for name, comps in prompt_manager._scenario_presets.items():
            if not isinstance(comps, dict):
                continue
            val = comps.get(ctype)
            if isinstance(val, list):
                if old_key in val:
                    if new_key and new_key not in val:
                        comps[ctype] = [new_key if k == old_key else k for k in val]
                    else:
                        comps[ctype] = [k for k in val if k != old_key]
                    changed.append(name)
            elif val == old_key:
                comps[ctype] = new_key or ''
                changed.append(name)
        if changed:
            prompt_manager.save_scenario_presets(
                reason=reason or f"rewrote refs {ctype}/{old_key} -> {new_key or '(removed)'}")
    vault_changed, vcode = prompt_vault.rewrite_piece_refs(ctype, old_key, new_key)
    vault_locked = (vcode == 'locked'
                    and prompt_vault.piece_vault_referenced(ctype, old_key) is not False)
    assembled = _rewrite_assembled_ref(ctype, old_key, new_key)
    if changed or vault_changed or assembled:
        _publish_components_changed('refs_rewritten')
        logger.info(f"Rewrote refs {ctype}/{old_key} -> {new_key or '(removed)'}: "
                    f"{len(changed)} user, {len(vault_changed)} vault"
                    + (", assembled state" if assembled else ""))
    return {'changed': changed, 'vault_changed': vault_changed,
            'assembled': assembled, 'vault_locked': vault_locked}


def rename_prompt(old: str, new: str, reason: str = None) -> tuple[bool, str]:
    """Safe rename: move the prompt IN ITS OWN STORE, then repoint every
    referrer (chats, personas, continuity tasks). Refuses when the new name
    already resolves (user, pack, unlocked vault) — no silent overwrite.
    Replaces the editor's save-new + delete-old, which stranded every
    referrer on the dead name (playwright hunt 2026-11-08)."""
    from core import prompt_vault
    new = (new or '').strip()
    if new == old:
        return False, "That's the same name"
    bad = prompt_name_problem(new)
    if bad:
        return False, bad

    why = reason or f"renamed {old} -> {new}"
    moved = False
    # Resolve the store dicts INSIDE the lock: a watcher reload() rebinds
    # them, and a pop on the abandoned dict would save the un-renamed one.
    with prompt_manager._lock:
        for attr, saver in (('_monoliths', prompt_manager.save_monoliths),
                            ('_scenario_presets', prompt_manager.save_scenario_presets)):
            store = getattr(prompt_manager, attr)
            if old in store:
                store[new] = store.pop(old)
                if not saver(reason=why):
                    store[old] = store.pop(new)
                    return False, "Store save failed — nothing renamed"
                moved = True
                break
    if not moved:
        if not prompt_vault.vault_has_prompt(old):
            from core import prompt_packs
            if old in prompt_packs.get_sources():
                return False, (f"'{old}' is shipped by a plugin — read-only. "
                               f"Duplicate it to make your own copy.")
            return False, f"Prompt '{old}' not found"
        mono = prompt_vault.overlay_monoliths()
        if old in mono:
            ok, code = prompt_vault.set_monolith(new, (mono[old] or {}).get('content', ''))
            gone = prompt_vault.delete_monolith
        else:
            preset = {k: v for k, v in prompt_vault.overlay_presets()[old].items()
                      if k != '_privacy_required'}
            ok, code = prompt_vault.set_preset(new, preset)
            gone = prompt_vault.delete_preset
        if not ok:
            return False, f"Vault refused the rename ({code})"
        gone(old)

    # Referrers (chats, tasks, personas, new-chat defaults) — core/referrers.py.
    from core import referrers
    touched = referrers.prompt_renamed(old, new)
    if prompt_state.get_active_preset_name() == old:
        prompt_state.set_worn_name(new)             # the outfit follows its preset's new name
    # The refs index is the ONLY vault-name surface while locked and holds
    # referenced names only — stamping an unreferenced new name wrote a
    # private prompt's name to plaintext (scout S4, 2026-11-08).
    vault_ref_sync(new if touched else None, old)
    logger.info(f"Renamed prompt '{old}' -> '{new}' ({len(touched)} referrer(s): {touched})")
    return True, f"Renamed to '{new}'" + (f" — updated {len(touched)} reference(s)" if touched else "")


def rename_piece(ctype, old_key, new_key, reason=None) -> tuple[bool, str]:
    """Safe rename: move the piece text to the new key IN ITS OWN STORE,
    then repoint every reference. Refuses when the new key exists anywhere
    in the merged view (no silent shadowing)."""
    from core import prompt_vault
    new_key = (new_key or '').strip()
    if new_key == old_key:
        return False, "That's the same name"
    bad = piece_key_problem(ctype, new_key)
    if bad:
        return False, bad
    with prompt_manager._lock:
        store = prompt_manager._components.get(ctype, {})
        in_plain = old_key in store
        if in_plain:
            store[new_key] = store.pop(old_key)
            if not prompt_manager.save_components(
                    reason=reason or f"renamed {ctype}/{old_key} -> {new_key}"):
                store[old_key] = store.pop(new_key)
                return False, "Store save failed — nothing renamed"
    if not in_plain:
        if not prompt_vault.vault_unlocked() \
                or not prompt_vault.vault_has_piece(ctype, old_key):
            return False, f"'{ctype}/{old_key}' not found (pack-owned or sealed)"
        val = prompt_vault.overlay_components().get(ctype, {}).get(old_key, '')
        ok, code = prompt_vault.set_piece(ctype, new_key, val)
        if not ok:
            return False, f"Vault refused the rename ({code})"
        prompt_vault.delete_piece(ctype, old_key)
    res = rewrite_piece_refs(ctype, old_key, new_key,
                             reason=f"rename {ctype}/{old_key} -> {new_key}")
    n = len(res['changed']) + len(res['vault_changed'])
    msg = f"Renamed to '{new_key}'" + (f" — updated {n} prompt(s)" if n else "")
    if res['vault_locked']:
        msg += " (a locked vault prompt may still use the old name)"
    logger.info(f"Renamed piece {ctype}/{old_key} -> {new_key} ({n} refs updated)")
    return True, msg


def dangling_refs() -> dict:
    """{prompt_name: [{'type','key'}]} — references to pieces missing from
    the merged component view. Vault prompts join only while unlocked, and
    a LOCKED vault makes plaintext refs to sealed pieces LOOK dangling —
    destructive callers must refuse while a vault exists and is locked.
    Full views for the same reason: on a closed reader's view every plain
    preset wearing a vault piece would look dangling, and the strip tool
    removes what this reports."""
    comps = prompt_manager.full_components()
    out = {}
    for name, pcomps in prompt_manager.full_scenario_presets().items():
        if not isinstance(pcomps, dict):
            continue
        bad = []
        for ctype, val in pcomps.items():
            if ctype.startswith('_'):
                continue
            keys = val if isinstance(val, list) else ([val] if val else [])
            for k in keys:
                if isinstance(k, str) and k and k not in comps.get(ctype, {}):
                    bad.append({'type': ctype, 'key': k})
        if bad:
            out[name] = bad
    return out
