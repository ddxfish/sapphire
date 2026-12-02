// views/spices.js - Spice manager view with spice sets
import { getSpices, addSpice, updateSpice, deleteSpice, addCategory, renameCategory, deleteCategory, toggleCategory, reloadSpices,
         getSpiceSets, getCurrentSpiceSet, activateSpiceSet, saveCustomSpiceSet, deleteSpiceSet, setSpiceSetEmoji, setCategoryEmoji } from '../shared/spice-api.js';
import { PERSONA_TABS } from '../shared/persona-tabs.js';
import { renderSectionTabs, bindSectionTabs } from '../shared/section-tabs.js';
import { renderPanelList, bindPanelList } from '../shared/panel-list.js';
import { helpPills } from '../features/video-link.js';
import { showExportDialog, showImportDialog } from '../shared/import-export.js';
import * as ui from '../ui.js';
import { updateScene } from '../features/scene.js';
import { snapScroll } from '../shared/dom-guard.js';
import { errWords } from '../shared/fetch.js';
import { escapeHtml as quoteSafe } from '../shared/modal.js';

const DEFAULT_ICONS = {
    default: '\u{1F336}\u{FE0F}', companion: '\u{1F49C}', professional: '\u{1F4BC}',
    all: '\u{1F525}', none: '\u{26D4}'
};

const EMOJI_GRID = [
    '\u{1F336}\u{FE0F}', '\u{1F525}', '\u{2728}', '\u{1F49C}', '\u{1F4BC}', '\u{1F3AD}', '\u{1F30C}', '\u{1F680}', '\u{1F308}', '\u{26A1}',
    '\u{1F60E}', '\u{1F47E}', '\u{1F9CA}', '\u{1FA90}', '\u{1F48E}', '\u{1F3AF}', '\u{2764}\u{FE0F}', '\u{1F389}', '\u{1F31F}', '\u{1F52E}',
    '\u{1F33B}', '\u{1F335}', '\u{1F340}', '\u{1F30D}', '\u{2615}', '\u{1F377}', '\u{1F37A}', '\u{1F363}', '\u{1F382}', '\u{1F951}'
];

let container = null;
let spiceSets = [];
let currentSetName = null;
let selectedSetName = null;
let spiceData = null;
let saveTimer = null;

export default {
    init(el) { container = el; },
    async show() {
        await loadData();
        render();
    },
    hide() {}
};

async function loadData() {
    try {
        const [sets, cur, spices] = await Promise.all([
            getSpiceSets(),
            getCurrentSpiceSet(),
            getSpices()
        ]);
        spiceSets = (sets || []).sort((a, b) => a.name.localeCompare(b.name));
        currentSetName = cur;
        spiceData = spices;
        if (!selectedSetName || !spiceSets.some(s => s.name === selectedSetName))
            selectedSetName = currentSetName || 'default';
    } catch (e) {
        console.warn('Spice sets load failed:', e);
    }
}

function getEmoji(s) {
    return s.emoji || DEFAULT_ICONS[s.name] || '';
}

function render() {
    if (!container) return;

    const selected = spiceSets.find(s => s.name === selectedSetName) || spiceSets[0];
    const emoji = selected ? getEmoji(selected) : '';
    const hasEmoji = !!emoji;
    const enabledSet = new Set(selected?.categories || []);

    const restoreScroll = snapScroll(container, ['.panel-list-items', '.view-body']);   // DOM-refresh hunt 2026-09-08
    container.innerHTML = `
        ${renderSectionTabs(PERSONA_TABS, 'spices', helpPills('Spices', { video: 'pu0dauGBhgY', doc: 'SPICE.md', inline: true }))}
        <div class="two-panel">
            ${renderPanelList({
                title: 'Spice Sets',
                listClass: 'pl-stacked',
                items: spiceSets,
                selectedId: selectedSetName,
                idKey: 'name',
                renderItem: s => `<span class="ts-item-name">${getEmoji(s) ? escapeHtml(getEmoji(s)) + ' ' : ''}${escapeHtml(s.name)}</span><span class="ts-item-count">${s.category_count}</span>`,
                addTitle: 'Save current as new',
                extraHeader: '<button class="btn-sm" id="ss-import" title="Import spice set">\u2B07</button>',
                showDelete: true,
                deletable: true,
                deleteTitle: `Delete "${selectedSetName}"`,
            })}
            <div class="panel-right">
                <div class="view-header ts-header">
                    <div class="ts-header-left">
                        <div class="ts-emoji-wrap" id="ss-emoji-wrap">
                            <span class="ts-emoji-display${hasEmoji ? '' : ' empty'}" id="ss-emoji-btn" title="Click to pick emoji">${hasEmoji ? escapeHtml(emoji) : '\u{2795}'}</span>
                        </div>
                        <div class="ts-header-text">
                            <h2>${escapeHtml(selected?.name || 'None')}</h2>
                            <span class="view-subtitle">${enabledSet.size} categories \u00B7 <a href="#" id="ss-emoji-edit" class="ts-emoji-link">${hasEmoji ? 'change emoji' : 'add emoji'}</a></span>
                        </div>
                    </div>
                    <div class="view-header-actions">
                        ${selected?.name !== currentSetName ?
                            `<button class="btn-primary" id="ss-activate">Activate</button>` :
                            `<span class="badge badge-active">Active</span>`
                        }
                        <button class="btn-sm" id="ss-export">Export</button>
                    </div>
                </div>
                <div class="view-body view-scroll">
                    <div class="ss-actions-bar">
                        <button class="btn-sm" id="spice-add-cat">+ Category</button>
                        <button class="btn-sm" id="spice-reload" title="Reload spice pool from disk">Reload Pool</button>
                    </div>
                    <div class="spice-list" id="ss-categories">
                        ${renderCategories(enabledSet)}
                    </div>
                </div>
            </div>
        </div>
    `;
    restoreScroll();

    bindEvents();
}

