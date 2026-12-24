// Aktionen an Nachrichten: Fassungen (eigene Nachricht bearbeiten, neue Antwort, Kürzer/Einfacher, ‹ 1/2 › blättern)
// und „Als Dokument speichern“.
// The message buttons (chatRenderer.js) call in here; the chat itself (myaiAssistant.js) connects
// what needs its state: sending, the open chat, the models.
import uiModule from './ui.js?v=20261223v51';
import { bindMenuDismiss } from './escMenuStack.js?v=20261223v51';

const WAIT = 'Bitte warte, bis die laufende Antwort fertig ist.';
let chat = null;

export function connectChatVersions(handlers) { chat = handlers; }

/** Whether the open chat offers „Bearbeiten“ and „Neue Antwort“ (not an Auftrag, not a research report). */
export function versionsOffered() { return chat?.offered() === true; }

function saved(message) {
  if (!chat) return null;
  if (chat.busy()) { uiModule.showError(WAIT); return null; }
  const id = message.dataset.myaiMessageId;
  if (!id) { uiModule.showError('Warte, bis die Nachricht gespeichert ist.'); return null; }
  return id;
}

function shownMessage(id) {
  return document.querySelector(`#chat-history .msg[data-myai-message-id="${CSS.escape(id)}"]`);
}

/** „Bearbeiten“: the own message becomes an input in its place; „Senden“ replaces from there. */
export function editMessage(message, typed) {
  const id = saved(message);
  const body = message.querySelector('.body');
  if (!id || !body) return;
  const open = message.querySelector('.myai-edit textarea');
  if (open) { open.focus(); return; }
  const form = document.createElement('form');
  form.className = 'myai-edit';
  const field = document.createElement('textarea');
  field.className = 'edit-textarea';
  field.setAttribute('aria-label', 'Nachricht bearbeiten');
  field.value = typed ?? message.dataset.raw ?? body.textContent.trim();
  field.rows = Math.min(12, Math.max(2, field.value.split('\n').length));
  const row = document.createElement('div');
  row.className = 'myai-edit-actions';
  const cancel = document.createElement('button');
  cancel.type = 'button';
  cancel.className = 'btn-secondary';
  cancel.textContent = 'Abbrechen';
  const send = document.createElement('button');
  send.type = 'submit';
  send.className = 'btn-primary';
  send.textContent = 'Senden';
  row.append(cancel, send);
  form.append(field, row);
  const close = () => { form.remove(); message.classList.remove('myai-editing'); };
  cancel.addEventListener('click', close);
  field.addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    // As in the input below: Enter sends at the desk, on the phone it starts a new line.
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && window.innerWidth > 768) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const text = field.value.trim();
    if (!text) { field.focus(); return; }
    if (chat.busy()) { uiModule.showError(WAIT); return; }
    const turn = {of: id, text};
    await chat.send(turn);
    if (turn.saved) return;
    // Nothing was sent: the earlier message is back; what was typed stays in its input.
    const again = shownMessage(id);
    if (again?.querySelector('.myai-edit')) return;
    if (again) editMessage(again, text);
    // The message is no longer shown (the chat changed meanwhile): the text waits in the input below.
    else chat.keepText(text);
  });
  message.classList.add('myai-editing');
  body.after(form);
  field.focus();
  field.setSelectionRange(field.value.length, field.value.length);
}

/** „Neue Antwort“: the question before this answer is answered again; this answer stays as a version. */
export function newAnswer(message) {
  const id = saved(message);
  if (id) void chat.send({of: id, answer: true});
}

/**
 * Take away what a message cannot do, so that only buttons that work are shown:
 * 'answer' – an answer that follows no own message has no question to answer again;
 * 'all' – a research report and its request stay as they are (they have their own buttons).
 */
export function limitVersionActions(message, limit) {
  message.dataset.myaiVersionLimit = limit;
  message.querySelectorAll(':scope > .msg-footer :is([data-action="regen"], [data-action="edit"])').forEach(button => button.remove());
}

/** Whether „Kürzer schreiben“ and „Einfacher erklären“ are offered at this answer. */
export function rewriteOffered(message) { return message.dataset.myaiVersionLimit !== 'all'; }

/** The models another answer to this message can come from: those of the model choice, without the current one. */
export function otherModels(message) {
  return message?.dataset.myaiVersionLimit ? [] : chat?.otherModels() || [];
}

/** „Neue Antwort mit anderem Modell“: choose the model from a small list at the button. */
export function newAnswerWithModel(message, anchor) {
  const id = saved(message);
  if (!id) return;
  document.querySelector('.msg-overflow-menu')?._dismiss?.();
  const menu = document.createElement('div');
  menu.className = 'msg-overflow-menu myai-answer-models';
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', 'Neue Antwort mit anderem Modell');
  let close = () => menu.remove();
  const title = document.createElement('div');
  title.className = 'myai-answer-models-title';
  title.textContent = 'Neue Antwort mit';
  menu.append(title);
  for (const item of otherModels(message)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'msg-overflow-item';
    button.setAttribute('role', 'menuitem');
    const name = document.createElement('span');
    name.textContent = item.model;
    const from = document.createElement('small');
    from.textContent = item.label;
    button.append(name, from);
    button.addEventListener('click', event => {
      event.stopPropagation();
      close();
      if (chat.busy()) { uiModule.showError(WAIT); return; }
      void chat.answerWithModel(id, item);
    });
    menu.append(button);
  }
  document.body.append(menu);
  const at = (anchor?.isConnected ? anchor : message).getBoundingClientRect();
  const size = menu.getBoundingClientRect();
  const top = at.top - size.height - 4;
  menu.style.top = Math.max(8, top < 8 ? Math.min(at.bottom + 4, window.innerHeight - size.height - 8) : top) + 'px';
  menu.style.left = Math.max(8, Math.min(at.left, window.innerWidth - size.width - 8)) + 'px';
  close = bindMenuDismiss(menu, () => menu.remove(), event => !menu.contains(event.target));
  menu.querySelector('button')?.focus();
}

