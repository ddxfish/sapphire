// features/chat-manager.js - Chat list management, import/export, kebab menus
import * as api from '../api.js';
import * as audio from '../audio.js';
import * as ui from '../ui.js';
import { getElements, getIsProc, setHistLen, refresh } from '../core/state.js';
import { updateScene, updateSendButtonLLM } from './scene.js';
import { applyTrimColor } from './chat-settings.js';
import { cancelPendingSave, flushPendingSave } from '../views/chat.js';
import { saveJson } from '../shared/download.js';
import { toLogin } from '../shared/fetch.js';

let _listPaintSeq = 0;
let _listRetryTimer = null;

export async function populateChatDropdown({ forceAdopt = false } = {}) {
    const { chatSelect } = getElements();
    const epochAtFetch = api.getSwitchEpoch();
    // Paint-sequence guard (mirrors loadSidebar's _sbPaintSeq): event-driven
    // callers never await this, so two list fetches routinely overlap even
    // with no switch in flight — and out-of-order responses painted the
    // STALE list last. Newest call wins; superseded responses are dropped.
    const mySeq = ++_listPaintSeq;
    try {
        const data = await api.fetchChatList();
        if (mySeq !== _listPaintSeq) return;
        // Adopt the server's active_chat into #chat-select only if no chat
        // switch STARTED while this list was in flight — a stale response
        // must not clobber the user's in-flight selection (the GLM-sidebar
        // race, 2026-08-08). forceAdopt is the deliberate exception: after a
        // REJECTED activate the select must roll back to server truth.
        const adopt = forceAdopt || api.getSwitchEpoch() === epochAtFetch;
        // Archived chats are hidden from the dropdown — a UI shade, not a
        // freeze. The ACTIVE chat always shows even if archived, so the
        // select never loses its selection; it drops out after switching away.
        const visible = data.chats.filter(c => !c.archived || c.name === data.active_chat);
        const regularChats = visible.filter(c => !c.private_chat);
        const privateChats = visible.filter(c => c.private_chat);
        ui.renderChatDropdown(regularChats, data.active_chat, [], privateChats, { adopt });
    } catch (e) {
        console.error('Failed to load chat list:', e);
        // Dropdown hunt #6: the old log line PROMISED a retry and lied —
        // a boot-race failure left the sidebar blank until SSE reconnect.
        // One timer at a time; each attempt re-arms only on failure.
        if (chatSelect && chatSelect.options.length === 0 && !_listRetryTimer) {
            _listRetryTimer = setTimeout(() => {
                _listRetryTimer = null;
                populateChatDropdown({ forceAdopt });
            }, 3000);
        }
    }
}

export async function handleChatChange() {
    const { chatSelect } = getElements();
    if (getIsProc()) {
        console.log('Cannot switch chats while processing');
        return;
    }
    
    const selectedChat = chatSelect.value;
    if (!selectedChat) return;
    
    try {
        // Flush any pending debounced save for the CURRENT chat before switching.
        // Prevents the user's last-moment change (e.g. scope dropdown selection) from
        // being eaten when they change a setting and switch chats within the 500ms
        // debounce window. The flush fires the save for the OLD chat, then we activate
        // the new one.
        await flushPendingSave();
        audio.stop();
        // activateChat already returns settings - no need for separate getChatSettings call
        const result = await api.activateChat(selectedChat);
        const settings = result?.settings || {};
        // Before the transcript paints: the stage (surface/stage.js) must close
        // before a private chat's history appears beside it, not after.
        chatSelect?.dispatchEvent(new CustomEvent('chat-switching', { detail: { chat: selectedChat, settings } }));

        const len = await refresh(false);
        setHistLen(len);
        ui.forceScrollToBottom();   // the user asked for this transcript — land at the bottom
        await updateScene();

        // Use settings from activate response
        updateSendButtonLLM(settings.llm_primary || 'auto', settings.llm_model || '');
        applyTrimColor(settings.trim_color || '');

        // Dispatch 'chat-activated' so chat.js loadSidebar fires AFTER the backend
        // has switched active chat. Previously loadSidebar was wired to the native
        // 'change' event on chatSelect, which raced with activateChat and caused
        // 404s on GET /api/chats/{name}/settings when the fetch beat the switch.
        if (chatSelect) {
            chatSelect.dispatchEvent(new CustomEvent('chat-activated', {
                detail: { chat: selectedChat, settings }
            }));
        }
    } catch (e) {
        console.error('Failed to switch chat:', e);
        ui.showToast(`Failed to switch chat: ${e.message}`, 'error');
        // The activate was REJECTED (400/409-while-streaming) but it still
        // bumped the switch epoch — force adoption so the select rolls back
        // to the chat the server actually kept.
        await populateChatDropdown({ forceAdopt: true });
    }
}

