// Automationen: the cards of the list: automations, mail rules, Abwesenheit, „Automatisch lernen“ and the scheduled
// runs of a Vorhaben; each card shows its name, its state and what it did last, the rest sits under „⋯“.
import { automationCost } from './myaiCosts.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { LEARN_NAME, learnChooser } from './myaiLearn.js?v=20261223v51';
import { openPackageTab } from './myaiExtensions.js';
import {
  blocked, cityOf, datesLabel, deviceLine, deviceZone, groupOf, lastRun, nextDates, solutionOf,
} from './myaiAutomationState.js?v=20261222v1';
import {
  ANDROID, FREE_REPLY, PAUSED_NOTE, REPLY, RUNS_NOTE, TASK, detail, germanDate, isoDay, node, skillTitle, when,
} from './myaiAutomationsBasics.js?v=20261223v51';
import { modelLine, monthLine, planOf, sentence, suggestions } from './myaiAutomationsPlan.js?v=20261223v51';
import { awayMoment } from './myaiAutomationsAway.js?v=20261223v51';
import { forgetAutomations } from './myaiAutomationsFeedback.js?v=20261223v51';
import { button, checkResult, costWord, details, historyPart, stateText } from './myaiAutomationsCard.js?v=20261223v51';

export function createRows({name, state, kit, server, away, choices, fetchImpl, status, openEditor, openChat, openDocument,
  openMailRules, solve, load}) {
  const {call, runNow, stopRun, checkSaved, runsOf, savePlan} = server;
  const {card, stateSwitch, moreMenu} = kit;

  // B19: deleted at once, with „Rückgängig“ instead of a question; the protocol's undo brings it back whole.
  async function remove(item) {
    const result = await call(`/${encodeURIComponent(item.id)}`, {method: 'DELETE'});
    forgetAutomations();
    if (!result.ok) return load(result.message);
    const entry = result.result.protocol;
    const undo = async () => {
      const response = await fetchImpl(`/api/myai/assistant/protocol/${encodeURIComponent(entry)}/undo`, {method: 'POST'})
        .catch(() => null);
      const message = !response ? 'Das ging nicht.' : response.ok ? '' : await detail(response);
      await load(message, response?.ok ? {id: item.id, text: 'Wieder da.'} : null);
    };
    return load('', {id: item.id, text: `„${item.title}“ gelöscht.`, undo: entry ? undo : null});
  }

  // Which group above the list a card belongs to; „Alle anhalten“ holds every card, as its switch shows.
  function group(entry, {on, ...rest}) {
    entry.dataset.group = groupOf({...rest, on: Boolean(on) && !state.allPaused});
  }

  // „Pause bis …“: open while its automation is in here, with the day typed so far, also when the list renders anew.
  const pausing = new Map();
  function pauseForm(item) {
    const box = node('form', 'myai-auto-pause-form myai-schedule-form');
    box.noValidate = true;
    const label = node('label', '', 'An welchem Tag soll es wieder laufen?');
    const day = node('input');
    day.type = 'date';
    day.name = 'until';
    day.min = isoDay(1);
    day.max = isoDay(365);
    day.value = pausing.get(item.id);
    day.addEventListener('input', () => pausing.set(item.id, day.value));
    label.append(day);
    const failed = node('p', 'myai-auto-error');
    failed.setAttribute('role', 'alert');
    const cancel = button('Abbrechen', '', async () => { pausing.delete(item.id); box.remove(); });
    const save = node('button', 'myai-auto-primary', 'Anhalten');
    save.type = 'submit';
    const actions = node('div', 'myai-auto-form-actions');
    actions.append(save, cancel);
    box.append(label, node('p', 'small myai-auto-hint', 'Ohne Datum bleibt es angehalten, bis du es wieder einschaltest.'), failed, actions);
    box.addEventListener('submit', async event => {
      event.preventDefault();
      save.disabled = true;
      const result = await call(`/${encodeURIComponent(item.id)}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({active: false, ...(day.value ? {until: day.value} : {})})});
      save.disabled = false;
      if (!result.ok) {
        failed.textContent = result.message;
        return;
      }
      pausing.delete(item.id);
      const stopped = result.result.stopped_run ? ' Der laufende Durchgang ist beendet.' : '';
      await load('', {id: item.id, text: (day.value ? 'Angehalten.' : PAUSED_NOTE) + stopped});
    });
    return box;
  }

  // „Prüfen (ohne zu starten)“ in the details; an open result is looked up again when the list renders anew.
  const checking = new Set();
  function checkPart(item) {
    const result = node('div');
    result.setAttribute('role', 'status');
    const look = async () => {
      const answer = await checkSaved(item);
      if (checking.has(item.id)) result.replaceChildren(checkResult(answer));
    };
    const start = button('Prüfen (ohne zu starten)', 'myai-auto-check-start', async () => {
      checking.add(item.id);
      await look();
    });
    if (checking.has(item.id)) void look();
    return [start, result];
  }

  // „Kürzer fassen“, „Weniger häufig“: saved like a change in the form, with a way back on the card.
  async function adjust(item, {plan, said}) {
    const result = await savePlan(item.id, plan);
    const undo = async () => {
      const back = await savePlan(item.id, planOf(item));
      await load(back.message, back.ok ? {id: item.id, text: 'Wieder wie vorher.'} : null);
    };
    const stopped = result.result.stopped_run ? ' Der laufende Durchgang ist beendet.' : '';
    await load(result.message, result.ok ? {id: item.id, text: said + stopped, undo} : null);
  }

  const historyOpen = new Set();
  function row(item) {
    const icon = item.kind === REPLY ? '↩' : (item.sites || []).length ? '◉' : item.research === 'deep' ? '◎' : '↻';
    const elsewhere = item.timezone && item.timezone !== deviceZone() ? ` (Zeit in ${cityOf(item.timezone)})` : '';
    const entry = card(icon, item.title, [item.when + elsewhere, costWord(item.cost_month)].filter(Boolean).join(' · '), `plan:${item.id}`);
    entry.classList.add('myai-schedule-entry');
    const info = details(entry);
    entry.dataset.scheduleId = item.id;
    const last = lastRun(item);
    const on = item.active && !item.paused_until;
    const over = !item.active && !item.can_resume;
    group(entry, {on, over, running: item.running, blocked: blocked(item), lastState: item.last_state});
    if (!over) {
      stateSwitch(entry, item.title, on, async on => {
        const result = await call(`/${encodeURIComponent(item.id)}`, {method: 'PATCH',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify({active: on})});
        const paused = result.result.stopped_run ? `${PAUSED_NOTE} Der laufende Durchgang ist beendet.` : PAUSED_NOTE;
        await load(result.message, result.ok ? {id: item.id, text: on ? RUNS_NOTE : paused} : null);
      }, {waiting: blocked(item)});
    } else {
      stateText(entry, item.running ? 'Läuft gerade' : last ? last.word : item.done ? 'Erledigt' : 'Vorbei');
    }
    // How it went stays in sight: a one-time task that failed must not look done.
    if (item.running) {
      const line = node('p', 'myai-auto-last', 'Läuft gerade …');
      line.setAttribute('role', 'status');
      entry.append(line);
    } else if (last) {
      const line = node('p', 'myai-auto-last');
      if (last.tone) line.classList.add(`is-${last.tone}`);
      line.append(node('strong', '', last.word), ` · ${[when(item.last_run), last.why].filter(Boolean).join(' · ')}`);
      entry.append(line);
    }
    if (item.paused_until) {
      entry.append(node('p', 'myai-auto-until', `Pausiert bis ${germanDate(item.paused_until)}. Dann läuft es von selbst weiter.`));
    }
    // What is missing stays in sight: it is what the person can do something about. A mere gap waits in the details.
    for (const problem of item.problems || []) {
      if (last?.why && problem.text.startsWith(last.why)) continue;  // the last run already says so in its line
      (problem.blocks ? entry : info).append(node('p', 'myai-auto-lack', problem.text));
    }
    const solution = solutionOf(item);
    const solving = solution ? [button(solution[1], 'myai-auto-solve', async () => solve(solution[0], item))] : [];
    // A mere gap waits in the details, and so does its button.
    const gap = solution && !blocked(item) && (item.problems || []).some(problem => problem.solution === solution[0]);
    if (gap) info.append(...solving);
    const box = choices.mailboxes.find(entry => entry.id === item.mailbox_id);
    info.append(node('p', 'myai-auto-how', sentence({...item, mailbox_label: box?.label || ''}, name, state.personal)));
    if (item.kind === TASK && item.request) info.append(node('p', 'myai-schedule-what', item.request));
    const extra = [item.skill && `Arbeitsweise: ${skillTitle(item.skill)}`, item.instruction && 'mit eigenen Wünschen'].filter(Boolean);
    if (extra.length) info.append(node('p', 'myai-auto-extra', extra.join(' · ')));
    if (item.next_runs?.length && !state.allPaused) {
      info.append(node('p', 'myai-schedule-meta', `${datesLabel(item.next_runs)}: ${nextDates(item.next_runs)}${elsewhere}`));
    }
    const free = item.kind === REPLY ? FREE_REPLY : modelLine(item.model);
    if (free) info.append(node('p', 'myai-schedule-meta myai-auto-model', free));
    if (!over) info.append(node('p', 'myai-schedule-meta myai-auto-device', deviceLine(state.background, name, ANDROID)));
    const cost = automationCost(item.cost_month);
    const month = over ? '' : monthLine(item);
    if (month) info.append(node('p', 'myai-schedule-meta myai-auto-month', month));
    if (cost) info.append(node('p', 'myai-schedule-meta myai-auto-cost', cost));
    const easier = over ? [] : suggestions(item);
    if (easier.length) {
      const line = node('div', 'myai-auto-easier');
      line.append(...easier.map(change => button(change.label, 'myai-auto-link', () => adjust(item, change))));
      info.append(line);
    }
    info.append(historyPart({open: historyOpen.has(item.id), zone: item.timezone, read: () => runsOf(item),
      toggled: open => historyOpen[open ? 'add' : 'delete'](item.id)}));
    if (!over) info.append(...checkPart(item));
    const actions = node('div', 'myai-schedule-actions');
    const alsoLater = item.repeat === 'once' && item.active;
    actions.append(...(gap ? [] : solving), item.running ? button('Diesen Lauf stoppen', 'myai-schedule-stop', async () => load(await stopRun(item)))
      : button(alsoLater ? 'Zusätzlich jetzt ausführen' : 'Jetzt ausführen', 'myai-schedule-run', async () => load(await runNow(item))));
    const more = [['Bearbeiten', 'myai-schedule-edit', async () => openEditor(item, 'Automation bearbeiten')]];
    if (item.document_id && item.output !== 'chat' && openDocument) {
      more.push(['Dokument öffnen', 'myai-schedule-document', () => openDocument(item.document_id)]);
    }
    if (item.session_id && openChat) more.push(['Chat öffnen', 'myai-schedule-open', () => openChat(item.session_id)]);
    if (!over && item.repeat !== 'once') {
      more.push([item.paused_until ? 'Pause ändern …' : 'Pause bis …', 'myai-schedule-pause', () => {
        entry.querySelector('.myai-auto-pause-form')?.remove();
        pausing.set(item.id, item.paused_until || '');
        entry.append(pauseForm(item));
        entry.querySelector('[name=until]').focus();
      }]);
    }
    more.push(['Löschen', 'myai-schedule-delete', () => remove(item)]);
    entry.querySelector('.myai-auto-head').append(moreMenu(item.title, more));
    entry.append(actions);
    if (pausing.has(item.id)) entry.append(pauseForm(item));
    return entry;
  }

  // AU2: a mail rule is a card like the others: a switch, when it last looked, the rest under „⋯“.
  function ruleRow(rule) {
    const what = [rule.draft && 'Antwortentwurf vorbereiten', rule.task && 'Aufgabe anlegen', rule.calendar && 'Frist in den Kalender']
      .filter(Boolean).join(', ') || 'nur beobachten';
    const title = `Mail von ${rule.sender}`;
    // KS2: the mail rules count together; with several rules the card says so.
    const mailCost = costWord(state.monthCosts?.mail);
    const shared = mailCost && state.rulesShown > 1 ? `Mailregeln zusammen ${mailCost}` : mailCost;
    const entry = card('⇢', title, [rule.account_name, shared].filter(Boolean).join(' · '), `rule:${rule.id}`);
    entry.classList.add('myai-auto-mailrule');
    const info = details(entry);
    entry.dataset.ruleId = rule.id;
    stateSwitch(entry, title, rule.enabled, async on => {
      const response = await fetchImpl(`/api/myai/mail/accounts/${encodeURIComponent(rule.account_id)}/workflows/${encodeURIComponent(rule.id)}`,
        {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: on})}).catch(() => null);
      const message = !response ? 'Das ging nicht.' : response.ok ? '' : await detail(response);
      await load(message, response?.ok ? {id: rule.id, text: on ? RUNS_NOTE : PAUSED_NOTE} : null);
    }, {waiting: Boolean(rule.reading_off || rule.error)});
    group(entry, {on: rule.enabled, blocked: Boolean(rule.reading_off || rule.error)});
    info.append(node('p', 'myai-schedule-what', `Wenn eine Mail kommt: ${what}.`));
    if (rule.last_check) info.append(node('p', 'myai-schedule-meta', `Zuletzt nachgesehen: ${when(rule.last_check)}`));
    if (rule.error) entry.append(node('p', 'myai-schedule-meta', rule.error));
    entry.querySelector('.myai-auto-head').append(moreMenu(title,
      [['Im Postfach ändern', 'myai-auto-rule-open', async () => openMailRules?.(rule.account_id)]]));
    return entry;
  }

  // Abwesenheit: a card like the others; its count says how many answers went out. It lives on this device only.
  function awayRow(item) {
    const count = item.sent === 1 ? '1 Antwort geschickt' : `${item.sent || 0} Antworten geschickt`;
    const range = `${awayMoment(item.start)} – ${awayMoment(item.end)}`;
    const entry = card('✈', 'Abwesenheit', [range, count].join(' · '), `away:${item.id}`);
    entry.classList.add('myai-auto-away');
    entry.dataset.ruleId = item.id;
    const info = details(entry);
    group(entry, {on: item.enabled, over: item.over, blocked: Boolean(item.error)});
    if (item.over) {
      stateText(entry, 'Vorbei');
    } else {
      stateSwitch(entry, 'Abwesenheit', item.enabled, async on => {
        const result = await away.call(`/${encodeURIComponent(item.id)}`, 'PATCH', {enabled: on});
        await load(result.message, result.ok ? {id: item.id, text: on ? RUNS_NOTE : PAUSED_NOTE} : null);
      }, {waiting: Boolean(item.enabled && item.error)});
    }
    info.append(node('p', 'myai-auto-how', `${name} beantwortet neue Mails an ${item.account_name} in diesem Zeitraum `
      + 'selbst mit diesem Text. Jeder Absender bekommt ihn höchstens einmal.'));
    info.append(node('p', 'myai-schedule-what', item.text));
    info.append(node('p', 'myai-schedule-meta', `Läuft nur auf diesem Gerät, solange ${name} hier an ist.`));
    if (item.error) entry.append(node('p', 'myai-schedule-meta', item.error));
    entry.querySelector('.myai-auto-head').append(moreMenu('Abwesenheit', [['Bearbeiten', 'myai-away-edit', async () => away.open(item)],
      ['Löschen', 'myai-schedule-delete', () => away.remove(item)]]));
    return entry;
  }

  // AU3: „Automatisch lernen“ runs by itself and may cost, so it is a card here too. Switching it on and off is
  // the same as under Einstellungen → Modelle (role `upkeep`), where it stays.
  function learnRow(role) {
    const on = Boolean(role);
    const entry = card('✦', LEARN_NAME, ['Hält „Über dich“ und die Projektblätter aktuell', costWord(state.monthCosts?.learn)]
      .filter(Boolean).join(' · '), 'learn');
    entry.classList.add('myai-auto-learn');
    const box = stateSwitch(entry, LEARN_NAME, on, async wanted => {
      if (wanted) {
        // Which model learns is the person's choice: the same small form as in „Über dich“.
        box.checked = false;
        box.disabled = state.allPaused;
        entry.querySelector('.myai-learn')?.remove();
        const chooser = learnChooser({where: 'automations', onDone: async done => {
          chooser.remove();
          if (done) await load('', {id: 'learn', text: RUNS_NOTE});
        }});
        entry.append(chooser);
        return;
      }
      const response = await fetchImpl('/api/myai/assistant/model-roles', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({roles: {upkeep: null}})}).catch(() => null);
      if (response?.ok) window.dispatchEvent(new CustomEvent('myai:model-roles-changed'));
      await load(!response ? 'Das ging nicht.' : response.ok ? '' : await detail(response),
        response?.ok ? {id: 'learn', text: PAUSED_NOTE} : null);
    });
    entry.dataset.ruleId = 'learn';
    group(entry, {on, blocked: on && !role.ready});
    if (on) {
      const provider = choices.allProviders.find(item => item.provider === role.provider);
      details(entry).append(node('p', 'myai-schedule-meta', `Modell: ${modelDisplayName(role.model)}${provider ? ` (${provider.label})` : ''}`));
      if (!role.ready) details(entry).append(node('p', 'myai-schedule-meta', 'Dieses Modell ist nicht mehr verfügbar. Bitte unter Einstellungen → Modelle neu wählen.'));
    }
    return entry;
  }

  // A scheduled run of a Vorhaben (add-on ``runs``, myai/package_runs.py): a card like the others, in the add-on's own words;
  // the run and what it found live in the add-on's own tab, which „Öffnen“ shows. A run the person cannot switch on here
  // (its price or choice is made on the add-on's page) is only listed while it is on, and can only be switched off.
  const RHYTHMS = {tag: ['Täglich', 'jeden Tag'], woche: ['Jede Woche', 'jede Woche']};
  function dayText(text) {
    const found = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text || '');
    if (!found) return '';
    const year = Number(found[1]) === new Date().getFullYear() ? '' : found[1];
    return `${Number(found[3])}.${Number(found[2])}.${year}`;
  }
  function checkRow(item) {
    const title = `${item.title} – ${item.name}`;
    const key = `run:${item.run}:${item.package}:${item.project}`;
    const rhythm = RHYTHMS[item.rhythmus] || RHYTHMS.woche;
    const last = dayText(item.zuletzt);
    const entry = card(item.schalten ? '✓' : '↗', title,
      `${rhythm[0]} · ${last ? `Zuletzt ${item.done} am ${last}` : `Noch nicht ${item.done}`}`, key);
    entry.classList.add('myai-auto-check');
    entry.dataset.ruleId = key;
    if (item.schalten) group(entry, {on: item.an});
    const address = `/api/myai/extensions/${encodeURIComponent(item.package)}/projects/${encodeURIComponent(item.project)}`
      + `/runs/${encodeURIComponent(item.run)}/schalten`;
    stateSwitch(entry, title, item.an, async on => {
      const input = {an: on, ...(item.rhythmen.length > 1 ? {rhythmus: item.rhythmus || 'woche'} : {})};
      const response = await fetchImpl(address, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({version: item.version, input})}).catch(() => null);
      await load(!response ? 'Das ging nicht.' : response.ok ? '' : await detail(response),
        response?.ok ? {id: key, text: on ? RUNS_NOTE : PAUSED_NOTE} : null);
    });
    if (item.grund) entry.append(node('p', 'myai-schedule-meta myai-auto-why', item.grund));
    details(entry).append(node('p', 'myai-auto-how', `${name} ${item.how.replace('{rhythmus}', rhythm[1])}`
      + (item.schalten ? '' : ` Wieder einschalten kannst du es auf der Seite „${item.page}“.`)));
    const actions = node('div', 'myai-schedule-actions');
    actions.append(button('Öffnen', 'myai-check-open', async () => {
      try {
        await openPackageTab(item.package, item.project);
        window.myaiAutomationsArea?.close();
      } catch (failure) {
        status.textContent = failure.message || 'Das ging nicht.';
      }
    }));
    entry.append(actions);
    return entry;
  }
  return {row, ruleRow, awayRow, learnRow, checkRow};
}
