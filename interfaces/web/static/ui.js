// ui.js - UI Coordinator (main interface)

import * as Images from './ui-images.js';
import * as Parsing from './ui-parsing.js';
import * as Streaming from './ui-streaming.js';
import * as api from './api.js';
import { lockAnsweredAskCards } from './shared/ask-marker.js';
import { goTo } from './shared/notify.js';
import { usage } from './shared/usage.js';

// DOM references. The chat surface is JS-rendered at boot (surface/surface.js)
// so #chat-container / #chatbg-overlay don't exist at module-eval time —
// main.js calls bindChatDom() right after renderSurface(), before any paint.
// The <template> elements live in static HTML and are safe to grab here.
let chat = document.getElementById('chat-container');
let chatbgOverlay = document.getElementById('chatbg-overlay');
const msgTpl = document.getElementById('message-template');
const statusTpl = document.getElementById('status-template');

export function bindChatDom() {
    chat = document.getElementById('chat-container');
    chatbgOverlay = document.getElementById('chatbg-overlay');
    bindScrollIntent();
}

// Avatar display setting (loaded from /api/init)
let avatarsInChat = true;


// Export setter for immediate updates from settings modal
export const setAvatarsInChat = (val) => { avatarsInChat = val; };

// Avatar path cache - populated from /api/init, eliminates 404 cascades
let avatarPaths = null;

// Persona avatar URL cache - avoids repeated fetches per message
const personaAvatarCache = new Map();

// Current persona for the active chat (set by chat.js when settings load)
let currentPersona = null;
export const setCurrentPersona = (name) => { currentPersona = name; };

// Initialize from /api/init data (called from main.js after init data loads)
export const initFromInitData = (initData) => {
    if (initData.settings?.AVATARS_IN_CHAT !== undefined) {
        avatarsInChat = initData.settings.AVATARS_IN_CHAT !== false;
    }
    if (initData.avatars) {
        avatarPaths = initData.avatars;
    }
};

// Getter for avatar paths (returns cached or fetches if needed)
const loadAvatarPaths = async () => {
    if (avatarPaths) return avatarPaths;

    // Fallback fetch if init data wasn't loaded yet
    try {
        const res = await fetch('/api/avatars');
        if (res.ok) {
            avatarPaths = await res.json();
        }
    } catch (e) {
        avatarPaths = { user: null, assistant: null };
    }
    return avatarPaths || { user: null, assistant: null };
};

// Export for cache invalidation after avatar upload
export const refreshAvatarPaths = async () => {
    try {
        const res = await fetch('/api/avatars');
        if (res.ok) {
            avatarPaths = await res.json();
        }
    } catch (e) {
        // Keep existing cache on error
    }
};

// =============================================================================
// SCROLL MANAGEMENT — intent-based sticky bottom (2026-09-08)
//
// The old rule was pure position: every streamed chunk snapped to the bottom
// if you were within 100px of it. Chunks land every few ms, so scrolling up
// meant out-running the snap — the "scroll of god" on phones and laptops.
// Stickiness is a STATE now. It turns OFF the moment the user scrolls up by
// any means (wheel, touch, scrollbar, keys) and back ON when they return to
// the bottom, tap the ↓ pill, send a message, or a chat loads. Content growth
// never flips it: our own snaps only ever move DOWN, so a scroll event that
// moved UP while the content didn't shrink can only be the user.
// =============================================================================

const RESTICK_PX = 40;       // returning this close to the bottom re-engages
let sticky = true;
let _prevTop = 0, _prevHeight = 0;
let jumpBtn = null;

const distanceFromBottom = () => chatbgOverlay
    ? chatbgOverlay.scrollHeight - chatbgOverlay.clientHeight - chatbgOverlay.scrollTop
    : 0;

const setSticky = (on) => {
    sticky = on;
    jumpBtn?.classList.toggle('show', !on);
};

// force = the user asked for the bottom (send, chat load, regen start):
// re-engage and go. Otherwise content grew — follow it only while stuck.
const scrollToBottomIfSticky = (force = false) => {
    if (!chatbgOverlay) return;
    if (force) setSticky(true);
    if (!sticky) return;
    chatbgOverlay.scrollTop = chatbgOverlay.scrollHeight;
    _prevTop = chatbgOverlay.scrollTop;
    _prevHeight = chatbgOverlay.scrollHeight;
};

export const forceScrollToBottom = () => scrollToBottomIfSticky(true);
// For other scroll owners (image loads): follow the bottom only while stuck.
export const followIfSticky = () => scrollToBottomIfSticky();
export const isStickyToBottom = () => sticky;

function bindScrollIntent() {
    const el = chatbgOverlay;
    if (!el || el.dataset.scrollIntent) return;   // organs.js may hand us the same node again
    el.dataset.scrollIntent = '1';
    jumpBtn = document.getElementById('scroll-jump');
    jumpBtn?.addEventListener('click', () => scrollToBottomIfSticky(true));
    const unstick = () => { if (sticky) setSticky(false); };
    // A short chat has nowhere to scroll: a reflex wheel-up there would
    // unstick with no scroll event ever able to re-stick (D3-B6).
    const scrollable = () => el.scrollHeight > el.clientHeight + 1;
    // Explicit intent — these only ever come from a human, and they fire
    // before the first pixel moves (the touch one is what makes phones work).
    el.addEventListener('wheel', e => { if (e.deltaY < 0 && scrollable()) unstick(); }, { passive: true });
    let touchY = null;
    el.addEventListener('touchstart', e => { touchY = e.touches[0]?.clientY ?? null; }, { passive: true });
    el.addEventListener('touchmove', e => {
        const y = e.touches[0]?.clientY;
        if (touchY != null && y != null && y > touchY + 4 && scrollable()) unstick();   // finger down = content up
        if (y != null) touchY = y;
    }, { passive: true });
    // Everything else (scrollbar drag, keyboard) + the re-engage on return.
    _prevTop = el.scrollTop; _prevHeight = el.scrollHeight;
    el.addEventListener('scroll', () => {
        const top = el.scrollTop, h = el.scrollHeight;
        const max = h - el.clientHeight;
        // An up-move our own snaps can't explain = the user. "The previous
        // position is still reachable" (_prevTop <= max) rules out the clamps
        // that also move scrollTop up: content shrink, viewport GROWTH (devtools
        // closing, rotate) and iOS over-scroll bounce (D3-B4/B5, 2026-09-08).
        if (top < _prevTop - 1 && h >= _prevHeight && _prevTop <= max + 1) unstick();
        else if (!sticky && distanceFromBottom() <= RESTICK_PX) setSticky(true);
        _prevTop = top; _prevHeight = h;
    }, { passive: true });
}

