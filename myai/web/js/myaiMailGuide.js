// „Postfach verbinden“: the steps to a mailbox, by whose it is (POST /api/myai/mail/imap/lookup).
// Each step is one sentence with at most one page to open; the last one takes the password.

const twosteps = name => `Meldest du dich bei ${name} in zwei Schritten an? Dann erstelle dort unter „Sicherheit“ ein `
  + 'Passwort für andere Programme und nimm dieses.';
const allowImap = (name, page) => [
  {text: `Öffne die Anleitung von ${name} und erlaube in deinem Postfach „POP3 und IMAP“. Schon erlaubt? Dann weiter.`,
    link: {label: 'Anleitung öffnen', href: page}},
  {text: `Gib hier dein ${name}-Passwort ein.`, password: `Passwort bei ${name}`, hint: twosteps(name)},
];

export const MAIL_GUIDES = {
  gmail: {
    steps: [
      {text: 'Öffne Google und schalte die Bestätigung in zwei Schritten ein. Schon an? Dann weiter.',
        link: {label: 'Google öffnen', href: 'https://myaccount.google.com/signinoptions/twosv'}},
      {text: 'Öffne die Passwort-Seite, tippe als Namen „MyAI“ und klicke auf „Erstellen“. Kopiere die 16 Buchstaben.',
        link: {label: 'Passwort-Seite öffnen', href: 'https://myaccount.google.com/apppasswords'},
        hint: 'Fehlt die Seite bei dir? Dann erlaubt dein Konto das nicht, oft bei Firma oder Uni.'},
      {text: 'Füge sie hier ein.', password: 'Die 16 Buchstaben',
        hint: 'Dein normales Google-Passwort brauchst du hier nicht.'},
    ],
    // For an address of one's own whose mailbox is at Google.
    servers: {imap: {host: 'imap.gmail.com', port: 993, tls: 'ssl'}, smtp: {host: 'smtp.gmail.com', port: 465, tls: 'ssl'}},
  },
  gmx: {steps: allowImap('GMX', 'https://hilfe.gmx.net/pop-imap/einschalten.html')},
  webde: {steps: allowImap('WEB.DE', 'https://hilfe.web.de/pop-imap/einschalten.html')},
  icloud: {
    steps: [
      {text: 'Öffne dein Apple-Konto und geh zu „Anmelden und Sicherheit“, dann „App-spezifische Passwörter“. '
        + 'Erstelle eins mit dem Namen „MyAI“ und kopiere es.',
      link: {label: 'Apple öffnen', href: 'https://account.apple.com'}},
      {text: 'Füge es hier ein.', password: 'Das Passwort von dort',
        hint: 'Dein normales Apple-Passwort brauchst du hier nicht.'},
    ],
  },
  telekom: {
    steps: [
      {text: 'Öffne die Telekom-Hilfe und leg ein „Passwort für E-Mail-Programme“ fest. Hast du schon eins? Dann weiter.',
        link: {label: 'Telekom öffnen', href: 'https://www.telekom.de/hilfe/apps-dienste/e-mail/programme/passwort-verwalten'}},
      {text: 'Gib es hier ein.', password: 'Passwort für E-Mail-Programme',
        hint: 'Das Passwort für dein Telekom-Konto brauchst du hier nicht.'},
    ],
  },
  yahoo: {
    steps: [
      {text: 'Öffne die Anleitung von Yahoo und erstelle ein App-Passwort mit dem Namen „MyAI“. Kopiere es.',
        link: {label: 'Anleitung öffnen', href: 'https://help.yahoo.com/kb/SLN15241.html'}},
      {text: 'Füge es hier ein.', password: 'Das Passwort von dort',
        hint: 'Dein normales Yahoo-Passwort brauchst du hier nicht.'},
    ],
  },
  // Outlook.com, Hotmail, Live: no password, MyAI signs in at Microsoft.
  microsoft: {
    steps: [{text: 'Outlook verbindest du mit deiner Anmeldung bei Microsoft. Ein Passwort gibst du hier nicht ein.',
      signIn: 'Weiter zu Microsoft', provider: 'microsoft'}],
  },
  // Outlook.com, Hotmail, Live and Microsoft 365 where MyAI has no sign-in at Microsoft: since 16.9.2024 Microsoft takes
  // no password from other programs there (support.microsoft.com, article c5d65390-9676-4763-b41f-d7986499a90d).
  // What goes: Outlook sends the mails on to another mailbox, which MyAI connects.
  microsoftNone: {
    steps: [{text: 'Microsoft erlaubt bei Outlook, Hotmail und Live kein Passwort für andere Programme. '
      + 'Leite deine Mails in Outlook an ein anderes Postfach weiter, zum Beispiel an Gmail oder GMX, '
      + 'und verbinde dieses.',
    link: {label: 'Weiterleitung einrichten',
      href: 'https://support.microsoft.com/office/6246987c-6c8f-4144-b255-14fc07007dad'}, end: true}],
  },
  // Gmail the usual way; „gmail“ above is the way with an app password.
  google: {
    steps: [{text: 'Gmail verbindest du mit deiner Anmeldung bei Google. Ein Passwort gibst du hier nicht ein.',
      signIn: 'Weiter zu Google', provider: 'google'}],
  },
  other: {steps: [{text: 'Gib hier dein Mail-Passwort ein.', password: 'Mail-Passwort'}]},
};

const UNKNOWN = {text: 'MyAI kennt die Einstellungen für diese Adresse nicht. Frag dein Rechenzentrum oder deinen Anbieter '
  + 'nach „IMAP“ und trag die Angaben hier ein.', password: 'Mail-Passwort'};

// The steps for one mailbox: {steps, servers, own}. own: an address whose provider MyAI cannot tell for sure.
export function mailGuide(provider, serversKnown = true) {
  const guide = MAIL_GUIDES[provider] || MAIL_GUIDES.other;
  const own = guide === MAIL_GUIDES.other;
  return {steps: own && !serversKnown ? [UNKNOWN] : guide.steps, servers: guide.servers || null, own, serversKnown};
}

export function stepTitle(guide, index) {
  const {steps} = guide;
  return steps.length > 1 ? `Schritt ${index + 1} von ${steps.length}: ${steps[index].text}` : steps[index].text;
}