function renderCategories(enabledSet) {
    if (!spiceData?.categories) return '<p class="text-muted" style="padding:20px">No categories available</p>';

    const cats = spiceData.categories;
    return Object.entries(cats).map(([name, cat]) => {
        const spices = cat.spices || [];
        const inSet = enabledSet.has(name);
        const catEmoji = escapeHtml(cat.emoji || '\u{1F9C2}');
        const safe = escapeHtml(name);     // the name lands in attributes and in text

        return `
            <details class="spice-cat" data-category="${safe}">
                <summary class="spice-cat-header">
                    <label class="ss-cat-check" onclick="event.stopPropagation()">
                        <input type="checkbox" data-action="toggle-cat-set" data-cat="${safe}" ${inSet ? 'checked' : ''}>
                    </label>
                    <span class="spice-cat-icon" data-action="cat-emoji" data-cat="${safe}" title="Change emoji" style="cursor:pointer">${catEmoji}</span>
                    <div class="spice-cat-info">
                        <span class="spice-cat-name">${safe} <span class="spice-cat-count">(${spices.length})</span></span>
                        ${cat.description ? `<span class="spice-cat-desc">${escapeHtml(cat.description)}</span>` : ''}
                    </div>
                </summary>
                <div class="spice-cat-body">
                    <div class="spice-cat-inner">
                        <div class="spice-cat-actions">
                            <button class="btn-sm" data-action="add-spice" data-cat="${safe}">+ Spice</button>
                            <button class="btn-icon" data-action="rename-cat" data-cat="${safe}" title="Rename">&#x270F;</button>
                            <button class="btn-icon danger" data-action="delete-cat" data-cat="${safe}" title="Delete category">&times;</button>
                        </div>
                        ${spices.length === 0 ? '<div class="text-muted" style="padding:8px;font-size:var(--font-sm)">Empty \u2014 add a spice above</div>' :
                        spices.map((text, i) => `
                            <div class="spice-item">
                                <span class="spice-text">${escapeHtml(text)}</span>
                                <div class="spice-item-actions">
                                    <button class="btn-icon" data-action="edit-spice" data-cat="${safe}" data-idx="${i}" title="Edit">&#x270E;</button>
                                    <button class="btn-icon danger" data-action="delete-spice" data-cat="${safe}" data-idx="${i}" title="Delete">&times;</button>
                                </div>
                            </div>
                        `).join('')}
                    </div>
                </div>
            </details>
        `;
    }).join('');
}

