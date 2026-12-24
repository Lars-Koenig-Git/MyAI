// Automationen: the markup of the whole area (toolbar, templates, the five-step form, Abwesenheit, the list).
import { ANDROID, HOURS, MONTH_RULES } from './myaiAutomationsBasics.js?v=20261223v51';

function choice(type, name, value, title, help = '') {
  return `<label class="myai-auto-choice"><input type="${type}" name="${name}" value="${value}">
    <span><strong>${title}</strong>${help ? `<small>${help}</small>` : ''}</span></label>`;
}

export function markup(name) {
  // N1 b: what happens with automations on the phone. They live on the device they were made
  // on and are not synchronised (myai/schedules.py); results and notices of the PC come with the device
  // sync (myai/phone_notices.py). On the phone they run while MyAI runs there.
  return `${ANDROID ? `
  <p class="myai-auto-device small" data-auto-device>Hier steht, was auf diesem Handy läuft. Ergebnisse vom PC kommen mit dem Abgleich.</p>` : ''}
  <div class="myai-auto-toolbar">
    <button type="button" id="myai-auto-new" class="myai-auto-primary" aria-expanded="false">+ Neue Automation</button>
    <button type="button" id="myai-auto-pause-all" hidden>Alle anhalten</button>
  </div>
  <div id="myai-auto-paused" class="myai-auto-paused" hidden>
    <p><strong data-paused-where></strong> <span data-paused-more></span></p>
    <button type="button" id="myai-auto-resume-all" class="myai-auto-primary">Alle fortsetzen</button>
  </div>
  <div id="myai-auto-pause-unknown" class="myai-auto-paused" role="alert" hidden>
    <p><strong>Ob gerade etwas läuft, ließ sich nicht prüfen.</strong> Bitte gleich noch einmal versuchen.</p>
    <button type="button" id="myai-auto-pause-retry">Erneut versuchen</button>
  </div>
  <div id="myai-auto-templates" class="myai-auto-templates" hidden>
    <p class="myai-auto-lead">Womit soll ${name} dir helfen?</p>
    <div class="myai-auto-template-grid"></div>
  </div>
  <form id="myai-schedule-form" class="myai-schedule-form myai-auto-editor" hidden novalidate>
    <h3 id="myai-auto-editor-title">Neue Automation</h3>
    <ol class="myai-auto-steps" aria-label="Schritte"></ol>
    <section class="myai-auto-step" data-step="what">
      <h4>Worum geht es?</h4>
      <label data-kind="task"><span data-request-label></span>
        <textarea name="request" maxlength="4000" rows="3"></textarea></label>
      <p class="small myai-auto-hint" data-request-hint hidden></p>
      <label data-kind="reply_check">Von welcher Adresse erwartest du eine Antwort?
        <input name="sender" type="email" maxlength="320" placeholder="anna@example.org"></label>
      <label data-kind="reply_check">Auf welche deiner Mails? <select name="mail"></select></label>
      <p class="small myai-auto-hint" data-kind="reply_check" data-mail-hint role="status"></p>
      <label data-kind="reply_check" data-mailbox-row>In welchem Postfach nachsehen? <select name="reply_mailbox"></select></label>
      <label>Name der Automation <input name="title" maxlength="120" placeholder="wird aus deinem Text vorgeschlagen"></label>
    </section>
    <section class="myai-auto-step" data-step="sources">
      <h4>Wo soll ${name} nachsehen?</h4>
      ${choice('checkbox', 'web', 'on', 'Im Internet', `${name} sucht nach aktuellen Informationen.`)}
      <div class="myai-auto-sub" data-web-options>
        ${choice('radio', 'web_scope', 'all', 'Im ganzen Web')}
        ${choice('radio', 'web_scope', 'sites', 'Nur auf bestimmten Seiten', 'z. B. heise.de oder die Adresse einer Seite, die beobachtet werden soll')}
        <div class="myai-auto-sites-box" data-sites hidden>
          <div class="myai-auto-site-add">
            <input name="site" type="text" inputmode="url" autocomplete="off" placeholder="heise.de" aria-label="Webseite">
            <button type="button" data-site-add>Hinzufügen</button>
          </div>
          <div class="myai-auto-site-scope" data-site-scope hidden>
            <div class="myai-auto-pills" role="radiogroup" aria-label="Was soll geprüft werden?">
              <label><input type="radio" name="site_scope" value="page" checked> Diese Seite prüfen</label>
              <label><input type="radio" name="site_scope" value="site"> Diese Website</label>
            </div>
            <p class="small myai-auto-hint" data-site-scope-line role="status"></p>
          </div>
          <ul class="myai-auto-sites" aria-label="Gewählte Seiten"></ul>
        </div>
        ${choice('checkbox', 'deep', 'on', 'Gründlich recherchieren', 'Dauert länger und liest mehr Quellen. Geht nur im Web.')}
      </div>
      ${choice('checkbox', 'sources', 'mail', 'In deinen Mails', 'Liest deine Postfächer. Abgeschickt wird nichts.')}
      <label class="myai-auto-sub" data-kind="task" data-mailbox-row>Welches Postfach? <select name="mailbox_id"></select></label>
      ${choice('checkbox', 'sources', 'documents', 'In deinen Dokumenten und Notizen')}
      ${choice('checkbox', 'sources', 'calendar', 'In deinem Kalender und deinen Aufgaben')}
      <p class="small myai-auto-hint" data-sources-hint></p>
      <label data-skill-row>Mit einer Arbeitsweise (freiwillig) <select name="skill"></select></label>
    </section>
    <section class="myai-auto-step" data-step="result">
      <h4>Wie soll das Ergebnis aussehen?</h4>
      <div class="myai-auto-options" role="radiogroup" aria-label="Form des Ergebnisses">
        ${choice('radio', 'style', '', 'So, wie es passt')}
        ${choice('radio', 'style', 'short', 'Kurz', '3 bis 5 Stichpunkte')}
        ${choice('radio', 'style', 'detailed', 'Ausführlich', 'ein kleiner Bericht mit Abschnitten')}
        ${choice('radio', 'style', 'headlines', 'Nur Überschriften', 'eine Zeile je Neuigkeit')}
        ${choice('radio', 'style', 'table', 'Als Tabelle')}
      </div>
      ${choice('checkbox', 'only_new', 'on', 'Nur Neues zeigen', `${name} vergleicht mit dem letzten Mal und nennt nur, was dazugekommen ist.`)}
      <label>Eigene Wünsche (freiwillig)
        <textarea name="instruction" maxlength="2000" rows="2" placeholder="z. B. Schreib einfach, ohne Fachwörter."></textarea></label>
    </section>
    <section class="myai-auto-step" data-step="when">
      <h4 data-when-title>Wann soll ${name} das tun?</h4>
      <div class="myai-auto-pills" role="radiogroup" aria-label="Wie oft" data-kind="task">
        ${[['once', 'Einmal'], ['daily', 'Jeden Tag'], ['workdays', 'Werktags'], ['weekly', 'An bestimmten Tagen'],
    ['hourly', 'Mehrmals am Tag'], ['monthly', 'Jeden Monat']].map(([value, label]) =>
    `<label><input type="radio" name="when" value="${value}"> ${label}</label>`).join('')}
      </div>
      <div data-days-row><p class="small" data-days-label></p>
        <div id="myai-schedule-days" class="myai-schedule-days" role="group" aria-label="Wochentage"></div></div>
      <label data-when-row="hourly">Wie oft? <select name="every_hours">
        ${HOURS.map(hours => `<option value="${hours}">${hours === 1 ? 'jede Stunde' : `alle ${hours} Stunden`}</option>`).join('')}
      </select></label>
      <label data-when-row="monthly">An welchem Tag im Monat? <select name="month_day">
        ${Object.entries(MONTH_RULES).map(([value, label]) => `<option value="${value}">${label}</option>`).join('')}
        ${Array.from({length: 28}, (_, index) => `<option value="${index + 1}">am ${index + 1}.</option>`).join('')}
      </select></label>
      <p class="small myai-auto-hint" data-month-hint></p>
      <label data-when-row="once"><span data-date-label>Datum</span> <input name="date" type="date"></label>
      <div class="myai-auto-times">
        <label><span data-time-label>Uhrzeit</span> <input name="time" type="time" value="08:00"></label>
        <label data-when-row="hourly">bis <input name="end_time" type="time"></label>
      </div>
      <p class="small myai-auto-hint" data-zone-hint hidden><span></span>
        <button type="button" class="myai-auto-link" data-zone-here></button></p>
      <p class="small myai-auto-hint" data-device-line></p>
    </section>
    <section class="myai-auto-step" data-step="deliver">
      <h4>Wohin mit dem Ergebnis?</h4>
      <div class="myai-auto-options" role="radiogroup" aria-label="Wohin mit dem Ergebnis">
        ${choice('radio', 'output', 'chat', 'In einen eigenen Chat', 'Jedes Ergebnis kommt als neue Nachricht dazu. Du kannst dort nachfragen.')}
        ${choice('radio', 'output', 'replace', 'In ein Dokument, immer aktuell', 'Das Dokument zeigt stets den neuesten Stand. Frühere Fassungen bleiben im Verlauf.')}
        ${choice('radio', 'output', 'append', 'In ein Dokument, gesammelt', 'Jedes Ergebnis kommt mit Datum oben dazu.')}
      </div>
      <label data-document-row>Welches Dokument? <select name="document"></select></label>
      <h4>Soll ${name} dir Bescheid sagen?</h4>
      <div class="myai-auto-options" role="radiogroup" aria-label="Mitteilung">
        ${choice('radio', 'notify', 'always', 'Ja, bei jedem Ergebnis')}
        ${choice('radio', 'notify', 'new', 'Nur wenn es etwas Neues gibt')}
        ${choice('radio', 'notify', 'important', 'Nur wenn etwas Wichtiges dabei ist', 'z. B. eine Frist oder eine deutliche Änderung')}
        <label class="myai-auto-sub" data-important-row>Was ist für dich wichtig? (freiwillig)
          <input name="important" maxlength="300" autocomplete="off" placeholder="z. B. Preis unter 300 € oder eine Frist diese Woche"></label>
        ${choice('radio', 'notify', 'never', 'Nein, ich schaue selbst nach')}
      </div>
      <p class="small myai-auto-hint" data-notice-hint>${ANDROID
    ? `Die Mitteilung erscheint auf diesem Handy, solange ${name} läuft. Das Ergebnis steht immer auch im Chat oder Dokument.`
    : `Die Mitteilung erscheint auf diesem Computer, solange ${name} läuft, und auf deinem Handy, sobald dein Handy und dein Computer verbunden sind.`}
        ${ANDROID ? '' : '<button type="button" class="myai-auto-link" data-notice-test>Mitteilung testen</button>'}</p>
      <p class="small myai-auto-hint" data-notice-result role="status"></p>
      <details class="myai-auto-more"><summary>Mehr Einstellungen</summary>
        <label>Modell <select name="provider"></select></label>
        <label>Persönlichkeit <select name="persona"></select></label>
      </details>
    </section>
    <p class="myai-auto-summary"><strong>So läuft es:</strong> <span id="myai-auto-sentence"></span></p>
    <p class="small myai-auto-hint" data-auto-dates></p>
    <div class="myai-auto-warning" data-auto-lacks role="status" hidden></div>
    <p class="small myai-auto-hint" data-cost-hint></p>
    <button type="button" class="myai-auto-check-start" data-auto-check>Prüfen (ohne zu starten)</button>
    <div data-auto-check-result role="status"></div>
    <p class="myai-auto-warning" data-send-warning hidden>Eine eigene Aufgabe verschickt keine Mails: Sie kann Mails nur lesen und zusammenfassen.
      Für automatische Antworten, solange du weg bist, gibt es die Vorlage „Abwesenheit“.
      <button type="button" class="myai-auto-link" data-send-away>Abwesenheit einrichten</button></p>
    <p class="myai-auto-error" role="alert"></p>
    <div class="myai-auto-form-actions">
      <button type="button" data-auto-back>Zurück</button>
      <button type="button" data-auto-next class="myai-auto-primary">Weiter</button>
      <button type="submit" data-auto-save class="myai-auto-primary">Speichern</button>
      <button type="button" data-auto-once>Jetzt einmal ausführen</button>
      <button type="button" data-auto-try></button>
      <button type="button" data-auto-cancel>Abbrechen</button>
    </div>
  </form>
  <div id="myai-auto-need-mail" class="myai-auto-editor myai-auto-need" hidden>
    <p>Dafür braucht ${name} dein Postfach.</p>
    <div class="myai-auto-form-actions">
      <button type="button" class="myai-auto-primary" data-need-connect>Postfach verbinden</button>
      <button type="button" data-need-cancel>Abbrechen</button>
    </div>
  </div>
  <form id="myai-away-form" class="myai-schedule-form myai-auto-editor myai-away-form" hidden novalidate>
    <h3 data-away-title>Abwesenheit</h3>
    <label data-away-account-row>Postfach <select name="account"></select></label>
    <p class="myai-auto-warning" data-away-send hidden><span data-away-send-text></span>
      <button type="button" class="myai-auto-link" data-away-allow>Senden erlauben</button></p>
    <div class="myai-auto-times"><label>Vom <input name="start_date" type="date" required></label>
      <label>um <input name="start_time" type="time" required></label></div>
    <div class="myai-auto-times"><label>Bis einschließlich <input name="end_date" type="date" required></label>
      <label>um <input name="end_time" type="time" required></label></div>
    <label>Antworttext <textarea name="text" rows="6" maxlength="4000"></textarea></label>
    <p class="small myai-auto-hint">Die Antwort geht nur an den Absender, mit deiner Signatur und dem Betreff „Abwesend“.</p>
    <p class="myai-auto-error" role="alert"></p>
    <div class="myai-auto-form-actions">
      <button type="submit" class="myai-auto-primary" data-away-save>Einrichten</button>
      <button type="button" data-away-cancel>Abbrechen</button>
    </div>
  </form>
  <p id="myai-schedule-status" class="myai-protocol-status" role="status"></p>
  <h3 class="myai-auto-list-title">Deine Automationen</h3>
  <div id="myai-auto-filter" class="myai-auto-filter" role="group" aria-label="Automationen filtern" hidden></div>
  <ul id="myai-schedule-list" class="myai-schedule-list myai-auto-list"></ul>
  <p id="myai-auto-costs" class="myai-auto-costs" hidden><span></span>
    <button type="button" id="myai-auto-costs-open" class="myai-auto-link">Alle Kosten ansehen</button></p>
  <section id="myai-auto-limits" class="myai-auto-limits" aria-label="Für alle Automationen">
    <div data-limit="budget" hidden>
      <p class="myai-auto-limit"><strong>Monatsgrenze:</strong> <span data-limit-now></span>
        <button type="button" class="myai-auto-link" data-limit-open aria-label="Monatsgrenze ändern">Ändern</button></p>
      <form class="myai-schedule-form" hidden novalidate>
        <label>Wie viel Dollar dürfen Automationen und Aufträge im Monat höchstens kosten?
          <input name="limit" inputmode="decimal" maxlength="9" autocomplete="off" placeholder="z. B. 5"></label>
        <p class="small myai-auto-hint">Ist die Grenze erreicht, wartet ${name} bis zum nächsten Monat und sagt dir Bescheid.
          Gilt auf diesem Gerät. „Automatisch lernen“ und Mailregeln zählen nicht dazu.</p>
        <p class="myai-auto-error" role="alert"></p>
        <div class="myai-auto-form-actions"><button type="submit" class="myai-auto-primary">Speichern</button></div>
      </form>
    </div>
    <div data-limit="quiet" hidden>
      <p class="myai-auto-limit"><strong>Ruhezeit:</strong> <span data-limit-now></span>
        <button type="button" class="myai-auto-link" data-limit-open aria-label="Ruhezeit ändern">Ändern</button></p>
      <form class="myai-schedule-form" hidden novalidate>
        <div class="myai-auto-times"><label>Keine Mitteilungen von <input name="start" type="time"></label>
          <label>bis <input name="end" type="time"></label></div>
        <p class="small myai-auto-hint">Automationen laufen weiter, ihre Mitteilungen kommen danach. Gilt auf diesem Gerät.
          Morgenbriefing und Erinnerungen kommen wie eingestellt.</p>
        <p class="myai-auto-error" role="alert"></p>
        <div class="myai-auto-form-actions"><button type="submit" class="myai-auto-primary">Speichern</button></div>
      </form>
    </div>
  </section>
  <section id="myai-auto-background" class="myai-auto-card myai-auto-background" hidden>
    <label><input type="checkbox" id="myai-auto-background-toggle"> <strong>Im Hintergrund weiterlaufen</strong></label>
    <p class="small">${name} startet beim Anmelden ohne Fenster, Automationen laufen dann weiter.</p>
    <p id="myai-auto-background-status" class="small" role="status"></p>
  </section>
  <details id="myai-auto-advanced" class="myai-auto-card myai-auto-advanced">
    <summary>Weitere Möglichkeiten</summary>
    <p class="small">Eigene Abläufe in mehreren Schritten (Mailfilter, Feeds, Wenn–Dann, Testlauf und Export ohne Zugangsdaten).</p>
    <button type="button" id="myai-auto-open-flows" class="myai-auto-btn">Ablauf bearbeiten</button>
  </details>
  <div id="myai-auto-flows" hidden></div>`;
}
