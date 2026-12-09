// settings-tabs/backup.js - Backup management
import * as ui from '../../ui.js';
import { showDangerConfirm } from '../../shared/danger-confirm.js';
import { responseError, errorText } from '../../shared/fetch.js';
import { saveBlob } from '../../shared/download.js';

let backups = { daily: [], weekly: [], monthly: [], manual: [], update: [] };
let expanded = {};
let sendPoll = null;

export default {
    id: 'backup',
    name: 'Backup',
    icon: '\uD83D\uDCBE',
    description: 'Automatic and manual backups of user data',
    keys: ['BACKUPS_ENABLED', 'BACKUPS_HOUR', 'BACKUPS_KEEP_DAILY', 'BACKUPS_KEEP_WEEKLY', 'BACKUPS_KEEP_MONTHLY', 'BACKUPS_KEEP_MANUAL', 'BACKUPS_MAX_SIZE_WARN_MB', 'BACKUPS_DIR'],

    render(ctx) {
        return `
            <div id="backup-restore-banner"></div>
            <div id="backup-health"></div>
            ${ctx.renderFields(this.keys)}

            <div class="backup-section-divider" style="margin-top:12px">
                <h4 style="margin:0 0 6px;font-size:var(--font-sm)">Encryption</h4>
                <div style="font-size:var(--font-xs);color:var(--text-muted);margin-bottom:8px;line-height:1.6">
                    One password seals everything that leaves this machine. <strong>Write it down</strong> &mdash; nothing else opens a sealed backup.
                </div>
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                    <span id="backup-pw-state" style="font-size:var(--font-xs);font-weight:600;padding:4px 9px;border-radius:999px;white-space:nowrap;background:var(--bg-tertiary);color:var(--text-muted)">&hellip;</span>
                    <input type="password" id="backup-pw" autocomplete="new-password" placeholder="Set the backup password…"
                        style="flex:1;min-width:200px;padding:8px 10px;background:var(--bg-tertiary);border:1px solid var(--border);border-radius:6px;color:var(--text-bright);box-sizing:border-box">
                    <button class="btn-sm" id="backup-pw-save">Save</button>
                    <span id="backup-pw-msg" style="font-size:var(--font-xs);color:var(--text-secondary)"></span>
                </div>
                <label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:var(--font-sm);cursor:pointer">
                    <input type="checkbox" id="backup-encrypt">
                    <span>Encrypt local backups too <span style="color:var(--text-muted);font-size:var(--font-xs)">(off by default &mdash; they sit beside the live data; lose the password, lose them)</span></span>
                </label>
            </div>

            <div class="backup-hero">
                <button class="backup-now-btn" id="backup-now">Backup Now</button>
                <button class="backup-now-btn backup-send-btn" id="backup-send" disabled title="Sends the newest backup, sealed, to every device that holds backups">Send to devices</button>
                <div>
                    <div class="backup-stats" id="backup-stats"></div>
                    <div class="backup-stats" id="backup-devices"></div>
                </div>
            </div>

            <div class="backup-info" style="margin:16px 0;padding:12px 16px;background:var(--bg-secondary);border-radius:8px;font-size:var(--font-sm);line-height:1.6">
                <div style="margin-bottom:8px"><strong>Included in backups:</strong></div>
                <div style="color:var(--text-secondary)">
                    Chat history, prompts, toolsets, spices, scheduled tasks,
                    settings, memories, knowledge, AI notes, user plugins,
                    plugin state, and avatars
                </div>
                <div style="margin:10px 0 4px"><strong>Not included:</strong></div>
                <div style="color:var(--text-muted)" id="backup-keys-note">
                    Your keys and passwords: API keys, account passwords, wallets, SSH servers,
                    the keys and tokens typed into plugin pages, webhook secrets, device passwords
                    and API tokens. They are kept in Sapphire's config folder, which no backup takes
                    (~/.config/sapphire/ on Linux, %APPDATA%\\Sapphire on Windows,
                    ~/Library/Application Support/Sapphire on macOS, or the config volume in Docker);
                    the keys and passwords in it are in an encrypted store. A backup restored on another
                    computer brings none of them: you type them again, from the file you download below
                </div>
                <div style="margin:10px 0 4px"><strong>Still inside a backup:</strong></div>
                <div style="color:var(--text-muted)">
                    Things that prove who an account or a device is: Telegram sign-in sessions,
                    phone-pairing and TLS keys, the keys of worker doors, the plugin signing key.
                    Also a secret you wrote into an ordinary setting: an auth header under an LLM
                    provider's extra headers, a password inside a server address, a remote speech
                    server's pairing string. Whoever holds a backup holds those. Backups made
                    before plugin keys moved to the encrypted store still hold what they held then.
                    A restore never changes your login or your saved keys
                </div>
            </div>

            <div class="backup-section-divider" style="margin-top:16px">
                <h4 style="margin:0 0 8px;font-size:var(--font-sm)">Your keys and passwords</h4>
                <div style="font-size:var(--font-xs);color:var(--text-muted);margin-bottom:8px;line-height:1.6">
                    No backup holds them, and the store they are kept in opens on this computer only. Download them as
                    one readable file and keep it somewhere offline: on a new computer you type them in again from it.
                    <strong>Whoever holds that file holds every account in it.</strong>
                </div>
                <button class="btn-sm" id="backup-keys-download">Download my keys…</button>
            </div>

            <div class="backup-section-divider" style="margin-top:16px">
                <h4 style="margin:0 0 8px;font-size:var(--font-sm)">Exclude from backups</h4>
                <div style="font-size:var(--font-xs);color:var(--text-muted);margin-bottom:6px;line-height:1.7">
                    Skip folders or files you don't want backed up &mdash; one per line.<br>
                    Type a folder name to skip it &nbsp;&rarr;&nbsp; <code>piper-voices</code> &nbsp;&middot;&nbsp; <code>rag</code><br>
                    Use a star <code>*</code> for "anything" &nbsp;&rarr;&nbsp; <code>*.log</code> (all log files) &nbsp;&middot;&nbsp; <code>history/*</code> (everything in history)<br>
                    Saves automatically. Your keys and passwords are not in a backup either way (see above for what still is).
                </div>
                <textarea id="backup-excludes" rows="4" spellcheck="false"
                    style="width:100%;font-family:var(--font-mono,monospace);font-size:var(--font-xs);padding:8px;background:var(--bg-tertiary);border:1px solid var(--border);border-radius:6px;color:var(--text-bright);resize:vertical;box-sizing:border-box"
                    placeholder="rag/*&#10;*.log"></textarea>
                <div style="display:flex;gap:10px;align-items:center;margin-top:8px;flex-wrap:wrap">
                    <button class="btn-sm" id="backup-checksize">Check size</button>
                    <span id="backup-size-result" style="font-size:var(--font-sm);color:var(--text-secondary)"></span>
                </div>
                <div id="backup-size-breakdown" style="margin-top:8px"></div>
                <div id="backup-skipped" style="margin-top:12px"></div>
            </div>

            <div class="backup-section-divider">
                <h4 style="margin:0 0 10px;font-size:var(--font-sm)">Backup Files</h4>
                <div id="backup-lists"></div>
            </div>

            <div class="backup-section-divider" style="margin-top:16px">
                <h4 style="margin:0 0 8px;font-size:var(--font-sm)">Restore from a file</h4>
                <div style="font-size:var(--font-xs);color:var(--text-muted);margin-bottom:6px;line-height:1.6">
                    Upload a backup (<code>.tar.gz</code> or <code>.sapphirebak</code>) of a <code>user/</code> folder. Sapphire checks it, then restarts and swaps it in. What it replaces is kept as <code>user.old</code>; what a backup never holds (models, a plugin&rsquo;s media, your excluded folders, this computer&rsquo;s logins) stays where it is.
                </div>
                <button class="btn-sm" id="backup-restore-upload">Choose a backup file…</button>
                <input type="file" id="backup-restore-file" accept=".tar.gz,.gz,.sapphirebak" style="display:none">
            </div>
        `;
    },

    async attachListeners(ctx, el) {
        await this.loadBackups(el);
        await this.loadRestoreResult(el);

        // Encryption: THE backup password (moved here from Remembrance
        // 2026-10-06) + the local-encrypt switch behind the I-UNDERSTAND gate.
        const pwInput = el.querySelector('#backup-pw');
        const pwMsg = el.querySelector('#backup-pw-msg');
        el.querySelector('#backup-pw-save')?.addEventListener('click', async () => {
            const pw = pwInput.value;
            if (!pw) { pwMsg.textContent = 'Enter a password first'; return; }
            try {
                const r = await fetch('/api/backup/password', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
                    body: JSON.stringify({ password: pw })
                });
                if (!r.ok) throw await responseError(r);
                pwInput.value = '';
                pwMsg.textContent = '\u2713 saved \u2014 write it down!';
                await this.loadHealth(el);
            } catch (e) { pwMsg.textContent = '\u2717 ' + e.message; }
        });
        const encBox = el.querySelector('#backup-encrypt');
        if (encBox) {
            encBox.checked = !!ctx.getValue('BACKUPS_ENCRYPT_LOCAL');
            encBox.addEventListener('change', async () => {
                const enabling = encBox.checked;
                if (enabling) {
                    const ok = await showDangerConfirm({
                        title: 'Encrypt local backups',
                        warnings: [
                            'Every new local backup is sealed with your backup password; the plain .tar.gz is not kept',
                            'Lose the password and those backups cannot be opened by anyone, ever',
                            'If no password is set, NO backup is made until you set one (never a plain one instead)',
                            'Backups already in the folder stay as they are',
                        ],
                        detail: 'Backups that leave this machine are always encrypted, whatever you choose here.',
                        buttonLabel: 'Encrypt local backups',
                    });
                    if (!ok) { encBox.checked = false; return; }
                }
                try {
                    const r = await fetch('/api/settings/batch', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
                        body: JSON.stringify({ settings: { BACKUPS_ENCRYPT_LOCAL: enabling } })
                    });
                    if (!r.ok) throw await responseError(r);
                    ctx.commit('BACKUPS_ENCRYPT_LOCAL', enabling);
                    ui.showToast(enabling ? 'Local backups will be encrypted' : 'Local backups stay plain', 'success');
                    await this.loadHealth(el);
                } catch (e) {
                    encBox.checked = !enabling;
                    ui.showToast(`Could not save: ${e.message}`, 'error');
                }
            });
        }

        // Exclude patterns — prefill from saved, AUTO-SAVE on blur + debounced
        // typing (no Save Changes needed; backups read it live).
        const exTa = el.querySelector('#backup-excludes');
        if (exTa) {
            const cur = ctx.getValue('BACKUPS_EXCLUDE_PATTERNS');
            const arr = Array.isArray(cur) ? cur : (typeof cur === 'string' ? cur.split('\n') : []);
            exTa.value = arr.join('\n');

            let saveT = null, lastSaved = exTa.value;
            const saveExcludes = async () => {
                if (exTa.value === lastSaved) return;
                lastSaved = exTa.value;
                const lines = exTa.value.split('\n').map(s => s.trim()).filter(Boolean);
                try {
                    const r = await fetch('/api/settings/batch', {
                        method: 'PUT',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''
                        },
                        body: JSON.stringify({ settings: { BACKUPS_EXCLUDE_PATTERNS: lines } })
                    });
                    if (!r.ok) throw await responseError(r);   // never commit an unconfirmed write
                    ctx.commit('BACKUPS_EXCLUDE_PATTERNS', lines);
                } catch (_) { lastSaved = null; }  // allow retry on failure
            };
            exTa.addEventListener('input', () => { clearTimeout(saveT); saveT = setTimeout(saveExcludes, 1200); });
            exTa.addEventListener('blur', () => { clearTimeout(saveT); saveExcludes(); });
        }

        // What is left out RIGHT NOW, read from the files on disk by the rule that leaves
        // them out (the fixed note above could not know a plugin's folder had grown to 3 GB).
        const WHY = {
            always: 'never in a backup',
            cache: 'downloaded again when needed',
            pattern: 'your own line above',
        };
        const renderSkipped = (r) => {
            const box = el.querySelector('#backup-skipped');
            if (!box) return;
            const rows = (r.skipped || []).filter(s => s.bytes > 0);
            if (!rows.length) { box.innerHTML = ''; return; }
            const line = s => {
                const why = s.kind === 'plugin'
                    ? `made by the plugin <strong>${esc(s.plugin || '')}</strong>: its own &ldquo;include in backups&rdquo; setting brings it back (Settings &gt; Plugins)`
                    : (WHY[s.kind] || '');
                return `<div style="display:flex;justify-content:space-between;gap:12px;font-size:var(--font-xs);padding:4px 0;border-bottom:1px solid var(--border)">`
                    + `<span style="overflow:hidden;text-overflow:ellipsis"><span style="font-family:var(--font-mono,monospace)">${esc(s.name)}</span>`
                    + ` <span style="color:var(--text-muted)">&middot; ${why}</span></span>`
                    + `<span style="white-space:nowrap">${fmtSize(s.bytes)} &middot; ${s.files} file${s.files === 1 ? '' : 's'}</span></div>`;
            };
            box.innerHTML = `<div style="font-size:var(--font-sm);font-weight:600;margin-bottom:4px">Left out of a backup right now`
                + ` <span style="font-weight:400;color:var(--text-muted)">(${fmtSize(r.excluded_bytes)} in all; no backup holds these. A restore on this computer leaves them where they are)</span></div>`
                + rows.map(line).join('');
        };

        const checkSize = async (quiet) => {
            const btn = el.querySelector('#backup-checksize');
            const result = el.querySelector('#backup-size-result');
            const breakdown = el.querySelector('#backup-size-breakdown');
            const patterns = (exTa?.value || '').split('\n').map(s => s.trim()).filter(Boolean);
            btn.disabled = true; result.textContent = 'Calculating…';
            try {
                const res = await fetch('/api/backup/estimate', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ patterns })
                });
                const r = await res.json();
                renderSkipped(r);
                result.innerHTML = `Backup size: <strong>${fmtSize(r.total_bytes)}</strong>`
                    + (r.excluded_bytes ? ` <span style="color:var(--text-muted)">(left out: ${fmtSize(r.excluded_bytes)}, listed below)</span>` : '')
                    + (r.over_warn ? ` <span style="color:var(--danger,#e06c6c)">⚠ over ${r.warn_mb} MB: see what is large below and leave some of it out</span>` : '');
                if (quiet) { breakdown.innerHTML = ''; return; }
                const THRESH = 200 * 1024;  // hide the tiny stuff behind "see all"
                const all = r.breakdown || [];
                const big = all.filter(b => b.bytes >= THRESH);
                const small = all.filter(b => b.bytes < THRESH);
                const row = b => `<div style="display:flex;justify-content:space-between;gap:12px;font-size:var(--font-xs);padding:3px 0;border-bottom:1px solid var(--border)"><span style="font-family:var(--font-mono,monospace);overflow:hidden;text-overflow:ellipsis">${esc(b.name)}</span><span style="white-space:nowrap">${fmtSize(b.bytes)}</span></div>`;
                breakdown.innerHTML = (big.map(row).join('') || '<div style="font-size:var(--font-xs);color:var(--text-muted)">Nothing over 200 KB</div>')
                    + (small.length
                        ? `<div id="bk-small" style="display:none">${small.map(row).join('')}</div>`
                          + `<button id="bk-seeall" style="background:none;border:none;color:var(--trim);cursor:pointer;font-size:var(--font-xs);padding:6px 0">See all (${small.length} smaller)</button>`
                        : '');
                const seeAll = breakdown.querySelector('#bk-seeall');
                if (seeAll) seeAll.addEventListener('click', () => {
                    const sm = breakdown.querySelector('#bk-small');
                    const open = sm.style.display !== 'none';
                    sm.style.display = open ? 'none' : 'block';
                    seeAll.textContent = open ? `See all (${small.length} smaller)` : 'Show less';
                });
            } catch (e) {
                result.textContent = quiet ? '' : 'Estimate failed';
            } finally { btn.disabled = false; }
        };
        el.querySelector('#backup-checksize')?.addEventListener('click', () => checkSize(false));
        if (el.querySelector('#backup-checksize')) checkSize(true);      // on opening the page: the size and what is left out, no click needed

        // Restore from an uploaded file
        const upBtn = el.querySelector('#backup-restore-upload');
        const upInput = el.querySelector('#backup-restore-file');
        upBtn?.addEventListener('click', () => upInput.click());
        upInput?.addEventListener('change', async () => {
            const f = upInput.files[0];
            if (!f) return;
            let password = '';
            if (f.name.endsWith('.sapphirebak')) {
                password = await passwordPrompt(`"${f.name}" looks encrypted. Enter the backup password:`);
                if (password === null) { upInput.value = ''; return; }
            }
            if (!confirm(`Restore from "${f.name}"?\n\nThis RESTARTS Sapphire and replaces your current user data.\nWhat the backup replaces is kept as \"user.old\". What a backup never holds (models, a plugin's media, your excluded folders, this computer's logins) is not replaced: it stays where it is.`)) {
                upInput.value = ''; return;
            }
            const fd = new FormData();
            fd.append('file', f);
            fd.append('password', password || '');
            try {
                const res = await fetch('/api/backup/restore-upload', { method: 'POST', headers: { 'X-CSRF-Token': csrf() }, body: fd });
                if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || 'Restore failed'); }
                ui.showToast('Restoring… Sapphire is restarting. This page will reconnect shortly.', 'success', 9000);
            } catch (e) { ui.showToast(`Restore failed: ${e.message}`, 'error'); }
            finally { upInput.value = ''; }
        });

        // Download my keys (v3 rung 4-9i): the login password again, an
        // optional passphrase to seal the file. POST, then saved from here
        // (shared/download.js): neither secret rides in an address.
        el.querySelector('#backup-keys-download')?.addEventListener('click', async () => {
            const ask = await keysPrompt();
            if (!ask) return;
            try {
                const res = await fetch('/api/credentials/download', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
                    body: JSON.stringify(ask)
                });
                if (!res.ok) throw await responseError(res);
                const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '')?.[1] || 'sapphire-keys.json';
                const lost = +res.headers.get('X-Keys-Unreadable') || 0;
                const problems = +res.headers.get('X-Keys-Problems') || 0;
                saveBlob(await res.blob(), name);
                if (lost || problems) {
                    const why = [lost ? `${lost} value(s) could not be read on this computer` : '',
                                 problems ? `${problems} problem(s) are listed` : ''].filter(Boolean).join(', and ');
                    ui.showToast(`Downloaded ${name}, but it is NOT complete: ${why}. The top of the file says which.`, 'warning', 0);
                } else {
                    ui.showToast(`Downloaded ${name}. Keep it offline.`, 'success', 8000);
                }
            } catch (e) { ui.showToast(`Keys not downloaded. ${e.message}`, 'error'); }
        });

        el.querySelector('#backup-now')?.addEventListener('click', async () => {
            const btn = el.querySelector('#backup-now');
            btn.disabled = true;
            btn.textContent = 'Creating...';
            try {
                const res = await fetch('/api/backup/create', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ type: 'manual' })
                });
                if (res.ok) {
                    const data = await res.json();
                    ui.showToast(`Backup created: ${data.filename}`, 'success');
                    await this.loadBackups(el);
                } else {
                    ui.showToast(`Backup not made. ${await errorText(res)}`, 'error');
                }
            } catch (e) { ui.showToast(`Backup not made. ${e.message}`, 'error'); }
            finally { btn.disabled = false; btn.textContent = 'Backup Now'; }
        });

        // Send to devices (2026-10-06): the nightly ship, on demand. Answers
        // at once; the health door says when it lands, so poll until it does.
        el.querySelector('#backup-send')?.addEventListener('click', async () => {
            const btn = el.querySelector('#backup-send');
            btn.disabled = true;
            const since = Date.now() / 1000;
            let res, data = {};
            try {
                res = await fetch('/api/backup/send', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
                    body: JSON.stringify({})
                });
                try { data = await res.json(); } catch {}
            } catch { ui.showToast('Send failed', 'error'); btn.disabled = false; return; }
            if (!res.ok) { ui.showToast(data.detail || 'Send failed', 'error'); btn.disabled = false; return; }
            ui.showToast(`Sending ${data.filename} to ${(data.targets || []).join(', ')}…`, 'info', 6000);
            const started = Date.now();
            clearInterval(sendPoll);
            sendPoll = setInterval(async () => {
                const h = await this.loadHealth(el);
                const d = h?.devices;
                if (!d || d.shipping) {
                    if (Date.now() - started > 35 * 60 * 1000) clearInterval(sendPoll);
                    return;
                }
                clearInterval(sendPoll);
                const ls = d.last_ship;
                if (!ls || ls.ts < since) return;
                if (ls.error) { ui.showToast(`Not sent: ${ls.error}`, 'error', 12000); return; }
                for (const r of ls.results || [])
                    ui.showToast(`${r.target}: ${r.msg}`, r.ok ? 'success' : 'error', r.ok ? 6000 : 12000);
            }, 5000);
        });
    },

    async loadBackups(el) {
        try {
            const res = await fetch('/api/backup/list');
            if (res.ok) {
                const data = await res.json();
                backups = data.backups || {};
            }
        } catch {}
        this.renderBackups(el);
        this.loadHealth(el);
    },

    async loadHealth(el) {
        // Backup trust strip (negspace N11, 2026-08-31): sentinel halt,
        // scheduler liveness and failed runs were all invisible before this.
        const box = el.querySelector('#backup-health');
        if (!box) return;
        let h = null;
        try { h = await (await fetch('/api/backup/health')).json(); } catch {}
        if (!h) { box.innerHTML = ''; return null; }
        this.renderDevices(el, h.devices);
        const bad = [];
        if (h.halted) bad.push(`<strong>Backups HALTED</strong> — corruption sentinel(s): <code>${(h.sentinels || []).map(esc).join(', ')}</code>. Fix the affected DB, then delete the flag file(s) in <code>user/health/</code> to resume.`);
        if (h.enabled && h.scheduler_alive === false) bad.push('<strong>Backup scheduler thread is not running</strong> — scheduled backups will not fire until restart.');
        if (h.last_scheduled_result && /FAILED/.test(h.last_scheduled_result)) bad.push(`Last scheduled run: <code>${esc(h.last_scheduled_result)}</code>`);
        if (h.enabled && h.newest && h.newest.age_hours != null && h.newest.age_hours > 48) bad.push(`Newest backup is <strong>${Math.round(h.newest.age_hours / 24)} day(s) old</strong>.`);
        if (!h.newest && h.enabled) bad.push('<strong>No backups exist yet.</strong>');
        if (h.backup_dir_error) bad.push(`<strong>Backup folder:</strong> ${esc(h.backup_dir_error)}`);
        if (h.keys_in_backups) {
            // An install that keeps its config folder inside the data folder:
            // the note above ("not included") would not be true here.
            bad.push('<strong>On this install your keys and passwords ARE inside every backup</strong>, together with what unscrambles them: the config folder is kept inside the data folder here. Treat a backup file like the keys themselves.');
            const note = el.querySelector('#backup-keys-note');
            if (note) note.textContent = 'Nothing: on this install the config folder (keys, passwords, tokens) is inside the data folder, so it is in every backup.';
        }
        if (h.encrypt && h.password_status !== 'ok') bad.push(`<strong>Encryption is on but the backup password is ${h.password_status === 'missing' ? 'not set' : 'unreadable'}</strong> \u2014 no backups are being made. ${h.password_status === 'missing' ? 'Set one' : 'Re-enter it'} in the Encryption box below.`);
        const pwState = el.querySelector('#backup-pw-state');
        const pwInput = el.querySelector('#backup-pw');
        const pwOk = h.password_status === 'ok';
        if (pwInput) pwInput.placeholder = pwOk ? '\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022  type a new one to change it' : 'Set the backup password\u2026';
        if (pwState) {
            pwState.textContent = pwOk ? '\u2713 Password set' : (h.password_status === 'missing' ? '\u2717 No password' : '\u26A0 Password unreadable');
            pwState.style.background = pwOk ? 'rgba(108,204,108,0.15)' : 'rgba(224,108,108,0.15)';
            pwState.style.color = pwOk ? 'var(--success,#6ecc6e)' : 'var(--danger,#e06c6c)';
            pwState.title = pwOk ? 'Stored scrambled in ~/.config/sapphire, never inside a backup'
                : (h.password_status === 'missing' ? 'Devices and the offsite vault receive nothing until one is set' : 'The saved password cannot be read on this machine. Re-enter it.');
        }
        const folder = h.backup_dir ? ` \u00b7 folder: <code>${esc(h.backup_dir)}</code>` : '';
        if (!bad.length) {
            const age = h.newest && h.newest.age_hours != null ? `${h.newest.age_hours}h ago` : 'n/a';
            box.innerHTML = `<div style="margin-bottom:12px;padding:8px 12px;border-radius:8px;font-size:var(--font-sm);background:rgba(108,204,108,0.10);border:1px solid rgba(108,204,108,0.4)">&#10003; Backups healthy — newest: ${esc(age)}${h.scheduler_alive ? ' · scheduler running' : ''}${h.encrypt ? ' · encrypted' : ''}${folder}</div>`;
            return h;
        }
        box.innerHTML = `<div style="margin-bottom:12px;padding:10px 12px;border-radius:8px;font-size:var(--font-sm);line-height:1.6;background:rgba(224,108,108,0.12);border:1px solid var(--danger,#e06c6c)">${bad.map(b => `<div>&#9888; ${b}</div>`).join('')}</div>`;
        return h;
    },

    renderDevices(el, d) {
        // Who holds backups, what is in flight, how the last send went.
        const line = el.querySelector('#backup-devices');
        const btn = el.querySelector('#backup-send');
        if (!line || !btn) return;
        const targets = d?.targets || [];
        if (!targets.length) {
            line.textContent = 'No device holds backups yet (a satellite with a card, or a computer with a backup folder, in Settings > Devices).';
            btn.disabled = true;
            return;
        }
        let text = `Devices: ${targets.join(' · ')}`;
        if (d.shipping) text += ` — sending ${d.shipping}…`;
        else if (d.last_ship) {
            const ago = Math.round((Date.now() / 1000 - d.last_ship.ts) / 60);
            const when = ago < 60 ? `${ago} min ago` : `${Math.round(ago / 60)} h ago`;
            const verdict = d.last_ship.error ? `✗ ${d.last_ship.error}`
                : (d.last_ship.results || []).map(r => `${r.ok ? '✓' : '✗'} ${r.target}`).join(' ');
            text += ` — last sent ${when}: ${verdict}`;
        }
        line.textContent = text;
        btn.disabled = !!d.shipping;
    },

    async loadRestoreResult(el) {
        const box = el.querySelector('#backup-restore-banner');
        if (!box) return;
        let r = null;
        try { r = await (await fetch('/api/backup/restore-result')).json(); } catch {}
        if (!r || r.ok === undefined) { box.innerHTML = ''; return; }
        const ok = r.ok === true;
        const src = (r.source || '').replace(/^backup:|^upload:/, '');
        box.innerHTML = `
            <div style="display:flex;align-items:flex-start;gap:10px;margin-bottom:14px;padding:10px 12px;border-radius:8px;line-height:1.5;
                background:${ok ? 'rgba(108,204,108,0.12)' : 'rgba(224,108,108,0.12)'};
                border:1px solid ${ok ? 'rgba(108,204,108,0.5)' : 'var(--danger,#e06c6c)'}">
                <div style="flex:1;font-size:var(--font-sm)">
                    ${ok
                        ? `&#10003; <strong>Restore complete.</strong> Your data was restored${src ? ` from <code>${esc(src)}</code>` : ''}. What it replaced is kept in <code>user.old</code>.${r.kept ? ` What backups never hold (${r.kept} folder${r.kept === 1 ? '' : 's'} or file${r.kept === 1 ? '' : 's'}: models, a plugin&rsquo;s media, your excluded folders) stayed where it was.` : ''}${r.left ? ` ${r.left} file${r.left === 1 ? '' : 's'} that this backup also holds ${r.left === 1 ? 'was' : 'were'} restored from it; the newer cop${r.left === 1 ? 'y is' : 'ies are'} in <code>user.old</code>.` : ''}${r.not_kept_count ? ` <strong style="color:var(--warning,#d9a441)">${r.not_kept_count} could not be put back and ${r.not_kept_count === 1 ? 'is' : 'are'} still in <code>user.old</code>: ${(r.not_kept || []).map(esc).join(', ')}. Move ${r.not_kept_count === 1 ? 'it' : 'them'} into <code>user/</code> by hand before you delete <code>user.old</code>.</strong>` : ''}`
                        : `&#10007; <strong>Restore failed</strong> &mdash; your data was left untouched (rolled back).${r.error ? ` <span style="color:var(--text-secondary)">${esc(r.error)}</span>` : ''}`}
                </div>
                <button class="btn-icon" id="restore-banner-x" title="Dismiss" style="flex:none">&#10005;</button>
            </div>`;
        box.querySelector('#restore-banner-x')?.addEventListener('click', async () => {
            box.innerHTML = '';
            try { await fetch('/api/backup/restore-result', { method: 'DELETE', headers: { 'X-CSRF-Token': csrf() } }); } catch {}
        });
    },

    renderBackups(el) {
        const lists = el.querySelector('#backup-lists');
        const stats = el.querySelector('#backup-stats');
        if (!lists) return;

        let totalSize = 0, totalCount = 0;
        for (const type of ['daily', 'weekly', 'monthly', 'manual', 'update']) {
            for (const b of (backups[type] || [])) {
                totalSize += b.size || 0;
                totalCount++;
            }
        }

        if (stats) stats.textContent = `${totalCount} backups \u00B7 ${fmtSize(totalSize)}`;

        lists.innerHTML = ['daily', 'weekly', 'monthly', 'manual', 'update'].map(type => {
            const items = backups[type] || [];
            const isOpen = expanded[type];
            return `
                <div class="backup-type-section">
                    <div class="backup-type-header" data-type="${type}">
                        <span class="accordion-arrow" style="transform:${isOpen ? 'rotate(90deg)' : 'none'}">\u25B6</span>
                        <span class="backup-type-title">${type[0].toUpperCase() + type.slice(1)}</span>
                        <span class="backup-type-count">${items.length}</span>
                    </div>
                    <div class="backup-type-body" style="display:${isOpen ? 'block' : 'none'}">
                        ${items.length ? items.map(b => `
                            <div class="backup-item" data-filename="${esc(b.filename)}">
                                <span class="backup-item-date">${b.encrypted ? '🔒 ' : ''}${b.date} ${b.time}</span>
                                <span class="backup-item-size">${fmtSize(b.size)}</span>
                                <div class="backup-item-actions">
                                    <button class="btn-icon backup-restore" data-filename="${esc(b.filename)}" data-enc="${b.encrypted ? '1' : ''}" title="Restore this backup (restarts Sapphire)">\u21BB</button>
                                    <a class="btn-icon backup-dl" href="/api/backup/download/${encodeURIComponent(b.filename)}" download title="Download">\u2B07</a>
                                    <button class="btn-icon danger backup-del" data-filename="${esc(b.filename)}" title="Delete">\u2715</button>
                                </div>
                            </div>
                        `).join('') : '<div class="backup-empty">No backups</div>'}
                    </div>
                </div>
            `;
        }).join('');

        // Accordion toggles
        lists.querySelectorAll('.backup-type-header').forEach(header => {
            header.addEventListener('click', () => {
                const type = header.dataset.type;
                expanded[type] = !expanded[type];
                const body = header.nextElementSibling;
                const arrow = header.querySelector('.accordion-arrow');
                body.style.display = expanded[type] ? 'block' : 'none';
                arrow.style.transform = expanded[type] ? 'rotate(90deg)' : 'none';
            });
        });

        // Delete buttons
        lists.querySelectorAll('.backup-del').forEach(btn => {
            btn.addEventListener('click', async () => {
                const filename = btn.dataset.filename;
                if (!confirm(`Delete ${filename}?`)) return;
                try {
                    const res = await fetch(`/api/backup/delete/${encodeURIComponent(filename)}`,
                        { method: 'DELETE', headers: { 'X-CSRF-Token': csrf() } });
                    if (res.ok) {
                        ui.showToast('Deleted', 'success');
                        await this.loadBackups(el);
                    } else {
                        ui.showToast(`Couldn't delete ${filename}. Another program may have it open.`, 'error');
                    }
                } catch { ui.showToast('Delete failed', 'error'); }
            });
        });

        // Restore buttons — destructive: restarts Sapphire and swaps user/.
        lists.querySelectorAll('.backup-restore').forEach(btn => {
            btn.addEventListener('click', async () => {
                const filename = btn.dataset.filename;
                let password = '';
                if (btn.dataset.enc === '1') {
                    password = await passwordPrompt(`"${filename}" is encrypted. Enter the backup password:`);
                    if (password === null) return;
                }
                if (!confirm(`Restore "${filename}"?\n\nThis RESTARTS Sapphire and replaces your current user data.\nWhat the backup replaces is kept as \"user.old\". What a backup never holds (models, a plugin's media, your excluded folders, this computer's logins) is not replaced: it stays where it is.`)) return;
                try {
                    const res = await fetch('/api/backup/restore', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
                        body: JSON.stringify({ filename, password })
                    });
                    if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || 'Restore failed'); }
                    ui.showToast('Restoring… Sapphire is restarting. This page will reconnect shortly.', 'success', 9000);
                } catch (e) { ui.showToast(`Restore failed: ${e.message}`, 'error'); }
            });
        });
    }
};

