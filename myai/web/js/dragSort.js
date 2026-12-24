// static/js/dragSort.js

/**
 * Drag-and-drop sorting with magnetic snap behavior: vertical lists (chats, models) and, with axis 'x',
 * a row such as the tabs of a chat. threshold: the drag starts only after the pointer moved that far, so a
 * plain click still works. touch: false leaves long presses to the page (menus).
 */

import Storage from './storage.js?v=20261205v1';

const instances = new Map();

/**
 * Make a container's children sortable via vertical drag
 */
export function enable(containerId, itemSelector, options = {}) {
  const container = document.getElementById(containerId);
  if (!container) {
    console.warn('[DragSort] container not found:', containerId);
    return;
  }

  // Allow multiple instances per container via instanceKey
  const key = options.instanceKey || containerId;

  // Clean up previous instance
  if (instances.has(key)) {
    instances.get(key).cleanup();
    instances.delete(key);
  }

  const config = {
    onReorder: options.onReorder || null,
    handleSelector: options.handleSelector || null,
    excludeSelector: options.excludeSelector || null,
    storageKey: options.storageKey || null,
    axis: options.axis === 'x' ? 'x' : 'y',
    threshold: Math.max(0, Number(options.threshold) || 0),
    touch: options.touch !== false,
    onStart: options.onStart || null,
  };
  const horizontal = config.axis === 'x';
  // Pointer position along the axis, and the start/size of a rectangle along it.
  const along = event => (horizontal ? event.clientX : event.clientY);
  const startOf = rect => (horizontal ? rect.left : rect.top);
  const sizeOf = rect => (horizontal ? rect.width : rect.height);
  const scrolled = () => (horizontal ? container.scrollLeft : container.scrollTop);

  let draggedEl = null;
  let placeholder = null;
  let offsetY = 0;
  let items = [];

  function getItems() {
    let all = Array.from(container.querySelectorAll(itemSelector));
    if (config.excludeSelector) {
      all = all.filter(el => !el.matches(config.excludeSelector));
    }
    return all;
  }

  function createPlaceholder(rect) {
    const ph = document.createElement('div');
    ph.className = 'drag-placeholder';
    ph.style.height = rect.height + 'px';
    if (horizontal) {
      ph.style.width = rect.width + 'px';
      ph.style.flex = 'none';
    } else {
      ph.style.margin = '4px 0';
    }
    return ph;
  }

  // --- Shared drag logic ---

  function startDrag(position, item) {
    const rect = item.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    const relativeTop = rect.top - containerRect.top + (horizontal ? 0 : container.scrollTop);
    const relativeLeft = rect.left - containerRect.left + (horizontal ? container.scrollLeft : 0);

    offsetY = position - startOf(rect);
    items = getItems();
    draggedEl = item;

    if (getComputedStyle(container).position === 'static') {
      container.style.position = 'relative';
    }

    placeholder = createPlaceholder(rect);
    item.parentNode.insertBefore(placeholder, item);

    item.classList.add('dragging');
    Object.assign(item.style, {
      position: 'absolute',
      width: rect.width + 'px',
      left: relativeLeft + 'px',
      top: relativeTop + 'px',
      zIndex: '9999',
      pointerEvents: 'none',
      margin: '0',
      boxSizing: 'border-box',
      transition: 'none'
    });
    if (config.onStart) config.onStart(item);
  }

  function moveDrag(position) {
    if (!draggedEl) return;
    const containerRect = container.getBoundingClientRect();
    const newStart = position - offsetY - startOf(containerRect) + scrolled();
    draggedEl.style[horizontal ? 'left' : 'top'] = newStart + 'px';

    const otherItems = items.filter(i => i !== draggedEl);
    const dragRect = draggedEl.getBoundingClientRect();
    const dragCenter = startOf(dragRect) + sizeOf(dragRect) / 2;
    let insertBefore = null;

    for (const item of otherItems) {
      const rect = item.getBoundingClientRect();
      const itemCenter = startOf(rect) + sizeOf(rect) / 2;
      if (dragCenter < itemCenter) {
        insertBefore = item;
        break;
      }
    }

    if (insertBefore) {
      if (placeholder.nextElementSibling !== insertBefore) {
        container.insertBefore(placeholder, insertBefore);
      }
    } else if (otherItems.length > 0) {
      const lastItem = otherItems[otherItems.length - 1];
      if (placeholder !== lastItem.nextElementSibling) {
        container.insertBefore(placeholder, lastItem.nextElementSibling);
      }
    }
  }

  function endDrag() {
    if (!draggedEl) return;

    const phRect = placeholder.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    const snap = startOf(phRect) - startOf(containerRect) + scrolled();
    const side = horizontal ? 'left' : 'top';
    draggedEl.style.transition = `${side} 0.08s ease-out`;
    draggedEl.style[side] = snap + 'px';

    setTimeout(() => {
      placeholder.parentNode.insertBefore(draggedEl, placeholder);
      placeholder.remove();
      draggedEl.classList.remove('dragging');
      draggedEl.style.cssText = '';

      if (config.storageKey) {
        const ids = getItems().map(el =>
          el.dataset.sessionId || el.dataset.modelId || el.dataset.filePath
        ).filter(Boolean);
        if (ids.length) {
          Storage.setJSON(config.storageKey, ids);
        }
      }
      if (config.onReorder) {
        config.onReorder(getItems());
      }

      draggedEl = null;
      placeholder = null;
      items = [];
    }, 80);
  }

  // --- Mouse events ---

  // With a threshold the press waits: only a movement beyond it becomes a drag, a click stays a click.
  let pressed = null;

  function onMouseDown(e) {
    if (e.button !== 0) return;
    if (config.handleSelector && !e.target.closest(config.handleSelector)) return;
    const item = e.target.closest(itemSelector);
    if (!item || !container.contains(item)) return;
    if (config.excludeSelector && item.matches(config.excludeSelector)) return;

    if (config.threshold) {
      pressed = {item, x: e.clientX, y: e.clientY};
    } else {
      e.preventDefault();
      e.stopPropagation();
      startDrag(along(e), item);
    }
    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
  }

  function onMouseMove(e) {
    if (pressed) {
      if (Math.hypot(e.clientX - pressed.x, e.clientY - pressed.y) < config.threshold) return;
      const {item, x, y} = pressed;
      pressed = null;
      e.preventDefault();
      startDrag(horizontal ? x : y, item);
    }
    moveDrag(along(e));
  }

  function onMouseUp() {
    document.removeEventListener('mousemove', onMouseMove);
    document.removeEventListener('mouseup', onMouseUp);
    pressed = null;
    endDrag();
  }

  // --- Touch events (long-press to start) ---

  let _touchTimer = null;
  let _touchStartY = 0;
  let _touchStartX = 0;
  let _touchItem = null;

  function onTouchStart(e) {
    // Don't start on buttons/inputs.
    if (e.target.closest('button, input, select, a')) return;
    // Respect handleSelector on touch too — long-press anywhere was
    // unintentionally letting users start a reorder from the whole row.
    if (config.handleSelector && !e.target.closest(config.handleSelector)) return;
    const item = e.target.closest(itemSelector);
    if (!item || !container.contains(item)) return;
    if (config.excludeSelector && item.matches(config.excludeSelector)) return;

    _touchItem = item;
    const startY = e.touches[0].clientY;
    _touchStartY = startY;
    _touchStartX = e.touches[0].clientX;

    // Long-press: 400ms hold to initiate drag
    _touchTimer = setTimeout(() => {
      _touchTimer = null;
      if (!_touchItem) return;
      // Haptic feedback if available
      if (navigator.vibrate) navigator.vibrate(30);
      startDrag(horizontal ? _touchStartX : startY, _touchItem);
      _touchItem.classList.add('touch-dragging');
    }, 400);
  }

  function onTouchMove(e) {
    // If long-press hasn't fired yet, cancel if finger moved too much
    if (_touchTimer) {
      const moved = Math.hypot(e.touches[0].clientX - _touchStartX, e.touches[0].clientY - _touchStartY);
      if (moved > 10) {
        clearTimeout(_touchTimer);
        _touchTimer = null;
        _touchItem = null;
      }
      return;
    }

    // If dragging, prevent scroll and move
    if (draggedEl) {
      e.preventDefault();
      moveDrag(along(e.touches[0]));
    }
  }

  function onTouchEnd() {
    if (_touchTimer) {
      clearTimeout(_touchTimer);
      _touchTimer = null;
      _touchItem = null;
      return;
    }
    if (draggedEl) {
      draggedEl.classList.remove('touch-dragging');
      endDrag();
    }
  }

  container.addEventListener('mousedown', onMouseDown);
  if (config.touch) {
    container.addEventListener('touchstart', onTouchStart, { passive: true });
    container.addEventListener('touchmove', onTouchMove, { passive: false });
    container.addEventListener('touchend', onTouchEnd);
    container.addEventListener('touchcancel', onTouchEnd);
  }

  const instance = {
    cleanup: () => {
      container.removeEventListener('mousedown', onMouseDown);
      container.removeEventListener('touchstart', onTouchStart);
      container.removeEventListener('touchmove', onTouchMove);
      container.removeEventListener('touchend', onTouchEnd);
      container.removeEventListener('touchcancel', onTouchEnd);
    },
    refresh: () => { items = getItems(); }
  };
  instances.set(key, instance);
  return instance;
}

const dragSortModule = { enable };
export default dragSortModule;
window.dragSortModule = dragSortModule;
