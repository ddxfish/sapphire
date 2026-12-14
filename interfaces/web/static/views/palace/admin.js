// views/palace/admin.js - Mind › Settings (view id `admin`): every Mind
// Palace knob and the operator console, on sub-tabs — General · Librarian ·
// Recall · Maintenance · Debug (one Settings tab with tabs inside; Krem
// 2026-11-02: the knobs used to sit split between a modal here and a page
// under System › Settings that nobody found). The forms render plugin.json
// fields through the shared renderer; the manifest's settingsUI is null, so
// this page is their only home. Operator surfaces live HERE — Self keeps
// only the resident's surfaces (status line, Upcoming card). Scope-aware
// like every palace tab; the knobs are install-wide and every save is a
// per-key merge, so no surface clobbers another.
import { renderSectionHeader, bindSectionHeader } from '../../shared/section-header.js';
import { helpPills } from '../../features/video-link.js';
import { renderScopeSidebar, bindScopeSidebar } from '../../shared/scope-sidebar.js';
import { listScopes } from '../../shared/scope-api.js';
import { csrfHeaders, escHtml, escAttr, timeAgo, scopeForChatTab } from '../../shared/mind-common.js';
import { setupModalClose, showConfirm } from '../../shared/modal.js';
import * as ui from '../../ui.js';
import { PALACE_TABS, refreshPalaceTabs, SCOPE_ENDPOINT, palaceGet, palaceSend, describeScopeForDelete, rememberMindScope, recallMindScope } from './common.js';
import { wordsOf } from '../../shared/fetch.js';

const SCOPE_KEY = 'memory_scope';

// Sub-tabs, Librarian first (the page people come here for). A form draws
// the plugin.json fields whose manifest `tab` it claims; the five pass
// toggles stay on the Librarian cards (their home); `experimental` fields
// (importance, untested) have no UI door at all.
const SUBS = [
    { key: 'librarian', label: '\u{1F9F9} Librarian', tabs: ['Librarian'] },
    { key: 'general', label: '\u2699\uFE0F General', tabs: ['General', 'Memories', 'Import'] },
    { key: 'recall', label: '\u{1F50E} Recall', tabs: ['Search', 'Importance'] },
    { key: 'maintenance', label: '\u{1F6E0} Maintenance' },
    { key: 'debug', label: '\u{1F52C} Debug' },
];
const SUB_KEY = 'palace_settings_sub';
const FORM_HEADS = {
    general: ['\u2699\uFE0F General', 'install-wide · her date stamps, the Import tab'],
    librarian: ['\u2699\uFE0F Librarian settings', 'install-wide · caps, nightly schedule, drain, standing note'],
    recall: ['\u{1F50E} Recall', 'install-wide · what waking and search pull in'],
};

// The librarian pipeline, in nightly order. Toggle = "part of the nightly
// recipe"; a Run click is explicit human intent and always works (Krem
// ruling, 2026-07-16).
// Each pass carries its help card (the ? modal): a plain paragraph plus
// Input → Processing → Output and the exact tools she holds. Written at
// grade 10-12 reading level on purpose — same facts, easier read (Krem's
// ruling 2026-07-19; the librarian is novel AND complex).
const PASSES = [
    { key: 'link', icon: '\u{1F517}', title: 'Link',
      blurb: 'Connect memories to the existing people, places, and things they name.',
      help: {
          about: 'Connects memories to the people, places, and things they mention. These links are the paths her recall follows — one memory pulls in the ones connected to it.',
          input: 'Memories that name something the system could not match on its own, plus a list of the people and things she already knows.',
          processing: 'She decides which person or thing each memory is really about. Names must match something that already exists — linking never creates a new entry. Unknown names get a note instead of a guess.',
          output: 'Links between memories and what they mention. "No link needed" is a recorded answer too.',
          tools: ['set_links — one call covers every memory in the message'],
      },
      actions: [
          { label: '▶ Run now', run: { what: 'all', pass: 'link' } },
          { label: '⚠ Run ALL (drain queue)…', drain: { what: 'all', pass: 'link' } },
      ] },
    { key: 'dedup', icon: '\u{1F46F}', title: 'Dedup',
      blurb: 'Fold measured near-duplicates — similarity-gated in code, reversible.',
      help: {
          about: 'Folds memories that record the same thing twice. Code finds the lookalikes first, by measuring how similar the stored memories are. She only answers one question per group: same thing, or actually different?',
          input: 'Groups of near-identical memories. Every pair in a group already passed the similarity bar before she sees it.',
          processing: 'For each group she makes one call: merge it, or keep it separate. Code re-checks the math before any merge goes through. Favorites and core memories refuse to merge. By default her rewording is ignored — the longest original text survives word for word. A group she never rules on stays in the queue — silence is not a verdict.',
          output: 'Each merged group becomes one memory that keeps the earliest date. The originals are hidden, not deleted, and can be brought back. A group kept separate is marked as checked. Memories the scan found no lookalikes for are marked checked without her.',
          tools: ['merge_memories(ids) — the same thing twice',
                  'keep_separate(ids) — similar, not the same',
                  'Dry-run scan (button below) — the same finder, no AI, no marks'],
      },
      actions: [
          { label: '▶ Run now', run: { what: 'all', pass: 'dedup' } },
          { label: '⚠ Run ALL (drain queue)…', drain: { what: 'all', pass: 'dedup' } },
          { label: '🔍 Dry-run scan (no model)', preview: 'dedup' },
          { label: 'Reopen dedup verdicts', maint: 'reopen_dedup' },
      ] },
    { key: 'sort', icon: '\u{1F9F9}', title: 'Sort',
      blurb: 'The review charter: mark, split, promote, retire — oldest first.',
      help: {
          about: 'The review pass. She reads her oldest unreviewed memories and picks one action for each: keep it, split it, promote it, or retire it.',
          input: 'A batch of raw memories, oldest first, full text, plus her review charter ("be gentle with the early ones").',
          processing: 'One action per memory. Code blocks her from retiring favorites and core memories. Importance ratings only count when the Importance feature is turned on.',
          output: 'Each memory gets marked as reviewed. Splits, promotions, and retirements are all soft and reversible, and every action lands in the Ledger.',
          tools: ['mark_processed(id, importance?, favorite?) — fine as it is (the default)',
                  'atomize_memory(id, parts) — split a tangled entry',
                  'promote_memory(id, entity) — copy onto a person/place/thing card',
                  'prune_memory(id, reason) — soft retire, reversible'],
      },
      actions: [
          { label: '▶ Run now (whole scope)', run: { what: 'all', pass: 'sort' } },
          { label: '⚠ Run ALL (drain queue)…', drain: { what: 'all', pass: 'sort' } },
      ] },
    { key: 'self', icon: '\u{1FA9E}', title: 'Self',
      blurb: 'She tends her own self sheet, then takes one final look to verify.',
      help: {
          about: 'Her self-sheet hour, last in the night so the sort pass\'s promotions have already landed. She reads her own sheet, updates what has drifted, then gets the updated sheet back for one final check before the night ends.',
          input: 'Her live self sheet — identity, values, projects, relationships, voice, handles, origin — shown in full.',
          processing: 'Two rounds. First she tends: update the sections that no longer read true; a good section needs no call. Then she verifies: the updated sheet comes back, and she can still fix it. Code folds duplicate lines, and the wake-tools section can never be written.',
          output: 'An updated sheet. Every edit saves the old version into the sheet\'s history, so nothing is ever lost.',
          tools: ['update_self(section, content) — rewrite one section whole',
                  'search_memory / get_recent_memories / read_self — check a line against her actual memories before rewriting it',
                  'save_memory — the compression outflow: a line cut from the sheet lands as a memory instead of vanishing'],
      },
      actions: [
          { label: '▶ Run now', run: { what: 'all', pass: 'self' } },
      ] },
];

