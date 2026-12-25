// trigger-realtime.js — the purpose-built Realtime rule editor.
//
// A Realtime rule is stored as a daemon task (type:'daemon') with a realtime:true
// source, so the existing gating/routing/A1 machinery applies unchanged. This
// modal presents it as what it IS — a live-session switch — instead of the
// generic daemon form: Source · Sub-source · Callers · where-it-runs · greeting.
// It DROPS the free AI-config block; behavior comes from the chat (saved mode) or
// seeds the throwaway chat (per-caller mode). Tools default to none, on purpose.
// Uses PROMPT (not persona — a persona drags a toolset with it; capability stays
// explicit) and exposes Mind scopes so a caller with tools reaches an ISOLATED
// scope, never the owner's default.
import { fetchAIConfigData } from './trigger-editor/ai-config.js';
import { buildFilterRows, readFilterRows, wireFilterRows, secretState, SECRET_HINT } from './trigger-editor/trigger-event.js';
import { fetchEventSources, createTask, updateTask, deleteTask } from './continuity-api.js';
import { fetchChatList, createChat } from '../api.js';
import { getInitData } from './init-data.js';
import { renderScopeDropdowns, fetchScopeData, populateScopeOptions, readScopeSettingsFromDom } from './scope-dropdowns.js';
import { showToast } from './toast.js';
import { responseError } from './fetch.js';

const RT_EMOJIS = ['📞', '⚡', '📡', '🎙️', '☎️', '🗣️', '🤖', '🔴', '📻', '🎧', '💬', '🌐'];
const RADROW = 'display:flex;flex-wrap:wrap;gap:14px;align-items:center;margin:2px 0 8px';
const RADLBL = 'display:inline-flex;align-items:center;gap:6px;white-space:nowrap;cursor:pointer';

