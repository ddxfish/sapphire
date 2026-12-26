// trigger-editor/trigger-watch.js - the editor of a watcher (Triggers > Watchers).
// A watcher has no prompt, toolset or model of its own: it runs one tool of a
// chat on a loop and reports into that chat when the answer changes, so this
// modal has none of the AI sections the other triggers share (editor.js).
import { fetchWithTimeout } from '../fetch.js';
import { setupModalClose, escapeHtml } from '../modal.js';

const _esc = (str) => (str ? escapeHtml(String(str)) : '');

// Not watchable (core/continuity/watchers.py): the tools that change her or start other work, and the
// ones that act each time they run, unless the tool says it may be watched (a shell command).
const NOT_WATCHABLE = new Set(['meta_danger', 'agents']);

const WHEN = [
    ['changes', 'it changes', 'Any difference from the last look. Pick a call whose answer holds still until the thing happens.'],
    ['contains', 'it contains', 'The text appears in the answer.'],
    ['gone', 'it no longer contains', 'The text leaves the answer.'],
    ['above', 'it reads above', 'The number in the answer goes above yours. With "Only the lines with", the number after that word.'],
    ['below', 'it reads below', 'The number in the answer drops below yours. With "Only the lines with", the number after that word.'],
];
const NUMBERED = ['above', 'below'];

async function fetchTools() {
    try {
        const data = await fetchWithTimeout('/api/functions');
        const out = [];
        for (const [group, slot] of Object.entries(data.modules || {})) {
            if (NOT_WATCHABLE.has(group)) continue;
            for (const f of slot.functions || []) {
                if (f.writes && !f.watchable) continue;
                out.push({ name: f.name, description: f.description || '', takes: f.takes || [], needs: f.needs || [] });
            }
        }
        return out.sort((a, b) => a.name.localeCompare(b.name));
    } catch { return []; }
}

async function fetchChats() {
    try {
        const data = await fetchWithTimeout('/api/chats?slim=1');
        return (data.chats || [])
            .filter(c => !c.private_chat && !(c.settings || {}).private_chat && !(c.settings || {}).mode)
            .map(c => c.name).filter(Boolean).sort();
    } catch { return []; }
}

/**
 * @param {Object|null} task - an existing watcher, or null for a new one
 * @param {Object} callbacks - { onSave(id, data), onDelete(id) }
 */
