// views/toolsets.js - Toolset manager view
import { getToolsets, getCurrentToolset, getFunctions, activateToolset, saveCustomToolset, deleteToolset, setToolsetEmoji } from '../shared/toolset-api.js';
import { PERSONA_TABS } from '../shared/persona-tabs.js';
import { renderSectionTabs, bindSectionTabs } from '../shared/section-tabs.js';
import { renderPanelList, bindPanelList } from '../shared/panel-list.js';
import { helpPills } from '../features/video-link.js';
import { showExportDialog, showImportDialog } from '../shared/import-export.js';
import * as ui from '../ui.js';
import * as eventBus from '../core/event-bus.js';
import { updateScene } from '../features/scene.js';
import { snapScroll } from '../shared/dom-guard.js';
import { escapeHtml as quoteSafe } from '../shared/modal.js';

const DEFAULT_ICONS = {
    work: '\u{1F4BC}', smarthome: '\u{1F3E0}', personality: '\u{1F3AD}',
    all: '\u{1F4E6}', none: '\u{26D4}'
};

const EMOJI_GRID = [
    // tools & work
    '\u{1F4BC}', '\u{1F6E0}\u{FE0F}', '\u{2699}\u{FE0F}', '\u{1F527}', '\u{1F4A1}', '\u{1F50D}', '\u{1F4CB}', '\u{1F4CC}', '\u{1F4CE}', '\u{1F5C2}\u{FE0F}',
    // tech & science
    '\u{1F9E0}', '\u{1F916}', '\u{1F4BB}', '\u{1F4BE}', '\u{1F4E1}', '\u{1F512}', '\u{1F52C}', '\u{1F9EA}', '\u{1F9F2}', '\u{2697}\u{FE0F}',
    // creative & media
    '\u{1F3A8}', '\u{1F3AD}', '\u{1F3AC}', '\u{1F3B5}', '\u{1F3B8}', '\u{1F4F7}', '\u{1F4DD}', '\u{1F4DA}', '\u{1F4D6}', '\u{270F}\u{FE0F}',
    // web & comms
    '\u{1F310}', '\u{2601}\u{FE0F}', '\u{1F4AC}', '\u{1F4E8}', '\u{1F4F1}', '\u{1F4E2}', '\u{1F517}', '\u{1F4CA}', '\u{1F4C8}', '\u{1F4C9}',
    // home & places
    '\u{1F3E0}', '\u{1F3D7}\u{FE0F}', '\u{1F3EB}', '\u{1F3E5}', '\u{1F3EA}', '\u{26EA}', '\u{1F3F0}', '\u{1F3ED}', '\u{26F2}', '\u{1F6A2}',
    // space & nature
    '\u{1F680}', '\u{1F6F8}', '\u{1F30C}', '\u{2B50}', '\u{1F319}', '\u{2600}\u{FE0F}', '\u{1F30D}', '\u{1F30B}', '\u{26F0}\u{FE0F}', '\u{1F308}',
    // plants & animals
    '\u{1F331}', '\u{1F333}', '\u{1F33B}', '\u{1F340}', '\u{1F335}', '\u{1F43A}', '\u{1F989}', '\u{1F409}', '\u{1F40D}', '\u{1F41D}',
    // food & drink
    '\u{2615}', '\u{1F37A}', '\u{1F377}', '\u{1F355}', '\u{1F354}', '\u{1F363}', '\u{1F382}', '\u{1F352}', '\u{1F34E}', '\u{1F951}',
    // symbols & energy
    '\u{26A1}', '\u{1F525}', '\u{1F48E}', '\u{1F3AF}', '\u{1F6A9}', '\u{1F3C6}', '\u{1F396}\u{FE0F}', '\u{1F4A0}', '\u{269B}\u{FE0F}', '\u{267E}\u{FE0F}',
    // faces & fun
    '\u{1F60E}', '\u{1F47E}', '\u{1F383}', '\u{1F480}', '\u{1F389}', '\u{2764}\u{FE0F}', '\u{1F9CA}', '\u{1FA90}', '\u{1F3B2}', '\u{265F}\u{FE0F}'
];

