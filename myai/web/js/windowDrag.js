// Gemeinsame Fensterführung für schwebende Dialoge.
//
// Je Fenster gibt es genau eine Einrast-Zuständigkeit (`snap`):
//   - 'dock'  -> modalSnap.js (Seitenandocken links/rechts), mit `tileZones` zusätzlich diese Kachelzonen
//   - 'tile'  -> tileManager.js (Rand-/Halbbildkacheln)
//   - 'none'  -> nur frei verschieben
// Bereichsfenster der Produkt-Schale (`html.myai-profile`) werden von
// myaiShell.js / myaiTabs.js angeordnet und hier bewusst übersprungen.

import { makeEdgeDockController, resetEdgeDock } from './modalSnap.js?v=20261212v1';
import { makeTileSnapController } from './tileManager.js?v=20261212v1';
import { makeWindowResizable } from './windowResize.js';

export const SHELL_MANAGED_MODAL_IDS = new Set([
  'email-lib-modal',
  'myai-contacts-modal',
  'calendar-modal',
  'doclib-modal',
  'myai-organizer-modal',
  'myai-automations-modal',
  'myai-terminal-modal',
  'memory-modal',
  'gallery-modal',
]);

const CLEAR_PLACEMENT_PROPS = [
  'position', 'left', 'top', 'right', 'bottom', 'margin', 'transform',
  'width', 'height', 'max-width', 'max-height', 'border-radius', 'transition',
];

export function isShellManagedModal(modal) {
  return Boolean(
    modal?.id
    && typeof document !== 'undefined'
    && document.documentElement.classList.contains('myai-profile')
    && SHELL_MANAGED_MODAL_IDS.has(modal.id)
  );
}

function makeDockSnapController(modal, content, options) {
  const rightDock = makeEdgeDockController(modal, 'right');
  const leftDock = makeEdgeDockController(modal, 'left');
  return {
    isSnapped() {
      return modal.classList.contains('modal-right-docked') || modal.classList.contains('modal-left-docked');
    },
    onStart() {
      rightDock.release();
      leftDock.release();
    },
    onMove(cx, cy) {
      if (modal.classList.contains('modal-right-docked')) {
        return { intercepted: true, unsnapped: rightDock.onMove(cx, cy) };
      }
      if (modal.classList.contains('modal-left-docked')) {
        return { intercepted: true, unsnapped: leftDock.onMove(cx, cy) };
      }
      rightDock.onMove(cx, cy);
      leftDock.onMove(cx, cy);
      return { intercepted: false, unsnapped: false };
    },
    commit() {
      if (rightDock.hovering()) {
        leftDock.release();
        rightDock.commit();
        return true;
      }
      if (leftDock.hovering()) {
        rightDock.release();
        leftDock.commit();
        return true;
      }
      rightDock.release();
      leftDock.release();
      return false;
    },
    release() {
      rightDock.release();
      leftDock.release();
    },
    reset() {
      rightDock.release();
      leftDock.release();
      resetEdgeDock(modal, content);
    },
  };
}

// Beide Wege an einem Fenster (Farbschema: Seiten andocken, ganz nach oben Vollbild): je Bewegung gewinnt einer.
function makeDockAndTileSnapController(dock, tile) {
  return {
    isSnapped: () => dock.isSnapped() || tile.isSnapped(),
    onStart(cx, cy) {
      dock.onStart(cx, cy);
      tile.onStart(cx, cy);
    },
    onMove(cx, cy) {
      if (tile.isSnapped()) return tile.onMove(cx, cy);
      if (!dock.isSnapped()) tile.onMove(cx, cy);
      return dock.onMove(cx, cy);
    },
    commit() {
      if (dock.commit()) {
        tile.release();
        return true;
      }
      return tile.commit();
    },
    release() {
      dock.release();
      tile.release();
    },
    reset() {
      dock.reset();
      tile.reset();
    },
  };
}

function makeNoopSnapController() {
  return {
    isSnapped: () => false,
    onStart() {},
    onMove: () => ({ intercepted: false, unsnapped: false }),
    commit: () => false,
    release() {},
    reset() {},
  };
}

function createSnapController(snap, modal, content, options) {
  if (snap === 'tile' && content) {
    return makeTileSnapController(modal, content, { allowedZones: options.tileZones });
  }
  if (snap === 'dock' && modal) {
    const dock = makeDockSnapController(modal, content, options);
    if (!options.tileZones || !content) return dock;
    return makeDockAndTileSnapController(dock, makeTileSnapController(modal, content, { allowedZones: options.tileZones }));
  }
  return makeNoopSnapController();
}

// Dialoge ohne eigene Verdrahtung (Hilfe, Anschlüsse, Rückfragen) bleiben stehen und rasten nur am Rand ein.
export function tileUnwiredDialogs(root) {
  root.addEventListener('mousedown', (event) => {
    if (event.button !== 0 || window.innerWidth <= 768) return;
    const header = event.target.closest?.('.modal-header');
    if (!header || header._windowDragHandle || event.target.closest('button, input, select')) return;
    const modal = header.closest('.modal');
    const content = modal?.querySelector('.modal-content');
    if (!content || isShellManagedModal(modal)) return;
    const tile = makeTileSnapController(modal, content);
    tile.onStart(event.clientX, event.clientY);
    const onMove = (move) => tile.onMove(move.clientX, move.clientY);
    const onUp = () => {
      tile.commit();
      root.removeEventListener('mousemove', onMove);
      root.removeEventListener('mouseup', onUp);
    };
    root.addEventListener('mousemove', onMove);
    root.addEventListener('mouseup', onUp);
  });
}