function showEmojiPicker() {
    const selected = spiceSets.find(s => s.name === selectedSetName);
    if (!selected) return;
    container.querySelector('.ts-emoji-picker')?.remove();
    const wrap = container.querySelector('#ss-emoji-wrap');
    if (!wrap) return;

    const picker = document.createElement('div');
    picker.className = 'ts-emoji-picker';
    picker.innerHTML = `
        <div class="ts-emoji-grid">
            ${EMOJI_GRID.map(e => `<button class="ts-emoji-opt" data-emoji="${e}">${e}</button>`).join('')}
        </div>
        <div class="ts-emoji-picker-footer">
            <button class="ts-emoji-clear" id="ss-emoji-clear">\u{2715} Remove</button>
        </div>
    `;
    wrap.appendChild(picker);

    picker.querySelectorAll('.ts-emoji-opt').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            try {
                await setSpiceSetEmoji(selectedSetName, btn.dataset.emoji);
                selected.emoji = btn.dataset.emoji;
            } catch (err) { ui.showToast(`Couldn't save emoji. ${errWords(err, 'Try again.')}`, 'error'); }
            render();
        });
    });

    picker.querySelector('#ss-emoji-clear')?.addEventListener('click', async (e) => {
        e.stopPropagation();
        try {
            await setSpiceSetEmoji(selectedSetName, '');
            selected.emoji = '';
        } catch (err) { ui.showToast(`Couldn't save emoji. ${errWords(err, 'Try again.')}`, 'error'); }
        render();
    });

    const close = (e) => {
        if (!picker.contains(e.target) && e.target !== container.querySelector('#ss-emoji-btn')) {
            picker.remove();
            document.removeEventListener('click', close);
        }
    };
    setTimeout(() => document.addEventListener('click', close), 0);
}

function bindEvents() {
    bindSectionTabs(container);

    // Set list selection
    bindPanelList(container, {
        onSelect: (name) => { selectedSetName = name; render(); },
        onAdd: async () => {
            const name = prompt('New spice set name:');
            if (!name?.trim()) return;
            const categories = collectEnabledCategories();
            try {
                await saveCustomSpiceSet(name.trim(), categories);
                ui.showToast(`Created: ${name.trim()}`, 'success');
                selectedSetName = name.trim();
                await loadData();
                render();
            } catch (e) { ui.showToast(e.message || 'Failed', 'error'); }
        },
        onDelete: async () => {
            if (!confirm(`Delete spice set "${selectedSetName}"?`)) return;
            try {
                await deleteSpiceSet(selectedSetName);
                ui.showToast(`Deleted: ${selectedSetName}`, 'success');
                selectedSetName = 'default';
                await loadData();
                render();
            } catch (e) { ui.showToast(`Couldn't delete. ${errWords(e, 'Try again.')}`, 'error'); }
        },
    });

    // Emoji picker
    container.querySelector('#ss-emoji-btn')?.addEventListener('click', (e) => { e.stopPropagation(); showEmojiPicker(); });
    container.querySelector('#ss-emoji-edit')?.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); showEmojiPicker(); });

    // Activate
    container.querySelector('#ss-activate')?.addEventListener('click', async () => {
        try {
            await activateSpiceSet(selectedSetName);
            currentSetName = selectedSetName;
            ui.showToast(`Activated: ${selectedSetName}`, 'success');
            updateScene();
            render();
        } catch (e) { ui.showToast(`Couldn't activate. ${errWords(e, 'Try again.')}`, 'error'); }
    });

    // Export
    container.querySelector('#ss-export')?.addEventListener('click', () => {
        const selected = spiceSets.find(s => s.name === selectedSetName);
        if (!selected || !spiceData?.categories) return;

        // Build category data — only the checked categories, with their spices + emoji
        const enabledSet = new Set(selected.categories || []);
        const categories = {};
        for (const [catName, cat] of Object.entries(spiceData.categories)) {
            if (enabledSet.has(catName)) {
                categories[catName] = {
                    spices: cat.spices || [],
                    emoji: cat.emoji || '',
                    description: cat.description || '',
                };
            }
        }

        showExportDialog({
            type: 'Spice Set',
            name: selectedSetName,
            filename: `${selectedSetName}.spiceset.json`,
            data: {
                sapphire_export: true,
                type: 'spice_set',
                version: 1,
                name: selectedSetName,
                emoji: selected.emoji || '',
                categories,
            },
        });
    });

    // Import
    container.querySelector('#ss-import')?.addEventListener('click', () => {
        showImportDialog({
            type: 'Spice Set',
            overwrites: [
                { key: 'spices', label: 'Overwrite existing categories with imported spices' },
            ],
            existingNames: spiceSets.map(s => s.name),
            validate: (d) => {
                if (d.sapphire_export && d.type === 'spice_set' && d.categories) return null;
                if (d.categories && typeof d.categories === 'object') return null;
                return 'Invalid spice set format: needs categories';
            },
            getName: (d) => d.name || 'imported',
            onImport: async (data, { name, overwrites }) => {
                const overwrite = overwrites.spices || false;
                const importedCats = data.categories || {};
                const catNames = [];

                // Every NEW name is checked before anything changes: the import
                // rewrites the pool category by category and saves the set last,
                // so a name the server refuses half way left the job half done.
                const bad = [];
                const why = !spiceSets.some(s => s.name === name) && nameProblem(name);
                if (why) bad.push(`the set name "${name}" ${why}`);
                for (const catName of Object.keys(importedCats)) {
                    const w = !spiceData?.categories?.[catName] && nameProblem(catName);
                    if (w) bad.push(`the category "${catName}" ${w}`);
                }
                if (bad.length) throw new Error(`nothing was imported, because ${bad.join(', and ')}. Change it in the file and import again.`);

                // Import each category's spices into the pool
                for (const [catName, catData] of Object.entries(importedCats)) {
                    const existing = spiceData?.categories?.[catName];
                    if (existing && !overwrite) {
                        // Category exists, keep existing spices, just include in set
                        catNames.push(catName);
                        continue;
                    }

                    if (!existing) {
                        // Create the category
                        await addCategory(catName);
                    }

                    // Set emoji if provided
                    if (catData.emoji) {
                        await setCategoryEmoji(catName, catData.emoji);
                    }

                    // Add spices (replace if overwrite, skip if exists). New ones
                    // go in FIRST: if one is refused the import stops with the old
                    // spices still there (deleting first left the category empty).
                    if (overwrite || !existing) {
                        for (const spiceText of (catData.spices || [])) {
                            await addSpice(catName, spiceText);
                        }
                    }

                    if (overwrite && existing) {
                        // The old ones sit at the front (adds append); reverse
                        // order keeps their indices stable.
                        for (let i = (existing.spices?.length || 0) - 1; i >= 0; i--) {
                            await deleteSpice(catName, i);
                        }
                    }

                    catNames.push(catName);
                }

                // Create the spice set with these categories
                await saveCustomSpiceSet(name, catNames);
                if (data.emoji) {
                    try { await setSpiceSetEmoji(name, data.emoji); } catch {}
                }
                selectedSetName = name;

                const skipped = Object.keys(importedCats).length - catNames.length;
                const parts = [`${catNames.length} categories`];
                if (skipped > 0) parts.push(`${skipped} skipped`);
                ui.showToast(`Imported: ${name} \u2014 ${parts.join(', ')}`, 'success');
            },
            onDone: async () => {
                await loadData();
                render();
            },
        });
    });

    // Category set membership checkboxes
    container.querySelectorAll('[data-action="toggle-cat-set"]').forEach(cb => {
        cb.addEventListener('change', () => debouncedSaveSet());
    });

    // Spice content management (add cat, reload, CRUD)
    container.querySelector('#spice-add-cat')?.addEventListener('click', async () => {
        const name = prompt('New category name:');
        if (!name?.trim()) return;
        try {
            await addCategory(name.trim());
            ui.showToast(`Created: ${name.trim()}`, 'success');
            await loadData();
            render();
        } catch (e) { ui.showToast(e.message || 'Failed', 'error'); }
    });

    container.querySelector('#spice-reload')?.addEventListener('click', async () => {
        try {
            await reloadSpices();
            ui.showToast('Reloaded from disk', 'success');
            await loadData();
            render();
        } catch (e) { ui.showToast('Reload failed', 'error'); }
    });

    // Event delegation for spice CRUD actions
    container.querySelector('#ss-categories')?.addEventListener('click', handleSpiceAction);
}

