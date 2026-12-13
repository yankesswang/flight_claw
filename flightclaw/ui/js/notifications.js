/* Toast / modal / inline-error / undo — replaces window.alert, confirm, prompt.
 *
 * The native dialogs were doing four different jobs with one appearance: a
 * failed fetch, a form validation error, a destructive confirmation and a
 * rename form all rendered as the same grey OS box. They also block the whole
 * page, cannot be styled, look broken on mobile, and — the actual bug — an
 * accidental "確定" on a delete was unrecoverable, because there was nothing to
 * undo it with.
 *
 * Split by job:
 *   toast()        transient success / non-blocking failure
 *   inlineError()  a specific field or panel is wrong; stays until fixed
 *   confirmModal() destructive action, needs a deliberate second act
 *   promptModal()  short text input (rename, new board)
 *   undoToast()    an action already happened; here is the way back
 */

const TOAST_MS = { success: 3200, info: 3600, error: 6000 };
const UNDO_MS = 8000;

function toastHost() {
  let host = document.getElementById('toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'toast-host';
    host.setAttribute('role', 'status');
    // polite, not assertive: a price toast should not interrupt a screen
    // reader mid-sentence the way an alert() did.
    host.setAttribute('aria-live', 'polite');
    document.body.appendChild(host);
  }
  return host;
}

const TOAST_ICONS = { success: '✓', error: '✕', info: 'ℹ', warn: '⚠' };

function toast(message, type = 'success', { timeout, action } = {}) {
  const host = toastHost();
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  el.innerHTML = `<span class="toast-icon">${TOAST_ICONS[type] || 'ℹ'}</span>`
    + `<span class="toast-msg"></span>`;
  el.querySelector('.toast-msg').textContent = message;

  if (action) {
    const btn = document.createElement('button');
    btn.className = 'toast-action';
    btn.textContent = action.label;
    btn.onclick = () => { dismiss(); action.onClick(); };
    el.appendChild(btn);
  }
  const close = document.createElement('button');
  close.className = 'toast-close';
  close.setAttribute('aria-label', '關閉');
  close.textContent = '×';
  close.onclick = () => dismiss();
  el.appendChild(close);

  host.appendChild(el);
  requestAnimationFrame(() => el.classList.add('in'));

  let timer = null;
  function dismiss() {
    if (timer) clearTimeout(timer);
    el.classList.remove('in');
    // Matches the CSS transition; removing immediately would skip the exit.
    setTimeout(() => el.remove(), 220);
  }
  const ms = timeout ?? TOAST_MS[type] ?? 3600;
  if (ms > 0) timer = setTimeout(dismiss, ms);
  return { dismiss, el };
}

/* An action that already happened, with a time-boxed way back.
 * `onUndo` is only called if the user acts before the toast expires; `onExpire`
 * runs otherwise, which is where a soft delete gets made permanent. */
function undoToast(message, onUndo, { timeout = UNDO_MS, onExpire } = {}) {
  let undone = false;
  const handle = toast(message, 'info', {
    timeout,
    action: {
      label: '復原',
      onClick: () => { undone = true; onUndo(); },
    },
  });
  setTimeout(() => { if (!undone && onExpire) onExpire(); }, timeout + 250);
  return handle;
}

/* Inline error attached to a container. Unlike a toast it does not disappear —
 * a form that is wrong stays visibly wrong until it is fixed. */
function inlineError(elId, message, type = 'error') {
  const el = typeof elId === 'string' ? document.getElementById(elId) : elId;
  if (!el) return;
  if (!message) { el.innerHTML = ''; return; }
  el.innerHTML = `<div class="notice ${type}"></div>`;
  el.querySelector('.notice').textContent = message;
}

// ---- modal ----

let _modalResolve = null;
let _modalReturnFocus = null;