export function makeWindowDraggable(modal, options = {}) {
  const content = options.content;
  const header = options.header;
  if (!content || !header) return { snap: 'none', reset() {} };
  if (isShellManagedModal(modal)) return { snap: 'shell', reset() {} };
  if (header._windowDragHandle) return header._windowDragHandle;

  const requestedSnap = options.snap || (options.enableDock === false ? 'none' : 'dock');
  const effectiveSnap = requestedSnap === 'dock' && !modal ? 'none' : requestedSnap;
  const onDragEnd = options.onDragEnd || null;
  const onDragStart = options.onDragStart || null;
  const skipSelector = options.skipSelector || 'button, input, select';
  const mobileSkip = typeof options.mobileSkip === 'number' ? options.mobileSkip : 768;
  const enableTouch = options.enableTouch !== false;

  header.style.cursor = 'move';
  header.style.userSelect = 'none';

  const snapController = createSnapController(effectiveSnap, modal, content, options);

  if (options.enableResize !== false) {
    makeWindowResizable(content, {
      modal,
      mobileSkip,
      minWidth: options.minWidth,
      minHeight: options.minHeight,
      isLocked: () => Boolean(snapController.isSnapped()),
      storageKey: options.resizeStorageKey
        || (modal && modal.id ? `winsize-${modal.id}`
          : (content.id ? `winsize-${content.id}` : null)),
    });
  }

  let dragging = false;
  let startX = 0;
  let startY = 0;
  let startLeft = 0;
  let startTop = 0;
  let movedDuringDrag = false;
  const MOVE_THRESHOLD = 4;

  const _syncOriginToRect = (cx, cy) => {
    const r = content.getBoundingClientRect();
    startX = cx;
    startY = cy;
    startLeft = r.left;
    startTop = r.top;
  };

  const _pinFloatingPosition = (rect) => {
    content.style.position = 'fixed';
    content.style.left = `${rect.left}px`;
    content.style.top = `${rect.top}px`;
    content.style.transform = 'none';
    content.style.margin = '0';
  };

  const _startDrag = (cx, cy) => {
    dragging = true;
    if (modal) modal.classList.add('modal-dragging');
    try {
      content.getAnimations()
        .filter(a => a.playState !== 'finished')
        .forEach(a => a.cancel());
    } catch (_) {}
    const rect = content.getBoundingClientRect();
    if (onDragStart) {
      try { onDragStart({ rect, cx, cy }); } catch (_) {}
    }
    startX = cx;
    startY = cy;
    startLeft = rect.left;
    startTop = rect.top;
    if (!snapController.isSnapped()) _pinFloatingPosition(rect);
    snapController.onStart(cx, cy);
  };

  const _onMove = (cx, cy) => {
    if (!dragging) return;
    const snapResult = snapController.onMove(cx, cy);
    if (snapResult.unsnapped) {
      movedDuringDrag = true;
      _syncOriginToRect(cx, cy);
    }
    if (snapResult.intercepted) return;
    if (Math.abs(cx - startX) > MOVE_THRESHOLD || Math.abs(cy - startY) > MOVE_THRESHOLD) {
      movedDuringDrag = true;
    }
    content.style.left = `${startLeft + cx - startX}px`;
    content.style.top = `${startTop + cy - startY}px`;
  };

  const _onEnd = () => {
    if (!dragging) return;
    dragging = false;
    if (modal) modal.classList.remove('modal-dragging');
    if (snapController.commit()) return;
    if (onDragEnd) {
      const rect = content.getBoundingClientRect();
      try { onDragEnd({ rect }); } catch (_) {}
    }
  };

  const _reset = () => {
    dragging = false;
    if (modal) modal.classList.remove('modal-dragging');
    snapController.reset();
    CLEAR_PLACEMENT_PROPS.forEach(prop => content.style.removeProperty(prop));
  };

  header.addEventListener('mousedown', (e) => {
    if (mobileSkip > 0 && window.innerWidth <= mobileSkip) return;
    if (skipSelector && e.target.closest(skipSelector)) return;
    e.preventDefault();
    movedDuringDrag = false;
    _startDrag(e.clientX, e.clientY);
    const onMove = (ev) => _onMove(ev.clientX, ev.clientY);
    const onUp = () => {
      _onEnd();
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      if (movedDuringDrag) {
        const swallow = (clickEv) => {
          if (!clickEv.isTrusted) return;
          if (skipSelector && clickEv.target?.closest?.(skipSelector)) return;
          clickEv.stopPropagation();
          clickEv.preventDefault();
        };
        header.addEventListener('click', swallow, { capture: true, once: true });
        setTimeout(() => header.removeEventListener('click', swallow, { capture: true }), 0);
      }
    };
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  });

  if (enableTouch) {
    header.addEventListener('touchstart', (e) => {
      if (mobileSkip > 0 && window.innerWidth <= mobileSkip) return;
      if (skipSelector && e.target.closest(skipSelector)) return;
      const t = e.touches[0];
      if (!t) return;
      movedDuringDrag = false;
      _startDrag(t.clientX, t.clientY);
      const onMove = (ev) => {
        const tt = ev.touches[0];
        if (tt) _onMove(tt.clientX, tt.clientY);
      };
      const onEnd = () => {
        _onEnd();
        document.removeEventListener('touchmove', onMove);
        document.removeEventListener('touchend', onEnd);
        document.removeEventListener('touchcancel', onEnd);
      };
      document.addEventListener('touchmove', onMove, { passive: true });
      document.addEventListener('touchend', onEnd);
      document.addEventListener('touchcancel', onEnd);
    }, { passive: true });
  }

  const handle = { snap: effectiveSnap, reset: _reset };
  header._windowDragHandle = handle;
  return handle;
}
