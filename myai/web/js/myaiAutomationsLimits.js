// Automationen: what holds for all of them on this device: the most they may cost in a month, and the quiet hours
// without notices. Two short lines under the list; „Ändern“ opens a small form in place.
import { about, money } from './myaiCosts.js?v=20261223v51';
import { cityOf, deviceZone } from './myaiAutomationState.js?v=20261222v1';
import { node } from './myaiAutomationsBasics.js?v=20261223v51';
import { button } from './myaiAutomationsCard.js?v=20261223v51';

const JSON_HEAD = {'Content-Type': 'application/json'};

// „5“, „2,50“ or „5 $“ as a number; null for no amount, NaN for something else.
export function typedAmount(text) {
  const value = String(text || '').replace(/[\s$]/g, '').replace(',', '.');
  return !value ? null : /^\d+(?:\.\d{1,2})?$/.test(value) ? Number(value) : NaN;
}

export function budgetWords(budget) {
  if (typeof budget?.limit !== 'number') return 'keine';
  const words = `höchstens ${money(budget.limit)} im Monat, bisher ${budget.spent > 0 ? about(budget.spent) : 'nichts ausgegeben'}`;
  return `${words}.${budget.reached ? ' Die Grenze ist erreicht.' : ''}`
    + (budget.unknown ? ` Bei ${budget.unknown === 1 ? 'einer Anfrage' : `${budget.unknown} Anfragen`} nennt der Anbieter keinen Preis; das ist hier nicht mitgezählt.` : '');
}

export function quietWords(quiet, zone = deviceZone()) {
  if (!quiet?.start) return 'aus';
  return `${quiet.start} bis ${quiet.end} Uhr${quiet.timezone === zone ? '' : ` (Zeit in ${cityOf(quiet.timezone)})`}`;
}

export function createLimits({panel, server, load}) {
  const {call, quietJson} = server;
  const section = panel.querySelector('#myai-auto-limits');
  const parts = {};

  // One line with its form: say() words the saved state, fill() and read() are the form's two ways.
  function part(key, {path, say, fill, read, off}) {
    const box = section.querySelector(`[data-limit=${key}]`);
    const [line, form, failed, open] = ['[data-limit-now]', 'form', '.myai-auto-error', '[data-limit-open]'].map(at => box.querySelector(at));
    const offButton = button(off.label, '', () => save(off.values));
    form.querySelector('.myai-auto-form-actions').append(offButton, button('Abbrechen', '', async () => close()));
    let saved = null;
    function close({focus = true} = {}) {
      form.hidden = true;
      open.hidden = false;
      if (focus) open.focus();
    }
    function show(state) {
      saved = state;
      box.hidden = !state;
      if (state) line.textContent = say(state);
    }
    async function save(values) {
      const result = await call(path, {method: 'PUT', headers: JSON_HEAD, body: JSON.stringify(values)});
      failed.textContent = result.message;
      if (!result.ok) return;
      show(result.result);
      close();
      await load();  // what the cap held back may run again
    }
    function edit() {
      if (!saved) return;  // not loaded: its line is not there either
      failed.textContent = '';
      fill(form.elements, saved);
      offButton.hidden = !off.shown(saved);
      form.hidden = false;
      open.hidden = true;
      box.scrollIntoView?.({block: 'nearest'});
      form.elements[0].focus();
    }
    open.addEventListener('click', edit);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const values = read(form.elements);
      if (typeof values === 'string') failed.textContent = values;
      else await save(values);
    });
    parts[key] = {edit, refresh: async () => show(await quietJson(`/api/myai/assistant/schedules${path}`, saved))};
  }

  part('budget', {path: '/budget', say: budgetWords,
    fill: (fields, saved) => { fields.limit.value = typeof saved.limit === 'number' ? String(saved.limit).replace('.', ',') : ''; },
    read: fields => {
      const limit = typedAmount(fields.limit.value);
      return limit === null || Number.isNaN(limit) ? 'Bitte einen Betrag in Dollar angeben, z. B. 5 oder 2,50.' : {limit};
    },
    off: {label: 'Ohne Grenze', values: {limit: null}, shown: saved => typeof saved.limit === 'number'}});
  part('quiet', {path: '/quiet-hours', say: quietWords,
    fill: (fields, saved) => { fields.start.value = saved.start || '22:00'; fields.end.value = saved.end || '07:00'; },
    read: fields => fields.start.value && fields.end.value
      ? {start: fields.start.value, end: fields.end.value, timezone: deviceZone()} : 'Bitte Beginn und Ende angeben.',
    off: {label: 'Ausschalten', values: {start: null, end: null}, shown: saved => Boolean(saved.start)}});

  return {
    refresh: () => Promise.all(Object.values(parts).map(entry => entry.refresh())),
    editBudget: () => parts.budget.edit(),
  };
}