/** „Als Dokument speichern“ at a saved answer: where the person may use documents; a research report has its own button. */
export function documentOffered(message) {
  return Boolean(chat && message.dataset.myaiMessageId && message.dataset.myaiVersionLimit !== 'all' && chat.documentsAllowed());
}

/** The answer becomes a document (same way as the research report); the note offers „Öffnen“. */
export async function saveAsDocument(message) {
  const id = message.dataset.myaiMessageId;
  if (!chat || !id) return;
  try {
    await chat.saveDocument(id);
  } catch (error) {
    uiModule.showError(error.message);
  }
}

/** „Kürzer schreiben“ / „Einfacher erklären“: the rewritten answer is saved as a new version. */
export async function rewriteAnswer(message, how) {
  const id = saved(message);
  if (!id) return;
  const note = document.createElement('p');
  note.className = 'myai-version-progress';
  note.setAttribute('role', 'status');
  note.textContent = how === 'shorter' ? 'MyAI schreibt die Antwort kürzer …' : 'MyAI erklärt die Antwort einfacher …';
  (message.querySelector('.msg-footer') || message.lastElementChild)?.before(note);
  note.scrollIntoView({block: 'nearest'});
  try {
    await chat.rewrite(id, how);
  } catch (error) {
    uiModule.showError(error.message);
  } finally {
    note.remove();
  }
}

/** „Löschen“ is offered where the chat keeps versions: in a normal chat, at every saved message. */
export function deleteOffered(message) { return Boolean(versionsOffered() && message.dataset.myaiMessageId); }

const DELETE_TITLES = {pair: 'Frage und Antwort löschen', question: 'Frage löschen', answer: 'Antwort löschen'};
const DELETE_MORE = 'Ältere Sicherungen und der Anbieter des Modells können den Text noch haben. '
  + 'Auf deinen anderen Geräten verschwindet er beim nächsten Abgleich. '
  + 'Ein Gerät mit einer älteren MyAI-Version kann ihn behalten.';

/** What the question before „Löschen“ says: only what applies to these messages. */
export function deleteQuestion(found) {
  const lines = ['Auf allen Geräten löschen? Erinnerungen, die MyAI daraus gemerkt hat, bleiben.'];
  if (found.versions === 1) lines.push('Auch die andere Fassung wird gelöscht, mit allem, was dort folgte.');
  else if (found.versions > 1) lines.push(`Auch die ${found.versions} anderen Fassungen werden gelöscht, mit allem, was dort folgte.`);
  if (found.images) lines.push('Bilder bleiben in der Galerie.');
  return {title: DELETE_TITLES[found.kind] || DELETE_TITLES.pair, text: lines.join('\n'), more: DELETE_MORE};
}

/** „Löschen“: the question and its answer go, on all devices, after one question to the person. */
export async function deleteMessage(message) {
  const id = saved(message);
  if (!id) return;
  let marked = [];
  try {
    const found = await chat.deletion(id);
    // What will go is marked in the chat while the question is open.
    marked = (found.message_ids || []).flatMap(item =>
      [...document.querySelectorAll(`#chat-history .msg[data-myai-message-id="${CSS.escape(item)}"]`)]);
    marked.forEach(node => node.classList.add('myai-delete-marked'));
    const question = deleteQuestion(found);
    const yes = await uiModule.styledConfirm(question.text, {title: question.title, confirmText: 'Löschen',
      cancelText: 'Abbrechen', danger: true, more: {label: 'Wo der Text noch bleiben kann', text: question.more}});
    if (yes !== true) return;
    if (chat.busy()) { uiModule.showError(WAIT); return; }
    await chat.remove(id, found);
    uiModule.showToast('Gelöscht');
  } catch (error) {
    uiModule.showError(error.message);
  } finally {
    marked.forEach(node => node.classList.remove('myai-delete-marked'));
  }
}

/** ‹ 2/3 › at a question or answer that has other versions. */
export function mountVersionNav(message, versions) {
  if (!versions || !(versions.total > 1)) return;
  const nav = document.createElement('span');
  nav.className = 'myai-version-nav';
  nav.setAttribute('role', 'group');
  nav.setAttribute('aria-label', `Fassung ${versions.current} von ${versions.total}`);
  const step = (label, text, target) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'msg-action-btn myai-version-step';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.textContent = text;
    button.disabled = !target;
    button.addEventListener('click', async event => {
      event.stopPropagation();
      if (!chat || chat.busy()) { uiModule.showError(WAIT); return; }
      nav.querySelectorAll('button').forEach(item => { item.disabled = true; });
      try {
        await chat.showVersion(target);
      } catch (error) {
        uiModule.showError(error.message);
      }
    });
    return button;
  };
  const count = document.createElement('span');
  count.className = 'myai-version-count';
  count.textContent = `${versions.current}/${versions.total}`;
  nav.append(step('Vorige Fassung', '‹', versions.previous), count, step('Nächste Fassung', '›', versions.next));
  message.querySelector('.msg-footer')?.prepend(nav);
}