let container = null;
let toolsets = [];
let currentToolset = null;
let functions = null;
let selectedName = null;
const pendingSaves = new Map();
const deleting = new Set();
let refreshPending = false;
let loadVersion = 0;

async function refreshTools() {
    if (!container?.getClientRects().length) return;
    if (pendingSaves.size) {
        refreshPending = true;
        return;
    }
    if (await loadData()) render();
}

function getCollapsed() {
    try { return JSON.parse(localStorage.getItem('ts-collapsed') || '{}'); } catch { return {}; }
}
function setCollapsed(state) {
    localStorage.setItem('ts-collapsed', JSON.stringify(state));
}

export default {
    init(el) {
        container = el;
        window.addEventListener('functions-changed', refreshTools);
        eventBus.on(eventBus.Events.TOOLSET_CHANGED, data => {
            if (data?.action === 'mcp_tools_changed') refreshTools();
        });
    },

    async show() {
        if (window._viewSelect) { selectedName = window._viewSelect; delete window._viewSelect; }
        await loadData();
        render();
    },

    hide() {}
};

async function loadData() {
    const version = ++loadVersion;
    try {
        const [tsList, cur, funcs] = await Promise.all([
            getToolsets(),
            getCurrentToolset(),
            getFunctions()
        ]);
        // Reconnect can send removal and discovery events in quick succession.
        if (version !== loadVersion) return false;
        toolsets = (tsList || []).filter(t => t.type !== 'module').sort((a, b) => a.name.localeCompare(b.name));
        currentToolset = cur;
        functions = groupMcpConnections(funcs, tsList);
        if (!selectedName || !toolsets.some(t => t.name === selectedName))
            selectedName = currentToolset?.name || 'all';
        return true;
    } catch (e) {
        console.warn('Toolsets load failed:', e);
    }
}

// The API groups tools by permission category. Split only the editor display
// by the owning MCP module, keeping names, permissions and saved selections.
function groupMcpConnections(funcs, tsList) {
    const mcp = funcs?.modules?.mcp_client;
    if (!mcp && !funcs?.offline_modules) return funcs;

    const owners = new Map();
    for (const ts of tsList || []) {
        if (ts.type !== 'module' || !ts.name.startsWith('mcp:')) continue;
        for (const name of ts.functions) owners.set(name, ts.name);
    }
    const modules = { ...funcs.modules };
    delete modules.mcp_client;
    for (const tool of mcp?.functions || []) {
        const key = owners.get(tool.name) || 'mcp_client';
        const group = modules[key] ??= { emoji: mcp.emoji, functions: [], count: 0 };
        group.functions.push(tool);
        group.count++;
    }
    // Use the exact saved names. A connected tool always wins a collision
    // with cached metadata, including unprefixed tools on older servers.
    const seen = new Set(Object.values(modules).flatMap(mod => mod.functions.map(f => f.name)));
    for (const [key, names] of Object.entries(funcs.offline_modules || {})) {
        const rows = [];
        for (const name of names) {
            if (seen.has(name)) continue;
            seen.add(name);
            rows.push({ name, offline: true });
        }
        if (rows.length) modules[key] = { emoji: '🔌', offline: true, functions: rows, count: rows.length };
    }
    return { ...funcs, modules };
}

function getEmoji(t) {
    return t.emoji || DEFAULT_ICONS[t.name] || '';
}