// Non-librarian grid boxes. Every action is an UPDATE on metadata — memory
// content is never touched; only the Danger box deletes, behind a typed
// confirm that the server re-checks.
const OPS = [
    // The librarian's dates pass is retired (2026-12): it tried to decide from
    // a memory's words whether it was a plan and for when. What is coming up is
    // the calendar's. What is left here never used a model.
    { key: 'dates', icon: '\u{1F5D3}', title: 'Dates',
      blurb: 'Dates a memory\'s words clearly name are stamped by built-in rules when it is saved, so a search by date finds it. The librarian no longer reads memories for dates: what is coming up is the Calendar\'s. Her Self page still lists a plan she dated herself and recurring days.',
      actions: [
          { label: 'Redate all (built-in rules)', maint: 'redate_regex' },
          { label: '✂ Strip date stamps…', maint: 'strip_stamps' },
      ] },
    { key: 'migration', icon: '\u{1F4E6}', title: 'Migration',
      blurb: 'Bringing Memory (legacy) across has one door, the Import tab, with its counts. Knowledge becomes Library documents by itself a few seconds after boot. Here: rebuild derived metadata.',
      actions: [
          { label: 'Open the Import tab', go: 'import' },
          { label: 'Generate missing metadata', maint: 'generate_metadata' },
      ] },
    { key: 'rescue', icon: '\u{1F6DF}', title: 'Rescue',
      blurb: 'Undo what the librarian wrote. Content untouched, reversible by design.',
      actions: [
          { label: 'Reset importance ratings', maint: 'reset_importance' },
          { label: 'Restore retired memories', maint: 'restore_retired' },
      ] },
    { key: 'danger', icon: '☠️', title: 'Danger zone', danger: true,
      blurb: 'Typed confirmation required, double-checked server-side. Memory (legacy) is a separate system, never touched.',
      actions: [
          { label: '⚠ Delete ALL memories in scope', maint: 'wipe_scope', danger: true },
          { label: '🧹 Clear ledger history', maint: 'clear_ledger', danger: true },
          { label: '📅 Wipe ALL dates (for rebuild)', maint: 'wipe_dates', danger: true },
          { label: '⚠ Clear ONE tab: Memories', maint: 'clear_layer', layer: 'events', danger: true },
          { label: '⚠ Clear ONE tab: Self', maint: 'clear_layer', layer: 'self', danger: true },
          { label: '⚠ Clear ONE tab: Entities', maint: 'clear_layer', layer: 'entities', danger: true },
          { label: '⚠ Clear ONE tab: Goals', maint: 'clear_layer', layer: 'goals', danger: true },
          { label: '⚠ Clear ONE tab: Daily', maint: 'clear_layer', layer: 'daily', danger: true },
          { label: '⚠ Clear ONE tab: Knowledge (incl. Library files)', maint: 'clear_layer', layer: 'knowledge', danger: true },
      ] },
];

// Per-action gates: `confirm` = ok/cancel dialog; `prompt` = the user must
// TYPE the scope name (destructive tier). Actions with neither run directly.
const MAINT = {
    reset_importance: {
        confirm: s => `Reset importance ratings in scope '${s}'?\n\n` +
            'All ratings return to unrated; favorites and permanent goals return to 0.95. ' +
            'No memory content is touched.',
    },
    restore_retired: {
        confirm: s => `Restore all retired memories in scope '${s}'?\n\n` +
            'Every librarian-pruned memory returns to her recall. Atomize/merge ' +
            'retirements are kept — their content lives on in derived entries.',
    },
    generate_metadata: {},
    clear_ledger: {
        prompt: s => `⚠ PERMANENTLY DELETE the ledger history for scope '${s}'.\n\n` +
            'Every recorded change (who did what, when, before/after diffs) is ' +
            'erased — memories themselves are untouched. The clearing is ' +
            'recorded as the first row of the fresh ledger, so she can see it ' +
            'happened.\n\n' +
            `Type the scope name ('${s}') to confirm:`,
    },
    clear_layer: {
        prompt: s => `⚠ PERMANENTLY DELETE one tab's data in scope '${s}' — ` +
            'just that tab, the rest of the scope stays.\n\n' +
            'Knowledge also deletes the scope\'s Library documents and their ' +
            'files. Other scopes and Memory (legacy) are never touched.\n\n' +
            `Type the scope name ('${s}') to confirm:`,
    },
    redate_regex: {
        confirm: s => `Re-run the built-in date rules over scope '${s}'?\n\n` +
            'Every memory is re-dated against its own saved date. Dates the ' +
            'librarian resolved are kept. Memory content is never touched.',
    },
    reopen_dedup: {
        confirm: s => `Reopen every dedup verdict in scope '${s}'?\n\n` +
            'Every memory marked as duplicate-checked goes back into the dedup ' +
            'queue, so the next pass rescans it all. Use after a pass ran under ' +
            'the wrong model. Merges are not undone (Restore retired covers ' +
            'those). Memory content is never touched.',
    },
    strip_stamps: {
        preview: (s, r) => `Strip her date stamps in scope '${s}'?\n\n` +
            `${r.stripped} memories open with a date within two weeks of their ` +
            'save day — the day she last saw, not the day she wrote (chats span ' +
            `days). The date comes off the text; the save time carries the day. ` +
            `${r.stale} are early by a day or more, ${r.same_day} match the save day.` +
            (r.kept_anniversary ? `\n${r.kept_anniversary} kept: an anniversary depends on the stamp.` : '') +
            (r.private ? `\n${r.private} private memories left alone.` : '') +
            '\n\nRecorded in the ledger — the ↶ on the run row puts the words back.',
    },
    wipe_scope: {
        prompt: s => `⚠ PERMANENTLY DELETE all Mind Palace data in scope '${s}' — ` +
            'memories, entities, connections, goals, self sheet, AND the ' +
            'scope\'s Library (documents + their files)?\n\n' +
            'Memory (legacy) is a separate system and is never touched.\n\n' +
            'Type the scope name to confirm:',
    },
    wipe_dates: {
        prompt: s => `⚠ WIPE every derived date in scope '${s}' — regex-dated, ` +
            'librarian-resolved, hand-set via set_event_dates, and recurring ' +
            'dates all go. Memory content is never touched.\n\n' +
            'Use for a full date rebuild: wipe, then "Redate all (built-in ' +
            'rules)" for the floor, then the librarian model or nightly for ' +
            'refinement.\n\n' +
            `Type the scope name ('${s}') to confirm:`,
    },
};

let container = null;
let scope = 'default';
let scopes = [];
let settings = {};
let schema = [];
let sub = 'librarian';
let _libTimer = null;
let _libGen = 0;

export default {
    init(el) { container = el; },
    async show() {
        await refreshPalaceTabs();
        if (window._mindScope) { scope = window._mindScope; delete window._mindScope; }
        else { const s = recallMindScope() || await scopeForChatTab(SCOPE_KEY); if (s) scope = s; }
        delete window._mindTab;
        scopes = await listScopes(SCOPE_ENDPOINT);
        if (scope !== 'default' && !scopes.some(x => x.name === scope)) scope = 'default';
        rememberMindScope(scope);
        await loadSettings();
        // #admin/<sub> deep links (Self's Settings button) win; else the last page.
        const want = location.hash.split('/')[1] || _rememberedSub();
        sub = SUBS.some(s => s.key === want) ? want : 'librarian';
        render();
    },
    hide() { clearTimeout(_libTimer); }
};

