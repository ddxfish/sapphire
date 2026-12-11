// views/palace/memories.js - Mind › Memories, palace edition (L1 events +
// L0 self). Server-side search/pagination (palace scales to 50k rows/layer —
// no warm client cache). Loaded by mind-dispatch when mindpalace is active.
import { renderSectionHeader, bindSectionHeader } from '../../shared/section-header.js';
import { helpPills } from '../../features/video-link.js';
import { renderScopeSidebar, bindScopeSidebar } from '../../shared/scope-sidebar.js';
import { listScopes } from '../../shared/scope-api.js';
import { escHtml, escAttr, scopeForChatTab, subscribeMindDomain, timeAgo } from '../../shared/mind-common.js';
import { setupModalClose } from '../../shared/modal.js';
import * as ui from '../../ui.js';
import { PALACE_TABS, refreshPalaceTabs, importFinished, SCOPE_ENDPOINT, palaceGet, palaceSend, chunkCard, bindChunkCards, describeScopeForDelete, transferButtons, bindTransfer, rememberMindScope, recallMindScope } from './common.js';
import { snapFocus, snapScroll } from '../../shared/dom-guard.js';

const SCOPE_KEY = 'memory_scope';
const DOMAIN = 'memory';
const PAGE = 50;

let container = null;
let scope = 'default';
let scopes = [];
let unsub = null;

let _search = '';
let _offset = 0;
let _searchTimer = null;
let _keyed = false;        // 🔒 only memories carrying a private key
let _retired = false;      // 🧹 the librarian's archive — restorable, not hers to read
let _privOnly = false;     // only memories kept for private models
let _trash = false;        // 🗑 what was deleted and can still come back (30 days), of every layer in this scope

function resetFilters() { _search = ''; _offset = 0; _keyed = false; _retired = false; _privOnly = false; _trash = false; }

export default {
    init(el) { container = el; },
    async show() {
        await refreshPalaceTabs();
        if (!unsub) unsub = subscribeMindDomain(DOMAIN, () => scope, () => container?.offsetParent !== null, renderList);
        if (window._mindScope) { scope = window._mindScope; delete window._mindScope; }
        else { const s = recallMindScope() || await scopeForChatTab(SCOPE_KEY); if (s) scope = s; }
        delete window._mindTab;
        scopes = await listScopes(SCOPE_ENDPOINT);
        if (scope !== 'default' && !scopes.some(x => x.name === scope)) scope = 'default';
        rememberMindScope(scope);
        render();
    },
    hide() { if (unsub) { unsub(); unsub = null; } }
};

function content() { return container?.querySelector('#pal-mem-content'); }

function render() {
    if (!container) return;
    container.innerHTML = `
        ${renderSectionHeader({ tabs: PALACE_TABS, active: 'memories', help: helpPills('Memories', { doc: 'MEMORY.md', inline: true }), status: '\u{1F3DB}️ Mind Palace — her diary, one stream. Deliberate self notes ride along (chip says which); the self SHEET lives on the Self tab. Expand "meta" on any card to see how a memory was made.' })}
        <div class="two-panel">
            ${renderScopeSidebar(scopes, scope)}
            <div class="panel-right">
                <div class="view-body view-scroll" id="pal-mem-content"></div>
            </div>
        </div>`;
    bindSectionHeader(container);
    bindScopeSidebar(container, {
        describeScope: describeScopeForDelete,
        onScopeChange: (s) => { scope = s; rememberMindScope(s); resetFilters(); render(); },
        onChanged: async (s) => { scope = s || 'default'; rememberMindScope(scope); resetFilters(); scopes = await listScopes(SCOPE_ENDPOINT); render(); },
    });
    renderList();
}

