import assert from 'node:assert/strict';
import test from 'node:test';
import {readFile} from 'node:fs/promises';
import {FORWARD_MARKER, REPLY_MARKER, forwardSubject, mailHref, mailHtml, missingFilesNote, plainToMarkdown, quoteHtml, quoteMail,
  replySubject, shownMailHtml, signatureHtml}
  from '../myai/web/js/myaiMailText.js';
import {parseMarkdown, renderBlocks} from '../myai/web/js/myaiRichText.js';
import {mailInitials, mailSender} from '../myai/web/js/myaiMailRow.js';

const original = {from: 'Klara <klara@example.test>', date: 'Di, 1. Dez. 2026', subject: 'Termin', body: 'Passt Dienstag?'};

test('the quoted mail follows the own text with its header, like Gmail and Outlook', () => {
  assert.equal(quoteMail(original, REPLY_MARKER),
    `\n\n${REPLY_MARKER}\nVon: Klara <klara@example.test>\nDatum: Di, 1. Dez. 2026\nBetreff: Termin\n\nPasst Dienstag?`);
  assert.equal(quoteMail({...original, date: ''}, FORWARD_MARKER),
    `\n\n${FORWARD_MARKER}\nVon: Klara <klara@example.test>\nBetreff: Termin\n\nPasst Dienstag?`);
  assert.equal(quoteMail({}, REPLY_MARKER), `\n\n${REPLY_MARKER}\nVon: \nBetreff: \n\n`);
});

// The same cases are read by tests/test_mail_outgoing_html.py: the server keeps this HTML exactly and makes
// the text part from it.
test('what leaves is the HTML of the own serializer, the same cases as on the server', async () => {
  const cases = JSON.parse(await readFile(new URL('./data/mail_html_cases.json', import.meta.url), 'utf8'));
  assert(cases.length >= 5);
  for (const {name, markdown, html} of cases) assert.equal(mailHtml(markdown), html, name);
});

test('only links to web pages and mail addresses, no pictures, no markup from the text', () => {
  assert.equal(mailHref('https://example.org/a?b=1'), 'https://example.org/a?b=1');
  assert.equal(mailHref('MAILTO:anna@example.org'), 'MAILTO:anna@example.org');
  for (const url of ['javascript:alert(1)', '/api/upload/x.png', '#top', 'data:text/html,x', 'https://a.de/\\x', 'https://a.de/ x',
    'https://a.de/"onmouseover=x', 'x'.repeat(10)]) assert.equal(mailHref(url), '', url);
  const html = mailHtml('**a** <script>alert(1)</script> [x](javascript:y) ![b](/api/upload/b.png)\n\n<iframe src="x"></iframe>');
  assert(!/<(?:script|iframe|img)|javascript:|on\w+=|style=/i.test(html), html);
  // A to-do list keeps its boxes as signs (the same in the text part).
  assert.equal(mailHtml('- [x] erledigt\n- [ ] offen'), '<ul><li>☑ erledigt</li><li>☐ offen</li></ul>');
  // Never a link inside a link: the outer one counts, the inner one is its words.
  assert.equal(mailHtml('[sieh [hier](https://b.example)](https://a.example)'), '<p><a href="https://a.example">sieh hier</a></p>');
  // A whole emoji stays; half of one (cut at a length limit) is dropped, the server could not send it.
  assert.equal(mailHtml('gut \u{1F600} halb \ud83d.'), '<p>gut \u{1F600} halb .</p>');
});

test('deep nesting stays within the depth the server reads', () => {
  const depth = html => { let open = 0, most = 0;
    for (const [, closing, tag] of html.matchAll(/<(\/?)([a-z0-9]+)/g)) {
      if (tag === 'br' || tag === 'hr') continue;
      open += closing ? -1 : 1; most = Math.max(most, open);
    }
    return most; };
  for (const markdown of ['>'.repeat(80) + ' tief', Array.from({length:60}, (_, k) => '  '.repeat(k) + '- x').join('\n'),
    '*'.repeat(200) + 'x' + '*'.repeat(200), '_**'.repeat(60) + 'x' + '**_'.repeat(60)]) {
    const html = mailHtml(markdown);
    assert(depth(html) <= 50 && /x|tief/.test(html), `${markdown.slice(0, 20)}: ${depth(html)}`);
  }
});