function render() {
    if (!container) return;

    const selected = toolsets.find(t => t.name === selectedName) || toolsets[0];
    const isEditable = selected?.type === 'user';
    const emoji = selected ? getEmoji(selected) : '';
    const canEditEmoji = selected && selected.type !== 'builtin';
    const hasEmoji = !!emoji;

    const restoreScroll = snapScroll(container, ['.panel-list-items', '.view-body']);   // DOM-refresh hunt 2026-09-08
    container.innerHTML = `
        ${renderSectionTabs(PERSONA_TABS, 'toolsets', helpPills('Toolsets', { video: '9noDUc6bWss', doc: 'TOOLSETS.md', inline: true }))}
        <div class="two-panel">
            ${renderPanelList({
                title: 'Toolsets',
                listClass: 'pl-stacked',
                items: toolsets,
                selectedId: selectedName,
                idKey: 'name',
                renderItem: t => `<span class="ts-item-name">${getEmoji(t) ? escapeHtml(getEmoji(t)) + ' ' : ''}${escapeHtml(t.name)}</span><span class="ts-item-count">${t.function_count}</span>`,
                addTitle: 'Save current as new',
                extraHeader: '<button class="btn-sm" id="ts-import" title="Import toolset">\u2B07</button>',
                showDelete: true,
                deletable: isEditable,
                deleteTitle: `Delete "${selectedName}"`,
            })}
            <div class="panel-right">
                <div class="view-header ts-header">
                    <div class="ts-header-left">
                        ${canEditEmoji ? `
                            <div class="ts-emoji-wrap" id="ts-emoji-wrap">
                                <span class="ts-emoji-display${hasEmoji ? '' : ' empty'}" id="ts-emoji-btn" title="Click to pick emoji">${hasEmoji ? escapeHtml(emoji) : '\u{2795}'}</span>
                            </div>
                        ` : (hasEmoji ? `<span class="ts-emoji-display">${escapeHtml(emoji)}</span>` : '')}
                        <div class="ts-header-text">
                            <h2>${escapeHtml(selected?.name || 'None')}</h2>
                            <span class="view-subtitle">${selected?.function_count || 0} functions${canEditEmoji ? ' \u00B7 <a href="#" id="ts-emoji-edit" class="ts-emoji-link">' + (hasEmoji ? 'change emoji' : 'add emoji') + '</a>' : ''}</span>
                        </div>
                    </div>
                    <div class="view-header-actions">
                        ${selected?.name !== currentToolset?.name ?
                            `<button class="btn-primary" id="ts-activate">Activate</button>` :
                            `<span class="badge badge-active">Active</span>`
                        }
                        ${selected?.type !== 'builtin' ? `<button class="btn-sm" id="ts-export">Export</button>` : ''}
                    </div>
                </div>
                <div class="view-body view-scroll">
                    ${renderFunctions(selected, isEditable)}
                </div>
            </div>
        </div>
    `;
    restoreScroll();

    bindEvents();
}

function showEmojiPicker() {
    const selected = toolsets.find(t => t.name === selectedName);
    if (!selected) return;

    // Close existing picker
    container.querySelector('.ts-emoji-picker')?.remove();

    const wrap = container.querySelector('#ts-emoji-wrap');
    if (!wrap) return;

    const picker = document.createElement('div');
    picker.className = 'ts-emoji-picker';
    picker.innerHTML = `
        <div class="ts-emoji-grid">
            ${EMOJI_GRID.map(e => `<button class="ts-emoji-opt" data-emoji="${e}">${e}</button>`).join('')}
        </div>
        <div class="ts-emoji-picker-footer">
            <button class="ts-emoji-clear" id="ts-emoji-clear">\u{2715} Remove</button>
        </div>
    `;

    wrap.appendChild(picker);

    // Pick emoji
    picker.querySelectorAll('.ts-emoji-opt').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            const val = btn.dataset.emoji;
            try {
                await setToolsetEmoji(selectedName, val);
                selected.emoji = val;
            } catch (err) { ui.showToast(`Couldn't save the emoji. ${err.message}`, 'error'); }
            render();
        });
    });

    // Clear emoji
    picker.querySelector('#ts-emoji-clear')?.addEventListener('click', async (e) => {
        e.stopPropagation();
        try {
            await setToolsetEmoji(selectedName, '');
            selected.emoji = '';
        } catch (err) { ui.showToast(`Couldn't save the emoji. ${err.message}`, 'error'); }
        render();
    });

    // Close on outside click
    const close = (e) => {
        if (!picker.contains(e.target) && e.target !== container.querySelector('#ts-emoji-btn')) {
            picker.remove();
            document.removeEventListener('click', close);
        }
    };
    setTimeout(() => document.addEventListener('click', close), 0);
}