async function handleSpiceAction(e) {
    const btn = e.target.closest('[data-action]');
    if (!btn || btn.dataset.action === 'toggle-cat-set') return;

    const action = btn.dataset.action;
    const cat = btn.dataset.cat;
    const idx = btn.dataset.idx !== undefined ? parseInt(btn.dataset.idx) : null;

    if (action === 'cat-emoji') {
        e.stopPropagation(); // Don't toggle the details accordion
        showCatEmojiPicker(btn, cat);
        return;
    }

    try {
        if (action === 'add-spice') {
            const text = prompt(`Add spice to "${cat}":`);
            if (!text?.trim()) return;
            await addSpice(cat, text.trim());
            ui.showToast('Added', 'success');
        } else if (action === 'edit-spice') {
            const current = spiceData.categories[cat]?.spices?.[idx] || '';
            const text = prompt('Edit spice:', current);
            if (text === null || text === current) return;
            await updateSpice(cat, idx, text);
            ui.showToast('Updated', 'success');
        } else if (action === 'delete-spice') {
            if (!confirm('Delete this spice?')) return;
            await deleteSpice(cat, idx);
            ui.showToast('Deleted', 'success');
        } else if (action === 'rename-cat') {
            const newName = prompt(`Rename "${cat}" to:`);
            if (!newName?.trim() || newName.trim() === cat) return;
            await renameCategory(cat, newName.trim());
            ui.showToast(`Renamed to ${newName.trim()}`, 'success');
        } else if (action === 'delete-cat') {
            if (!confirm(`Delete category "${cat}" and all its spices?`)) return;
            await deleteCategory(cat);
            ui.showToast(`Deleted: ${cat}`, 'success');
        } else {
            return;
        }
        await loadData();
        render();
    } catch (e) {
        ui.showToast(e.message || 'Failed', 'error');
    }
}

