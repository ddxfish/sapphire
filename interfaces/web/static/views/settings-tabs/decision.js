// settings-tabs/decision.js - the decision engine (core/decisions).
// Cards from the registry (core, plugin, and every LLM provider whose card has
// the Decisions tick), the active engine's fields, a Test (text and image) and
// a status line. Mirrors embedding.js.
import { renderProviderTab, attachProviderListeners, mergeRegistryProviders, providerSignature } from '../../shared/provider-selector.js';
import { editableFocused } from '../../shared/dom-guard.js';
import { escapeHtml } from '../../shared/modal.js';

let _mergedConfig = null;

const ADV = ['DECISION_TIMEOUT', 'DECISION_SOFT_CAP', 'DECISION_HARD_CAP', 'DECISION_LOG'];

const tabConfig = {
    providerKey: 'DECISION_PROVIDER',
    disabledMessage: 'No decision engine. Plugins that ask for decisions use their own fallback. '
        + 'Pick a server here, or tick "Decisions" on an LLM provider\'s card on the LLM page.',
    providers: {
        none: { label: 'Disabled', essentialKeys: [], advancedKeys: [] },
        systemone: { label: 'SystemOne server', is_local: true, blurb: 'LM Studio, llama.cpp, Ollama or Kev serve (/v1/systemone).',
                     essentialKeys: ['DECISION_API_URL', 'DECISION_MODEL'], advancedKeys: ['DECISION_API_KEY'] },
        openai: { label: 'OpenAI-style Decisions', is_local: false, blurb: 'OpenAI, OpenRouter, or LM Studio\'s /v1/decisions.',
                  essentialKeys: ['DECISION_API_URL', 'DECISION_MODEL', 'DECISION_API_KEY'], advancedKeys: [] },
        gemini: { label: 'Gemini Decisions', is_local: false, blurb: 'Google\'s Decisions API with its own key.',
                  essentialKeys: ['DECISION_MODEL', 'DECISION_API_KEY'], advancedKeys: [] },
    },
    commonKeys: [],
    commonAdvancedKeys: ADV,
};

// LLM-provider engines live on the LLM page: no fields here, no plugin form.
function _llmCards(cfg) {
    for (const [k, def] of Object.entries(cfg.providers)) {
        if (!k.startsWith('llm:')) continue;
        def._plugin = false;
        def.essentialKeys = [];
        def.advancedKeys = [];
    }
    return cfg;
}

const _pct = p => `${Math.round((p || 0) * 100)}%`;

function _answerHtml(d) {
    const a = d.answer;
    const rows = Object.entries(a.probs || {}).sort((x, y) => y[1] - x[1]).map(([k, p]) => `
        <div style="display:flex;align-items:center;gap:8px;font-size:var(--font-sm)">
            <span style="width:56px">${escapeHtml(k)}</span>
            <span style="flex:1;height:8px;background:var(--color-bg-alt,#333);border-radius:4px;overflow:hidden">
                <span style="display:block;height:100%;width:${_pct(p)};background:${k === a.pick ? 'var(--color-success,#4caf50)' : 'var(--text-muted,#888)'}"></span>
            </span>
            <span style="width:40px;text-align:right">${_pct(p)}</span>
        </div>`).join('');
    const verdict = d.right ? '✓ right' : `✗ expected ${escapeHtml(d.expected)}`;
    return `<div style="margin-top:6px"><b>${escapeHtml(a.pick)}</b> · ${verdict} · ${d.ms} ms
        · confidence ${_pct(a.confidence)}</div><div style="margin-top:6px;max-width:420px">${rows}</div>`;
}

async function _test(el, image) {
    const box = el.querySelector('#decision-test-result');
    const btns = el.querySelectorAll('.decision-test-btn');
    btns.forEach(b => b.disabled = true);
    box.style.color = '';
    box.textContent = image ? 'Asking about a blue picture…' : 'Asking about a starving villager…';
    try {
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        const res = await fetch('/api/decision/test', {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
            body: JSON.stringify({ image }),
        });
        if (!res.ok) throw new Error(`Server error (${res.status})`);
        const d = await res.json();
        if (d.success) box.innerHTML = _answerHtml(d);
        else { box.style.color = 'var(--color-error,#f44336)'; box.textContent = d.error || 'Test failed'; }
    } catch (e) {
        box.style.color = 'var(--color-error,#f44336)';
        box.textContent = `Error: ${e.message}`;
    }
    btns.forEach(b => b.disabled = false);
    _status(el);
}

