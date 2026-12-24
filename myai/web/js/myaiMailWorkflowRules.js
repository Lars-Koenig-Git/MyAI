// Mail rules (Mailregeln) with their results, and the check for new mails they act on.

import { androidMailForeground } from './myaiAndroidMail.js';
import { readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import { MAIL } from './myaiMailConnector.js?v=20261224v56';

let workflowCheck = null;

export function checkMailWorkflows(account = '', {abortOnHide = false, foreground = false} = {}) {
  if (workflowCheck) return Promise.resolve({busy:true});
  const params = new URLSearchParams({account_id:account, foreground:String(foreground)});
  const controller = abortOnHide ? new AbortController() : null;
  const request = {controller, promise:null};
  request.promise = fetch(`${MAIL}/workflows/check?${params}`, {
    method:'POST', credentials:'same-origin', ...(controller ? {signal:controller.signal} : {}),
  })
    .then(readCalendarResponse)
    .then(result => {
      if (controller?.signal.aborted) return result;
      if (result.processed) window.dispatchEvent(new Event('myai:mail-workflow-result'));
      return result;
    })
    .finally(() => { if (workflowCheck === request) workflowCheck = null; });
  workflowCheck = request;
  return request.promise;
}

export function abortAndroidWorkflowCheck() {
  workflowCheck?.controller?.abort();
}

export function managedMailWorkflows(panel, read, openMessage, showReadAccessRequired) {
  const menu = panel.querySelector('[data-mail-workflows]');
  const form = menu.querySelector('form');
  const status = menu.querySelector('[role="status"]');
  const rules = menu.querySelector('[data-workflow-rules]');
  const results = menu.querySelector('[data-workflow-results]');
  const newer = menu.querySelector('[data-workflow-newer]');
  const older = menu.querySelector('[data-workflow-older]');
  const copy = menu.querySelector('[data-workflow-copy]');
  const cancel = form.querySelector('[data-workflow-cancel-edit]');
  const submit = form.querySelector('button[type="submit"]');
  let path;
  let platform = 'desktop';
  let sequence = 0;
  let busy = false;
  let editing = '';
  let previousState = '';
  let pageTrail = [];
  let nextBefore = null;
  let loadingPage = false;
  const button = (label, action) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.textContent = label;
    item.addEventListener('click', action);
    return item;
  };
  const json = (method, value) => ({method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});

  function pageButtons() {
    newer.hidden = !pageTrail.length;
    older.hidden = !nextBefore;
    newer.disabled = older.disabled = loadingPage || busy;
  }

  async function load(trail = pageTrail) {
    const turn = ++sequence;
    const before = trail.at(-1);
    loadingPage = true;
    pageButtons();
    try {
      const query = before ? `?before=${encodeURIComponent(before)}` : '';
      const state = await read(`${path}/workflows${query}`);
      if (turn !== sequence || !menu.isConnected) return;
      pageTrail = trail;
      nextBefore = state.next_before || null;
      if (state.read_reconnect) showReadAccessRequired();
      const currentState = JSON.stringify([before, state]);
      if (currentState === previousState) return;
      previousState = currentState;
      rules.replaceChildren();
      results.replaceChildren();
      for (const rule of state.rules) {
        const line = document.createElement('li');
        const endpoint = `${path}/workflows/${encodeURIComponent(rule.id)}`;
        const actions = [rule.draft && 'Entwurf', rule.task && 'Aufgabe', rule.calendar && 'Kalenderfrist'].filter(Boolean);
        line.append(`${rule.sender} · ${actions.join(', ')} · ${rule.enabled ? 'aktiv' : 'pausiert'} `);
        if (rule.pending) line.append(` · ${rule.pending} vorgemerkt `);
        if (rule.background) line.append(' · Hintergrundprüfung ');
        if (rule.error) line.append(` · ${rule.error} `);
        line.append(
          button('Bearbeiten', () => {
            if (busy) return;
            editing = endpoint;
            form.elements.sender.value = rule.sender;
            form.elements.sender.readOnly = true;
            for (const key of ['draft', 'task', 'calendar', 'background']) form.elements[key].checked = rule[key];
            submit.textContent = 'Änderungen speichern';
            cancel.hidden = false;
            form.elements.draft.focus();
          }),
          button(rule.enabled ? 'Pausieren' : 'Fortsetzen', () =>
            void change(() => read(endpoint, json('PATCH', {enabled:!rule.enabled})))),
          button('Regel entfernen', async () => {
            if (await window.styledConfirm('Diese Regel entfernen? Bereits erstellte Inhalte bleiben erhalten.', {confirmText:'Entfernen'})) {
              await change(() => read(endpoint, {method:'DELETE'}));
            }
          }),
        );
        rules.append(line);
      }
      for (const item of state.results) {
        const details = document.createElement('details');
        const head = document.createElement('summary');
        head.textContent = [item.subject || '(Ohne Betreff)', item.status === 'failed' && 'Fehler',
          item.status === 'retrying' && 'Erneute Prüfung geplant',
          item.status === 'skipped' && 'Keine Aktion', item.draft && 'Entwurf',
          item.task && (item.task_proposed && !item.task_id ? 'Aufgabenvorschlag' : 'Aufgabe'),
          item.deadline && `Frist ${item.deadline}`].filter(Boolean).join(' · ');
        details.append(head, button('Mail öffnen', () => void openMessage(path, item.message_id, item.draft)));
        if (item.event_id) {
          const calendar = document.createElement('p');
          calendar.textContent = `Kalenderfrist ${item.deadline || ''} wurde im lokalen Kalender gespeichert.`;
          details.append(calendar);
        }
        if (item.draft) {
          const draft = document.createElement('pre');
          draft.textContent = item.draft;
          details.append(draft);
        }
        if (item.task) {
          const task = document.createElement('p');
          task.textContent = item.task;
          details.append(task);
          if (item.task_proposed && !item.task_id) {
            const quote = document.createElement('blockquote');
            quote.textContent = item.task_quote;
            const accept = `${path}/workflow-results/${encodeURIComponent(item.id)}/accept-task`;
            details.append(quote, button('Aufgabe anlegen', () =>
              void change(() => read(accept, {method:'POST'}), () => 'Aufgabe wurde angelegt.')));
          }
        }
        if (item.error) {
          const retry = `${path}/workflow-results/${encodeURIComponent(item.id)}/retry`;
          const error = document.createElement('p');
          error.textContent = item.error;
          details.append(error, button('Erneut einplanen', () => void change(() => read(retry, {method:'POST'}))));
        }
        results.append(details);
      }
    } catch (error) {
      if (turn === sequence) status.textContent = error.message;
    } finally {
      if (turn === sequence) {
        loadingPage = false;
        pageButtons();
      }
    }
  }

  older.addEventListener('click', () => {
    if (!older.disabled && path && nextBefore) void load([...pageTrail, nextBefore]);
  });
  newer.addEventListener('click', () => {
    if (!newer.disabled && path && pageTrail.length) void load(pageTrail.slice(0, -1));
  });

  async function change(operation, success) {
    if (busy || !path) return;
    const current = path;
    busy = true;
    pageButtons();
    form.querySelector('fieldset').disabled = true;
    status.textContent = 'Wird bearbeitet …';
    try {
      const value = await operation();
      if (current === path && menu.isConnected) {
        status.textContent = success?.(value) || '';
        await load();
      }
    } catch (error) {
      if (current === path) {
        status.textContent = error.name === 'AbortError' ? '' : error.message;
        if (error.mailReconnect === 'read') {
          showReadAccessRequired();
          await load();
        }
      }
    } finally {
      busy = false;
      pageButtons();
      form.querySelector('fieldset').disabled = false;
    }
  }

  const reset = () => {
    editing = '';
    form.reset();
    form.elements.sender.readOnly = false;
    submit.textContent = 'Regel aktivieren';
    cancel.hidden = true;
  };
  cancel.addEventListener('click', reset);
  form.addEventListener('submit', event => {
    event.preventDefault();
    const fields = new FormData(form);
    const actions = {draft:fields.has('draft'), task:fields.has('task'), calendar:fields.has('calendar'),
      background:fields.has('background')};
    const edit = editing;
    void change(() => edit ? read(edit, json('PATCH', actions))
      : read(`${path}/workflows`, json('POST', {sender:fields.get('sender'), ...actions})), () => {
      reset();
      return edit ? 'Regel gespeichert.' : 'Regel ist aktiv und gilt für neu eingegangene Nachrichten.';
    });
  });
  menu.querySelector('[data-workflow-check]').addEventListener('click', () => {
    if (platform === 'android' && !androidMailForeground(window, document)) {
      status.textContent = 'Die Android-Prüfung läuft nur, solange MyAI geöffnet und diese Seite im Vordergrund ist.';
      return;
    }
    void change(
      () => checkMailWorkflows(panel.querySelector('select[name="account"]').value, {abortOnHide:platform === 'android'}),
      result => result.busy ? 'Ein Postfach wird bereits geprüft.' : 'Die Prüfung ist abgeschlossen.');
  });
  const refresh = () => { if (path && menu.open && !loadingPage) void load(); };
  const refreshTimer = window.setInterval(() => {
    if (!busy && !editing && !document.hidden && document.body.dataset.myaiWorkspace === 'mail') refresh();
  }, 20000);
  window.addEventListener('myai:mail-workflow-result', refresh);
  panel.addEventListener('myai:mail-dispose', () => {
    window.removeEventListener('myai:mail-workflow-result', refresh);
    window.clearInterval(refreshTimer);
    ++sequence;
  }, {once:true});
  menu.addEventListener('toggle', refresh);
  return (accountPath, nextPlatform = platform) => {
    ++sequence;
    path = accountPath;
    previousState = '';
    pageTrail = [];
    nextBefore = null;
    loadingPage = false;
    pageButtons();
    platform = nextPlatform === 'android' ? 'android' : 'desktop';
    menu.hidden = !path;
    rules.replaceChildren();
    results.replaceChildren();
    status.textContent = '';
    // Technical details stay behind "Mehr erfahren".
    if (copy) copy.textContent = platform === 'android'
      ? 'MyAI prüft neue Mails in der geöffneten App. Mit Hintergrundprüfung läuft die Regel auch ohne sichtbare Mailseite, solange der lokale Dienst läuft. Das Mail-Modell (Standard: dein Chatmodell, wählbar unter Einstellungen → Modelle) schlägt Aufgaben vor. Eindeutige Fristen werden lokal gespeichert.'
      : 'Bei einer Regel mit Hintergrundfreigabe darf MyAI auch bei geschlossener Seite prüfen. Nach dem Beenden von MyAI übernimmt der Desktop-Zeitgeber unter Automationen → Zeitplan. Dafür braucht er ein unverschlüsseltes Profil. Das Mail-Modell (Standard: dein Chatmodell, wählbar unter Einstellungen → Modelle) erstellt Entwürfe und erkennt Aufgaben. Fristen landen im lokalen Kalender.';
    reset();
    refresh();
  };
}