function modalHost() {
  let host = document.getElementById('modal-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'modal-host';
    host.className = 'modal-backdrop';
    host.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <div class="modal-title" id="modal-title"></div>
        <div class="modal-body"></div>
        <div class="modal-actions">
          <button class="btn btn-ghost" data-modal="cancel"></button>
          <button class="btn" data-modal="confirm"></button>
        </div>
      </div>`;
    document.body.appendChild(host);
    host.addEventListener('click', ev => {
      if (ev.target === host) closeModal(null);
    });
    host.querySelector('[data-modal="cancel"]').onclick = () => closeModal(null);
  }
  return host;
}

function closeModal(value) {
  const host = document.getElementById('modal-host');
  if (host?.getAttribute('aria-busy') === 'true' && value == null) return;
  if (host) host.classList.remove('open');
  document.removeEventListener('keydown', onModalKey);
  const resolve = _modalResolve;
  _modalResolve = null;
  if (resolve) resolve(value);
  if (_modalReturnFocus?.isConnected) _modalReturnFocus.focus({preventScroll:true});
  _modalReturnFocus = null;
}

function onModalKey(ev) {
  if (ev.key === 'Tab') {
    const nodes = [...document.querySelectorAll('#modal-host button, #modal-host input, #modal-host select, #modal-host textarea, #modal-host a[href]')].filter(el => !el.disabled && el.getClientRects().length);
    const first = nodes[0], last = nodes[nodes.length - 1];
    if (nodes.length && (ev.shiftKey && document.activeElement === first || !ev.shiftKey && document.activeElement === last)) {
      ev.preventDefault(); (ev.shiftKey ? last : first).focus();
    }
  }
  if (ev.key === 'Escape') { ev.preventDefault(); closeModal(null); }
  if (ev.key === 'Enter' && !['TEXTAREA','SELECT','BUTTON'].includes(ev.target.tagName)) {
    const btn = document.querySelector('#modal-host [data-modal="confirm"]');
    if (btn) { ev.preventDefault(); btn.click(); }
  }
}

function openModal({ title, bodyHtml, confirmLabel, cancelLabel = '取消', danger = false, onConfirm }) {
  const host = modalHost();
  _modalReturnFocus = document.activeElement;
  host.querySelector('.modal-title').textContent = title;
  host.querySelector('.modal-body').innerHTML = bodyHtml;
  const confirm = host.querySelector('[data-modal="confirm"]');
  const cancel = host.querySelector('[data-modal="cancel"]');
  confirm.textContent = confirmLabel || '';
  confirm.hidden = !confirmLabel;
  cancel.textContent = cancelLabel;
  confirm.className = 'btn ' + (danger ? 'btn-danger' : 'btn-primary');
  confirm.onclick = onConfirm;
  host.classList.add('open');
  document.addEventListener('keydown', onModalKey);
  // Focus the input if there is one, otherwise the safe (cancel) button — so a
  // stray Enter on a delete dialog cannot confirm it.
  const input = host.querySelector('.modal-body input, .modal-body textarea');
  setTimeout(() => (input || cancel).focus(), 30);
  return new Promise(resolve => { _modalResolve = resolve; });
}

/* Destructive confirmation. `detail` should say what is actually lost —
 * "刪除 3 條追蹤與 812 筆價格記錄" beats "確定嗎？". */
function confirmModal(title, detail, { confirmLabel = '刪除', danger = true } = {}) {
  const body = document.createElement('div');
  body.className = 'modal-detail';
  body.textContent = detail || '';
  return openModal({
    title,
    bodyHtml: body.outerHTML,
    confirmLabel,
    danger,
    onConfirm: () => closeModal(true),
  });
}

/* Short text input. Resolves to the trimmed string, or null on cancel/empty. */
function promptModal(title, { value = '', placeholder = '', detail = '', confirmLabel = '儲存' } = {}) {
  const wrap = document.createElement('div');
  if (detail) {
    const p = document.createElement('div');
    p.className = 'modal-detail';
    p.textContent = detail;
    wrap.appendChild(p);
  }
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'modal-input';
  input.value = value;
  input.placeholder = placeholder;
  wrap.appendChild(input);

  return openModal({
    title,
    bodyHtml: wrap.innerHTML,
    confirmLabel,
    danger: false,
    onConfirm: () => {
      const field = document.querySelector('#modal-host .modal-input');
      const next = (field?.value || '').trim();
      closeModal(next || null);
    },
  });
}
