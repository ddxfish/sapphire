// settings-tabs/behavior.js - Behavior: the app-wide rules for what she is told and what she
// reads, on one page (2026-12-11: nobody could find the idle timer under LLM > General).
// The core settings ride the page's Save button. The memory split is Mind Palace's own
// setting (`private_model_filter`, also in Mind > Settings): shown here as a switch that
// saves at once through the plugin's settings route, only while Mind Palace is running.
// Its checkbox carries NO data-key: the host reads every data-key input as a core setting.
import pluginsAPI from '../../shared/plugins-api.js';
import { showToast } from '../../shared/toast.js';
import { escapeHtml } from '../../shared/modal.js';

const PALACE = 'mindpalace';
const SPLIT = 'private_model_filter';

export default {
    id: 'behavior',
    name: 'Behavior',
    icon: '\u{1F9ED}',
    description: 'What she is told and what she reads, in every chat',
    toldKeys: ['IDLE_NOTICE_MINUTES', 'SPICE_DELIVERY'],

    render(ctx) {
        const palace = (ctx.pluginList || []).find(p => p.name === PALACE);
        const split = palace?.enabled && (palace.settings_schema || []).find(f => f.key === SPLIT);
        return `
            <h4 style="margin:0 0 12px">What she is told</h4>
            ${ctx.renderFields(this.toldKeys)}
            ${split ? `
            <h4 style="margin:24px 0 12px">What she reads</h4>
            <div class="settings-grid">
                <div class="setting-row">
                    <div class="setting-label">
                        <div class="setting-label-row"><label for="behavior-split">${escapeHtml(split.label || 'Memory split')}</label></div>
                        <div class="setting-help" id="behavior-split-note">Off: every model reads every memory. On: a memory written under a model you marked private, or one you marked \u{1F3E0} yourself, is not shown to a cloud model, the ones from before today too. Saves at once. Also in Mind › Settings.</div>
                        ${split.help ? `<details class="setting-help"><summary style="cursor:pointer">More</summary>${escapeHtml(split.help)}</details>` : ''}
                    </div>
                    <div class="setting-input">
                        <label class="setting-toggle"><input type="checkbox" id="behavior-split" disabled></label>
                    </div>
                    <div class="setting-actions"></div>
                </div>
            </div>` : ''}
        `;
    },

    async attachListeners(ctx, el) {
        const box = el.querySelector('#behavior-split');
        if (!box) return;
        try {
            box.checked = (await pluginsAPI.getSettings(PALACE))[SPLIT] !== false;   // the palace's own reading: on unless false (it starts off by a written false, palace_tools.settle_split)
            box.disabled = false;
        } catch {
            const note = el.querySelector('#behavior-split-note');
            if (note) note.textContent = "Couldn't read this setting. Reload the page.";
            return;
        }
        box.addEventListener('change', async () => {
            const want = box.checked;
            if (!want && !confirm('Turn this off? Cloud models will then read every memory on this Sapphire, the private-model ones too.')) {
                box.checked = true;
                return;
            }
            box.disabled = true;
            try {
                const saved = (await pluginsAPI.saveSettings(PALACE, { [SPLIT]: want })).settings || {};
                box.checked = saved[SPLIT] !== false;
                showToast(box.checked ? 'Private-model memories are kept from cloud models' : 'Every model reads every memory now', 'success');
            } catch (e) {
                box.checked = !want;
                showToast(`Not saved. ${e.message}`, 'error');
            } finally {
                box.disabled = false;
            }
        });
    }
};
