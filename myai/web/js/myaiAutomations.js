// Automationen (U3): one place for everything MyAI does by itself. Plain
// cards for the morning briefing, planned requests, follow-ups and mail
// rules; a new automation starts from a template (simpler than n8n).
//
// U3b: for someone who does not know what an automation is.
// A new automation is set up in five plain steps: what, where to look, how
// the result looks, when, and where the result goes with or without a notice.
// One sentence under the steps always says what will happen.
//
// This file puts the parts together; the parts live in myaiAutomations*.js next to it: Basics (words and helpers),
// Plan (templates and sentences), Markup, Editor (the form with Sites and Mails), Away (Abwesenheit), Card and Rows
// (the list), Limits (spending cap, quiet hours), Server (calls) and Feedback (under a result).
import { assistantName } from './myaiName.js?v=20261223v51';
import { about } from './myaiCosts.js?v=20261223v51';
import { open as openSettings } from './settings.js?v=20261223v51';
import { filterChoices, groupOf, pageParts, pauseWords } from './myaiAutomationState.js?v=20261222v1';
import { API, CHECKS, PAUSE, REPLY, detail, node, skillTitle } from './myaiAutomationsBasics.js?v=20261223v51';
import { PRESETS, TEMPLATES, watchPlan } from './myaiAutomationsPlan.js?v=20261223v51';
import { markup } from './myaiAutomationsMarkup.js?v=20261223v51';
import { createServer, createChoices } from './myaiAutomationsServer.js?v=20261223v51';
import { createEditor } from './myaiAutomationsEditor.js?v=20261223v51';
import { AWAY, MAIL_TEMPLATES, createAway } from './myaiAutomationsAway.js?v=20261223v51';
import { button, flash, createCards } from './myaiAutomationsCard.js?v=20261223v51';
import { createLimits } from './myaiAutomationsLimits.js?v=20261223v51';
import { createRows } from './myaiAutomationsRows.js?v=20261223v51';
import { WATCH, createWatch } from './myaiAutomationsWatch.js?v=20261223v51';
import { mountAutomationFeedback } from './myaiAutomationsFeedback.js?v=20261223v51';

export { PAUSED_NOTE } from './myaiAutomationsBasics.js?v=20261223v51';
export { awayMoment, awayText, takeMailReturn } from './myaiAutomationsAway.js?v=20261223v51';
export { promisesSending, sentence } from './myaiAutomationsPlan.js?v=20261223v51';
export { mountAutomationFeedback } from './myaiAutomationsFeedback.js?v=20261223v51';