// =============================================================================
// SIMPLE UTILITIES
// =============================================================================

const createElem = (tag, attrs = {}, content = '') => {
    const el = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => k === 'style' ? el.style.cssText = v : el.setAttribute(k, v));
    if (content) el.textContent = content;
    return el;
};

const setAvatarWithFallback = async (img, role) => {
    if (!avatarsInChat) {
        img.style.display = 'none';
        return;
    }
    
    // Lazy load avatars for performance
    img.loading = 'lazy';
    
    // Get cached path (or wait for it to load)
    const paths = await loadAvatarPaths();
    const src = paths[role];
    
    if (src) {
        img.src = src;
        img.onerror = () => { img.style.display = 'none'; };
    } else {
        img.style.display = 'none';
    }
};

// Cache: persona name → resolved avatar URL (or null if no custom avatar)
const _personaAvatarCache = new Map();

// Another Sapphire's rows and live bubble (core/rooms.py, kind 'sapphire'):
// the gem, never the host chat's own persona face.
const GEM_AVATAR = 'data:image/svg+xml;utf8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><text x="50%" y="54%" font-size="26" text-anchor="middle" dominant-baseline="middle">\u{1F48E}</text></svg>');
const setGemAvatar = (img) => {
    if (!avatarsInChat) { img.style.display = 'none'; return; }
    img.loading = 'lazy';
    img.src = GEM_AVATAR;
    img.onerror = () => { img.style.display = 'none'; };
};

const setPersonaAvatar = (img, personaName) => {
    if (!avatarsInChat) {
        img.style.display = 'none';
        return;
    }
    img.loading = 'lazy';

    // Check cache first — avoids repeated 404s for personas without avatars
    if (_personaAvatarCache.has(personaName)) {
        const cached = _personaAvatarCache.get(personaName);
        if (cached) {
            img.src = cached;
            img.onerror = () => { img.style.display = 'none'; };
        } else {
            // Cached as no custom avatar — use default
            loadAvatarPaths().then(paths => {
                if (paths.assistant) {
                    img.src = paths.assistant;
                    img.onerror = () => { img.style.display = 'none'; };
                } else {
                    img.style.display = 'none';
                }
            });
        }
        return;
    }

    const url = `/api/personas/${encodeURIComponent(personaName)}/avatar`;
    img.src = url;
    img.onload = () => { _personaAvatarCache.set(personaName, url); };
    img.onerror = async () => {
        _personaAvatarCache.set(personaName, null);
        const paths = await loadAvatarPaths();
        if (paths.assistant) {
            img.src = paths.assistant;
            img.onerror = () => { img.style.display = 'none'; };
        } else {
            img.style.display = 'none';
        }
    };
};

const createToolbar = (idx, total, role = 'user', failed = false) => {
    const tb = createElem('div', { class: 'toolbar' });
    const buttons = [
        ['trash-btn', 'trash', '\u{1F5D1}\uFE0F', 'Delete'],
        ['regen-btn', 'regenerate', '\u{1F504}', 'Regenerate'],
        ['continue-btn', 'continue', '\u{25B6}\uFE0F', 'Continue'],
        ['edit-btn', 'edit', '\u{270F}\uFE0F', 'Edit'],
        ['replay-btn', 'replay', '\u{1F50A}', 'Replay TTS']
    ];

    buttons.forEach(([cls, act, icon, title]) => {
        // Continue resumes the chat's LAST reply in place — offered only there,
        // never on a failed turn's row (its words aren't hers to go on from),
        // never on a room seat's line (`failed` carries both).
        if (act === 'continue' && (failed || !(role === 'assistant' && idx === total - 1))) return;
        const btn = createElem('button', { class: cls, 'data-action': act, 'data-message-index': idx }, icon);
        btn.title = title;
        tb.appendChild(btn);
    });
    return tb;
};

const updateToolbars = () => {
    const msgs = chat.querySelectorAll('.message:not(.status):not(.error)');
    msgs.forEach((msg, i) => {
        const toolbar = msg.querySelector('.toolbar');
        if (!toolbar) return;
        
        const role = msg.classList.contains('assistant') ? 'assistant' : 'user';
        const failed = msg.classList.contains('llm-error') || msg.classList.contains('seat-line');
        const btns = toolbar.querySelectorAll('button');
        
        if (btns.length === 0) {
            const newToolbar = createToolbar(i, msgs.length, role, failed);
            toolbar.replaceWith(newToolbar);
        } else {
            // The Continue button follows the last reply as messages land.
            const wantCont = role === 'assistant' && i === msgs.length - 1 && !failed;
            if (!!toolbar.querySelector('.continue-btn') !== wantCont) {
                toolbar.replaceWith(createToolbar(i, msgs.length, role, failed));
                return;
            }
            btns.forEach(btn => {
                btn.dataset.messageIndex = i;
                if (btn.classList.contains('trash-btn')) {
                    const toDel = msgs.length - i;
                    const pairs = Math.ceil(toDel / 2);
                    btn.title = `Delete from here (${toDel} msg, ${pairs} pair${pairs === 1 ? '' : 's'})`;
                }
            });
        }
    });
};