export async function handleNewChat() {
    closeAllKebabs();
    const name = prompt('Enter name for new chat:');
    if (!name || !name.trim()) return;
    
    const { chatSelect } = getElements();
    
    try {
        const created = await api.createChat(name);
        await populateChatDropdown();

        // Server echoes the sanitized name — re-deriving it here drifted
        // (punctuation stripping was missed → dropdown select silently failed)
        const normalizedName = (created && created.name)
            || name.toLowerCase().replace(/\s+/g, '_');
        chatSelect.value = normalizedName;
        await handleChatChange();
        // Re-sync picker now that backend has correct active chat
        await populateChatDropdown();
    } catch (e) {
        console.error('Failed to create chat:', e);
        if (e.message.includes('already exists')) {
            ui.showToast('A chat with that name already exists. Pick a different name.', 'error');
        } else {
            ui.showToast(`Couldn't create the chat. ${e.message}`, 'error');
        }
    }
}

export async function handleDeleteChat() {
    closeAllKebabs();
    const { chatSelect } = getElements();
    const selectedChat = chatSelect.value;
    
    if (!selectedChat) {
        alert('No chat selected');
        return;
    }
    
    const displayName = chatSelect.options[chatSelect.selectedIndex].text;
    if (!confirm(`Delete "${displayName}"?\n\nThis will permanently remove the chat history AND any custom settings for this chat.`)) return;
    
    // No pre-move to 'default': the SERVER picks where the pointer lands
    // (history._safe_landing) and publishes chat_switched. A hardcoded
    // 'default' bricked delete whenever default was sealed in the vault
    // (Teri 2026-11-07). A refused delete moved nothing, so there's nothing
    // to roll back — the picker just re-adopts server truth.
    try {
        await api.deleteChat(selectedChat);
        await populateChatDropdown({ forceAdopt: true });
        const len = await refresh(false);
        setHistLen(len);
        ui.forceScrollToBottom();   // the user asked for this transcript — land at the bottom
    } catch (e) {
        console.error('Failed to delete chat:', e);
        ui.showToast(`Couldn't delete the chat. ${e.message}`, 'error');
        await populateChatDropdown({ forceAdopt: true });
    }
}

export async function handleClearChat() {
    const { chatSelect } = getElements();
    const displayName = chatSelect.options[chatSelect.selectedIndex]?.text || 'this chat';
    if (!confirm(`Clear all messages in "${displayName}"?`)) return;
    
    closeAllKebabs();
    try {
        await api.clearChat();
        const len = await refresh(false);
        setHistLen(len);
        ui.forceScrollToBottom();   // the user asked for this transcript — land at the bottom
        ui.showToast('Chat cleared', 'success');
    } catch (e) {
        console.error('Failed to clear chat:', e);
        ui.showToast(`Couldn't clear the chat. ${e.message}`, 'error');
    }
}

export async function handleExportChat() {
    closeAllKebabs();
    const { chatSelect } = getElements();
    
    try {
        const data = await api.fetchRawHistory();
        const chatName = chatSelect.value || 'chat';
        saveJson(`${chatName}_export.json`, data);
        ui.showToast('Chat exported', 'success');
    } catch (e) {
        console.error('Failed to export chat:', e);
        ui.showToast(`Couldn't export the chat. ${e.message}`, 'error');
    }
}

export function handleImportChat() {
    closeAllKebabs();
    const { importFileInput } = getElements();
    importFileInput.click();
}

