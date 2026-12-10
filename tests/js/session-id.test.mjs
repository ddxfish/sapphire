// Corpus for shared/fetch.js's session id, run under node by tests/test_session_id_js.py.
// "Duplicate tab" copies sessionStorage: the twin started with the same id, and
// each tab dropped the other's events as its own echoes. Each "tab" here is the
// module imported again under another address, with its own storage.
const held = new Set();
const locks = {                               // the browser's Web Locks, shared by every tab
    request(name, opts, fn) {
        if (held.has(name)) return Promise.resolve(fn(null));
        held.add(name);
        return Promise.resolve(fn({ name }));  // fn returns a promise that never ends: held
    },
};
Object.defineProperty(globalThis, 'navigator', { value: { locks }, configurable: true, writable: true });
const storage = start => {
    const m = new Map(Object.entries(start || {}));
    return { getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), _m: m };
};
const tab = async (name, store) => {
    globalThis.sessionStorage = store;
    const mod = await import(`../../interfaces/web/static/shared/fetch.js?tab=${name}`);
    await new Promise(r => setTimeout(r, 0));  // the lock answers on the next turn of the loop
    return mod;
};

let n = 0;
function ok(cond, what) { n++; if (!cond) { console.error(`FAIL: ${what}`); process.exit(1); } }

const KEY = 'sapphire_session_id';
const s1 = storage();
const one = await tab('one', s1);
ok(/^ses_/.test(one.sessionId) && s1.getItem(KEY) === one.sessionId, 'a new tab makes an id and keeps it');
ok(held.has(`sapphire-session-${one.sessionId}`), 'and holds the lock named for it');

// a duplicated tab: its storage is a copy of the first tab's
const s2 = storage({ [KEY]: one.sessionId });
const twin = await tab('twin', s2);
ok(twin.sessionId !== one.sessionId, 'the copy takes an id of its own');
ok(s2.getItem(KEY) === twin.sessionId, 'and keeps it, so its reload stays itself');
ok(held.has(`sapphire-session-${twin.sessionId}`), 'and holds its own lock');
ok(s1.getItem(KEY) === one.sessionId, 'the first tab is left as it was');

// a reload: the old page is gone (its lock released), the storage is the same
held.delete(`sapphire-session-${twin.sessionId}`);
const again = await tab('twin-reloaded', s2);
ok(again.sessionId === twin.sessionId, 'a reload keeps the tab\'s id');

// no Web Locks (plain http on a LAN address): as before, no throw
Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true });
const s3 = storage({ [KEY]: 'ses_kept' });
const plain = await tab('plain', s3);
ok(plain.sessionId === 'ses_kept', 'without Web Locks the stored id is used');

// storage that throws (site data off): an id per page load, no throw
globalThis.sessionStorage = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
const blocked = await import('../../interfaces/web/static/shared/fetch.js?tab=blocked');
ok(/^ses_/.test(blocked.sessionId), 'blocked storage still gets an id');

console.log(`session-id: ${n} passed`);