async function _status(el) {
    const box = el.querySelector('#decision-status');
    if (!box) return;
    try {
        const res = await fetch('/api/decision/status');
        if (!res.ok) return;
        const s = await res.json();
        const st = s.stats || {};
        const where = s.provider === 'none' ? 'off' : `${escapeHtml(s.describe)} ${s.is_far ? '☁️ cloud' : '🏠 local'}`;
        const ok = st.calls - st.errors;
        let html = `<b>Engine:</b> ${where}`;
        if (!s.known && s.provider !== 'none') html += ` <span style="color:var(--color-warning,#f59e0b)">(its provider isn't loaded: callers get no answer)</span>`;
        html += `<br><b>Since start:</b> ${ok} answered · ${st.errors} failed · ${st.refused} refused`
             + (st.avg_ms != null ? ` · avg ${st.avg_ms} ms` : '');
        if (s.is_far) html += `<br><b>Cloud calls last minute:</b> ${s.cloud_calls_last_minute} (warn ${s.soft_cap || 'never'}, refuse ${s.hard_cap || 'never'})`;
        if (st.last_error) html += `<br><span style="color:var(--text-muted)">Last error: ${escapeHtml(st.last_error)}</span>`;
        if (s.log) html += `<br>Recording decisions to user/decisions/.`;
        box.innerHTML = html;
    } catch {}
}

export default {
    id: 'decision',
    name: 'Decisions',
    icon: '⚖️',
    description: 'Decision engine: fast yes/no, pick-one and rating answers for plugins',

    render(ctx) {
        const cfg = _mergedConfig || tabConfig;
        let html = renderProviderTab(cfg, ctx);
        const cur = ctx.pendingChanges?.DECISION_PROVIDER ?? ctx.settings?.DECISION_PROVIDER ?? 'none';
        if (String(cur).startsWith('llm:')) {
            html += `<p class="setting-help" style="padding:4px 0">This engine is an LLM provider's server and key with a decision model
                named on its card. Change the model on the <a href="#" id="decision-to-llm">LLM page</a> (its ⚖ Decisions tick).</p>`;
        }
        html += `
            <div style="margin-top:1rem">
                <button class="btn btn-secondary decision-test-btn" id="decision-test-btn" style="width:auto">Test</button>
                <button class="btn btn-secondary decision-test-btn" id="decision-test-img" style="width:auto;margin-left:8px"
                        title="Sends a small blue picture. Not every decision model can see.">Test with an image</button>
                <div id="decision-test-result" style="margin-top:6px;font-size:var(--font-sm)"></div>
                <div id="decision-status" class="setting-help" style="margin-top:10px;padding:8px 12px;border-radius:6px;background:var(--color-bg-alt,#222);font-size:var(--font-sm)">…</div>
                <p class="setting-help" style="margin-top:8px;opacity:0.8">Save first, then Test: it asks the saved engine.
                A decision model is its own kind of model (Kev, d1-omni, gemini-decision-2…): chat models can't answer here.</p>
            </div>`;
        return html;
    },

    async attachListeners(ctx, el) {
        const painted = providerSignature(_mergedConfig || tabConfig);
        _mergedConfig = _llmCards(await mergeRegistryProviders(tabConfig));
        if (ctx.isTabActive?.(this.id) === false) return;
        if (providerSignature(_mergedConfig) !== painted && !editableFocused(el)) {
            const body = el.querySelector('.settings-tab-body') || el;
            body.innerHTML = this.render(ctx);
            if (ctx.attachAccordionListeners) ctx.attachAccordionListeners(el);
        }
        attachProviderListeners(_mergedConfig, ctx, el, this);
        const url = el.querySelector('[data-key="DECISION_API_URL"]');
        if (url) url.placeholder = 'http://127.0.0.1:1234/v1';
        const model = el.querySelector('[data-key="DECISION_MODEL"]');
        if (model) model.placeholder = 'd1-omni-2b · kev-4b · gemini-decision-2';
        el.querySelector('#decision-test-btn')?.addEventListener('click', () => _test(el, false));
        el.querySelector('#decision-test-img')?.addEventListener('click', () => _test(el, true));
        el.querySelector('#decision-to-llm')?.addEventListener('click', e => { e.preventDefault(); ctx.navigate?.('llm'); });
        _status(el);
    }
};