export function initMyaiSchedules(panel, {
  fetchImpl = (...args) => fetch(...args), openChat = null, openDocument = null, briefing = null, openBriefing = null,
  openMailRules = null, connectMail = null,
} = {}) {
  if (!panel) return null;
  const name = assistantName();
  const safe = name.replace(/[&<>"']/g, char => `&#${char.charCodeAt(0)};`);
  panel.innerHTML = markup(safe);
  const list = panel.querySelector('#myai-schedule-list');
  const status = panel.querySelector('#myai-schedule-status');
  const form = panel.querySelector('#myai-schedule-form');
  const templates = panel.querySelector('#myai-auto-templates');
  const away = panel.querySelector('#myai-away-form');
  const needMail = panel.querySelector('#myai-auto-need-mail');
  const addButton = panel.querySelector('#myai-auto-new');
  // What more than one part reads or writes: what of the person goes along with every run (as the server says),
  // the pause, and this month's costs.
  // notices: this computer can show a notice; background: how MyAI runs here (B3/B24), both as the server says.
  const state = {personal: [], allPaused: false, pauseUnknown: false, otherDevices: false, monthCosts: null, rulesShown: 0,
    notices: null, background: null};
  const server = createServer(fetchImpl);
  const {quietJson} = server;
  const choices = createChoices(quietJson);
  const kit = createCards({panel, state});
  const editor = createEditor({form, templates, addButton, name, state, choices: choices.data, server, closeEditor, load});
  const awayForm = createAway({away, needMail, templates, addButton, name, fetchImpl, quietJson, closeEditor, load, connectMail});
  const limits = createLimits({panel, server, load});
  // The button on a card that lacks something leads to the place where it is set, nothing is changed on the way.
  function solve(what, item) {
    if (what === 'budget') return limits.editBudget();
    if (what === 'chat') return openChat?.(item.session_id);
    if (what === 'edit_mailbox') {
      return item.kind === REPLY ? editor.openEditor(item, 'Automation bearbeiten', 'what', 'reply_mailbox')
        : editor.openEditor(item, 'Automation bearbeiten', 'sources', 'mailbox_id');
    }
    if (what === 'edit_document') return editor.openEditor(item, 'Automation bearbeiten', 'deliver', 'document');
    if (what.startsWith('edit_')) return editor.openEditor(item, 'Automation bearbeiten', what === 'edit_skill' ? 'sources' : 'deliver');
    if (what === 'mail') return connectMail?.();
    window.myaiAutomationsArea?.close();
    if (what === 'persona') return window.dispatchEvent(new CustomEvent('myai:open-personas', {detail: {}}));
    return openSettings({rights: 'protocol', search: 'search', model: 'ai'}[what]);
  }
  const {row, ruleRow, awayRow, learnRow, checkRow} = createRows({name, state, kit, server, away: awayForm,
    choices: choices.data, fetchImpl, status, openEditor: editor.openEditor, openChat, openDocument, openMailRules, solve, load});
  // Ein Fund öffnet seine Mail; ohne Mail führt der Knopf zu den Rechten.
  const watcher = createWatch({state, kit, fetchImpl, connectMail, load, openMail: async (account, message) => {
    window.myaiAutomationsArea?.close();
    if (!account) return openSettings('protocol');
    return (await import('./myaiWorkspaceOnboarding.js?v=20261224v56')).openManagedMailSource(account, message);
  }});

  for (const template of TEMPLATES) {
    const entry = node('button', 'myai-auto-template');
    entry.type = 'button';
    entry.dataset.template = template.key;
    if (template.key === 'mail') entry.id = 'myai-demo-mail-rules';
    entry.append(node('span', 'myai-auto-icon', template.icon), node('strong', '', template.title), node('span', '', template.text));
    entry.querySelector('.myai-auto-icon').setAttribute('aria-hidden', 'true');
    entry.addEventListener('click', () => chooseTemplate(template.key));
    panel.querySelector('.myai-auto-template-grid').append(entry);
  }

  function closeEditor() {
    editor.close();
    awayForm.close();
    needMail.hidden = true;
  }

  async function chooseTemplate(key) {
    if (key === 'briefing') {
      templates.hidden = true;
      addButton.setAttribute('aria-expanded', 'false');
      openBriefing?.();
      return;
    }
    if (MAIL_TEMPLATES.includes(key)) {
      // AB1: without a mailbox nothing opens wordlessly: one sentence and „Postfach verbinden“, then back here.
      const accounts = (await quietJson('/api/myai/mail/accounts', null))?.accounts;
      if (Array.isArray(accounts) && !accounts.length) {
        closeEditor();
        templates.hidden = true;
        addButton.setAttribute('aria-expanded', 'false');
        needMail.dataset.template = key;
        needMail.hidden = false;
        needMail.querySelector('[data-need-connect]').focus();
        return;
      }
      if (key === 'mail') {
        openMailRules?.();
        return;
      }
      await awayForm.open(null, accounts || []);
      return;
    }
    editor.openEditor({...PRESETS[key]}, TEMPLATES.find(item => item.key === key).title);
  }

  form.querySelector('[data-send-away]').addEventListener('click', () => void chooseTemplate('away'));
  addButton.addEventListener('click', () => {
    const show = templates.hidden;
    templates.hidden = !show;
    addButton.setAttribute('aria-expanded', String(show));
    if (show) closeEditor();
  });

  // „Alle anhalten“ / „Alle fortsetzen“ (AU1): the state lives on the server; the planners check it. Paket P: it holds
  // on every paired device of the account; the note names the devices only when there is another one.
  const pauseAll = panel.querySelector('#myai-auto-pause-all');
  const pausedBox = panel.querySelector('#myai-auto-paused');
  const pauseUnknownBox = panel.querySelector('#myai-auto-pause-unknown');
  function showPause() {
    pauseAll.hidden = state.allPaused || state.pauseUnknown;
    pausedBox.hidden = !state.allPaused || state.pauseUnknown;
    const [where, more] = pauseWords(state.otherDevices);
    pausedBox.querySelector('[data-paused-where]').textContent = where;
    pausedBox.querySelector('[data-paused-more]').textContent = more;
    pauseUnknownBox.hidden = !state.pauseUnknown;
    window.dispatchEvent(new CustomEvent('myai:automations-paused', {detail: {paused: state.pauseUnknown ? null : state.allPaused}}));
  }
  panel.querySelector('#myai-auto-pause-retry').addEventListener('click', () => void load());
  async function setAllPaused(paused) {
    const response = await fetchImpl(PAUSE, {method: 'PUT', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({paused})}).catch(() => null);
    if (!response?.ok) {
      await load(response ? await detail(response) : 'Das ging nicht.');
      return;
    }
    await load(paused ? '' : `${state.otherDevices ? 'Hier läuft alles' : 'Alles läuft'} wieder wie vorher. Termine aus der Pause werden nicht nachgeholt, Mails und die Prüfungen schon.`
      + (state.otherDevices ? ' Deine anderen Geräte folgen beim nächsten Verbinden.' : ''));
    (paused ? panel.querySelector('#myai-auto-resume-all') : pauseAll).focus();
  }
  pauseAll.addEventListener('click', () => void setAllPaused(true));
  panel.querySelector('#myai-auto-resume-all').addEventListener('click', () => void setAllPaused(false));

  // KS1: what the automations cost together this month, and the way to all costs.
  const costs = panel.querySelector('#myai-auto-costs');
  function showCosts(data) {
    const plans = data?.device?.automations;
    const requests = Number.isInteger(plans?.answers) ? plans.answers : 0;
    const unknown = Math.min(Number.isInteger(plans?.unknown) ? plans.unknown : 0, requests);
    costs.hidden = !data;
    costs.querySelector('span').textContent = !requests ? 'Automationen haben diesen Monat nichts gekostet.'
      : unknown === requests ? 'Was Automationen diesen Monat gekostet haben, nennt der Anbieter nicht.'
      : `Automationen zusammen diesen Monat ${about(plans.usd || 0)}${unknown ? '; bei manchen Anfragen nennt der Anbieter keinen Preis' : ''}.`;
  }
  panel.querySelector('#myai-auto-costs-open').addEventListener('click', () => {
    window.myaiAutomationsArea?.close();
    openSettings('ai');
    // The tab's own click also loads the numbers (myaiCosts.js).
    document.querySelector('#settings-modal [data-settings-tab="ai"]')?.click();
    document.querySelector('#myai-settings-costs')?.scrollIntoView({block: 'start'});
  });

  // „Alle / Braucht dich / Aktiv / Angehalten / Erledigt“ above the list. kept: the card just switched stays in sight
  // with its word, also when it now belongs to another group.
  const filterBar = panel.querySelector('#myai-auto-filter');
  let shownGroup = 'all';
  function showFilter(kept = '') {
    const slot = briefing?.closest('#myai-schedule-list > li');
    // Its own module (myaiDemo.js) keeps the briefing's switch; „Alle anhalten“ is already in it.
    if (slot) slot.dataset.group = groupOf({on: briefing.querySelector('.myai-schedule-toggle')?.checked});
    const cards = [...list.children].filter(card => card.dataset.group);
    const {chosen, choices} = filterChoices(state.pauseUnknown ? [] : cards.map(card => card.dataset.group), shownGroup);
    shownGroup = chosen;
    for (const card of cards) {
      card.hidden = chosen !== 'all' && card.dataset.group !== chosen && (card.dataset.scheduleId || card.dataset.ruleId) !== kept;
    }
    for (const offer of list.querySelectorAll('[data-offer]')) offer.hidden = chosen !== 'all';
    const focused = filterBar.contains(document.activeElement);
    filterBar.hidden = !choices.length;
    filterBar.replaceChildren(...choices.map(({key, label, count}) => {
      const choice = node('button', 'myai-auto-filter-choice', label);
      choice.type = 'button';
      choice.dataset.group = key;
      choice.setAttribute('aria-pressed', String(key === chosen));
      choice.append(' ', node('span', 'myai-auto-filter-count', String(count)));
      choice.addEventListener('click', () => {
        shownGroup = key;
        showFilter();
      });
      return choice;
    }));
    if (focused) filterBar.querySelector('[aria-pressed=true]')?.focus();
  }
  // It writes its word on every change.
  const briefingWord = briefing?.querySelector('.myai-auto-state');
  if (briefingWord) new MutationObserver(() => showFilter()).observe(briefingWord, {childList: true});

  const parts = pageParts(fetchImpl);
  let shownRuns = '';
  const runsOf = items => JSON.stringify(items.map(item => [item.id, item.running, item.last_run, item.last_state]));
  // The list is read and drawn one after another: an older answer never covers a newer one. Whoever only wants the
  // current state joins the reading that is about to start.
  let reading = Promise.resolve();
  let waiting = null;
  function load(message = '', note = null) {
    const plain = !message && !note;
    if (plain && waiting) return waiting;
    const turn = reading.then(() => {
      if (waiting === turn) waiting = null;
      return draw(message, note);
    });
    reading = turn.catch(() => {});
    if (plain) waiting = turn;
    return turn;
  }
  async function draw(message, note) {
    parts.begin();
    const [plans, rules, pause, roles, spent, absent, checks, background, watch] = await Promise.all([parts.read('Automationen', API, {schedules: []}),
      parts.read('Mailregeln', '/api/myai/mail/rules', {rules: []}),
      quietJson(PAUSE, null), parts.read('„Automatisch lernen“', '/api/myai/assistant/model-roles', null),
      parts.read('Kosten', '/api/myai/assistant/costs', null), parts.read('Abwesenheit', AWAY, {away: []}),
      parts.read('Prüfungen', CHECKS, {items: []}), quietJson('/api/myai/assistant/background', null),
      parts.read('Aufpasser', WATCH, null), choices.load(),
      limits.refresh()]);
    const items = plans.schedules || [];
    state.personal = plans.personal || [];
    state.notices = typeof plans.notices === 'boolean' ? plans.notices : null;
    state.background = background;
    showBackground(background);
    editor.showSentence();  // opened before this was known
    shownRuns = runsOf(items);
    state.pauseUnknown = typeof pause?.paused !== 'boolean';
    state.allPaused = pause?.paused === true;
    state.otherDevices = pause?.other_devices === true;
    state.monthCosts = spent?.device || null;
    showPause();
    // A „⋯“ menu opened while the list was loading stays open on the fresh card.
    const opened = kit.openedCard();
    const reopen = opened && (opened.dataset.scheduleId || opened.dataset.ruleId);
    kit.closeMenu();
    const cards = items.map(row);
    state.rulesShown = (rules.rules || []).length;
    const ruleCards = [...(absent?.away || []).map(awayRow), ...(rules.rules || []).map(ruleRow)];
    const checkCards = (checks.items || []).map(checkRow);
    const learnCard = roles?.roles && 'upkeep' in roles.roles ? [learnRow(roles.roles.upkeep)] : [];
    const watchCard = watch ? [watcher.row(watch)] : [];
    const head = briefing ? [briefing] : [];
    list.replaceChildren(...head.map(element => {
      const wrapper = node('li', 'myai-auto-briefing-slot');
      wrapper.append(element);
      return wrapper;
    }), ...watchCard, ...cards, ...ruleCards, ...checkCards, ...learnCard, ...missingRow());
    const card = id => [...list.children].find(item => (item.dataset.scheduleId || item.dataset.ruleId) === id);
    if (reopen) card(reopen)?.querySelector('.myai-auto-more-button')?.click();
    showFilter(note?.id);
    const entry = note && card(note.id);
    if (entry) flash(entry, note.text, note.undo);
    showCosts(spent);
    // AU1: the sentence only for a really empty list; the Morgenbriefing counts as an automation.
    const some = head.length || watchCard.length || cards.length || ruleCards.length || checkCards.length || parts.missing();
    status.textContent = message || (note && !entry ? note.text : some ? '' : 'Noch keine Automationen. Leg mit „+ Neue Automation“ eine an.');
    // B19: a card that is gone (deleted) keeps its „Rückgängig“ above the list for a while.
    if (note?.undo && !entry) {
      const undo = button('Rückgängig', 'myai-auto-link', note.undo);
      status.append(' ', undo);
      setTimeout(() => undo.isConnected && status.replaceChildren(), 12000);
    }
    if (items.some(item => item.running)) watchRuns();
  }

  // A part that did not load says so and can be asked again; it never looks like „nothing there“.
  function missingRow() {
    const text = parts.missing();
    if (!text) return [];
    const entry = node('li', 'myai-auto-card myai-auto-missing');
    entry.append(node('p', '', text), button('Erneut versuchen', 'myai-auto-reload', () => load()));
    return [entry];
  }

  // While something runs, its card follows by itself; the list is only drawn anew when a run changed.
  let watching = null;
  function watchRuns() {
    clearTimeout(watching);
    watching = setTimeout(async () => {
      if (document.hidden || !panel.checkVisibility?.()) return;  // read again when it comes back to the front
      const items = (await quietJson(API, null))?.schedules;
      if (items && runsOf(items) !== shownRuns) await load();
      else watchRuns();
    }, 3000);
  }

  window.addEventListener('myai:automations-opened', () => {
    templates.hidden = true;
    addButton.setAttribute('aria-expanded', 'false');
    closeEditor();
    void load();
  });
  editor.start();
  void load();
  // A second window or a change elsewhere: the state is read again when this window comes back to the front.
  const refreshShown = () => {
    // A date being picked for a pause is not taken away; the list is read again afterwards.
    if (!document.hidden && panel.checkVisibility?.() && !list.querySelector('.myai-auto-pause-form')) void load();
  };
  window.addEventListener('focus', refreshShown);
  document.addEventListener('visibilitychange', refreshShown);
  // A6: "Als Automation einrichten" at a way of working (tab „Läuft, wenn ich es sage“).
  async function planSkill(skillName, title = '') {
    await choices.load();
    // Skill names are stored as slugs ("Seiten beobachten" is seiten-beobachten).
    const slug = value => String(value).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    const stored = choices.data.skills.find(skill => slug(skill) === slug(skillName)) || skillName;
    editor.openEditor({...PRESETS.skill, title: title || skillTitle(stored), skill: stored}, 'Arbeitsweise regelmäßig ausführen');
  }
  // A4: start at login and keep running without a window (installed desktop app).
  const background = panel.querySelector('#myai-auto-background');
  const backgroundToggle = panel.querySelector('#myai-auto-background-toggle');
  const backgroundStatus = panel.querySelector('#myai-auto-background-status');
  function showBackground(info) {
    background.hidden = !info?.available;
    if (!info?.available) return;
    backgroundToggle.checked = info.enabled;
    backgroundToggle.disabled = info.protected && !info.enabled;
    backgroundStatus.textContent = info.protected
      ? `Dein Profil hat ein ${name}-Passwort: ${name} läuft im Hintergrund weiter, solange du es geöffnet und entsperrt hast.`
      : info.background ? `${name} läuft gerade im Hintergrund.` : info.enabled ? 'Startet ab der nächsten Anmeldung im Hintergrund.' : '';
  }
  backgroundToggle.addEventListener('change', async () => {
    backgroundToggle.disabled = true;
    try {
      const response = await fetchImpl('/api/myai/assistant/background', {method: 'PUT',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: backgroundToggle.checked})});
      if (!response.ok) throw new Error(await detail(response));
      showBackground(state.background = await response.json());
    } catch (failure) {
      backgroundStatus.textContent = failure.message;
      backgroundToggle.checked = !backgroundToggle.checked;
      backgroundToggle.disabled = false;
    }
  });
  // A result kept in a document gets the same feedback above the text.
  let documentTurn = 0;
  window.addEventListener('myai:document-activated', async ({detail: opened}) => {
    const turn = ++documentTurn;
    document.querySelector('#myai-auto-document-feedback')?.remove();
    const items = (await quietJson(API, {schedules: []})).schedules || [];
    const item = items.find(entry => entry.document_id && entry.document_id === opened?.id && entry.output !== 'chat');
    if (!item) return;
    const feedbackState = await quietJson(`${API}/${encodeURIComponent(item.id)}/feedback`, null);
    const header = document.querySelector('#doc-editor-actions');
    if (turn !== documentTurn || !feedbackState?.message_id || !header) return;
    const slot = node('div', 'myai-auto-document-feedback');
    slot.id = 'myai-auto-document-feedback';
    slot.append(node('p', 'myai-auto-document-from', `Ergebnis der Automation „${item.title}“`));
    mountAutomationFeedback(slot, {scheduleId: item.id, title: item.title, messageId: feedbackState.message_id,
      feedback: feedbackState.feedback, fetchImpl, isActive: () => turn === documentTurn && slot.isConnected});
    header.after(slot);
  });
  // Start page (Ideen zum Antippen): a card opens the assistant at its template, e.g. „Webseite beobachten“.
  async function planTemplate(key) {
    if (!TEMPLATES.some(item => item.key === key)) return;
    await choices.load();
    chooseTemplate(key);
  }
  // B20: „Auf Änderungen achten“ at a document or a project (myai:watch-item): the form opens filled in, and only the
  // person's own click saves or starts it.
  async function watchItem(detail) {
    const plan = watchPlan(detail);
    if (!plan) return false;
    await choices.load();
    editor.openEditor(plan, 'Auf Änderungen achten');
    return true;
  }
  // B23: a click on an automation's notice shows its card (in any filter), with a short word; one that is gone says so.
  async function showSchedule(id) {
    closeEditor();
    templates.hidden = true;
    await load();
    const card = () => [...list.children].find(item => item.dataset.scheduleId === id);
    if (!card()) {
      status.textContent = 'Diese Automation gibt es nicht mehr.';
      return false;
    }
    shownGroup = 'all';
    await load('', {id, text: 'Zu dieser Automation kam die Mitteilung.'});
    card()?.scrollIntoView?.({block: 'center'});
    card()?.querySelector('.myai-auto-head button, .myai-auto-head [tabindex]')?.focus({preventScroll: true});
    return true;
  }
  // Phase 8B: optional step-based flow editor tucked calmly under „Weitere Möglichkeiten“.
  const advanced = panel.querySelector('#myai-auto-advanced');
  const flowButton = panel.querySelector('#myai-auto-open-flows');
  const flowBox = panel.querySelector('#myai-auto-flows');
  let flowEditor = null;
  let savedHidden = null;
  function showFlows(open) {
    if (open && !savedHidden) {
      savedHidden = new Map();
      for (const child of panel.children) {
        if (child !== flowBox) {
          savedHidden.set(child, child.hidden);
          child.hidden = true;
        }
      }
      flowBox.hidden = false;
    } else if (!open && savedHidden) {
      for (const [child, wasHidden] of savedHidden) child.hidden = wasHidden;
      savedHidden = null;
      flowBox.hidden = true;
    }
  }
  flowButton?.addEventListener('click', async () => {
    try {
      if (!flowEditor) {
        const {mountFlowEditor} = await import('./myaiFlowEditor.js?v=20261222v2');
        flowEditor = mountFlowEditor(flowBox, {
          fetchImpl,
          onBack: () => {
            showFlows(false);
            flowButton.focus();
          },
          onToast: text => {
            status.textContent = text;
          },
        });
      }
      showFlows(true);
      await flowEditor.load();
    } catch (failure) {
      showFlows(false);
      status.textContent = failure?.message || 'Abläufe konnten nicht geladen werden.';
    }
  });
  window.addEventListener('myai:automations-opened', () => {
    if (flowBox && !flowBox.hidden) showFlows(false);
    if (advanced) advanced.open = false;
  });
  return { load, openEditor: editor.openEditor, planSkill, planTemplate, watchItem, showSchedule };
}