// An empty palace right after the switch used to say "No memories yet" and
// nothing else; the classic rows were a tab away (migration hunt B7). One
// preview per minute, only while the list is empty. A card, not a footnote:
// this is the one moment a migrating user must not miss (walk 2026-11-02).
let _waiting = null;
async function _paintWaiting(el) {
    if (importFinished()) return;              // the human said done: no card, no preview
    if (!_waiting || Date.now() - _waiting.ts > 60000) {
        try { _waiting = { ts: Date.now(), p: await palaceGet('import/preview') }; }
        catch { _waiting = { ts: Date.now(), p: null }; }
    }
    const slot = el.querySelector('#pal-mem-waiting');
    const p = _waiting.p;
    if (!slot || !p?.pending) return;
    const stores = Object.entries(p.stores || {}).filter(([, s]) => s && !s.absent);
    // This scope's own rows when the old system had this scope; else the whole set.
    const mine = stores.filter(([, s]) => s.scopes?.[scope]?.pending).map(([k, s]) => `${s.scopes[scope].pending} ${k}`);
    const all = stores.filter(([, s]) => s.pending).map(([k, s]) => `${s.pending} ${k}`);
    const bits = mine.length ? mine : all;
    const where = mine.length ? `in scope "${scope}"` : 'across every scope';
    slot.innerHTML = `<div class="pal-waiting">
        <div class="pal-waiting-title">${escHtml(bits.join(', '))} ${escHtml(where)} are waiting in Memory (legacy)</div>
        <div class="ui-meta-text">One click brings everything across. The old databases are never changed.</div>
        <button class="mind-btn pal-waiting-btn" id="pal-mem-import">Open Import</button></div>`;
    slot.querySelector('#pal-mem-import')?.addEventListener('click', async () => {
        const router = await import('../../core/router.js');
        router.switchView('import');
    });
}

// The trash: memories, goals, library documents and anything else deleted in
// this scope, waiting out their 30 days (core/plugins/mindpalace/tools/trash.py,
// library.py for documents). She sees none of it; the person restores, deletes
// for good, or empties it here. One list: one counter numbers them all.
const TRASH_LAYER = { events: 'memory', goals: 'goal', self: 'self note', entities: 'about a person', document: 'document' };
function trashCard(r) {
    const who = r.trashed_by === 'ai' ? 'Sapphire' : 'you';
    const left = r.days_left == null ? '' : (r.days_left < 1 ? 'gone today' : `gone in ${r.days_left} day${r.days_left === 1 ? '' : 's'}`);
    return `
        <div class="ui-card palace-chunk palace-chunk-pruned" data-id="${r.id}">
            <div class="ui-card-meta" style="margin-top:0">
                <span class="palace-pruned-pill">\u{1F5D1} ${escHtml(r.layer === 'document' && r.kind === 'image' ? 'picture' : (TRASH_LAYER[r.layer] || r.layer))}</span>
                ${r.group != null ? `<span class="palace-pruned-pill" title="Deleted together: restoring or deleting one takes the others with it">goes with [${r.group}]</span>` : ''}
                ${r.entity_name ? `<span class="palace-ent-chip">${escHtml(r.entity_name)}</span>` : ''}
                ${r.private_key ? '<span class="palace-pruned-pill" title="Saved with a private key">\u{1F512} keyed</span>' : ''}
                ${r.private_model ? '<span class="palace-pruned-pill" title="Kept for private models">\u{1F3E0}</span>' : ''}
                <span class="ui-meta-text" style="margin-left:auto">deleted ${escHtml(timeAgo(r.trashed_at))} by ${who} · ${escHtml(left)} · [${r.layer === 'document' ? 'doc ' : ''}${r.id}]</span>
            </div>
            <div class="ui-card-body">${escHtml(r.content)}</div>
            <div class="ui-card-actions">
                <button class="mind-btn-sm pal-trash-restore" data-id="${r.id}" data-kind="${r.layer === 'document' ? 'document' : 'memory'}" title="Put it back, under the same number">↩ restore</button>
                <button class="mind-btn-sm pal-trash-kill" data-id="${r.id}" data-kind="${r.layer === 'document' ? 'document' : 'memory'}" title="Delete for good. This cannot be undone.">✕ delete for good</button>
            </div>
        </div>`;
}