function collectEnabledCategories() {
    const cats = [];
    container.querySelectorAll('[data-action="toggle-cat-set"]:checked').forEach(cb => {
        cats.push(cb.dataset.cat);
    });
    return cats;
}

function debouncedSaveSet() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
        const categories = collectEnabledCategories();
        try {
            await saveCustomSpiceSet(selectedSetName, categories);
            // Update local data
            const s = spiceSets.find(s => s.name === selectedSetName);
            if (s) { s.categories = categories; s.category_count = categories.length; }
            // Update count in left panel
            const countEl = container.querySelector(`.panel-list-item.active .ts-item-count`);
            if (countEl) countEl.textContent = categories.length;
            // Update subtitle
            const subtitle = container.querySelector('.view-subtitle');
            if (subtitle) subtitle.innerHTML = subtitle.innerHTML.replace(/\d+ categories/, `${categories.length} categories`);
        } catch (e) {
            ui.showToast(`Couldn't save the spice set. ${errWords(e, 'Try again.')}`, 'error');
        }
    }, 300);
}

const CAT_EMOJI_GRID = [
    '\u{1F9C2}', '\u{1F336}\u{FE0F}', '\u{1F525}', '\u{2728}', '\u{1F60E}', '\u{1F3AD}', '\u{1F4AC}', '\u{1F9E0}',
    '\u{2764}\u{FE0F}', '\u{1F4A1}', '\u{1F3B5}', '\u{1F30C}', '\u{26A1}', '\u{1F48E}', '\u{1F52E}', '\u{1F31F}',
    '\u{1F308}', '\u{1F335}', '\u{1F43A}', '\u{1F680}', '\u{1F3AF}', '\u{1F4DA}', '\u{2615}', '\u{1F47E}',
];

function showCatEmojiPicker(anchor, catName) {
    // Remove any existing picker
    document.querySelector('.cat-emoji-picker')?.remove();

    const picker = document.createElement('div');
    picker.className = 'cat-emoji-picker ts-emoji-picker';
    picker.style.position = 'absolute';
    picker.style.zIndex = '10001';
    picker.innerHTML = `
        <div class="ts-emoji-grid">
            ${CAT_EMOJI_GRID.map(e => `<button class="ts-emoji-opt" data-emoji="${e}">${e}</button>`).join('')}
        </div>
    `;

    // Position near the anchor
    const rect = anchor.getBoundingClientRect();
    picker.style.left = rect.left + 'px';
    picker.style.top = (rect.bottom + 4) + 'px';
    document.body.appendChild(picker);

    picker.querySelectorAll('.ts-emoji-opt').forEach(btn => {
        btn.addEventListener('click', async (e) => {
            e.stopPropagation();
            try {
                await setCategoryEmoji(catName, btn.dataset.emoji);
                ui.showToast(`Emoji set for ${catName}`, 'success');
                await loadData();
                render();
            } catch (err) { ui.showToast(errWords(err), 'error'); }
            picker.remove();
        });
    });

    const close = (e) => {
        if (!picker.contains(e.target)) {
            picker.remove();
            document.removeEventListener('click', close);
        }
    };
    setTimeout(() => document.addEventListener('click', close), 0);
}

function escapeHtml(str) {
    return quoteSafe(String(str ?? ''));     // quote-safe: names land inside attributes too
}

// The server's rule for a NEW set or category name (core/routes/content.py
// _spice_name and _addressable), in the words the import dialog shows.
function nameProblem(n) {
    if (typeof n !== 'string' || !n.trim()) return 'is empty';
    if (n.trim().startsWith('_')) return 'starts with an underscore';
    if (n.includes('/')) return 'has a slash in it';
    if (n === '.' || n === '..') return 'is only dots';
    if (/[\u0000-\u001f]/.test(n)) return 'has a tab or a line break in it';
    if (n.length > 120) return 'is longer than 120 characters';
    return null;
}
