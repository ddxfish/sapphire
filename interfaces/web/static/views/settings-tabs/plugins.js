// settings-tabs/plugins.js - Plugin Manager
import { flash } from '../../shared/notify.js';
import * as ui from '../../ui.js';
import { showDangerConfirm } from '../../shared/danger-confirm.js';
import { setupModalClose } from '../../shared/modal.js';
import { ensureExtra } from '../../shared/extras.js';
import pluginsAPI from '../../shared/plugins-api.js';
import { responseError } from '../../shared/fetch.js';

// Core plugins hidden from the toggle list: manifest/meta "essential": true
// (boolean — a group STRING like "memory" marks switchable alternates and
// stays visible). The toggle route 403s these too; hiding is the UI half.
const _isHidden = p => p.essential === true;

// Danger confirmation configs for risky plugins
const DANGER_PLUGINS = {
    ssh: {
        title: 'Enable SSH — Remote Command Execution',
        warnings: [
            'The AI can execute shell commands on configured servers',
            'Commands run with the permissions of the SSH user',
            'There is no confirmation before command execution',
            'A blacklist blocks obvious destructive commands, but it is not comprehensive',
        ],
        buttonLabel: 'Enable SSH',
        doubleConfirm: true,
        stage2Title: '\u26A0 Final Confirmation — Shell Access',
        stage2Warnings: [
            'The AI can delete files, kill processes, and modify system configuration',
            'A single bad command can brick a server or destroy data',
            'Review your blacklist and keep SSH out of chats with scheduled tasks',
        ],
    },
    bitcoin: {
        title: 'Enable Bitcoin — Autonomous Transactions',
        warnings: [
            'The AI can send Bitcoin from any configured wallet',
            'Transactions are irreversible — sent BTC cannot be recovered',
            'There is no amount limit or address whitelist',
            'A single hallucinated tool call can result in permanent loss of funds',
        ],
        buttonLabel: 'Enable Bitcoin',
        doubleConfirm: true,
        stage2Title: '\u26A0 Final Confirmation — Real Money',
        stage2Warnings: [
            'You are enabling autonomous control over real financial assets',
            'Ensure your toolsets are configured carefully',
            'Consider keeping BTC tools out of chats with scheduled tasks',
        ],
    },
    email: {
        title: 'Enable Email — AI Sends From Your Address',
        warnings: [
            'The AI can read your inbox and send emails to whitelisted contacts',
            'The AI can reply to any email regardless of whitelist',
            'The AI can archive (permanently move) messages',
            'Emails are sent from your real email address',
        ],
        buttonLabel: 'Enable Email',
    },
    homeassistant: {
        title: 'Enable Home Assistant — Smart Home Control',
        warnings: [
            'The AI can control lights, switches, thermostats, and scenes',
            'The AI can read presence data (who is home)',
            'The AI can trigger HA scripts which may have broad permissions',
            'Locks, covers, alarms, cameras and phones start locked. Each thing has its own switch in Devices',
        ],
        buttonLabel: 'Enable Home Assistant',
    },
};

// Plugins that own a nav-rail view
// Prevent double-click race condition on toggles
const toggling = new Set();

// Active filter + search term (persist across re-renders within the session)
let activeFilter = 'all';
let searchTerm = '';

function _esc(s) {
    if (!s) return '';
    const d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
}

function _sortPlugins(plugins) {
    // Pure alphabetical — toggling a plugin does NOT reorder the grid.
    // 2026-04-30: previously we sorted enabled-first which caused the
    // tile layout to shift around any time the user flipped a toggle.
    return [...plugins].sort((a, b) =>
        (a.title || a.name).localeCompare(b.title || b.name)
    );
}

// Alternates sharing a group-string `essential` (the two memory engines)
// render as one pair under one head. Alphabetical order used to put MIDI
// between them, and "one of these" was a clause cut off at the end of a
// description (migration hunt 2026-11-01, B3).
function _renderRows(sorted, ctx) {
    const out = [], done = new Set();
    for (const p of sorted) {
        if (done.has(p.name)) continue;
        const group = typeof p.essential === 'string' ? p.essential : '';
        const mates = group ? sorted.filter(q => q.essential === group) : [p];
        mates.forEach(q => done.add(q.name));
        const rows = mates.map(q => _renderRow(q, ctx.lockedPlugins.includes(q.name))).join('');
        out.push(mates.length > 1
            ? `<div class="pm-pair" data-group="${_esc(group)}"><div class="pm-pair-head">${_esc(group)} engine: one of these runs at a time</div>${rows}</div>`
            : rows);
    }
    return out.join('');
}

function _trustClass(p, locked) {
    if (locked) return 'pm-trust-core';
    const tier = p.verify_tier;
    if (tier === 'official' || (!tier && p.verified === true)) return 'pm-trust-official';
    if (tier === 'verified_author') return 'pm-trust-author';
    if (tier === 'failed' || (!tier && p.verified === false && p.verify_msg && p.verify_msg !== 'unsigned'))
        return 'pm-trust-tampered';
    return 'pm-trust-unsigned';
}

// ── In-place row update — avoids the full list re-render on every toggle.
// The toggle handler at the bottom of attachListeners calls these instead
// of refreshTab(). 2026-04-30 (tiles), 2026-08-06 (rows).

// Asks whichever shell holds this tab to show another one. The event bubbles
// to the shell's root (#view-settings, or the setup view): the old lookup by
// `.settings-view` class found nothing outside the Settings page (2026-10-22).
function _navigate(el, tab) {
    el.dispatchEvent(new CustomEvent('settings-navigate', { detail: { tab }, bubbles: true }));
}

function _bindGearClick(el, gearBtn, name) {
    gearBtn.addEventListener('click', () => _navigate(el, name));
}

function _bindReloadClick(el, ctx, reloadBtn, name) {
    reloadBtn.addEventListener('click', async e => {
        e.stopPropagation();
        reloadBtn.disabled = true;
        const orig = reloadBtn.textContent;
        reloadBtn.textContent = 'Reloading...';
        try {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
            const res = await fetch(`/api/plugins/${name}/reload`,
                { method: 'POST', headers: { 'X-CSRF-Token': csrf } });
            if (!res.ok) {
                throw await responseError(res);
            }
            ui.showToast(`Reloaded ${name}`, 'success');
            await ctx.refreshTab();
        } catch (err) {
            ui.showToast(`Reload failed: ${err.message}`, 'error');
            reloadBtn.disabled = false;
            reloadBtn.textContent = orig;
        }
    });
}