async function renderTrash(el) {
    let data;
    try {
        data = await palaceGet(`trash?scope=${encodeURIComponent(scope)}`);
    } catch (e) {
        el.innerHTML = `<div class="ui-empty">Failed to load: ${escHtml(e.message)}</div>`;
        return;
    }
    const rows = data.trash || [];
    const restoreScroll = snapScroll(el);
    el.innerHTML = `
        <div class="ui-rows">
            <div class="ui-row">
                <button class="ui-pill ui-pill-on" id="pal-mem-trash" title="Back to her memories">\u{1F5D1} Trash · ${rows.length}</button>
                <span class="palace-count">Memories, goals and documents deleted in this scope. She cannot see or recall any of it. Each is removed for good ${data.keep_days || 30} days after it was deleted.${data.held_days && rows.length ? ` <b>Held:</b> her memory was restored, or Sapphire was stopped for a while, so nothing is removed for ${data.held_days} more day${data.held_days === 1 ? '' : 's'}.` : ''}</span>
            </div>
            ${rows.length ? '<div class="ui-row"><button class="mind-btn" id="pal-trash-empty">Empty the trash</button></div>' : ''}
        </div>
        ${rows.length ? `<div class="palace-chunk-list">${rows.map(trashCard).join('')}</div>` : '<div class="ui-empty">The trash is empty</div>'}`;
    el.querySelector('#pal-mem-trash')?.addEventListener('click', () => { _trash = false; renderList(); });
    el.querySelector('#pal-trash-empty')?.addEventListener('click', async () => {
        if (!confirm(`Delete all ${rows.length} for good?\n\nThis cannot be undone.`)) return;
        try {
            const out = await palaceSend('trash/empty', 'POST', { scope });
            ui.showToast(`${out.removed} deleted for good`, 'success');
        } catch (e) { ui.showToast(`Could not empty the trash: ${e.message}`, 'error'); }
        renderList();
    });
    el.querySelectorAll('.pal-trash-restore').forEach(btn => btn.addEventListener('click', async () => {
        try {
            const out = await palaceSend(`trash/${btn.dataset.id}/restore`, 'POST', { kind: btn.dataset.kind });
            const n = (out.restored || []).length;
            ui.showToast(n > 1 ? `Restored, with ${n - 1} that went with it` : 'Restored', 'success');
        } catch (e) { ui.showToast(`Restore failed: ${e.message}`, 'error'); }
        renderList();
    }));
    el.querySelectorAll('.pal-trash-kill').forEach(btn => btn.addEventListener('click', async () => {
        if (!confirm('Delete this for good?\n\nThis cannot be undone.')) return;
        try {
            await palaceSend(`trash/${btn.dataset.id}?kind=${btn.dataset.kind}`, 'DELETE');
            ui.showToast('Deleted for good', 'success');
        } catch (e) { ui.showToast(`Delete failed: ${e.message}`, 'error'); }
        renderList();
    }));
    restoreScroll();
}

