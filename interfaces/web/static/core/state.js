// core/state.js - Application state, DOM refs, initialization
import * as chat from '../chat.js';
import * as audio from '../audio.js';

// DOM Elements - initialized via initElements()
let elements = null;

export function initElements() {
    elements = {
        form: document.getElementById('chat-form'),
        input: document.getElementById('prompt-input'),
        sendBtn: document.getElementById('send-btn'),
        stopBtn: document.getElementById('stop-btn'),
        micBtn: document.getElementById('mic-btn'),
        container: document.getElementById('chat-container'),
        chatSelect: document.getElementById('chat-select'),
        clearChatBtn: document.getElementById('clear-chat-btn'),
        importChatBtn: document.getElementById('import-chat-btn'),
        exportChatBtn: document.getElementById('export-chat-btn'),
        importFileInput: document.getElementById('import-file-input'),
        muteBtn: document.getElementById('mute-btn'),
        volumeSlider: document.getElementById('volume-slider'),
        chatMenu: document.getElementById('chat-menu')
    };
}

export function getElements() {
    return elements;
}

// Application state
let histLen = 0;
let isProc = false;
let currentAbortController = null;
let isCancelling = false;
let ttsEnabled = true;
let sttEnabled = true;
let sttReady = true;
let promptPrivacyRequired = false;
// Vault open + public, non-mode chat: a send opens the private picker
// (shared/private-picker.js). Painted by scene.js off /api/status.
let privateGate = false;
let convMode = { enabled: false, source: null };   // written by features/convo.js only

// State getters/setters
export const getHistLen = () => histLen;
export const setHistLen = (val) => { histLen = val; };
export const getIsProc = () => isProc;
export const getTtsEnabled = () => ttsEnabled;
export const setTtsEnabled = (val) => { ttsEnabled = val; };
export const getSttEnabled = () => sttEnabled;
export const setSttEnabled = (val) => { sttEnabled = val; };
export const getSttReady = () => sttReady;
export const setSttReady = (val) => { sttReady = val; };
export const getAbortController = () => currentAbortController;
export const setAbortController = (ctrl) => { currentAbortController = ctrl; };
export const getIsCancelling = () => isCancelling;
export const setIsCancelling = (val) => { isCancelling = val; };
// A tab that lost the feed of its own turn stops being its owner: the
// controller goes, isProc stays — main.js's typing mirror holds the button and
// Stop routes through /api/cancel by chat (regen/continue lanes, 2026-09-15;
// a typed send follows its own ticket instead - send-handlers.js, 2026-10-08).
export const releaseOwnership = () => { currentAbortController = null; isCancelling = false; };
export const getPromptPrivacyRequired = () => promptPrivacyRequired;
export const setPromptPrivacyRequired = (val) => { promptPrivacyRequired = val; };
// The composer's draft remembers the chat it was started in. A draft typed
// in a private chat stayed in the box after the vault locked, and Enter sent
// it to the public chat the tab had been moved to (isolation hunt C6).
let draftChat = null;
export const getDraftChat = () => draftChat;
export const setDraftChat = (chat) => { draftChat = chat || null; };
export const noteDraft = (hasDraft, chat) => {
    if (!hasDraft) draftChat = null;
    else if (!draftChat) draftChat = chat || null;
};
export const getPrivateGate = () => privateGate;
export const setPrivateGate = (val) => { privateGate = !!val; };
export const getConvo = () => convMode;
export const setConvo = (v) => { convMode = { enabled: !!v?.enabled, source: v?.source || null }; };

// The only writer of #send-btn's label. 'send' carries both a word and a
// glyph; CSS picks one per viewport (mobile shows the glyph).
export function setSendLabel(kind) {
    const btn = elements?.sendBtn || document.getElementById('send-btn');
    if (!btn) return;
    if (kind === 'send') btn.innerHTML = '<span class="btn-txt">Send</span><span class="btn-ico" aria-hidden="true">\u27A4</span>';
    else btn.textContent = kind === 'boot' ? '\u23F3' : '...';
}

// A typed turn holds Send while it runs (send-handlers.js armLive). Whoever
// ends the turn gives it back through setProc(false), which is the ONE place
// the composer is released. Before 2026-12 the hold was undone only by the
// send's own cleanup, and only if it still owned the abort slot: Stop cleared
// that slot first (setProc(false) below), so Send came back disabled with
// "..." on it and a mouse or a phone needed F5. Enter still sent.
let sendHeld = false;
export function holdSend() {
    sendHeld = true;
    const btn = elements?.sendBtn || document.getElementById('send-btn');
    if (btn) btn.disabled = true;
    setSendLabel('busy');
}
function freeSend() {
    if (!sendHeld) return;              // never the boot hold, never a question card's lock
    sendHeld = false;
    const btn = elements?.sendBtn || document.getElementById('send-btn');
    if (btn) btn.disabled = false;
    setSendLabel('send');
}

export function setProc(proc) {
    isProc = proc;
    const { sendBtn, stopBtn } = elements;
    if (proc) {
        sendBtn.style.display = 'none';
        stopBtn.style.display = 'block';
    } else {
        sendBtn.style.display = 'block';
        stopBtn.style.display = 'none';
        currentAbortController = null;
        isCancelling = false;
        freeSend();
    }
}

export async function refresh(playAudio = false) {
    const audioFn = ttsEnabled ? audio.playText : null;
    const { len } = await chat.fetchAndRender(playAudio, audioFn, histLen);
    if (len !== undefined) histLen = len;
    return len;
}