function _rememberedSub() {
    try { return localStorage.getItem(SUB_KEY) || ''; } catch { return ''; }
}

function content() { return container?.querySelector('#pal-admin-content'); }

async function loadSettings() {
    // Values and the schema together: the forms render plugin.json fields
    // (every one of them — the manifest's settingsUI is null, this page is
    // their only home).
    try {
        const [s, p] = await Promise.all([
            fetch('/api/webui/plugins/mindpalace/settings', { credentials: 'same-origin' }).then(r => r.json()),
            fetch('/api/webui/plugins', { credentials: 'same-origin' }).then(r => r.json()),
        ]);
        settings = s.settings || {};
        schema = (p.plugins || []).find(x => x.name === 'mindpalace')?.settings_schema || [];
    } catch { settings = settings || {}; }
}

async function savePluginSettings(patch) {
    // PUT is a per-key merge server-side — a partial patch can't clobber
    // keys owned by other surfaces.
    const r = await fetch('/api/webui/plugins/mindpalace/settings', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: csrfHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ settings: patch }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(wordsOf(data, r.status));
    settings = data.settings || { ...settings, ...patch };
}

function render() {
    if (!container) return;
    container.innerHTML = `
        ${renderSectionHeader({ tabs: PALACE_TABS, active: 'admin', help: helpPills('Settings', { doc: 'MEMORY.md', inline: true }),
            status: '\u2699\uFE0F Mind Palace — settings and the operator console. The knobs are install-wide; Librarian, Maintenance and Debug work the scope on the left. Nothing here edits memory content except ✂ Strip date stamps (previewed, undoable from the Ledger); only the Danger box deletes.',
            rows: [{ cls: 'pal-subtabs', html: SUBS.map(s => `<button class="ui-pill${s.key === sub ? ' ui-pill-on' : ''}" data-sub="${s.key}">${s.label}</button>`).join('') }] })}
        <div class="two-panel">
            ${renderScopeSidebar(scopes, scope)}
            <div class="panel-right">
                <div class="view-body view-scroll" id="pal-admin-content"></div>
            </div>
        </div>`;
    bindSectionHeader(container);
    container.querySelectorAll('[data-sub]').forEach(b => b.addEventListener('click', () => {
        if (b.dataset.sub === sub) return;
        sub = b.dataset.sub;
        try { localStorage.setItem(SUB_KEY, sub); } catch {}
        history.replaceState(null, '', `#admin/${sub}`);
        render();
    }));
    bindScopeSidebar(container, {
        describeScope: describeScopeForDelete,
        onScopeChange: (s) => { scope = s; rememberMindScope(s); render(); },
        onChanged: async (s) => { scope = s || 'default'; rememberMindScope(scope); scopes = await listScopes(SCOPE_ENDPOINT); render(); },
    });
    renderConsole();
}

function passEnabled(key) {
    return settings[`librarian_pass_${key}`] !== false;
}

function nightlySummary() {
    if (!settings.librarian_nightly_enabled) return 'Nightly round: off — passes run only when you click Run.';
    const t = settings.librarian_nightly_time || '03:30';
    const skipped = PASSES.filter(p => !passEnabled(p.key)).map(p => p.title.toLowerCase());
    return `Nightly round: on · ${t} · scopes opt in on their Self pages (Resident strip)`
        + (skipped.length ? ` · skipping ${skipped.join(', ')}` : '');
}

function actionsDropdown(spec, libDisabled) {
    return `
        <details class="dash-action-dropdown ui-card-bottom">
            <summary><span>Actions</span><span class="chev">▾</span></summary>
            <div class="dash-action-dropdown-menu">
                ${spec.actions.map((a, i) => `
                    <button data-card="${escAttr(spec.key)}" data-idx="${i}"
                        ${a.run && libDisabled ? 'disabled title="Turn on Librarian (BETA) in the settings below"' : ''}
                        ${a.danger ? 'style="color:var(--error,#f44)"' : ''}>${escHtml(a.label)}</button>`).join('')}
            </div>
        </details>`;
}

function capsLine(key) {
    // The caps that govern this pass, inline — glanceable, click to adjust.
    const s = settings || {};
    const bits = key === 'self'
        ? [`${s.librarian_max_passes_per_day ?? 3}/day`]   // batch/msg N/A: the sheet is the batch
        : [
            `batch ${s.librarian_batch_size ?? 20}`,
            `${s.librarian_items_per_message ?? 10}/msg`,
            `${s.librarian_max_passes_per_day ?? 3}/day`,
        ];
    if (key === 'dedup') {
        bits.push(`≥${s.librarian_merge_threshold ?? 0.9}`);
        bits.push(`rewrite ${s.librarian_merge_rewrite ? 'on' : 'off'}`);
    }
    if (key === 'sort' || key === 'dedup') {
        bits.push(`retire ≤${Math.round((s.librarian_retire_ratio ?? 0.25) * 100)}%/pass · ≤${s.librarian_retire_per_night ?? 30}/night`);
    }
    return bits.join(' · ');
}

