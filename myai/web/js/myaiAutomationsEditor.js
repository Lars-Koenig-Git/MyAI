// Automationen: the five-step form for a new or changed automation: steps, fields, the sentence under them, the
// estimate, reading the form into a plan, checking it and saving.
import { estimateOf } from './myaiCosts.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { cityOf, datesLabel, deviceLine, deviceZone, nextDates, noticeWords } from './myaiAutomationState.js?v=20261222v1';
import {
  ANDROID, API, DAYS, FREE_REPLY, MONTH_RULES, REPLY, TASK, WORKDAYS, isoDay, node, options, skillTitle, workdays,
} from './myaiAutomationsBasics.js?v=20261223v51';
import { STEPS, planOf, promisesSending, sentence, modelLine } from './myaiAutomationsPlan.js?v=20261223v51';
import { checkResult } from './myaiAutomationsCard.js?v=20261223v51';
import { createMails } from './myaiAutomationsMails.js?v=20261223v51';
import { createSites } from './myaiAutomationsSites.js?v=20261223v51';

export function createEditor({form, templates, addButton, name, state, choices, server, closeEditor, load}) {
  const {call, quietJson, runNow, checkForm, savePlan} = server;
  const days = form.querySelector('#myai-schedule-days');
  const steps = form.querySelector('.myai-auto-steps');
  const error = form.querySelector('.myai-auto-error');
  const field = key => form.elements[key];
  const checked = key => form.querySelector(`[name="${key}"]:checked`)?.value ?? '';
  const pick = (key, value) => {
    for (const radio of form.querySelectorAll(`[name="${key}"]`)) radio.checked = radio.value === value;
  };
  let kind = TASK;
  let editing = null;
  let before = null;  // the saved automation as it was when the form opened, for „Rückgängig“ after saving
  let step = 0;
  let chosenOnlyNew = false;
  let zone = deviceZone();  // an automation keeps the time zone it was made in, also when edited on a journey

  days.replaceChildren(...DAYS.map(([value, label]) => {
    const row = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.name = 'weekdays';
    box.value = value;
    row.append(box, label);
    return row;
  }));

  const sites = createSites(form, {field, error, changed: () => showFields()});
  const mails = createMails(form, {field, quietJson, changed: () => showFields()});

  // Steps --------------------------------------------------------------------

  const stepList = () => STEPS[kind];

  function showStep(index) {
    step = Math.max(0, Math.min(index, stepList().length - 1));
    const current = stepList()[step][0];
    for (const section of form.querySelectorAll('.myai-auto-step')) section.hidden = section.dataset.step !== current;
    steps.replaceChildren(...stepList().map(([key, label], position) => {
      const item = node('li');
      const button = node('button', 'myai-auto-step-button', `${position + 1}. ${label}`);
      button.type = 'button';
      button.dataset.goto = key;
      if (position === step) button.setAttribute('aria-current', 'step');
      button.addEventListener('click', () => {
        if (position <= step || !problem(position)) showStep(position);
      });
      item.append(button);
      return item;
    }));
    const last = step === stepList().length - 1;
    form.querySelector('[data-auto-back]').hidden = step === 0;
    form.querySelector('[data-auto-next]').hidden = last;
    form.querySelector('[data-auto-save]').hidden = !last && !editing;
    form.querySelector('[data-auto-check]').hidden = !last && !editing;
    showStarts();
    error.textContent = '';
  }

  // Starting right away: for a one-time task „once now“ and „as planned and now as well“ are two different things.
  function showStarts() {
    const last = step === stepList().length - 1;
    const once = kind === TASK && checked('when') === 'once';
    const both = form.querySelector('[data-auto-try]');
    form.querySelector('[data-auto-once]').hidden = !last || !once || Boolean(editing);
    both.hidden = !last;
    both.textContent = kind === REPLY ? 'Speichern und zusätzlich jetzt nachsehen'
      : once ? 'Speichern und zusätzlich jetzt ausführen' : 'Speichern und gleich ausprobieren';
  }

  function showFields() {
    // Which steps show is up to showStep; inside a step, fields follow the kind.
    for (const element of form.querySelectorAll('[data-kind]')) element.hidden = element.dataset.kind !== kind;
    const how = checked('when');
    const web = field('web').checked;
    form.querySelector('[data-web-options]').hidden = !web;
    form.querySelector('[data-sites]').hidden = !web || checked('web_scope') !== 'sites';
    // Thorough research reads only the web and starts without earlier results: own mails,
    // documents, the calendar and "Nur Neues" go without it.
    const own = [...form.querySelectorAll('[name="sources"]')];
    const deep = web && field('deep').checked;
    // Thorough research writes its report whatever it finds: no notice only for news or only when important.
    for (const value of ['new', 'important']) {
      const notice = form.querySelector(`[name="notify"][value="${value}"]`);
      if (deep && notice.checked) pick('notify', 'always');
      notice.disabled = deep;
    }
    const onlyNews = checked('notify') === 'new';
    const important = checked('notify') === 'important';
    field('deep').disabled = own.some(box => box.checked) || onlyNews || important || chosenOnlyNew;
    for (const box of own) box.disabled = deep;
    form.querySelector('[data-sources-hint]').textContent = deep
      ? 'Gründliche Recherche sucht nur im Web und vergleicht nicht mit dem letzten Mal. Für Mails, Dokumente, Kalender oder „Nur Neues“ bitte „Gründlich“ abwählen.'
      : web && field('deep').disabled ? '„Gründlich“ geht nicht zusammen mit Mails, Dokumenten, Kalender, „Nur Neues“ oder „Nur wenn wichtig“.'
        : !web && !own.some(box => box.checked) ? `Ohne Haken antwortet ${name} nur aus eigenem Wissen.` : '';
    form.querySelector('[data-skill-row]').hidden = !choices.skills.length && !field('skill').value;
    // A notice only for news needs "Nur Neues"; otherwise the person's own choice stays.
    field('only_new').checked = !deep && (onlyNews || chosenOnlyNew);
    field('only_new').disabled = onlyNews || deep;
    const reply = kind === REPLY;
    // B14: which mailbox, only where there is more than one (or one chosen earlier that is gone).
    const several = choices.mailboxes.length > 1;
    for (const row of form.querySelectorAll('[data-mailbox-row]')) {
      const select = row.querySelector('select');
      const mail = reply || form.querySelector('[name="sources"][value="mail"]').checked;
      row.hidden = row.dataset.kind !== kind || !mail || (!several && !select.value);
    }
    form.querySelector('[data-important-row]').hidden = !important;
    form.querySelector('[data-document-row]').hidden = checked('output') === 'chat';
    const quiet = checked('notify') === 'never';
    form.querySelector('[data-notice-hint]').hidden = quiet;
    const test = form.querySelector('[data-notice-test]');
    if (test) {
      // B9: a computer that can show no notice says so right away, instead of a button that cannot help.
      test.hidden = quiet || state.notices === false;
      if (state.notices === false && !quiet) form.querySelector('[data-notice-result]').textContent = noticeWords({shown: false}, name);
    }
    if (quiet) form.querySelector('[data-notice-result]').textContent = '';
    form.querySelector('[data-device-line]').textContent = deviceLine(state.background, name, ANDROID);
    form.querySelector('[data-days-row]').hidden = reply || !['weekly', 'hourly'].includes(how);
    form.querySelector('[data-days-label]').textContent = how === 'hourly'
      ? 'An welchen Tagen? Ohne Haken: jeden Tag.' : 'An welchen Tagen?';
    for (const row of form.querySelectorAll('[data-when-row]')) {
      row.hidden = reply ? row.dataset.whenRow !== 'once' : row.dataset.whenRow !== how;
    }
    form.querySelector('[data-month-hint]').textContent = !reply && how === 'monthly' && field('month_day').value.endsWith('workday')
      ? 'Arbeitstage sind Montag bis Freitag. Feiertage kennt die Automation nicht.' : '';
    form.querySelector('[data-date-label]').textContent = reply ? 'Bis wann?' : 'Datum';
    form.querySelector('[data-time-label]').textContent = how === 'hourly' && !reply ? 'von' : 'Uhrzeit';
    form.querySelector('[data-when-title]').textContent = reply
      ? 'Bis wann soll die Antwort da sein?' : `Wann soll ${name} das tun?`;
    const away = zone !== deviceZone();
    form.querySelector('[data-zone-hint]').hidden = !away;
    form.querySelector('[data-zone-hint] span').textContent = away ? `Die Uhrzeit gilt in ${cityOf(zone)}.` : '';
    form.querySelector('[data-zone-here]').textContent = `Auf ${cityOf(deviceZone())} umstellen`;
    showStarts();
    showSentence();
    void showEstimate();
    showLive();
    form.querySelector('[data-send-warning]').hidden = kind !== TASK
      || !promisesSending(`${field('request').value}\n${field('instruction').value}`);
  }

  function showSentence() {
    form.querySelector('#myai-auto-sentence').textContent = sentence(readForm(), name, state.personal);
  }

  // What one run will probably cost, with the model and the way of working chosen in the form.
  let estimateFor = null;
  async function showEstimate() {
    const hint = form.querySelector('[data-cost-hint]');
    if (kind === REPLY) {
      estimateFor = null;
      hint.textContent = FREE_REPLY;
      return;
    }
    const chosen = {provider: field('provider').value, persona: field('persona').value};
    const deep = field('deep').checked;
    const key = JSON.stringify([chosen, deep]);
    if (estimateFor === key) return;
    estimateFor = key;
    hint.textContent = '';
    const [model, text] = await Promise.all([
      quietJson(`${API}/model?${new URLSearchParams({...chosen, research: deep ? 'deep' : 'web'})}`, null),
      estimateOf('Jeder Lauf', {kind: 'automation', ...chosen, deep})]);
    if (estimateFor === key) hint.textContent = [modelLine(model), text].filter(Boolean).join(' ');
  }

  // While the form is filled in: the next times and what is still missing, from the same look as „Prüfen (ohne zu
  // starten)“. A changed form drops an open result; its hints take over again.
  const planToCheck = () => ({...body(), id: editing || ''});
  let liveFor = null;
  let liveWait = 0;
  function drawLive(answer) {
    const {next_runs: runs = [], problems = []} = answer?.result || {};
    form.querySelector('[data-auto-dates]').textContent = runs.length ? `${datesLabel(runs)}: ${nextDates(runs)}` : '';
    // What the server refuses would be refused when saving too; without a connection there is nothing to say yet.
    const texts = answer?.status === 422 ? [answer.message] : problems.map(problem => problem.text);
    const lacks = form.querySelector('[data-auto-lacks]');
    lacks.hidden = !texts.length;
    lacks.replaceChildren(...texts.map(text => node('p', '', text)));
  }
  function showLive() {
    const opened = form.querySelector('[data-auto-check-result]');
    if (opened.hasChildNodes()) {
      opened.replaceChildren();
      liveFor = null;
    }
    const plan = {...body(), title: '', request: '', instruction: ''};
    const key = JSON.stringify([editing, plan, Boolean(gap())]);
    if (liveFor === key) return;
    liveFor = key;
    clearTimeout(liveWait);
    if (form.hidden || gap()) {
      drawLive(null);
      return;
    }
    liveWait = setTimeout(async () => {
      const answer = await checkForm(planToCheck());
      if (liveFor === key) drawLive(answer);
    }, 300);
  }
  async function check() {
    if (field('site').value.trim() && !sites.add()) return;
    if (problem()) return;
    const start = form.querySelector('[data-auto-check]');
    start.disabled = true;
    clearTimeout(liveWait);
    const key = liveFor = JSON.stringify(body());
    const answer = await checkForm(planToCheck());
    start.disabled = false;
    if (liveFor !== key) return;  // changed meanwhile
    drawLive(null);
    form.querySelector('[data-auto-check-result]').replaceChildren(checkResult(answer));
  }

  form.querySelector('[data-zone-here]').addEventListener('click', () => { zone = deviceZone(); showFields(); });

  // Registered before the form's listeners, so the person's own tick is known when the form updates.
  field('only_new').addEventListener('change', () => { chosenOnlyNew = field('only_new').checked; });
  form.addEventListener('input', showFields);
  form.addEventListener('change', showFields);

  // Choices from the settings --------------------------------------------------

  // AU8: a readable model name as in the model menu („OpenRouter · Gemini 2.5 Flash“), not the provider's id.
  function providerName(id) {
    if (!id) return 'Hauptmodell';
    const provider = choices.providers.find(item => item.id === id);
    return provider ? `${provider.label}${provider.model ? ' · ' + modelDisplayName(provider.model) : ''}` : 'Modell fehlt';
  }

  function fillChoices(item) {
    options(field('provider'), [['', 'Hauptmodell (wie im Chat)'],
      ...choices.providers.map(provider => [provider.id, providerName(provider.id)])], item.provider || '');
    // AU8: own personalities and the chat's everyday styles.
    options(field('persona'), [['', `Keine – ${name} wie immer`],
      ...choices.templates.map(template => [template.id, template.name]),
      ...Object.entries(choices.styles).map(([key, value]) => [key, value.name])], item.persona || '');
    options(field('skill'), [['', 'Keine Arbeitsweise'], ...choices.skills.map(skill => [skill, skillTitle(skill)])], item.skill || '');
    const boxes = [['', 'Alle Postfächer'], ...choices.mailboxes.map(box => [box.id, box.label || 'Postfach'])];
    options(field('mailbox_id'), boxes, item.kind !== REPLY ? item.mailbox_id || '' : '');
    options(field('reply_mailbox'), boxes, item.kind === REPLY ? item.mailbox_id || '' : '');
    void fillDocuments(item);
  }

  // B15: the person's documents to choose from; the one the automation writes into stays chosen.
  let documentsTurn = 0;
  async function fillDocuments(item) {
    const turn = ++documentsTurn;
    const fresh = item.document_id ? 'Neues Dokument beginnen' : 'Neues Dokument anlegen';
    options(field('document'), [['new', fresh]], 'new');
    const found = await quietJson(`${API}/documents`, null);
    if (turn !== documentsTurn) return;
    const own = (found?.documents || []).map(doc => [doc.id, doc.title]);
    const chosen = item.document_id || 'new';
    // A document gone meanwhile is not offered: the next run makes a new one and says so.
    options(field('document'), [['new', fresh], ...own], own.some(([id]) => id === chosen) ? chosen : 'new');
    showSentence();
  }

  // Form <-> plan --------------------------------------------------------------

  function readForm() {
    const how = checked('when') || 'daily';
    const box = kind === REPLY ? field('reply_mailbox') : field('mailbox_id');
    const web = field('web').checked;
    const weekdays = how === 'workdays' ? WORKDAYS
      : ['weekly', 'hourly'].includes(how) ? [...days.querySelectorAll('input:checked')].map(box => box.value) : [];
    return {
      title: field('title').value.trim(),
      kind,
      request: field('request').value.trim(),
      sender: field('sender').value.trim(),
      mail: kind === REPLY ? mails.chosen() : null,
      repeat: kind === REPLY ? 'once' : how === 'workdays' ? 'weekly' : how,
      weekdays,
      date: field('date').value || null,
      time: field('time').value,
      every_hours: Number(field('every_hours').value) || 2,
      end_time: how === 'hourly' ? field('end_time').value : '',
      month_day: Number(field('month_day').value) || 0,
      month_rule: field('month_day').value in MONTH_RULES ? field('month_day').value : '',
      research: !web ? 'off' : field('deep').checked ? 'deep' : 'web',
      sites: web && checked('web_scope') === 'sites' ? [...sites.items()] : [],
      sources: [...form.querySelectorAll('[name="sources"]:checked')].map(box => box.value),
      skill: field('skill').value || '',
      style: checked('style'),
      only_new: field('only_new').checked,
      instruction: field('instruction').value.trim(),
      output: checked('output') || 'chat',
      notify: checked('notify') || 'always',
      important: checked('notify') === 'important' ? field('important').value.trim() : '',
      mailbox_id: box.value,
      mailbox_label: box.value ? box.selectedOptions[0]?.text || '' : '',
      document: field('document').value || 'new',
      provider: field('provider').value || '',
      persona: field('persona').value || '',
    };
  }

  function body() {
    const plan = readForm();
    const base = {title: plan.title || suggestedTitle(plan), kind, time: plan.time,
      timezone: zone};
    if (kind === REPLY) return {...base, sender: plan.sender, repeat: 'once', date: plan.date,
      mail_account: plan.mail?.account || '', mail_id: plan.mail?.id || '', mailbox_id: plan.mailbox_id};
    const rest = {...plan};
    delete rest.sender;
    delete rest.mail;
    delete rest.mailbox_label;
    if (plan.output === 'chat') rest.document = '';
    return {...rest, ...base, date: plan.repeat === 'once' ? plan.date : null,
      every_hours: plan.repeat === 'hourly' ? plan.every_hours : 0,
      month_day: plan.repeat === 'monthly' ? plan.month_day : 0,
      month_rule: plan.repeat === 'monthly' ? plan.month_rule : ''};
  }

  function suggestedTitle(plan) {
    if (kind === REPLY) return plan.sender ? `Antwort von ${plan.sender}` : '';
    const text = (plan.request || plan.skill || '').replace(/\s+/g, ' ').replace(/[?.!:]+$/, '').trim();
    return text.length > 48 ? `${text.slice(0, 47).replace(/\s+\S*$/, '')} …` : text;
  }

  // The first thing missing, as [step, element, message]; null when all is there.
  function gap(upTo = Infinity) {
    const plan = readForm();
    const order = stepList().map(([key]) => key);
    const checks = [
      ['what', kind === TASK && !plan.request && !plan.skill, field('request'), 'Bitte schreib, was passieren soll.'],
      ['what', kind === REPLY && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(plan.sender), field('sender'),
        'Bitte die vollständige Mailadresse angeben.'],
      ['sources', field('web').checked && checked('web_scope') === 'sites' && !plan.sites.length && !field('site').value.trim(),
        field('site'), 'Bitte mindestens eine Webseite eingeben und „Hinzufügen“ drücken.'],
      ['when', plan.repeat === 'weekly' && !plan.weekdays.length, days.querySelector('input'), 'Bitte mindestens einen Tag wählen.'],
      ['when', !plan.time, field('time'), 'Bitte eine Uhrzeit angeben.'],
      ['when', plan.repeat === 'once' && !plan.date, field('date'), 'Bitte ein Datum angeben.'],
      ['when', plan.repeat === 'hourly' && plan.end_time && plan.end_time <= plan.time, field('end_time'),
        'Die Endzeit muss nach der Startzeit liegen.'],
    ];
    for (const [key, failed, element, message] of checks) {
      const position = order.indexOf(key);
      if (failed && position >= 0 && position <= upTo) return [position, element, message];
    }
    return null;
  }

  // Goes to what is missing and says so; true when there was something.
  function problem(upTo) {
    const missing = gap(upTo);
    if (!missing) return false;
    const [position, element, message] = missing;
    showStep(position);
    error.textContent = message;
    element?.focus();
    return true;
  }

  // at: the step to begin with, for a change that starts at what is missing.
  // focus: the field to begin with there (e.g. „document“ for a full document).
  function openEditor(item, title, at = '', focus = '') {
    kind = item.kind || TASK;
    editing = item.id || null;
    before = item.id ? planOf(item) : null;
    zone = item.id && item.timezone ? item.timezone : deviceZone();
    mails.keep(item.mail || null);
    form.reset();
    const preset = item.label ? item : {};
    field('title').value = item.title || '';
    field('request').value = item.request || '';
    field('request').placeholder = preset.placeholder || 'z. B. Was steht diese Woche an?';
    form.querySelector('[data-request-label]').textContent = (preset.label || 'Was soll {name} tun?').replace('{name}', name);
    const hint = form.querySelector('[data-request-hint]');
    hint.textContent = item.hint || '';
    hint.hidden = !item.hint;
    field('sender').value = item.sender || '';
    mails.reset(kind === REPLY, item.sender);
    const repeat = item.repeat || 'daily';
    pick('when', repeat === 'weekly' && workdays(item.weekdays) ? 'workdays' : repeat);
    for (const box of days.querySelectorAll('input')) box.checked = (item.weekdays || []).includes(box.value);
    field('date').value = item.date || (kind === REPLY ? isoDay(2) : isoDay(1));
    field('time').value = item.time || '08:00';
    field('every_hours').value = String(item.every_hours || 2);
    field('end_time').value = item.end_time || (item.id && repeat === 'hourly' ? '' : '20:00');
    field('month_day').value = item.month_rule || String(item.month_day || 1);
    field('web').checked = (item.research || 'web') !== 'off';
    field('deep').checked = item.research === 'deep';
    sites.set(item.sites || []);
    pick('web_scope', sites.items().length || item.scope === 'sites' ? 'sites' : 'all');
    for (const box of form.querySelectorAll('[name="sources"]')) box.checked = (item.sources || []).includes(box.value);
    pick('style', item.style || '');
    field('only_new').checked = chosenOnlyNew = Boolean(item.only_new);
    field('instruction').value = item.instruction || '';
    pick('output', item.output || 'chat');
    pick('notify', item.notify || 'always');
    field('important').value = item.important || '';
    form.querySelector('[data-notice-result]').textContent = '';
    fillChoices(item);
    estimateFor = liveFor = null;
    if (!item.id && item.skill === '' && choices.skills.length && kind === TASK) field('skill').value = choices.skills[0];
    form.querySelector('.myai-auto-more').open = Boolean(item.provider || item.persona);
    const begin = Math.max(0, stepList().findIndex(([key]) => key === at));
    form.querySelector('#myai-auto-editor-title').textContent = title;
    templates.hidden = true;
    addButton.setAttribute('aria-expanded', 'false');
    form.hidden = false;
    showStep(begin);
    showFields();
    form.scrollIntoView?.({block: 'nearest'});
    const shown = form.querySelector('.myai-auto-step:not([hidden])');
    if (focus) shown.querySelector(`[name=${focus}]`)?.focus();
    else if (begin) shown.querySelector(at === 'deliver' ? '[name=provider]' : '[name=skill]').focus();
    else (kind === REPLY ? field('sender') : field('request')).focus();
  }

  function close() {
    form.hidden = true;
    editing = null;
    before = null;
    clearTimeout(liveWait);
    liveFor = null;
  }

  async function save({tryNow = false, onlyNow = false} = {}) {
    if (field('site').value.trim() && !sites.add()) return;
    if (problem()) return;
    const data = {...body(), ...(onlyNow ? {start: 'now'} : {})};
    const buttons = form.querySelectorAll('.myai-auto-form-actions button');
    for (const element of buttons) element.disabled = true;
    const path = editing ? `/${encodeURIComponent(editing)}` : '';
    const saved = await call(path, {method: editing ? 'PUT' : 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(data)});
    for (const element of buttons) element.disabled = false;
    if (!saved.ok) {
      error.textContent = saved.message;
      return;
    }
    let message = editing ? 'Gespeichert.' : `Automation „${data.title}“ angelegt.`;
    if (onlyNow) message = `„${data.title}“ läuft jetzt einmal. Danach ist nichts mehr geplant.`;
    if (saved.result.stopped_run) message += ' Der laufende Durchgang wurde dafür beendet.';
    if (tryNow && saved.result?.id) message = `${message} ${await runNow({...data, ...saved.result})}`;
    const [id, earlier] = [editing, before];
    closeEditor();
    if (!id) return load(message);
    // B19: a change takes one click to take back, the way it was saved.
    const undo = async () => {
      const back = await savePlan(id, earlier);
      await load(back.message, back.ok ? {id, text: 'Wieder wie vorher.'} : null);
    };
    return load('', {id, text: message, undo});
  }

  form.querySelector('[data-auto-cancel]').addEventListener('click', closeEditor);
  form.querySelector('[data-auto-back]').addEventListener('click', () => showStep(step - 1));
  form.querySelector('[data-auto-next]').addEventListener('click', () => {
    if (stepList()[step][0] === 'what' && !field('title').value.trim()) field('title').value = suggestedTitle(readForm());
    if (field('site').value.trim() && !sites.add()) return;
    if (!problem(step)) showStep(step + 1);
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    // Enter in a field of a new automation goes on to the next step instead of saving early.
    if (!editing && step < stepList().length - 1) form.querySelector('[data-auto-next]').click();
    else void save();
  });
  form.querySelector('[data-auto-check]').addEventListener('click', () => void check());
  const noticeTest = form.querySelector('[data-notice-test]');
  noticeTest?.addEventListener('click', async () => {
    const result = form.querySelector('[data-notice-result]');
    noticeTest.disabled = true;
    result.textContent = 'Mitteilung wird geschickt …';
    const answer = await call('/notice-test', {method: 'POST'});
    noticeTest.disabled = false;
    result.textContent = noticeWords(answer.ok ? answer.result : null, name);
  });
  form.querySelector('[data-auto-try]').addEventListener('click', () => void save({tryNow: true}));
  form.querySelector('[data-auto-once]').addEventListener('click', () => void save({onlyNow: true}));

  return {
    openEditor,
    close,
    showSentence,
    // The first look of the form, before anything is opened.
    start() {
      showStep(0);
      showFields();
    },
  };
}
