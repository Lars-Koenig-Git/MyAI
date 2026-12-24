import Storage from './storage.js?v=20261205v1';

// MyAI has one web preference across chat modes. The old session value is read
// only until the canonical field has been created in the existing toggle store.
let current;
let checkbox;
let button;

export function getWebEnabled() {
  const state = Storage.loadToggleState() || {};
  if (typeof state.web === 'boolean') current = state.web;
  else if (current === undefined) {
    let legacy = null;
    try { legacy = sessionStorage.getItem('myai-web-enabled'); } catch (_) {}
    current = legacy === 'false' ? false : true;
    state.web = current;
    Storage.saveToggleState(state);
  }
  return current;
}

function render() {
  const enabled = getWebEnabled();
  if (checkbox) checkbox.checked = enabled;
  if (button) {
    button.classList.toggle('active', enabled);
    button.setAttribute('aria-pressed', String(enabled));
  }
}

export function setWebEnabled(value) {
  current = !!value;
  const state = Storage.loadToggleState() || {};
  state.web = current;
  Storage.saveToggleState(state);
  render();
  return current;
}

export function bindWebToggle(chk, btn) {
  checkbox = chk;
  button = btn;
  render();
  if (checkbox && !checkbox._myaiWebBound) {
    checkbox._myaiWebBound = true;
    checkbox.addEventListener('change', () => setWebEnabled(checkbox.checked));
  }
}

export function syncWebToggle() { render(); }