test('the signature and the quoted mail come after the own text, as the server builds them', () => {
  const quote = quoteMail(original, REPLY_MARKER);
  assert.equal(signatureHtml(''), '');
  assert.equal(signatureHtml('<p><strong>Jonas</strong></p>'), '<p>-- </p><p><strong>Jonas</strong></p>');
  assert.equal(quoteHtml(''), '');
  assert.equal(quoteHtml(quote), `<p>${REPLY_MARKER}<br>Von: Klara &lt;klara@example.test&gt;<br>Datum: Di, 1. Dez. 2026<br>Betreff: Termin</p>`
    + '<blockquote><p>Passt Dienstag?</p></blockquote>');
  assert.equal(shownMailHtml('Ja, **passt**.', '<p>Jonas</p>', quote),
    '<p>Ja, <strong>passt</strong>.</p><p>-- </p><p>Jonas</p>' + quoteHtml(quote));
});

test('text from before the editor shows exactly as it was', () => {
  for (const text of ['Hallo *Anna*\n- keine Liste\n\n# kein Titel', 'Zeile 1\nZeile 2', '1. nicht nummeriert', '<b>x</b> & [y](z)']) {
    const blocks = parseMarkdown(plainToMarkdown(text)).blocks;
    const shown = renderBlocks(blocks, {numbered:false}).replace(/<br>/g, '\n').replace(/<\/p><p>/g, '\n\n').replace(/<[^>]+>/g, '')
      .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
    assert.equal(shown, text);
    assert(blocks.every(block => block.type === 'p'), text);
  }
});

test('subjects of answers and forwards', () => {
  assert.equal(replySubject('Termin', 'google'), 'AW: Termin');
  assert.equal(replySubject('Termin', 'imap'), 'AW: Termin');
  assert.equal(replySubject('Termin', 'microsoft'), 'AW: Termin');
  assert.equal(replySubject('RE: Termin', 'microsoft'), 'RE: Termin');
  assert.equal(replySubject('AW: Termin'), 'AW: Termin');
  assert.equal(replySubject('', 'microsoft'), '');
  assert.equal(forwardSubject('Termin'), 'WG: Termin');
  assert.equal(forwardSubject('Fwd: Termin'), 'Fwd: Termin');
  assert.equal(forwardSubject(' wg: Termin '), 'wg: Termin');
});

test('missing attachments are named so the person attaches them again', () => {
  assert.equal(missingFilesNote([]), '');
  assert.equal(missingFilesNote(['Plan.pdf', 'Foto.jpg']), 'Diese Anhänge fehlen noch, bitte neu anhängen: Plan.pdf, Foto.jpg');
});

test('the round picture of a mail shows the initials of its sender', () => {
  assert.equal(mailInitials('Klara Beispiel'), 'KB');
  assert.equal(mailInitials('Dr. Anna-Lena von Öhm'), 'DÖ');
  assert.equal(mailInitials('klara@example.test'), 'K');
  assert.equal(mailInitials(''), '?');
  assert.equal(mailInitials(mailSender({from: '"Bob, der Baumeister" <bob@example.org>'})), 'BB');
  assert.equal(mailSender({from: ''}), '(Unbekannt)');
});

test('without the question only the mail the window shows may leave', async () => {
  const {sameMailAsShown} = await import('../myai/web/js/myaiMailText.js');
  const item = {account_id: 'mail-a', to: ['a@example.test'], cc: [], bcc: [], subject: 'Hallo', body: 'Text\n\n-- \nJonas',
    html: '<p><strong>Text</strong></p><p>-- </p><p>Jonas</p>'};
  const shown = {account: 'mail-a', reply: null, to: ['a@example.test'], cc: [], bcc: [], subject: 'Hallo',
    html: '<p><strong>Text</strong></p><p>-- </p><p>Jonas</p>', files: []};
  assert.equal(sameMailAsShown(item, shown), true);
  for (const change of [{account: 'mail-b'}, {to: ['b@example.test']}, {to: ['a@example.test', 'b@example.test']}, {cc: ['c@example.test']},
    {bcc: ['d@example.test']}, {subject: 'Hallo!'}, {html: '<p>Text</p><p>-- </p><p>Jonas</p>'}, {html: undefined}, {files: [['a.txt', 1]]}, {reply: {message_id: 'm1', all: false}}, {to: null}]) {
    assert.equal(sameMailAsShown(item, {...shown, ...change}), false, JSON.stringify(change));
  }
  assert.equal(sameMailAsShown(null, shown), false);
  // A mail fixed without its HTML part (from before the editor), or without a text part, asks.
  assert.equal(sameMailAsShown({...item, html: undefined}, {...shown, html: undefined}), false);
  assert.equal(sameMailAsShown({...item, body: undefined}, shown), false);
  assert.equal(sameMailAsShown(item, null), false);
  const files = {...item, attachments: [{name: 'a.txt', size: 3, sha256: 'x'}]};
  assert.equal(sameMailAsShown(files, {...shown, files: [['a.txt', 3]]}), true);
  assert.equal(sameMailAsShown(files, {...shown, files: [['a.txt', 4]]}), false);
  assert.equal(sameMailAsShown(files, shown), false);
  // An answer: the recipients the window loaded from the server, and the same mail answered the same way.
  const answer = {...item, cc: ['c@example.test'], reply: {provider: 'imap', message_id: 'm1', all: true}};
  const answered = {...shown, cc: ['c@example.test'], reply: {message_id: 'm1', all: true}};
  assert.equal(sameMailAsShown(answer, answered), true);
  assert.equal(sameMailAsShown(answer, {...answered, reply: {message_id: 'm1', all: false}}), false);
  assert.equal(sameMailAsShown(answer, {...answered, reply: {message_id: 'm2', all: true}}), false);
  assert.equal(sameMailAsShown(answer, {...answered, reply: null}), false);
  // Recipients not loaded yet: the question stays.
  assert.equal(sameMailAsShown(answer, {...answered, to: null, cc: null}), false);
});

