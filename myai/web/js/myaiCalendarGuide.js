// „Kalender verbinden“ without the provider's sign-in: the steps to the calendar address of one provider
// (POST /api/myai/calendar/connectors/ics). Each step is one sentence with at most one page to open; the last one takes
// the address. Same shape as myaiMailGuide.js, so stepTitle() of that file numbers them.

const WHO_HAS_IT = 'Wer die Adresse hat, sieht alle Termine dieses Kalenders. Gib sie niemandem.';
const DELAY = 'MyAI lädt den Kalender etwa alle 15 Minuten neu. Der Anbieter gibt neue Termine selbst oft erst später '
  + 'weiter. Termine ändern kannst du hier nicht, nur beim Anbieter.';

export const CALENDAR_GUIDES = {
  google: {
    name: 'Google Kalender',
    steps: [
      {text: 'Öffne die Einstellungen von Google Kalender am Computer und wähle links unter „Einstellungen für meine '
        + 'Kalender“ deinen Kalender.',
      link: {label: 'Google Kalender öffnen', href: 'https://calendar.google.com/calendar/r/settings'}},
      {text: 'Klicke auf „Kalender integrieren“ und kopiere die „Privatadresse im iCal-Format“.',
        hint: 'Fehlt dieser Abschnitt bei dir? Dann hat deine Firma oder Schule ihn ausgeschaltet.'},
      {text: 'Füge die Adresse hier ein.', address: 'Die Adresse von Google', hint: `${WHO_HAS_IT} ${DELAY}`},
    ],
  },
  microsoft: {
    name: 'Outlook Kalender',
    steps: [
      {text: 'Öffne am Computer in Outlook im Browser die Einstellungen, dann „Kalender“ und „Freigegebene Kalender“.',
        link: {label: 'Outlook öffnen', href: 'https://outlook.live.com/mail/options/calendar/SharedCalendars'}},
      {text: 'Wähle unter „Kalender veröffentlichen“ deinen Kalender und „Kann alle Details anzeigen“, klicke auf '
        + '„Veröffentlichen“ und kopiere den '
        + 'Link mit „ICS“ (nicht den mit „HTML“).',
      hint: 'Fehlt dieser Abschnitt bei dir? Dann hat deine Firma oder Schule ihn ausgeschaltet.'},
      {text: 'Füge die Adresse hier ein.', address: 'Die Adresse von Outlook', hint: `${WHO_HAS_IT} ${DELAY}`},
    ],
  },
  icloud: {
    name: 'iCloud Kalender',
    steps: [
      {text: 'Öffne am Computer iCloud Kalender im Browser und melde dich an. Fahre in der Seitenleiste über deinen '
        + 'Kalender und klicke auf das Info-Zeichen.',
      link: {label: 'iCloud Kalender öffnen', href: 'https://www.icloud.com/calendar'}},
      {text: 'Schalte „Öffentlicher Kalender“ ein, klicke auf „Kopieren“ und füge den Link hier ein.',
        address: 'Die Adresse von iCloud', hint: `${WHO_HAS_IT} ${DELAY}`},
    ],
  },
  // An address from any other provider.
  other: {
    name: 'Kalender-Adresse',
    steps: [{text: 'Füge hier die Adresse deines Kalenders ein. Sie beginnt mit https:// oder webcal://.',
      address: 'Die Kalender-Adresse', hint: `${WHO_HAS_IT} ${DELAY}`}],
  },
};

// iCloud: the way with the Apple ID and an app password (CalDAV); the public link above is the second way.
export const ICLOUD_ACCOUNT = {
  url: 'https://caldav.icloud.com',
  hint: 'Dein Benutzername ist deine Apple-ID. Das App-Passwort erstellst du am Computer auf account.apple.com unter '
    + '„Anmeldung und Sicherheit“, „App-spezifische Passwörter“. Mit ihm sieht MyAI nur deine Kalender.',
};

export function calendarGuide(provider) {
  return CALENDAR_GUIDES[provider] || CALENDAR_GUIDES.other;
}
