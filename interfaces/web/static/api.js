// api.js - Backend communication
import { fetchWithTimeout, toLogin } from './shared/fetch.js';
import { dispatch, on, Events } from './core/event-bus.js';
import { getBoundChat, getViewedChat } from './core/bound-chat.js';
import { wordsOf } from './shared/fetch.js';
import { remoteImages } from './shared/inline-md.js';

// 40 s, 2 min 5 s: how long she has been silent (the `waiting` stream event)
const waited = (s) => { s = Math.max(0, Math.round(Number(s) || 0)); return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`; };

export { fetchWithTimeout };

// F1 (2026-09-08): when a room has bound the rail to its session, every
// history read, turn, cancel and message edit names that chat. Unbound =
// the active pointer, byte-identical to before.
const _boundQS = (sep = '?') => {
    const b = getBoundChat();
    return b ? `${sep}chat=${encodeURIComponent(b)}` : '';
};
// Writes name the chat this tab shows, bound or not (core/bound-chat.js).
const _viewQS = (sep = '?') => {
    const v = getViewedChat();
    return v ? `${sep}chat=${encodeURIComponent(v)}` : '';
};

// The context bar (core/chat/budget.py meter): Context Limit is the full width,
// the fill is what her last turn really sent, and a notch marks where the
// model's own window ends when it holds less (a local server's loaded context).
const updateContextBar = (context) => {
    const bar = document.getElementById('context-bar');
    const notch = document.getElementById('context-notch');
    if (!bar || !context) return;

    if (!context.limit) {                 // no limit of ours and no window known
        bar.style.display = 'none';
        if (notch) notch.style.display = 'none';
        return;
    }

    const n = v => Number(v || 0).toLocaleString();
    const parts = [`${context.measured ? 'Sent last turn' : 'This chat'}: ${n(context.used)} of ${n(context.limit)} tokens (${context.percent}%)`];
    if (context.server) parts.push(`the model holds ${n(context.server)}`);
    if (context.out_of_view) parts.push(`${context.out_of_view} oldest turn${context.out_of_view === 1 ? '' : 's'} out of her view`);
    if (context.stubbed) parts.push(`${context.stubbed} old tool result${context.stubbed === 1 ? '' : 's'} shortened`);
    bar.style.display = 'block';
    bar.style.width = `${context.percent}%`;
    bar.title = parts.join(' · ');
    if (notch) {
        notch.style.display = context.notch ? 'block' : 'none';
        if (context.notch) {
            notch.style.left = `calc(${context.notch}% - 1px)`;
            notch.title = `The model holds ${n(context.server)} tokens: what's past here can't be sent`;
        }
    }
};

// Unified status endpoint - single call for all UI state
export const fetchStatus = async () => {
    const status = await fetchWithTimeout('/api/status', {}, 5000);
    // The bar shows the chat on screen: /api/status measures the ACTIVE chat,
    // so while the view is bound to another (a room) /api/history owns it.
    if (status?.context && !getBoundChat()) {
        updateContextBar(status.context);
    }
    return status;
};

let _lastHistoryChatName = null;
export const getLastHistoryChatName = () => _lastHistoryChatName;

export const fetchHistoryFull = async () => {
    const response = await fetchWithTimeout('/api/history' + _boundQS());
    // Update context bar if context info is present
    if (response && response.context) {
        updateContextBar(response.context);
    }
    // Remote pictures are drawn only in a chat the server says is NOT private
    // (shared/inline-md.js). ANY answer that is not a clear "not private" closes
    // them at once, before a caller draws. OPENING is the painter's alone, after
    // its own "is this the chat on screen" guard (chat.js fetchAndRender): six
    // callers share this fetch, and an ordinary chat's late answer landing after
    // a private chat was painted switched them back on.
    const isPrivate = response?.private !== false;
    if (isPrivate) remoteImages(false);
    _lastHistoryChatName = response?.chat_name || null;
    // chat_name rides the SAME response as the messages — painters must
    // compare against this, not the module-global above, which any
    // concurrent fetchHistory caller clobbers (hunt 2026-08-17 H12).
    return { messages: response?.messages || response || [],
             chat_name: response?.chat_name || null,
             private: isPrivate };
};

export const fetchHistory = async () => (await fetchHistoryFull()).messages;

export const fetchRawHistory = () => fetchWithTimeout('/api/history/raw' + _boundQS());
// timestamp: the row itself (two identical lines - a re-send after an error -
// are told apart by it); the text is the server's fallback.
export const removeFromUserMessage = (userMessage, timestamp) => fetchWithTimeout('/api/history/messages' + _viewQS(), {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_message: userMessage, timestamp: timestamp || null })
}, 10000);
export const removeFromAssistant = (timestamp) => fetchWithTimeout('/api/history/messages/remove-from-assistant' + _viewQS(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ timestamp })
}, 10000);
export const chatPromptPreview = (name) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/prompt-preview`, {}, 30000);
export const chatGhostLast = (name) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/ghost-last`, {}, 10000);
export const listCommands = () => fetchWithTimeout('/api/commands', {}, 10000);
export const runCommand = (line) => fetchWithTimeout('/api/commands/run' + _viewQS(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ line })
}, 30000);
export const removeToolCall = (toolCallId) => fetchWithTimeout(`/api/history/tool-call/${encodeURIComponent(toolCallId)}` + _viewQS(), {
    method: 'DELETE'
}, 10000);
// Legacy - kept for backwards compatibility, prefer fetchStatus
export const fetchSystemStatus = () => fetchWithTimeout('/api/system/status', {}, 5000);

// Chat management
export const cancelGeneration = () => fetchWithTimeout('/api/cancel' + _viewQS(), {   // only this chat's turn: an unscoped Stop flagged every stream in the app (hunt 21)
    method: 'POST',
    headers: { 'Content-Type': 'application/json' }
}, 5000);
// kind (F1, 2026-09-08): server-side filter — 'game' returns only game +
// story sessions; opts.slim trims each entry's settings to picker keys.
export const fetchChatList = (kind, opts = {}) => {
    const p = new URLSearchParams();
    if (kind) p.set('kind', kind);
    if (opts.slim) p.set('slim', '1');
    const q = p.toString();
    return fetchWithTimeout(q ? `/api/chats?${q}` : '/api/chats', {}, 10000);
};
// settings (F1): stamped at birth in the same write — a session never
// exists untagged for a beat (private_chat is refused there; vault flip).
export const createChat = (name, settings = null) => fetchWithTimeout('/api/chats', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings ? { name, settings } : { name })
}, 10000);
export const deleteChat = (name) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}`, { 
    method: 'DELETE' 
}, 10000);
// Chat-switch epoch: bumped when an activate STARTS. A chat-list response
// captured before the bump is stale truth — populateChatDropdown must not
// adopt its active_chat into #chat-select (the GLM-sidebar race, 2026-08-08).
// High-water counter, not a boolean: story entry fires two overlapping
// activates and the Game Room exit handback is un-awaited.
let _switchEpoch = 0;
let _pendingActivates = 0;
export const getSwitchEpoch = () => _switchEpoch;
export const hasPendingActivate = () => _pendingActivates > 0;
export const activateChat = async (name) => {
    _switchEpoch++;
    _pendingActivates++;
    try {
        return await fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/activate`, {
            method: 'POST'
        }, 10000);
    } finally {
        _pendingActivates--;
    }
};
// Where the person's VOICE lands while a surface other than Chat has them (a room,
// while open): the wake word, a satellite, the browser conversation. The Chat view's
// chat never moves for it - the one pointer used to play both parts (2026-10-13).
export const setLanding = (name, on = true) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/landing`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }),
}, 10000);
export const clearChat = () => fetchWithTimeout('/api/history/messages' + _viewQS(), {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ count: -1 })
}, 10000);
export const importChat = (messages) => fetchWithTimeout('/api/history/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messages })
}, 30000);

