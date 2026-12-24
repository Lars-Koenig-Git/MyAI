// Mail im Chat (A2): a mail the chat prepared shows as a card. It opens in the
// mail window; only the person sends it there after checking the preview.
import { draftNames, draftRecipients } from './myaiChatRecipients.js?v=20261210v11';

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

export function mailDrafts(toolEvents) {
  return (Array.isArray(toolEvents) ? toolEvents : [])
    .filter(event => event?.tool === 'manage_mail' && event.exit_code === 0 && event.mail_draft
      && typeof event.mail_draft === 'object' && typeof event.mail_draft.body === 'string')
    .map(event => event.mail_draft)
    .slice(-3);
}

export function mountMailDrafts(wrap, toolEvents, {isActive = () => true, open} = {}) {
  for (const draft of mailDrafts(toolEvents)) {
    const card = element('section', undefined, 'myai-chat-card myai-mail-draft-card');
    card.append(element('strong', 'Mailentwurf vorbereitet'));
    const meta = element('div', undefined, 'myai-mail-draft-meta');
    // „Schreib Anna …“: whom the name means is looked up here, on this device, and chosen here when unclear.
    const people = draftNames(draft).length ? draftRecipients(draft, {isActive, onChoose: () => { status.textContent = ''; }}) : null;
    meta.append(element('span', `Von: ${draft.mailbox_name || 'Postfach'}`), people ? people.node : element('span', `An: ${draft.to || '–'}`),
      element('span', `Betreff: ${draft.subject || '(ohne Betreff)'}`));
    const text = draft.body.length > 600 ? `${draft.body.slice(0, 600)} …` : draft.body;
    const preview = element('pre', text, 'myai-mail-draft-body');
    const button = element('button', 'Im Mailfenster öffnen');
    button.type = 'button';
    const status = element('span', undefined, 'myai-mail-draft-status');
    status.setAttribute('role', 'status');
    button.addEventListener('click', async () => {
      if (!isActive()) return;
      button.disabled = true;
      try {
        await people?.ready;
        const note = people?.missing() || '';
        status.textContent = note;
        await open?.(people ? {...draft, to: people.addresses(), note} : draft);
      }
      catch (error) { status.textContent = error?.message || 'Der Entwurf ließ sich nicht öffnen.'; }
      finally { button.disabled = false; }
    });
    const note = element('small', 'Gesendet wird erst, wenn du im Mailfenster auf „Senden“ klickst und das bestätigst.');
    card.append(meta, preview, button, status, note);
    // Sprachmodus E1: sending stays with the button; the voice only says so.
    card.__myaiDraft = draft;
    card.__myaiOffer = Promise.resolve({voice: false, prompt: 'Der Mailentwurf liegt im Chat bereit.',
      hint: 'Zum Senden öffne den Entwurf und tippe bitte auf „Senden“.', isReady: () => card.isConnected});
    wrap.append(card);
  }
}
