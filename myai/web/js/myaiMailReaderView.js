// The look of the mail area: its frame, the drawn button signs, an HTML mail in its own frame
// and the note on a missing permission.

import { emptyHtml } from './myaiEmpty.js?v=20261223v51';

// A missing permission is explained right where it was needed, with the button that grants it.
export function showMailNeed(panel, anchor, text, grant = null) {
  let need = panel.querySelector('[data-mail-need]');
  if (!need) {
    need = document.createElement('div');
    need.className = 'myai-mail-need';
    need.dataset.mailNeed = '';
    need.setAttribute('aria-live', 'polite');
    need.append(document.createElement('p'));
  }
  need.firstElementChild.textContent = text;
  need.querySelector('button')?.remove();
  if (grant) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = grant.label;
    button.addEventListener('click', grant.run);
    need.append(button);
  }
  anchor.after(need);
  need.scrollIntoView({block:'nearest'});
}

export function hideMailNeed(panel) {
  panel.querySelector('[data-mail-need]')?.remove();
}

// HTML mail as the sender laid it out, in a frame without scripts, same origin or remote loads.
// The server already removed scripts, forms and remote images; this policy is the second wall.
const MAIL_FRAME_HEAD = '<!doctype html><meta charset="utf-8">' +
  '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'; font-src data:">' +
  '<base target="_blank"><style>html{color-scheme:light}body{margin:14px;font:15px/1.5 system-ui,sans-serif;' +
  'color:#1b1b1b;background:#fff;overflow-wrap:anywhere}img{max-width:100%;height:auto}table{max-width:100%}</style>';

// The mail frame takes the height of its content: a short mail stays short, a long one
// scrolls with the open mail. The visible frame cannot be read (no same origin), so an
// invisible copy measures it: same origin, but without scripts, popups or remote loads.
const mailFrameWidths = new WeakMap();
const mailFrameObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(entries => {
  for (const {target} of entries) {
    const width = target.clientWidth;
    if (width && width !== mailFrameWidths.get(target)) fitMailFrame(target);
  }
}) : null;

function fitMailFrame(frame) {
  const width = frame.clientWidth;
  const source = frame.srcdoc;
  if (!width || frame.hidden || !source) return;
  mailFrameWidths.set(frame, width);
  const probe = document.createElement('iframe');
  probe.setAttribute('sandbox', 'allow-same-origin');
  probe.setAttribute('aria-hidden', 'true');
  probe.tabIndex = -1;
  probe.style.cssText = `position:fixed;left:-10000px;top:0;width:${width}px;height:10px;border:0;visibility:hidden`;
  probe.addEventListener('load', () => {
    const page = probe.contentDocument?.documentElement;
    const height = page ? Math.max(page.scrollHeight, Math.ceil(page.getBoundingClientRect().height)) : 0;
    probe.remove();
    if (!height || frame.srcdoc !== source) return;
    const style = getComputedStyle(frame);
    const border = style.boxSizing === 'border-box'
      ? parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth) : 0;
    frame.style.height = `${height + border}px`;
  }, {once:true});
  probe.srcdoc = source;
  document.body.append(probe);
}

export function showMailHtml(view, html) {
  const frame = view.querySelector('[data-mail-html]');
  const text = view.querySelector('pre');
  const rich = typeof html === 'string' && html.trim() !== '';
  frame.srcdoc = rich ? MAIL_FRAME_HEAD + html : '';
  frame.style.height = '';
  frame.hidden = !rich;
  text.hidden = rich;
  mailFrameWidths.delete(frame);
  mailFrameObserver?.observe(frame);
  if (rich) fitMailFrame(frame);
}

// Drawn signs for the mail buttons; each button also says in words what it does.
const mailIcon = paths => `<svg viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`;
const MAIL_ICONS = {
  filter: mailIcon('<path d="M4 6h16M7 12h10M10 18h4"/>'),
  write: mailIcon('<path d="M4 20h4L19 9l-4-4L4 16v4Z"/><path d="m13.5 6.5 4 4"/>'),
  back: mailIcon('<path d="M19 12H5M11 6l-6 6 6 6"/>'),
  archive: mailIcon('<path d="M3 5h18v4H3zM5 9v10h14V9M10 13h4"/>'),
  trash: mailIcon('<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>'),
  unread: mailIcon('<path d="M3 6h18v12H3z"/><path d="m3 7 9 6 9-6"/>'),
  reply: mailIcon('<path d="M10 7 4 12l6 5v-3.5c5 0 8 1.5 10 4.5-.5-6-4-9.5-10-9.5V7Z"/>'),
  replyAll: mailIcon('<path d="M13 7l-6 5 6 5v-3.5c4 0 6.5 1.5 8 4.5-.5-6-3-9.5-8-9.5V7Z"/><path d="M7 7 2 12l5 5"/>'),
  forward: mailIcon('<path d="m14 7 6 5-6 5v-3.5c-5 0-8 1.5-10 4.5.5-6 4-9.5 10-9.5V7Z"/>'),
};

