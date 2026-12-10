// Corpus for shared/usage.js, run under node by tests/test_usage_js.py.
// The numbers under a reply: "in" is the last call's whole input, the cache %
// and "out" are the turn's. 2026-12: a six-call turn whose first call read
// nothing from the cache said "cache 99%".
import { usage, fmt } from '../../interfaces/web/static/shared/usage.js';

let n = 0;
function ok(cond, what) {
    n++;
    if (!cond) { console.error(`FAIL: ${what}`); process.exit(1); }
}
const eq = (a, b, what) => ok(JSON.stringify(a) === JSON.stringify(b), `${what}\n   got ${JSON.stringify(a)}\n  want ${JSON.stringify(b)}`);

// ── one call ──
let u = usage({ tokens: { prompt: 300, cache_read_tokens: 9700, content: 120 } });
eq(u.line, ['10.0k in / 120 out', 'cache 97%'], 'one call: the call is the turn');
eq(u.rows[0], 'in: 10000 (300 new + 9700 cached)', 'one call: the detail names both kinds of input');

u = usage({ tokens: { prompt: 9000, content: 50 } });
eq(u.line, ['9.0k in / 50 out'], 'no cache figures: no cache word at all');

// ── Claude: what was WRITTEN to the cache is input too ──
u = usage({ tokens: { prompt: 400, cache_write_tokens: 19600, content: 80 } });
eq(u.line, ['20.0k in / 80 out', 'cache miss'], 'a Claude miss counts the written tokens as input (it said 400 in)');
eq(u.rows[0], 'in: 20000 (400 new + 0 cached + 19600 written to cache)', 'and the detail says so');
u = usage({ tokens: { prompt: 0, cache_read_tokens: 5000, cache_write_tokens: 5000, content: 10 } });
eq(u.line[1], 'cache 50%', 'a partial hit is not overstated: read / (new + read + written)');

// ── the six-call turn: first call cold, five warm ──
const sixCalls = {
    tokens: { prompt: 200, cache_read_tokens: 19800, content: 300 },          // the LAST call
    turn: { calls: 6, prompt: 21000, cache_read: 99000, cache_write: 0, completion: 1200,
            first: { prompt: 20000, cache_read: 0, cache_write: 0 } },
};
u = usage(sixCalls);
eq(u.line, ['20.0k in / 1.2k out', 'cache 83% (1st call 0%)', '6 calls'],
   'the cache % is the turn\'s, and the cold first call is said');
ok(u.rows.includes('turn: 6 calls · 120.0k in (99.0k cached) / 1.2k out'), 'the detail has the turn\'s sum: ' + u.rows.join(' | '));
ok(u.rows.includes('1st call: 20.0k in, 0% cached'), 'and the first call apart');
ok(u.rows[0].startsWith('last call in: 20000 ('), 'the per-call row is labelled as the last call');

// ── a warm turn: the first call says nothing new, so it is not shown ──
u = usage({ tokens: { prompt: 100, cache_read_tokens: 9900, content: 40 },
            turn: { calls: 3, prompt: 500, cache_read: 29500, cache_write: 0, completion: 200,
                    first: { prompt: 300, cache_read: 9700, cache_write: 0 } } });
eq(u.line, ['10.0k in / 200 out', 'cache 98%', '3 calls'], 'first call within ten points of the turn: left off the line');

// ── a multi-call turn that cached nothing at all ──
u = usage({ tokens: { prompt: 5000, content: 10 },
            turn: { calls: 2, prompt: 9000, cache_read: 0, cache_write: 0, completion: 60,
                    first: { prompt: 4000, cache_read: 0, cache_write: 0 } } });
eq(u.line, ['5.0k in / 60 out', '2 calls'], 'no reads, no writes: no cache word');

// ── the loop's own total wins when the rows no longer hold every call ──
u = usage({ tokens: { prompt: 100, cache_read_tokens: 900, content: 5 },
            turn: { calls: 1, prompt: 100, cache_read: 900, cache_write: 0, completion: 5,
                    first: { prompt: 100, cache_read: 900, cache_write: 0 } },
            cumulative_tokens: { iterations: 4, prompt: 2000, cache_read: 2000, completion: 77, total: 4077 } });
eq(u.line, ['1.0k in / 77 out', 'cache 50%', '4 calls'], 'a removed tool row does not shrink the turn');
u = usage({ tokens: { prompt: 100, content: 5 }, cumulative_tokens: { iterations: 1, prompt: 100, completion: 5 } });
eq(u.line, ['100 in / 5 out'], 'a one-call total changes nothing');

// ── junk in, nothing out ──
eq(usage(null).line, [], 'no metadata: no parts');
eq(usage({}).line, [], 'no tokens: no parts');
u = usage({ tokens: { prompt: 'x', cache_read_tokens: -5, content: NaN }, turn: { calls: 'many' } });
eq(u.line, [], 'non-numbers count as nothing, never as NaN on the page');
u = usage({ tokens: { content: 129, prompt: 0, estimated: true }, stopped: true });
eq(u.line, ['129 out'], 'a stopped reply has no input count: never "0 in"');
u = usage({ tokens: { content: 40, estimated: true } });
ok(u.rows[u.rows.length - 1] === 'counts estimated — provider sent no usage', 'an estimate is said');
ok(fmt(999) === 999 && fmt(1000) === '1.0k', 'fmt');

console.log(`usage corpus: ${n} checks passed`);
