/**
 * ModalManager — gemeinsames Öffnen und Schließen der Werkzeugfenster.
 *
 *  - Ein registriertes Fenster kommt beim Sichtbarwerden nach vorn.
 *  - close(id) schließt es über die eingetragene closeFn.
 *  Fenster lassen sich nicht verkleinern (kein „–“, keine Chips über dem Eingabefeld).
 *
 *   import * as Modals from './modalManager.js?v=20261210v10';
 *   Modals.register('gallery-modal', { closeFn: () => { ...Fenster abbauen... } });
 */

import { resetEdgeDock } from './modalSnap.js?v=20261212v1';
import { nextToolWindowZ } from './toolWindowZOrder.js?v=20261210v10';

const _state = new Map(); // id -> { closeFn }

// Monotonic stacking counter so the most-recently-surfaced tool window always
// sits on top. Tool modals otherwise carry fixed CSS z-indexes (base .modal
// = 250, cookbook/theme = 260, …), so opening one could leave
// it BEHIND an already-open tool with a higher static z-index. Start above
// those statics and bump on every bring-to-front.
let _modalTopZ = 300;
function _bringToFront(modal) {
  if (!modal) return;
  const z = nextToolWindowZ({
    exclude: modal,
    current: getComputedStyle(modal).zIndex,
    floor: _modalTopZ,
  });
  _modalTopZ = Math.max(_modalTopZ, z);
  modal.style.setProperty('z-index', String(z), 'important');
}

function _emitModalOpened(id, modal) {
  try {
    window.dispatchEvent(new CustomEvent('odysseus:modal-opened', {
      detail: { id, modal },
    }));
  } catch (_) {}
}

export function register(id, { closeFn } = {}) {
  _state.set(id, { closeFn: closeFn || (() => {}) });
  // Whichever modal becomes visible last sits on top of any already-open
  // modals. The tool open() functions just toggle `.hidden` or `display` —
  // observe both and bump the z-index on the hidden→visible transition.
  const _modalEl = document.getElementById(id);
  if (_modalEl && !_modalEl._mmAutoStackObs) {
    const _isVisible = () => !_modalEl.classList.contains('hidden')
        && getComputedStyle(_modalEl).display !== 'none';
    _modalEl._mmAutoStackLast = _isVisible();
    const obs = new MutationObserver(() => {
      const vis = _isVisible();
      if (vis && !_modalEl._mmAutoStackLast) {
        _bringToFront(_modalEl);
        _emitModalOpened(id, _modalEl);
      }
      _modalEl._mmAutoStackLast = vis;
    });
    obs.observe(_modalEl, { attributes: true, attributeFilter: ['class', 'style'] });
    _modalEl._mmAutoStackObs = obs;
    if (_modalEl._mmAutoStackLast) {
      _bringToFront(_modalEl);
      _emitModalOpened(id, _modalEl);
    }
  }
}

export function unregister(id) {
  _state.delete(id);
}

export function isRegistered(id)  { return _state.has(id); }

/** Full close — calls closeFn (which should tear down DOM + state) and unregisters. */
export function close(id) {
  const s = _state.get(id);
  if (!s) return;
  try { s.closeFn(); } catch (e) { console.error('closeFn:', e); }
  // Some tools animate their close before adding .hidden. Force the modal
  // into a fully-closed state synchronously so a quick re-open hits the real
  // open path.
  const modal = document.getElementById(id);
  if (modal) {
    if (modal.classList.contains('modal-right-docked') || modal.classList.contains('modal-left-docked')) {
      try { resetEdgeDock(modal); } catch (e) { console.warn('resetEdgeDock on close failed', e); }
    }
    modal.classList.add('hidden');
    const content = modal.querySelector('.modal-content');
    if (content) {
      content.classList.remove('modal-closing', 'sheet-ready');
      content.style.transform = '';
      content.style.transition = '';
      content.style.animation = '';
      content.style.opacity = '';
    }
  }
  _state.delete(id);
}

export default { register, unregister, isRegistered, close };