function _updateRowInPlace(el, ctx, name, locked) {
    const cached = (ctx.pluginList || []).find(p => p.name === name);
    if (!cached) return;
    const card = el.querySelector(`.pm-card[data-plugin="${CSS.escape(name)}"]`);
    if (!card) return;

    // Visual state — opacity, accent tint via .pm-enabled.
    card.classList.toggle('pm-enabled', !!cached.enabled);
    // Sync the toggle input in case it drifted.
    const toggleInput = card.querySelector('input[data-plugin-toggle]');
    if (toggleInput) toggleInput.checked = !!cached.enabled;

    // Gear button (visible only when enabled + has settingsUI).
    const actions = card.querySelector('.pm-row-actions');
    if (actions) {
        const existingGear = actions.querySelector('.pm-gear');
        const wantGear = cached.enabled && cached.settingsUI;
        if (wantGear && !existingGear) {
            const tmpl = document.createElement('div');
            tmpl.innerHTML = `<button class="pm-gear" data-settings-tab="${_esc(name)}" title="Plugin settings" type="button">⚙️</button>`;
            const newGear = tmpl.firstElementChild;
            actions.insertBefore(newGear, actions.querySelector('.pm-toggle'));
            _bindGearClick(el, newGear, name);
        } else if (!wantGear && existingGear) {
            existingGear.remove();
        }
    }

    // Kebab Reload item (visible only when enabled and not locked).
    const kebabMenu = card.querySelector('.pm-kebab-menu');
    if (kebabMenu) {
        const existingReload = kebabMenu.querySelector('.pm-kebab-reload');
        const wantReload = cached.enabled && !locked;
        if (wantReload && !existingReload) {
            const tmpl = document.createElement('div');
            tmpl.innerHTML = `<button class="pm-kebab-item pm-kebab-reload" data-plugin="${_esc(name)}">Reload</button>`;
            const newReload = tmpl.firstElementChild;
            const uninstall = kebabMenu.querySelector('.plugin-uninstall-btn');
            if (uninstall) kebabMenu.insertBefore(newReload, uninstall);
            else kebabMenu.appendChild(newReload);
            _bindReloadClick(el, ctx, newReload, name);
        } else if (!wantReload && existingReload) {
            existingReload.remove();
        }
    }

    // Packages strip — hard deps missing, or an optional extra not installed
    // (core/extras.py `plugin:<name>`); sync against the cached entry.
    const existingWarn = card.querySelector('.pm-deps-warning');
    const html = _depsStripHTML(cached);
    if (html && !existingWarn) {
        const tmpl = document.createElement('div');
        tmpl.innerHTML = html.trim();
        card.appendChild(tmpl.firstElementChild);
        // .pm-deps-fix-btn is delegated, no manual bind needed.
    } else if (!html && existingWarn) {
        existingWarn.remove();
    }

    // Env strip — sync against cached.env.
    _syncEnvStrip(el, cached);
}

function _updateFilterCountsInPlace(el, plugins) {
    const counts = _counts(plugins);
    ['all', 'enabled', 'disabled', 'official', 'user'].forEach(key => {
        const countEl = el.querySelector(`.pm-filter[data-filter="${key}"] .pm-filter-count`);
        if (countEl) countEl.textContent = counts[key];
    });
    const summary = el.querySelector('.pm-count-total');
    if (summary) summary.textContent = `${counts.all} total · ${counts.enabled} enabled`;
}

function _fadeOutAndRemove(card) {
    card.style.transition = 'opacity 0.25s ease, transform 0.25s ease';
    card.style.opacity = '0';
    card.style.transform = 'scale(0.94)';
    setTimeout(() => card.remove(), 260);
}

function _matchesSearch(p, term) {
    if (!term) return true;
    const t = term.toLowerCase();
    return [p.name, p.title, p.description, p.author]
        .some(f => (f || '').toLowerCase().includes(t));
}

// Search narrows by show/hide — no re-render, so every bound listener
// (gear, kebab, materialized update buttons) survives typing.
function _applySearch(el, ctx) {
    const rows = el.querySelectorAll('.pm-row[data-plugin]');
    let shown = 0;
    rows.forEach(row => {
        const p = (ctx.pluginList || []).find(x => x.name === row.dataset.plugin);
        const match = !p || _matchesSearch(p, searchTerm);
        row.style.display = match ? '' : 'none';
        if (match) shown++;
    });
    el.querySelectorAll('.pm-pair').forEach(pair => {
        pair.style.display = [...pair.querySelectorAll('.pm-row')].some(r => r.style.display !== 'none') ? '' : 'none';
    });
    const empty = el.querySelector('.pm-search-empty');
    if (empty) empty.style.display = (rows.length && !shown) ? '' : 'none';
}

function _filterPlugins(plugins, filter) {
    if (filter === 'all') return plugins;
    if (filter === 'enabled') return plugins.filter(p => p.enabled);
    if (filter === 'disabled') return plugins.filter(p => !p.enabled);
    if (filter === 'official') return plugins.filter(p => p.verify_tier === 'official' || (!p.verify_tier && p.verified === true));
    if (filter === 'user') return plugins.filter(p => p.band === 'user');
    return plugins;
}

function _counts(plugins) {
    return {
        all: plugins.length,
        enabled: plugins.filter(p => p.enabled).length,
        disabled: plugins.filter(p => !p.enabled).length,
        official: plugins.filter(p => p.verify_tier === 'official' || (!p.verify_tier && p.verified === true)).length,
        user: plugins.filter(p => p.band === 'user').length,
    };
}

function _badgeHTML(p, locked) {
    if (locked) return '<span class="pm-badge pm-badge-core">Core</span>';
    const tier = p.verify_tier;
    if (tier === 'official' || (!tier && p.verified === true))
        return '<span class="pm-badge pm-badge-official">Official</span>';
    if (tier === 'verified_author')
        return `<span class="pm-badge pm-badge-author">${_esc(p.verified_author || 'Verified')}</span>`;
    if (tier === 'unsigned' || (!tier && p.verify_msg === 'unsigned'))
        return '<span class="pm-badge pm-badge-unsigned">Unsigned</span>';
    if (tier === 'failed' || (!tier && p.verified === false && p.verify_msg && p.verify_msg !== 'unsigned'))
        return '<span class="pm-badge pm-badge-tampered">Tampered</span>';
    return '';
}

// Shared by the per-row and Check-All update flows. Toasts the version that
// actually LANDED (install response), not the check's advertised version —
// GitHub's archive CDN can lag the check by minutes (2026-08-06 incident).
async function _runPluginUpdate(btn, name, result, ctx) {
    btn.disabled = true;
    btn.textContent = 'Updating...';
    try {
        const inst = await pluginsAPI.installPlugin({ url: result.source_url, force: true, expectedName: name });
        if (inst?.conflict) throw new Error('plugin already exists (force not honored)');
        const newV = inst?.version || result.remote_version;
        ui.showToast(`Updated ${name}: v${inst?.old_version || '?'} → v${newV}`, 'success');
        if (inst?.version && result.remote_version && inst.version !== result.remote_version) {
            ui.showToast(`Check advertised v${result.remote_version} but the download contained v${inst.version} — GitHub's CDN may still be syncing. Re-check in a few minutes.`, 'warning', 8000);
        }
        // Tell main.js to drop the module-cache entry — without this the
        // plugin's BROWSER script stays on the old version (H8).
        document.dispatchEvent(new CustomEvent('sapphire:plugin_updated', { detail: { plugin: name } }));
        await ctx.refreshTab();
    } catch (err) {
        ui.showToast(`Update failed: ${err.message}`, 'error', 5000);
        btn.disabled = false;
        btn.textContent = `Update to v${result.remote_version}`;
    }
}