async function renderList() {
    const el = content();
    if (!el) return;
    if (_trash) return renderTrash(el);
    // ONE stream, for real now (self layer retired 2026-07-26 — free self
    // notes migrated into events; the sheet's home is the Self page).
    const params = new URLSearchParams({ scope, limit: PAGE, offset: _offset,
                                         layer: 'events',
                                         exclude_sheet: 1 });
    if (_search) params.set('q', _search);
    if (_keyed) params.set('keyed', 1);
    if (_retired) params.set('retired', 1);
    if (_privOnly) params.set('private_model', 1);
    let data;
    try {
        data = await palaceGet(`chunks?${params}`);
    } catch (e) {
        el.innerHTML = `<div class="ui-empty">Failed to load: ${escHtml(e.message)}</div>`;
        return;
    }
    const chunks = data.chunks || [];
    const counts = data.counts || { memories: data.total, keyed: 0, retired: 0 };

    // Carry focus + caret + scroll across the rebuild (DOM-refresh hunt
    // 2026-09-08): this paints on her background saves too.
    const restoreFocus = snapFocus(el), restoreScroll = snapScroll(el);
    el.innerHTML = `
        <div class="ui-rows">
            <div class="ui-row">
                <input type="search" id="pal-mem-search" class="palace-search" placeholder="Search memories…" value="${escAttr(_search)}">
                <span class="palace-count" title="memories = rows she can read or unlock (keyed included) · retired = the librarian's archive, here and restorable, not hers to read">${counts.memories} memories · ${counts.keyed} keyed · ${counts.private_model ?? 0} private-model · ${counts.retired} retired</span>
            </div>
            <div class="ui-row">
                <button class="ui-pill ${_keyed ? 'ui-pill-on' : ''}" id="pal-mem-keyed" title="Only memories saved with a private key">🔒 Keyed</button>
                <button class="ui-pill ${_privOnly ? 'ui-pill-on' : ''}" id="pal-mem-priv" title="Only memories kept for private models: written by a model marked private, or marked by you. A cloud model is not shown these.">\u{1F3E0} Private-model</button>
                <button class="ui-pill ${_retired ? 'ui-pill-on' : ''}" id="pal-mem-retired" title="The librarian's archive: retired memories, hidden from her recall, restorable here">\u{1F9F9} Retired</button>
                <button class="ui-pill" id="pal-mem-trash" title="Deleted memories, goals and documents of this scope: restorable for 30 days, then gone for good">\u{1F5D1} Trash${counts.trash ? ' · ' + counts.trash : ''}</button>
            </div>
            <div class="ui-row">
                <button class="mind-btn" id="pal-mem-add">+ Add Memory</button>
                ${transferButtons()}
            </div>
        </div>
        ${chunks.length
            ? `<div class="palace-chunk-list">${chunks.map(c => chunkCard(c)).join('')}</div>`
            : `<div class="ui-empty">${_search ? 'No matches' : (_retired ? 'Nothing retired' : (_privOnly ? 'No private-model memories' : 'No memories yet<div id="pal-mem-waiting"></div>'))}</div>`}
        ${(!_search && _offset + PAGE < data.total)
            ? `<div class="palace-more-wrap"><button class="mind-btn" id="pal-mem-more">Load more (${data.total - _offset - PAGE} older)</button></div>`
            : ''}
    `;

    el.querySelector('#pal-mem-keyed')?.addEventListener('click', () => {
        _keyed = !_keyed;
        _offset = 0;
        renderList();
    });
    el.querySelector('#pal-mem-priv')?.addEventListener('click', () => {
        _privOnly = !_privOnly;
        _offset = 0;
        renderList();
    });
    el.querySelector('#pal-mem-retired')?.addEventListener('click', () => {
        _retired = !_retired;
        _offset = 0;
        renderList();
    });
    el.querySelector('#pal-mem-trash')?.addEventListener('click', () => { _trash = true; renderList(); });
    const searchBox = el.querySelector('#pal-mem-search');
    searchBox?.addEventListener('input', () => {
        clearTimeout(_searchTimer);
        _searchTimer = setTimeout(() => {
            _search = searchBox.value.trim();
            _offset = 0;
            renderList();
        }, 300);
    });
    restoreScroll();
    restoreFocus();
    el.querySelector('#pal-mem-add')?.addEventListener('click', showAddModal);
    bindTransfer(el, 'events', () => scope, ui, renderList);
    el.querySelector('#pal-mem-more')?.addEventListener('click', () => {
        _offset += PAGE; renderList();
    });
    bindChunkCards(el, renderList, ui);
    if (!chunks.length && !_search && !_retired) _paintWaiting(el);
}

function showAddModal() {
    document.querySelector('.mind-modal-overlay')?.remove();
    const overlay = document.createElement('div');
    overlay.className = 'pr-modal-overlay mind-modal-overlay';
    overlay.innerHTML = `
        <div class="pr-modal">
            <div class="pr-modal-header">
                <h3>Add Memory</h3>
                <button class="mind-btn-sm mind-modal-close">✕</button>
            </div>
            <div class="pr-modal-body">
                <div class="mind-form">
                    <textarea id="pal-add-content" placeholder="The memory (max 512 chars) *" rows="4" maxlength="512"></textarea>
                    <input type="text" id="pal-add-label" placeholder="Label (optional)">
                    <label style="display:flex;align-items:center;gap:8px;font-size:0.8125rem;color:var(--text-muted);cursor:pointer">
                        <input type="checkbox" id="pal-add-fav"> Favorite (never fades)
                    </label>
                    <button class="mind-btn" id="pal-add-save">Save</button>
                </div>
            </div>
        </div>`;
    document.body.appendChild(overlay);
    overlay.querySelector('.mind-modal-close').addEventListener('click', () => overlay.remove());
    setupModalClose(overlay, () => overlay.remove());
    overlay.querySelector('#pal-add-save').addEventListener('click', async () => {
        const content = overlay.querySelector('#pal-add-content').value.trim();
        if (!content) { ui.showToast('Content is required', 'error'); return; }
        try {
            await palaceSend('chunks', 'POST', {
                content, scope,
                layer: 'events',
                label: overlay.querySelector('#pal-add-label').value.trim() || null,
                favorite: overlay.querySelector('#pal-add-fav').checked,
            });
            overlay.remove();
            ui.showToast('Saved', 'success');
            await renderList();
        } catch (e) { ui.showToast(`Save failed: ${e.message}`, 'error'); }
    });
}
