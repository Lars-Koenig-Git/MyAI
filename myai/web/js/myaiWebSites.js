// Einstellungen → Websuche: „Nie besuchen“ and „Nur bestimmte Seiten besuchen“.
// The server normalises and checks every entry (myai/web_sites.py); this view only shows and edits the lists.
import uiModule from './ui.js?v=20261223v51';

const URL = '/api/myai/assistant/web-sites';
const LISTS = {
  never: {title: 'Nie besuchen', label: 'Seite, die MyAI nie besuchen soll', added: 'MyAI besucht diese Seite nie.',
    empty: 'MyAI ruft Seiten aus dieser Liste nie ab – weder beim Lesen eines Links noch bei Suche, Recherche oder Automationen.'},
  allowed: {title: 'Erlaubte Seiten', label: 'Seite, die MyAI besuchen darf', added: 'MyAI darf diese Seite besuchen.',
    empty: 'Noch keine Seite erlaubt: Solange die Liste leer ist, öffnet MyAI keine Webseite.'},
};

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export function initWebSites(after) {
  const box = node('section', 'myai-web-sites');
  box.id = 'myai-web-sites';
  const parts = {};
  let state = null;
  let saving = Promise.resolve();

  function listBlock(key) {
    const spec = LISTS[key];
    const block = node('div', 'myai-web-sites-list');
    block.dataset.list = key;
    const heading = node('strong', '', spec.title);
    heading.id = `myai-web-sites-${key}-title`;
    const empty = node('small', 'myai-web-sites-empty', spec.empty);
    const row = node('div', 'myai-auto-site-add');
    const input = node('input');
    Object.assign(input, {type: 'text', inputMode: 'url', autocomplete: 'off', placeholder: 'heise.de'});
    input.setAttribute('autocapitalize', 'off');
    input.setAttribute('aria-label', spec.label);
    const add = node('button', '', 'Hinzufügen');
    add.type = 'button';
    row.append(input, add);
    const list = node('ul', 'myai-auto-sites');
    list.setAttribute('aria-labelledby', heading.id);
    block.append(heading, empty, row, list);
    add.addEventListener('click', () => addEntries(key));
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); addEntries(key); }
    });
    parts[key] = {block, empty, input, list};
    return block;
  }

  const only = node('label', 'myai-context-source');
  only.innerHTML = `<span><strong>Nur bestimmte Seiten besuchen</strong>
    <small>MyAI öffnet dann nur Seiten aus der Liste „Erlaubte Seiten“.</small></span>
    <input id="myai-web-sites-only" type="checkbox">`;
  const onlyBox = only.querySelector('input');
  const status = node('p', 'myai-web-sites-status');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  box.append(listBlock('never'), only, listBlock('allowed'), status);
  after.after(box);

  function render() {
    for (const key of Object.keys(LISTS)) {
      const {empty, list} = parts[key];
      empty.hidden = Boolean(state?.[key].length);
      list.replaceChildren(...(state?.[key] || []).map(site => {
        const item = node('li', 'myai-auto-site', site);
        const remove = node('button', 'myai-auto-site-remove', '✕');
        remove.type = 'button';
        remove.setAttribute('aria-label', `${site} entfernen`);
        remove.addEventListener('click', () => removeEntry(key, site));
        item.append(remove);
        return item;
      }));
    }
    onlyBox.checked = Boolean(state?.only);
    parts.allowed.block.hidden = !state?.only;
    for (const control of box.querySelectorAll('input, button')) control.disabled = !state;
  }

  async function request(options) {
    const response = await fetch(URL, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Die Seitenlisten konnten nicht gespeichert werden.');
    return data;
  }

  // Changes go one after another, each from the newest saved state.
  function save(change, done) {
    saving = saving.then(async () => {
      if (!state) return;
      const before = state;
      const next = change(structuredClone(state));
      try {
        state = await request({method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(next)});
        status.textContent = '';
        render();
        done?.(state, before);
      } catch (error) {
        status.textContent = error.message;
      }
    });
    return saving;
  }

  function addEntries(key) {
    const input = parts[key].input;
    const entries = input.value.split(/[\s,;]+/).filter(Boolean);
    if (!entries.length) return;
    void save(lists => ({...lists, [key]: [...lists[key], ...entries]}), (saved, before) => {
      input.value = '';
      const added = saved[key].filter(site => !before[key].includes(site));
      uiModule.showToast(added.length ? `${added.join(', ')}: ${LISTS[key].added}` : 'Steht schon in der Liste.', 2500);
    });
  }

  function removeEntry(key, site) {
    void save(lists => ({...lists, [key]: lists[key].filter(entry => entry !== site)}), () => {
      uiModule.showUndoToast(`${site} entfernt`, () => save(lists => ({...lists, [key]: [...lists[key], site]})));
    });
  }

  onlyBox.addEventListener('change', () => {
    const wanted = onlyBox.checked;
    void save(lists => ({...lists, only: wanted}), () => {
      uiModule.showToast(wanted ? 'MyAI besucht nur noch erlaubte Seiten.' : 'MyAI darf wieder alle Seiten besuchen, außer „Nie besuchen“.', 2500);
      if (wanted) parts.allowed.input.focus();
    });
  });

  render();
  return async function refresh() {
    try {
      state = await request({});
      status.textContent = '';
    } catch (error) {
      state = null;
      status.textContent = error.message;
    }
    render();
  };
}