function _renderRow(p, locked) {
    // 2026-08-06 redesign: compact WordPress-style rows. Trust signaled by a
    // left accent border, kebab keeps less-frequent actions, toggle unchanged.
    const hasSettings = p.settingsUI && p.enabled;
    const isUser = p.band === 'user';
    // Icon is server-sanitized to emoji-class chars only, but escape here
    // anyway as defense-in-depth \u2014 innerHTML injection should never trust
    // a plugin manifest field. Day-ruiner scout 2026-05-07 #A.
    const icon = _esc(p.icon || '\uD83D\uDD0C');
    const trustClass = _trustClass(p, locked);

    // Kebab items — less-frequent actions tucked away. Update + gear stay
    // on the tile face. Uninstall is destructive so it's red, in the menu.
    // Existing handlers keyed by .plugin-uninstall-btn / .plugin-update-btn
    // pick up these items unchanged — we just style them as menu rows here.
    const kebabItems = [];
    if (p.url) {
        kebabItems.push(
            `<a href="${_esc(p.url)}" target="_blank" rel="noopener" class="pm-kebab-item">Open website</a>`
        );
    }
    if (isUser) {
        kebabItems.push(
            `<button class="pm-kebab-item plugin-update-btn" data-plugin="${_esc(p.name)}">Check for updates</button>`
        );
    }
    if (isUser && p.has_prev) {
        kebabItems.push(
            `<button class="pm-kebab-item plugin-revert-btn" data-plugin="${_esc(p.name)}">Revert last update</button>`
        );
    }
    if (p.enabled && !locked) {
        kebabItems.push(
            `<button class="pm-kebab-item pm-kebab-reload" data-plugin="${_esc(p.name)}">Reload</button>`
        );
    }
    // Any band: system plugins (game-room) hold user data too. Purge =
    // state file + chat rows gone, plugin stays installed and configured.
    kebabItems.push(
        `<button class="pm-kebab-item pm-kebab-danger plugin-purge-btn" data-plugin="${_esc(p.name)}">Purge data</button>`
    );
    if (isUser) {
        kebabItems.push(
            `<button class="pm-kebab-item pm-kebab-danger plugin-uninstall-btn" data-plugin="${_esc(p.name)}">Uninstall</button>`
        );
    }
    const kebab = kebabItems.length ? `
        <div class="pm-kebab" data-plugin="${_esc(p.name)}">
            <button class="pm-kebab-btn" type="button" aria-label="More actions">\u22EE</button>
            <div class="pm-kebab-menu" hidden>
                ${kebabItems.join('')}
            </div>
        </div>
    ` : '';

    const gearBtn = hasSettings
        ? `<button class="pm-gear" data-settings-tab="${p.name}" title="Plugin settings" type="button">\u2699\uFE0F</button>`
        : '';

    // Update button is hidden until a check finds an update: the check flow
    // strips .plugin-update-btn (and adds .btn-primary) on hit, which releases
    // the CSS hide rule keyed on that class. Until then, Check Updates and the
    // kebab item are the affordances.
    const updateBtn = isUser
        ? `<button class="btn btn-sm plugin-update-btn pm-row-update" data-plugin="${_esc(p.name)}">Update</button>`
        : '';

    const titleText = _esc(p.title || p.name);
    const ver = p.version ? `<span class="pm-version">v${_esc(p.version)}</span>` : '';
    const desc = p.description
        ? `<div class="pm-row-desc" title="${_esc(p.description)}">${_esc(p.description)}</div>` : '';
    const authorName = _esc(p.author || '');
    const authorLine = authorName
        ? `<div class="pm-row-author">by ${p.url
            ? `<a href="${_esc(p.url)}" target="_blank" rel="noopener">${authorName}</a>`
            : authorName}</div>`
        : '';

    return `
        <div class="pm-card pm-row ${trustClass}${p.enabled ? ' pm-enabled' : ''}" data-plugin="${_esc(p.name)}">
            <div class="pm-row-main">
                <div class="pm-row-head">
                    <span class="pm-row-icon">${icon}</span>
                    <span class="pm-row-title" title="${titleText}">${titleText}</span>
                    ${ver}
                    ${_badgeHTML(p, locked)}
                </div>
                ${desc}
                ${authorLine}
            </div>
            <div class="pm-row-actions">
                ${updateBtn}
                ${gearBtn}
                <label class="pm-toggle">
                    <input type="checkbox" data-plugin-toggle="${_esc(p.name)}"
                           ${p.enabled ? 'checked' : ''} ${locked ? 'disabled' : ''}>
                    <span class="pm-slider"></span>
                </label>
                ${kebab}
            </div>
            ${_depsStripHTML(p)}
            ${_surfacesStripHTML(p)}
            ${_envStripHTML(p)}
        </div>
    `;
}

// ── Plugin surfaces (2026-08-23) ─────────────────────────────────────────────
// A plugin whose manifest declares `surfaces` (where its presence injections
// belong — avatar: chat only) gets a "Show in" strip; the user's picks are a
// per-plugin override core applies to prompt_inject/ghost_inject delivery.
// Labels come from the list payload (core/hooks.py SURFACES).
let _surfaceDefs = [];
// The packages strip under a card: hard `pip_dependencies` that are missing
// (the plugin is enabled but not loaded) or an optional `extra` not installed
// (the plugin runs; one feature waits). Both install through the same button.
function _depsStripHTML(p) {
    const deps = p.missing_deps || [];
    const extra = p.extra;
    if (p.needs_core) {
        // Written for a newer Sapphire: switched on, and not loaded until Sapphire is updated.
        return `
            <div class="pm-deps-warning" data-plugin-deps="${_esc(p.name)}">
                <span class="pm-deps-icon">&#x26A0;</span>
                <span class="pm-deps-text">Not loaded: needs Sapphire ${_esc(p.needs_core)} or later. Update Sapphire, or install an older version of this plugin.</span>
            </div>`;
    }
    if (deps.length) {
        return `
            <div class="pm-deps-warning" data-plugin-deps="${_esc(p.name)}">
                <span class="pm-deps-icon">&#x26A0;</span>
                <span class="pm-deps-text">Missing: ${_esc(deps.join(', '))}</span>
                <button class="btn btn-sm pm-deps-fix-btn" data-deps-plugin="${_esc(p.name)}">Install</button>
            </div>`;
    }
    if (extra && !extra.installed && !extra.hard) {
        return `
            <div class="pm-deps-warning pm-deps-optional" data-plugin-deps="${_esc(p.name)}" title="${_esc(extra.note || '')}">
                <span class="pm-deps-icon">&#x1F4E6;</span>
                <span class="pm-deps-text">${_esc(extra.label)} — not installed</span>
                <button class="btn btn-sm pm-deps-fix-btn" data-deps-plugin="${_esc(p.name)}">Install</button>
            </div>`;
    }
    return '';
}

function _surfacesStripHTML(p) {
    if (!Array.isArray(p.surfaces) || !_surfaceDefs.length) return '';
    const active = new Set(p.surfaces_active || []);
    return `
        <div class="pm-surfaces" data-plugin-surfaces="${_esc(p.name)}">
            <span class="pm-surfaces-label">Show in:</span>
            ${_surfaceDefs.map(s => `
            <label class="pm-surface-opt">
                <input type="checkbox" data-surface="${_esc(s.id)}" ${active.has(s.id) ? 'checked' : ''}>
                ${_esc(s.label)}
            </label>`).join('')}
        </div>`;
}

// ── Per-plugin conda environments ────────────────────────────────────────────
// Plugins with an "environment" manifest section run their services in a
// dedicated conda env (sapphire-plugin-<name>). Backend: core/plugin_envs.py.

// A service that is up but not ready yet, or failed to start
// (core/service_health.py, for services declaring "health").
function _svcNotReady(env) {
    return (env?.services || []).map(s => s.health).find(h => h && h.state !== 'ready') || null;
}

function _svcText(h) {
    if (h.state === 'error') return `Failed to start: ${h.error || 'see user/logs'}`;
    const p = h.progress, pct = p?.total ? ` ${Math.floor(100 * p.done / p.total)}%` : '';
    return `Starting - ${h.phase || 'working'}${pct}...`;
}

function _envStripHTML(p) {
    const env = p.env;
    let text, btn = '';
    if (!env?.required || env.state === 'ready') {
        const h = _svcNotReady(env);
        if (!h) return '';
        text = _svcText(h);
    } else if (env.state === 'building') {
        text = 'Building environment...';
    } else if (env.state === 'stale') {
        text = 'Environment outdated';
        btn = 'Rebuild';
    } else if (env.state === 'error') {
        text = 'Environment build failed';
        btn = 'Retry';
    } else if (env.state === 'unsupported') {
        text = env.why || 'Not available on this system';
    } else if (env.state === 'client') {
        text = `${env.client?.label || 'Client only'}: ${env.client?.help || 'uses its server on another computer'}`;
    } else if (env.state === 'no-conda') {
        text = 'Conda not found — needed for this plugin';
    } else {
        text = 'Needs its own Python environment';
        btn = 'Build';
    }
    return `
        <div class="pm-deps-warning pm-env-strip" data-plugin-env="${_esc(p.name)}">
            <span class="pm-deps-icon">&#x1F4E6;</span>
            <span class="pm-deps-text">${_esc(text)}</span>
            ${btn ? `<button class="btn btn-sm pm-env-build-btn" data-env-plugin="${_esc(p.name)}">${btn}</button>` : ''}
        </div>`;
}