test('only a mail the person starts without anything from MyAI starts as their own', async () => {
  const {chatMailStart, startsAsOwn} = await import('../myai/web/js/myaiMailText.js');
  // „Antworten“ and „Weiterleiten“: the person clicked, no text comes along.
  assert.equal(startsAsOwn({mode: 'reply', accountId: 'mail-a', source: {id: 'm1'}, body: '', own: true}), true);
  assert.equal(startsAsOwn({mode: 'forward', accountId: 'mail-a', subject: 'WG: Plan', source: {id: 'm1'}, files: [], own: true}), true);
  // The mail button of a contact: the person clicked, the address is the contact's.
  assert.equal(startsAsOwn({accountId: 'mail-a', to: 'a@example.test', own: true}), true);
  // A text that comes along is never the person's own, whatever the caller says.
  assert.equal(startsAsOwn({mode: 'reply', accountId: 'mail-a', source: {id: 'm1'}, body: 'Hallo Klara', own: true}), false);
  // Without the caller's clear word nothing is own: no flag, a wrong one, the old one.
  for (const values of [{}, null, undefined, {to: 'a@example.test'}, {subject: 'Hallo'}, {own: 'true'}, {own: 1}, {myai: false}, {mode: 'reply', replyTo: 'm1'}]) {
    assert.equal(startsAsOwn(values), false, JSON.stringify(values));
  }
  // Whatever the chat prepares starts without „own“: a whole mail, a reply, only a recipient,
  // only a subject, or a chat answer used as a mail.
  const prepared = [
    {recipient: 'a@example.test', subject: 'Hallo', body: 'Text', accountId: 'mail-a'},
    {recipient: 'a@example.test', subject: '', body: '', accountId: 'mail-a'},
    {recipient: '', subject: 'Nur ein Betreff', body: '', accountId: 'mail-a'},
    {subject: 'Re: Plan', body: 'Danke!', accountId: 'mail-a', replyTo: 'm1'},
    {subject: 'Re: Plan', body: '', accountId: 'mail-a', replyTo: 'm1'},
    {text: 'Betreff: Hallo\n\nText', recipient: 'a@example.test'},
    {text: '', recipient: 'a@example.test'},
    {text: 'Nur Text'},
    {recipient: 'a@example.test', body: '', accountId: 'mail-a', own: true},
    {text: 'Text', own: true},
  ];
  for (const draft of prepared) {
    const values = chatMailStart(draft);
    assert.equal('own' in values, false, JSON.stringify(draft));
    assert.equal(startsAsOwn(values), false, JSON.stringify(draft));
  }
  assert.deepEqual(chatMailStart(prepared[0]), {accountId: 'mail-a', to: 'a@example.test', subject: 'Hallo', body: 'Text'});
  assert.deepEqual(chatMailStart(prepared[3]), {mode: 'reply', accountId: 'mail-a', replyTo: 'm1', subject: 'Re: Plan', body: 'Danke!'});
  assert.deepEqual(chatMailStart(prepared[5]), {to: 'a@example.test', subject: 'Hallo', body: 'Text'});
  assert.deepEqual(chatMailStart({text: '**Betreff:** Plan\nZeile 1\nZeile 2'}), {to: '', subject: 'Plan', body: 'Zeile 1\nZeile 2'});
  assert.deepEqual(chatMailStart({text: 'Nur Text'}), {to: '', subject: '', body: 'Nur Text'});
});
