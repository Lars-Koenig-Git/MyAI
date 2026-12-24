// Automationen: die Karte „Aufpasser fürs Postfach“ (myai/mail_watch.py): an oder aus, was er gefunden hat, und unter
// „⋯“, worauf er achtet und ob er genauer mit dem Modell liest. Texte aus Mails werden nur als Text eingesetzt.
import { about } from './myaiCosts.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { detail, node } from './myaiAutomationsBasics.js?v=20261223v51';
import { groupOf } from './myaiAutomationState.js?v=20261222v1';
import { button, details, stateText } from './myaiAutomationsCard.js?v=20261223v51';

export const WATCH = '/api/myai/assistant/mail-watch';
export const TOPICS = [['zahlung', 'Mahnungen und Zahlungsprobleme'], ['frist', 'Fristen und Termine'],
  ['preis', 'Preis- und Vertragsänderungen']];
const SHOWN = 3;
const NOTES = {
  budget: 'Deine Monatsgrenze ist erreicht. Ich passe weiter auf, ohne Modell.',
  model: 'Dein Modell ist gerade nicht erreichbar. Ich passe weiter auf, ohne Modell.',
  reconnect: 'Bitte verbinde dein Postfach neu, damit ich nachsehen kann.',
};

/** Was das Einschalten kostet, in Alltagsworten. */
export function watchCost(data) {
  if (!data.use_model) return 'Kostet nichts: MyAI prüft neue Mails selbst und fragt kein Modell.';
  if (!data.model) return 'Für Mails ist noch kein Modell gewählt. Bis dahin ohne Modell, das kostet nichts.';
  const model = modelDisplayName(data.model.name);
  return data.model.costs ? `Kann etwas kosten: auffällige Mails gehen gekürzt an dein Modell „${model}“.`
    : `Kostet nichts: auffällige Mails gehen gekürzt an dein Modell „${model}“ auf diesem Gerät.`;
}

export function findingLine(item) {
  return [item.day, item.amount, item.about].filter(Boolean).join(' · ');
}

