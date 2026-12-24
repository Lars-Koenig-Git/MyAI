// Ideen zum Antippen on the start page (Marktprüfung 3.12., Liste 1 Nr. 3): each card starts a
// real function. What is set up starts at once: the text goes into the message box (the cursor
// where "…" stands) or the matching assistant opens. What is missing leads to its setup first,
// in plain words. Which is which comes from the server (/api/myai/assistant/self/start).

// needs: provider (a chat model), mailbox (a connected mailbox), mail_read („Lesen und
// zusammenfassen“ on), web („Im Web suchen und Seiten lesen“ on).
export const IDEAS = [
  {key: 'today', icon: '☀', title: 'Was steht heute an?', text: 'Was steht heute an?', needs: ['provider']},
  {key: 'remind', icon: '◷', title: 'Erinnere mich morgen um 9 an …', text: 'Erinnere mich morgen um 9 Uhr an …',
    needs: ['provider']},
  {key: 'inbox', icon: '✉', title: 'Fass mein Postfach zusammen',
    text: 'Fass die wichtigen neuen Mails in meinem Postfach zusammen.', needs: ['provider', 'mailbox', 'mail_read']},
  {key: 'watch', icon: '◉', title: 'Beobachte eine Webseite', hint: 'Sagt Bescheid, wenn sich dort etwas ändert',
    automation: 'watch', needs: ['provider', 'web']},
  {key: 'week', icon: '▦', title: 'Plane meine Woche',
    text: 'Plane meine Woche: Schau in meinen Kalender und meine Aufgaben und schlag mir vor, wann ich was erledige.',
    needs: ['provider']},
  {key: 'letter', icon: '✎', title: 'Schreib einen Brief', text: 'Schreib einen Brief an …', needs: ['provider']},
  {key: 'done', icon: '✓', title: 'Was hast du für mich erledigt?', text: 'Was hast du für mich erledigt?',
    needs: ['provider']},
  // Without a chat model the same overview opens as a window: MyAI's rights need no model.
  {key: 'access', icon: '◈', title: 'Worauf hast du Zugriff?', text: 'Worauf hast du Zugriff?', needs: ['provider'],
    fallback: 'access'},
];

// The first missing step, worded for people who never set anything up.
export const SETUP = {
  provider: 'Erst KI verbinden',
  mailbox: 'Erst Postfach verbinden',
  mail_read: 'Mails lesen ist aus: einschalten',
  web: 'Webzugriff ist aus: einschalten',
};

// The step that is still missing for an idea, or '' when it can start; unknown counts as missing.
export function missingStep(idea, ready) {
  return (idea.needs || []).find(need => ready?.[need] !== true) || '';
}

// What the message box gets: the text without its "…", the cursor where it stood.
export function composerText(idea) {
  const text = String(idea?.text || '');
  const at = text.indexOf('…');
  if (at < 0) return {value: text, cursor: text.length};
  return {value: text.slice(0, at) + text.slice(at + 1), cursor: at};
}

export function fillComposer(input, idea) {
  if (!input) return;
  const {value, cursor} = composerText(idea);
  input.value = value;
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.focus();
  input.setSelectionRange?.(cursor, cursor);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

// One button per idea. ready = null while the setup state is still loading: the cards show,
// but only say what they do.
export const NO_PROVIDER = 'Sobald eine KI verbunden ist, starten diese Ideen direkt. Das Einrichten erklärt die Karte oben.';

export function renderIdeas(list, ready) {
  if (!list) return;
  // Without a chat model the big card above says it once; the ideas only look a little quieter.
  const noProvider = Boolean(ready) && ready.provider !== true;
  list.dataset.noProvider = noProvider ? 'true' : 'false';
  const note = element('p', 'myai-ideas-note', NO_PROVIDER);
  note.hidden = !noProvider;
  list.replaceChildren(note, ...IDEAS.map(idea => {
    const missing = ready ? missingStep(idea, ready) : '';
    const button = element('button', 'myai-idea');
    button.type = 'button';
    button.dataset.myaiIdea = idea.key;
    if (idea.text) button.dataset.myaiExample = composerText(idea).value;
    const copy = element('span', 'myai-idea-copy');
    copy.append(element('strong', '', idea.title));
    const setup = missing && !(idea.fallback && missing === 'provider');
    const hint = setup ? (missing === 'provider' ? '' : SETUP[missing]) : idea.hint;
    if (hint) copy.append(element('small', '', hint));
    button.dataset.state = setup ? 'setup' : 'ready';
    if (missing) button.dataset.missing = missing;
    const icon = element('span', 'myai-idea-icon', idea.icon);
    icon.setAttribute('aria-hidden', 'true');
    button.append(icon, copy);
    return button;
  }));
}

// What tapping a card does: {fill}, {automation}, {setup}, {access} or null.
export function ideaAction(key, ready) {
  const idea = IDEAS.find(item => item.key === key);
  if (!idea) return null;
  const missing = missingStep(idea, ready);
  if (missing && idea.fallback && missing === 'provider') return {access: true};
  if (missing) return {setup: missing};
  if (idea.automation) return {automation: idea.automation};
  return {fill: idea};
}
