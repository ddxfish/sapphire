// Corpus for shared/modal.js setupModalClose, run under node by
// tests/test_modal_close_js.py. One Escape closed EVERY stacked dialog: each
// had its own listener on the document. Now the one on top closes, alone.
const keyHandlers = [];
globalThis.document = {
    addEventListener(type, fn) { if (type === 'keydown') keyHandlers.push(fn); },
    removeEventListener() {},
    createElement: () => ({ set textContent(v) { this._t = v; }, get innerHTML() { return this._t; } }),
};
const press = key => keyHandlers.forEach(fn => fn({ key }));
const overlay = () => ({ isConnected: true, style: {}, listeners: {}, addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); } });

let n = 0;
function ok(cond, what) { n++; if (!cond) { console.error(`FAIL: ${what}`); process.exit(1); } }

const m = await import('../../interfaces/web/static/shared/modal.js');
const closed = [];
const editor = overlay(), confirm = overlay(), third = overlay();
const doneEditor = m.setupModalClose(editor, () => { closed.push('editor'); editor.style.display = 'none'; });
m.setupModalClose(confirm, () => { closed.push('confirm'); confirm.style.display = 'none'; });
ok(keyHandlers.length === 1, 'one Escape listener for every dialog');

press('Enter');
ok(closed.length === 0, 'only Escape closes');
press('Escape');
ok(closed.join() === 'confirm', 'Escape closes the dialog on top, and only it');
press('Escape');
ok(closed.join() === 'confirm,editor', 'the next Escape closes the one beneath');
press('Escape');
ok(closed.length === 2, 'nothing left: Escape does nothing');

// a dialog closed by its own button, without the cleanup being called
const a = overlay(), b = overlay();
m.setupModalClose(a, () => closed.push('a'));
m.setupModalClose(b, () => closed.push('b'));
b.style.display = 'none';                         // closed some other way
press('Escape');
ok(closed.slice(-1)[0] === 'a' && !closed.includes('b'), 'a dialog already closed is skipped: Escape reaches the one showing');

// the cleanup takes a dialog off the pile
const c = overlay();
const doneC = m.setupModalClose(c, () => closed.push('c'));
m.setupModalClose(third, () => closed.push('third'));
doneC();
press('Escape');
press('Escape');
ok(closed.slice(-1)[0] === 'third' && !closed.includes('c'), 'a cleaned-up dialog is never closed by Escape');
doneEditor();                                     // calling a cleanup late is harmless
ok(keyHandlers.length === 1, 'still one listener');

// click outside still closes (mousedown and click both on the overlay)
const d = overlay();
m.setupModalClose(d, () => closed.push('d'));
d.listeners.mousedown[0]({ target: d });
d.listeners.click[0]({ target: d });
ok(closed.slice(-1)[0] === 'd', 'a click on the backdrop still closes');

console.log(`modal-close corpus: ${n} checks passed`);