// Chat Manager (views/chat-manage.js)
export const fetchChatListStats = () => fetchWithTimeout('/api/chats?stats=1', {}, 15000);
export const searchChats = (q) => fetchWithTimeout(
    '/api/chats/search?q=' + encodeURIComponent(q), {}, 15000);
export const bulkDeleteChats = (names) => fetchWithTimeout('/api/chats/bulk-delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ names })
}, 30000);
export const bulkClearChats = (names) => fetchWithTimeout('/api/chats/bulk-clear', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ names })
}, 30000);
export const bulkExportChats = (names) => fetchWithTimeout('/api/chats/bulk-export', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ names })
}, 60000);
export const exportChatByName = (name) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/export`, {}, 30000);
export const renameChat = (name, newName) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/rename`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ new_name: newName })
}, 10000);
export const trimChat = (name, opts) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/trim`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts)
}, 60000);
export const repairChat = (name, opts) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/repair`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts)
}, 60000);
export const compressChat = (name, opts) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/compress`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(opts)
}, 15000);
export const compressStatus = () => fetchWithTimeout('/api/chats/compress/status', {}, 10000);
export const getCompressInstructions = () => fetchWithTimeout('/api/chats/compress/instructions', {}, 10000);
export const saveCompressInstructions = (instructions) => fetchWithTimeout('/api/chats/compress/instructions', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ instructions })
}, 10000);
export const setChatArchived = (name, archived) => fetchWithTimeout(`/api/chats/${encodeURIComponent(name)}/archive`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ archived })
}, 10000);

// open_stage calls whose stage this tab already opened (tool_call ids, bounded)
const _stageOpened = new Set();

// Shared SSE event processor
const processSSEData = (data, handlers) => {
    const { onChunk, onToolStart, onToolEnd, onReload, onDone, onLlmDone, onLegacyChunk, onStreamStarted, onIterationStart } = handlers;

    // Inbox (2026-10-06): a typed turn sent while she was mid-message waits in
    // the chat's inbox. The server says so first, then streams the turn when
    // it is its turn; or says the item was dropped (× on the bubble).
    if (data.type === 'ticket') {
        // the turn's identity: a tab that loses this socket reattaches BY TICKET
        if (handlers.onTicket) handlers.onTicket(data.ticket, data.chat);
        return {};
    }
    if (data.type === 'queued') {
        // the server says this and CLOSES (2026-10-08): no socket is held
        // while a turn waits - the tab follows its ticket through the bus
        if (handlers.onQueued) handlers.onQueued(data.ticket, data.position, data.chat);
        return { shouldReturn: true };
    }
    if (data.type === 'attached') {
        // first line of a reattach: whether THIS viewer hears her (owner follow)
        if (handlers.onAttached) handlers.onAttached(data);
        return {};
    }
    if (data.type === 'queued_dropped') {
        if (handlers.onQueuedDropped) handlers.onQueuedDropped(data.reason || 'dropped', !!data.kept);
        return { shouldReturn: true };
    }
    if (data.type === 'merged') {
        // folded into the typed turn ahead of it: THAT response streams the reply
        if (handlers.onMerged) handlers.onMerged();
        return { shouldReturn: true };
    }
    
    if (data.type === 'stream_started') {
        if (onStreamStarted) onStreamStarted();
        return { gotContent: true };
    }
    
    if (data.type === 'iteration_start') {
        if (onIterationStart) onIterationStart(data.iteration);
        return { gotContent: true };
    }

    if (data.type === 'waiting') {
        // The model took the request and has not said its first word (a slow machine reading a long
        // prompt, a model still loading). Said with its count, every few seconds, instead of a bare
        // "Processing" that looked hung. Stop works throughout. Not content: nothing else moves.
        const line = document.querySelector('#status-message .status-text');
        if (line) line.textContent = `Waiting for the first word \u00B7 ${waited(data.seconds)}`;
        return {};
    }
    
    if (data.type === 'content') {
        if (onChunk) onChunk(data.text || '');
        return { gotContent: true };
    }
    
    if (data.type === 'tool_pending') {
        if (onToolStart) {
            onToolStart(`pending-${data.index || 0}`, data.name, null);
        }
        return { gotContent: true };
    }

    if (data.type === 'tool_start') {
        if (onToolStart) {
            onToolStart(data.id, data.name, data.args);
        } else {
            console.warn('[SSE] tool_start received but no handler!');
        }
        return { gotContent: true };
    }
    
    if (data.type === 'tool_end') {
        // open_stage: only the tab running this stream hears it (shared/stage-marker.js),
        // once per call - a reattach replays its tool_end, and re-opened a stage
        // the user had already closed
        if (Array.isArray(data.stage) && data.stage.length && !_stageOpened.has(data.id)) {
            if (_stageOpened.size > 200) _stageOpened.clear();
            _stageOpened.add(data.id);
            document.dispatchEvent(new CustomEvent('sapphire:stage_open', { detail: data.stage }));
        }
        if (onToolEnd) {
            onToolEnd(data.id, data.name, data.result, data.error);
        } else {
            console.warn('[SSE] tool_end received but no handler!');
        }
        return {};
    }
    
    if (data.type === 'reload') {
        if (onReload) onReload();
        return { shouldReturn: true };
    }

    if (data.type === 'private_gate') {
        // The server's private gate refused this turn (vault open, public
        // chat): the sender restores the draft and opens the picker.
        if (handlers.onPrivateGate) handlers.onPrivateGate();
        return {};
    }

    if (data.type === 'notice') {
        // Transient UX signal from backend (dangling toolset, empty-content
        // fallback, etc). Dispatched via event-bus so any view can subscribe
        // and call ui.showToast — keeps api.js decoupled from ui.js.
        dispatch('chat_notice', { message: data.message || '', severity: data.severity || 'warning' });
        return {};
    }

    // Streaming TTS events (v2.7.0). Dispatched via event-bus so audio.js
    // can subscribe without an import cycle (audio.js already imports api.js).
    // Inert when streaming TTS is disabled on the brain — these events
    // simply don't fire. Pass the full payload so audio.js can read
    // `stream_id` for per-stream isolation (2026-05-18 herring #5).
    // `mute`: a reattached viewer (attachTurn) never plays audio — it gets
    // none from the server anyway, but a stale tail must not touch the queue.
    if (data.type === 'tts_stream_start' || data.type === 'tts_chunk' || data.type === 'tts_stream_end') {
        if (!handlers.mute) dispatch(data.type === 'tts_chunk' ? 'tts_stream_chunk' : data.type, data);
        return {};
    }

    // Legacy chunk format
    if (data.chunk) {
        if (data.chunk.includes('<<RELOAD_PAGE>>')) {
            if (onReload) onReload();
            return { shouldReturn: true };
        }
        if (onLegacyChunk) onLegacyChunk(data.chunk);
        return { gotContent: true };
    }
    
    // LLM half of the turn is over (history row + metrics written server-
    // side). The body stays open for the streaming-TTS tail — see _readTurn.
    if (data.type === 'llm_done') {
        if (onLlmDone) onLlmDone(data);
        return { llmDone: true };
    }

    if (data.done) {
        console.log('[SSE] Done received');
        if (onDone) onDone(data.ephemeral || false, data);
        return { shouldReturn: true, isDone: true };
    }
    
    return {};
};

// ---------------------------------------------------------------------------
// A read that died under us — a network TypeError, or a body that ended
// before the turn did — is a LOST FEED, not a cancel: the server keeps the
// turn (server-owned turns, 2026-09-15) and the caller reattaches. Handler
// bugs (any other TypeError) stay ordinary errors.
const _feedLost = (msg) => { const e = new Error(msg); e.feedLost = true; return e; };
const _isNetworkDeath = (e) => e instanceof TypeError && /network|fetch|load failed|connection/i.test(e.message || '');

// /api/chat/stream reader — ONE loop for send / regen / continue.
//
// The awaited promise settles at `llm_done`: the LLM half of the turn is
// over and the server has already written the history row (metrics
// included). Everything after that on the wire is the streaming-TTS tail —
// tts_chunk events arriving as synth finishes, which on a slow CPU can be
// the whole reply's worth of seconds. The tail drains DETACHED: the caller
// gets Send + metrics back at the last word; audio keeps arriving through
// the same event-bus dispatches audio.js already listens to. Belts: a
// `done` with no llm_done before it settles the turn too (tts_streamed
// unknown → whole-blob lane, the old behavior); a body that closes or
// faults mid-tail finalizes the audio queue so the mic ⏹ can't stick.
// 2026-09-08, record tmp/llm-done-split-plan.md.
// ---------------------------------------------------------------------------
// A wire that goes silent for STALL_MS is DEAD, whatever the socket says: iOS
// keeps a half-dead fetch pending without ever erroring (phone lock), so the
// server heartbeats every live wire (`: keepalive`, 15 s) and the reader
// cancels itself when nothing - not even a heartbeat - arrives. The cancel
// surfaces as a lost feed, and the owner follows its ticket (2026-10-08).
const STALL_MS = 45000;

const _readTurn = async (reader, handlers, onTurnDone, onError) => {
    const decoder = new TextDecoder();
    let buffer = '', gotContent = false, turnDone = false, tailId = null;
    let stall = null;
    const armStall = () => {
        clearTimeout(stall);
        stall = setTimeout(() => { try { reader.cancel(); } catch {} }, STALL_MS);
    };
    const finishTurn = (data = {}) => {
        if (turnDone) return;
        turnDone = true;
        onTurnDone(data.ephemeral || false, { ttsStreamed: !!data.tts_streamed, refused: !!data.refused });
    };
    // The belts name THIS turn's pump: an id-less end flagged a NEWER
    // stream's queue as ended (mic flicker, false "couldn't play" toast) when
    // a stale tail closed after the next turn began (E1#6).
    const endTail = () => dispatch('tts_stream_end', tailId ? { stream_id: tailId } : {});
    handlers.onLlmDone = finishTurn;
    handlers.onDone = (_ephemeral, data) => finishTurn(data);
    try {
        while (true) {
            armStall();
            const { done, value } = await reader.read();
            if (done) {
                if (turnDone) { endTail(); return; }   // tail closed without `done`
                // A body that ends before llm_done/done is a LOST FEED, never a
                // finished turn: the old success path swapped the bubble with
                // the last history row — the user's own message (H6, 2026-09-15).
                return onError(_feedLost(gotContent ? 'Connection dropped mid-reply' : 'Connection dropped'));
            }

            buffer += decoder.decode(value, { stream: true });
            // split(/\r?\n/) handles both LF (uvicorn default) and CRLF
            // (some Win-side proxies normalize). Herring-table #17.
            const lines = buffer.split(/\r?\n/);
            buffer = lines.pop();

            for (const line of lines) {
                if (!line.startsWith('data: ')) continue;
                let data;
                try { data = JSON.parse(line.slice(6)); }
                catch (parseErr) { console.error('[SSE] Parse error:', parseErr, 'Line:', line); continue; }
                if (typeof data.seq === 'number') handlers.lastSeq = data.seq;   // reattach cursor
                if (data.type === 'resync') {
                    // The turn's ring no longer reaches back to our seq: the
                    // caller repaints from history, then we keep streaming.
                    if (handlers.onResync) await handlers.onResync();
                    continue;
                }
                // Two error shapes on the wire: {"error": msg} (route
                // except-handlers, no type field) and {"type":"error",
                // "text":...} (in-stream refusals like the private-
                // prompt gate). Both must reach onError or the refusal
                // is silently swallowed and the caller takes the
                // success path. The !data.type guard keeps tool_end
                // (which carries an error:bool flag) off this path.
                if (data.type === 'error' || (data.error && !data.type)) {
                    const msg = data.error || data.text || 'Stream error';
                    if (turnDone) {
                        // Tail fault: the turn is complete, only audio was lost.
                        dispatch('chat_notice', { message: `TTS tail failed: ${msg}`, severity: 'warning' });
                        endTail();
                        return;
                    }
                    return onError(new Error(msg));
                }
                if (data.type === 'tts_stream_start') tailId = data.stream_id || tailId;
                // A cancel that wasn't THIS tab's Stop (second-tab Stop, mic ⏹ in
                // conversation mode, a barge-in): the route ends the body with a
                // bare {cancelled} and no `done`. Before the turn settled that's
                // a cancelled turn — the same path as our own Stop, NOT the
                // success lane whose whole-blob fallback re-spoke the cut reply
                // from the top (E1#1, 2026-09-08). After llm_done: audio-only cut.
                if (data.cancelled && !data.type) {
                    if (turnDone) { endTail(); return; }
                    turnDone = true;
                    endTail();
                    return onError(new Error('Cancelled'));
                }
                const result = processSSEData(data, handlers);
                if (result.gotContent) gotContent = true;
                if (result.shouldReturn) return;
            }
        }
    } catch (e) {
        if (turnDone) { endTail(); return; }   // dropped mid-tail: audio only
        onError(e.name === 'AbortError' ? new Error('Cancelled')
                : _isNetworkDeath(e) ? _feedLost(e.message) : e);
    } finally {
        clearTimeout(stall);
        try { await reader.cancel(); } catch {}
    }
};

const _streamTurn = async (body, { onChunk, onComplete, onError, signal = null,
                                   onToolStart = null, onToolEnd = null,
                                   onStreamStarted = null, onIterationStart = null,
                                   onQueued = null, onQueuedDropped = null, onMerged = null, onTicket = null,
                                   onPrivateGate = null }) => {
    onChunk = _wrapChunkWithAvatarScan(onChunk);
    let res;
    // A half-dead socket can swallow the request and never answer: no
    // headers, no ticket, "Connecting..." forever, and a re-send made a
    // duplicate turn (hunt 21). After HEADERS_MS the send gives up - marked
    // `uncertain`: she may have taken it, so the caller checks the chat
    // instead of putting the words back.
    const HEADERS_MS = 45000;
    const giveUp = new AbortController();
    const headerTimer = setTimeout(() => giveUp.abort(), HEADERS_MS);
    if (signal) signal.addEventListener('abort', () => giveUp.abort(), { once: true });
    try {
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        res = await fetch('/api/chat/stream', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
            body: JSON.stringify(body),
            signal: giveUp.signal
        });
    } catch (e) {
        if (signal?.aborted) return onError(new Error('Cancelled'));
        if (e.name === 'AbortError') {
            const lost = new Error("No answer from Sapphire yet. Check the chat before sending again.");
            lost.uncertain = true;
            return onError(lost);
        }
        return onError(e);
    } finally {
        clearTimeout(headerTimer);
    }
    if (!res.ok) {
        if (res.status === 401) {
            toLogin();
            return;
        }
        const err = await res.json().catch(() => ({}));
        const refused = new Error(wordsOf(err, res.status));
        refused.code = err?.code || null;
        return onError(refused, res.status);
    }
    const handlers = {
        onChunk,
        onToolStart,
        onToolEnd,
        onStreamStarted,
        onIterationStart,
        onQueued,
        onQueuedDropped,
        onMerged,
        onTicket,
        onPrivateGate,
        onReload: () => setTimeout(() => window.location.reload(), 500),
        onLegacyChunk: onChunk
    };
    // Settle at llm_done (or error / no-content / reload); the read loop
    // itself runs on to the end of the body for the audio tail.
    await new Promise((settle) => {
        _readTurn(res.body.getReader(), handlers,
                  (ephemeral, meta) => { onComplete(ephemeral, meta); settle(); },
                  (e, code) => { onError(e, code, handlers.lastSeq); settle(); })
            .finally(settle);
    });
};

// In-place Continue: `continue_from` names the assistant turn; the engine
// resumes the chat's last reply from its own row (no user row is sent or
// saved, the row is edited on success and untouched on Stop).
export const streamChatContinue = (timestamp, onChunk, onComplete, onError, signal = null, onToolStart = null, onToolEnd = null, onStreamStarted = null, onIterationStart = null) =>
    _streamTurn({ text: '', continue_from: timestamp, ...(getViewedChat() ? { chat: getViewedChat() } : {}) },
                { onChunk, onComplete, onError, signal, onToolStart, onToolEnd, onStreamStarted, onIterationStart });

// Reattach to the live turn this tab lost its feed on (server-owned turns,
// 2026-09-15). `since` = the last seq the tab saw; the server replays exact-
// once after it and follows live. Resolves {live:true} once the turn ended
// through the handlers, {live:false} when no turn is live on the chat (it
// finished while we were away — refresh history), {live:null, error} when the
// server was unreachable (retry). Text only: audio is never replayed, so the
// completion reports ttsStreamed=false and the caller speaks the reply once.
// `ticket`: this tab's own turn (from the stream's first line). With it the
// server answers for THAT turn - still queued (202 → `queued`, no socket is
// held; the tab follows the bus), live (attach `since`), finished (204),
// unknown (404 → `unknown`). By chat alone it attached to whatever ran on the
// chat - another turn's as often as not once the inbox ran turns back to back
// (race scout, 2026-10-07). `audio`: the owner following its own turn asks to
// hear her; the server grants it only while nothing has been spoken yet and
// says so on the `attached` line - otherwise the completion reports
// ttsStreamed=false and the caller speaks the finished reply once.
export const attachTurn = async (chat, since, handlers, ticket = null, { audio = false, signal = null } = {}) => {
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    let res;
    try {
        res = await fetch('/api/chat/attach', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
            body: JSON.stringify({ chat: chat || null, since: typeof since === 'number' ? since : null,
                                   ticket: ticket || null, audio: !!audio }),
            signal
        });
    } catch (e) {
        if (e.name === 'AbortError') return { live: null, cancelled: true };   // the owner's own Stop
        return { live: null, error: e };
    }
    if (res.status === 204) return { live: false };
    if (res.status === 202) {
        const q = await res.json().catch(() => ({}));
        return { live: null, queued: true, position: q.position || 1 };
    }
    if (res.status === 404 && ticket) return { live: null, unknown: true };
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        return { live: null, error: new Error(wordsOf(err, res.status)) };
    }
    let hears = false;
    const h = {
        ...handlers,
        mute: true,
        onAttached: (d) => { hears = !!d.audio; h.mute = !hears; handlers.onAttached?.(d); },
        onChunk: _wrapChunkWithAvatarScan(handlers.onChunk),
        onReload: () => setTimeout(() => window.location.reload(), 500),
    };
    h.onLegacyChunk = h.onChunk;
    await new Promise((settle) => {
        _readTurn(res.body.getReader(), h,
                  (ephemeral, meta) => { handlers.onComplete(ephemeral, { ...(meta || {}), ttsStreamed: hears && !!(meta || {}).ttsStreamed }); settle(); },
                  (e, code) => { handlers.onError(e, code, h.lastSeq); settle(); })
            .finally(settle);
    });
    return { live: true, lastSeq: h.lastSeq };
};

// Avatar tag scanner — wraps onChunk to detect <<avatar: trackname>> in streamed responses
// Reads strip_tags setting from avatar plugin state (cached on page load)
window._avatarStripTags = false;
window._avatarUserTags = false;  // gated by the "User tags trigger animations" setting
fetch('/api/plugin/avatar/config').then(r => {
    if (!r.ok) { console.warn('[Avatar] Config fetch failed:', r.status); return {}; }
    return r.json();
}).then(cfg => {
    window._avatarStripTags = cfg?.strip_tags ?? false;
    window._avatarUserTags = cfg?.user_tags ?? false;
}).catch(e => { console.warn('[Avatar] Config fetch error:', e); });

// User-typed avatar tags can also fire animations, when enabled in settings.
// Scans USER_SENT payloads with the same regex as the AI chunk scanner.
on(Events.USER_SENT, (data) => {
    if (!window._avatarUserTags) return;
    const text = data?.text || '';
    if (!text) return;
    const userTagRe = /<<avatar:\s*([a-zA-Z0-9_]+)(?:\s+(once|loop|\d+(?:\.\d+)?s))?>>/g;
    for (const match of text.matchAll(userTagRe)) {
        const track = match[1];
        const mode = (match[2] === 'loop') ? 'loop' : 'once';
        dispatch('avatar_animate', { track, mode });
    }
});

function _wrapChunkWithAvatarScan(onChunk) {
    let scanBuf = '';
    let holdBuf = '';  // text held back while a potential tag is forming
    // Permissive regex: matches `<<avatar: track>>`, `<<avatar: track loop>>`,
    // `<<avatar: track once>>`, and (for backward compat with old chat history)
    // `<<avatar: track 2.5s>>`. The dispatcher treats any captured token that
    // isn't 'loop' as the default 'once' mode, so old syntax keeps its
    // historical behavior and old messages still strip cleanly.
    const tagRe = /<<avatar:\s*([a-zA-Z0-9_]+)(?:\s+(once|loop|\d+(?:\.\d+)?s))?>>/g;
    return (chunk) => {
        // Scan for complete tags
        scanBuf += chunk;
        for (const match of scanBuf.matchAll(tagRe)) {
            const track = match[1];
            const mode = (match[2] === 'loop') ? 'loop' : 'once';
            // source 'text': a renderer lets her voice carry it when one speaks this turn
            dispatch('avatar_animate', { track, mode, source: 'text' });
        }
        // Carry over any partial tag for the next chunk. Two cases:
        //   (a) Unclosed `<<...` — keep from the last `<<` onwards.
        //   (b) Trailing single `<` — LLM tokenizers commonly emit `<<` as
        //       two separate `<` tokens, so a trailing single `<` could be
        //       the first half of a forming `<<`. Without this branch the
        //       leading `<` was discarded and the next chunk's `<avatar:`
        //       would never reach the regex as `<<avatar:`. 2026-05-27.
        const lastDouble = scanBuf.lastIndexOf('<<');
        if (lastDouble >= 0 && scanBuf.indexOf('>>', lastDouble) < 0) {
            scanBuf = scanBuf.slice(lastDouble);
        } else if (scanBuf.endsWith('<')) {
            scanBuf = '<';
        } else {
            scanBuf = '';
        }

        if (window._avatarStripTags) {
            // Buffer text to avoid showing partial tags
            holdBuf += chunk;
            // Strip complete tags
            holdBuf = holdBuf.replace(tagRe, '');
            // Hold any partial forming tag — both `<<...` and trailing `<`
            // (split-bracket case, same as scanBuf above).
            const partialIdx = holdBuf.lastIndexOf('<<');
            let holdFrom = -1;
            if (partialIdx >= 0 && holdBuf.indexOf('>>', partialIdx) < 0) {
                holdFrom = partialIdx;
            } else if (holdBuf.endsWith('<')) {
                holdFrom = holdBuf.length - 1;
            }
            if (holdFrom >= 0) {
                const safe = holdBuf.slice(0, holdFrom);
                holdBuf = holdBuf.slice(holdFrom);
                if (safe) { onChunk(safe); dispatch('chat_chunk', { text: safe }); }
            } else {
                if (holdBuf) { onChunk(holdBuf); dispatch('chat_chunk', { text: holdBuf }); }
                holdBuf = '';
            }
        } else {
            onChunk(chunk);
            dispatch('chat_chunk', { text: chunk });
        }
    };
}

export const streamChat = (text, onChunk, onComplete, onError, signal = null, prefill = null, onToolStart = null, onToolEnd = null, onStreamStarted = null, onIterationStart = null, images = null, files = null, queueHooks = null) => {
    const body = { text };
    if (prefill) body.prefill = prefill;
    if (images && images.length > 0) body.images = images;
    if (files && files.length > 0) body.files = files;
    const viewed = getViewedChat();
    if (viewed) body.chat = viewed;   // the chat on screen, never wherever the pointer moved (hunt 21)
    // where the words were written: the server refuses a private chat's draft
    // sent into a public one (routes/chat.py)
    if (queueHooks?.draftChat) body.draft_chat = queueHooks.draftChat;
    return _streamTurn(body, { onChunk, onComplete, onError, signal, onToolStart, onToolEnd, onStreamStarted, onIterationStart,
                               onQueued: queueHooks?.onQueued || null, onQueuedDropped: queueHooks?.onQueuedDropped || null,
                               onMerged: queueHooks?.onMerged || null, onTicket: queueHooks?.onTicket || null,
                               onPrivateGate: queueHooks?.onPrivateGate || null });
};

// Take a waiting typed turn out of the chat's inbox (the × on a queued bubble).
// `chat`: the queue the item sits in (the server named it on `queued`) - the
// active chat may have moved since, and the item did not move with it.
export const dropQueued = (ticket, chat = null) => fetchWithTimeout('/api/chat/queue/drop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ticket, chat: chat || getBoundChat() || undefined })
}, 5000);

export const fetchAudio = async (text, signal = null, opts = null) => {
    try {
        // opts: {voice, pitch, speed} — task-TTS carries the task's values in
        // the event payload because global voice is restored before we fetch.
        const body = { text, output_mode: 'file' };
        // whose reply this is: the server's privacy gate judges THAT chat (a
        // private room on screen, the pointer on a public chat), not the pointer
        const said = opts?.chat || getViewedChat();
        if (said) body.chat = said;
        if (opts?.voice) body.voice = opts.voice;
        if (opts?.pitch != null) body.pitch = opts.pitch;
        if (opts?.speed != null) body.speed = opts.speed;
        return await fetchWithTimeout('/api/tts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal
        }, 120000);
    } catch (e) {
        if (e.message.startsWith('Sapphire took too long') && text.length > 500) {
            throw new Error(`Sapphire's voice took too long on a long reply (${text.length} characters). Try Replay, or a shorter reply.`);
        }
        throw e;
    }
};

