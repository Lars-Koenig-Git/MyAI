// One line per mail like a usual mail program: round picture with the sender's initials, sender,
// subject, preview and date. Shared by the mail area and the small live lists in the chat (AF2).

export function mailSender(message) {
  const name = (message.from_name || String(message.from || '').replace(/<[^>]*>/g, '').replace(/"/g, '')).trim();
  return name || message.from || '(Unbekannt)';
}

export function mailDate(message) {
  const date = new Date(message.received || message.date || '');
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  if (date.toDateString() === now.toDateString()) return date.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
  return date.toLocaleDateString('de-DE', date.getFullYear() === now.getFullYear()
    ? {day: 'numeric', month: 'short'} : {day: '2-digit', month: '2-digit', year: '2-digit'});
}

// „Klara Beispiel“ → KB, „klara@example.test“ → K.
export function mailInitials(name) {
  const words = String(name || '').split('@')[0].split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  if (!words.length) return '?';
  const letters = words.length > 1 ? [words[0], words.at(-1)] : [words[0]];
  return letters.map(word => [...word][0]).join('').toUpperCase();
}

const TONES = 6;
// The round picture: initials on one of a few quiet colours, always the same one for the same sender.
export function mailAvatar(name) {
  const avatar = document.createElement('span');
  avatar.className = 'myai-mail-avatar';
  avatar.setAttribute('aria-hidden', 'true');
  let sum = 0;
  for (const letter of String(name || '').toLowerCase()) sum = (sum * 31 + letter.codePointAt(0)) % 9973;
  avatar.dataset.tone = String(sum % TONES);
  avatar.textContent = mailInitials(name);
  return avatar;
}

export function mailRow(message) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'myai-mail-row' + (message.unread ? ' unread' : '');
  const from = document.createElement('span');
  from.className = 'myai-mail-from';
  from.textContent = mailSender(message);
  from.title = message.from || '';
  const text = document.createElement('span');
  text.className = 'myai-mail-text';
  const subject = document.createElement('span');
  subject.className = 'myai-mail-subject';
  subject.textContent = message.subject || '(Ohne Betreff)';
  text.append(subject);
  if (message.preview) {
    const preview = document.createElement('span');
    preview.className = 'myai-mail-preview';
    preview.textContent = message.preview;
    text.append(preview);
  }
  const date = document.createElement('span');
  date.className = 'myai-mail-date';
  date.textContent = mailDate(message);
  if (message.has_attachments) {
    // A drawn paperclip: emoji fonts are missing on some systems.
    date.insertAdjacentHTML('afterbegin', '<svg class="myai-mail-clip" viewBox="0 0 24 24" aria-label="Anhang" role="img">' +
      '<path d="M21 11.5 12.5 20a5 5 0 0 1-7-7l9-9a3.3 3.3 0 0 1 4.7 4.7l-9 9a1.7 1.7 0 0 1-2.4-2.4l8.3-8.3"/></svg>');
  }
  if (message.unread) button.setAttribute('aria-label', `Ungelesen: ${from.textContent}, ${subject.textContent}`);
  button.append(mailAvatar(from.textContent), from, text, date);
  return button;
}
