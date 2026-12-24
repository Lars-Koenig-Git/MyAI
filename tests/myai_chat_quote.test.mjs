import assert from 'node:assert/strict';
import test from 'node:test';
import {MAX_QUOTE_CHARS, answerTitle, composeQuote, quoteText, splitQuote} from '../myai/web/js/myaiChatQuote.js';

// The same cases as tests/test_chat_quote.py: browser and server read a stored question alike.
const CASES = [
  ['Risotto kocht 18 Minuten.', 'Warum so lange?', '> Risotto kocht 18 Minuten.\n\nWarum so lange?'],
  ['Zeile eins\n\nZeile drei', 'Und?', '> Zeile eins\n>\n> Zeile drei\n\nUnd?'],
  ['> schon zitiert', '> auch die Frage', '> > schon zitiert\n\n> auch die Frage'],
  ['erste\n  eingerückt', '\nFrage mit Leerzeile davor', '> erste\n>   eingerückt\n\n\nFrage mit Leerzeile davor'],
  ['\ufeffmit Zeichen am Rand\ufeff', 'Frage', '> \ufeffmit Zeichen am Rand\ufeff\n\nFrage'],
];
const NO_QUOTE = ['Eine normale Frage.', '> nur ein Zitat ohne Frage', '> Zitat\nohne Leerzeile', '>\n\nFrage', '', '/hallo',
  '> \ufeff\n\nFrage', '> Zitat\n\n\ufeff'];

test('quote and question are stored together and read apart', () => {
  for (const [quote, question, stored] of CASES) {
    assert.equal(composeQuote(quote, question), stored);
    assert.deepEqual(splitQuote(stored), {quote: quote.trim(), question});
  }
});

test('a text without a quote stays as it is', () => {
  for (const content of NO_QUOTE) assert.deepEqual(splitQuote(content), {quote: null, question: content});
  assert.equal(composeQuote(null, 'Frage'), 'Frage');
  assert.deepEqual(splitQuote(undefined), {quote: null, question: undefined});
});

test('a marked passage is tidied and kept within the limit', () => {
  assert.equal(quoteText('  Satz eins.\r\n\r\n\r\nSatz zwei.  '), 'Satz eins.\n\nSatz zwei.');
  assert.equal(quoteText(''), '');
  const long = quoteText('Wort '.repeat(2000));
  assert(long.length <= MAX_QUOTE_CHARS && long.endsWith('…'));
});

test('an emoji at the limit is never cut in half', () => {
  const cut = quoteText('\u{1F600}'.repeat(4500));
  assert.equal(Array.from(cut).length, MAX_QUOTE_CHARS);
  assert(cut.isWellFormed() && cut.endsWith('…'));
  assert.equal(quoteText('\u{1F600}'.repeat(MAX_QUOTE_CHARS)), '\u{1F600}'.repeat(MAX_QUOTE_CHARS));
});

test('a saved answer is named after its own title, else the question, as written', () => {
  const fallback = 'Antwort von MyAI';
  const title = (text, question = '') => answerTitle(text, question, fallback);
  assert.equal(title('# Risotto kochen\n\nText', 'Wie lange?'), 'Risotto kochen');
  assert.equal(title('Kurz: 18 Minuten.\n\n### Nebenbei\nText', 'Wie lange kocht Risotto?'), 'Wie lange kocht Risotto?');
  // „# …“ in a code block is a comment of the code.
  assert.equal(title('```python\n# Liste sortieren\nprint(sorted(x))\n```', 'Schreib ein Skript'), 'Schreib ein Skript');
  assert.equal(title('```python\n# Liste sortieren\n```'), fallback);
  assert.equal(title('Text', 'Was macht my_file_name.py mit __init__?'), 'Was macht my_file_name.py mit __init__?');
  assert.equal(title('Text', 'Ist a > b, **wirklich**?'), 'Ist a > b, wirklich?');
  assert.equal(title('![Bild](/bild.png)\n\nText'), 'Bild');
  assert.equal(title('Text', 'Zeile eins\nZeile zwei'), 'Zeile eins Zeile zwei');
  assert.equal(title(''), fallback);
  const long = title('Text', 'Wort '.repeat(40));
  assert(Array.from(long).length <= 82 && long.endsWith(' …'));
  assert(title('Text', '\u{1F600}'.repeat(100)).isWellFormed());
});
