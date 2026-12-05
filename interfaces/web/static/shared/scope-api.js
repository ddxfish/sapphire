// shared/scope-api.js - Mind scope operations.
//
// Scope model: a scope is a MIND-WIDE context. Create/delete happen in LOCKSTEP
// across every Mind scope domain (memory + any plugin mind-scopes) so scopes stay aligned — never a work-memory without a work-goals.
// SELECTION is per-view (each view tracks its own selected scope).
//
// The domain list is data-driven off /api/init `scope_declarations` filtered to
// nav_target "mind:*" (mirrors the old mind.js delete) so plugin mind-scopes are
// swept automatically — no hardcoded URL list.
import { getInitData } from './init-data.js';

function csrfHeaders(extra = {}) {
    const token = document.querySelector('meta[name="csrf-token"]')?.content || '';
    return { 'X-CSRF-Token': token, ...extra };
}

/** All Mind scope domains from /api/init: [{nav_target, endpoint, ...}, ...]. */
export async function mindScopeDomains() {
    const init = await getInitData().catch(() => null);
    return (init?.scope_declarations || []).filter(d => d.nav_target?.startsWith('mind:'));
}

/** List scopes for one domain endpoint → [{name, count?}, ...]. Fails to []. */
export async function listScopes(endpoint) {
    if (!endpoint) return [];
    try {
        const r = await fetch(endpoint, { credentials: 'same-origin' });
        if (!r.ok) return [];
        const data = await r.json();
        return data.scopes || [];
    } catch { return []; }
}

// One request per STORE, not per declaration: Mind Palace declares two scopes
// (memory, people) over one endpoint, and both used to be sent, so every
// create and delete ran twice in parallel. And a route may answer 200 with
// {success: false} (Mind Palace's do): that is a refusal, not a success. It
// used to be toasted "Scope deleted".
async function everywhere(call) {
    const endpoints = [...new Set((await mindScopeDomains()).map(d => d.endpoint).filter(Boolean))];
    const results = await Promise.allSettled(endpoints.map(async ep => {
        const r = await call(ep);
        if (!r.ok) return false;
        const body = await r.json().catch(() => ({}));
        return body?.success !== false;
    }));
    const done = results.filter(r => r.status === 'fulfilled' && r.value).length;
    return { ok: done > 0, done, total: endpoints.length };
}

/** Lockstep create: POST {name} to EVERY Mind scope store.
 *  Returns {ok, done, total} so callers can surface partial success (the
 *  alignment invariant: a scope should land in ALL stores, not some). */
export function createScopeEverywhere(name) {
    return everywhere(ep => fetch(ep, {
        method: 'POST',
        headers: csrfHeaders({ 'Content-Type': 'application/json' }),
        credentials: 'same-origin',
        body: JSON.stringify({ name }),
    }));
}

/** Lockstep delete: DELETE {confirm:'DELETE'} from EVERY Mind scope store.
 *  Returns {ok, done, total}. */
export function deleteScopeEverywhere(name) {
    const enc = encodeURIComponent(name);
    return everywhere(ep => fetch(`${ep}/${enc}`, {
        method: 'DELETE',
        headers: csrfHeaders({ 'Content-Type': 'application/json' }),
        credentials: 'same-origin',
        body: JSON.stringify({ confirm: 'DELETE' }),
    }));
}
