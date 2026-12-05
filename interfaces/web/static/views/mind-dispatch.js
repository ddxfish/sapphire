// views/mind-dispatch.js - Mind view dispatcher. Three Mind flyout ids
// (memories / people / knowledge) point here; the ?view= query param on the
// import URL tells each instance which view it is (distinct URLs = distinct
// module instances, so state below is per-view).
//
// On every show() it probes the mindpalace plugin's status route and delegates
// to the palace or classic implementation. Live probe, not boot-time: a plugin
// toggle mid-session swaps the Mind views on next visit without a reload
// (stale-UI-cache class, 2026-06-24). Classic modules are untouched — this is
// the whole point: zero regression risk to the fallback system.

const params = new URL(import.meta.url).searchParams;
const VIEW = params.get('view') || 'memories';
const _v = params.get('v') ? `?v=${params.get('v')}` : '';

const CLASSIC = {
    memories: `./memories.js${_v}`,
    people: `./people.js${_v}`,
    knowledge: `./knowledge.js${_v}`,
    goals: `./goals.js${_v}`,
    // 'self' and 'admin' have no classic equivalent — palace-only (show()).
};
const PALACE = {
    self: `./palace/self.js${_v}`,
    memories: `./palace/memories.js${_v}`,
    people: `./palace/entities.js${_v}`,
    knowledge: `./palace/knowledge.js${_v}`,
    goals: `./palace/goals.js${_v}`,
    import: `./palace/import.js${_v}`,
    admin: `./palace/admin.js${_v}`,
};

// Palace-only views: one pointer with the switch in the right order and a
// button to it, instead of three wordings that each sent the user into the
// 409 (migration hunt 2026-11-01, B12).
const PALACE_ONLY = {
    self: ['\u{1F4A0} Self', 'The self sheet, who she is in her own words, lives in Mind Palace.'],
    import: ['\u{1F4E6} Import', 'Import brings Memory (legacy) data into Mind Palace; the old databases are opened read-only and never changed.'],
    admin: ['\u2699\uFE0F Settings', 'Mind Palace settings and its operator console (librarian, maintenance, debug) belong to Mind Palace.'],
};
const SWITCH_NOTE = 'Mind Palace is off. In Settings › Plugins turn off Memory (legacy), then turn on Mind Palace: the two take turns, and the switch is live.';

let container = null;
let impl = null;        // the active implementation module's default export
let implKind = null;    // 'palace' | 'classic'

// Probe cache shared across all three dispatcher instances via window —
// module scope is per-instance here. Short TTL: one probe per Mind visit,
// not one per tab click within it.
async function palaceActive() {
    const cached = window._palaceProbe;
    if (cached && Date.now() - cached.ts < 3000) return cached.active;
    let active = false;
    try {
        const r = await fetch('/api/plugin/mindpalace/status', { credentials: 'same-origin' });
        active = r.ok;
    } catch { active = false; }
    window._palaceProbe = { ts: Date.now(), active };
    return active;
}

// Her engine was Memory (legacy), which left core: no engine runs, her rows
// are on disk untouched, and nothing changes until the person asks. One
// button here, the same one the notification row wears (core/memory_waiting.py).
async function waitingOffer() {
    try {
        const r = await fetch('/api/memory-engine', { credentials: 'same-origin' });
        const d = r.ok ? await r.json() : null;
        return d && d.state === 'classic-waiting' ? d : null;
    } catch { return null; }
}

function showOffer(offer, self) {
    const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    container.innerHTML = `<div class="view-placeholder">
        <h2>\u{1F9E0} ${esc(offer.title)}</h2>
        <p style="color:var(--text-muted);font-size:var(--font-sm);max-width:640px">${esc(offer.words)}</p>
        <button class="mind-btn" id="mind-import-now">${esc(offer.label)}</button>
        <p style="color:var(--text-muted);font-size:var(--font-sm)" id="mind-import-said"></p>
    </div>`;
    const btn = container.querySelector('#mind-import-now');
    const said = container.querySelector('#mind-import-said');
    btn?.addEventListener('click', async () => {
        btn.disabled = true;
        said.textContent = 'Turning Mind Palace on…';
        try {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
            const r = await fetch('/api/memory-engine/import', {
                method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf } });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.detail || `the server said ${r.status}`);
            said.textContent = d.words || 'Started.';
            window._palaceProbe = null;                  // Mind Palace answers now: the next look is its own page
            setTimeout(() => self.show(), 1500);
        } catch (e) {
            said.textContent = `It did not start: ${e.message}`;
            btn.disabled = false;
        }
    });
}

export default {
    init(el) { container = el; },
    async show() {
        const active = await palaceActive();
        const wantKind = active ? 'palace' : 'classic';
        const offer = active ? null : await waitingOffer();
        if (offer) {
            if (impl?.hide) { try { impl.hide(); } catch {} }
            impl = null; implKind = null;
            showOffer(offer, this);
            return;
        }
        if (PALACE_ONLY[VIEW] && !active) {
            if (impl?.hide) { try { impl.hide(); } catch {} }
            impl = null; implKind = null;
            const [title, note] = PALACE_ONLY[VIEW];
            container.innerHTML = `<div class="view-placeholder">
                <h2>${title}</h2>
                <p style="color:var(--text-muted);font-size:var(--font-sm)">${note}</p>
                <p style="color:var(--text-muted);font-size:var(--font-sm)">${SWITCH_NOTE}</p>
                <button class="mind-btn" id="mind-open-plugins">Open Settings › Plugins</button>
            </div>`;
            container.querySelector('#mind-open-plugins')?.addEventListener('click', async () => {
                const notify = await import('../shared/notify.js');
                notify.goTo({ view: 'settings', tab: 'plugins' });
            });
            return;
        }
        if (implKind !== wantKind) {
            if (impl?.hide) { try { impl.hide(); } catch {} }
            try {
                const mod = await import((wantKind === 'palace' ? PALACE : CLASSIC)[VIEW]);
                impl = mod.default;
                implKind = wantKind;
                impl.init(container);
            } catch (e) {
                console.error(`[MindDispatch] Failed to load ${wantKind}/${VIEW}:`, e);
                container.innerHTML = `<div class="view-placeholder">
                    <h2>Failed to load ${VIEW}</h2>
                    <p style="color:var(--text-muted);font-size:var(--font-sm)">${e.message}</p>
                    <p style="color:var(--text-muted);font-size:var(--font-sm)">Try a hard refresh (Ctrl+Shift+R)</p>
                </div>`;
                impl = null; implKind = null;
                return;
            }
        }
        await impl.show();
    },
    hide() { if (impl?.hide) impl.hide(); }
};
