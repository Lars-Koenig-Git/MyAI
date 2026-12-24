// Automationen: the feedback under a result („Passt so“ or „Bitte anders …“).
import { API, detail, node } from './myaiAutomationsBasics.js?v=20261223v51';

// Results of a deleted automation keep their text but lose the feedback buttons.
let knownAutomations = null;
export function forgetAutomations() {
  knownAutomations = null;
}
function automationExists(id, fetchImpl) {
  if (!knownAutomations || Date.now() - knownAutomations.at > 5000) {
    knownAutomations = {at: Date.now(), ids: fetchImpl(API).then(response => response.ok ? response.json() : null)
      .then(data => data ? new Set((data.schedules || []).map(item => item.id)) : null).catch(() => null)};
  }
  return knownAutomations.ids.then(ids => !ids || ids.has(id));
}

// Assistants review no. 6: under each result „Passt so“ or „Bitte anders …“.
// A wish becomes a proposed instruction the person sees and may edit; only
// the click on „Übernehmen“ changes the automation (protocol with undo).
export function mountAutomationFeedback(target, {scheduleId, title = '', messageId = '', feedback = null,
  fetchImpl = (...args) => fetch(...args), isActive = () => true} = {}) {
  if (!target || !scheduleId) return null;
  const base = `${API}/${encodeURIComponent(scheduleId)}`;
  const bar = node('div', 'myai-auto-feedback');
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', `Rückmeldung zur Automation „${title}“`);
  const status = node('span', 'myai-auto-feedback-status');
  status.setAttribute('role', 'status');
  const ask = node('span', 'myai-auto-feedback-question', 'Wie passt dir das Ergebnis?');
  const fine = node('button', 'myai-auto-feedback-ok', 'Passt so');
  const other = node('button', 'myai-auto-feedback-change', 'Bitte anders …');
  fine.type = other.type = 'button';
  const row = node('div', 'myai-auto-feedback-row');
  row.append(ask, fine, other, status);
  bar.append(row);
  let wishForm = null;
  const said = {ok: 'Danke! Die Automation bleibt so.', changed: 'Hierzu hast du die Anweisung geändert.'};
  const showState = value => {
    feedback = value;
    ask.hidden = Boolean(value);
    fine.hidden = Boolean(value);
    status.textContent = said[value] || '';
  };
  const send = async (path, method, payload) => {
    const response = await fetchImpl(base + path, {method, headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)});
    if (!response.ok) throw new Error(await detail(response));
    return response.json();
  };
  fine.addEventListener('click', async () => {
    fine.disabled = true;
    try {
      await send('/feedback', 'POST', {verdict: 'ok', message_id: messageId});
      if (isActive()) { wishForm?.remove(); wishForm = null; showState('ok'); }
    } catch (failure) { status.textContent = failure.message; }
    finally { fine.disabled = false; }
  });
  other.addEventListener('click', () => {
    if (wishForm) { wishForm.querySelector('textarea')?.focus(); return; }
    wishForm = node('form', 'myai-auto-feedback-form');
    wishForm.innerHTML = `<label>Was soll beim nächsten Mal anders sein?
        <textarea name="wish" rows="2" maxlength="500" placeholder="z. B. kürzer, nur Preise unter 300 €"></textarea></label>
      <div class="myai-auto-feedback-actions"><button type="submit">Vorschlag ansehen</button>
        <button type="button" data-feedback-cancel>Abbrechen</button></div>
      <p class="myai-auto-feedback-error" role="alert"></p>`;
    const error = wishForm.querySelector('.myai-auto-feedback-error');
    const close = () => { wishForm?.remove(); wishForm = null; other.focus(); };
    wishForm.querySelector('[data-feedback-cancel]').addEventListener('click', close);
    wishForm.addEventListener('submit', async event => {
      event.preventDefault();
      const submit = wishForm.querySelector('[type=submit]');
      const wish = wishForm.elements.wish?.value.trim();
      // Step 1: the wish becomes a proposal. Nothing changes yet.
      if (wishForm.dataset.step !== 'confirm') {
        if (!wish) { error.textContent = 'Bitte kurz schreiben, was anders sein soll.'; return; }
        submit.disabled = true;
        try {
          const proposed = await send('/feedback', 'POST', {verdict: 'change', message_id: messageId, wish});
          if (!isActive() || !wishForm) return;
          wishForm.dataset.step = 'confirm';
          wishForm.dataset.current = proposed.current;
          wishForm.querySelector('label').replaceWith(Object.assign(node('label'), {
            textContent: `So lautet die neue Anweisung für „${title}“. Du kannst sie noch ändern:`}));
          const text = node('textarea');
          text.name = 'instruction'; text.rows = 4; text.maxLength = 2000; text.value = proposed.proposal;
          wishForm.querySelector('label').append(text);
          submit.textContent = 'Übernehmen';
          error.textContent = '';
          text.focus();
        } catch (failure) { error.textContent = failure.message; }
        finally { submit.disabled = false; }
        return;
      }
      // Step 2: only this click changes the automation.
      submit.disabled = true;
      try {
        const saved = await send('/instruction', 'PUT', {instruction: wishForm.elements.instruction.value,
          current: wishForm.dataset.current, message_id: messageId});
        if (!isActive()) return;
        wishForm.remove(); wishForm = null;
        showState('changed');
        status.textContent = 'Anweisung geändert. Gilt ab dem nächsten Mal.';
        if (saved.protocol) {
          const undo = node('button', 'myai-auto-feedback-undo', 'Rückgängig');
          undo.type = 'button';
          undo.addEventListener('click', async () => {
            undo.disabled = true;
            const response = await fetchImpl(`/api/myai/assistant/protocol/${encodeURIComponent(saved.protocol)}/undo`,
              {method: 'POST'}).catch(() => null);
            if (response?.ok) { undo.remove(); showState(null); status.textContent = 'Alte Anweisung wiederhergestellt.'; }
            else { undo.disabled = false; status.textContent = response ? await detail(response) : 'Das ging gerade nicht.'; }
          });
          row.append(undo);
        }
      } catch (failure) { error.textContent = failure.message; submit.disabled = false; }
    });
    bar.append(wishForm);
    wishForm.querySelector('textarea').focus();
  });
  showState(feedback);
  bar.hidden = true;
  target.append(bar);
  void automationExists(scheduleId, fetchImpl).then(exists => { if (exists) bar.hidden = false; else bar.remove(); });
  return bar;
}