function _syncEnvStrip(el, p) {
    if (!p) return;
    const card = el.querySelector(`.pm-card[data-plugin="${CSS.escape(p.name)}"]`);
    if (!card) return;
    card.querySelector('.pm-env-strip')?.remove();
    const html = _envStripHTML(p);
    if (html) {
        const tmpl = document.createElement('div');
        tmpl.innerHTML = html.trim();
        card.appendChild(tmpl.firstElementChild);
    }
}

// Simple Yes/No — deliberately lighter than the typed I-UNDERSTAND gate,
// which the user has already cleared by this point if the plugin needed it.
// A plugin that can use its server on another computer (manifest
// environment.client) gets a third answer: 'client'. Resolves 'build',
// 'client' or false.
function _confirmEnvBuild(title, env) {
    return new Promise(resolve => {
        const overlay = document.createElement('div');
        overlay.className = 'modal-overlay';
        overlay.innerHTML = `
            <div class="modal-base" style="max-width:420px">
                <div class="modal-header">
                    <h3>Build environment?</h3>
                    <button class="close-btn modal-x">&times;</button>
                </div>
                <div class="modal-body">
                    <p style="margin:0;color:var(--text-secondary);line-height:1.5">
                        ${_esc(title)} needs its own Python environment
                        (<code>${_esc(env.env_name || '')}</code>).
                        Building can download packages — possibly gigabytes — and take a while.
                        You can also build later from the plugin card.
                    </p>
                    ${env.client ? `<p style="margin:10px 0 0;color:var(--text-secondary);line-height:1.5">
                        <b>${_esc(env.client.label || 'Client only')}</b>: ${_esc(env.client.help || 'use its server on another computer, nothing downloaded here')}.
                    </p>` : ''}
                </div>
                <div class="modal-footer">
                    <button class="btn btn-secondary env-no">Not now</button>
                    ${env.client ? `<button class="btn btn-secondary env-client">${_esc(env.client.label || 'Client only')}</button>` : ''}
                    <button class="btn btn-primary env-yes">Build now</button>
                </div>
            </div>`;
        document.body.appendChild(overlay);
        requestAnimationFrame(() => overlay.classList.add('active'));
        let done = false;
        const close = val => {
            if (done) return;
            done = true;
            overlay.classList.remove('active');
            setTimeout(() => overlay.remove(), 300);
            resolve(val);
        };
        setupModalClose(overlay, () => close(false));
        overlay.querySelector('.modal-x').addEventListener('click', () => close(false));
        overlay.querySelector('.env-no').addEventListener('click', () => close(false));
        overlay.querySelector('.env-client')?.addEventListener('click', () => close('client'));
        overlay.querySelector('.env-yes').addEventListener('click', () => close('build'));
    });
}

// Client only: the plugin's own setting carries it (core reads it to keep
// the services off), then its settings page opens for where the server is.
async function _chooseClient(el, cached, name, client) {
    try {
        await pluginsAPI.saveSettings(name, { [client.setting]: true });
        if (cached?.env) cached.env.state = 'client';
        _syncEnvStrip(el, cached);
        _navigate(el, name);
    } catch (err) {
        ui.showToast(`Could not set client mode: ${err.message}`, 'error', 5000);
    }
}

async function _startEnvBuild(el, ctx, name) {
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    try {
        const res = await fetch(`/api/plugins/${name}/build-env`, {
            method: 'POST', headers: { 'X-CSRF-Token': csrf },
        });
        if (!res.ok) {
            const body = await res.json().catch(() => ({}));
            throw new Error(body.detail || res.status);
        }
        const cached = ctx.pluginList?.find(p => p.name === name);
        if (cached?.env) cached.env.state = 'building';
        _syncEnvStrip(el, cached);
        ui.showToast('Environment build started — watch the plugin card for progress', 'info');
        _pollEnvBuild(el, ctx, name);
    } catch (err) {
        ui.showToast(`Env build failed to start: ${err.message}`, 'error', 5000);
    }
}

const envPolling = new Set();
const svcPolling = new Set();

// Follow a starting service until it is ready or failed (~30 min cap).
async function _pollSvc(el, ctx, name) {
    if (svcPolling.has(name)) return;
    svcPolling.add(name);
    try {
        for (let i = 0; i < 900; i++) {
            await new Promise(r => setTimeout(r, 2000));
            let status;
            try {
                const res = await fetch(`/api/plugins/${name}/env-status`);
                if (!res.ok) return;
                status = await res.json();
            } catch { continue; }
            const cached = ctx.pluginList?.find(p => p.name === name);
            if (!cached) return;
            cached.env = status;
            _syncEnvStrip(el, cached);
            const h = _svcNotReady(status);
            if (!h || h.state === 'error') return;
        }
    } finally {
        svcPolling.delete(name);
    }
}

async function _pollEnvBuild(el, ctx, name) {
    if (envPolling.has(name)) return;
    envPolling.add(name);
    try {
        let misses = 0;   // consecutive failed status checks
        for (let i = 0; i < 1800; i++) {   // 2s interval, ~1h cap
            await new Promise(r => setTimeout(r, 2000));
            let status;
            try {
                const res = await fetch(`/api/plugins/${name}/env-status`);
                if (!res.ok) {
                    // Plugin uninstalled/route gone: don't grind a dead
                    // endpoint every 2s for an hour with no signal.
                    if (++misses >= 5) {
                        ui.showToast(`Lost track of the environment build for ${name} — status endpoint unavailable`, 'error');
                        return;
                    }
                    continue;
                }
                misses = 0;
                status = await res.json();
            } catch {
                if (++misses >= 5) {
                    ui.showToast(`Lost track of the environment build for ${name} — status endpoint unreachable`, 'error');
                    return;
                }
                continue;
            }

            const cached = ctx.pluginList?.find(p => p.name === name);
            if (cached) cached.env = status;

            if (status.state === 'building') {
                const card = el.querySelector(`.pm-card[data-plugin="${CSS.escape(name)}"]`);
                const text = card?.querySelector('.pm-env-strip .pm-deps-text');
                if (text) text.textContent = `Building environment - ${status.build?.step || 'working'}...`;
                continue;
            }

            _syncEnvStrip(el, cached);
            if (status.state === 'ready') {
                ui.showToast(`Environment ready for ${name} — plugin reloaded`, 'success');
                // Only re-render if the user is still on this tab — refreshTab()
                // redraws the ACTIVE tab and would wipe half-typed edits there.
                // ctx.pluginList is already updated above, so a later visit
                // renders the ready state without this refresh.
                if (ctx.isTabActive?.('plugins')) await ctx.refreshTab();
            } else {
                const lastLine = (status.log_tail || []).filter(Boolean).pop() || 'see user/logs';
                ui.showToast(`Environment build failed for ${name}: ${lastLine}`, 'error', 0);
            }
            return;
        }
        // Fell out of the loop: still "building" after the ~1h cap — say so
        // instead of freezing the strip at "Building…" with no explanation.
        ui.showToast(`Environment build for ${name} is still running after 1h — stopped watching; `
            + `check the plugin card or user/logs/env-build-${name}.log`, 'error', 0);
    } finally {
        envPolling.delete(name);
    }
}