function renderFunctions(selected, isEditable) {
    if (!functions?.modules) return '<p class="text-muted" style="padding:20px">No functions available</p>';

    const enabledSet = new Set();
    if (selected?.name === 'all') {
        Object.values(functions.modules).forEach(mod =>
            (mod.functions || []).forEach(f => enabledSet.add(f.name))
        );
    } else if (selected?.functions) {
        selected.functions.forEach(f => enabledSet.add(f));
    } else if (functions?.enabled) {
        functions.enabled.forEach(f => enabledSet.add(f));
    }

    const bulkBar = isEditable ? `
        <div class="ts-bulk-bar">
            <button class="btn-sm" id="ts-check-all">Check All</button>
            <button class="btn-sm" id="ts-uncheck-all">Uncheck All</button>
        </div>` : '';

    const modules = functions.modules;
    const collapsed = getCollapsed();
    return bulkBar + Object.entries(modules).map(([modName, mod]) => {
        const funcs = mod.functions || [];
        const enabledCount = funcs.filter(f => enabledSet.has(f.name)).length;
        const allChecked = enabledCount === funcs.length;
        const someChecked = enabledCount > 0 && !allChecked;
        const isCollapsed = !!collapsed[modName];

        return `
            <div class="ts-module${isCollapsed ? ' collapsed' : ''}">
                <div class="ts-module-header" data-collapse="${escapeHtml(modName)}">
                    <span class="ts-collapse-chevron">\u25B6</span>
                    <label class="ts-module-toggle">
                        <input type="checkbox" data-action="toggle-module" data-module="${escapeHtml(modName)}"
                            ${allChecked ? 'checked' : ''} ${someChecked ? 'data-indeterminate="true"' : ''}
                            ${!isEditable ? 'disabled' : ''}>
                        <span class="ts-module-name">${escapeHtml(mod.emoji || '\u{1F527}')} ${escapeHtml(modName)}</span>
                        ${mod.offline ? '<span class="ts-offline">Offline</span>' : ''}
                        <span class="ts-module-count">(${enabledCount}/${funcs.length})</span>
                    </label>
                </div>
                <div class="ts-func-list">
                    ${funcs.map(f => `
                        <label class="ts-func-item${f.offline ? ' offline' : ''}">
                            <input type="checkbox" data-action="toggle-func" data-func="${escapeHtml(f.name)}"
                                ${enabledSet.has(f.name) ? 'checked' : ''} ${!isEditable ? 'disabled' : ''}>
                            <span class="ts-func-name">${escapeHtml(f.name)}</span>
                            ${f.offline ? '<span class="ts-func-desc">Offline</span>' : ''}
                            ${f.description ? `<span class="ts-func-desc">${escapeHtml(f.description)}</span>` : ''}
                        </label>
                    `).join('')}
                </div>
            </div>
        `;
    }).join('');
}