export const forceUpdateToolbars = updateToolbars;

// =============================================================================
// MESSAGE CREATION
// =============================================================================

// Identity of a history row for renderHistory's reconcile (broadsword H15):
// role + server timestamp + content length + part count. Cheap, computed on
// the RAW server object (before the avatar strip mutates content) on both
// sides. An edit changes the length; a regen changes the timestamp; the
// streaming bubble and the optimistic user row carry no key at all.
const historyKey = (m) => {
    if (!m || typeof m !== 'object') return '';
    const c = typeof m.content === 'string' ? m.content.length
        : (Array.isArray(m.content) ? m.content.length : 0);
    const parts = Array.isArray(m.parts) ? m.parts : [];
    // An assistant row is ALL parts (no content field): without their text
    // length a Continue (same row, same timestamp, same part count) kept its
    // streamed bubble forever - no footer - and another tab never showed an
    // assistant edit (finisher scout, 2026-11-12).
    const t = parts.reduce((n, x) => n + String(x?.text ?? x?.content ?? x?.result ?? '').length, 0);
    return `${m.role || 'user'}|${m.timestamp || ''}|${c}|${parts.length}|${t}`;
};

const createMessage = (msg, idx = null, total = null, isHistoryRender = false) => {
    const clone = msgTpl.content.cloneNode(true);
    const msgEl = clone.querySelector('.message');
    const avatar = clone.querySelector('.msg-avatar');
    const contentDiv = clone.querySelector('.message-content');
    const wrapper = clone.querySelector('.message-wrapper');
    const tb = wrapper.querySelector('.toolbar');
    
    const role = msg.role || 'user';
    msgEl.classList.add(role);
    if (msg.kind === 'sapphire') {
        setGemAvatar(avatar);
    } else if (role === 'assistant' && msg.persona) {
        setPersonaAvatar(avatar, msg.persona);
    } else {
        setAvatarWithFallback(avatar, role);
    }
    // A chat room's rows (core/rooms.py) carry a speaker + name: a bot's or
    // a guest's name sits over its bubble; a guest (a door's line, mcp:...)
    // sits on the left wearing that persona's face if there is one; the
    // room's own notices are one muted line. The person's rows stay as is.
    if (msg.speaker && msg.name && msg.speaker !== 'user') {
        msgEl.classList.add('seat-line');   // a room's line: its brain is a seat's, not this chat's - no Continue
        if (msg.speaker === 'room') {
            msgEl.classList.add('notice');
        } else {
            wrapper.insertBefore(createElem('div', { class: 'msg-name' }, msg.name), contentDiv);
            if (role === 'user') {
                msgEl.classList.add('guest');
                setPersonaAvatar(avatar, msg.name);
            }
        }
    }

    // The seam of a compress (core/chat/compress.py): this reply is a summary
    // written later by a model, not words said at the time.
    if (msg.compressed && role === 'assistant') {
        wrapper.insertBefore(createElem('div', { class: 'msg-compressed' },
            '\u{1F5DC}️ Compressed summary'), contentDiv);
    }

    if (idx !== null) {
        const toolbar = createToolbar(idx, total, role,
            !!(role === 'assistant' && msg.metadata?.error) || msgEl.classList.contains('seat-line'));
        tb.replaceWith(toolbar);
    }
    
    Parsing.parseContent(contentDiv, msg, isHistoryRender, scrollToBottomIfSticky);

    // Degraded-task signal: when a heartbeat / scheduled task ends without
    // a real reply (context overflow, tool exhaustion, empty LLM), the
    // backend keeps `content` empty so the text never reaches TTS / Discord
    // / Telegram (Apr-24 incident), but it also tags `metadata.degraded_reason`
    // so we can show the user WHY in chat. Italic muted note — no audio path.
    if (role === 'assistant' && !msg.content && msg.metadata?.degraded_reason) {
        const note = createElem(
            'div',
            { class: 'message-degraded row-note' },
            `⚠️ ${msg.metadata.degraded_reason}`
        );
        contentDiv.appendChild(note);
    }

    // Cut off at the reply token ceiling (llm_errors.explain_finish): the words
    // stay, the why and a Fix it ride under them. Amber, not the error red.
    // A reply the provider or its safety check stopped (llm_errors.explain_block):
    // whatever words came first stay, and the stop is said, in the provider's
    // own words when it gave any. Text only: those words are not ours.
    const blocked = role === 'assistant' && msg.metadata?.blocked;
    if (blocked?.text) {
        contentDiv.appendChild(createElem('div', { class: 'message-cutoff message-blocked row-note' },
            `\u26D4 ${blocked.text}`));
    }

    // A reply kept from a turn that failed part way stored its note as a bare
    // string until 2026-12: read both shapes.
    const cutRaw = role === 'assistant' && msg.metadata?.cutoff;
    const cutoff = typeof cutRaw === 'string' ? { text: cutRaw } : cutRaw;
    if (cutoff?.text) {
        const note = createElem('div', { class: 'message-cutoff row-note' }, `\u26A0\uFE0F ${cutoff.text}`);
        if (cutoff.go) {
            const fix = createElem('button', { type: 'button', class: 'llm-error-fix cutoff-fix' }, 'Fix it');
            fix.addEventListener('click', () => goTo(cutoff.go));
            note.appendChild(fix);
        }
        contentDiv.appendChild(note);
    }

    // A failed turn's row (core/chat/llm_errors.py): its words above, a Fix it
    // button when there's a place to go, the raw error folded under Details.
    const failed = role === 'assistant' && msg.metadata?.error;
    if (failed) {
        msgEl.classList.add('llm-error');
        // a Stop before any reply (chat_streaming STOPPED_THINKING): the same
        // kind of row (never sent to the model, Try again replaces it), but
        // nothing went wrong, so it is not painted as a failure
        if (failed.stopped) msgEl.classList.add('llm-stopped');
        const box = createElem('div', { class: 'llm-error-extra row-note' });
        if (failed.go) {
            const fix = createElem('button', { type: 'button', class: 'llm-error-fix' }, 'Fix it');
            fix.addEventListener('click', () => goTo(failed.go));
            box.appendChild(fix);
        }
        if (failed.detail) {
            const d = createElem('details', { class: 'llm-error-detail' });
            d.append(createElem('summary', {}, 'Details'), createElem('pre', {}, failed.detail));
            box.appendChild(d);
        }
        contentDiv.appendChild(box);
    }

    // Add metadata footer for assistant messages — compact line + click-to-
    // expand detail accordion (metrics v2, 2026-08-08).
    if (role === 'assistant' && msg.metadata) {
        const meta = msg.metadata;
        const parts = [];
        const tok = meta.tokens || {};

        // Timestamp — the message's own DB time (every message has one, so
        // this works retroactively on pre-metrics history). Time-only today,
        // "Aug 7 14:32" otherwise.
        const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
        const ts = msg.timestamp ? new Date(msg.timestamp) : null;
        if (ts && !isNaN(ts)) {
            const hm = ts.toTimeString().slice(0, 5);
            parts.push(ts.toDateString() === new Date().toDateString()
                ? hm : `${MONTHS[ts.getMonth()]} ${ts.getDate()} ${hm}`);
        }

        if (meta.duration_seconds) {
            parts.push(`${meta.duration_seconds}s`);
        }
        // the generation hit the model's reply token ceiling: the backend's
        // verdict (metadata.cutoff, llm_errors.explain_finish) - never a JS copy
        // of the finish list. An amber chip at the head of the line.
        // `limit` since 2026-12; a row from before it is a ceiling cut when it has
        // a Fix it (`go`). A reply cut by an ERROR has neither: its note says why.
        const cut = !!(meta.cutoff && typeof meta.cutoff === 'object' && (meta.cutoff.limit || meta.cutoff.go));
        const blockedBy = meta.blocked && typeof meta.blocked === 'object' ? meta.blocked : null;
        if (meta.tokens_per_second) {
            const label = tok.estimated ? 'tok/s est' : 'tok/s';
            parts.push(`${meta.tokens_per_second} ${label}`);
        }
        if (meta.model) {
            // Basename only — fireworks models are full paths
            // (accounts/fireworks/models/x). Full string lives in the detail.
            parts.push(String(meta.model).split('/').pop());
        }

        // The token and cache numbers: shared/usage.js, one rule for the line
        // and the detail. "in" = the last call's whole input (new + cached +
        // written to cache); the cache % and "out" are the TURN's, every call.
        const used = usage(meta);
        parts.push(...used.line);

        if (parts.length > 0) {
            const metaDiv = createElem('div', { class: 'message-metadata' });
            const line = createElem('div', { class: 'message-metadata-line' });
            // no provider = not a generation (an import, a plugin row): the time alone, no made-up detail
            const gen = !!meta.provider;
            if (gen) line.appendChild(createElem('span', { class: 'mm-chev' }, '▸'));
            if (cut) line.appendChild(createElem('span', { class: 'mm-cutoff', title: 'Cut off at the reply length limit (Max Tokens)' }, '\u26A0 token limit · '));
            // Stop pressed part way (chat_streaming's cancel path): the words are hers, the counts an estimate
            if (meta.stopped) line.appendChild(createElem('span', { class: 'mm-cutoff mm-stopped', title: 'You stopped this reply part way' }, '\u23F9 stopped \u00B7 '));
            if (blockedBy) line.appendChild(createElem('span', { class: 'mm-cutoff mm-blocked', title: 'The provider stopped this reply' },
                `\u26D4 blocked${blockedBy.category ? ': ' + blockedBy.category : ''} · `));
            line.appendChild(document.createTextNode(parts.join(' · ')));
            metaDiv.appendChild(line);
            if (gen) {
                // Detail accordion — raw numbers, full identifiers. Thinking is
                // always a chars/4 approximation (providers fold it into
                // completion), hence the tilde.
                const rows = [];
                rows.push(`${meta.provider || '?'} · ${meta.model || '?'}`);
                if (meta.start_time && meta.end_time) {
                    rows.push(`${String(meta.start_time).slice(0, 10)} ${String(meta.start_time).slice(11, 19)} → ${String(meta.end_time).slice(11, 19)}`);
                }
                rows.push(...used.rows);
                const detail = createElem('div', { class: 'message-metadata-detail' });
                rows.forEach(r => detail.appendChild(createElem('div', {}, r)));
                metaDiv.appendChild(detail);

                line.addEventListener('click', () => metaDiv.classList.toggle('open'));
            }
            contentDiv.appendChild(metaDiv);
        }
    }
    
    return { clone, contentDiv, msg: msgEl };
};