export const postAudio = async (blob, chat = null) => {
    const form = new FormData();
    form.append('audio', blob, 'recording.wav');
    // the chat these words are for: the one the person STARTED speaking in
    // (audio.js reads it at the press), else the one on screen. The server
    // will not send a private chat's audio to a transcriber off this machine.
    const viewed = chat || getViewedChat();
    if (viewed) form.append('chat', viewed);
    // the server's words stand (core/routes/tts.py transcribe says each case)
    return await fetchWithTimeout('/api/transcribe', { method: 'POST', body: form }, 120000);
};

export const editMessage = (role, timestamp, newContent) => 
  fetchWithTimeout('/api/history/messages/edit' + _viewQS(), {
    method: 'POST', 
    headers: { 'Content-Type': 'application/json' }, 
    body: JSON.stringify({ role, timestamp, new_content: newContent }) 
  }, 10000);

export const getChatSettings = (chatName) => 
  fetchWithTimeout(`/api/chats/${encodeURIComponent(chatName)}/settings`, {}, 10000);

export const updateChatSettings = (chatName, settings) => {
  // A chat being made private: remote pictures go off NOW, not at the next repaint of its history.
  // Until then a reply streaming into it drew `![](https://...)` as a live image, and the address
  // can carry the chat's words. (The next history paint sets this again for whatever chat is shown.)
  if (settings && settings.private_chat === true) remoteImages(false);
  return fetchWithTimeout(`/api/chats/${encodeURIComponent(chatName)}/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ settings })
  }, 10000);
};

export const toggleSpice = async (chatName, enabled) => {
  return updateChatSettings(chatName, { spice_enabled: enabled });
};

// Local TTS control (server-side speaker playback)
export const getTtsStatus = () => fetchWithTimeout('/api/tts/status', {}, 2000);
// streamId: the streaming-TTS pump the browser is hearing — the server mutes
// exactly that one (never the next turn still thinking). 2026-09-08.
// chatWide: the person meant this chat's voice (mic button, Stop) - see the route.
// speakers=false: housekeeping (a chat switch, the page closing) - this tab's own
// audio stops, the computer's speakers keep playing what she is saying.
export const stopLocalTts = (streamId = null, chatWide = false, speakers = true) => fetchWithTimeout('/api/tts/stop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...(streamId ? { stream_id: streamId } : {}), ...(chatWide ? { chat_wide: true } : {}),
                           ...(speakers ? {} : { speakers: false }) })
}, 2000);

// Image upload
export const uploadImage = async (file) => {
    const formData = new FormData();
    formData.append('image', file);
    
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    let res;
    try {
        res = await fetch('/api/upload/image', {
            method: 'POST',
            headers: { 'X-CSRF-Token': csrf },
            body: formData,
            signal: AbortSignal.timeout(90000),     // a dead link: say so, never hold Send forever (hunt 21)
        });
    } catch (e) {
        throw new Error(e.name === 'TimeoutError' ? 'The picture took too long to upload. Try again.' : e.message);
    }
    
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(wordsOf(err, res.status));
    }
    
    return res.json();
};