export async function openWatchEditor(task, callbacks = {}) {
    document.querySelector('.sched-editor-overlay')?.remove();
    const isEdit = !!task;
    const t = task || {};
    const tc = t.trigger_config || {};
    const [tools, chats] = await Promise.all([fetchTools(), fetchChats()]);
    const when = tc.when || 'changes';
    const params = tc.params && Object.keys(tc.params).length ? JSON.stringify(tc.params, null, 2) : '';
    const locked = t.chat_target === '__locked__';

    const modal = document.createElement('div');
    modal.className = 'sched-editor-overlay';
    modal.innerHTML = `
        <div class="sched-editor">
            <div class="sched-editor-header">
                <h3>${isEdit ? 'Edit' : 'New'} Watcher</h3>
                <div style="flex:1"></div>
                ${isEdit ? '<button class="btn-sm danger" id="wa-delete" style="margin-right:8px">Delete</button>' : ''}
                <button class="btn-icon" data-action="close">&times;</button>
            </div>
            <div class="sched-editor-body">
                <p class="sched-editor-blurb">A watcher runs one tool on a loop, with no AI, and tells a chat the moment the answer changes. The chat answers as itself: its persona, its model, its tools.</p>
                <div class="sched-field">
                    <label>Watcher Name</label>
                    <input type="text" id="wa-name" value="${_esc(t.name || '')}" placeholder="Render finished">
                </div>
                <div class="sched-field">
                    <label>Tool to run</label>
                    <input type="text" id="wa-tool" list="wa-tool-list" value="${_esc(tc.tool || '')}" placeholder="run_command" autocomplete="off">
                    <datalist id="wa-tool-list">${tools.map(f => `<option value="${_esc(f.name)}"></option>`).join('')}</datalist>
                    <div class="text-muted" id="wa-tool-about" style="font-size:var(--font-sm);margin-top:4px"></div>
                </div>
                <div class="sched-field">
                    <label>Its arguments <span class="text-muted">— a JSON object, as Sapphire would pass them</span></label>
                    <textarea id="wa-params" rows="3" spellcheck="false" placeholder='{"command": "pgrep -c ffmpeg"}'>${_esc(params)}</textarea>
                    <div class="text-muted" id="wa-params-about" style="font-size:var(--font-sm);margin-top:4px"></div>
                </div>
                <div class="sched-field">
                    <label>Only the lines with <span class="text-muted">— optional: one reading of a long answer, for example battery</span></label>
                    <input type="text" id="wa-only" value="${_esc(tc.only || '')}" placeholder="all of the answer" autocomplete="off">
                </div>
                <div class="sched-field sched-runs">
                    <label>Tell the chat when</label>
                    ${WHEN.map(([v, label, tip]) => `<label title="${_esc(tip)}"><input type="radio" name="wa-when" value="${v}" ${when === v ? 'checked' : ''}> ${label}</label>`).join('')}
                    <input type="text" id="wa-text" value="${_esc(tc.text || '')}" placeholder="the text to look for" style="margin-top:6px;${when === 'changes' ? 'display:none' : ''}">
                </div>
                <div class="sched-field">
                    <label>Look every <span class="text-muted">— seconds, 10 at least</span></label>
                    <input type="number" id="wa-every" min="10" max="86400" step="1" value="${Number(tc.every) || 60}" style="max-width:140px">
                </div>
                <div class="sched-field">
                    <label>Chat it reports to <span class="text-muted">— the tool must be among this chat's tools; not a private chat</span></label>
                    ${locked
                        ? '<div class="text-muted">🔒 A chat in the locked vault. A watcher does not look while its chat is private.</div>'
                        : `<input type="text" id="wa-chat" list="wa-chat-list" value="${_esc(t.chat_target || '')}" placeholder="default" autocomplete="off">
                           <datalist id="wa-chat-list">${chats.map(c => `<option value="${_esc(c)}"></option>`).join('')}</datalist>`}
                </div>
                <div class="sched-field">
                    <label>Note for Sapphire <span class="text-muted">— given to her with each report</span></label>
                    <textarea id="wa-note" rows="2" placeholder="Tell me the render is done, and how long it took.">${_esc(t.initial_message || '')}</textarea>
                </div>
                <div class="sched-field sched-runs">
                    <label><input type="checkbox" id="wa-speak" ${tc.speak ? 'checked' : ''} style="width:auto;margin:0 6px 0 0"> Say her answer on the speakers</label>
                </div>
            </div>
            <div class="sched-editor-footer">
                <button class="btn-sm" data-action="close">Cancel</button>
                <button class="btn-primary" id="wa-save">${isEdit ? 'Save' : 'Create Watcher'}</button>
            </div>
        </div>`;
    document.body.appendChild(modal);

    const close = () => modal.remove();
    setupModalClose(modal, close);
    modal.querySelectorAll('[data-action="close"]').forEach(b => b.addEventListener('click', close));

    const toolEl = modal.querySelector('#wa-tool');
    const about = () => {
        const hit = tools.find(f => f.name === toolEl.value.trim());
        modal.querySelector('#wa-tool-about').textContent = hit ? hit.description.slice(0, 240) : '';
        // What this tool takes, so its arguments are not left empty: a tool run without one it needs
        // often answers anyway, and a watcher on that answer waits for nothing (the server refuses it too).
        const takes = hit ? hit.takes : [], needs = hit ? hit.needs : [];
        modal.querySelector('#wa-params-about').textContent = !hit ? ''
            : takes.length ? 'This tool takes: ' + takes.map(k => needs.includes(k) ? `${k} (needed)` : k).join(', ')
            : 'This tool takes no arguments.';
        const example = needs.length ? needs : takes.slice(0, 1);
        modal.querySelector('#wa-params').placeholder = !hit ? '{"command": "pgrep -c ffmpeg"}'
            : example.length ? JSON.stringify(Object.fromEntries(example.map(k => [k, '...']))) : 'none needed';
    };
    toolEl.addEventListener('input', about);
    about();

    const whenNow = () => modal.querySelector('input[name="wa-when"]:checked')?.value || 'changes';
    const textFor = () => {
        const el = modal.querySelector('#wa-text');
        el.style.display = whenNow() === 'changes' ? 'none' : '';
        el.placeholder = NUMBERED.includes(whenNow()) ? 'a number, for example 20' : 'the text to look for';
    };
    modal.querySelectorAll('input[name="wa-when"]').forEach(r => r.addEventListener('change', textFor));
    textFor();

    if (isEdit && callbacks.onDelete) {
        modal.querySelector('#wa-delete')?.addEventListener('click', async () => {
            if (!confirm(`Delete "${t.name}"?`)) return;
            await callbacks.onDelete(t.id);
            close();
        });
    }

    modal.querySelector('#wa-save')?.addEventListener('click', async () => {
        const name = modal.querySelector('#wa-name').value.trim();
        const tool = toolEl.value.trim();
        if (!name) { alert('Name is required'); return; }
        if (!tool) { alert('Pick the tool to run'); return; }
        let parsed = {};
        const raw = modal.querySelector('#wa-params').value.trim();
        if (raw) {
            try { parsed = JSON.parse(raw); } catch { parsed = null; }
            if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                alert('The arguments must be a JSON object, for example {"device": "bedroom-lamp"}'); return;
            }
        }
        const w = whenNow();
        const text = modal.querySelector('#wa-text').value;
        if (NUMBERED.includes(w) && !/\d/.test(text)) { alert('Type the number to cross, for example 20'); return; }
        if (w !== 'changes' && !text.trim()) { alert('Type the text to look for'); return; }
        const data = {
            name,
            type: 'watch',
            emoji: t.emoji || '👁',
            initial_message: modal.querySelector('#wa-note').value.trim(),
            trigger_config: {
                ...tc,          // what the page does not show (an end time, a cap on reports) stays as it is
                tool, params: parsed, when: w, text: w === 'changes' ? '' : text.trim(),
                only: modal.querySelector('#wa-only').value.trim(),
                every: Number(modal.querySelector('#wa-every').value) || 60,
                speak: modal.querySelector('#wa-speak').checked,
            },
        };
        if (!locked) data.chat_target = modal.querySelector('#wa-chat').value.trim();
        if (!locked && !data.chat_target) { alert('Pick the chat it reports to'); return; }
        if (callbacks.onSave) {
            const ok = await callbacks.onSave(isEdit ? t.id : null, data);
            if (ok !== false) close();
        }
    });
}
