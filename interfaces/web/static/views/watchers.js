// views/watchers.js - Triggers › Watchers. One tool of a chat, run on a loop
// with no AI; the chat is told the moment the answer changes. Sapphire starts
// her own with her `watcher_start` tool (they end by themselves); the ones made here stand.
import { renderSectionHeader, bindSectionHeader } from '../shared/section-header.js';
import { helpPills } from '../features/video-link.js';
import * as TR from '../shared/trigger-common.js';
import { fetchTasksByType, fetchStatus } from '../shared/continuity-api.js';

let container = null;
let watchers = [];
let status = {};
let pollTimer = null;

export default {
    init(el) { container = el; },
    async show() { await load(); render(); startPoll(); },
    hide() { stopPoll(); }
};

function startPoll() { stopPoll(); pollTimer = setInterval(refresh, 5000); }
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

async function load() {
    try {
        const [w, s] = await Promise.all([fetchTasksByType('watch'), fetchStatus()]);
        watchers = w; status = s;
    } catch (e) { console.warn('Watchers load failed:', e); }
}

async function refresh() { await load(); update(); }

function render() {
    if (!container) return;
    container.innerHTML = `
        ${renderSectionHeader({ tabs: TR.TRIGGER_TABS, active: 'watchers', help: helpPills('Watchers', { doc: 'WATCHERS.md', inline: true }), status: '' })}
        <div class="view-body view-scroll">
            <div class="trigger-single">
                <div class="sched-col-header">
                    <h3>Watchers</h3>
                    <button class="btn-sm" id="wa-import" title="Import watcher">⬇</button>
                    <button class="btn-sm btn-primary" id="wa-new">+ Watcher</button>
                </div>
                <div id="wa-list"></div>
            </div>
        </div>`;
    bindSectionHeader(container);
    container.querySelector('#wa-new')?.addEventListener('click', () => TR.openEditor(null, 'watch', refresh));
    container.querySelector('#wa-import')?.addEventListener('click', () => TR.importTask('watch', watchers, refresh));
    TR.bindActions(container.querySelector('.view-body'), () => watchers, refresh);
    update();
}

function update() {
    const scrollEl = container?.querySelector('.view-scroll');
    const scrollTop = scrollEl?.scrollTop || 0;

    const list = container?.querySelector('#wa-list');
    if (list) list.innerHTML = TR.renderWatcherList(watchers);
    if (scrollEl) scrollEl.scrollTop = scrollTop;

    const enabled = watchers.filter(w => w.enabled).length;
    const statusEl = container?.querySelector('.section-status');
    if (statusEl) statusEl.innerHTML = TR.statusRow({
        enabled, total: watchers.length, running: status.running,
        desc: 'A tool on a loop, no AI — the chat is told when its answer changes.'
    });
}
