// Corpus for core/router.js, run under node by tests/test_router_js.py.
// An address that names no page landed on Chat without a word (2.16.7 list, L38).
const els = {};
const listeners = {};
globalThis.location = { hash: '' };
globalThis.history = { replaceState(_a, _b, url) { location.hash = url; } };
globalThis.window = { addEventListener(type, fn) { listeners[type] = fn; } };
globalThis.document = {
    getElementById: id => els[id] || null,
    querySelectorAll: () => [],
    createElement: () => ({ style: {} }),
};
const view = id => { els[`view-${id}`] = { style: {} }; return { shown: 0, show() { this.shown++; } }; };

let n = 0;
function ok(cond, what) { n++; if (!cond) { console.error(`FAIL: ${what}`); process.exit(1); } }

const r = await import('../../interfaces/web/static/core/router.js');
const chat = view('chat'), settings = view('settings'), scheduled = view('scheduled');
r.registerView('chat', chat); r.registerView('settings', settings); r.registerView('scheduled', scheduled);

// boot on an address that names no page
const unknown = [];
location.hash = '#settigns';
r.initRouter('chat', name => unknown.push(name));
ok(r.getCurrentView() === 'chat', 'an unknown address lands on the default page');
ok(unknown.join() === 'settigns', 'and says which page was not found');
ok(location.hash === '#chat', 'the address bar names the page that is on screen');

// moving to a page that is there says nothing
location.hash = '#settings';
listeners.hashchange();
ok(r.getCurrentView() === 'settings' && unknown.length === 1, 'a known page switches, silently');

// an alias is a known page
location.hash = '#schedule';
listeners.hashchange();
ok(r.getCurrentView() === 'scheduled' && unknown.length === 1, 'an old bookmark that has an alias is known');

// a nested address is read by its first part
location.hash = '#settings/plugins/email';
listeners.hashchange();
ok(r.getCurrentView() === 'settings' && unknown.length === 1, 'a nested address goes to its page');

// moving to an address that names no page: stay, say so, put the address back
location.hash = '#nowhere/deep';
listeners.hashchange();
ok(r.getCurrentView() === 'settings', 'an unknown address later leaves the page as it is');
ok(unknown.join() === 'settigns,nowhere', 'and says so');
ok(location.hash === '#settings', 'the address bar goes back to the page on screen');

// an empty address is the default, not an unknown page; and no callback is fine
location.hash = '';
listeners.hashchange();
ok(unknown.length === 2, 'an empty address is nobody\'s typo');

// the first paint: which baked container the address names (list L33)
ok(r.landingContainer('#settings') === els['view-settings'], 'a page with a container is the landing');
ok(r.landingContainer('#settings/plugins/email') === els['view-settings'], 'a nested address lands on its page');
ok(r.landingContainer('#schedule') === els['view-scheduled'], 'an old name lands on its new page');
ok(r.landingContainer('#chat') === null && r.landingContainer('') === null && r.landingContainer('#') === null,
   'the Chat and an empty address are the default first paint');
ok(r.landingContainer('#nowhere') === null, 'a page with no container leaves the Chat up');
location.hash = '#settings';
ok(r.landingContainer() === els['view-settings'], 'the address bar is read when nothing is passed');

console.log(`router: ${n} passed`);