// =============================================================================
// PUBLIC API - MESSAGE OPERATIONS
// =============================================================================

export const addUserMessage = (txt, images = null, files = null) => {
    const cnt = chat.querySelectorAll('.message').length;
    const msgData = { role: 'user', content: txt };

    // Add images for display if present
    if (images && images.length > 0) {
        msgData.images = images.map(img => ({
            data: img.data,
            media_type: img.media_type
        }));
    }

    // Add files for display if present
    if (files && files.length > 0) {
        msgData.files = files.map(f => ({
            filename: f.filename,
            text: f.text
        }));
    }

    const { clone } = createMessage(msgData, cnt, cnt + 1, false);
    chat.appendChild(clone);
    lockAnsweredAskCards(chat);     // the user spoke: any open question card is moot
    scrollToBottomIfSticky(true);
};

// What the user is IN carries across a rebuild (2026-11-12). The rows from
// the first key mismatch are rebuilt from the server - the end of every turn
// rebuilds its streamed bubble - and a rebuilt row is a fresh row: a playing
// take stopped dead, an ask card lost its picks and typed answer (and, rebuilt
// before the answer row existed, could be sent twice), an accordion being read
// snapped shut. Matched by identity: media by src, ask cards by id, open
// accordions by tool id / step. Not matched → the fresh one stands.
const collectLive = (rows) => {
    const q = (sel) => rows.flatMap(r => [...r.querySelectorAll(sel)]);
    return {
        media: q('audio, video').filter(m => m.getAttribute('src') && (!m.paused || m.currentTime > 0)),
        asks: q('.ask-card[data-ask-id]'),
        tools: new Set(q('details.accordion-tool[open][data-tool-id]').map(d => d.dataset.toolId)),
        thinks: new Set(q('details.accordion-think[open] > summary').map(s => s.textContent)),
    };
};