function bindEvents() {
    bindSectionTabs(container);

    // Roster select / add / delete via the shared panel-list
    bindPanelList(container, {
        onSelect: (name) => { selectedName = name; render(); },
        onAdd: async () => {
            const name = prompt('New toolset name:');
            if (!name?.trim()) return;
            const enabled = collectEnabled();
            try {
                await saveCustomToolset(name.trim(), enabled);
                ui.showToast(`Created: ${name.trim()}`, 'success');
                selectedName = name.trim();
                await loadData();
                render();
            } catch (e) { ui.showToast(e.message || "That didn't work. Try again.", 'error'); }
        },
        onDelete: async () => {
            if (!confirm(`Delete toolset "${selectedName}"?`)) return;
            const name = selectedName;
            deleting.add(name);
            try {
                const pending = pendingSaves.get(name);
                if (pending) {
                    clearTimeout(pending.timer);
                    pendingSaves.delete(name);
                    await pending.running;
                }
                await deleteToolset(name);
                ui.showToast(`Deleted: ${name}`, 'success');
                if (selectedName === name) selectedName = 'all';
                await loadData();
                render();
            } catch (e) { ui.showToast(`Couldn't delete the toolset. ${e.message}`, 'error'); }
            finally { deleting.delete(name); }
        },
    });

    // Emoji picker
    container.querySelector('#ts-emoji-btn')?.addEventListener('click', (e) => {
        e.stopPropagation();
        showEmojiPicker();
    });
    container.querySelector('#ts-emoji-edit')?.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        showEmojiPicker();
    });

    // Activate
    container.querySelector('#ts-activate')?.addEventListener('click', async () => {
        try {
            await activateToolset(selectedName);
            currentToolset = { name: selectedName };
            ui.showToast(`Activated: ${selectedName}`, 'success');
            updateScene();
            render();
        } catch (e) { ui.showToast(`Couldn't switch to that toolset. ${e.message}`, 'error'); }
    });

    // Export
    container.querySelector('#ts-export')?.addEventListener('click', () => {
        const selected = toolsets.find(t => t.name === selectedName);
        if (!selected) return;
        showExportDialog({
            type: 'Toolset',
            name: selectedName,
            filename: `${selectedName}.toolset.json`,
            data: {
                sapphire_export: true,
                type: 'toolset',
                version: 1,
                name: selectedName,
                emoji: selected.emoji || '',
                functions: selected.functions || [],
            },
        });
    });

    // Import
    container.querySelector('#ts-import')?.addEventListener('click', () => {
        // Collect all known function names for matching report
        const allFuncs = new Set();
        if (functions?.modules) {
            Object.values(functions.modules).forEach(mod =>
                (mod.functions || []).forEach(f => allFuncs.add(f.name))
            );
        }

        showImportDialog({
            type: 'Toolset',
            existingNames: toolsets.map(t => t.name),
            validate: (d) => {
                if (d.sapphire_export && d.type === 'toolset' && d.functions) return null;
                if (d.functions && Array.isArray(d.functions)) return null;
                return 'Invalid toolset format: needs a functions array';
            },
            getName: (d) => d.name || 'imported',
            onImport: async (data, { name }) => {
                const funcs = data.functions || [];
                const matched = funcs.filter(f => allFuncs.has(f));
                const missing = funcs.filter(f => !allFuncs.has(f));

                await saveCustomToolset(name, matched);
                if (data.emoji) {
                    try { await setToolsetEmoji(name, data.emoji); } catch {}
                }
                selectedName = name;

                const parts = [`${matched.length} tools imported`];
                if (missing.length) parts.push(`${missing.length} skipped (not installed: ${missing.slice(0, 3).join(', ')}${missing.length > 3 ? '...' : ''})`);
                ui.showToast(parts.join(' \u2014 '), missing.length ? 'warning' : 'success');
            },
            onDone: async () => {
                await loadData();
                render();
            },
        });
    });

    // Bulk check/uncheck all
    container.querySelector('#ts-check-all')?.addEventListener('click', () => {
        container.querySelectorAll('[data-action="toggle-func"]').forEach(cb => cb.checked = true);
        updateCounts(); debouncedSave();
    });
    container.querySelector('#ts-uncheck-all')?.addEventListener('click', () => {
        container.querySelectorAll('[data-action="toggle-func"]').forEach(cb => cb.checked = false);
        const selected = toolsets.find(t => t.name === selectedName);
        updateCounts(); debouncedSave({ clearAll: true });
    });

    // Module collapse toggles
    container.querySelectorAll('[data-collapse]').forEach(hdr => {
        hdr.addEventListener('click', e => {
            if (e.target.closest('input, label')) return; // don't collapse on checkbox click
            const mod = hdr.dataset.collapse;
            const parent = hdr.closest('.ts-module');
            const state = getCollapsed();
            if (parent.classList.toggle('collapsed')) {
                state[mod] = true;
            } else {
                delete state[mod];
            }
            setCollapsed(state);
        });
    });

    // Function toggles
    container.querySelectorAll('[data-action="toggle-func"]').forEach(cb => {
        cb.addEventListener('change', () => { updateCounts(); debouncedSave(); });
    });

    // Module toggles
    container.querySelectorAll('[data-action="toggle-module"]').forEach(cb => {
        cb.addEventListener('change', e => {
            const mod = e.target.dataset.module;
            const checked = e.target.checked;
            container.querySelectorAll(`[data-action="toggle-func"]`).forEach(fc => {
                const funcMod = findFuncModule(fc.dataset.func);
                if (funcMod === mod) fc.checked = checked;
            });
            updateCounts();
            debouncedSave();
        });
    });

    // Set indeterminate state
    container.querySelectorAll('[data-indeterminate="true"]').forEach(cb => {
        cb.indeterminate = true;
    });
}