async function charterModal(p) {
    // The charter modal (v2.1): per-SCOPE editable instructions for one
    // pass, the old ? prose collapsed on top, a live preview assembled
    // from real queue items, and a cap-free 5-item test run with an
    // after-action report re-rendered from the ledger.
    let data;
    try {
        data = await palaceGet(`librarian/charters?scope=${encodeURIComponent(scope)}`);
    } catch (e) { ui.showToast(e.message, 'error'); return; }
    const stages = (data.stages || []).filter(st => st.kind === p.key);
    if (!stages.length) { ui.showToast('No charter stages for this pass', 'error'); return; }
    const h = p.help || {};
    let cur = stages[0].key;

    document.querySelector('.mind-modal-overlay')?.remove();
    const overlay = document.createElement('div');
    overlay.className = 'pr-modal-overlay mind-modal-overlay';
    overlay.innerHTML = `
        <div class="pr-modal palace-ent-modal">
            <div class="pr-modal-header">
                <h3>${p.icon} ${escHtml(p.title)} — charter · scope '${escHtml(scope)}'</h3>
                <span style="display:flex;gap:8px;align-items:center">
                    <button class="mind-btn" id="pal-ch-save"
                        style="background:var(--trim);border-color:var(--trim);color:var(--bg)">Save</button>
                    <button class="mind-btn-sm mind-modal-close">✕</button>
                </span>
            </div>
            <div class="pr-modal-body view-scroll">
                <details style="margin-bottom:10px">
                    <summary style="cursor:pointer"><b>How this pass works</b></summary>
                    <p>${escHtml(h.about || '')}</p>
                    <p><b>Input</b> — ${escHtml(h.input || '')}</p>
                    <p><b>Processing</b> — ${escHtml(h.processing || '')}</p>
                    <p><b>Output</b> — ${escHtml(h.output || '')}</p>
                    <p style="margin-bottom:4px"><b>Tools she holds</b></p>
                    <ul style="margin-top:0">${(h.tools || []).map(t => `<li>${escHtml(t)}</li>`).join('')}</ul>
                    <p class="ui-meta-text" style="white-space:normal">Every pass runs as her. A session starts with her self sheet loaded, all of one night shares one chat, and every action is logged in the Ledger.</p>
                </details>
                ${stages.length > 1 ? `<div class="ui-row" style="margin-bottom:8px">${stages.map(st =>
                    `<button class="ui-pill" data-ch-tab="${escAttr(st.key)}">${escHtml(st.label)}</button>`).join('')}</div>` : ''}
                ${stages.map(st => `
                <div data-ch-pane="${escAttr(st.key)}" style="display:none">
                    <div class="ui-row" style="margin-bottom:4px">
                        <span class="ui-meta-text" style="white-space:normal">Her instructions for THIS scope. {slots} fill with real data each run — a dropped data slot is appended anyway, so she always gets the batch.</span>
                        <span class="ui-chip" data-ch-badge="${escAttr(st.key)}" style="margin-left:auto">${st.edited ? 'edited ●' : 'default'}</span>
                        <button class="mind-btn-sm" data-ch-restore="${escAttr(st.key)}" title="Reset the text to the shipped default (Save to apply)">Restore default</button>
                    </div>
                    <textarea data-ch-text="${escAttr(st.key)}" rows="14" spellcheck="false"
                        style="width:100%;font-family:var(--font-mono,monospace);font-size:12px">${escHtml(st.text)}</textarea>
                </div>`).join('')}
                <div class="ui-row" style="margin:10px 0 4px">
                    <b>Preview — tonight's message, real data</b>
                    <button class="mind-btn-sm" id="pal-ch-preview" style="margin-left:auto" title="Renders the SAVED charter — Save first to preview edits">↻ Preview</button>
                </div>
                <pre id="pal-ch-prevout" class="pal-peek-out" style="max-height:260px;overflow:auto" hidden></pre>
                <div class="ui-row" style="margin:10px 0 4px">
                    <button class="mind-btn" id="pal-ch-test" title="Runs this pass on 5 real items in this scope — no daily-cap spend">▶ Test run — 5 items, this scope</button>
                    <span class="ui-meta-text" id="pal-ch-teststate" style="white-space:normal"></span>
                </div>
                <div id="pal-ch-report" class="ui-card-body" style="white-space:pre-wrap"></div>
            </div>
        </div>`;
    document.body.appendChild(overlay);
    const close = () => overlay.remove();
    overlay.querySelector('.mind-modal-close').addEventListener('click', close);
    setupModalClose(overlay, close);

    const selectStage = (key) => {
        cur = key;
        overlay.querySelectorAll('[data-ch-tab]').forEach(b =>
            b.classList.toggle('ui-pill-on', b.dataset.chTab === key));
        overlay.querySelectorAll('[data-ch-pane]').forEach(d =>
            d.style.display = d.dataset.chPane === key ? '' : 'none');
    };
    overlay.querySelectorAll('[data-ch-tab]').forEach(b =>
        b.addEventListener('click', () => selectStage(b.dataset.chTab)));
    selectStage(cur);

    overlay.querySelectorAll('[data-ch-restore]').forEach(b =>
        b.addEventListener('click', () => {
            const st = stages.find(x => x.key === b.dataset.chRestore);
            const ta = overlay.querySelector(`[data-ch-text="${b.dataset.chRestore}"]`);
            if (st && ta) ta.value = st.default_text;
        }));

    overlay.querySelector('#pal-ch-save').addEventListener('click', async () => {
        try {
            let saved = 0;
            for (const st of stages) {
                const ta = overlay.querySelector(`[data-ch-text="${st.key}"]`);
                if (!ta) continue;
                // Text identical to the shipped default = no override.
                const out = ta.value.trim() === st.default_text.trim() ? '' : ta.value;
                const was = st.edited ? st.text : '';
                if (out.trim() === was.trim()) continue;   // unchanged
                const r = await palaceSend('librarian/charter', 'PUT',
                    { scope, stage: st.key, text: out });
                st.edited = r.edited;
                st.text = out || st.default_text;
                saved++;
                const badge = overlay.querySelector(`[data-ch-badge="${st.key}"]`);
                if (badge) badge.textContent = r.edited ? 'edited ●' : 'default';
            }
            ui.showToast(saved ? `Charter saved (${saved} stage${saved > 1 ? 's' : ''})` : 'No changes', 'success');
        } catch (e) { ui.showToast(`Save failed: ${e.message}`, 'error'); }
    });

    const runPreview = async () => {
        const out = overlay.querySelector('#pal-ch-prevout');
        out.hidden = false;
        out.textContent = '…';
        const stageParam = p.key === 'self'
            ? `&stage=${cur.replace('self_', '')}` : '';
        try {
            const r = await palaceGet(`librarian/preview?scope=${encodeURIComponent(scope)}&pass=${p.key}${stageParam}`);
            out.textContent = (r.live ? '' : '(queue empty — charter shape, slots left visible)\n\n') + (r.text || '');
        } catch (e) { out.textContent = `✗ ${e.message}`; }
    };
    overlay.querySelector('#pal-ch-preview').addEventListener('click', runPreview);
    runPreview();

    overlay.querySelector('#pal-ch-test').addEventListener('click', async () => {
        const btn = overlay.querySelector('#pal-ch-test');
        const state = overlay.querySelector('#pal-ch-teststate');
        const rep = overlay.querySelector('#pal-ch-report');
        btn.disabled = true;
        rep.textContent = '';
        state.textContent = 'starting…';
        let chat;
        try {
            const r = await palaceSend('librarian/run', 'POST',
                { scope, what: 'all', pass: p.key, batch: 5 });
            chat = r.chat;
        } catch (e) {
            state.textContent = '';
            btn.disabled = false;
            ui.showToast(e.message, 'error');
            return;
        }
        const t0 = Date.now();
        const poll = async () => {
            if (!overlay.isConnected) return;
            let st2 = null;
            try { st2 = await palaceGet(`librarian/status?scope=${encodeURIComponent(scope)}`); }
            catch {}
            if (st2?.running && Date.now() - t0 < 180000) {
                const c = st2.current || {};
                state.textContent = `⏳ running — message ${c.messages_done || 0}/${c.messages_total || '?'}`;
                setTimeout(poll, 2000);
                return;
            }
            state.textContent = st2?.current?.last_message || 'done';
            btn.disabled = false;
            try {
                const r = await palaceGet(`librarian/report?scope=${encodeURIComponent(scope)}&chat=${encodeURIComponent(chat || '')}`);
                if (r.found) {
                    const items = (r.items || []).map(i =>
                        `  [${i.target || ''}] ${i.action}${i.summary ? ' — ' + i.summary : ''}`).join('\n');
                    rep.textContent = `${r.summary}${items ? '\n' + items : ''}`
                        + (r.note ? `\n\nher note: "${r.note}"` : '')
                        + `\n\ntranscript: '${chat}' — Chat Manager → \u{1F4DA} Librarian`;
                } else {
                    rep.textContent = `No ledger row landed (nothing queued, or the pass failed) — transcript '${chat}' in Chat Manager → \u{1F4DA} Librarian`;
                }
            } catch (e) { rep.textContent = `report failed: ${e.message}`; }
        };
        setTimeout(poll, 1500);
    });
}

