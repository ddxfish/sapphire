// shared/appearance-modal.js - the Appearance modal: accent colour, scene, motion.
// One modal for every surface whose rail shows a chat by name: the Chat view
// (the picker's chat) and a chat room (views/rooms.js). It seeds from the look
// painted now (features/chat-settings.js currentLook), paints each pick live
// behind itself, and saves it on that chat's own settings row.
//   openAppearance({ chat, noun, onChange })
//     chat      () => the chat's name, read at each pick
//     noun      'chat' | 'room': the word in the help lines
//     onChange  (patch) => after a pick is painted, e.g. {background: 'boat'}
import * as api from '../api.js';
import * as ui from '../ui.js';
import { setupModalClose, escapeHtml } from './modal.js';
import { mountScenePicker } from './scene-picker.js';
import { applyTrimColor, applyBackground, currentLook } from '../features/chat-settings.js';
import { getMotions, setChatMotion, chatMotionId } from '../core/motions.js';

const DEFAULT_ACCENT = '#4a9eff';      // what the colour box shows while the accent rides the default

export function openAppearance({ chat, noun = 'chat', onChange = () => {} }) {
    const look = currentLook();
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `
        <div class="modal-base">
            <div class="modal-header"><h3>Appearance</h3><button class="close-btn modal-x" type="button">&times;</button></div>
            <div class="modal-body">
                <div class="appearance-accent-row">
                    <input type="color" id="appearance-trim" value="${escapeHtml(look.trim_color || DEFAULT_ACCENT)}" title="Accent color">
                    <button class="btn btn-secondary btn-sm" id="appearance-trim-reset" type="button">Reset</button>
                    <span class="appearance-accent-help" id="appearance-trim-help"></span>
                </div>
                <div id="scene-picker-mount"></div>
                <div class="scene-motion-sect">
                    <h4>Motion</h4>
                    <div id="scene-motion-row" class="motion-row"></div>
                    <div class="scene-motion-help">A per-${noun} animation. Default follows your pick in Settings &gt; Visual; a ${noun} pick runs even when your system prefers reduced motion.</div>
                </div>
            </div>
            <div class="modal-footer"><button class="btn btn-secondary modal-close" type="button">Done</button></div>
        </div>`;
    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('active'));  // .modal-overlay is display:none until .active
    const close = () => { overlay.classList.remove('active'); setTimeout(() => overlay.remove(), 300); };
    overlay.querySelector('.modal-x')?.addEventListener('click', close);
    overlay.querySelector('.modal-close')?.addEventListener('click', close);
    setupModalClose(overlay, close);

    // Each pick is already painted when it gets here: tell the caller, then
    // save that one key. Optimistic, but never a SILENT persist failure - a
    // vault refusal left the user looking at a pick that reverts on the next load.
    const persist = (patch, what) => {
        onChange(patch);
        const name = chat();
        if (name) api.updateChatSettings(name, patch)
            .catch(() => ui.showToast(`${what} shown but not saved — the ${noun} refused the write`, 'error', 4000));
    };

    // Accent: live-apply on every input tick, save on change (a colour picker
    // drag fires dozens of 'input' events - one PUT per commit).
    const trimInput = overlay.querySelector('#appearance-trim');
    const trimHelp = overlay.querySelector('#appearance-trim-help');
    const setTrim = (color) => {
        applyTrimColor(color);
        trimHelp.textContent = color ? `This ${noun}'s accent` : 'Default accent';
        persist({ trim_color: color }, 'Accent');
    };
    trimHelp.textContent = look.trim_color ? `This ${noun}'s accent` : 'Default accent';
    trimInput.addEventListener('input', () => applyTrimColor(trimInput.value));
    trimInput.addEventListener('change', () => setTrim(trimInput.value));
    overlay.querySelector('#appearance-trim-reset').addEventListener('click', () => {
        trimInput.value = DEFAULT_ACCENT;
        setTrim('');
    });

    mountScenePicker(overlay.querySelector('#scene-picker-mount'), {
        current: look.background,
        onSelect: (name) => {
            applyBackground(name);
            persist({ background: name }, 'Scene');
        },
    });

    // Motion cards. 'Default' clears the pick (falls through to the global
    // Settings > Visual pick / theme default). The registry is already
    // loaded: main.js runs initMotions() at boot.
    const row = overlay.querySelector('#scene-motion-row');
    const paintMotions = () => {
        const pick = chatMotionId();
        row.innerHTML = [{ id: '', name: 'Default' }, ...getMotions()].map(mo =>
            `<div class="motion-card${(mo.id || '') === pick ? ' active' : ''}" data-motion="${escapeHtml(mo.id)}" title="${escapeHtml(mo.description || '')}">${escapeHtml(mo.name)}</div>`
        ).join('');
        row.querySelectorAll('.motion-card').forEach(c => c.addEventListener('click', () => {
            const id = c.dataset.motion || '';
            setChatMotion(id);
            persist({ motion: id }, 'Motion');
            paintMotions();
        }));
    };
    paintMotions();
}
