// views/mind-dispatch.js - Mind view dispatcher. Every Mind flyout id
// (self / memories / people / knowledge / goals / import / admin) points here;
// the ?view= query param on the import URL tells each instance which view it
// is (distinct URLs = distinct module instances, so state below is per-view).
//
// The Mind pages are Mind Palace's. On every show() it probes the mindpalace
// plugin's status route and hands over to the palace view. Live probe, not
// boot-time: a plugin toggle mid-session swaps the page on the next visit
// without a reload (stale-UI-cache class, 2026-06-24). When Mind Palace does
// not answer, core says what her memory is right now (/api/memory-engine) and
// this shows ONE placeholder for every Mind view: the import offer when her
// old memories wait, otherwise why there is nothing to show.

const params = new URL(import.meta.url).searchParams;
const VIEW = params.get('view') || 'memories';
const _v = params.get('v') ? `?v=${params.get('v')}` : '';

const PALACE = {
    self: `./palace/self.js${_v}`,
    memories: `./palace/memories.js${_v}`,
    people: `./palace/entities.js${_v}`,
    knowledge: `./palace/knowledge.js${_v}`,
    goals: `./palace/goals.js${_v}`,
    import: `./palace/import.js${_v}`,
    admin: `./palace/admin.js${_v}`,
};

let container = null;
let impl = null;        // the palace view's default export, once loaded
let turn = 0;           // counts show() and hide(): an answer that comes back to an older turn is dropped

const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

// Probe cache shared across all the dispatcher instances via window —
// module scope is per-instance here. Short TTL: one probe per Mind visit,
// not one per tab click within it.
// `closed`: her memory file failed its check and waits for the person
// ({closed: what the check said, file}). Never active then.
async function palaceProbe() {
    const cached = window._palaceProbe;
    if (cached && Date.now() - cached.ts < 3000) return cached;
    let active = false, closed = null;
    try {
        const r = await fetch('/api/plugin/mindpalace/status', { credentials: 'same-origin' });
        active = r.ok;
        if (!r.ok) closed = (await r.json().catch(() => ({}))).closed || null;
    } catch { active = false; }
    return window._palaceProbe = { ts: Date.now(), active, closed };
}

// What her memory is right now, from core: {state, waiting, title, words, label}.
// state = 'mindpalace' | 'classic-waiting' | 'none' | another engine's plugin name.
async function engine() {
    try {
        const r = await fetch('/api/memory-engine', { credentials: 'same-origin' });
        return r.ok ? await r.json() : null;
    } catch { return null; }
}

// Her engine was Memory (legacy), which left core: no engine runs, her rows
// are on disk untouched, and nothing changes until the person asks. One
// button here, the same one the notification row wears (core/memory_waiting.py).
function showOffer(offer, self) {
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
            // The server switched a plugin on: tell the pages that cache what is
            // loaded (the chat sidebar's scope pickers, the nav), as Settings does.
            document.dispatchEvent(new CustomEvent('sapphire:plugin_toggled', { detail: { plugin: 'mindpalace', enabled: true } }));
            const mine = turn;
            setTimeout(() => { if (mine === turn) self.show(); }, 1500);     // not if the person has left the page meanwhile
        } catch (e) {
            said.textContent = `It did not start: ${e.message}`;
            btn.disabled = false;
        }
    });
}

// Mind Palace does not answer and nothing waits for an import: say which of
// the three it is. The words are the whole page; the button goes where the
// switch is.
function why(state) {
    if (state === 'mindpalace')
        return ['Mind Palace is on but did not answer.',
                'It may still be starting. If this stays, Notifications says why it did not load.'];
    if (!state || state === 'none')
        return ['Mind Palace is off, so she has no memory right now.',
                'Settings › Plugins turns it on, and the switch is live.'];
    return [`Her memory is run by the plugin "${state}" right now, which has no pages here: ask her, or use its own tools.`,
            'These pages are Mind Palace’s. Only one memory engine runs at a time: in Settings › Plugins turn that plugin off, then Mind Palace on.'];
}

function showWhy(state) {
    const [first, then] = why(state);
    container.innerHTML = `<div class="view-placeholder">
        <h2>\u{1F9E0} Mind</h2>
        <p style="color:var(--text-muted);font-size:var(--font-sm);max-width:640px">${esc(first)}</p>
        <p style="color:var(--text-muted);font-size:var(--font-sm);max-width:640px">${esc(then)}</p>
        <button class="mind-btn" id="mind-open-plugins">Open Settings › Plugins</button>
    </div>`;
    container.querySelector('#mind-open-plugins')?.addEventListener('click', async () => {
        const notify = await import('../shared/notify.js');
        notify.goTo({ view: 'settings', tab: 'plugins' });
    });
}