function passCard(p, st, libEnabled) {
    const on = passEnabled(p.key);
    const mine = (st.scopes || []).find(s => s.scope === scope && s.pass === p.key);
    const statusLine = mine
        ? `last ${timeAgo(mine.last_pass)} · ${mine.passes_today} today`
        : 'never run in this scope';
    return `
        <div class="ui-card" data-card="${escAttr(p.key)}" style="${on ? '' : 'opacity:.6'}">
            <div class="ui-row">
                <span class="ui-card-title" style="padding-right:0">${p.icon} ${escHtml(p.title)}</span>
                <button class="mind-btn-sm" data-pass-gear="${escAttr(p.key)}" title="Charter — her instructions, live preview, test run" style="margin-left:auto">\u{1F4DC} Charter</button>
                <label class="ui-toggle" title="Include this pass in the nightly round. Off = the nightly skips it; ▶ Run always works.">
                    <input type="checkbox" data-pass-toggle="${escAttr(p.key)}" ${on ? 'checked' : ''}>
                    <span class="ui-toggle-slider"></span>
                </label>
            </div>
            <div class="ui-card-body">${escHtml(p.blurb)}</div>
            <div class="ui-card-meta">
                <span class="ui-chip" data-pass-status="${escAttr(p.key)}">${escHtml(libEnabled ? statusLine : 'off')}</span>
                <span class="ui-meta-text" data-caps="${escAttr(p.key)}" style="cursor:pointer;white-space:normal" title="The caps governing this pass — click to adjust">${escHtml(capsLine(p.key))}</span>
            </div>
            ${actionsDropdown(p, !libEnabled)}
            <div class="ui-card-body" data-result="${escAttr(p.key)}"></div>
        </div>`;
}

function opsCard(o) {
    return `
        <div class="ui-card" data-card="${escAttr(o.key)}"
             ${o.danger ? 'style="border-color:var(--error-border)"' : ''}>
            <div class="ui-card-title" style="padding-right:0">${o.icon} ${escHtml(o.title)}</div>
            <div class="ui-card-body">${escHtml(o.blurb)}</div>
            ${actionsDropdown(o, false)}
            <div class="ui-card-body" data-result="${escAttr(o.key)}"></div>
        </div>`;
}

async function renderConsole() {
    const el = content();
    if (!el) return;
    _libGen++;                   // leaving a page ends its poll chain
    clearTimeout(_libTimer);
    if (sub === 'librarian') return paintLibrarian(el);
    if (sub === 'maintenance') return paintMaintenance(el);
    if (sub === 'debug') return paintDebug(el);
    paintForm(el, sub);
}

// ─── Settings forms: plugin.json fields through the shared renderer ─────────
// Save sends only that form's keys — a per-key merge server-side.

function formFields(key) {
    const tabs = SUBS.find(s => s.key === key)?.tabs || [];
    return schema
        .filter(f => tabs.includes(String(f.tab || 'General')) && !f.key.startsWith('librarian_pass_') && !f.experimental)
        // The memory split has no manifest default on purpose (a default is seeded into a missing settings
        // file). Never written = ON, as the palace reads it (only a written false is off): shown unticked,
        // saving any OTHER setting on this form wrote that false, with no question asked.
        .map(f => ({ ...f, hidden: false, tab: undefined, ...(f.key === 'private_model_filter' ? { default: true } : {}) }));
}

function formBoxHtml(key) {
    const [title, desc] = FORM_HEADS[key];
    return `
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-box-title">${title}</span>
                <span class="ui-box-desc">${desc}</span>
                <div class="ui-box-actions">
                    <button class="mind-btn mind-btn-trim" data-form-save="${key}">Save</button>
                </div>
            </div>
            <div class="ui-box-body" data-form="${key}"></div>
        </div>`;
}

async function bindForm(el, key) {
    const box = el.querySelector(`[data-form="${key}"]`);
    if (!box) return;
    const fields = formFields(key);
    if (!fields.length) { box.innerHTML = '<div class="ui-empty">Settings schema unavailable</div>'; return; }
    const { renderSettingsForm, readSettingsForm } =
        await import('../../shared/plugin-settings-renderer.js');
    if (!box.isConnected) return;
    renderSettingsForm(box, fields, settings);
    el.querySelector(`[data-form-save="${key}"]`)?.addEventListener('click', async () => {
        try {
            const vals = readSettingsForm(box, fields);
            // The memory split is written only when THIS form changed it: a form left open while an
            // import (another tab) switched the split on would write its stale "off" back with the rest.
            if ('private_model_filter' in vals && !!vals.private_model_filter === (settings.private_model_filter !== false))
                delete vals.private_model_filter;
            await savePluginSettings(vals);
            ui.showToast('Settings saved', 'success');
            if (key === 'librarian') renderConsole();   // the cards, caps and nightly line read them
        } catch (e) { ui.showToast(`Save failed: ${e.message}`, 'error'); }
    });
}

function paintForm(el, key) {
    el.innerHTML = formBoxHtml(key);
    bindForm(el, key);
}

async function paintLibrarian(el) {
    let st;
    try {
        st = await palaceGet(`librarian/status?scope=${encodeURIComponent(scope)}`);
    } catch (e) {
        el.innerHTML = `<div class="ui-empty">Failed to load: ${escHtml(e.message)}</div>`;
        return;
    }
    if (sub !== 'librarian' || !el.isConnected) return;
    const libEnabled = st.enabled !== false;
    el.innerHTML = `
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-dot ${libEnabled ? 'ui-dot-ok' : ''}" title="${libEnabled ? 'Librarian: on' : 'Librarian: off'}"></span>
                <span class="ui-box-title">\u{1F9F9} Librarian</span>
                <span class="ui-box-desc" id="pal-adm-nightly">${escHtml(nightlySummary())}</span>
                ${libEnabled ? '' : '<span class="ui-chip ui-chip-warn" title="Turn on Librarian (BETA) in the settings below">off</span>'}
            </div>
            <div class="ui-box-body">
                <div class="ui-card-body" id="pal-adm-running" style="margin:0 0 8px"></div>
                <div class="ui-grid">
                    ${PASSES.map(p => passCard(p, st, libEnabled)).join('')}
                </div>
            </div>
        </div>
        ${formBoxHtml('librarian')}`;
    bindConsole(el);
    bindForm(el, 'librarian');
    refreshRunning(el, st);
}

function paintMaintenance(el) {
    el.innerHTML = `
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-box-title">\u{1F6E0} Maintenance & Migration</span>
                <span class="ui-box-desc">per-scope · every run lands in the Ledger</span>
            </div>
            <div class="ui-box-body">
                <div class="ui-grid">
                    ${OPS.map(opsCard).join('')}
                </div>
            </div>
        </div>
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-box-title">\u{2696}\u{FE0F} Human dedup</span>
                <span class="ui-box-desc">you judge every pair — no model, no stamps · memories &amp; knowledge match by meaning, entities by name</span>
            </div>
            <div class="ui-box-body">
                <div class="ui-row">
                    <button class="mind-btn" data-hdedup="memories">\u{1F9E0} Memories…</button>
                    <button class="mind-btn" data-hdedup="knowledge">\u{1F4DA} Knowledge…</button>
                    <button class="mind-btn" data-hdedup="entities">\u{1F465} Entities…</button>
                    <span class="ui-meta-text" style="white-space:normal">Scans for lookalike pairs; you click the keeper. Memories/knowledge: the other copy is deleted. Entities: the duplicate merges in — links move over, its name becomes a nickname (Sky absorbs Skye).</span>
                </div>
            </div>
        </div>
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-box-title">\u{23F3} Temporary dev tools</span>
                <span class="ui-box-desc">one-shot transition tools — each disappears once every install has run it</span>
            </div>
            <div class="ui-box-body">
                <div class="ui-row">
                    <button class="mind-btn" data-hdedup-fold>\u{2697}\u{FE0F} Fold promotion clones…</button>
                    <span class="ui-meta-text" style="white-space:normal">The old sort pass copied memories onto the self layer; the retirement moved the copies back. One shot: word-for-word copies are deleted; her reworded copies are retired and their originals re-queued for her sort pass, so she re-judges them herself. Favorites are never touched.</span>
                </div>
            </div>
        </div>`;
    bindConsole(el);
    bindHumanDedup(el);
}