export async function handleImportFile(e) {
    const file = e.target.files[0];
    if (!file) return;
    
    try {
        const text = await file.text();
        const data = JSON.parse(text);
        
        // Support both raw array and {messages: []} format
        const messages = Array.isArray(data) ? data : data.messages;
        if (!messages || !Array.isArray(messages)) {
            ui.showToast("That file isn't a chat export. Pick a .json file saved with Export in the chat menu.", 'error');
            return;
        }
        
        await api.importChat(messages);
        const len = await refresh(false);
        setHistLen(len);
        ui.forceScrollToBottom();   // the user asked for this transcript — land at the bottom
        ui.showToast(`Imported ${messages.length} messages`, 'success');
    } catch (e) {
        console.error('Failed to import chat:', e);
        ui.showToast(e instanceof SyntaxError
            ? "That file isn't a chat export. Pick a .json file saved with Export in the chat menu."
            : `Couldn't import the chat. ${e.message}`, 'error');
    } finally {
        e.target.value = '';
    }
}

// Kebab menu utilities
export function toggleKebab(menu) {
    const wasOpen = menu.classList.contains('open');
    closeAllKebabs();
    if (!wasOpen) menu.classList.add('open');
}

export function closeAllKebabs() {
    document.querySelectorAll('.kebab-menu.open').forEach(m => m.classList.remove('open'));
}

export async function handleLogout() {
    closeAllKebabs();
    // The login is a signed cookie only the server's answer can clear, so a
    // logout that did not get through leaves this browser logged in. Say so
    // (it used to show the login page either way, which bounced straight back).
    try {
        const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
        const res = await fetch('/logout', {
            method: 'POST',
            headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : {}
        });
        if (res.ok || res.status === 401) {
            toLogin();
            return;
        }
        ui.showToast("Couldn't log out, so this browser is still logged in. Reload the page and try again.", 'error');
    } catch (e) {
        console.error('Logout failed:', e);
        ui.showToast("Couldn't reach Sapphire, so this browser is still logged in. Try again when it's back.", 'error');
    }
}

export async function handleRestart() {
    closeAllKebabs();
    if (!confirm('Restart Sapphire? The page will reload when the server is back.')) {
        return;
    }
    try {
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        await fetch('/api/system/restart', { method: 'POST', headers: { 'X-CSRF-Token': csrf } });
        showRestartingScreen();
    } catch (e) {
        console.error('Restart failed:', e);
        ui.showToast(`Couldn't restart Sapphire. ${e.message}`, 'error');
    }
}

function showRestartingScreen() {
    document.body.innerHTML = `
        <div style="position:fixed;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:20px;font-family:system-ui,sans-serif;background:#1a1a2e;">
            <div style="font-size:1.5rem;color:#888;">Restarting Sapphire...</div>
            <div id="restart-status" style="font-size:1rem;color:#666;">Waiting for server...</div>
            <button id="manual-refresh-btn" style="display:none;padding:12px 24px;font-size:1rem;cursor:pointer;background:#4a9eff;color:white;border:none;border-radius:6px;">
                Click to Refresh
            </button>
        </div>
    `;
    
    // Show manual button after 5 seconds regardless
    setTimeout(() => {
        const btn = document.getElementById('manual-refresh-btn');
        if (btn) {
            btn.style.display = 'block';
            btn.addEventListener('click', () => window.location.reload());
        }
    }, 5000);
    
    // Start polling after 2 second delay
    setTimeout(() => pollForServer(), 2000);
}

function pollForServer(attempts = 0) {
    const statusEl = document.getElementById('restart-status');
    const maxAttempts = 30;
    
    if (attempts >= maxAttempts) {
        if (statusEl) statusEl.textContent = 'Server may be ready. Click button to refresh.';
        return;
    }
    
    if (statusEl) statusEl.textContent = `Checking server... (${attempts + 1}/${maxAttempts})`;
    
    fetch('/api/settings', { method: 'GET' })
        .then(r => {
            if (r.ok) {
                if (statusEl) statusEl.textContent = 'Server is back! Refreshing...';
                setTimeout(() => window.location.reload(), 500);
            } else {
                setTimeout(() => pollForServer(attempts + 1), 1000);
            }
        })
        .catch(() => {
            setTimeout(() => pollForServer(attempts + 1), 1000);
        });
}