// Quotes too: these values land inside attribute values, where a bare " ends the attribute.
function _esc(s) { const d = document.createElement('div'); d.textContent = s ?? ''; return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;'); }

// A realtime source's sub-source = its primary dynamic-select task_field
// (Twilio: 'account' → the number). label + dynamic endpoint come from there.
function _subSourceField(source) {
    return (source?.task_fields || []).find(f => f.type === 'select' && f.dynamic) || null;
}

// The phone-shaped blocks (callers, where-it-runs, greeting, phone note, public
// line, elevation) belong to a source that declares an `ephemeral` task field —
// the Twilio gate. Every OTHER realtime source (Discord: Voice channel, S6
// 2026-09-22) gets its own declared task_fields rendered generically instead,
// plus the session's prompt / tools / provider / model.
function _phoneStyle(source) {
    return (source?.task_fields || []).some(f => f.key === 'ephemeral');
}

// The source's remaining task_fields (everything but the sub-source picker).
// A phone-style source's `ephemeral` pair is NOT among them: the phone block
// draws those itself (the two radios and "Keep chat for"). Drawn here too,
// they were a second, unticked checkbox that won at save: a rule made with
// "per caller chat history" was saved as a saved-chat rule with no chat, and
// such a rule refuses every call.
const PHONE_OWNED = ['ephemeral', 'ephemeral_minutes'];
function _extraFields(source) {
    const sub = _subSourceField(source);
    const phone = _phoneStyle(source);
    return (source?.task_fields || []).filter(f => f !== sub && !(phone && PHONE_OWNED.includes(f.key)));
}

function _renderExtraFields(container, source, tc) {
    const fields = _extraFields(source);
    if (!fields.length) { container.innerHTML = ''; return; }
    let html = '';
    for (const f of fields) {
        const val = tc[f.key] ?? f.default ?? '';
        const help = f.help ? ` <span class="help-tip" data-tip="${_esc(f.help)}">?</span>` : '';
        const req = f.required ? ' <span style="color:var(--error)">*</span>' : '';
        if (f.type === 'boolean') {
            html += `<div class="sched-checkbox"><label><input type="checkbox" data-rt-field="${_esc(f.key)}" ${val ? 'checked' : ''}> ${_esc(f.label || f.key)}${help}</label></div>`;
        } else if (f.type === 'select' && f.dynamic) {
            // Its choices come from the plugin's own route, as in the Daemons
            // editor. The first row is the empty choice, named by `placeholder`.
            html += `<div class="sched-field"><label>${_esc(f.label || f.key)}${req}${help}</label>
                <select data-rt-field="${_esc(f.key)}" data-dynamic="${_esc(f.dynamic)}" data-current-value="${_esc(String(val))}"
                    data-empty="${_esc(f.placeholder || 'Select…')}" data-required="${f.required ? '1' : ''}" data-label="${_esc(f.label || f.key)}">
                    <option value="${_esc(String(val))}">Loading…</option></select></div>`;
        } else if (f.type === 'select' && f.options) {
            const opts = f.options.map(o => {
                const ov = typeof o === 'string' ? o : o.value;
                const ol = typeof o === 'string' ? o : (o.label || o.value);
                return `<option value="${_esc(ov)}" ${String(val) === String(ov) ? 'selected' : ''}>${_esc(ol)}</option>`;
            }).join('');
            html += `<div class="sched-field"><label>${_esc(f.label || f.key)}${req}${help}</label><select data-rt-field="${_esc(f.key)}">${opts}</select></div>`;
        } else if (f.type === 'number') {
            html += `<div class="sched-field"><label>${_esc(f.label || f.key)}${req}${help}</label>
                <input type="number" data-rt-field="${_esc(f.key)}" value="${_esc(String(val))}" ${f.min != null ? `min="${f.min}"` : ''} ${f.max != null ? `max="${f.max}"` : ''}></div>`;
        } else {
            const widget = f.widget || 'text';
            html += `<div class="sched-field"><label>${_esc(f.label || f.key)}${req}${help}</label>
                <input type="${widget === 'password' ? 'password' : widget === 'time' ? 'time' : 'text'}" data-rt-field="${_esc(f.key)}" data-required="${f.required ? '1' : ''}" data-label="${_esc(f.label || f.key)}"
                    value="${_esc(String(val))}" ${f.placeholder ? `placeholder="${_esc(f.placeholder)}"` : ''}></div>`;
        }
    }
    container.innerHTML = html;
    container.querySelectorAll('select[data-dynamic]').forEach(async sel => {
        const cur = sel.dataset.currentValue || '';
        const row = (value, label) => {
            const opt = document.createElement('option');
            opt.value = value; opt.textContent = label;
            return opt;
        };
        try {
            const res = await fetch(sel.dataset.dynamic);
            if (!res.ok) throw new Error();
            const data = await res.json();
            const options = data.accounts || data.options || data || [];
            sel.replaceChildren(row('', sel.dataset.empty));
            for (const o of options) {
                const ov = String(typeof o === 'string' ? o : (o.value ?? o.id ?? o.name));
                sel.appendChild(row(ov, typeof o === 'string' ? o : (o.label || o.name || ov)));
            }
            // A saved value that is no longer offered stays chosen and is said to
            // be missing: saving the rule must not quietly change it to another.
            if (cur && ![...sel.options].some(o => o.value === cur)) sel.appendChild(row(cur, `${cur} (missing)`));
            sel.value = cur;
        } catch {
            sel.replaceChildren(row(cur, cur ? `${cur} (choices could not be loaded)` : 'Choices could not be loaded'));
        }
    });
}

function _readExtraFields(container) {
    const out = {};
    container.querySelectorAll('[data-rt-field]').forEach(el => {
        const key = el.dataset.rtField;
        if (el.type === 'checkbox') out[key] = el.checked;
        else if (el.type === 'number') out[key] = el.value ? Number(el.value) : null;
        else out[key] = el.value.trim();
    });
    return out;
}

export async function openRealtimeEditor(task, refresh) {
    document.querySelector('.sched-editor-overlay')?.remove();

    const isEdit = !!task;
    const t = task || {};
    const tc = t.trigger_config || {};

    // Data
    const [aiData, allSources, chats, init] = await Promise.all([
        fetchAIConfigData(),
        fetchEventSources(),
        fetchChatList().then(d => d?.chats || d || []).catch(() => []),
        getInitData().catch(() => ({})),
    ]);
    const sources = allSources.filter(s => s && s.realtime);
    const { toolsets = [], providers = [], prompts = [] } = aiData;
    const scopeDeclarations = init?.scope_declarations || [];
    const enabledPlugins = new Set(init?.plugins_config?.enabled || []);
    const scopeData = scopeDeclarations.length ? await fetchScopeData(scopeDeclarations).catch(() => ({})) : {};

    // Initial state
    const curSource = tc.source || (sources[0]?.name || '');
    const filterCaller = (tc.filter && tc.filter.caller) || '';
    const callersMode = filterCaller ? 'only' : 'anyone';
    const ephemeral = !!tc.ephemeral;
    // The kinds of key a caller may use. A rule from before the ticks has a passphrase and nothing else.
    const elevKinds0 = Array.isArray(tc.elevate_methods) ? tc.elevate_methods : (tc.allow_elevation ? ['password'] : []);
    const kindBox = (value, label, tip) => `<label style="${RADLBL}"><input type="checkbox" class="rt-elev-kind" value="${value}" ${elevKinds0.includes(value) ? 'checked' : ''}> ${label} <span class="help-tip" data-tip="${tip}">?</span></label>`;
    const chatNames = (chats || []).map(c => (typeof c === 'string' ? c : c.name)).filter(Boolean);

    const promptOpts = (cur) => `<option value="default" ${(!cur || cur === 'default') ? 'selected' : ''}>default</option>` +
        prompts.map(p => `<option value="${_esc(p.name)}" ${cur === p.name ? 'selected' : ''}>${_esc(p.name)}</option>`).join('');
    const toolsetOpts = (cur) => ['none', 'default', ...toolsets.map(ts => ts.name)]
        .filter((v, i, a) => a.indexOf(v) === i)
        .map(n => `<option value="${_esc(n)}" ${cur === n ? 'selected' : ''}>${_esc(n)}</option>`).join('');
    const providerOpts = (cur) => `<option value="auto" ${(!cur || cur === 'auto') ? 'selected' : ''}>Auto (default)</option>` +
        providers.filter(p => p.enabled).map(p => `<option value="${_esc(p.key)}" ${cur === p.key ? 'selected' : ''}>${_esc(p.display_name || p.key)}</option>`).join('');
    const sourceOpts = sources.map(s => `<option value="${_esc(s.name)}" ${curSource === s.name ? 'selected' : ''}>${_esc(s.label || s.name)}</option>`).join('');

    const emoji = t.emoji || '📞';

    const modal = document.createElement('div');
    modal.className = 'sched-editor-overlay';
    modal.innerHTML = `
        <div class="sched-editor">
            <div class="sched-editor-header">
                <div class="sched-hb-emoji-wrap" id="rt-emoji-wrap">
                    <span class="sched-hb-emoji-btn" id="rt-emoji-btn" title="Pick emoji">${emoji}</span>
                </div>
                <h3>${isEdit ? 'Edit' : 'New'} Realtime</h3>
                <div style="flex:1"></div>
                ${isEdit ? `<button class="btn-sm danger" id="rt-delete" style="margin-right:8px">Delete</button>` : ''}
                <button class="btn-icon" data-action="close">&times;</button>
            </div>
            <div class="sched-editor-body">
                <p class="sched-editor-blurb">A live inbound session — a caller, a room, a body — held open in real time. Behavior comes from the chat it runs in.</p>

                <div class="sched-field">
                    <label>Name</label>
                    <input type="text" id="rt-name" value="${_esc(t.name || '')}" placeholder="Support line">
                </div>
                <div class="sched-field">
                    <label>Source</label>
                    <select id="rt-source">${sourceOpts || '<option value="">No realtime sources installed</option>'}</select>
                </div>
                <div class="sched-field" id="rt-subsource-field">
                    <label id="rt-subsource-label">Endpoint</label>
                    <select id="rt-subsource"></select>
                </div>
                <div id="rt-extra-fields"></div>
                <div class="sched-field" id="rt-filter-block" style="display:none">
                    <label>Where <span class="sched-preview" id="rt-filter-preview"></span> <span class="help-tip" data-tip="Which channels this rule covers. No rows = every one the bot can see. Every row must match · comma = any · keys take _not / _contains. Two rules on one bot: the more specific filter wins.">?</span></label>
                    <div id="rt-filter-rows" class="filter-rows"></div>
                    <button type="button" class="btn-sm" id="rt-filter-add" style="margin-top:6px">+ Add filter</button>
                </div>
                <div class="sched-field rt-phone-only">
                    <label>Callers</label>
                    <div style="${RADROW}">
                        <label style="${RADLBL}"><input type="radio" name="rt-callers" value="anyone" ${callersMode === 'anyone' ? 'checked' : ''}> anyone</label>
                        <label style="${RADLBL}"><input type="radio" name="rt-callers" value="only" ${callersMode === 'only' ? 'checked' : ''}> only these</label>
                    </div>
                    <input type="text" id="rt-callers-list" value="${_esc(filterCaller)}" placeholder="+12405551234, +13015550000" style="display:${callersMode === 'only' ? 'block' : 'none'}">
                </div>

                <hr class="sched-divider" style="margin-top:16px">
                <div class="sched-field">
                    <label id="rt-route-label">Where the session runs</label>
                    <div style="${RADROW}" class="rt-phone-only" id="rt-route-row">
                        <label style="${RADLBL}"><input type="radio" name="rt-route" value="saved" ${!ephemeral ? 'checked' : ''}> a saved chat</label>
                        <label style="${RADLBL}"><input type="radio" name="rt-route" value="ephemeral" ${ephemeral ? 'checked' : ''}> per caller chat history</label>
                    </div>

                    <div id="rt-saved" style="display:${ephemeral ? 'none' : 'block'}">
                        <div style="display:flex;gap:8px;align-items:center">
                            <select id="rt-chat" style="flex:1">
                                <option value="">Select a chat…</option>
                                ${t.chat_target === '__locked__' ? `<option value="__locked__" selected>🔒 in the locked vault (kept)</option>` : ''}
                                ${chatNames.map(n => `<option value="${_esc(n)}" ${t.chat_target === n ? 'selected' : ''}>${_esc(n)}</option>`).join('')}
                            </select>
                            <button class="btn-sm" id="rt-newchat" type="button">+ new</button>
                        </div>
                        <div id="rt-mirror" class="text-muted" style="font-size:var(--font-sm);margin-top:6px"></div>
                    </div>

                    <div id="rt-ephemeral" style="display:${ephemeral ? 'block' : 'none'}">
                        <div class="sched-field rt-phone-only">
                            <label>Keep chat for (minutes after last call)</label>
                            <input type="number" id="rt-ttl" value="${_esc(String(tc.ephemeral_minutes ?? 10))}" min="0">
                        </div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
                            <div class="sched-field"><label>Prompt</label><select id="rt-prompt">${promptOpts(t.prompt)}</select></div>
                            <div class="sched-field"><label>Tools</label><select id="rt-toolset">${toolsetOpts(t.toolset || 'none')}</select></div>
                            <div class="sched-field"><label>Provider</label><select id="rt-provider">${providerOpts(t.provider)}</select></div>
                            <div class="sched-field"><label>Model</label><input type="text" id="rt-model" value="${_esc(t.model || '')}" placeholder="Provider default"></div>
                            <div class="sched-field rt-phone-only"><label>Voice <span class="help-tip" data-tip="TTS voice for this rule's calls (greeting + replies). Default = the global voice.">?</span></label><select id="rt-voice"><option value="">Default voice</option></select></div>
                        </div>
                        <details style="margin-top:4px"><summary class="text-muted" style="cursor:pointer;font-size:var(--font-sm)">🧠 Mind — memory &amp; knowledge scopes</summary>
                            <div class="text-muted" style="font-size:var(--font-sm);margin:4px 0">Only matters if you grant tools. Pick an isolated scope so a caller never touches your default memory.</div>
                            <div id="rt-scope-dropdowns"></div>
                        </details>
                    </div>
                </div>

                <div class="sched-field rt-phone-only">
                    <label>Greeting <span class="help-tip" data-tip="Spoken when the session connects.">?</span></label>
                    <textarea id="rt-greeting" rows="2" placeholder="Hi, you've reached Sapphire…">${_esc(tc.greeting || '')}</textarea>
                </div>
                <div class="sched-field rt-phone-only">
                    <label>Phone context <span class="help-tip" data-tip="A per-turn note she sees so she knows it's a live call — invisible to the caller, never saved (rides the ghost rail). Use {caller} for the number. Leave blank for a sensible default.">?</span></label>
                    <textarea id="rt-phone-note" rows="2" placeholder="You're on a phone call with {caller}. Voice transcription — reply briefly, spoken aloud, no markdown.">${_esc(tc.phone_note || '')}</textarea>
                </div>
                <div class="sched-checkbox rt-phone-only">
                    <label><input type="checkbox" id="rt-public" ${tc.public_line === false ? '' : 'checked'}> Public line — apply safety rails <span class="help-tip" data-tip="Appends the conduct rails from Settings > Plugins > Twilio Voice (bait defense, stranger posture — the 'don't repeat stuff' text). Uncheck for a trusted line like your own number, so she can be fully herself.">?</span></label>
                </div>
                <div class="sched-field rt-phone-only">
                    <label>Elevate <span class="help-tip" data-tip="How a caller on this rule proves by voice that they are you, and unlocks tools. Tick one or more: a caller may use any that is ticked. 3 tries per call, and 6 wrong keys within an hour close the rule to everyone until they age out. Elevation ends at hangup.">?</span></label>
                    <div style="${RADROW}">
                        ${kindBox('password', 'Password (insecure)', 'A fixed passphrase (&quot;the key is alligator three&quot;). The phone company, and anyone else who hears one call, can say it again.')}
                        ${kindBox('authenticator', 'Authenticator', 'The 6 digits an authenticator app on your phone shows. New every 30 seconds, and each code works once. The strongest of the three.')}
                        ${kindBox('mental', 'Mental key', 'A phrase of 31 or more words you know by heart. You say the word of the day, the word of the hour and a count. Nothing to carry. Each call gives two of its words away, so change the phrase now and then.')}
                    </div>
                </div>
                <div id="rt-elev-fields" class="rt-phone-only" style="display:${elevKinds0.length ? 'block' : 'none'};margin:2px 0 8px 22px">
                    <div class="sched-field" data-elev="password">
                        <label>Passphrase <span class="help-tip" data-tip="Use a word + a number (e.g. alligator3) — the number must be heard exactly, which is what makes it hard to guess.">?</span></label>
                        <input type="password" id="rt-elev-key" value="${_esc(secretState(tc.elevate_key) ? '' : (tc.elevate_key || ''))}" placeholder="${SECRET_HINT[secretState(tc.elevate_key)] || 'e.g. alligator3'}" autocomplete="new-password">
                    </div>
                    <div class="sched-field" data-elev="authenticator">
                        <label>Authenticator <span class="help-tip" data-tip="Scan the QR code once with an authenticator app (Aegis, Google Authenticator, 1Password...). On a call, read her the 6 digits it shows: &quot;the key is four eight one nine zero three&quot;.">?</span></label>
                        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                            <span id="rt-totp-state" class="text-muted" style="font-size:var(--font-sm)"></span>
                            <button type="button" class="btn-sm" id="rt-totp-show">Set up</button>
                            <button type="button" class="btn-sm" id="rt-totp-new">New setup</button>
                        </div>
                        <div id="rt-totp-box" style="display:none;margin-top:8px"></div>
                    </div>
                    <div class="sched-field" data-elev="mental">
                        <label>Mental key <span class="help-tip" data-tip="On a call you say three things: the word of the day (on the 16th, word 16), the word of the hour (1 pm = word 13, midnight = word 24) and the count (1 the first time in that hour). A second key in the same hour uses the word AFTER the hour's word, and the count 2. Every word counts, the small ones too. Pick a line nobody would look for: two words of a famous one are enough to find the rest.">?</span></label>
                        <details id="rt-phrase-wrap" ${tc.elevate_phrase && secretState(tc.elevate_phrase) !== 'locked' ? '' : 'open'}>
                            <summary class="text-muted" style="cursor:pointer;font-size:var(--font-sm)" id="rt-phrase-sum">${secretState(tc.elevate_phrase) ? 'Your phrase' : (tc.elevate_phrase ? 'Your phrase (saved, click to show)' : 'Your phrase')}</summary>
                            <textarea id="rt-elev-phrase" rows="3" placeholder="${SECRET_HINT[secretState(tc.elevate_phrase)] || '31 or more words you know by heart'}" autocomplete="off" spellcheck="false" style="margin-top:6px">${_esc(secretState(tc.elevate_phrase) ? '' : (tc.elevate_phrase || ''))}</textarea>
                            <div id="rt-phrase-report" style="font-size:var(--font-sm);margin-top:6px"></div>
                        </details>
                    </div>
                    <div class="sched-field">
                        <label>Unlocks toolset <span class="help-tip" data-tip="The key opens THIS toolset and nothing else (a caller naming another one is overridden). 'none' = the caller must name a toolset — not recommended.">?</span></label>
                        <select id="rt-elev-toolset">${toolsetOpts(tc.elevate_toolset || 'none')}</select>
                    </div>
                </div>

                <div style="font-size:var(--font-sm);opacity:.85;margin-top:4px">ⓘ A session is an outside line. Tools default to <b>none</b> — grant them on purpose.</div>

                <details style="margin-top:12px"><summary class="text-muted" style="cursor:pointer;font-size:var(--font-sm)">Advanced · Caller trust</summary>
                    <div class="text-muted" style="font-size:var(--font-sm);padding:8px 0">Per-caller trust tiers and voice unlock are coming. For now, capability comes from the chat above.</div>
                </details>
            </div>
            <div class="sched-editor-footer">
                <button class="btn-sm" data-action="close">Cancel</button>
                <button class="btn-primary" id="rt-save">${isEdit ? 'Save' : 'Create Realtime'}</button>
            </div>
        </div>`;

    document.body.appendChild(modal);

    // ── Tooltips ──
    const tipEl = document.createElement('div');
    tipEl.className = 'help-tip-popup';
    document.body.appendChild(tipEl);
    modal.addEventListener('mouseover', e => {
        const tip = e.target.closest('.help-tip');
        if (!tip?.dataset.tip) return;
        tipEl.textContent = tip.dataset.tip; tipEl.style.display = 'block';
        const r = tip.getBoundingClientRect();
        tipEl.style.left = (r.left + r.width / 2) + 'px'; tipEl.style.top = (r.top - 6) + 'px';
    });
    modal.addEventListener('mouseout', e => { if (e.target.closest('.help-tip')) tipEl.style.display = 'none'; });

    const close = () => { modal.remove(); tipEl.remove(); };
    modal.querySelectorAll('[data-action="close"]').forEach(b => b.addEventListener('click', close));
    modal.addEventListener('click', e => { if (e.target === modal) close(); });

    // ── Emoji picker ──
    const emojiBtn = modal.querySelector('#rt-emoji-btn');
    emojiBtn.addEventListener('click', e => {
        e.stopPropagation();
        const wrap = modal.querySelector('#rt-emoji-wrap');
        wrap.querySelector('.sched-hb-emoji-picker')?.remove();
        const picker = document.createElement('div');
        picker.className = 'sched-hb-emoji-picker';
        picker.innerHTML = `<div class="sched-hb-emoji-grid">${RT_EMOJIS.map(em => `<button class="sched-hb-emoji-opt" data-emoji="${em}">${em}</button>`).join('')}</div>`;
        wrap.appendChild(picker);
        picker.addEventListener('click', ev => {
            const opt = ev.target.closest('.sched-hb-emoji-opt');
            if (opt) { emojiBtn.textContent = opt.dataset.emoji; picker.remove(); }
        });
        const cp = ev => { if (!picker.contains(ev.target) && ev.target !== emojiBtn) { picker.remove(); document.removeEventListener('click', cp); } };
        setTimeout(() => document.addEventListener('click', cp), 0);
    });

    // ── Sub-source: render + load per selected source ──
    const subField = modal.querySelector('#rt-subsource-field');
    const subLabel = modal.querySelector('#rt-subsource-label');
    const subSel = modal.querySelector('#rt-subsource');
    const extraBox = modal.querySelector('#rt-extra-fields');
    const currentSource = () => sources.find(s => s.name === modal.querySelector('#rt-source').value);
    // ── Elevate: the kinds of key a caller may use, and each one's setup ──
    // The checking and the QR code are the source plugin's (its routes
    // elevate/phrase and elevate/authenticator); what is set here is saved
    // with the rule.
    let totpSeed = tc.elevate_totp || '';
    // What the rule held when this editor opened. A key that could not be read then is a stand-in here
    // (secretState): its field is shown empty, and left alone it goes back as it came.
    const held = { key: tc.elevate_key || '', totp: tc.elevate_totp || '', phrase: tc.elevate_phrase || '' };
    const elevKinds = () => [...modal.querySelectorAll('.rt-elev-kind:checked')].map(b => b.value);
    async function elevAsk(path, body) {
        const res = await fetch(`/api/plugin/${currentSource()?.plugin || 'twilio-voice'}/elevate/${path}`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        if (!res.ok) throw await responseError(res);
        return res.json();
    }
    function syncElev() {
        const kinds = elevKinds();
        modal.querySelector('#rt-elev-fields').style.display = (_phoneStyle(currentSource()) && kinds.length) ? 'block' : 'none';
        modal.querySelectorAll('[data-elev]').forEach(el => { el.style.display = kinds.includes(el.dataset.elev) ? '' : 'none'; });
        const unread = secretState(totpSeed);       // set up, and not readable now: no QR code can be made from a stand-in
        modal.querySelector('#rt-totp-state').textContent = unread === 'waiting' ? 'set up (being read from the key store)'
            : unread === 'locked' ? 'set up, but it could not be read: make a new setup'
            : totpSeed ? '✓ set up' : 'not set up yet';
        modal.querySelector('#rt-totp-show').textContent = totpSeed ? 'Show QR code' : 'Set up';
        modal.querySelector('#rt-totp-show').style.display = unread ? 'none' : '';
        modal.querySelector('#rt-totp-new').style.display = totpSeed ? '' : 'none';
    }
    async function showTotp(fresh) {
        const box = modal.querySelector('#rt-totp-box');
        box.style.display = 'block';
        box.textContent = 'Loading…';
        let data;
        try {
            data = await elevAsk('authenticator', {
                seed: fresh ? '' : totpSeed,
                label: subSel.selectedOptions[0]?.value ? subSel.selectedOptions[0].textContent : modal.querySelector('#rt-name').value.trim() });
        } catch (e) { box.textContent = e.message; return; }
        if (!data.ok) { box.textContent = data.error || 'Could not set up the authenticator.'; return; }
        totpSeed = data.seed;
        syncElev();
        box.textContent = '';
        if (data.png) {
            const img = document.createElement('img');
            img.src = `data:image/png;base64,${data.png}`;
            img.alt = 'QR code for your authenticator app';
            img.style.cssText = 'display:block;width:190px;height:190px;border-radius:8px;image-rendering:pixelated';
            box.append(img);
        } else if (data.missing) {
            const note = document.createElement('div');
            note.className = 'text-muted';
            note.style.fontSize = 'var(--font-sm)';
            note.textContent = 'The QR code maker is not installed. Type the setup key into your app, or ';
            const btn = document.createElement('button');
            btn.type = 'button'; btn.className = 'btn-sm'; btn.textContent = 'Install it';
            btn.addEventListener('click', async () => {
                try {
                    const { ensureExtra } = await import('./extras.js');
                    if (await ensureExtra(`plugin:${currentSource()?.plugin || 'twilio-voice'}`)) showTotp(false);
                } catch (e) { showToast(e.message, 'error'); }
            });
            note.append(btn);
            box.append(note);
        }
        const key = document.createElement('div');
        key.style.cssText = 'margin-top:6px;font-size:var(--font-sm)';
        key.textContent = 'Setup key: ';
        const code = document.createElement('code');
        code.textContent = (data.seed.match(/.{1,4}/g) || []).join(' ');
        code.style.cssText = 'user-select:all;word-break:break-all';
        key.append(code);
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap';
        const inp = document.createElement('input');
        inp.type = 'text'; inp.inputMode = 'numeric'; inp.placeholder = '6 digits from the app'; inp.autocomplete = 'off';
        inp.style.cssText = 'width:170px';
        const check = document.createElement('button');
        check.type = 'button'; check.className = 'btn-sm'; check.textContent = 'Check';
        const said = document.createElement('span');
        said.style.fontSize = 'var(--font-sm)';
        check.addEventListener('click', async () => {
            if (!inp.value.trim()) return;
            try {
                const r = await elevAsk('authenticator', { seed: totpSeed, code: inp.value.trim() });
                said.textContent = r.checked ? '✓ That is the right code. Save the rule to keep this setup.'
                    : '✗ Not the code for this setup. Scan again, and check the phone’s clock.';
            } catch (e) { said.textContent = e.message; }
        });
        row.append(inp, check, said);
        box.append(key, row);
    }
    let phraseTimer = null, phraseAsk = 0;
    async function phraseReport() {
        const box = modal.querySelector('#rt-phrase-report');
        const sum = modal.querySelector('#rt-phrase-sum');
        const text = modal.querySelector('#rt-elev-phrase').value.trim();
        const mine = ++phraseAsk;
        if (!text) { box.textContent = ''; sum.textContent = 'Your phrase'; return; }
        let data;
        try { data = await elevAsk('phrase', { phrase: text }); }
        catch (e) { if (mine === phraseAsk) box.textContent = e.message; return; }
        if (mine !== phraseAsk) return;               // typed on meanwhile
        sum.textContent = `Your phrase (${data.count} words)`;
        box.textContent = '';
        const list = document.createElement('div');
        list.style.cssText = 'display:flex;flex-wrap:wrap;gap:2px 12px;line-height:1.6';
        for (const w of data.words || []) {
            const el = document.createElement('span');
            const n = document.createElement('span');
            n.className = 'text-muted';
            n.textContent = `${w.n} `;
            el.append(n, w.word);
            if (w.weak) { el.style.opacity = '.6'; el.title = `A weak place (${w.weak}): it is matched loosely on a phone line, so it guards less.`; }
            list.append(el);
        }
        const note = document.createElement('div');
        note.style.marginTop = '6px';
        if (data.ok) {
            note.textContent = `Right now you would say word ${data.day}, then word ${data.hour}, then “1”. `
                + 'A second time in the same hour: the word after the hour’s, and “2”.';
        } else {
            note.textContent = data.error;
            note.style.color = 'var(--error)';
        }
        box.append(list, note);
    }

    // Phone-style sources keep the caller / routing / greeting blocks; any
    // other realtime source shows its own declared fields and the session
    // config (prompt / tools / provider / model) with no routing choice.
    function syncShape() {
        const src = currentSource();
        const phone = _phoneStyle(src);
        modal.querySelectorAll('.rt-phone-only').forEach(el => {
            if (el.id !== 'rt-elev-fields') el.style.display = phone ? '' : 'none';
        });
        syncElev();
        _renderExtraFields(extraBox, src, tc.source === src?.name ? tc : {});
        // Daemon-style filter rows say WHERE a non-phone rule applies (the phone
        // keeps its Callers sugar). The first build seeds from the saved rule; a
        // source flip keeps what has been typed.
        const filterBlock = modal.querySelector('#rt-filter-block');
        const fields = (!phone && src?.filter_fields?.length) ? src.filter_fields : null;
        filterBlock.style.display = fields ? '' : 'none';
        if (fields) {
            const seed = filterBlock.dataset.built
                ? readFilterRows(modal, '#rt-filter-rows', { partial: true })
                : ((tc.source === src?.name && tc.filter) || {});
            buildFilterRows(modal, '#rt-filter-rows', seed, fields);
            filterBlock.dataset.built = '1';
        }
        if (!phone) {
            modal.querySelector('#rt-route-label').textContent = 'The session';
            modal.querySelector('#rt-saved').style.display = 'none';
            modal.querySelector('#rt-ephemeral').style.display = 'block';
        } else {
            modal.querySelector('#rt-route-label').textContent = 'Where the session runs';
            const eph = modal.querySelector('input[name="rt-route"]:checked').value === 'ephemeral';
            modal.querySelector('#rt-saved').style.display = eph ? 'none' : 'block';
            modal.querySelector('#rt-ephemeral').style.display = eph ? 'block' : 'none';
        }
    }
    async function syncSubSource(preselect) {
        const src = currentSource();
        syncShape();
        const sf = _subSourceField(src);
        if (!sf) { subField.style.display = 'none'; subSel.dataset.key = ''; return; }
        subField.style.display = 'block';
        subLabel.textContent = sf.label || 'Endpoint';
        subSel.dataset.key = sf.key;
        subSel.innerHTML = '<option value="">Loading…</option>';
        try {
            const res = await fetch(sf.dynamic);
            const data = await res.json();
            const options = data.accounts || data.options || data || [];
            subSel.innerHTML = '<option value="">Select…</option>';
            for (const o of options) {
                const ov = typeof o === 'string' ? o : (o.value || o.id || o.name);
                const ol = typeof o === 'string' ? o : (o.label || o.name || o.value);
                const opt = document.createElement('option');
                opt.value = ov; opt.textContent = ol;
                subSel.appendChild(opt);
            }
            if (preselect) subSel.value = preselect;
        } catch { subSel.innerHTML = '<option value="">Could not load options</option>'; }
    }
    modal.querySelector('#rt-source').addEventListener('change', () => syncSubSource(null));
    wireFilterRows(modal, '#rt-filter-rows', '#rt-filter-add', '#rt-filter-preview');   // before the first build (preview stamp)
    const initSub = _subSourceField(sources.find(s => s.name === curSource));
    await syncSubSource(initSub ? tc[initSub.key] : null);

    // ── Voice options (async — the placeholder "Default voice" stands alone until loaded) ──
    (async () => {
        try {
            const res = await fetch('/api/tts/voices');
            const data = await res.json();
            const voiceSel = modal.querySelector('#rt-voice');
            for (const v of (data.voices || [])) {
                // Kokoro entries are {voice_id, name, category} — SAVE the id,
                // SHOW the name (storing the name was the silent-Alfred bug).
                const val = typeof v === 'string' ? v : (v.voice_id || v.id || v.value || v.name);
                if (!val) continue;
                const opt = document.createElement('option');
                opt.value = val;
                const label = typeof v === 'string' ? v : (v.name || v.label || val);
                opt.textContent = v.category ? `${label} (${v.category})` : label;
                voiceSel.appendChild(opt);
            }
            if (tc.tts_voice) voiceSel.value = tc.tts_voice;
        } catch { /* leave "Default voice" alone */ }
    })();

    // ── Callers radio ──
    modal.querySelectorAll('input[name="rt-callers"]').forEach(r => r.addEventListener('change', () => {
        modal.querySelector('#rt-callers-list').style.display =
            modal.querySelector('input[name="rt-callers"]:checked').value === 'only' ? 'block' : 'none';
    }));

    // ── Routing radio ──
    modal.querySelectorAll('input[name="rt-route"]').forEach(r => r.addEventListener('change', () => {
        const eph = modal.querySelector('input[name="rt-route"]:checked').value === 'ephemeral';
        modal.querySelector('#rt-saved').style.display = eph ? 'none' : 'block';
        modal.querySelector('#rt-ephemeral').style.display = eph ? 'block' : 'none';
    }));

    // ── Saved-chat mirror ──
    const mirror = modal.querySelector('#rt-mirror');
    async function showMirror(name) {
        if (!name) { mirror.innerHTML = ''; return; }
        try {
            const res = await fetch(`/api/chats/${encodeURIComponent(name)}/settings`);
            if (!res.ok) throw await responseError(res);
            // Route shape is {settings: {...}} — reading the top level made
            // EVERY chat render "tools: none", including armed ones.
            const s = (await res.json()).settings || {};
            const tools = s.toolset || 'none';
            const armed = tools && tools !== 'none';
            mirror.innerHTML = `runs as <b>${_esc(name)}</b> — prompt: ${_esc(s.prompt || 'default')} · ` +
                `tools: <span style="color:${armed ? 'var(--warning, #e08a2b)' : 'inherit'};font-weight:${armed ? '600' : '400'}">${_esc(tools)}</span> · ` +
                `model: ${_esc(s.llm_primary || 'auto')}${s.llm_model ? ' / ' + _esc(s.llm_model) : ''}<br><span style="opacity:.7">to change, edit that chat</span>`;
        } catch { mirror.innerHTML = '<span style="opacity:.7">(could not read chat settings)</span>'; }
    }
    const chatSel = modal.querySelector('#rt-chat');
    chatSel.addEventListener('change', () => showMirror(chatSel.value));
    if (chatSel.value) showMirror(chatSel.value);

    // ── + new chat: create inline, born with NONE toolset, select + stay ──
    modal.querySelector('#rt-newchat').addEventListener('click', async () => {
        const name = prompt('New chat name:');
        if (!name || !name.trim()) return;
        const clean = name.trim();
        try {
            // Server sanitizes the name — use ITS spelling or the settings
            // PUT below targets a chat that doesn't exist.
            const created = await createChat(clean);
            const chatName = (created && created.name) || clean;
            // Body must be {settings:{...}} and the response must be
            // CHECKED: the old flat body 400'd silently and the chat
            // answered the phone with the FULL default toolset while the
            // toast said "no tools" (hunt 2026-08-17, the day-ruiner).
            const res = await fetch(`/api/chats/${encodeURIComponent(chatName)}/settings`, {
                method: 'PUT', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ settings: { toolset: 'none' } }),
            });
            if (!res.ok) {
                showToast(`Chat "${chatName}" created but DISARMING FAILED — `
                    + `it has the default toolset. Edit the chat before pointing `
                    + `a number at it.`, 'error', 8000);
                return;
            }
            const opt = document.createElement('option');
            opt.value = chatName; opt.textContent = chatName;
            chatSel.appendChild(opt); chatSel.value = chatName;
            showMirror(chatName);
            showToast(`Chat "${chatName}" created (no tools)`, 'success', 2500);
        } catch (e) { showToast('Could not create chat', 'error'); }
    });

    // ── Elevate: each kind's fields show when it is ticked ──
    modal.querySelectorAll('.rt-elev-kind').forEach(b => b.addEventListener('change', syncElev));
    modal.querySelector('#rt-totp-show').addEventListener('click', () => showTotp(false));
    modal.querySelector('#rt-totp-new').addEventListener('click', () => {
        if (confirm('Make a new authenticator setup? Once you save, the one in your app stops working and you scan the new code.')) showTotp(true);
    });
    modal.querySelector('#rt-elev-phrase').addEventListener('input', () => {
        clearTimeout(phraseTimer);
        phraseTimer = setTimeout(phraseReport, 400);
    });
    modal.querySelector('#rt-phrase-wrap').addEventListener('toggle', e => { if (e.target.open) phraseReport(); });

    // ── Tools orange when armed (per-caller) ──
    const toolSel = modal.querySelector('#rt-toolset');
    const armTools = () => {
        const armed = toolSel.value && toolSel.value !== 'none';
        toolSel.style.color = armed ? 'var(--warning, #e08a2b)' : '';
        toolSel.style.borderColor = armed ? 'var(--warning, #e08a2b)' : '';
    };
    toolSel.addEventListener('change', armTools); armTools();

    // ── Mind scope dropdowns (per-caller) ──
    const scopeContainer = modal.querySelector('#rt-scope-dropdowns');
    if (scopeContainer && scopeDeclarations.length) {
        renderScopeDropdowns(scopeContainer, scopeDeclarations, t, { idPrefix: 'rt-', enabledPlugins });
        await populateScopeOptions(scopeContainer, scopeDeclarations, scopeData, t, { idPrefix: 'rt-', enabledPlugins });
    }

    // ── Delete ──
    if (isEdit) modal.querySelector('#rt-delete')?.addEventListener('click', async () => {
        if (!confirm(`Delete "${t.name}"?`)) return;
        try { await deleteTask(t.id); close(); refresh?.(); } catch { showToast('Delete failed', 'error'); }
    });

    // ── Save ──
    modal.querySelector('#rt-save').addEventListener('click', async () => {
        const name = modal.querySelector('#rt-name').value.trim();
        if (!name) { alert('Name is required'); return; }
        const source = modal.querySelector('#rt-source').value;
        if (!source) { alert('Source is required'); return; }
        const subKey = subSel.dataset.key;
        const subVal = subSel.value;
        if (subKey && !subVal) { alert(`${subLabel.textContent} is required`); return; }

        const phone = _phoneStyle(currentSource());
        const extra = _readExtraFields(extraBox);
        for (const el of extraBox.querySelectorAll('[data-required="1"]')) {
            if (!String(el.value || '').trim()) { alert(`${el.dataset.label} is required`); return; }
        }
        if (!phone) {
            // A non-phone realtime source: its own fields + the session config.
            const filter = readFilterRows(modal, '#rt-filter-rows');
            const trigger_config = { source, filter: Object.keys(filter).length ? filter : null, ...extra };
            if (subKey) trigger_config[subKey] = subVal;
            const scopeFields = scopeContainer ? readScopeSettingsFromDom(scopeContainer, { missingValue: 'none' }) : {};
            const data = {
                name, type: 'daemon', emoji: emojiBtn.textContent.trim() || '⚡',
                initial_message: '', trigger_config,
                schedule: '0 0 31 2 *', chance: 100, active_hours_start: null, active_hours_end: null,
                chat_target: '',
                prompt: modal.querySelector('#rt-prompt').value || 'default',
                toolset: modal.querySelector('#rt-toolset').value || 'none',
                provider: modal.querySelector('#rt-provider').value || 'auto',
                model: modal.querySelector('#rt-model').value.trim() || '',
                persona: '',
                voice: '', context_limit: 0, max_parallel_tools: 0, max_tool_rounds: 0, max_runs: 0,
                ...scopeFields,
            };
            try {
                if (isEdit) await updateTask(t.id, data);
                else await createTask(data);
                close(); refresh?.();
            } catch (e) { showToast(e?.message ? `Save failed: ${e.message}` : 'Save failed', 'error'); }
            return;
        }

        const callersOnly = modal.querySelector('input[name="rt-callers"]:checked').value === 'only';
        const callerList = modal.querySelector('#rt-callers-list').value.trim();
        const filter = (callersOnly && callerList) ? { caller: callerList } : null;

        const kinds = elevKinds();
        const allowElev = kinds.length > 0;
        // a field left empty over a saved key that could not be shown: the stand-in goes back as it came
        const elevKey = modal.querySelector('#rt-elev-key').value.trim() || (secretState(held.key) ? held.key : '');
        const elevPhrase = modal.querySelector('#rt-elev-phrase').value.trim() || (secretState(held.phrase) ? held.phrase : '');
        if (kinds.includes('password') && !elevKey) { alert('Password is ticked but no passphrase is set.'); return; }
        if (kinds.includes('authenticator') && !totpSeed) { alert('Authenticator is ticked but not set up yet: click Set up and scan the code.'); return; }
        // Unticking a kind takes its saved key off the rule. A waiting mental key could not pass the word
        // count, and unticking it to get past that erased the real phrase without a word.
        const dropped = [['password', held.key, 'Password'], ['authenticator', held.totp, 'Authenticator'], ['mental', held.phrase, 'Mental key']]
            .filter(([kind, saved]) => saved && !kinds.includes(kind)).map(row => row[2]);
        if (dropped.length && !confirm(`${dropped.join(' and ')} ${dropped.length > 1 ? 'are' : 'is'} unticked. Saving removes ${dropped.length > 1 ? 'their saved keys' : 'its saved key'} from this rule.\n\nRemove?`)) return;
        if (kinds.includes('mental') && elevPhrase !== held.phrase) {      // unchanged: it was counted when it was saved
            try {
                const counted = await elevAsk('phrase', { phrase: elevPhrase });
                if (!counted.ok) { alert(counted.error || 'The mental key needs a longer phrase.'); return; }
            } catch (e) { alert(e.message); return; }
        }
        // 'none' in the unlock dropdown means NO lock (caller names the toolset) — store as blank.
        const elevTsRaw = modal.querySelector('#rt-elev-toolset').value || '';
        const elevTs = elevTsRaw === 'none' ? '' : elevTsRaw;

        const eph = modal.querySelector('input[name="rt-route"]:checked').value === 'ephemeral';
        const scopeFields = (eph && scopeContainer) ? readScopeSettingsFromDom(scopeContainer, { missingValue: 'none' }) : {};

        const trigger_config = {
            source, filter, greeting: modal.querySelector('#rt-greeting').value.trim(),
            tts_voice: modal.querySelector('#rt-voice').value || '',
            phone_note: modal.querySelector('#rt-phone-note').value.trim(),
            public_line: modal.querySelector('#rt-public').checked,
            allow_elevation: allowElev,
            elevate_methods: kinds,
            elevate_key: kinds.includes('password') ? elevKey : '',
            elevate_totp: kinds.includes('authenticator') ? totpSeed : '',
            elevate_phrase: kinds.includes('mental') ? elevPhrase : '',
            elevate_toolset: allowElev ? elevTs : '',
            ephemeral: eph,
            ephemeral_minutes: eph ? (parseInt(modal.querySelector('#rt-ttl').value) || 0) : 10,
        };
        if (subKey) trigger_config[subKey] = subVal;
        Object.assign(trigger_config, extra);

        // Vault hunt U1: while the vault is sealed a private target serves
        // as '__locked__' — the synthetic option above keeps it selected so
        // this save round-trips the sentinel (the scheduler's keep-existing
        // guard preserves the real target). And saved mode with NO chat
        // picked must not silently write an empty target.
        const rtChatVal = modal.querySelector('#rt-chat').value || '';
        if (!eph && !rtChatVal) {
            showToast('Pick a chat for this rule (or switch to per-caller)', 'error');
            return;
        }

        const data = {
            name, type: 'daemon', emoji: emojiBtn.textContent.trim() || '📞',
            initial_message: '',
            trigger_config,
            schedule: '0 0 31 2 *', chance: 100, active_hours_start: null, active_hours_end: null,
            // Saved mode: behavior is the chat's (A1). Per-caller: these seed the throwaway chat.
            chat_target: eph ? '' : rtChatVal,
            prompt: eph ? (modal.querySelector('#rt-prompt').value || 'default') : 'default',
            toolset: eph ? (modal.querySelector('#rt-toolset').value || 'none') : 'none',
            provider: eph ? (modal.querySelector('#rt-provider').value || 'auto') : 'auto',
            model: eph ? (modal.querySelector('#rt-model').value.trim() || '') : '',
            persona: '',
            voice: '', context_limit: 0, max_parallel_tools: 0, max_tool_rounds: 0, max_runs: 0,
            ...scopeFields,
        };

        try {
            if (isEdit) await updateTask(t.id, data);
            else await createTask(data);
            close(); refresh?.();
        } catch (e) { showToast(e?.message ? `Save failed: ${e.message}` : 'Save failed', 'error'); }
    });
}
