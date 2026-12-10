// /static/shared/modal.js - Generic modal dialog system
// Requires shared.css loaded for base modal styles

/**
 * Escape HTML special characters
 */
/**
 * Wire up safe click-outside + ESC key closing for any modal overlay.
 * Tracks mousedown origin so dragging text outside doesn't dismiss.
 * @param {HTMLElement} overlay - The overlay element (click target === this to close)
 * @param {Function} closeFn - Called to close the modal
 * @returns {Function} cleanup - Call to remove the ESC listener (auto-removed on first ESC)
 */
// The dialogs that are open, oldest first. Each used to bind its own Escape
// listener on the document, so ONE Escape closed every stacked dialog at once
// (a confirm over an editor took the editor's unsaved work with it). One
// listener now, and Escape closes the dialog on top only.
const _openDialogs = [];
let _escBound = false;

function _showing(overlay) {
    if (!overlay) return false;
    if (overlay.isConnected === false) return false;
    return !(overlay.style && overlay.style.display === 'none');
}

function _onEscape(e) {
    if (e.key !== 'Escape') return;
    while (_openDialogs.length) {
        const top = _openDialogs.pop();
        if (!_showing(top.overlay)) continue;       // closed some other way without telling us: not the one on top
        top.closeFn();
        return;
    }
}

export function setupModalClose(overlay, closeFn) {
    let mouseDownTarget = null;
    overlay.addEventListener('mousedown', e => { mouseDownTarget = e.target; });
    overlay.addEventListener('click', e => {
        if (e.target === overlay && mouseDownTarget === overlay) closeFn();
        mouseDownTarget = null;
    });
    const entry = { overlay, closeFn };
    _openDialogs.push(entry);
    if (!_escBound) {
        _escBound = true;
        document.addEventListener('keydown', _onEscape);
    }
    return () => {
        const i = _openDialogs.indexOf(entry);
        if (i >= 0) _openDialogs.splice(i, 1);
    };
}

