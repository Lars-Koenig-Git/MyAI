// Automationen: Abwesenheit (Paket C, myai/mail_away.py): a period, a fixed text, one approval; the server answers.
// Also the way back to Automationen after a mailbox was connected (AB1).
import { goToMailSignIn } from './myaiMailRights.js?v=20261209v6';
import { ANDROID, detail } from './myaiAutomationsBasics.js?v=20261223v51';

// AB1: an automation for mail without a mailbox first connects one; afterwards Automationen opens again at the
// template it came from (myaiAssistant.js listens for myai:mail-connected).
const MAIL_RETURN = 'myai.automation.after-mail';
export const MAIL_TEMPLATES = ['mail', 'away'];
export function rememberMailReturn(key) {
  try { window.sessionStorage.setItem(MAIL_RETURN, key); } catch (_) {}
}
export function takeMailReturn() {
  try {
    const key = window.sessionStorage.getItem(MAIL_RETURN) || '';
    window.sessionStorage.removeItem(MAIL_RETURN);
    return MAIL_TEMPLATES.includes(key) ? key : '';
  } catch (_) {
    return '';
  }
}

export const AWAY = '/api/myai/mail/away';
const AWAY_HOUR_LIMIT = 30;  // mail_away.HOUR_LIMIT
const localStamp = (day, time) => (day && time ? new Date(`${day}T${time}`) : null);
const twoDigits = value => String(value).padStart(2, '0');
const localDay = date => `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`;
const localTime = date => `${twoDigits(date.getHours())}:${twoDigits(date.getMinutes())}`;
export function awayMoment(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const options = {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'};
  if (date.getFullYear() !== new Date().getFullYear()) options.year = 'numeric';
  return date.toLocaleString('de-DE', options);
}
// The prefilled answer: the last day away, as people write it („bis einschließlich Mittwoch, 31. Dezember“).
export function awayText(end) {
  const last = end ? new Date(end.getTime() - 60000) : null;
  const until = last && !Number.isNaN(last.getTime())
    ? `bis einschließlich ${last.toLocaleDateString('de-DE', {weekday: 'long', day: 'numeric', month: 'long'})}` : 'zurzeit';
  return `Vielen Dank für Ihre Nachricht. Ich bin ${until} nicht erreichbar und lese meine Mails in dieser Zeit nicht. `
    + 'Danach melde ich mich bei Ihnen.\n\nViele Grüße';
}

export function createAway({away, needMail, templates, addButton, name, fetchImpl, quietJson, closeEditor, load, connectMail}) {
  let awayEditing = null;  // the Abwesenheit being changed
  let awayPrefilled = '';  // the prefilled answer as last written: it follows the dates until the person types
  let awayAccounts = [];

  const awayField = key => away.elements[key];
  const awayError = away.querySelector('.myai-auto-error');
  const awayAccount = () => awayAccounts.find(item => item.id === awayField('account').value) || null;

  function awayPeriod() {
    return {start: localStamp(awayField('start_date').value, awayField('start_time').value),
      end: localStamp(awayField('end_date').value, awayField('end_time').value)};
  }

  function showAwaySend() {
    const account = awayAccount();
    const note = away.querySelector('[data-away-send]');
    note.hidden = !account || account.send_enabled;
    if (note.hidden) return;
    const allow = away.querySelector('[data-away-allow]');
    allow.hidden = ANDROID || account.send_available === false;
    away.querySelector('[data-away-send-text]').textContent = allow.hidden
      ? `Dafür muss ${name} aus diesem Postfach senden dürfen. Erlauben im Mailbereich unter ⋯ → „Was darf ${name}?“.`
      : `Dafür muss ${name} aus diesem Postfach senden dürfen.`;
  }

  function followDates() {
    const text = awayField('text');
    if (text.value !== awayPrefilled) return;
    awayPrefilled = awayText(awayPeriod().end);
    text.value = awayPrefilled;
  }

  async function openAway(item, accounts = null) {
    closeEditor();
    templates.hidden = true;
    addButton.setAttribute('aria-expanded', 'false');
    awayAccounts = accounts || (await quietJson('/api/myai/mail/accounts', {accounts: []})).accounts || [];
    awayEditing = item;
    away.reset();
    const select = awayField('account');
    const preferred = item?.account_id || (awayAccounts.find(entry => entry.send_enabled) || awayAccounts[0])?.id || '';
    select.replaceChildren(...awayAccounts.map(entry => new Option(entry.label, entry.id, false, entry.id === preferred)));
    away.querySelector('[data-away-account-row]').hidden = awayAccounts.length < 2;
    const start = item ? new Date(item.start) : null;
    const end = item ? new Date(item.end) : null;
    // Pflicht: the days are chosen by the person; the times start at the whole day.
    awayField('start_date').value = start ? localDay(start) : '';
    awayField('start_time').value = start ? localTime(start) : '00:00';
    awayField('end_date').value = end ? localDay(end) : '';
    awayField('end_time').value = end ? localTime(end) : '23:59';
    awayPrefilled = item ? '' : awayText(null);
    awayField('text').value = item ? item.text : awayPrefilled;
    away.querySelector('[data-away-title]').textContent = item ? 'Abwesenheit bearbeiten' : 'Abwesenheit';
    away.querySelector('[data-away-save]').textContent = item ? 'Speichern' : 'Einrichten';
    awayError.textContent = '';
    showAwaySend();
    away.hidden = false;
    away.scrollIntoView?.({block: 'nearest'});
    (item ? awayField('text') : awayField('start_date')).focus();
  }

  function awayProblem() {
    const {start, end} = awayPeriod();
    const checks = [
      [!awayField('start_date').value || !awayField('start_time').value, 'start_date', 'Bitte angeben, ab wann du weg bist.'],
      [!awayField('end_date').value || !awayField('end_time').value, 'end_date', 'Bitte angeben, bis wann du weg bist.'],
      [start && end && end <= start, 'end_date', 'Das Ende muss nach dem Beginn liegen.'],
      [end && end <= new Date(), 'end_date', 'Das Ende liegt schon in der Vergangenheit.'],
      [!awayField('text').value.trim(), 'text', 'Bitte einen Antworttext schreiben.'],
    ];
    const failed = checks.find(([bad]) => bad);
    if (!failed) return false;
    awayError.textContent = failed[2];
    awayField(failed[1]).focus();
    return true;
  }

  async function awayCall(path, method, data) {
    try {
      const response = await fetchImpl(AWAY + path, {method, headers: {'Content-Type': 'application/json'},
        body: data ? JSON.stringify(data) : undefined});
      return {ok: response.ok, result: response.ok ? await response.json().catch(() => ({})) : {},
        message: response.ok ? '' : await detail(response)};
    } catch {
      return {ok: false, result: {}, message: 'Das ging nicht.'};
    }
  }

  // „Einrichten“: the server checks everything and names what the approval is for; then one clear question.
  async function saveAway() {
    awayError.textContent = '';
    if (awayProblem()) return;
    const {start, end} = awayPeriod();
    const data = {account_id: awayField('account').value, start: start.toISOString(), end: end.toISOString(),
      text: awayField('text').value, ...(awayEditing ? {id: awayEditing.id} : {})};
    const buttons = away.querySelectorAll('.myai-auto-form-actions button');
    for (const element of buttons) element.disabled = true;
    try {
      const checked = await awayCall('/check', 'POST', data);
      if (!checked.ok) {
        awayError.textContent = checked.message;
        return;
      }
      const yes = await window.styledConfirm(
        `${name} schickt in diesem Zeitraum diese Antwort selbst, ohne dass du klickst. Jeder Absender bekommt sie höchstens einmal.`,
        {title: 'Abwesenheit einrichten', confirmText: 'Ja, so einrichten', cancelText: 'Zurück', deliberate: true,
          more: {label: 'Was genau passiert?',
          text: `Vom ${awayMoment(checked.result.start)} bis ${awayMoment(checked.result.end)} antwortet ${name} aus `
            + `${checked.result.sender} auf Mails, die ab jetzt in deinem Posteingang ankommen. Die Antwort geht nur an den `
            + 'Absender, mit deiner Signatur und dem Betreff „Abwesend“. Keine Antwort an Newsletter, '
            + `Verteiler, automatische Mails und an dich selbst; höchstens ${AWAY_HOUR_LIMIT} Antworten in der Stunde. Das läuft nur auf `
            + `diesem Gerät, solange ${name} hier an ist.`}});
      if (!yes) return;
      const body = {...data, id: checked.result.id, approval: checked.result.approval};
      const saved = awayEditing ? await awayCall(`/${encodeURIComponent(awayEditing.id)}`, 'PUT', body)
        : await awayCall('', 'POST', body);
      if (!saved.ok) {
        awayError.textContent = saved.message;
        return;
      }
      const changed = Boolean(awayEditing);
      closeEditor();
      // Editing keeps a paused Abwesenheit paused.
      const flash = !changed ? 'Eingerichtet. Läuft.'
        : saved.result.enabled ? 'Gespeichert. Läuft mit dem neuen Text.' : 'Gespeichert. Bleibt angehalten.';
      await load('', {id: saved.result.id, text: flash});
    } finally {
      for (const element of buttons) element.disabled = false;
    }
  }

  away.addEventListener('submit', event => {
    event.preventDefault();
    void saveAway();
  });
  away.querySelector('[data-away-cancel]').addEventListener('click', closeEditor);
  away.addEventListener('change', event => {
    if (event.target.name === 'account') showAwaySend();
    if (['start_date', 'start_time', 'end_date', 'end_time'].includes(event.target.name)) followDates();
  });
  away.querySelector('[data-away-allow]').addEventListener('click', async () => {
    const account = awayAccount();
    if (!account) return;
    const response = await fetchImpl(`/api/myai/mail/accounts/${encodeURIComponent(account.id)}/send-access`,
      {method: 'POST'}).catch(() => null);
    const result = response?.ok ? await response.json().catch(() => ({})) : null;
    if (result?.authorization_url) {
      // The provider asks once; afterwards Mail opens and Automationen comes back to this form.
      rememberMailReturn('away');
      goToMailSignIn(result.authorization_url, account.id);
      return;
    }
    if (!result?.send_enabled) {
      awayError.textContent = response ? await detail(response) : 'Das ging nicht.';
      return;
    }
    account.send_enabled = true;
    showAwaySend();
    awayError.textContent = '';
  });
  needMail.querySelector('[data-need-cancel]').addEventListener('click', closeEditor);
  needMail.querySelector('[data-need-connect]').addEventListener('click', () => {
    rememberMailReturn(needMail.dataset.template || 'away');
    closeEditor();
    connectMail?.();
  });

  async function removeAway(item) {
    if (!await window.styledConfirm('Abwesenheit löschen? Danach antwortet niemand mehr von selbst.',
      {title: 'Abwesenheit löschen', confirmText: 'Löschen', danger: true})) return;
    const result = await awayCall(`/${encodeURIComponent(item.id)}`, 'DELETE');
    await load(result.ok ? 'Abwesenheit gelöscht.' : result.message);
  }

  return {
    open: openAway,
    remove: removeAway,
    call: awayCall,
    close() {
      away.hidden = true;
      awayEditing = null;
    },
  };
}