function paintDebug(el) {
    el.innerHTML = `
        <div class="ui-box">
            <div class="ui-box-head">
                <span class="ui-box-title">\u{1F52C} Tool console</span>
                <span class="ui-box-desc">her READ-ONLY tools, raw output, zero fingerprints — no recall boosts, no ledger stamp, no wake tools</span>
            </div>
            <div class="ui-box-body">
                ${Object.entries(PEEK_TOOLS).map(([k, t]) => `
                <div class="ui-row" data-peek-row="${escAttr(k)}" style="width:100%;margin-bottom:8px">
                    <span class="ui-meta-text" style="min-width:180px;color:var(--text-secondary)">${t.label}</span>
                    ${(t.fields || []).map(f =>
                        `<input class="palace-search" style="flex:1 1 140px;max-width:240px" data-peek="${escAttr(f.id)}"
                            type="${f.type || 'text'}" placeholder="${escAttr(f.ph)}"
                            value="${escAttr(f.val || '')}">`).join('')}
                    <button class="mind-btn-sm" data-peek-run="${escAttr(k)}" style="margin-left:auto">▶ Run</button>
                </div>`).join('')}
                <pre id="pal-peek-out" class="pal-peek-out" hidden></pre>
            </div>
        </div>`;
    bindPeek(el);
}

// ─── Human dedup (2026-07-26): mechanical scan, human verdict per pair ──────

const HDEDUP = {
    memories:  { icon: '\u{1F9E0}', title: 'memories',  verb: 'Delete the OTHER one' },
    knowledge: { icon: '\u{1F4DA}', title: 'knowledge', verb: 'Delete the OTHER one' },
    entities:  { icon: '\u{1F465}', title: 'entities',  verb: 'Merge the other INTO it' },
};

function bindHumanDedup(el) {
    el.querySelectorAll('[data-hdedup]').forEach(btn =>
        btn.addEventListener('click', () => dedupModal(btn.dataset.hdedup)));
    el.querySelector('[data-hdedup-fold]')?.addEventListener('click', async () => {
        const typed = prompt(
            `⚗ Fold promotion clones in scope '${scope}'.\n\n` +
            'The old sort pass copied memories onto the self layer; the ' +
            'retirement moved those copies back beside their originals. ' +
            'Lineage is recorded in meta — this is provable, not guesswork.\n\n' +
            '• Word-for-word copies: deleted (the original keeps the richer ' +
            'metadata).\n' +
            '• Her reworded copies: deleted, and each ORIGINAL is re-queued ' +
            'for her sort pass — she re-judges them herself, in her own ' +
            'ritual.\n' +
            '• Favorited copies: never touched.\n\n' +
            `Type the scope name ('${scope}') to confirm:`);
        if (typed === null) return;
        if (typed !== scope) { ui.showToast('Scope name did not match — nothing deleted', 'warning'); return; }
        try {
            const r = await palaceSend('maintenance', 'POST',
                { action: 'fold_promotion_clones', scope, confirm: typed });
            ui.showToast(`Folded ${r.folded_identical} identical + retired ${r.retired_reworded} reworded clone(s) — ${r.requeued} original(s) re-queued for her sort pass${r.kept_favorited ? ` · ${r.kept_favorited} ★ favorited kept` : ''}`, 'success');
        } catch (e) { ui.showToast(e.message, 'error'); }
    });
}

async function dedupModal(kind) {
    const spec = HDEDUP[kind];
    let data;
    try {
        data = await palaceGet(`dedup/candidates?scope=${encodeURIComponent(scope)}&what=${kind}`);
    } catch (e) { ui.showToast(e.message, 'error'); return; }
    const queue = data.pairs || [];
    if (!queue.length) {
        ui.showToast(`${spec.title}: ${data.scanned} scanned — no lookalike pairs`, 'success');
        return;
    }
    const total = queue.length;
    let resolved = 0;
    let pick = null;   // 'a' | 'b' — the KEEPER

    document.querySelector('.mind-modal-overlay')?.remove();
    const overlay = document.createElement('div');
    overlay.className = 'pr-modal-overlay mind-modal-overlay';
    overlay.innerHTML = `
        <div class="pr-modal palace-ent-modal">
            <div class="pr-modal-header">
                <h3>${spec.icon} Human dedup — ${escHtml(spec.title)} ('${escHtml(scope)}')</h3>
                <button class="mind-btn-sm mind-modal-close">✕</button>
            </div>
            <div class="pr-modal-body view-scroll">
                <div class="ui-meta-text" id="pal-hd-progress" style="margin-bottom:8px;white-space:normal"></div>
                <div id="pal-hd-pair" style="display:flex;gap:10px;flex-wrap:wrap;align-items:stretch"></div>
                <div class="ui-row" style="margin-top:12px">
                    <button class="mind-btn" id="pal-hd-act" disabled></button>
                    <button class="mind-btn-sm" id="pal-hd-skip">Not duplicates — skip →</button>
                </div>
            </div>
        </div>`;
    document.body.appendChild(overlay);
    const close = () => overlay.remove();
    overlay.querySelector('.mind-modal-close').addEventListener('click', close);
    setupModalClose(overlay, close);

    const cardHtml = (s, side) => kind === 'entities' ? `
        <div class="palace-dedup-card" data-side="${side}" title="Click to keep this one">
            <div><b>${escHtml(s.name)}</b>${s.kind ? ` <span class="ui-chip">${escHtml(s.kind)}</span>` : ''}</div>
            <div class="ui-meta-text">[${s.id}] · ${s.mentions} mentions · ${s.nfields} field(s) · ${escHtml((s.created || '').slice(0, 10))}</div>
            <div class="palace-dedup-body">${escHtml(s.headline || '(no description)')}</div>
        </div>` : `
        <div class="palace-dedup-card" data-side="${side}" title="Click to keep this one">
            <div class="ui-meta-text">[${s.id}] · ${escHtml(s.layer)}${s.label ? '/' + escHtml(s.label) : ''} · ${escHtml((s.created || '').slice(0, 10))}${s.favorite ? ' · ★ favorite' : ''}</div>
            <div class="palace-dedup-body">${escHtml(s.content)}</div>
        </div>`;

    const actBtn = overlay.querySelector('#pal-hd-act');
    const render = () => {
        pick = null;
        actBtn.disabled = true;
        actBtn.textContent = spec.verb;
        const prog = overlay.querySelector('#pal-hd-progress');
        const pairEl = overlay.querySelector('#pal-hd-pair');
        const beyond = (data.found || total) - total;
        if (!queue.length) {
            prog.textContent = `Done — ${resolved} resolved of ${total}. (${data.scanned} scanned @ ≥${data.threshold})`
                + (beyond > 0 ? ` ${beyond} more pair(s) were beyond the ${total}-pair cap — re-open to scan again.` : '');
            pairEl.innerHTML = '<div class="ui-empty">Shelf looks clean.</div>';
            overlay.querySelector('#pal-hd-skip').disabled = true;
            return;
        }
        const p = queue[0];
        prog.textContent = `${queue.length} pair(s) left of ${total}${beyond > 0 ? ` (top ${total} of ${data.found} found)` : ''} · similarity ${Math.round(p.sim * 100)}% · click the one to KEEP`
            + (p.lineage ? ' · ⚠ LINEAGE — one is her rewording/promotion of the other, not an accident' : '');
        pairEl.innerHTML = cardHtml(p.a, 'a') + cardHtml(p.b, 'b');
        pairEl.querySelectorAll('.palace-dedup-card').forEach(card =>
            card.addEventListener('click', () => {
                pick = card.dataset.side;
                pairEl.querySelectorAll('.palace-dedup-card').forEach(c =>
                    c.classList.toggle('sel', c === card));
                actBtn.disabled = false;
            }));
    };

    overlay.querySelector('#pal-hd-skip').addEventListener('click', () => {
        queue.shift();   // session-local: an unresolved pair returns next scan
        render();
    });
    actBtn.addEventListener('click', async () => {
        if (!pick || !queue.length) return;
        const p = queue[0];
        const keep = p[pick], lose = p[pick === 'a' ? 'b' : 'a'];
        if (lose.favorite && !confirm(`[${lose.id}] is a ★ favorite. Really delete it?`)) return;
        actBtn.disabled = true;
        try {
            if (kind === 'entities') {
                const r = await palaceSend('entities/merge', 'POST',
                    { keeper: keep.id, loser: lose.id });
                ui.showToast(`Merged "${lose.name}" into "${r.name}" — ${r.moved_edges} link(s) moved, name kept as nickname`, 'success');
                if (r.unticked && r.unticked.length) ui.showToast(`"${r.name}" took an email or phone from the other card, so its Allow tick was switched off. Tick it again on the card if that address is right.`, 'warning', 12000);
            } else {
                await palaceSend(`chunks/${lose.id}`, 'DELETE');
                ui.showToast(`Deleted duplicate [${lose.id}] — kept [${keep.id}]`, 'success');
            }
            resolved++;
            queue.shift();
            for (let i = queue.length - 1; i >= 0; i--) {
                if (queue[i].a.id === lose.id || queue[i].b.id === lose.id) queue.splice(i, 1);
            }
        } catch (e) { ui.showToast(e.message, 'error'); }
        render();
    });
    render();
}

