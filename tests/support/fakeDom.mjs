// A small stand-in for the page, enough for the chat cards and the small live views: elements with children, text,
// classes, listeners and the few queries the cards use. No HTML is ever parsed, so text can only land as text.

export class FakeElement {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.listeners = {};
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.value = '';
    this.textContent = '';
    this.className = '';
    this.hidden = false;
    this.isConnected = true;
    const element = this;
    this.classList = {
      add: (...names) => { for (const name of names) if (!element.classList.contains(name)) element.className = `${element.className} ${name}`.trim(); },
      remove: (...names) => { element.className = element.className.split(/\s+/).filter(name => name && !names.includes(name)).join(' '); },
      contains: name => element.className.split(/\s+/).includes(name),
      toggle: (name, force) => { if (force ?? !element.classList.contains(name)) element.classList.add(name); else element.classList.remove(name); },
    };
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  add(item) { this.children.push(item); }
  setAttribute(name, value) { this.attributes[name] = String(value); this[name] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  click() { return this.listeners.click?.(); }
  closest() { return null; }
  querySelectorAll(selector) { return this.#walk(selector, []); }
  querySelector(selector) { return this.#walk(selector, [])[0] || null; }
  #walk(selector, found) {
    const name = selector.startsWith('.') ? selector.slice(1) : null;
    for (const child of this.children) {
      if (name && child.classList?.contains(name)) found.push(child);
      child.querySelectorAll?.call(child, selector).forEach(item => { if (!found.includes(item)) found.push(item); });
    }
    return found;
  }
}

export function findByText(node, text) {
  if (node.textContent === text) return node;
  for (const child of node.children) {
    const match = findByText(child, text);
    if (match) return match;
  }
  return null;
}

export function allTexts(node, out = []) {
  if (node.textContent) out.push(node.textContent);
  for (const child of node.children) allTexts(child, out);
  return out;
}

export const tick = () => new Promise(resolve => setImmediate(resolve));