export default {
    id: 'plugins',
    name: 'Plugins',
    icon: '🔌',
    description: 'Enable or disable feature plugins',

    render(ctx) {
        _surfaceDefs = ctx.pluginSurfaces || _surfaceDefs;
        const visible = (ctx.pluginList || []).filter(p => !_isHidden(p));
        if (!visible.length) return '<p class="text-muted">No feature plugins available.</p>';

        const allowUnsigned = ctx.settings?.ALLOW_UNSIGNED_PLUGINS ?? false;
        const managedLocked = ctx.managed && !ctx.unrestricted;
        const counts = _counts(visible);
        const sorted = _sortPlugins(_filterPlugins(visible, activeFilter));

        return `
            <div class="pm-header">
                <div class="pm-header-top">
                    <div class="pm-summary">Plugins <span class="pm-count-total">${counts.all} total \u00b7 ${counts.enabled} enabled</span></div>
                    <div class="pm-header-actions">
                        <button class="btn btn-sm pm-action-btn" id="check-all-updates-btn">\uD83D\uDD0D Check Updates</button>
                        <button class="btn btn-sm pm-action-btn" id="rescan-plugins-btn">\uD83D\uDD04 Rescan</button>
                        <button class="btn btn-sm btn-primary pm-action-btn" id="pm-install-toggle">+ Install Plugin</button>
                    </div>
                </div>
                ${!managedLocked ? `<div class="pm-unsigned-banner ${allowUnsigned ? 'pm-unsigned-on' : 'pm-unsigned-off'}">
                    <span class="pm-unsigned-icon">${allowUnsigned ? '⚠' : '🔒'}</span>
                    <div class="pm-unsigned-text">
                        <div class="pm-unsigned-state">${allowUnsigned ? 'Unsigned plugins ALLOWED' : 'Unsigned plugins blocked'}</div>
                        <div class="pm-unsigned-sub">${allowUnsigned ? 'Plugins without a verified signature can be enabled. Be careful what you install.' : 'Only signed plugins will load. Recommended for safety.'}</div>
                    </div>
                    <label class="pm-unsigned-switch">
                        <input type="checkbox" id="allow-unsigned-toggle" ${allowUnsigned ? 'checked' : ''}>
                        <span class="pm-unsigned-slider"></span>
                    </label>
                </div>` : ''}
                <div class="pm-filters">
                    <button class="pm-filter${activeFilter === 'all' ? ' active' : ''}" data-filter="all">All <span class="pm-filter-count">${counts.all}</span></button>
                    <button class="pm-filter${activeFilter === 'enabled' ? ' active' : ''}" data-filter="enabled">Enabled <span class="pm-filter-count">${counts.enabled}</span></button>
                    <button class="pm-filter${activeFilter === 'disabled' ? ' active' : ''}" data-filter="disabled">Disabled <span class="pm-filter-count">${counts.disabled}</span></button>
                    <button class="pm-filter${activeFilter === 'official' ? ' active' : ''}" data-filter="official">Official <span class="pm-filter-count">${counts.official}</span></button>
                    <button class="pm-filter${activeFilter === 'user' ? ' active' : ''}" data-filter="user">User <span class="pm-filter-count">${counts.user}</span></button>
                    <input type="search" class="pm-search" id="pm-search" placeholder="Search plugins…"
                           value="${_esc(searchTerm)}" autocomplete="off">
                </div>
            </div>
            <div class="pm-install-section" id="pm-install-section" style="display:none">
                <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;">
                    <input type="text" id="plugin-install-url" placeholder="GitHub URL (e.g. https://github.com/user/plugin)"
                           style="flex:1;padding:8px 10px;background:var(--input-bg);border:1px solid var(--border-light);border-radius:var(--radius-sm);color:var(--text-light);font-size:0.9em;">
                    <button class="btn btn-sm" id="plugin-install-url-btn">Install</button>
                </div>
                <div style="display:flex;gap:8px;align-items:center;">
                    <input type="file" id="plugin-install-file" accept=".zip" style="flex:1;font-size:0.85em;color:var(--text-muted);">
                    <button class="btn btn-sm" id="plugin-install-file-btn">Upload</button>
                </div>
            </div>
            <div class="pm-list">
                ${sorted.length ? _renderRows(sorted, ctx)
                    : '<p class="text-muted" style="text-align:center;padding:24px 0;">No plugins match this filter.</p>'}
                <p class="pm-search-empty text-muted" style="display:none;text-align:center;padding:24px 0;">No plugins match this search.</p>
            </div>
        `;
    },

    attachListeners(ctx, el) {
        // Install section toggle
        el.querySelector('#pm-install-toggle')?.addEventListener('click', () => {
            const section = el.querySelector('#pm-install-section');
            if (section) section.style.display = section.style.display === 'none' ? 'block' : 'none';
        });

        // Sideloading toggle
        const unsignedToggle = el.querySelector('#allow-unsigned-toggle');
        if (unsignedToggle) {
            unsignedToggle.addEventListener('change', async e => {
                const enabling = e.target.checked;
                if (enabling) {
                    const confirmed = await showDangerConfirm({
                        title: 'Allow Unsigned Plugins — No Signature Verification',
                        warnings: [
                            'Unsigned plugins have not been verified by Sapphire',
                            'They can execute arbitrary code with full system access',
                            'A malicious plugin could steal credentials, modify files, or exfiltrate data',
                            'Only enable this if you trust the source of your plugins',
                        ],
                        buttonLabel: 'Allow Unsigned',
                        doubleConfirm: true,
                        stage2Title: 'Final Confirmation — Unsigned Plugins',
                        stage2Warnings: [
                            'You are disabling signature verification for all non-system plugins',
                            'This cannot be undone automatically — you must manually disable plugins if compromised',
                            'Sapphire cannot guarantee the safety of unsigned code',
                        ],
                    });
                    if (!confirmed) { e.target.checked = false; return; }
                }
                try {
                    const res = await fetch('/api/settings/batch', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ settings: { ALLOW_UNSIGNED_PLUGINS: enabling } })
                    });
                    if (!res.ok) throw new Error('Failed to save');
                    ctx.commit('ALLOW_UNSIGNED_PLUGINS', enabling);
                    ui.showToast(`Unsigned plugins ${enabling ? 'allowed' : 'blocked'}`, enabling ? 'warning' : 'success');
                    if (!enabling) await ctx.refreshTab();
                } catch (err) {
                    e.target.checked = !enabling;
                    ui.showToast(`Setting failed: ${err.message}`, 'error');
                }
            });
        }

        // Rescan button
        const rescanBtn = el.querySelector('#rescan-plugins-btn');
        if (rescanBtn) {
            rescanBtn.addEventListener('click', async () => {
                rescanBtn.disabled = true;
                rescanBtn.textContent = 'Scanning...';
                try {
                    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
                    const res = await fetch('/api/plugins/rescan', { method: 'POST', headers: { 'X-CSRF-Token': csrf } });
                    if (!res.ok) throw new Error('Rescan failed');
                    const data = await res.json();
                    const added = data.added?.length || 0;
                    const removed = data.removed?.length || 0;
                    if (added || removed) {
                        ui.showToast(`Rescan: ${added} added, ${removed} removed`, 'success');
                        await ctx.refreshTab();
                    } else {
                        ui.showToast('No new plugins found', 'info');
                    }
                } catch (err) {
                    ui.showToast(`Rescan failed: ${err.message}`, 'error');
                } finally {
                    rescanBtn.disabled = false;
                    rescanBtn.textContent = 'Rescan';
                }
            });
        }

        // Check All Updates button
        const checkAllBtn = el.querySelector('#check-all-updates-btn');
        if (checkAllBtn) {
            checkAllBtn.addEventListener('click', async () => {
                // Row button + kebab item share .plugin-update-btn — dedupe by
                // plugin name so each plugin is checked ONCE, then mutate every
                // button for it (double-fire read "2 updates" for one, H7).
                const allBtns = Array.from(el.querySelectorAll('.plugin-update-btn'));
                const names = [...new Set(allBtns.map(b => b.dataset.plugin))];
                if (!names.length) {
                    ui.showToast('No user-installed plugins to check', 'info');
                    return;
                }
                checkAllBtn.disabled = true;
                checkAllBtn.textContent = 'Checking...';
                let updatesFound = 0, failed = 0, uncheckable = 0;
                await Promise.allSettled(names.map(async (name) => {
                    const btns = allBtns.filter(b => b.dataset.plugin === name);
                    try {
                        const result = await pluginsAPI.checkUpdate(name);
                        if (result.update_available) {
                            updatesFound++;
                            btns.forEach(b => {
                                b.textContent = `Update to v${result.remote_version}`;
                                b.classList.add('btn-primary');
                                b.classList.remove('plugin-update-btn');
                                b.addEventListener('click', () => _runPluginUpdate(b, name, result, ctx), { once: true });
                            });
                        } else if (result.reason === 'no_source' || result.reason === 'unsupported_source') {
                            uncheckable++;
                        } else if (result.reason) {
                            failed++;   // fetch_failed / version_unparseable
                        }
                    } catch { failed++; }
                }));
                // A failed check is NOT "up to date" — say so.
                if (failed > 0) {
                    ui.showToast(`${updatesFound} update${updatesFound === 1 ? '' : 's'} found · ${failed} check${failed === 1 ? '' : 's'} FAILED`, 'warning', 6000);
                } else if (updatesFound > 0) {
                    ui.showToast(`${updatesFound} update${updatesFound === 1 ? '' : 's'} available`, 'success');
                } else if (uncheckable > 0) {
                    ui.showToast(`Checkable plugins up to date · ${uncheckable} can't be checked (no update source)`, 'success');
                } else {
                    ui.showToast('All plugins up to date', 'success');
                }
                checkAllBtn.disabled = false;
                checkAllBtn.textContent = 'Check Updates';
            });
        }

        // Filter pills
        el.querySelectorAll('.pm-filter').forEach(btn => {
            btn.addEventListener('click', () => {
                activeFilter = btn.dataset.filter;
                ctx.refreshTab();
            });
        });

        // Search — show/hide rows, never re-render (bound handlers survive).
        const searchInput = el.querySelector('#pm-search');
        if (searchInput) {
            searchInput.addEventListener('input', () => {
                searchTerm = searchInput.value.trim();
                _applySearch(el, ctx);
            });
            // Re-apply a persisted term after any full re-render.
            if (searchTerm) _applySearch(el, ctx);
        }

        // Gear → navigate to plugin settings tab via custom event
        el.querySelectorAll('.pm-gear[data-settings-tab]').forEach(btn => {
            btn.addEventListener('click', () => _navigate(el, btn.dataset.settingsTab));
        });

        // Kebab open/close. Click the dots → toggle the menu. Click anywhere
        // else → close all open menus. ESC also closes. The kebab items
        // themselves carry .plugin-update-btn / .plugin-uninstall-btn /
        // .pm-kebab-reload classes — those handlers fire normally; we just
        // close the menu after the click bubbles. 2026-04-30.
        el.querySelectorAll('.pm-kebab-btn').forEach(btn => {
            btn.addEventListener('click', e => {
                e.stopPropagation();
                const menu = btn.parentElement.querySelector('.pm-kebab-menu');
                if (!menu) return;
                // Close all other open kebabs first
                el.querySelectorAll('.pm-kebab-menu').forEach(m => {
                    if (m !== menu) m.hidden = true;
                });
                menu.hidden = !menu.hidden;
            });
        });
        // Close any open kebab on outside click / ESC. Bind once per render.
        if (!el._kebabOutsideBound) {
            el._kebabOutsideBound = true;
            const closeAll = () => el.querySelectorAll('.pm-kebab-menu').forEach(m => m.hidden = true);
            document.addEventListener('click', e => {
                if (!e.target.closest('.pm-kebab')) closeAll();
            });
            document.addEventListener('keydown', e => {
                if (e.key === 'Escape') closeAll();
            });
        }

        // Reload plugin (kebab item) — fresh handler since this is a new
        // affordance. POST /api/plugins/{name}/reload, then refreshTab.
        el.querySelectorAll('.pm-kebab-reload').forEach(btn => {
            btn.addEventListener('click', async e => {
                e.stopPropagation();
                const name = btn.dataset.plugin;
                btn.disabled = true;
                btn.textContent = 'Reloading...';
                try {
                    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
                    const res = await fetch(`/api/plugins/${name}/reload`, {
                        method: 'POST', headers: { 'X-CSRF-Token': csrf },
                    });
                    if (!res.ok) {
                        throw await responseError(res);
                    }
                    ui.showToast(`Reloaded ${name}`, 'success');
                    await ctx.refreshTab();
                } catch (err) {
                    ui.showToast(`Reload failed: ${err.message}`, 'error');
                    btn.disabled = false;
                    btn.textContent = 'Reload';
                }
            });
        });

        // Install from URL
        const installUrlBtn = el.querySelector('#plugin-install-url-btn');
        if (installUrlBtn) {
            installUrlBtn.addEventListener('click', async () => {
                const urlInput = el.querySelector('#plugin-install-url');
                const url = urlInput?.value?.trim();
                if (!url) { ui.showToast('Enter a GitHub URL', 'warning'); return; }
                installUrlBtn.disabled = true;
                installUrlBtn.textContent = 'Installing...';
                try {
                    const result = await pluginsAPI.installPlugin({ url });
                    if (result.conflict) {
                        const confirmed = await showDangerConfirm({
                            title: `Replace Plugin: ${result.name}`,
                            warnings: [
                                `Installed: v${result.existing_version || '?'} by ${result.existing_author || 'unknown'}`,
                                `New: v${result.version || '?'} by ${result.author || 'unknown'}`,
                                'The existing plugin and its settings will be replaced',
                                'Plugin state data will be preserved',
                            ],
                            buttonLabel: 'Replace',
                        });
                        if (!confirmed) return;
                        const forced = await pluginsAPI.installPlugin({ url, force: true });
                        ui.showToast(`Updated ${forced.plugin_name} \u2192 v${forced.version}`, 'success');
                    } else {
                        ui.showToast(`Installed ${result.plugin_name} v${result.version}`, 'success');
                    }
                    urlInput.value = '';
                    await ctx.refreshTab();
                } catch (err) {
                    flash(`Install failed: ${err.message}`, 'error', 5);   // the server's row is the record
                } finally {
                    installUrlBtn.disabled = false;
                    installUrlBtn.textContent = 'Install';
                }
            });
        }

        // Install from zip
        const installFileBtn = el.querySelector('#plugin-install-file-btn');
        if (installFileBtn) {
            installFileBtn.addEventListener('click', async () => {
                const fileInput = el.querySelector('#plugin-install-file');
                const file = fileInput?.files?.[0];
                if (!file) { ui.showToast('Select a zip file', 'warning'); return; }
                installFileBtn.disabled = true;
                installFileBtn.textContent = 'Uploading...';
                try {
                    const result = await pluginsAPI.installPlugin({ file });
                    if (result.conflict) {
                        const confirmed = await showDangerConfirm({
                            title: `Replace Plugin: ${result.name}`,
                            warnings: [
                                `Installed: v${result.existing_version || '?'} by ${result.existing_author || 'unknown'}`,
                                `New: v${result.version || '?'} by ${result.author || 'unknown'}`,
                                'The existing plugin and its settings will be replaced',
                                'Plugin state data will be preserved',
                            ],
                            buttonLabel: 'Replace',
                        });
                        if (!confirmed) return;
                        const forced = await pluginsAPI.installPlugin({ file, force: true });
                        ui.showToast(`Updated ${forced.plugin_name} \u2192 v${forced.version}`, 'success');
                    } else {
                        ui.showToast(`Installed ${result.plugin_name} v${result.version}`, 'success');
                    }
                    fileInput.value = '';
                    await ctx.refreshTab();
                } catch (err) {
                    flash(`Install failed: ${err.message}`, 'error', 5);   // the server's row is the record
                } finally {
                    installFileBtn.disabled = false;
                    installFileBtn.textContent = 'Upload';
                }
            });
        }

        // Store ctx for delegated handlers
        el._pluginCtx = ctx;

        // Resume progress polling for any env build already in flight
        // (envPolling guards against duplicates across re-renders).
        (ctx.pluginList || []).forEach(p => {
            if (p.env?.state === 'building') _pollEnvBuild(el, ctx, p.name);
            else if (['starting', 'loading'].includes(_svcNotReady(p.env)?.state)) _pollSvc(el, ctx, p.name);
        });

        if (el._pluginsBound) return;
        el._pluginsBound = true;

        // ── Uninstall (delegated) ──
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.plugin-uninstall-btn');
            if (!btn) return;
            const name = btn.dataset.plugin;
            const ctx = el._pluginCtx;
            const plugin = ctx.pluginList?.find(p => p.name === name);

            const confirmed = await showDangerConfirm({
                title: `Uninstall Plugin: ${plugin?.title || name}`,
                warnings: [
                    'The plugin and all its settings will be permanently deleted',
                    'Plugin state data will also be removed',
                    'This cannot be undone',
                ],
                buttonLabel: 'Uninstall',
            });
            if (!confirmed) return;

            btn.disabled = true;
            btn.textContent = 'Removing...';
            try {
                await pluginsAPI.uninstallPlugin(name);
                try {
                    const { unregisterPluginSettings } = await import('../../shared/plugin-registry.js');
                    unregisterPluginSettings(name);
                    ctx.syncDynamicTabs();
                } catch (_) {}
                ui.showToast(`Uninstalled ${plugin?.title || name}`, 'success');
                window.dispatchEvent(new CustomEvent('functions-changed'));
                await ctx.refreshTab();
            } catch (err) {
                ui.showToast(`Uninstall failed: ${err.message}`, 'error', 5000);
                btn.disabled = false;
                btn.textContent = 'Uninstall';
            }
        });

        // ── Purge data (delegated) ──
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.plugin-purge-btn');
            if (!btn) return;
            const name = btn.dataset.plugin;
            const ctx = el._pluginCtx;
            const plugin = ctx.pluginList?.find(p => p.name === name);
            const confirmed = await showDangerConfirm({
                title: `Purge data: ${plugin?.title || name}`,
                warnings: [
                    'Everything this plugin stored about you is deleted — its state file, its rows in every chat, and the accounts you connected in it (with their passwords)',
                    'The plugin stays installed and configured',
                    'Rows in sealed (locked-vault) chats are skipped — unlock and purge again to reach them',
                    'This cannot be undone',
                ],
                buttonLabel: 'Purge',
            });
            if (!confirmed) return;
            btn.disabled = true;
            btn.textContent = 'Purging...';
            try {
                const r = await pluginsAPI.purgePluginData(name);
                const skipped = r.skipped_sealed ? ` · ${r.skipped_sealed} sealed chat(s) skipped` : '';
                ui.showToast(`Purged ${plugin?.title || name}: ${r.rows} row(s), ${r.files} file(s)${r.accounts ? `, ${r.accounts} account(s)` : ''}${skipped}`, 'success', 5000);
                if (r.accounts_left) ui.showToast(`${plugin?.title || name}: its stored accounts could NOT be removed from the credential store. See the log.`, 'error', 9000);
                if (r.back === false) ui.showToast(`${plugin?.title || name} did not start again after the purge. Reload it from its card, or restart Sapphire.`, 'error', 9000);
            } catch (err) {
                ui.showToast(`Purge failed: ${err.message}`, 'error', 5000);
            } finally {
                btn.disabled = false;
                btn.textContent = 'Purge data';
            }
        });

        // ── Revert last update (delegated) ──
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.plugin-revert-btn');
            if (!btn) return;
            const name = btn.dataset.plugin;
            const ctx = el._pluginCtx;

            const confirmed = await showDangerConfirm({
                title: `Revert ${name} to previous version`,
                warnings: [
                    'Swaps back to the copy retained by the last update',
                    'The current version stays retained — revert again to toggle back',
                ],
                buttonLabel: 'Revert',
            });
            if (!confirmed) return;

            btn.disabled = true;
            btn.textContent = 'Reverting...';
            try {
                const r = await pluginsAPI.revertPlugin(name);
                ui.showToast(`Reverted ${name} to v${r.version || '?'}`, 'success');
                window.dispatchEvent(new CustomEvent('functions-changed'));
                document.dispatchEvent(new CustomEvent('sapphire:plugin_updated', { detail: { plugin: name } }));
                await ctx.refreshTab();
            } catch (err) {
                ui.showToast(`Revert failed: ${err.message}`, 'error', 5000);
                btn.disabled = false;
                btn.textContent = 'Revert last update';
            }
        });

        // ── Check update (delegated) ──
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.plugin-update-btn');
            if (!btn) return;
            const name = btn.dataset.plugin;
            const ctx = el._pluginCtx;

            btn.disabled = true;
            btn.textContent = 'Checking...';
            const resetBtn = (label) => {
                btn.textContent = label;
                setTimeout(() => { btn.textContent = 'Check Update'; btn.disabled = false; }, 2500);
            };
            try {
                const result = await pluginsAPI.checkUpdate(name);
                if (result.update_available) {
                    btn.textContent = `Update to v${result.remote_version}`;
                    btn.disabled = false;
                    btn.classList.add('btn-primary');
                    btn.classList.remove('plugin-update-btn');
                    btn.addEventListener('click', () => _runPluginUpdate(btn, name, result, ctx), { once: true });
                } else if (result.reason === 'needs_sapphire') {
                    // A newer version is out, written for a newer Sapphire: not an update this install can take.
                    ui.showToast(`${name}: v${result.remote_version} needs Sapphire ${result.needs_sapphire} or later. Update Sapphire first.`, 'info', 6000);
                    resetBtn(`Needs Sapphire ${result.needs_sapphire}`);
                } else if (result.reason === 'no_source') {
                    // "Up to date" here would be a lie \u2014 we never checked.
                    ui.showToast(`${name}: installed manually \u2014 no update source on record`, 'info');
                    resetBtn('No source');
                } else if (result.reason === 'unsupported_source') {
                    ui.showToast(`${name}: update source isn't GitHub or GitLab \u2014 can't check`, 'info');
                    resetBtn('Not checkable');
                } else if (result.reason === 'fetch_failed') {
                    ui.showToast(`${name}: couldn't fetch the remote manifest \u2014 source unreachable or moved`, 'error');
                    btn.textContent = 'Check Update';
                    btn.disabled = false;
                } else if (result.reason === 'version_unparseable') {
                    ui.showToast(`${name}: can't compare versions (local "${result.current_version}", remote "${result.remote_version}")`, 'warning', 6000);
                    btn.textContent = 'Check Update';
                    btn.disabled = false;
                } else {
                    resetBtn(`Up to date (v${result.remote_version || result.current_version})`);
                }
            } catch (err) {
                ui.showToast(`Update check failed: ${err.message}`, 'error');
                btn.textContent = 'Check Update';
                btn.disabled = false;
            }
        });

        // ── Show in (plugin surfaces, delegated) ──
        el.addEventListener('change', async e => {
            const strip = e.target.closest('.pm-surfaces');
            if (!strip || !e.target.matches('input[data-surface]')) return;
            const name = strip.dataset.pluginSurfaces;
            const chosen = [...strip.querySelectorAll('input[data-surface]:checked')]
                .map(i => i.dataset.surface);
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
            try {
                const res = await fetch(`/api/plugins/${encodeURIComponent(name)}/surfaces`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
                    body: JSON.stringify({ surfaces: chosen }),
                });
                if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
                const p = (el._pluginCtx?.pluginList || []).find(x => x.name === name);
                if (p) p.surfaces_active = chosen;
                ui.showToast(chosen.length ? `${name}: shows in ${chosen.join(', ')}` : `${name}: hidden everywhere`, 'success', 1800);
            } catch (err) {
                ui.showToast(`Surfaces save failed: ${err.message}`, 'error');
            }
        });

        // ── Install packages (delegated): the ONE pip engine's modal —
        // what it is, Install, pip's words as they come, done — for a hard
        // dependency and an optional extra alike (core/extras.py). The server
        // reloads the plugin when pip is through.
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.pm-deps-fix-btn');
            if (!btn) return;
            const name = btn.dataset.depsPlugin;
            const ctx = el._pluginCtx;

            btn.disabled = true;
            try {
                const depInfo = await (await fetch(`/api/plugins/${name}/check-deps`)).json().catch(() => ({}));
                if (depInfo && depInfo.can_auto_install === false) {
                    // System Python — manual only
                    ui.showToast(`Cannot auto-install on system Python. Run manually:\n${depInfo.command || ''}`, 'warning', 0);
                    btn.textContent = 'Manual';
                    btn.disabled = false;
                    return;
                }
                const ok = await ensureExtra(`plugin:${name}`);
                if (ok) {
                    const cached = ctx.pluginList?.find(p => p.name === name);
                    if (cached) { cached.missing_deps = []; if (cached.extra) cached.extra.installed = true; }
                    await ctx.refreshTab();
                } else {
                    btn.disabled = false;
                }
            } catch (err) {
                ui.showToast(`Install failed: ${err.message}`, 'error', 5000);
                btn.textContent = 'Install';
                btn.disabled = false;
            }
        });

        // ── Build plugin env (delegated) ──
        el.addEventListener('click', async e => {
            const btn = e.target.closest('.pm-env-build-btn');
            if (!btn) return;
            btn.disabled = true;
            await _startEnvBuild(el, el._pluginCtx, btn.dataset.envPlugin);
            btn.disabled = false;
        });

        // ── Toggle (delegated) ──
        el.addEventListener('change', async e => {
            const name = e.target.dataset.pluginToggle;
            if (!name) return;

            const ctx = el._pluginCtx;

            if (toggling.has(name)) {
                e.preventDefault();
                e.target.checked = !e.target.checked;
                return;
            }

            // Per-plugin unsigned gate
            if (e.target.checked) {
                const plugin = ctx.pluginList.find(p => p.name === name);
                if (plugin?.verify_msg === 'unsigned') {
                    toggling.add(name);
                    const unsignedOk = await showDangerConfirm({
                        title: `Enable Unsigned Plugin: ${plugin.title || plugin.name}`,
                        warnings: [
                            'This plugin has no verified signature',
                            'It will execute code with access to your system',
                            'Review the plugin source before enabling',
                        ],
                        buttonLabel: 'Enable Plugin',
                    });
                    toggling.delete(name);
                    if (!unsignedOk) { e.target.checked = false; return; }
                }
            }

            // Danger gate for risky plugins
            const dangerConfig = DANGER_PLUGINS[name];
            if (dangerConfig && e.target.checked) {
                const ackKey = `sapphire_danger_ack_${name}`;
                if (!localStorage.getItem(ackKey)) {
                    toggling.add(name);
                    const confirmed = await showDangerConfirm(dangerConfig);
                    toggling.delete(name);
                    if (!confirmed) { e.target.checked = false; return; }
                    localStorage.setItem(ackKey, Date.now().toString());
                }
            }

            toggling.add(name);
            e.target.disabled = true;

            const card = e.target.closest('.pm-card');

            try {
                const res = await fetch(`/api/webui/plugins/toggle/${name}`, { method: 'PUT' });
                if (!res.ok) {
                    const body = await res.json().catch(() => ({}));
                    throw new Error(body.detail || body.error || res.status);
                }
                const data = await res.json();
                // data.warning rides for API callers; the notification row the
                // route posted is the toast (shared/notify.js renders it once).

                const cached = ctx.pluginList.find(p => p.name === name);
                if (cached) cached.enabled = data.enabled;
                // An engine switch: the Mind views' 3 s probe cache must not
                // keep showing the old engine's tabs (hunt D7).
                if (typeof cached?.essential === 'string') window._palaceProbe = null;

                if (data.enabled && cached?.settingsUI) {
                    await ctx.loadPluginTab(name, cached.settingsUI);
                } else if (!data.enabled) {
                    const { unregisterPluginSettings } = await import('../../shared/plugin-registry.js');
                    unregisterPluginSettings(name);
                    ctx.syncDynamicTabs();
                }

                // Sync sidebar (settings tab list) — cheap, no grid rerender.
                if (cached?.settingsUI) ctx.refreshSidebar();

                // Update missing_deps on cached so the in-place tile sync
                // shows/removes the warning strip correctly.
                if (cached) {
                    cached.missing_deps = (data.enabled && data.missing_deps?.length)
                        ? data.missing_deps
                        : [];
                }

                // In-place row + counts update — avoids the full list
                // re-render that ctx.refreshTab() previously triggered.
                const visible = (ctx.pluginList || []).filter(p => !_isHidden(p));
                _updateRowInPlace(el, ctx, name, ctx.lockedPlugins.includes(name));
                _updateFilterCountsInPlace(el, visible);

                // If the active filter would now hide this plugin (e.g.
                // user is on "Enabled" and just disabled it), fade the
                // row out and remove it. Otherwise leave it in place.
                const stillMatchesFilter = _filterPlugins([cached], activeFilter).length > 0;
                if (!stillMatchesFilter) {
                    const card = el.querySelector(`.pm-card[data-plugin="${CSS.escape(name)}"]`);
                    if (card) _fadeOutAndRemove(card);
                }

                window.dispatchEvent(new CustomEvent('functions-changed'));
                document.dispatchEvent(new CustomEvent('sapphire:plugin_toggled', { detail: data }));
                // Just enabled and its packages are not here (hard deps, or an
                // optional extra): offer the install now, on this click's say-so
                // (core/extras.py). Declined → the card keeps its Install button.
                if (data.enabled && (data.missing_deps?.length || (cached?.extra && !cached.extra.installed))) {
                    ensureExtra(`plugin:${name}`).then(ok => {
                        if (!ok) return;
                        if (cached) { cached.missing_deps = []; if (cached.extra) cached.extra.installed = true; }
                        ctx.refreshTab();
                    }).catch(err => ui.showToast(`Install failed: ${err.message}`, 'error', 5000));
                }

                ui.showToast(`${cached?.title || name} ${data.enabled ? 'enabled' : 'disabled'}`, 'success');

                // Env-needing plugin just enabled — offer to build (simple
                // Yes/No; the heavy typed gates have already run above).
                if (data.enabled && data.env?.required
                    && ['missing', 'stale', 'error'].includes(data.env.state)) {
                    if (cached) cached.env = data.env;
                    _syncEnvStrip(el, cached);
                    const choice = await _confirmEnvBuild(cached?.title || name, data.env);
                    if (choice === 'build') await _startEnvBuild(el, ctx, name);
                    if (choice === 'client') await _chooseClient(el, cached, name, data.env.client);
                }
            } catch (err) {
                e.target.checked = !e.target.checked;
                const msg = (err.message || 'Unknown error').replace(/^Plugin blocked:\s*/, '');
                ui.showToast(msg, 'error', 5000);
            } finally {
                toggling.delete(name);
                e.target.disabled = false;
            }
        });
    }
};