// Her memory file failed its check. It is where it was, untouched, and the
// palace stays closed until the person acts: restore a backup, look again,
// or start an empty memory (typed, and the old file is kept).
function showClosed(closed, self) {
    container.innerHTML = `<div class="view-placeholder">
        <h2>\u{1F9E0} Her memory is closed</h2>
        ${closed.missing
            ? `<p style="font-size:var(--font-sm);max-width:640px">The memory file <b>${esc(closed.file)}</b> is not where it is kept: it was moved or lost, or its disk is not there. Nothing was made in its place. She has no memory until you choose.</p>`
            : `<p style="font-size:var(--font-sm);max-width:640px">The memory file <b>${esc(closed.file)}</b> did not pass its integrity check when it was opened, and it could not be repaired safely. Nothing was changed, moved or deleted. She has no memory until you choose.</p>`}
        <p style="color:var(--text-muted);font-size:var(--font-sm);max-width:640px">The check said: ${esc(closed.closed)}</p>
        <p style="color:var(--text-muted);font-size:var(--font-sm);max-width:640px"><b>Restore a backup</b> in Settings › Backup (the safest). <b>Check again</b> if you put a good file back, or the disk or share was having a bad moment. <b>Start empty</b> keeps this file beside the new one, but she starts with no memories.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center">
            <button class="mind-btn" id="mind-closed-backup">Open Settings › Backup</button>
            <button class="mind-btn" id="mind-closed-check">Check again</button>
            <button class="mind-btn" id="mind-closed-empty">Start empty…</button>
        </div>
        <p style="color:var(--text-muted);font-size:var(--font-sm)" id="mind-closed-said"></p>
    </div>`;
    const said = container.querySelector('#mind-closed-said');
    const act = async (payload) => {
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        const r = await fetch('/api/plugin/mindpalace/store', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'X-CSRF-Token': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || d.detail || `the server said ${r.status}`);
        return d;
    };
    const after = (d, words) => {
        window._palaceProbe = null;
        if (d.open) { said.textContent = words; const mine = turn; setTimeout(() => { if (mine === turn) self.show(); }, 1200); }
        else said.textContent = `Still closed. The check said: ${d.closed || 'unknown'}`;
    };
    container.querySelector('#mind-closed-backup')?.addEventListener('click', async () => {
        const notify = await import('../shared/notify.js');
        notify.goTo({ view: 'settings', tab: 'backup' });
    });
    container.querySelector('#mind-closed-check')?.addEventListener('click', async (e) => {
        e.target.disabled = true;
        said.textContent = 'Checking…';
        try { after(await act({ action: 'check' }), 'The file passes its check. Opening her memory…'); }
        catch (err) { said.textContent = `The check could not run: ${err.message}`; }
        e.target.disabled = false;
    });
    container.querySelector('#mind-closed-empty')?.addEventListener('click', async (e) => {
        const typed = prompt('This starts an EMPTY memory. The file that failed its check is kept beside the new one, but she will not read it.\n\nType START EMPTY to go on.');
        if (typed === null) return;
        e.target.disabled = true;
        try {
            const d = await act({ action: 'start_empty', confirm: typed });
            after(d, `An empty memory was started. The old file is kept as ${d.kept}.`);
        } catch (err) { said.textContent = `Not started: ${err.message}`; }
        e.target.disabled = false;
    });
}

function drop() {
    if (impl?.hide) { try { impl.hide(); } catch {} }
    impl = null;
}

export default {
    init(el) { container = el; },
    // Every await below can outlive the visit: the person leaves (hide), or a
    // second show() starts and finishes first. Each answer checks it still
    // belongs to the newest turn; an old one painted a placeholder over a live
    // palace view, or started a view's timers on a hidden page.
    async show() {
        const mine = ++turn;
        const { active, closed } = await palaceProbe();
        if (mine !== turn) return;
        if (closed) { drop(); showClosed(closed, this); return; }
        if (!active) {
            drop();
            const e = await engine();
            if (mine !== turn) return;
            if (e?.state === 'classic-waiting') showOffer(e, this);
            else showWhy(e?.state);
            return;
        }
        if (!impl) {
            try {
                const mod = await import(PALACE[VIEW]);
                if (mine !== turn) return;
                if (!impl) {
                    impl = mod.default;
                    impl.init(container);
                }
            } catch (e) {
                if (mine !== turn) return;
                console.error(`[MindDispatch] Failed to load ${VIEW}:`, e);
                container.innerHTML = `<div class="view-placeholder">
                    <h2>Failed to load ${esc(VIEW)}</h2>
                    <p style="color:var(--text-muted);font-size:var(--font-sm)">${esc(e.message)}</p>
                    <p style="color:var(--text-muted);font-size:var(--font-sm)">Try a hard refresh (Ctrl+Shift+R)</p>
                </div>`;
                impl = null;
                return;
            }
        }
        await impl.show();
    },
    hide() { turn++; if (impl?.hide) impl.hide(); }
};
