// shared/decision-cap.js - the ⚖ Decisions tick on an LLM provider's card.
//
// Ticked, the provider's server and key also serve a DECISION model (named
// here), and it appears as an engine on the Decisions tab (`llm:<key>`).
// Saved as the provider's `capabilities.decisions` = {enabled, model, dialect}:
// a capability block, so other capabilities (speech, ...) can sit beside it
// when the LLM page grows into a Providers page. Core cards and custom cards
// both paint it (decisionCapHtml) and llm.js binds every one (bindDecisionCaps).
import { wordsOf } from './fetch.js';

// The same PUT llm-providers.js makes (not imported: that module paints this one).
async function updateProvider(key, updates) {
    const res = await fetch(`/api/llm/providers/${encodeURIComponent(key)}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(updates),
    });
    if (!res.ok) throw new Error(wordsOf(await res.json().catch(() => ({})), res.status));
    return res.json();
}

const _a = v => String(v ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');

export function decisionCapHtml(key, config = {}) {
    const cap = (config.capabilities || {}).decisions || {};
    const on = !!cap.enabled;
    const id = `dc-list-${String(key).replace(/[^A-Za-z0-9_-]/g, '_')}`;
    const opt = v => `<option value="${v}" ${cap.dialect === v ? 'selected' : ''}>${v}</option>`;
    return `
        <div class="decision-cap" data-provider="${_a(key)}" style="margin:8px 0;padding:8px 10px;border-radius:6px;background:var(--color-bg-alt,rgba(127,127,127,.08))">
            <label class="checkbox-inline" title="Decision models answer yes/no, pick-one and rating questions in milliseconds. They are their own models: name one this server has (Detect lists them).">
                <input type="checkbox" class="dc-on" ${on ? 'checked' : ''}> ⚖ Decisions: this server also runs a decision model
            </label>
            <div class="dc-body" style="${on ? '' : 'display:none;'}margin-top:6px">
                <div class="field-row" style="margin-bottom:6px">
                    <label>Decision model</label>
                    <input type="text" class="dc-model" list="${id}" value="${_a(cap.model)}" placeholder="d1-omni-2b · kev-4b · gemini-decision-2" style="width:100%">
                    <datalist id="${id}"></datalist>
                </div>
                <div class="field-row" style="margin-bottom:6px">
                    <label title="Auto: Gemini speaks gemini, OpenAI and OpenRouter speak openai, a local server speaks systemone.">Dialect</label>
                    <select class="dc-dialect" style="width:100%">
                        <option value="" ${cap.dialect ? '' : 'selected'}>Auto</option>
                        ${opt('systemone')}${opt('openai')}${opt('gemini')}
                    </select>
                </div>
                <button class="btn btn-sm dc-detect" type="button">Detect</button>
                <span class="dc-status text-muted" style="margin-left:8px;font-size:0.85em"></span>
            </div>
        </div>`;
}

export function bindDecisionCaps(root, ctx, mapFor) {
    root.querySelectorAll('.decision-cap').forEach(box => {
        const key = box.dataset.provider;
        const say = (t, color = 'var(--text-muted)') => {
            const s = box.querySelector('.dc-status');
            if (s) { s.textContent = t; s.style.color = color; }
        };
        const save = async () => {
            const map = mapFor(key);
            const stored = (ctx.getValue(map) || {})[key] || {};
            const caps = { ...(stored.capabilities || {}) };
            caps.decisions = {
                enabled: box.querySelector('.dc-on').checked,
                model: box.querySelector('.dc-model').value.trim(),
                dialect: box.querySelector('.dc-dialect').value,
            };
            box.querySelector('.dc-body').style.display = caps.decisions.enabled ? '' : 'none';
            try {
                await updateProvider(key, { capabilities: caps });
                ctx.commitMerge(map, key, { capabilities: caps });
                say('Saved ✓', 'var(--success)');
            } catch (e) {
                say(`Not saved: ${e.message || e}`, 'var(--error)');
            }
        };
        // Own saves only: the custom card's form saves everything on any change below it.
        box.addEventListener('change', e => { e.stopPropagation(); save(); });
        box.addEventListener('click', e => e.stopPropagation());
        box.querySelector('.dc-detect')?.addEventListener('click', async () => {
            say('Looking…');
            try {
                const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
                const res = await fetch('/api/decision/detect', {
                    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
                    body: JSON.stringify({ provider_key: key }),
                });
                if (!res.ok) throw new Error(`Server error (${res.status})`);
                const d = await res.json();
                const list = box.querySelector('datalist');
                if (list) list.innerHTML = (d.models || []).map(m => `<option value="${_a(m)}">`).join('');
                const model = box.querySelector('.dc-model');
                let changed = false;
                if (model && !model.value && d.models?.length) { model.value = d.models[0]; changed = true; }
                const dialects = d.dialects?.length ? ` Speaks: ${d.dialects.join(', ')}.` : '';
                const models = d.models?.length ? ` Models: ${d.models.join(', ')}.` : '';
                say(`${d.note}${dialects}${models}`);
                if (changed) await save();
            } catch (e) {
                say(`Detect failed: ${e.message || e}`, 'var(--error)');
            }
        });
    });
}