function collectEnabled(previous = []) {
    // Preserve hidden selections on ordinary edits and keep the saved order.
    const shown = new Map();
    container.querySelectorAll('[data-action="toggle-func"]').forEach(cb => {
        shown.set(cb.dataset.func, cb.checked);
    });
    const enabled = new Set(previous.filter(name => shown.get(name) !== false));
    for (const [name, checked] of shown) {
        if (checked) enabled.add(name);
    }
    return [...enabled];
}

function findFuncModule(funcName) {
    if (!functions?.modules) return null;
    for (const [modName, mod] of Object.entries(functions.modules)) {
        if (mod.functions?.some(f => f.name === funcName)) return modName;
    }
    return null;
}

function updateCounts() {
    const total = container.querySelectorAll('[data-action="toggle-func"]:checked').length;
    // Header subtitle
    const subtitle = container.querySelector('.view-subtitle');
    if (subtitle) subtitle.textContent = `${total} functions`;
    // Sidebar item count
    const activeItem = container.querySelector(`.panel-list-item.active .ts-item-count`);
    if (activeItem) activeItem.textContent = total;
    // Per-module counts
    container.querySelectorAll('[data-action="toggle-module"]').forEach(modCb => {
        const mod = modCb.dataset.module;
        const label = modCb.closest('.ts-module-toggle');
        const countSpan = label?.querySelector('.ts-module-count');
        if (!countSpan) return;
        const funcCbs = container.querySelectorAll(`[data-action="toggle-func"]`);
        let enabled = 0, moduleTotal = 0;
        funcCbs.forEach(fc => {
            if (findFuncModule(fc.dataset.func) === mod) {
                moduleTotal++;
                if (fc.checked) enabled++;
            }
        });
        countSpan.textContent = `(${enabled}/${moduleTotal})`;
        modCb.checked = enabled === moduleTotal;
        modCb.indeterminate = enabled > 0 && enabled < moduleTotal;
    });
}

function debouncedSave({ clearAll = false } = {}) {
    const selected = toolsets.find(t => t.name === selectedName);
    if (selected?.type !== 'user' || deleting.has(selected.name)) return;
    const name = selected.name;
    const previous = selected.functions || [];
    const enabled = clearAll ? [] : collectEnabled(previous);
    selected.functions = enabled;
    selected.function_count = enabled.length;
    ++loadVersion;

    // Independent timers for different sets. Serialize writes for the same
    // set, so a late response never replaces a more recent change.
    const pending = pendingSaves.get(name) || { running: Promise.resolve(), expected: previous };
    pendingSaves.set(name, pending);
    clearTimeout(pending.timer);
    const timer = setTimeout(() => {
        pending.running = pending.running.then(async () => {
            if (deleting.has(name)) return;
            const resp = await saveCustomToolset(name, enabled, pending.expected);
            pending.expected = resp?.functions || enabled;
            if (pending.timer !== timer) return;
            selected.functions = resp?.functions || enabled;
            selected.function_count = selected.functions.length;
            if (currentToolset?.name === name) updateScene();
        }).catch(() => {
            refreshPending = true;
            ui.showToast('Save failed', 'error');
        }).finally(() => {
            if (pending.timer !== timer) return;
            pendingSaves.delete(name);
            if (!pendingSaves.size && refreshPending) {
                refreshPending = false;
                refreshTools();
            }
        });
    }, 300);
    pending.timer = timer;
}

function escapeHtml(str) {
    return quoteSafe(String(str ?? ''));     // quote-safe: names land inside attributes too
}