const graftLive = (live, rows) => {
    if (!rows.length) return;
    const q = (sel) => rows.flatMap(r => [...r.querySelectorAll(sel)]);
    for (const m of live.media) {
        const twin = q(m.tagName.toLowerCase()).find(n => n !== m && n.getAttribute('src') === m.getAttribute('src'));
        twin?.replaceWith(m);
    }
    for (const card of live.asks) {
        const twin = q(`.ask-card[data-ask-id="${CSS.escape(card.dataset.askId)}"]`).find(n => n !== card);
        twin?.replaceWith(card);
    }
    if (live.tools.size) q('details.accordion-tool[data-tool-id]').forEach(d => { if (live.tools.has(d.dataset.toolId)) d.open = true; });
    if (live.thinks.size) q('details.accordion-think > summary').forEach(s => { if (live.thinks.has(s.textContent)) s.parentElement.open = true; });
};

export const renderHistory = (hist) => {
    Images.clearPendingImages();
    // Background refreshes (turn end, edit save, trim, a remote message) used
    // to FORCE-snap here and re-arm sticky — the surviving "scroll of god"
    // path after sticky v2, and saving a message edit mid-transcript jumped
    // to the bottom. Now: sticky follows to the bottom, a reader who scrolled
    // up keeps their place. Chat load / switch / clear / import call
    // forceScrollToBottom() themselves — there the user asked for the bottom.
    const keepTop = sticky ? null : (chatbgOverlay?.scrollTop ?? null);
    if (!hist || !Array.isArray(hist)) hist = [];

    // RECONCILE, don't rebuild (broadsword H15): this ran on every turn and
    // removed + re-created DOM for EVERY row (markdown, highlight, toolbar,
    // metadata, listeners) — thousands of rows = seconds per reply and an
    // empty transcript at boot once the 20 s bound tripped. Now: keep the
    // longest prefix whose rows still match the server (historyKey), drop
    // from the first mismatch, append the rest. The streaming bubble and
    // the optimistic user row have no key → they are the first mismatch →
    // replaced by the server's rows. Edits/regens/deletes mismatch at their
    // row and rebuild from there. Every caller stays as it was.
    const existing = Array.from(chat.querySelectorAll('.message:not(.status):not(.error)'));
    let keep = 0;
    while (keep < existing.length && keep < hist.length) {
        const key = existing[keep].dataset.key;
        if (!key || key !== historyKey(hist[keep])) break;
        keep++;
    }
    // The in-flight OVERLAY (2026-10-08): a send still waiting in the chat's
    // inbox is a pulsing user bubble with a ticket and no key - the server has
    // no row for it yet (the row is written when its turn runs). "No key means
    // stale" deleted it, × and all, every time the turn ahead reached llm_done
    // (race scout, 2026-10-07). Those bubbles are lifted out here and put back
    // after the server's rows, where they belong: nothing persisted comes
    // after a turn that has not run.
    const inflight = existing.slice(keep).filter(el => el.classList.contains('queued') && el.dataset.ticket);
    const live = collectLive(existing.slice(keep));
    // INVARIANT: no layout reads between this removal and the re-append below.
    // A forced layout here would clamp scrollTop to 0 → the scroll listener
    // reads it as a user scroll-up → sticky reader stranded at the top (D1#11).
    for (let i = keep; i < existing.length; i++) existing[i].remove();

    const added = [];
    for (let i = keep; i < hist.length; i++) {
        const msg = hist[i];
        if (!msg || typeof msg !== 'object') continue;
        const key = historyKey(msg);
        // Strip avatar tags from history if setting is enabled
        if (window._avatarStripTags) {
            if (msg.content) msg.content = msg.content.replace(/<<avatar:\s*[a-zA-Z0-9_]+(?:\s+(?:once|loop|\d+(?:\.\d+)?s))?>>/g, '');
            if (msg.parts) msg.parts = msg.parts.map(p => p.type === 'content' && p.text
                ? { ...p, text: p.text.replace(/<<avatar:\s*[a-zA-Z0-9_]+(?:\s+(?:once|loop|\d+(?:\.\d+)?s))?>>/g, '') } : p);
        }
        const { clone } = createMessage(msg, i, hist.length, true);
        const el = clone.querySelector('.message');
        if (el) { el.dataset.key = key; added.push(el); }
        chat.appendChild(clone);
    }
    graftLive(live, added);
    for (const el of inflight) chat.appendChild(el);   // the queued sends, still in line
    // the status line ("X is generating...") is NOW: it follows the rows, never sits above them
    const status = document.getElementById('status-message');
    if (status) chat.appendChild(status);
    lockAnsweredAskCards(chat);     // only a card nothing was said after stays live

    updateToolbars();   // re-derives index / Continue / trash counts on the kept rows too

    // Restore the reader's place NOW — the removal above clamped scrollTop to
    // 0. (Restoring inside the image wait below could land up to 5 s later,
    // over a position the user had since moved away from.)
    if (keepTop !== null && chatbgOverlay) chatbgOverlay.scrollTop = keepTop;

    // Sticky readers follow the bottom once images have sized; non-forced, so
    // a reader who scrolled up is never touched here.
    const waitForImages = () => {
        if (!Images.hasPendingImages()) {
            scrollToBottomIfSticky();
        } else {
            setTimeout(() => {
                if (Images.hasPendingImages()) {
                    console.log(`Timeout: images still pending, scrolling anyway`);
                    Images.clearPendingImages();
                }
                scrollToBottomIfSticky();
            }, 5000);
        }
    };
    
    requestAnimationFrame(() => {
        requestAnimationFrame(() => {
            waitForImages();
        });
    });
};