// ─── Tool console (read-only peek — she sees this exact text) ────────────────

const PEEK_TOOLS = {
    search_memory: { label: '\u{1F50D} search_memory', fields: [
        { id: 'query', ph: 'query *' },
        { id: 'layer', ph: 'layer (blank = all)' },
        { id: 'depth', ph: 'depth 0-2', type: 'number' },
    ] },
    read_self: { label: '\u{1F4A0} read_self', fields: [
        { id: 'depth', ph: 'depth 0-2', type: 'number', val: '1' },
    ] },
    get_recent_memories: { label: '\u{1F9E0} get_recent_memories', fields: [
        { id: 'count', ph: 'count', type: 'number', val: '10' },
    ] },
    library: { label: '\u{1F3DB} library', fields: [] },
    read_document: { label: '\u{1F4D6} read_document', fields: [
        { id: 'document_id', ph: 'doc id *', type: 'number' },
        { id: 'page', ph: 'page', type: 'number' },
        { id: 'around', ph: 'around §', type: 'number' },
    ] },
    list_goals: { label: '\u{1F3AF} list_goals', fields: [
        { id: 'goal_id', ph: 'goal id (deep view)', type: 'number' },
        { id: 'status', ph: 'status (active | all…)' },
    ] },
};

function bindPeek(el) {
    // One full-width row per tool: name · params · Run, wrapping as the
    // panel narrows. One shared output pane below the rows.
    const out = el.querySelector('#pal-peek-out');
    el.querySelectorAll('[data-peek-run]').forEach(btn =>
        btn.addEventListener('click', async () => {
            const tool = btn.dataset.peekRun;
            const row = el.querySelector(`[data-peek-row="${tool}"]`);
            const args = {};
            row?.querySelectorAll('[data-peek]').forEach(inp => {
                if (inp.value.trim() !== '') args[inp.dataset.peek] = inp.value.trim();
            });
            out.hidden = false;
            out.textContent = '…';
            try {
                const r = await palaceSend('console/peek', 'POST',
                    { scope, tool, args });
                out.textContent = r.output || '(empty)';
                out.classList.toggle('pal-peek-warn', r.ok === false);
            } catch (e) {
                out.textContent = `✗ ${e.message}`;
                out.classList.add('pal-peek-warn');
            }
        }));
}

function bindConsole(el) {
    // Per-pass nightly toggles → install-wide plugin setting (partial merge).
    el.querySelectorAll('[data-pass-toggle]').forEach(input => {
        input.addEventListener('change', async () => {
            const key = input.dataset.passToggle;
            try {
                await savePluginSettings({ [`librarian_pass_${key}`]: input.checked });
                const card = el.querySelector(`.ui-card[data-card="${key}"]`);
                if (card) card.style.opacity = input.checked ? '' : '.6';
                const nl = el.querySelector('#pal-adm-nightly');
                if (nl) nl.textContent = nightlySummary();
                ui.showToast(`Nightly ${key} pass ${input.checked ? 'on' : 'off'}`, 'success');
            } catch (e) {
                input.checked = !input.checked;
                ui.showToast(`Save failed: ${e.message}`, 'error');
            }
        });
    });

    // Card action menus.
    el.querySelectorAll('.dash-action-dropdown-menu button').forEach(btn => {
        btn.addEventListener('click', () => {
            btn.closest('details')?.removeAttribute('open');
            const spec = [...PASSES, ...OPS].find(s => s.key === btn.dataset.card);
            const action = spec?.actions[Number(btn.dataset.idx)];
            if (action) runAction(el, spec, action);
        });
    });

    // Per-card 📜 Charter → the charter modal (v2.1): per-scope instructions,
    // live preview, test run. The old ? help prose lives inside it now.
    el.querySelectorAll('[data-pass-gear]').forEach(b =>
        b.addEventListener('click', () => {
            const p = PASSES.find(x => x.key === b.dataset.passGear);
            if (p) charterModal(p);
        }));
    // The caps line scrolls to the settings form below the cards and lands
    // on the knob it names.
    el.querySelectorAll('[data-caps]').forEach(b =>
        b.addEventListener('click', () => {
            const box = el.querySelector('[data-form="librarian"]');
            if (!box) return;
            box.scrollIntoView({ behavior: 'smooth', block: 'start' });
            const key = b.dataset.caps === 'dedup' ? 'librarian_merge_threshold' : 'librarian_batch_size';
            box.querySelector('#' + CSS.escape('ps-' + key))?.focus({ preventScroll: true });
        }));
}

function setResult(el, key, text) {
    const box = el.querySelector(`[data-result="${key}"]`);
    if (box) box.textContent = text;
}

