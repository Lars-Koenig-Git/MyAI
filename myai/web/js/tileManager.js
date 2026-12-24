/**
 * Kachel-Einrasten für freischwebende Fenster auf dem Desktop.
 *
 * Wird ausschließlich explizit über windowDrag.js (`snap: 'tile'`) für
 * ein konkretes Fenster aktiviert – keine globalen document-Listener auf
 * beliebigen .modal-header-Elementen und kein Konflikt mit modalSnap.js.
 */

const EDGE_THRESHOLD_PX = 24;
const TOP_FULL_STRIP_PX = 8;
const UNSNAP_DRAG_DISTANCE_PX = 6;
const SNAP_TRANSITION =
  'left 0.22s cubic-bezier(0.34, 1.56, 0.64, 1), ' +
  'top 0.22s cubic-bezier(0.34, 1.56, 0.64, 1), ' +
  'width 0.22s cubic-bezier(0.34, 1.56, 0.64, 1), ' +
  'height 0.22s cubic-bezier(0.34, 1.56, 0.64, 1)';
const TILE_PROPS = ['position', 'left', 'top', 'width', 'height', 'max-height', 'margin', 'transform'];

let _ghost = null;
let _watchersStarted = false;
let _reclampPending = false;

function _isDesktop() {
  return window.innerWidth > 768;
}

function _ensureGhost() {
  if (_ghost) return _ghost;
  _ghost = document.createElement('div');
  _ghost.id = 'tile-ghost';
  document.body.appendChild(_ghost);
  return _ghost;
}

function _hideGhost() {
  if (_ghost) _ghost.classList.remove('visible');
}

function _showGhost(rect) {
  const ghost = _ensureGhost();
  ghost.style.left = `${rect.left}px`;
  ghost.style.top = `${rect.top}px`;
  ghost.style.width = `${rect.width}px`;
  ghost.style.height = `${rect.height}px`;
  ghost.classList.add('visible');
}

function _viewportSafeRect() {
  const sidebar = document.getElementById('sidebar');
  const rail = document.querySelector('.icon-rail') || document.querySelector('#icon-rail');
  let leftEdge = 0;
  const sb = sidebar?.getBoundingClientRect();
  if (sb && sb.right > 0 && !sidebar.classList.contains('hidden')) leftEdge = Math.max(leftEdge, sb.right);
  const rr = rail?.getBoundingClientRect();
  if (rr && rr.right > 0) leftEdge = Math.max(leftEdge, rr.right);
  return {
    left: leftEdge + 4,
    top: 4,
    right: window.innerWidth - 4,
    bottom: window.innerHeight - 4,
  };
}

function _zoneRect(name, safe) {
  const W = safe.right - safe.left;
  const H = safe.bottom - safe.top;
  switch (name) {
    case 'fullscreen': return { left: 0, top: 0, width: window.innerWidth, height: window.innerHeight };
    case 'maximize': return { left: safe.left, top: safe.top, width: W, height: H };
    case 'top-half': return { left: safe.left, top: safe.top, width: W, height: H / 2 };
    case 'left-half': return { left: safe.left, top: safe.top, width: W / 2, height: H };
    case 'right-half': return { left: safe.left + W / 2, top: safe.top, width: W / 2, height: H };
    case 'bottom-half': return { left: safe.left, top: safe.top + H / 2, width: W, height: H / 2 };
    default: return null;
  }
}

function _zoneNameForPointer(x, y, safe) {
  if (y <= 0) return 'fullscreen';
  if (y <= safe.top + TOP_FULL_STRIP_PX) return 'maximize';
  if (y <= safe.top + EDGE_THRESHOLD_PX) return 'top-half';
  if (x <= safe.left + EDGE_THRESHOLD_PX) return 'left-half';
  if (x >= safe.right - EDGE_THRESHOLD_PX) return 'right-half';
  if (y >= safe.bottom - EDGE_THRESHOLD_PX) return 'bottom-half';
  return null;
}

function _detectZone(x, y, allowedZones) {
  const safe = _viewportSafeRect();
  const name = _zoneNameForPointer(x, y, safe);
  if (!name) return null;
  if (typeof allowedZones === 'function' && !allowedZones(name)) return null;
  if (Array.isArray(allowedZones) && !allowedZones.includes(name)) return null;
  const rect = _zoneRect(name, safe);
  return rect ? { name, rect } : null;
}

function _writeZoneRect(content, rect, animate) {
  if (animate) {
    content.style.transition = SNAP_TRANSITION;
    setTimeout(() => { content.style.transition = ''; }, 250);
  }
  content.style.setProperty('position', 'fixed', 'important');
  content.style.setProperty('left', `${rect.left}px`, 'important');
  content.style.setProperty('top', `${rect.top}px`, 'important');
  content.style.setProperty('width', `${rect.width}px`, 'important');
  content.style.setProperty('height', `${rect.height}px`, 'important');
  content.style.setProperty('max-height', `${rect.height}px`, 'important');
  content.style.setProperty('margin', '0', 'important');
  content.style.setProperty('transform', 'none', 'important');
}