function fmtSize(bytes) {
    if (!bytes) return '0 B';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    return (bytes / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
}

function esc(s) {
    if (!s) return '';
    return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function csrf() {
    return document.querySelector('meta[name="csrf-token"]')?.content || '';
}

// Masked password prompt (window.prompt shows plaintext). Resolves the value, or
// null if cancelled.
function passwordPrompt(message) {
    return new Promise((resolve) => {
        const overlay = document.createElement('div');
        overlay.className = 'modal-overlay active';
        overlay.innerHTML = `
            <div class="modal-base" style="max-width:420px;width:92vw;padding:18px">
                <div style="font-size:var(--font-sm);margin-bottom:10px;line-height:1.5">${esc(message)}</div>
                <input type="password" id="pwp-input" autocomplete="off"
                    style="width:100%;padding:8px 10px;background:var(--bg-tertiary);border:1px solid var(--border);border-radius:6px;color:var(--text-bright);box-sizing:border-box;margin-bottom:12px">
                <div class="modal-actions" style="display:flex;gap:8px;justify-content:flex-end">
                    <button class="btn-sm" id="pwp-cancel">Cancel</button>
                    <button class="btn-sm" id="pwp-ok">OK</button>
                </div>
            </div>`;
        document.body.appendChild(overlay);
        const input = overlay.querySelector('#pwp-input');
        input.focus();
        const done = (val) => { document.removeEventListener('keydown', onKey); overlay.remove(); resolve(val); };
        const onKey = (e) => {
            if (e.key === 'Escape') done(null);
            else if (e.key === 'Enter' && e.target?.tagName !== 'BUTTON') done(input.value);   // Enter on Cancel cancels
        };
        document.addEventListener('keydown', onKey);
        overlay.addEventListener('click', (e) => { if (e.target === overlay) done(null); });
        overlay.querySelector('#pwp-cancel').addEventListener('click', () => done(null));
        overlay.querySelector('#pwp-ok').addEventListener('click', () => done(input.value));
    });
}

const KEYS_MIN_PASSPHRASE = 10;      // core/keys_export.py MIN_PASSPHRASE: the server refuses a shorter one

// The two questions before a keys download. Resolves {password, passphrase}
// ('' = not sealed), or null if cancelled.
function keysPrompt() {
    return new Promise((resolve) => {
        const box = 'width:100%;padding:8px 10px;background:var(--bg-tertiary);border:1px solid var(--border);border-radius:6px;color:var(--text-bright);box-sizing:border-box;margin:4px 0 12px';
        const overlay = document.createElement('div');
        overlay.className = 'modal-overlay active';
        overlay.innerHTML = `
            <div class="modal-base" style="max-width:460px;width:92vw;padding:18px;font-size:var(--font-sm);line-height:1.5">
                <div style="font-weight:600;margin-bottom:10px">Download my keys</div>
                <label for="kp-login">Your login password</label>
                <input type="password" id="kp-login" autocomplete="current-password" style="${box}">
                <label for="kp-pass">Seal the file with a passphrase <span style="color:var(--text-muted)">(optional, ${KEYS_MIN_PASSPHRASE} characters or more)</span></label>
                <input type="password" id="kp-pass" autocomplete="off" style="${box}">
                <label for="kp-again">The passphrase again</label>
                <input type="password" id="kp-again" autocomplete="off" style="${box}">
                <div style="font-size:var(--font-xs);color:var(--text-muted);margin-bottom:10px">
                    With no passphrase the file is plain text: anyone who opens it reads every key.
                    Sealed, it opens with that passphrase and <code>decrypt_backup.py</code> (beside your backups
                    and in Sapphire's <code>tools</code> folder). Make it long: whoever holds the file can try
                    passphrases for as long as they like. Write it down: nothing else opens the file.
                </div>
                <div id="kp-msg" style="font-size:var(--font-xs);color:var(--error, #e66);min-height:1.2em;margin-bottom:8px"></div>
                <div class="modal-actions" style="display:flex;gap:8px;justify-content:flex-end">
                    <button class="btn-sm" id="kp-cancel">Cancel</button>
                    <button class="btn-sm" id="kp-ok">Download</button>
                </div>
            </div>`;
        document.body.appendChild(overlay);
        const q = (id) => overlay.querySelector(id);
        q('#kp-login').focus();
        const done = (val) => { document.removeEventListener('keydown', onKey); overlay.remove(); resolve(val); };
        const submit = () => {
            const password = q('#kp-login').value, passphrase = q('#kp-pass').value;
            if (!password) { q('#kp-msg').textContent = 'Enter your login password.'; return; }
            if (passphrase !== q('#kp-again').value) { q('#kp-msg').textContent = 'The two passphrases are not the same.'; return; }
            if (passphrase && passphrase.length < KEYS_MIN_PASSPHRASE) { q('#kp-msg').textContent = `A passphrase needs ${KEYS_MIN_PASSPHRASE} characters or more.`; return; }
            done({ password, passphrase });
        };
        // Enter on a button is that button's own click (Enter on Cancel
        // must cancel). No close on a click outside: three typed fields.
        const onKey = (e) => {
            if (e.key === 'Escape') done(null);
            else if (e.key === 'Enter' && e.target?.tagName !== 'BUTTON') { e.preventDefault(); submit(); }
        };
        document.addEventListener('keydown', onKey);
        q('#kp-cancel').addEventListener('click', () => done(null));
        q('#kp-ok').addEventListener('click', submit);
    });
}