// =============================================================================
// STATUS MESSAGES
// =============================================================================

export const showStatus = (persona = null) => {           // persona: a room seat's face, else the chat's
    if (!document.getElementById('status-message')) {
        const clone = statusTpl.content.cloneNode(true);
        const avatar = clone.querySelector('.msg-avatar');
        const face = persona || currentPersona;
        if (avatar && face) {
            setPersonaAvatar(avatar, face);
        }
        chat.appendChild(clone);
        scrollToBottomIfSticky();
    }
};

export const hideStatus = () => {
    const st = document.getElementById('status-message');
    if (st) st.remove();
};

export const updateStatus = (txt) => {
    const st = document.getElementById('status-message');
    if (st) {
        const span = st.querySelector('.status-text');
        if (span) span.textContent = txt;
    }
};

// =============================================================================
// STREAMING
// =============================================================================

// who (a chat room's seat turn): {speaker, name, persona} - the live bubble
// wears THAT face and name, not the chat's persona.
export const startStreaming = (who = null) => {
    const streamMsg = { role: 'assistant', content: '' };
    const persona = (who && who.persona) || currentPersona;
    if (persona) streamMsg.persona = persona;
    if (who && who.speaker && who.name) { streamMsg.speaker = who.speaker; streamMsg.name = who.name; }
    if (who && who.kind) streamMsg.kind = who.kind;
    const { clone, contentDiv, msg } = createMessage(streamMsg, null, null, false);
    msg.id = 'streaming-message';
    msg.dataset.streaming = 'true';
    return Streaming.startStreaming(chat, clone, scrollToBottomIfSticky);
};

// In-place Continue: adopt the reply's existing bubble as the streaming
// message — nothing leaves the page, the new words land in it. `seed` is
// the source text of its last paragraph (see ui-streaming startStreaming).
export const continueStreaming = (msgEl, seed = '') => {
    msgEl.id = 'streaming-message';
    msgEl.dataset.streaming = 'true';
    return Streaming.startStreaming(chat, msgEl, scrollToBottomIfSticky, { seed });
};

export const appendStream = (chunk) => {
    Streaming.appendStream(chunk, scrollToBottomIfSticky);
};

// Stream-id passthrough — send-handlers uses it to drop stale chunks after
// a Stop→immediate-Send. Bumped inside Streaming on every start/cancel.
export const getCurrentStreamId = () => Streaming.getCurrentStreamId();

export const startTool = (toolId, toolName, args) => {
    Streaming.startTool(toolId, toolName, args, scrollToBottomIfSticky);
};

// Map of tool name → scope keys the tool writes into. Multiple scopes possible
// (e.g. save_person affects both knowledge and people dropdowns). When a tool
// completes, every affected scope's sidebar dropdown gets its counts refreshed.
// The endpoint for each refresh comes from /api/init scope_declarations, so
// adding a new plugin scope is zero-touch on the refresh side — only this map
// needs to know which tools affect which scopes.
const TOOL_SCOPE_MAP = {
    'create_goal':    ['goal'],
    'update_goal':    ['goal'],
    'delete_goal':    ['goal'],
    'save_memory':    ['memory'],
    'delete_memory':  ['memory'],
    'delete_document': ['knowledge'],
    'save_knowledge': ['knowledge'],
    'save_person':    ['knowledge', 'people'],
};

const refreshScopeCounts = async (selectId, apiPath) => {
    try {
        const sel = document.querySelector(selectId);
        if (!sel) return;
        const current = sel.value;
        const resp = await fetch(apiPath);
        if (!resp.ok) return;
        const data = await resp.json();
        const scopes = data.scopes || [];
        sel.innerHTML = '<option value="none">None</option>' +
            scopes.map(s => `<option value="${s.name}">${s.name} (${s.count})</option>`).join('');
        sel.value = current;
    } catch (e) { /* silent */ }
};

// Dynamic refresh dispatcher — looks up scope endpoint from /api/init declarations
// cached by shared/init-data.js (populated on first loadSidebar).
const refreshScopesForTool = (toolName) => {
    const scopeKeys = TOOL_SCOPE_MAP[toolName];
    if (!scopeKeys) return;
    // Deferred import to avoid circular dependency at module load time
    import('./shared/init-data.js').then(({ getInitDataSync }) => {
        const declarations = getInitDataSync()?.scope_declarations || [];
        for (const key of scopeKeys) {
            const decl = declarations.find(d => d.key === key);
            if (decl) refreshScopeCounts(`#sb-${key}-scope`, decl.endpoint);
        }
    }).catch(() => { /* silent */ });
};

export const endTool = (toolId, toolName, result, isError) => {
    Streaming.endTool(toolId, toolName, result, isError, scrollToBottomIfSticky);
    if (!isError) refreshScopesForTool(toolName);
};

