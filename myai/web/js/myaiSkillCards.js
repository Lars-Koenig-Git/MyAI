// G: Arbeitsweisen (stored as skills) as readable cards under Automationen,
// tab „Läuft, wenn ich es sage“.
// A card says what the way of working is called, what it is for and what
// happens, with "Ausführen" and "Als Automation einrichten" in plain sight.
// Suggestions MyAI learned (drafts) stand above as "MyAI schlägt vor" and
// only count once the person takes them over. Storage stays /api/skills.

import uiModule from './ui.js?v=20261223v51';

const API = '/api/skills';
const SEARCH_FROM = 6;

export function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

// Learned and hand-made ways keep their short name in `description`; the
// stored name is a slug that loses umlauts ("wochenplan-f-r-familie").
export function wayTitle(skill) {
  const description = String(skill.description || '').trim();
  if (description) return description;
  const name = String(skill.name || '').replace(/-/g, ' ').trim();
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function steps(skill) {
  return (skill.procedure || []).map(step => String(step).trim()).filter(Boolean);
}

function happens(skill) {
  const list = steps(skill);
  if (!list.length) return '';
  const sentence = list.join(', dann ');
  return sentence.length > 220 ? sentence.slice(0, 217).trimEnd() + ' …' : sentence;
}

async function send(path, method, body) {
  const response = await fetch(path, {
    method,
    headers: body ? {'Content-Type': 'application/json'} : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error(response.status === 404 ? 'Diese Arbeitsweise gibt es nicht mehr.' : 'Das hat nicht geklappt.');
  return response.json().catch(() => ({}));
}

function field(form, label, name, value, {multiline = false, placeholder = '', required = false} = {}) {
  const wrap = node('label', 'myai-way-field');
  wrap.append(node('span', '', label));
  const input = document.createElement(multiline ? 'textarea' : 'input');
  input.name = name;
  input.value = value || '';
  input.placeholder = placeholder;
  input.required = required;
  if (multiline) input.rows = 4;
  else { input.type = 'text'; input.maxLength = name === 'title' ? 80 : 300; }
  wrap.append(input);
  form.append(wrap);
  return input;
}

// The same three fields create and edit a way of working.
function fillForm(form, skill, {onSave, onCancel, submitLabel}) {
  form.replaceChildren();
  const title = field(form, 'Name', 'title', skill ? wayTitle(skill) : '',
    {placeholder: 'z. B. Wochenplan erstellen', required: true});
  field(form, 'Wofür', 'purpose', skill?.when_to_use || '',
    {placeholder: 'z. B. Wenn ich meine Woche planen will'});
  field(form, 'Schritte, einer pro Zeile', 'steps', skill ? steps(skill).join('\n') : '',
    {multiline: true, placeholder: 'Termine der Woche ansehen\nOffene To-dos dazunehmen\nEinen Plan je Tag schreiben'});
  const status = node('p', 'myai-way-form-status');
  status.setAttribute('role', 'status');
  const buttons = node('div', 'myai-way-buttons');
  const save = node('button', 'confirm-btn confirm-btn-primary', submitLabel);
  save.type = 'submit';
  const cancel = node('button', 'memory-toolbar-btn', 'Abbrechen');
  cancel.type = 'button';
  cancel.addEventListener('click', onCancel);
  buttons.append(save, cancel);
  form.append(status, buttons);
  form.onsubmit = async event => {
    event.preventDefault();
    const values = {
      title: title.value.trim(),
      purpose: form.elements.purpose.value.trim(),
      steps: form.elements.steps.value.split('\n').map(line => line.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, '').trim()).filter(Boolean),
    };
    if (!values.title) { status.textContent = 'Bitte gib der Arbeitsweise einen Namen.'; title.focus(); return; }
    save.disabled = true;
    status.textContent = 'Wird gespeichert …';
    try {
      await onSave(values);
    } catch (error) {
      status.textContent = error.message;
      save.disabled = false;
    }
  };
  title.focus();
}

function closeMenus(except) {
  for (const menu of document.querySelectorAll('.myai-way-menu-list:not([hidden])')) {
    if (menu !== except) {
      menu.hidden = true;
      menu.previousElementSibling?.setAttribute('aria-expanded', 'false');
    }
  }
}
document.addEventListener('click', event => {
  if (!event.target.closest?.('.myai-way-menu-wrap')) closeMenus();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeMenus();
});

// The „⋮“ of a card; entry(label, action) adds one line to it.
export function cardMenu(title) {
  const wrap = node('div', 'myai-way-menu-wrap');
  const button = node('button', 'myai-way-menu', '⋮');
  button.type = 'button';
  button.title = 'Aktionen';
  button.setAttribute('aria-label', `Aktionen für „${title}“`);
  button.setAttribute('aria-haspopup', 'menu');
  button.setAttribute('aria-expanded', 'false');
  const menu = node('div', 'myai-way-menu-list');
  menu.setAttribute('role', 'menu');
  menu.hidden = true;
  button.addEventListener('click', event => {
    event.stopPropagation();
    closeMenus(menu);
    menu.hidden = !menu.hidden;
    button.setAttribute('aria-expanded', String(!menu.hidden));
  });
  const entry = (label, action, danger = false) => {
    const item = node('button', danger ? 'myai-way-menu-item danger' : 'myai-way-menu-item', label);
    item.type = 'button';
    item.setAttribute('role', 'menuitem');
    item.addEventListener('click', () => { closeMenus(); action(); });
    menu.append(item);
  };
  wrap.append(button, menu);
  return {wrap, entry};
}

function card(skill, reload) {
  const name = skill.name || skill.id;
  const title = wayTitle(skill);
  const draft = (skill.status || 'draft') !== 'published';
  const item = node('article', 'myai-way-card');
  item.dataset.skillName = name;
  item.dataset.skillStatus = draft ? 'draft' : 'published';

  const head = node('div', 'myai-way-head');
  const heading = node('h4', 'myai-way-title', title);
  heading.dataset.myaiUserContent = '';
  const {wrap: menuWrap, entry} = cardMenu(title);
  head.append(heading, menuWrap);
  item.append(head);

  const line = (label, text) => {
    if (!text) return;
    const row = node('p', 'myai-way-line');
    const value = node('span', '', text);
    value.dataset.myaiUserContent = '';
    row.append(node('strong', '', label + ' '), value);
    item.append(row);
  };
  line('Wofür:', skill.when_to_use);
  line('Was passiert:', happens(skill));

  const actions = node('div', 'myai-way-actions');
  const button = (label, primary, action) => {
    const element = node('button', primary ? 'confirm-btn confirm-btn-primary' : 'memory-toolbar-btn', label);
    element.type = 'button';
    element.addEventListener('click', action);
    actions.append(element);
    return element;
  };
  const edit = () => {
    const form = node('form', 'myai-way-form');
    item.replaceChildren(form);
    fillForm(form, skill, {
      submitLabel: 'Speichern',
      onCancel: () => reload(),
      onSave: async values => {
        await send(`${API}/${encodeURIComponent(name)}`, 'PUT',
          {description: values.title, when_to_use: values.purpose, procedure: values.steps});
        uiModule.showToast('Arbeitsweise gespeichert');
        await reload();
      },
    });
  };
  const remove = async (question, done) => {
    if (question && !await uiModule.styledConfirm(question, {title: 'Arbeitsweise löschen', confirmText: 'Löschen', danger: true})) return;
    try {
      await send(`${API}/${encodeURIComponent(name)}`, 'DELETE');
      uiModule.showToast(done);
      await reload();
    } catch (error) {
      uiModule.showError(error.message);
    }
  };
  const status = async value => {
    try {
      await send(`${API}/${encodeURIComponent(name)}`, 'PUT', {status: value});
      uiModule.showToast('Arbeitsweise übernommen');
      await reload();
    } catch (error) {
      uiModule.showError(error.message);
    }
  };
  entry('Bearbeiten', edit);
  if (draft) {
    button('Übernehmen', true, () => status('published'));
    button('Verwerfen', false, () => remove('', 'Vorschlag verworfen'));
  } else {
    button('Ausführen', true, () => window.dispatchEvent(new CustomEvent('myai:run-skill', {detail: {name: title}})));
    button('Als Automation einrichten', false, () => window.dispatchEvent(new CustomEvent('myai:plan-skill', {detail: {name, title}})));
    entry('Löschen', () => remove(`Arbeitsweise „${title}“ löschen?`, 'Arbeitsweise gelöscht'), true);
  }
  item.append(actions);
  return item;
}

export function renderSkillCards(container, skills, {reload}) {
  const search = document.getElementById('skills-search');
  if (search) search.hidden = skills.length < SEARCH_FROM;
  const query = (search && !search.hidden ? search.value : '').trim().toLowerCase();
  const matches = skill => !query || [wayTitle(skill), skill.when_to_use, ...steps(skill)]
    .some(text => String(text || '').toLowerCase().includes(query));
  const byTitle = (a, b) => wayTitle(a).localeCompare(wayTitle(b), 'de');
  const shown = skills.filter(matches);
  const drafts = shown.filter(skill => (skill.status || 'draft') !== 'published').sort(byTitle);
  const active = shown.filter(skill => skill.status === 'published').sort(byTitle);
  container.replaceChildren();
  if (drafts.length) {
    const section = node('section', 'myai-suggestions myai-way-suggestions');
    section.append(node('h3', 'myai-says', 'MyAI schlägt vor'));
    section.append(...drafts.map(skill => card(skill, reload)));
    container.append(section);
  }
  container.append(...active.map(skill => card(skill, reload)));
  if (!shown.length) {
    container.append(node('p', 'memory-empty', query ? 'Nichts gefunden.'
      : 'Noch keine Arbeitsweisen. Lege oben eine an oder sag im Chat nach einem Auftrag „Lerne das als Arbeitsweise“.'));
  }
}

export function initWayForm(reload) {
  const open = document.getElementById('myai-way-new');
  const form = document.getElementById('myai-way-form');
  if (!open || !form || open.dataset.bound) return;
  open.dataset.bound = '1';
  const close = () => {
    form.hidden = true;
    form.replaceChildren();
    open.hidden = false;
    open.setAttribute('aria-expanded', 'false');
  };
  open.addEventListener('click', () => {
    open.hidden = true;
    open.setAttribute('aria-expanded', 'true');
    form.hidden = false;
    fillForm(form, null, {
      submitLabel: 'Arbeitsweise speichern',
      onCancel: close,
      onSave: async values => {
        // Made by the person themselves, so it is active right away.
        await send(`${API}/add`, 'POST', {name: values.title, description: values.title,
          when_to_use: values.purpose, procedure: values.steps, status: 'published'});
        close();
        uiModule.showToast('Arbeitsweise gespeichert');
        await reload();
      },
    });
  });
}
