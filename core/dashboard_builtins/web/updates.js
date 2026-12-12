// core-widgets/updates.js — Updates panel (version + plugin updates).

function _esc(s) {
    return String(s ?? '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function _agoStr(ts) {
    const sec = Math.floor((Date.now() / 1000) - ts);
    if (sec < 60) return 'just now';
    if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
    if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
    return `${Math.floor(sec / 86400)}d ago`;
}

export async function render(container, ctx) {
    let aborted = false;
    let updateStatus = null;

    const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';

    // One small link in line 1 that calls the server and paints its answer.
    function link(line1, cls, method, url, body, done) {
        line1.querySelector(cls)?.addEventListener('click', async (ev) => {
            ev.preventDefault();
            try {
                const res = await ctx.api.fetch(url, {
                    method, headers: { 'X-CSRF-Token': csrf(), 'Content-Type': 'application/json' },
                    body: body ? JSON.stringify(body) : undefined,
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    throw new Error(err.detail || `HTTP ${res.status}`);
                }
                updateStatus = { ...updateStatus, ...(await res.json()) };
                if (aborted) return;
                ctx.api.toast(done, 'success');
                paintLine1();
            } catch (e) {
                ctx.api.toast(e.message, 'error', 6000);
            }
        });
    }

    function paintLine1() {
        if (!updateStatus) {
            container.querySelector('.upd-line1').innerHTML = '<span class="dim">checking...</span>';
            return;
        }
        const line1 = container.querySelector('.upd-line1');
        const s = updateStatus;
        const note = s.note ? ` <span class="dim">· ${_esc(s.note)}</span>` : '';
        if (s.hold && !s.pending_update) {
            // Updates were put on hold (Sapphire was taken back to an earlier version on purpose).
            line1.innerHTML = `<span class="dash-pill warn">updates on hold</span> <span class="dim">· ${_esc(s.hold.reason)}</span> <a href="#" class="upd-lift dim">lift the hold</a>`;
            link(line1, '.upd-lift', 'DELETE', '/api/system/update-hold', null, 'Updates are on again');
            return;
        }
        if ((s.pointer_problem || s.too_old) && !s.pending_update) {
            // Nothing is offered, and why: never a guess at "current".
            line1.innerHTML = `<span class="dash-pill warn">no update offered</span> <strong>v${_esc(s.current)}</strong> <span class="dim" title="${_esc(s.pointer_problem || s.too_old)}">· ${_esc(s.pointer_problem || s.too_old)}</span>`;
            return;
        }
        if (s.skipped && !s.pending_update) {
            line1.innerHTML = `<span class="dash-pill">v${_esc(s.skipped)} skipped</span> <span class="dim">· running v${_esc(s.current)}</span> <a href="#" class="upd-unskip dim">offer it again</a>`;
            link(line1, '.upd-unskip', 'DELETE', '/api/system/update-skip', null, 'It is offered again');
            return;
        }
        if (s.major_available && !s.pending_update) {
            // A major version: offered, never pushed. Taken only from the Update action, by name.
            const change = s.data_change ? ' · changes how your data is stored, once' : '';
            line1.innerHTML = `<span class="dash-pill">v${_esc(s.latest)} · major version</span> <span class="dim">· running v${_esc(s.current)}${change}</span>${note} <a href="#" class="upd-skip dim">skip it</a>`;
            link(line1, '.upd-skip', 'POST', '/api/system/update-skip', { version: s.latest }, `v${s.latest} skipped`);
            return;
        }
        if (updateStatus.pending_update) {
            // A scheduled update is waiting on a restart — surface it and
            // offer the exit (a stranded marker used to lock updates forever).
            line1.innerHTML = `<span class="dash-pill warn" data-attention="warn">update pending restart</span> <a href="#" class="upd-cancel dim">cancel</a>`;
            line1.querySelector('.upd-cancel')?.addEventListener('click', async (ev) => {
                ev.preventDefault();
                try {
                    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
                    const res = await ctx.api.fetch('/api/system/update', { method: 'DELETE', headers: { 'X-CSRF-Token': csrf } });
                    if (!res.ok) {
                        const err = await res.json().catch(() => ({}));
                        throw new Error(err.detail || `HTTP ${res.status}`);
                    }
                    ctx.api.toast('Pending update cancelled', 'success');
                    check();
                } catch (e) {
                    ctx.api.toast(`Cancel failed: ${e.message}`, 'error');
                }
            });
            return;
        }
        if (updateStatus.available) {
            const ago = updateStatus.last_check ? _agoStr(updateStatus.last_check) : 'just now';
            line1.innerHTML = `<span class="dash-pill warn" data-attention="warn">v${_esc(updateStatus.latest)} available</span> <span class="dim">· running v${_esc(updateStatus.current)} · ${_esc(ago)}</span>${note} <a href="#" class="upd-skip dim">skip it</a>`;
            link(line1, '.upd-skip', 'POST', '/api/system/update-skip', { version: updateStatus.latest }, `v${updateStatus.latest} skipped`);
        } else if (!updateStatus.last_check) {
            // No successful check yet — "✓ current" here would be a guess.
            line1.innerHTML = `<span class="dash-pill">not checked yet</span> <strong>v${_esc(updateStatus.current)}</strong> <span class="dim">· use Check now</span>`;
        } else {
            const branchNote = updateStatus.blocked_branch
                ? ` · ${_esc(updateStatus.branch)} (manual pull only)` : '';
            line1.innerHTML = `<span class="dash-pill success">✓ current</span> <strong>v${_esc(updateStatus.current)}</strong> <span class="dim">· ${_esc(_agoStr(updateStatus.last_check))}${branchNote}</span>`;
        }
    }

    // Why Force pull won't work right now, or null if it would. Rendered as
    // an immediate toast instead of the old advertise-then-400 round trip.
    function _pullBlockedReason() {
        const s = updateStatus;
        if (!s) return null;
        if (s.docker) return 'Docker install — update with docker compose pull';
        if (s.managed) return 'Managed install — updates are handled for you';
        if (s.has_git === false) return 'Not a git install — download a release from GitHub';
        if (s.is_fork) return 'Fork detected — pull from upstream manually';
        if (s.blocked_branch) return `You're on '${s.branch}' — auto-update only runs on main. Pull manually.`;
        if (s.hold) return `Updates are on hold: ${s.hold.reason}. Lift the hold first.`;
        if (s.pointer_problem) return `No update is offered: ${s.pointer_problem}.`;
        if (s.too_old) return s.too_old;
        return null;
    }

    async function check(force = false, retry = 0) {
        try {
            const res = await ctx.api.fetch('/api/system/update-check' + (force ? '?force=1' : ''));
            if (!res.ok) throw new Error('Check failed');
            updateStatus = await res.json();
            if (aborted) return;
            // Cold boot: the endpoint fires its first GitHub check async and
            // returns last_check=0 meanwhile — poll briefly before painting
            // "not checked yet" (same pattern as dashboard.js checkForUpdate).
            if (!force && !updateStatus.last_check && !updateStatus.pending_update && retry < 3) {
                setTimeout(() => { if (!aborted) check(false, retry + 1); }, 2000);
                return;
            }
            paintLine1();
            if (updateStatus.available) {
                window.dispatchEvent(new CustomEvent('update-available', { detail: updateStatus }));
            }
        } catch (e) {
            if (aborted) return;
            container.querySelector('.upd-line1').innerHTML = '<span class="dim">could not check</span>';
        }
    }

    async function loadPluginUpdates() {
        try {
            const data = await ctx.api.listStorePlugins({ featured: true, perPage: 5 });
            if (aborted) return;
            const items = (data && data.items) || [];
            const updateCount = items.filter(i => i.installed_state === 'update_available').length;
            const line2 = container.querySelector('.upd-line2');
            if (updateCount > 0) {
                line2.innerHTML = `<span class="dash-pill warn" data-attention="warn">${updateCount}</span> plugin update${updateCount === 1 ? '' : 's'}`;
            } else {
                // only the featured few were asked about: never "plugins current" for all of them
                line2.innerHTML = '<span class="dash-pill success">✓</span> featured plugins current';
            }
        } catch {
            const line2 = container.querySelector('.upd-line2');
            if (line2) line2.innerHTML = '<span class="dim">store unavailable</span>';
        }
    }

    container.innerHTML = `
        <div class="dash-action-panel-info-line upd-line1"><span class="dim">checking...</span></div>
        <div class="dash-action-panel-info-line upd-line2"><span class="dim">plugin updates: —</span></div>
    `;

    check();
    loadPluginUpdates();

    return {
        title: 'Updates',
        actions: [
            {
                icon: '↑', label: 'Check now',
                onClick: () => {
                    container.querySelector('.upd-line1').innerHTML = '<span class="dim">checking...</span>';
                    check(true);
                },
            },
            {
                icon: '⤴', label: 'Force pull (git)',
                onClick: async () => {
                    const blocked = _pullBlockedReason();
                    if (blocked) { ctx.api.toast(blocked, 'warning', 6000); return; }
                    // A major version is taken by name, never by the ordinary yes.
                    const major = !!updateStatus?.major_available;
                    const bare = (v) => String(v ?? '').trim().replace(/^v/i, '');
                    let typed = null;
                    if (major) {
                        const words = `Sapphire ${updateStatus.latest} is a major version`
                            + (updateStatus.data_change ? ', and it changes how your data is stored, once' : '')
                            + `.${updateStatus.note ? ' ' + updateStatus.note : ''}\n\nA full backup is made first. `
                            + `To install it, type the version number (${updateStatus.latest}):`;
                        typed = bare(prompt(words));
                        if (typed !== bare(updateStatus.latest)) return;
                    } else if (!confirm('Schedule an update? Sapphire will pre-flight the git state, take a backup, then restart to pull and install dependencies.')) return;
                    try {
                        const res = await ctx.api.fetch('/api/system/update', {
                            method: 'POST', headers: { 'X-CSRF-Token': csrf(), 'Content-Type': 'application/json' },
                            body: JSON.stringify({ accept_major: typed }),
                        });
                        if (!res.ok) {
                            const err = await res.json().catch(() => ({}));
                            throw new Error(err.detail || `HTTP ${res.status}`);
                        }
                        const data = await res.json();
                        if (data.status === 'scheduled') {
                            ctx.api.toast(data.message || 'Update scheduled. Restarting...', 'success');
                            ctx.api.pollForRestart?.();
                        } else {
                            ctx.api.toast(data.message || 'No update needed', 'success');
                        }
                    } catch (e) {
                        ctx.api.toast(`Update refused: ${e.message}`, 'error');
                    }
                },
            },
        ],
        cleanup: () => { aborted = true; },
    };
}