async function runAction(el, spec, action) {
    if (action.go) {
        const router = await import('../../core/router.js');
        router.switchView(action.go);
        return;
    }
    if (action.drain) {
        // Run ALL — fetch the LIVE queue depth, then confirm with real
        // numbers + a rough token range before draining the whole thing.
        let d;
        try {
            d = await palaceGet(`librarian/queue-depth?scope=${encodeURIComponent(scope)}&kind=${action.drain.pass}`);
        } catch (e) { ui.showToast(e.message, 'error'); return; }
        if (!d.depth) {
            ui.showToast(`Nothing queued for the ${action.drain.pass} pass in '${scope}'.`, 'success');
            return;
        }
        const tk = n => n >= 1000 ? `${Math.round(n / 1000)}k` : `${n}`;
        showConfirm(
            `Drain the ENTIRE ${action.drain.pass} queue for scope '${scope}'?\n\n`
            + `${d.depth} memories waiting · ~${d.batches} batches of ${d.batch_size} · `
            + `roughly ${tk(d.est_tokens_low)}–${tk(d.est_tokens_high)} tokens on your librarian model.\n\n`
            + `Each batch runs in its own chat (flat context). This bypasses the daily cap `
            + `and may take a while — you can Stop it between batches.`,
            async () => {
                try {
                    const r = await palaceSend('librarian/drain', 'POST', { scope, ...action.drain });
                    ui.showToast(r.message || 'Draining…', 'success');
                    setResult(el, spec.key, r.message || 'draining…');
                    refreshRunning(el);
                } catch (e) { ui.showToast(e.message, 'error'); }
            }, { title: `Run ALL — ${action.drain.pass}`, saveLabel: `Drain ${d.depth}` });
        return;
    }
    if (action.preview) {
        // Mechanical similarity scan only — no LLM, no stamps, no cap spend.
        try {
            const r = await palaceGet(`librarian/dedup-preview?scope=${encodeURIComponent(scope)}`);
            const cls = r.clusters || [];
            const groups = cls.map(c => c.ids.join('+')).slice(0, 8).join(' · ');
            const msg = `${r.scanned} scanned @ ≥${r.threshold} → ${cls.length} cluster(s)`
                + (cls.length ? `: ${groups}${cls.length > 8 ? ' …' : ''}` : ' — shelf looks clean');
            setResult(el, spec.key, msg);
            ui.showToast(`Dedup dry-run: ${cls.length} duplicate cluster(s)`, cls.length ? 'warning' : 'success');
        } catch (e) { ui.showToast(e.message, 'error'); }
        return;
    }
    if (action.run) {
        try {
            const r = await palaceSend('librarian/run', 'POST', { scope, ...action.run });
            ui.showToast(r.message || 'Pass started', 'success');
            setResult(el, spec.key, r.message || 'started');
            refreshRunning(el);
        } catch (e) { ui.showToast(e.message, 'error'); }
        return;
    }
    const gate = MAINT[action.maint] || {};
    const body = { action: action.maint, scope };
    if (action.layer) body.layer = action.layer;
    if (gate.prompt) {
        const typed = prompt(gate.prompt(scope));
        if (typed === null) return;
        if (typed !== scope) { ui.showToast('Scope name did not match — nothing deleted', 'warning'); return; }
        body.confirm = typed;
    } else if (gate.confirm && !confirm(gate.confirm(scope))) return;
    try {
        if (gate.preview) {
            const p = await palaceSend('maintenance', 'POST', { ...body, preview: true });
            if (!p.stripped) {
                setResult(el, spec.key, 'No date stamps to strip'
                    + (p.kept_anniversary ? ` (${p.kept_anniversary} kept for an anniversary)` : ''));
                return;
            }
            if (!confirm(gate.preview(scope, p))) return;
        }
        const r = await palaceSend('maintenance', 'POST', body);
        if (r.error || r.success === false) throw new Error(r.error || r.detail || 'failed');
        const bits = [];
        if ('stripped' in r) bits.push(`${r.stripped} date stamps stripped`
            + (r.kept_anniversary ? ` · ${r.kept_anniversary} kept for an anniversary` : ''));
        if ('cleared' in r) bits.push(`${r.cleared} cleared`);
        if ('restored' in r) bits.push(`${r.restored} restored`);
        if (r.skipped) bits.push(`${r.skipped} kept (atomize/merge)`);
        if ('stamped' in r) bits.push(`${r.stamped} stamped` + ('edges' in r ? ` · ${r.edges} links seeded` : ''));
        if ('kept' in r) bits.push(`${r.kept} librarian verdicts kept`);
        if ('requeued' in r) bits.push(`${r.requeued} verdicts reopened`);
        if ('reopened' in r) bits.push(`${r.reopened} dedup verdicts reopened`);
        if (r.message) bits.push(r.message);
        if ('deleted_chunks' in r) bits.push(`${r.deleted_chunks} memories · ${r.deleted_entities} entities · ${r.deleted_edges} connections deleted`);
        if (r.library_docs_deleted) bits.push(`${r.library_docs_deleted} library docs deleted`);
        const msg = r.summary || bits.join(' · ') || 'done';
        setResult(el, spec.key, msg);
        ui.showToast(r.summary ? 'Import finished' : `Maintenance: ${msg}`, 'success');
        if (action.maint === 'wipe_scope' || action.maint === 'redate_model') refreshRunning(el);
    } catch (e) { ui.showToast(e.message, 'error'); }
}

// Live pass indicator: poll while a pass runs, refresh the per-pass status
// lines when it finishes. Pull-only — this page has no SSE surface of its own.
async function refreshRunning(el, preloaded) {
    const line = el.querySelector('#pal-adm-running');
    if (!line) return;
    // Generation token (scout find, 2026-07-19): the old clearTimeout-after-
    // await let a stale chain (pre-scope-switch fetch resolving late) kill
    // the live chain and rebind the 3s poll onto detached DOM — frozen
    // drain indicators + zombie background polling after leaving the tab.
    const gen = ++_libGen;
    let st = preloaded;
    if (!st) {
        try { st = await palaceGet(`librarian/status?scope=${encodeURIComponent(scope)}`); }
        catch { line.textContent = ''; return; }
    }
    if (gen !== _libGen || !el.isConnected) return;
    clearTimeout(_libTimer);
    const dr = st.current?.drain;
    if (dr) {
        const done = dr.handled || 0, left = dr.remaining || 0;
        line.innerHTML = '';
        const txt = document.createElement('span');
        txt.textContent = `⏳ Draining ${dr.kind} (${st.current.scope}): batch ${dr.batch} · `
            + `${done} done · ${left} left${dr.stopping ? ' · stopping…' : ''} `;
        line.appendChild(txt);
        if (!dr.stopping) {
            const stop = document.createElement('button');
            stop.className = 'mind-btn-sm';
            stop.textContent = '■ Stop';
            stop.title = 'Stop after the current batch — finished batches stay done';
            stop.addEventListener('click', async () => {
                stop.disabled = true;
                try { const r = await palaceSend('librarian/drain-stop', 'POST', {}); ui.showToast(r.message, 'success'); }
                catch (e) { ui.showToast(e.message, 'error'); }
            });
            line.appendChild(stop);
        }
        _libTimer = setTimeout(() => refreshRunning(el), 3000);
        return;
    }
    if (st.running) {
        const c = st.current;
        line.textContent = `⏳ ${c.kind || ''} pass running (${c.scope}): message ${c.messages_done}/${c.messages_total || '?'}`;
        _libTimer = setTimeout(() => refreshRunning(el), 3000);
        return;
    }
    if (line.textContent) {
        ui.showToast(st.current?.last_message || 'Librarian pass finished', 'success');
        line.textContent = '';
    }
    for (const p of PASSES) {
        const box = el.querySelector(`[data-pass-status="${p.key}"]`);
        if (!box) continue;
        const mine = (st.scopes || []).find(s => s.scope === scope && s.pass === p.key);
        if (st.enabled === false) { box.textContent = 'off'; continue; }
        box.textContent = mine
            ? `last ${timeAgo(mine.last_pass)} · ${mine.passes_today} today`
            : 'never run in this scope';
        const depth = st.queues?.[p.key];
        if (depth !== undefined) box.textContent += ` · ${depth} waiting`;
    }
}