export function escapeHtml(text) {
  // The div/textContent trick escapes & < > but NOT quotes — and this output
  // is interpolated into value="..." attributes. A title containing
  // `" autofocus onfocus="..."` was a no-interaction XSS via the edit modal's
  // auto-focus, and any quote-bearing title silently truncated on save
  // (scout find, 2026-07-19). Quotes escape explicitly.
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/**
 * Show a modal dialog
 * @param {string} title - Modal title
 * @param {Array} fields - Array of field configs
 * @param {Function|null} onSave - Callback with form data, null for close-only mode
 * @param {Object} options - Optional settings: { wide: bool, sticky: bool }
 *   sticky: only the buttons close it (the X, Close, Cancel, Save). A click
 *   beside it or Esc does nothing: for a modal that must not be lost by a slip.
 * @returns {Object} - { close: Function, element: HTMLElement }
 * 
 * Field types:
 * - { id, label, type: 'text'|'number', value?, readonly? }
 * - { id, label, type: 'textarea', value?, rows? }
 * - { id, label, type: 'select', options: [], labels?: [], value? }
 * - { id, label, type: 'checkboxes', options: {key: label}, selected: [] }
 * - { type: 'html', value: 'raw html' }
 */
export function showModal(title, fields, onSave = null, options = {}) {
  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay';
  if (options.wide) overlay.classList.add('modal-wide');
  if (options.large) overlay.classList.add('modal-large');
  
  const checkboxGroupClass = options.wide ? 'checkbox-group checkbox-group-tall' : 'checkbox-group';
  const defaultTextareaRows = options.large ? 12 : 6;
  
  let fieldsHTML = fields.map(field => {
    if (field.type === 'html') {
      return `<div class="modal-field">${field.value}</div>`;
    }
    
    if (field.type === 'textarea') {
      return `
        <div class="modal-field">
          <label for="${field.id}">${field.label}</label>
          <textarea 
            id="${field.id}" 
            rows="${field.rows || defaultTextareaRows}"
            ${field.readonly ? 'readonly' : ''}
            ${field.placeholder ? `placeholder="${escapeHtml(field.placeholder)}"` : ''}
          >${escapeHtml(field.value || '')}</textarea>
        </div>
      `;
    }
    
    if (field.type === 'select') {
      const labels = field.labels || field.options;
      const options = field.options.map((opt, i) => {
        const selected = opt === field.value ? 'selected' : '';
        return `<option value="${escapeHtml(opt)}" ${selected}>${escapeHtml(labels[i] || opt)}</option>`;
      }).join('');
      return `
        <div class="modal-field">
          <label for="${field.id}">${field.label}</label>
          <select id="${field.id}">${options}</select>
        </div>
      `;
    }
    
    if (field.type === 'checkboxes') {
      const checkboxes = Object.entries(field.options).map(([key, label]) => {
        const checked = field.selected?.includes(key) ? 'checked' : '';
        return `
          <label class="checkbox-wrap">
            <input type="checkbox" name="${field.id}" value="${escapeHtml(key)}" ${checked}>
            <span>${label}</span>
          </label>
        `;
      }).join('');
      return `
        <div class="modal-field">
          <label>${field.label}</label>
          <div class="${checkboxGroupClass}">${checkboxes}</div>
        </div>
      `;
    }
    
    // Default: text/number input
    return `
      <div class="modal-field">
        <label for="${field.id}">${field.label}</label>
        <input 
          type="${field.type || 'text'}" 
          id="${field.id}" 
          value="${escapeHtml(field.value || '')}"
          ${field.readonly ? 'readonly' : ''}
        >
      </div>
    `;
  }).join('');
  
  // Button layout
  let buttonsHTML;
  if (onSave === null) {
    buttonsHTML = `<button class="btn btn-secondary modal-close">Close</button>`;
  } else {
    buttonsHTML = `
      <button class="btn btn-secondary modal-cancel">Cancel</button>
      <button class="btn btn-primary modal-save">${escapeHtml(options.saveLabel || 'Save')}</button>
    `;
  }
  
  overlay.innerHTML = `
    <div class="modal-base">
      <div class="modal-header">
        <h3>${escapeHtml(title)}</h3>
        <button class="close-btn modal-x">&times;</button>
      </div>
      <div class="modal-body">${fieldsHTML}</div>
      <div class="modal-footer">${buttonsHTML}</div>
    </div>
  `;
  
  document.body.appendChild(overlay);
  
  // Animate in
  requestAnimationFrame(() => overlay.classList.add('active'));
  
  // While an async onSave runs, Cancel / ✕ / Esc / backdrop must not close:
  // the work continues server-side either way, and a vanished modal only
  // hid it (then a re-click ran a second batch) — E3#3, 2026-09-08.
  let busy = false;
  let closed = false;
  const close = () => {
    if (busy) return;
    if (closed) return;
    closed = true;
    overlay.classList.remove('active');
    setTimeout(() => overlay.remove(), 300);
    // options.onClose: the dialog went away, by Save or by Cancel / ✕ / Esc /
    // the backdrop. A caller waiting on an answer learns of every way out.
    if (typeof options.onClose === 'function') options.onClose();
  };
  
  // Event handlers
  overlay.querySelector('.modal-x')?.addEventListener('click', close);
  overlay.querySelector('.modal-close')?.addEventListener('click', close);
  overlay.querySelector('.modal-cancel')?.addEventListener('click', close);
  if (!options.sticky) setupModalClose(overlay, close);
  
  // Save handler. An onSave that returns a promise keeps the modal OPEN
  // (save button disabled, "Working…") until it settles — a bulk vault
  // move used to vanish the modal instantly and run five minutes blind
  // (2026-09-08). Sync handlers close immediately as before.
  overlay.querySelector('.modal-save')?.addEventListener('click', (ev) => {
    const saveBtn = ev.currentTarget;
    if (saveBtn.disabled) return;
    const data = {};
    fields.forEach(field => {
      if (field.type === 'html') return;
      
      if (field.type === 'checkboxes') {
        const checked = overlay.querySelectorAll(`input[name="${field.id}"]:checked`);
        data[field.id] = Array.from(checked).map(cb => cb.value);
      } else {
        const el = overlay.querySelector(`#${field.id}`);
        if (el) data[field.id] = el.value;
      }
    });
    const r = onSave(data);
    if (r && typeof r.then === 'function') {
      const label = saveBtn.textContent;
      busy = true;
      saveBtn.disabled = true;
      saveBtn.textContent = 'Working…';
      r.finally(() => { busy = false; saveBtn.disabled = false; saveBtn.textContent = label; close(); });
      return;
    }
    close();
  });
  
  // Focus first input
  const firstInput = overlay.querySelector('input:not([readonly]), textarea:not([readonly]), select');
  if (firstInput) setTimeout(() => firstInput.focus(), 50);
  
  return { close, element: overlay };
}

/**
 * Simple confirm dialog
 * @param {Object} options - { title?, saveLabel? } — e.g. saveLabel: 'Delete'
 */
export function showConfirm(message, onConfirm, options = {}) {
  return showModal(options.title || 'Confirm', [
    { type: 'html', value: `<p style="margin:0;color:var(--text-secondary);">${escapeHtml(message)}</p>` }
  ], () => onConfirm(), { saveLabel: options.saveLabel || 'Confirm' });
}

/**
 * Simple prompt dialog
 */
export function showPrompt(title, label, defaultValue = '') {
  // Resolves with the text on Save, with null on any other way out. It used
  // to resolve on Save only: Cancel left the caller waiting for good, and
  // Enter in the field did nothing.
  return new Promise(resolve => {
    let answer = null;
    const modal = showModal(title, [
      { id: 'value', label, type: 'text', value: defaultValue }
    ], data => { answer = data.value; }, { onClose: () => resolve(answer) });
    modal.element.querySelector('#value')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); modal.element.querySelector('.modal-save')?.click(); }
    });
  });
}

/**
 * Show help modal with formatted content
 * @param {string} title - Modal title
 * @param {string} content - Help text (supports lines ending with : as headers, • or - as bullets)
 */
export function showHelpModal(title, content) {
  const htmlContent = content.split('\n').map(line => {
    const t = line.trim();
    if (!t) return '';
    if (t.endsWith(':')) {
      return `<div style="margin:10px 0 4px;color:var(--text-light);font-weight:600">${escapeHtml(t)}</div>`;
    }
    if (t.startsWith('•') || t.startsWith('-')) {
      return `<div style="margin:2px 0 2px 14px;color:var(--text-secondary)">${escapeHtml(t)}</div>`;
    }
    return `<div style="margin:2px 0;color:var(--text-secondary)">${escapeHtml(t)}</div>`;
  }).join('');

  return showModal(title, [{ type: 'html', value: htmlContent }], null);
}