// The frame of the mail area: toolbar, filters, list, open mail and mail rules.
export function managedMailMarkup() {
  return `<div class="myai-mail-toolbar">
    <button type="button" class="myai-mail-compose" data-mail-compose>${MAIL_ICONS.write}<span>Neue Mail</span></button>
    <form hidden>
    <label class="myai-mail-search">Nachrichten suchen<input type="search" name="query" maxlength="300" placeholder="In Mails suchen"></label>
    <button type="submit" class="myai-mail-search-submit">Suchen</button>
    <details class="myai-mail-filters"><summary>${MAIL_ICONS.filter}Filter</summary><div class="myai-mail-filter-panel">
      <label>Ordner<select name="folder"><option value="inbox" selected>Posteingang</option>
        <option value="all">Alle Nachrichten</option><option value="sentitems">Gesendet</option>
        <option value="drafts">Entwürfe beim Anbieter</option></select></label>
      <label>Absender <input type="email" name="sender" maxlength="320"></label>
      <label>Betreff enthält <input name="subject" maxlength="160"></label>
      <label>Von Datum <input type="date" name="since"></label>
      <label>Bis Datum <input type="date" name="until"></label>
      <label><input type="checkbox" name="unread" value="true"> Nur ungelesene</label>
      <label><input type="checkbox" name="attachments" value="true"> Mit Anhängen</label>
      <button type="button" data-mail-clear-filters>Suche und Filter zurücksetzen</button>
      <button type="submit" class="myai-mail-narrow-only">Filter anwenden</button>
    </div></details>
    <label class="myai-mail-account">Postfach<select name="account"></select></label>
    <details class="myai-mail-account-menu"><summary aria-label="Mehr">⋯</summary>
      <div class="myai-mail-account-panel">
        <div class="myai-mail-menu-links"><button type="button" class="myai-mail-narrow-only" data-mail-menu-filter>Filter</button>
          <button type="button" class="myai-mail-frame-only" data-mail-menu-contacts>Kontakte</button>
          <button type="button" class="myai-mail-frame-only" data-mail-menu-ask>MyAI fragen</button>
          <button type="button" data-myai-add-mail>+ Postfach hinzufügen</button></div>
        <label>So viele Mails auf einmal laden<select data-mail-count><option>25</option><option selected>50</option>
          <option>100</option><option>200</option></select></label>
        <span class="myai-mail-signature-title">Signatur für dieses Postfach</span>
        <textarea data-mail-signature hidden aria-hidden="true" tabindex="-1"></textarea>
        <div class="myai-mail-signature-editor" data-mail-signature-editor></div>
        <button type="button" data-mail-signature-save>Signatur speichern</button>
        <small aria-live="polite" data-mail-signature-status></small>
        <details class="myai-mail-rights-box" data-mail-rights-box><summary>Was darf MyAI?</summary>
          <div data-mail-rights-mount></div></details>
      <button type="button" data-mail-disconnect>Konto trennen</button></div></details></form></div>
    <div data-mail-start hidden>${emptyHtml({ icon: '✉', title: 'Noch kein Postfach verbunden',
      text: 'Verbinde dein Postfach. Dann liest, suchst und beantwortest du deine Mails hier. Gesendet wird nur nach deinem Klick.',
      action: 'Postfach verbinden', attrs: 'data-mail-start-connect' })}</div>
    <p role="status"></p><button type="button" data-mail-read-reconnect hidden>Lesefreigabe erneuern</button>
    <button type="button" data-mail-easier hidden>Mit eigenem Passwort verbinden</button>
    <button type="button" data-mail-undo hidden>Rückgängig</button>
    <div class="myai-mail-body"><div class="myai-mail-list"><nav class="myai-mail-folders" aria-label="Ordner">
      <button type="button" data-mail-folder="inbox">Posteingang</button><button type="button" data-mail-folder="sentitems">Gesendet</button>
      <button type="button" data-mail-folder="drafts">Entwürfe</button><button type="button" data-mail-folder="all">Alle</button></nav>
      <div data-mail-matches></div>
    <button type="button" data-mail-more hidden>Weitere Nachrichten</button></div>
    <article hidden>
    <div class="myai-mail-actions" role="toolbar" aria-label="Diese Mail">
      <button type="button" class="myai-mail-back" data-mail-back>${MAIL_ICONS.back}<span>Zurück</span></button>
      <button type="button" data-mail-change="archive">${MAIL_ICONS.archive}<span>Archivieren</span></button>
      <button type="button" data-mail-change="delete">${MAIL_ICONS.trash}<span>Löschen</span></button>
      <button type="button" data-mail-change="unread" aria-label="Als ungelesen markieren">${MAIL_ICONS.unread}<span data-short="Ungelesen">Als ungelesen markieren</span></button></div>
    <h3></h3>
    <div class="myai-mail-head"><span data-mail-avatar></span>
      <span class="myai-mail-head-who"><strong data-mail-from-name></strong><small data-mail-from></small></span>
      <small data-mail-when></small></div>
    <pre></pre>
    <iframe data-mail-html sandbox="allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" title="Inhalt der Mail" hidden></iframe>
    <details data-mail-attachments><summary>Anhänge</summary>
      <p role="status"></p><ul></ul>
    </details>
    <div class="myai-mail-answer"><button type="button" data-mail-reply>${MAIL_ICONS.reply}<span>Antworten</span></button>
      <button type="button" data-mail-reply-all>${MAIL_ICONS.replyAll}<span>Allen antworten</span></button>
      <button type="button" data-mail-forward>${MAIL_ICONS.forward}<span>Weiterleiten</span></button></div>
    <section class="myai-mail-help" aria-label="MyAI zu dieser Mail"><strong>MyAI helfen lassen</strong>
      <div class="myai-mail-help-buttons"><button type="button" data-mail-summary>Zusammenfassen</button>
        <button type="button" data-mail-draft>Antwort entwerfen</button></div>
      <p data-mail-summary-text></p>
      <details class="myai-mail-more" data-mail-question-box><summary>Frage zu dieser Mail</summary>
      <label>Frage <textarea rows="3" maxlength="1500" data-mail-question></textarea></label>
      <button type="button" data-mail-ask>Frage beantworten</button><pre data-mail-answer></pre>
      <button type="button" data-mail-save-answer hidden>Antwort als Dokument speichern</button>
      <a data-mail-draft-link hidden>Dokument öffnen</a></details></section></article>
    <p class="myai-mail-nothing">Wähle links eine Mail aus, um sie zu lesen.</p></div>
    <details data-mail-workflows hidden><summary>Mailregeln und Ergebnisse</summary>
      <p>Eine Regel kümmert sich um neue Mails von einem Absender: Sie legt einen Antwortentwurf, eine Aufgabe oder einen Eintrag im Kalender an.
        Gesendet oder gelöscht wird dabei nichts.</p>
      <details class="myai-mail-more-info"><summary>Mehr erfahren</summary><p data-workflow-copy></p></details>
      <form><fieldset>
        <label>Wenn diese Adresse schreibt <input type="email" name="sender" required maxlength="254"></label>
        <label><input type="checkbox" name="draft"> Antwortentwurf ablegen</label>
        <label><input type="checkbox" name="task"> Erkannte Arbeitsaufträge in To-do eintragen</label>
        <label><input type="checkbox" name="calendar"> Eindeutige Frist in den lokalen Kalender eintragen</label>
        <label><input type="checkbox" name="background"> Auch ohne offene Seite im Hintergrund prüfen</label>
        <button type="submit">Regel aktivieren</button>
        <button type="button" data-workflow-cancel-edit hidden>Bearbeitung abbrechen</button>
      </fieldset></form>
      <button type="button" data-workflow-check>Jetzt prüfen</button>
      <p role="status"></p><ul data-workflow-rules></ul><div data-workflow-results></div>
      <button type="button" data-workflow-newer hidden>Neuere Ergebnisse</button>
      <button type="button" data-workflow-older hidden>Ältere Ergebnisse</button>
    </details>
    <button type="button" class="myai-mail-compose myai-mail-fab" data-mail-compose aria-label="Neue Mail" title="Neue Mail">${MAIL_ICONS.write}</button>`;
}
