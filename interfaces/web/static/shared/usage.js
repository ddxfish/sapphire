// shared/usage.js - the token and cache numbers under a reply (ui.js draws them).
//
// Two scopes, never mixed again (2026-12: "6 calls, first wasn't cached, said
// 99% cache"):
//   meta.tokens = the LAST model call of the turn. Its input is the size of
//                 the conversation now: the "in" on the line.
//   meta.turn   = the WHOLE turn, folded by the server from the turn's stored
//                 rows (core/chat/display_format.py): every call, the first
//                 one kept apart. The cache % and "out" on the line.
// Input is three kinds, and all three are input: new (`prompt`), read from the
// provider's cache, and written to it (Claude only; it was left out, so a
// Claude miss showed a few hundred tokens "in").
// Pure: no DOM. Corpus: tests/js/usage.test.mjs.

const num = v => (typeof v === 'number' && isFinite(v) && v > 0) ? v : 0;
export const fmt = n => n >= 1000 ? `${(n / 1000).toFixed(1)}k` : n;
const pct = (read, all) => all > 0 ? Math.round((read / all) * 100) : 0;

/** Show the first call's % beside the turn's only when it tells something:
 *  the first call is the one that says whether the cache held BETWEEN turns. */
const FIRST_CALL_GAP = 10;

/** @returns {{line: string[], rows: string[]}} the footer's parts and the detail's rows */
export function usage(meta) {
    const tok = (meta && meta.tokens) || {};
    const prompt = num(tok.prompt), read = num(tok.cache_read_tokens), write = num(tok.cache_write_tokens);
    const lastIn = prompt + read + write;

    // The turn: the server's fold of the rows; the loop's own total when it
    // counted more calls than the rows still hold (a tool row was removed).
    let t = (meta && meta.turn && num(meta.turn.calls) > 0) ? meta.turn : null;
    const cum = meta && meta.cumulative_tokens;
    if (cum && num(cum.iterations) > (t ? num(t.calls) : 1)) {
        t = { calls: cum.iterations, prompt: cum.prompt, cache_read: cum.cache_read,
              cache_write: cum.cache_write, completion: cum.completion, first: null };
    }
    const calls = t ? num(t.calls) : 1;
    const many = calls > 1;
    const tRead = many ? num(t.cache_read) : read;
    const tWrite = many ? num(t.cache_write) : write;
    const tIn = many ? num(t.prompt) + tRead + tWrite : lastIn;
    const out = many ? num(t.completion) : num(tok.content);
    const first = (many && t.first) ? t.first : null;
    const firstIn = first ? num(first.prompt) + num(first.cache_read) + num(first.cache_write) : 0;
    const turnPct = pct(tRead, tIn), firstPct = pct(first ? num(first.cache_read) : 0, firstIn);

    const line = [];
    // No input count at all (a stopped reply, a provider that sent no usage):
    // "0 in" would be a claim. Only what is known is said.
    if (lastIn) line.push(`${fmt(lastIn)} in / ${fmt(out)} out`);
    else if (out) line.push(`${fmt(out)} out`);
    if (tRead > 0) {
        const apart = firstIn > 0 && Math.abs(turnPct - firstPct) >= FIRST_CALL_GAP;
        line.push(`cache ${turnPct}%` + (apart ? ` (1st call ${firstPct}%)` : ''));
    } else if (tWrite > 0) {
        line.push('cache miss');
    }
    if (many) line.push(`${calls} calls`);

    const rows = [];
    rows.push(`${many ? 'last call in' : 'in'}: ${lastIn} (${prompt} new + ${read} cached`
        + (write ? ` + ${write} written to cache` : '') + ')');
    rows.push(`out: ${num(tok.content)} content` + (tok.thinking ? ` · ~${tok.thinking} thinking` : ''));
    if (many) {
        rows.push(`turn: ${calls} calls · ${fmt(tIn)} in (${fmt(tRead)} cached`
            + (tWrite ? `, ${fmt(tWrite)} written to cache` : '') + `) / ${fmt(out)} out`);
        if (firstIn > 0) rows.push(`1st call: ${fmt(firstIn)} in, ${firstPct}% cached`);
    }
    if (tok.estimated) rows.push('counts estimated — provider sent no usage');
    return { line, rows };
}
