// Corpus for shared/download.js namedBy, run under node by tests/test_download_js.py.
// saveUrl with no name takes the one the server sends with the file: the
// library export was a bare address (location.href), which the browser's own
// download refuses on the self-signed certificate.
globalThis.document = globalThis.document || { addEventListener() {}, querySelector() { return null; }, createElement() { return {}; }, body: {} };
globalThis.window = globalThis.window || globalThis;
globalThis.addEventListener = globalThis.addEventListener || (() => {});
globalThis.location = globalThis.location || { hash: "", href: "", protocol: "https:", host: "x" };
globalThis.localStorage = globalThis.localStorage || { getItem() { return null; }, setItem() {}, removeItem() {} };
globalThis.sessionStorage = globalThis.sessionStorage || globalThis.localStorage;
const { namedBy } = await import('../../interfaces/web/static/shared/download.js');

let n = 0;
function eq(a, b, what) {
    n++;
    if (a !== b) { console.error(`FAIL: ${what}\n   got ${JSON.stringify(a)}\n  want ${JSON.stringify(b)}`); process.exit(1); }
}

eq(namedBy('attachment; filename="sapphire-library-default-20261210.zip"'), 'sapphire-library-default-20261210.zip', 'the quoted form');
eq(namedBy('attachment; filename=model.onnx'), 'model.onnx', 'the bare form');
eq(namedBy("attachment; filename=\"plain.zip\"; filename*=UTF-8''caf%C3%A9%20notes.zip"), 'café notes.zip', 'the encoded form wins');
eq(namedBy("attachment; filename*=UTF-8''%E0%A4%A.zip; filename=\"fallback.zip\""), 'fallback.zip', 'a broken encoding falls back to the plain name');
eq(namedBy('inline'), '', 'no name given');
eq(namedBy(null), '', 'no header at all');
eq(namedBy('attachment; filename=""'), '', 'an empty name is no name');
console.log(`ok ${n}`);