export function createWatch({state, kit, fetchImpl, openMail, connectMail, load}) {
  const {card, stateSwitch, moreMenu} = kit;
  let panel = '';  // '' | 'topics' | 'model'

  async function send(method, url, body) {
    const response = await fetchImpl(url, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .catch(() => null);
    if (response?.ok) return '';
    return response ? detail(response) : 'Das ging nicht.';
  }
  const change = async (body, said) => {
    const problem = await send('PUT', WATCH, body);
    await load(problem, problem ? null : {id: 'mail-watch', text: said});
  };
  const mute = async (find, dismissed) => {
    const problem = await send('PUT', `${WATCH}/findings/${encodeURIComponent(find)}`, {dismissed});
    await load(problem, problem ? null : {id: 'mail-watch', text: dismissed ? 'Solche Meldungen dieses Absenders kommen nicht mehr.' : 'Wieder wie vorher.',
      undo: dismissed ? () => mute(find, false) : null});
  };

  function findingRow(item) {
    const row = node('li', item.fraud ? 'myai-watch-find is-fraud' : 'myai-watch-find');
    const tap = button('', 'myai-watch-open', async () => openMail?.(item.account, item.message));
    tap.append(node('strong', '', `${item.headline} · ${item.who}`), node('span', '', findingLine(item)));
    row.append(tap, button('Nicht wichtig', 'myai-auto-link', () => mute(item.id, true)));
    return row;
  }

  function topicPanel(data) {
    const box = node('fieldset', 'myai-watch-panel');
    box.append(node('legend', '', 'Worauf soll ich achten?'));
    for (const [key, label] of TOPICS) {
      const line = node('label', 'myai-watch-topic');
      const check = node('input');
      check.type = 'checkbox';
      check.value = key;
      check.checked = data.topics.includes(key);
      check.addEventListener('change', () => change(
        {topics: [...box.querySelectorAll('input:checked')].map(entry => entry.value)}, 'Gemerkt.'));
      line.append(check, node('span', '', label));
      box.append(line);
    }
    for (const entry of data.muted) {
      const line = node('p', 'small myai-auto-hint');
      const topic = TOPICS.find(([key]) => key === entry.topic)?.[1] || 'Warnungen';
      line.append(`Nicht wichtig: ${entry.name} (${topic}) `, button('Wieder melden', 'myai-auto-link', async () => {
        const problem = await send('DELETE', `${WATCH}/muted`, {sender: entry.sender, topic: entry.topic});
        await load(problem, problem ? null : {id: 'mail-watch', text: 'Wird wieder gemeldet.'});
      }));
      box.append(line);
    }
    box.append(button('Fertig', 'myai-auto-link', async () => { panel = ''; await load(); }));
    return box;
  }

  function modelPanel(data) {
    const box = node('div', 'myai-watch-panel');
    box.append(node('p', '', watchCost({...data, use_model: true})),
      node('p', 'small myai-auto-hint', 'Dein Modell liest dann nur auffällige Mails. Es ändert, beantwortet und öffnet nichts.'));
    const actions = node('div', 'myai-schedule-actions');
    actions.append(button('Einschalten', 'myai-watch-model-on', async () => {
      panel = '';
      await change({use_model: true}, 'Liest jetzt genauer.');
    }), button('Doch nicht', 'myai-auto-link', async () => { panel = ''; await load(); }));
    box.append(actions);
    return box;
  }

  function row(data) {
    const price = data.use_model && data.model?.costs ? 'Kann etwas kosten' : 'Kostet nichts';
    const when = !data.enabled ? `${price} · meldet Mahnungen, Fristen und Preisänderungen`
      : [data.use_model && data.model ? 'Liest genauer mit deinem Modell' : 'Kostet nichts',
        Number(data.cost_month?.usd) > 0 ? `diesen Monat ${about(data.cost_month.usd)}` : ''].filter(Boolean).join(' · ');
    const entry = card('✉', 'Aufpasser fürs Postfach', when, 'mail-watch');
    entry.classList.add('myai-watch');
    entry.dataset.ruleId = 'mail-watch';
    if (data.enabled || data.started) entry.dataset.group = groupOf({on: data.enabled});
    else entry.dataset.offer = 'true';
    if (!data.mailboxes) {
      stateText(entry, 'Wartet');
      entry.append(node('p', '', 'Verbinde zuerst dein Postfach, dann passe ich darauf auf.'),
        button('Postfach verbinden', 'myai-auto-solve', async () => connectMail?.()));
      return entry;
    }
    stateSwitch(entry, 'Aufpasser fürs Postfach', data.enabled, async on => {
      await change({enabled: on}, on ? 'Ab jetzt passe ich auf neue Mails auf.' : 'Angehalten – ich sehe nicht mehr nach.');
    }, {waiting: data.enabled && !data.reading});
    if (data.enabled && !data.reading) {
      entry.append(node('p', 'myai-auto-lack', 'Ruht: MyAI darf deine Mails nicht lesen.'),
        button('Rechte prüfen', 'myai-auto-solve', async () => openMail?.()));
    } else if (data.enabled && NOTES[data.note]) entry.append(node('p', 'myai-auto-lack', NOTES[data.note]));
    if (data.findings.length) {
      const found = node('ul', 'myai-watch-finds');
      found.append(...data.findings.slice(0, SHOWN).map(findingRow));
      entry.append(found);
    } else if (data.enabled && data.reading) {
      entry.append(node('p', 'myai-auto-last', 'Nichts Wichtiges gefunden.'));
    }
    const info = details(entry);
    info.append(node('p', 'myai-auto-how', 'MyAI sieht jede neue Mail einmal an und meldet nur, was wichtig ist. '
      + 'Es ändert und beantwortet nichts.'), node('p', 'myai-schedule-meta', watchCost(data)));
    if (data.findings.length > SHOWN) {
      const rest = node('ul', 'myai-watch-finds');
      rest.append(...data.findings.slice(SHOWN).map(findingRow));
      info.append(rest);
    }
    if (panel === 'topics') entry.append(topicPanel(data));
    if (panel === 'model') entry.append(modelPanel(data));
    entry.querySelector('.myai-auto-head').append(moreMenu('Aufpasser fürs Postfach', [
      ['Worauf achten …', 'myai-watch-topics', async () => { panel = 'topics'; await load(); }],
      data.use_model ? ['Ohne Modell lesen', 'myai-watch-model', () => change({use_model: false}, 'Liest jetzt ohne Modell. Kostet nichts.')]
        : ['Genauer mit dem Modell lesen …', 'myai-watch-model', async () => { panel = 'model'; await load(); }],
    ]));
    return entry;
  }
  return {row};
}