export const finishStreaming = async (ephemeral = false, keep = false) => {
    const streamingMsg = document.getElementById('streaming-message');

    Streaming.finishStreaming(updateToolbars);
    // THIS bubble stops being live, whatever the streamer's state: a leftover
    // #streaming-message holds every refresh (chat.js fetchAndRender), and when
    // two live bubbles overlapped (a door line during a seat, typing while a
    // voice reply finished) the streamer's own cleanup hit the other one and
    // the transcript stopped reconciling until reload (finisher scout, 2026-11-12).
    if (streamingMsg) {
        streamingMsg.removeAttribute('id');
        delete streamingMsg.dataset.streaming;
    }

    // keep: a refused turn (the server ran nothing and saved nothing). Its
    // words stay where they streamed; a swap put the previous reply there as
    // if it were this turn's. The keyless bubble goes at the next redraw.
    if (keep) {
        scrollToBottomIfSticky();
        return;
    }

    // Ephemeral: just remove the message, no swap with history
    if (ephemeral) {
        if (streamingMsg) {
            streamingMsg.remove();
        }
        scrollToBottomIfSticky();   // end of turn follows the reader, never yanks
        return;
    }
    
    // ONE finisher: the keyed reconcile every refresh runs (core/state.refresh
    // → renderHistory). The streamed bubble has no key, so the server's rows
    // replace it, whole turns included (a tool step + its error row), avatar
    // tags stripped and answered question cards locked, as for any refresh.
    // The bus's own turn-end refresh then finds every key matching and
    // changes nothing. The row is written before llm_done, so nothing to wait
    // for; a NEWER live bubble (a room's next seat) holds the refresh and it
    // replays at that turn's end (chat.js fetchAndRender). Until 2026-11-12 a
    // 500 ms sleep and a hand-swap of the last row lived here: the bus
    // refresh beat it every turn, and even when it won, its row had no key,
    // so the next refresh rebuilt it anyway.
    // Returned: THIS turn's words, read from its own bubble before the redraw,
    // for the whole-blob voice (callers used to read "the last assistant row
    // on the page" after it - silent behind a queued send, and another chat's
    // line when the view switched during the fetch).
    let said = '';
    if (streamingMsg) {
        said = Parsing.extractProseText(streamingMsg.querySelector('.message-content'));
        const { refresh } = await import('./core/state.js');
        await refresh(false);
    }

    scrollToBottomIfSticky();   // a reader who scrolled up mid-reply stays put

    // Update scene state (spice tooltip, etc.) after generation completes
    import('./features/scene.js').then(scene => scene.updateScene());
    return said;
};

export const cancelStreaming = () => {
    Streaming.cancelStreaming();
};

export const detachStreaming = () => {
    Streaming.detachStreaming();
};

export const hasVisibleContent = () => {
    return Streaming.hasVisibleContent();
};

// =============================================================================
// CHAT MANAGEMENT
// =============================================================================

export const renderChatDropdown = (chats, activeChat, _legacyStoryChats = [], privateChats = [], { adopt = true } = {}) => {
    // Combine all chats for the hidden select (needs all chats for switching)
    const allChats = [...chats, ...privateChats];

    // Mode-tagged chats (game/story sessions — plugin surfaces own them) stay
    // out of the VISIBLE picker entirely — no active-chat exception (Krem's
    // isolation ruling 2026-08-03: games/stories are totally separate from
    // Chats; chat-manage stays the one admin surface that lists everything).
    // The hidden select above keeps all chats — it's switching infrastructure.
    const _visible = c => {
        const m = c.mode ?? c.settings?.mode;
        return !m || m === 'chat';
    };
    chats = chats.filter(_visible);
    privateChats = privateChats.filter(_visible);

    // Update hidden select (state holder used throughout the app).
    // `adopt=false` means this render rides a chat-list response that is
    // stale truth (a switch started while it was in flight) — rebuild the
    // option list but keep the user's selection.
    const select = document.getElementById('chat-select');
    const prev = select?.value || '';
    if (select) {
        select.innerHTML = '';
        allChats.forEach(chat => {
            const opt = document.createElement('option');
            opt.value = chat.name;
            opt.textContent = chat.display_name;
            if (adopt ? chat.name === activeChat : chat.name === prev) opt.selected = true;
            select.appendChild(opt);
        });
        // INVARIANT (vaulted-chats Phase 0, 2026-08-13): the select always
        // contains its intended selection, under EITHER adopt mode. The
        // innerHTML wipe is itself a writer — with no selected option a
        // single-line select snaps to index 0, loadSidebar follows the new
        // value, and the sidebar paints (then debounce-SAVES onto) a chat the
        // transcript isn't on. The synthesizer used to cover only !adopt
        // (stale-response rollback); a chat legitimately missing from the
        // list (fresh create mid-flight, archived race, vault lock) hit the
        // index-0 snap with the sidebar following it.
        const intended = adopt ? activeChat : prev;
        if (intended && ![...select.options].some(o => o.value === intended)) {
            const known = allChats.find(c => c.name === intended);
            const opt = document.createElement('option');
            opt.value = intended;
            opt.textContent = known?.display_name || intended;
            opt.selected = true;
            select.appendChild(opt);
        }
    }

    // All display surfaces below (picker checks, cap survival, header/sidebar
    // names) key off the EFFECTIVE selection, never raw activeChat — under a
    // suppressed adoption they must agree with the select, not the stale list.
    const effectiveActive = (adopt || !prev) ? activeChat : prev;

    // Build picker items — regular chats, then private
    // Cap the visible picker at 10 — the list arrives updated_at DESC, so
    // the cap keeps the freshest. The active chat always survives the cut.
    // Everything else lives one click away in Chat Manager (the "See more"
    // item below). The hidden select above stays uncapped on purpose.
    const MAX_PICKER = 10;
    // Reserve up to 3 picker slots for the private section — with 10+
    // regular chats the old math sliced private to ZERO, leaving 🗝 chats
    // reachable only via active-rescue (dropdown hunt #4, 2026-08-13).
    const privReserve = Math.min(privateChats.length, 3);
    let regShow = chats.slice(0, MAX_PICKER - privReserve);
    let privShow = privateChats.slice(0, Math.max(0, MAX_PICKER - regShow.length));
    if (effectiveActive && ![...regShow, ...privShow].some(c => c.name === effectiveActive)) {
        const a = chats.find(c => c.name === effectiveActive);
        const p = a ? null : privateChats.find(c => c.name === effectiveActive);
        if (a) regShow = [...regShow.slice(0, MAX_PICKER - 1), a];
        else if (p) privShow = [...privShow, p].slice(-Math.max(1, MAX_PICKER - regShow.length));
    }
    const hiddenCount = (chats.length + privateChats.length) - (regShow.length + privShow.length);

    let itemsHtml = regShow.map(c => `
        <button class="chat-picker-item ${c.name === effectiveActive ? 'active' : ''}"
                data-chat="${escapeAttr(c.name)}">
            <span class="chat-picker-item-check">${c.name === effectiveActive ? '\u2713' : ''}</span>
            <span class="chat-picker-item-name">${escapeHtml(c.display_name)}</span>
        </button>
    `).join('');

    if (privShow.length > 0) {
        itemsHtml += '<div class="chat-picker-divider"></div>';
        // \ud83d\udddd = the vault glyph (matches vault-backed prompts in the sidebar);
        // \ud83d\udd12 is taken \u2014 it means privacy_required on prompts.
        itemsHtml += privShow.map(c => `
            <button class="chat-picker-item chat-picker-private ${c.name === effectiveActive ? 'active' : ''}"
                    data-chat="${escapeAttr(c.name)}">
                <span class="chat-picker-item-check">${c.name === effectiveActive ? '\u2713' : ''}</span>
                <span class="chat-picker-item-name">\u{1F5DD} ${escapeHtml(c.display_name)}</span>
            </button>
        `).join('');
    }

    if (hiddenCount > 0) {
        // No data-chat: the chat-switch path ignores it; chat.js routes it
        // to Chat Manager. Empty check span keeps the active-update loop safe.
        itemsHtml += `<div class="chat-picker-divider"></div>
            <button class="chat-picker-item chat-picker-more">
                <span class="chat-picker-item-check"></span>
                <span class="chat-picker-item-name">See more \u2014 ${hiddenCount} older chat${hiddenCount === 1 ? '' : 's'}\u2026</span>
            </button>`;
    }

    // Update sidebar chat picker dropdown
    const sbDropdown = document.getElementById('sb-chat-picker-dropdown');
    if (sbDropdown) sbDropdown.innerHTML = itemsHtml;

    // Update header names (check all chats)
    const active = allChats.find(c => c.name === effectiveActive);
    const displayName = active?.display_name || effectiveActive || 'Chat';

    const headerName = document.getElementById('chat-header-name');
    if (headerName) headerName.textContent = displayName;

    const sbName = document.getElementById('sb-chat-name');
    if (sbName) sbName.textContent = displayName;

    // Notify sidebar to reload — ONLY when the selection actually moved.
    // Every render used to fire this, dragging a full sidebar reload behind
    // any list refresh (archive, create, privacy toggle, reconnect resync).
    if (select && select.value !== prev) select.dispatchEvent(new Event('chat-list-ready'));
};