function _reclampAll(animate = false) {
  const snapped = document.querySelectorAll('.modal-content[data-_tile-zone], .research-pane[data-_tile-zone]');
  if (!snapped.length) return;
  const safe = _viewportSafeRect();
  snapped.forEach((content) => {
    const rect = _zoneRect(content.dataset._tileZone, safe);
    if (rect) _writeZoneRect(content, rect, animate);
  });
}

function _reclampAllThrottled(animate) {
  if (_reclampPending) return;
  _reclampPending = true;
  requestAnimationFrame(() => {
    try { _reclampAll(animate); } finally { _reclampPending = false; }
  });
}

function _ensureWatchers() {
  if (_watchersStarted || typeof window === 'undefined' || typeof document === 'undefined') return;
  _watchersStarted = true;
  window.addEventListener('resize', () => _reclampAllThrottled(false));
  const watchSidebar = () => {
    const sidebar = document.getElementById('sidebar');
    if (!sidebar || typeof MutationObserver === 'undefined') return;
    new MutationObserver(() => _reclampAllThrottled(true))
      .observe(sidebar, { attributes: true, attributeFilter: ['class'] });
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', watchSidebar, { once: true });
  } else {
    watchSidebar();
  }
}

function _applySnap(content, rect, zoneName) {
  _ensureWatchers();
  if (!content.dataset._tilePreSnap) {
    const fromRect = content.getBoundingClientRect();
    content.dataset._tilePreSnap = JSON.stringify({
      position: 'fixed',
      left: content.style.left || `${Math.round(fromRect.left)}px`,
      top: content.style.top || `${Math.round(fromRect.top)}px`,
      width: content.style.width,
      height: content.style.height,
      maxHeight: content.style.maxHeight,
      transform: content.style.transform,
    });
  }
  _writeZoneRect(content, rect, true);
  content.dataset._tileZone = zoneName;
}

/**
 * Entfernt Kachel-Stile eines Fensters; bei restoreGeometry bleibt die letzte
 * schwebende Position/Größe erhalten (für sanftes Herausziehen).
 */
export function resetTileSnap(content, { restoreGeometry = false } = {}) {
  if (!content) return;
  const pre = content.dataset?._tilePreSnap;
  TILE_PROPS.forEach(prop => content.style.removeProperty(prop));
  content.style.transition = '';
  if (restoreGeometry && pre) {
    try { Object.assign(content.style, JSON.parse(pre)); } catch (_) {}
    if (!content.style.position) content.style.position = 'fixed';
  }
  if (content.dataset) {
    delete content.dataset._tilePreSnap;
    delete content.dataset._tileZone;
  }
}

/**
 * Erzeugt den Kachel-Einrast-Regler für genau ein Fenster (aufgerufen über windowDrag.js).
 */
export function makeTileSnapController(_modal, content, { allowedZones = null } = {}) {
  let tracking = null;
  let activeZone = null;

  return {
    isSnapped() {
      return Boolean(content?.dataset?._tileZone);
    },
    onStart(cx, cy) {
      tracking = {
        startX: cx,
        startY: cy,
        willUnsnap: Boolean(content?.dataset?._tileZone),
      };
      activeZone = null;
      _hideGhost();
    },
    onMove(cx, cy) {
      if (!tracking || !_isDesktop()) return { intercepted: false, unsnapped: false };
      const dist = Math.hypot(cx - tracking.startX, cy - tracking.startY);
      if (tracking.willUnsnap) {
        if (dist < UNSNAP_DRAG_DISTANCE_PX) return { intercepted: true, unsnapped: false };
        resetTileSnap(content, { restoreGeometry: true });
        tracking.willUnsnap = false;
        const zone = _detectZone(cx, cy, allowedZones);
        activeZone = zone;
        if (zone) _showGhost(zone.rect);
        else _hideGhost();
        return { intercepted: true, unsnapped: true };
      }
      if (dist < UNSNAP_DRAG_DISTANCE_PX) {
        _hideGhost();
        activeZone = null;
        return { intercepted: false, unsnapped: false };
      }
      const zone = _detectZone(cx, cy, allowedZones);
      activeZone = zone;
      if (zone) _showGhost(zone.rect);
      else _hideGhost();
      return { intercepted: false, unsnapped: false };
    },
    commit() {
      _hideGhost();
      const zone = activeZone;
      tracking = null;
      activeZone = null;
      if (zone && _isDesktop()) {
        _applySnap(content, zone.rect, zone.name);
        return true;
      }
      return false;
    },
    release() {
      _hideGhost();
      tracking = null;
      activeZone = null;
    },
    reset() {
      _hideGhost();
      tracking = null;
      activeZone = null;
      resetTileSnap(content);
    },
  };
}