const escapeHtml = (str) => {
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
};

// Attribute-context escape: escapeHtml (textContent→innerHTML) does NOT
// escape quotes, so a name in data-attr position could break out of the
// attribute. All creation paths sanitize names today — belt-and-suspenders
// (dropdown hunt #9).
const escapeAttr = (str) => String(str)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');

// =============================================================================
// TEXT EXTRACTION
// =============================================================================

export const extractProseText = (el) => {
    return Parsing.extractProseText(el);
};

// =============================================================================
// EDIT MODE
// =============================================================================

// Edit wave (2026-09-10). `text` is the stored markdown source of the prose
// being edited (the caller pulls it from the history payload, thinking
// stripped). The bubble is NOT gutted: everything past the last tool
// accordion / gallery row — the prose of the turn's last row, the part the
// server overwrites — is hidden and the editor box goes in its place, so a
// tool turn keeps its tool half on screen. Exit = replaceMessage() from
// history; the old innerHTML save/restore dropped every gallery and
// accordion click handler. Esc cancels, Ctrl/Cmd+Enter saves.
export const enterEditMode = (msgEl, text, { onSave, onCancel }) => {
    const content = msgEl.querySelector('.message-content');
    const toolbar = msgEl.querySelector('.toolbar');
    const kids = Array.from(content.children);
    let cut = 0;
    for (let i = kids.length - 1; i >= 0; i--) {
        if (kids[i].matches('details.accordion-tool, .gallery-row')) { cut = i + 1; break; }
    }
    kids.slice(cut).forEach(k => { k.style.display = 'none'; });

    const box = createElem('div', { class: 'edit-box' });
    box.innerHTML = `
        <textarea id="edit-textarea" class="edit-textarea" rows="3"></textarea>
        <div class="edit-actions">
            <button id="save-edit" class="btn btn-primary" title="Ctrl+Enter">Save</button>
            <button id="cancel-edit" class="btn btn-secondary" title="Esc">Cancel</button>
        </div>
    `;
    content.appendChild(box);
    const ta = box.querySelector('textarea');
    ta.value = text;
    const fit = () => {
        ta.style.height = 'auto';
        ta.style.height = Math.min(ta.scrollHeight + 2, Math.round(window.innerHeight * 0.6)) + 'px';
    };
    ta.addEventListener('input', fit);
    ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); onCancel(); }
        else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); onSave(ta.value); }
    });
    box.querySelector('#save-edit').onclick = () => onSave(ta.value);
    box.querySelector('#cancel-edit').onclick = () => onCancel();
    if (toolbar) toolbar.style.display = 'none';
    msgEl.classList.add('editing');
    fit();
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
};

// Re-render ONE message from its history payload, in place — the swap the
// end-of-turn path uses. Never the whole transcript.
export const replaceMessage = (msgEl, msg, idx, total) => {
    const { clone, msg: fresh } = createMessage(msg, idx, total, true);
    msgEl.replaceWith(clone);
    updateToolbars();
    return fresh;
};

// =============================================================================
// TOAST NOTIFICATIONS
// =============================================================================

// Toasts live in shared/notify.js (the notification center, 2026-10-20).
// showToast is the legacy name: warning/error become rows, success/info flash.
export { showToast } from './shared/notify.js';