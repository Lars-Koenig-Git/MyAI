// Small, dependency-free pieces used by MyAI's local voice mode.

// Speech start and end. Without a probability it decides by loudness (learned noise
// floor); with a Silero VAD probability (E3) it decides by speech: start at 0.5, stay
// until it drops under 0.35, so a TV or a knock does not count as speaking.
export const VAD_START = 0.5;
export const VAD_KEEP = 0.35;
// The microphone's latest audio, so the start of a sentence is not lost: the detector
// (Silero) and the gate only know that speech began a moment AFTER it did. The ring
// remembers where the first detection happened (`candidate`) and `take` hands out the audio
// from `beforeMs` earlier than that, whole chunks, oldest first.
export class PreRoll {
  constructor(rate, beforeMs, keepMs = beforeMs + 1000) {
    this.before = Math.floor(rate * beforeMs / 1000);
    this.keep = Math.floor(rate * keepMs / 1000);
    this.clear();
  }

  clear() {
    this.chunks = []; this.total = 0; this.mark = null; this.takenSize = 0;
  }

  push(samples) {
    this.chunks.push({samples, start: this.total});
    this.total += samples.length;
    // Never grow without bound during a long sentence; the last chunk always stays.
    while (this.chunks.length > 1 && this.chunks[0].start + this.chunks[0].samples.length <= this.total - this.keep) this.chunks.shift();
  }

  // Call after every frame with the gate's verdict: is a (not yet confirmed) speech start pending?
  candidate(pending) {
    if (!pending) this.mark = null;
    else if (this.mark === null) this.mark = this.total - (this.chunks.at(-1)?.samples.length || 0);
  }

  take() {
    const from = (this.mark ?? this.total - (this.chunks.at(-1)?.samples.length || 0)) - this.before;
    const list = this.chunks.filter(chunk => chunk.start + chunk.samples.length > from).map(chunk => chunk.samples);
    this.takenSize = list.reduce((sum, samples) => sum + samples.length, 0);
    return list;
  }
}

export class VoiceActivityGate {
  constructor({ endSilenceMs = 700 } = {}) {
    this.endSilenceMs = endSilenceMs;
    this.noiseFloor = 0.003;
    this.speechStartedAt = 0;
    this.lastSpeechAt = 0;
    this.speaking = false;
    this.candidateAt = 0;
  }

  threshold() {
    return Math.max(0.012, Math.min(0.055, this.noiseFloor * 2.6 + 0.006));
  }

  update(rms, now, speech = null) {
    const level = Number.isFinite(rms) ? Math.max(0, rms) : 0;
    const threshold = this.threshold();
    const byModel = Number.isFinite(speech);
    const voiced = byModel ? speech >= (this.speaking || this.candidateAt ? VAD_KEEP : VAD_START) : level >= threshold;
    if (!this.speaking && level < threshold) {
      this.noiseFloor = Math.max(0.0005, this.noiseFloor * 0.96 + level * 0.04);
    }

    if (voiced) {
      this.lastSpeechAt = now;
      if (!this.candidateAt) this.candidateAt = now;
      if (!this.speaking && now - this.candidateAt >= 100) {
        this.speaking = true;
        this.speechStartedAt = this.candidateAt;
        return { started: true, ended: false, threshold, voiced };
      }
      return { started: false, ended: false, threshold, voiced };
    }

    this.candidateAt = 0;
    if (this.speaking && now - this.lastSpeechAt >= this.endSilenceMs) {
      this.speaking = false;
      const duration = Math.max(0, this.lastSpeechAt - this.speechStartedAt);
      this.speechStartedAt = 0;
      return { started: false, ended: true, duration, threshold, voiced };
    }
    return { started: false, ended: false, threshold, voiced };
  }
}

export function splitVoiceSendCommand(value, assistantName, allowBare = false) {
  const text = value.trim().normalize('NFC');
  const command = '(?:senden|send\\s+it|los)';
  const end = '[.!?…\\s]*$';
  if (allowBare && new RegExp('^' + command + end, 'iu').test(text)) return {text: '', send: true};

  const alternative = /^(torsten|thorsten)$/iu.test(assistantName?.trim()) ?
    (/^thorsten$/iu.test(assistantName.trim()) ? 'Torsten' : 'Thorsten') : null;
  const names = [assistantName, alternative, 'MyAI', 'My AI']
    .filter(name => typeof name === 'string' && name.trim())
    .map(name => name.trim().normalize('NFC').split(/\s+/)
      .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+'));
  const pattern = new RegExp('(^|[\\s,.!?…;:])(?:' + names.join('|') + ')([\\s,.!?…:–—-]+)' + command + end, 'iu');
  const match = pattern.exec(text);
  if (!match) {
    const separate = allowBare && new RegExp('^(.+[.!?…])\\s+' + command + end, 'isu').exec(text);
    return separate ? {text: separate[1], send: true} : {text, send: false};
  }
  const before = text.slice(0, match.index + match[1].length).trim();
  if (before && !match[2].trim() && !/[,.!?…;:]$/.test(before)) return {text, send: false};
  return {text: before.replace(/[,;:]$/, '').trim(), send: true};
}

// A name by itself opens the dialogue. In the same breath, an initial
// address can also carry the request. Mentions elsewhere stay in standby.
export function splitVoiceWakePhrase(value, assistantName) {
  const wordParts = text => [...text.normalize('NFC').matchAll(/[\p{L}\p{N}]+/gu)];
  const text = value.trim().normalize('NFC');
  const words = wordParts(text);
  const name = wordParts(assistantName).map(word => word[0].toLowerCase());
  if (!name.length || words[0]?.index !== 0) return null;
  const names = [name];
  if (name.length === 1) {
    if (name[0] === 'myai') names.push(['my', 'ai']);
    if (name[0] === 'thorsten') names.push(['torsten']);
    if (name[0] === 'torsten') names.push(['thorsten']);
  }
  const starts = /^(hey|hei|hallo|hello|hi|okay|ok)$/iu.test(words[0]?.[0] || '') ? [0, 1] : [0];
  for (const start of starts) {
    for (const parts of names) {
      if (!parts.every((part, index) => words[start + index]?.[0].toLowerCase() === part)) continue;
      const last = words[start + parts.length - 1];
      const suffix = text.slice(last.index + last[0].length);
      if (!suffix || /^[\s,.!?…:;–—-]/u.test(suffix)) return suffix.replace(/^[\s,.!?…:;–—-]+/u, '');
    }
  }
  return null;
}

// The three cases of an address: 'none', 'name' (only the name: stop and listen) or
// 'command' (the name and what to do, in `text`).
export function voiceAddress(value, assistantName) {
  const rest = splitVoiceWakePhrase(value, assistantName);
  return {kind: rest === null ? 'none' : rest ? 'command' : 'name', text: rest || ''};
}

// „Lies mir mein Briefing vor“ reads the briefing aloud without asking the model.
const BRIEFING_COMMAND = new RegExp('^(?:bitte )?(?:lies|lese) (?:mir )?(?:bitte )?(?:mein(?:en)? |das |den )?'
  + '(?:morgen|abend)?(?:briefing|überblick|tagesüberblick)(?: (?:für )?(?:heute|morgen))? (?:bitte )?vor(?: bitte)?$'
  + '|^read (?:me )?my briefing(?: aloud)?$', 'u');

export function voiceControl(value, assistantName) {
  const text = (splitVoiceWakePhrase(value, assistantName) ?? value)
    .trim().toLowerCase().replace(/[.!?…]+$/u, '').trim().replace(/\s+/gu, ' ');
  if (/^(stopp?|stop speaking)$/u.test(text)) return 'stop';
  if (/^(bleib (bitte )?wach|stay awake|keep listening)$/u.test(text)) return 'keep-awake';
  if (/^(gespräch beenden|end (the )?conversation|stop listening)$/u.test(text)) return 'end';
  if (BRIEFING_COMMAND.test(text)) return 'briefing';
  return null;
}

const SPEECH_LANGUAGE_CUES = {
  de: new Set(('aber alle als auch auf aus aufgabe aufgaben bei bereits bis bitte dann das dass dein deine dem den der dich doch du ' +
    'ein eine einen einer erledige erst etwas falls frage für gehe geht genau gern gestern gib glaube habe haben ' +
    'hätte heute hier ich ihr ihnen im immer ist jetzt kalender kann kannst kein keine keinen komme letzte lass mach mache ' +
    'mehr mein meine mir mit morgen nach nein nicht noch notiz notizen nur schön schon sehr seit sich sind soll spätestens termin termine tut ' +
    'über um und uns unsere vom von vor wann während warum weil welche weiter wenn wer werde wie wieder wir ' +
    'willst wo wohl wurde zeig zeige zum zur zusammen').split(' ')),
  en: new Set(("about after afternoon again appointment appointments are around before bring by calendar can can't check could did didn't " +
    "does doesn't don't down each every evening find from give go going had has have having hello help here how if i'll i'm " +
    "is isn't it it's just keep know last let let's like look me might more must my need next now of only open " +
    "our please put read reminder schedule should show something still take task tasks tell than thanks that the their them then there these " +
    "they this those through today tomorrow up very want we well were what when where which who why with " +
    "would yesterday you your").split(' ')),
};

export function speechReplyLanguage(text, previous) {
  const other = previous === 'en' ? 'de' : 'en';
  const cues = new Set();
  let words = 0;
  // Names and unclassified words can belong to a sentence but cannot trigger
  // a switch on their own. Keep the last clear language through short quotes.
  for (const word of text.normalize('NFC').toLowerCase().match(/\p{L}+(?:['’]\p{L}+)?/gu) || []) {
    const german = /[äöüß]/u.test(word) || SPEECH_LANGUAGE_CUES.de.has(word);
    const english = SPEECH_LANGUAGE_CUES.en.has(word.replace('’', "'")) || word === 'i';
    const marker = german === english ? null : (german ? 'de' : 'en');
    if (marker === previous) {
      words = 0;
      cues.clear();
      continue;
    }
    words++;
    if (marker === other) cues.add(word);
  }
  return words >= 5 && cues.size >= 2 ? other : previous;
}

export function visibleSpeechText(value, {final = false} = {}) {
  let text = String(value || '');
  text = text.replace(/<(think|analysis|reasoning)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ');
  text = text.replace(/<(tool_call|tool_calls|function_call)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ');
  text = text.replace(/<(think|analysis|reasoning|tool_call|tool_calls|function_call)\b[^>]*>[\s\S]*$/gi, ' ');
  text = text.replace(/```[\s\S]*?```/g, ' ');
  if ((text.match(/```/g) || []).length % 2 === 1) text = text.replace(/```[\s\S]*$/g, ' ');
  // A line that is only a link inside MyAI („Dokument öffnen“) is for tapping, not for reading aloud.
  text = text.replace(/^[^\S\n]*\[[^\]\n]+\]\(#[\w-]+\)[^\S\n]*$/gm, ' ');
  text = text.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');
  text = text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  text = text.replace(/`([^`]+)`/g, '$1');
  // Like links, an inline-code span can shrink when its closing marker
  // arrives. Keep an unclosed span pending rather than emitting offsets
  // that still include the opening backtick.
  if (!final && text.includes('`')) text = text.slice(0, text.indexOf('`'));
  else if (final) text = text.replace(/`/g, '');
  text = text.replace(/<[^>]+>/g, ' ');
  // A not-yet-closed Markdown link may span SSE deltas. Keep its tail pending
  // until the full label/URL is available, so later cleanup cannot rewrite
  // characters that have already been sent to speech.
  if (!final) {
    const openLink = text.lastIndexOf('](');
    if (openLink >= 0 && text.indexOf(')', openLink + 2) < 0) text = text.slice(0, text.lastIndexOf('[', openLink));
    const openLabel = text.lastIndexOf('[');
    if (openLabel >= 0 && text.indexOf(']', openLabel + 1) < 0) text = text.slice(0, openLabel);
    // The '(' of a link may arrive after a delta ending at ']'. Keep that
    // label pending so consumed speech offsets cannot include disappearing
    // Markdown brackets and truncate a word in the eventual visible label.
    const pendingLabel = text.lastIndexOf('[');
    if (pendingLabel >= 0 && text.indexOf(']', pendingLabel + 1) === text.length - 1) {
      text = text.slice(0, pendingLabel);
    }
  }
  // A line break ends a spoken piece (list item, paragraph), so it stays in the text.
  return text.replace(/[*_#~>]/g, ' ').replace(/[^\S\n]+/g, ' ').replace(/ ?\n[\n ]*/g, '\n')
    .replace(/^[\s]+/, '').replace(final ? /\s+$/ : / +$/, '');
}

// Emit only complete sentence-sized pieces while streaming. An incomplete
// sentence remains buffered until a later delta or the final response arrives.
// With `early`, the very first piece may already end at a comma or dash after
// about 40 characters, so the voice can start before a long first sentence ends.
export function takeSpeechSentences(value, { final = false, from = 0, early = false } = {}) {
  const text = visibleSpeechText(value, {final});
  if (!text) return { sentences: [], remainder: '', text, consumed: 0 };
  const sentences = [];
  let start = Math.max(0, Math.min(text.length, from));
  const boundary = /[.!?…]+(?:["'”’»)]*)?(?:[^\S\n]+|(?=\n)|$)|\n/g;
  boundary.lastIndex = start;
  let match;
  while ((match = boundary.exec(text))) {
    if (match[0] === '\n') {
      const line = text.slice(start, match.index).trim();
      if (line) sentences.push(line);
      start = match.index + 1;
      continue;
    }
    // Odysseus already protects ordinal/list numbers and short initials. Keep
    // those guards, but wait for following text: a delta may end inside a
    // date, decimal, version, domain, or abbreviation.
    const end = match.index + match[0].trimEnd().length;
    // An actual delimiter after the punctuation is enough for an ordinary
    // sentence. Without it the next delta may still extend the token (3.14,
    // example.org, ...). Number/abbreviation guards below remain necessary
    // even with whitespace, e.g. "17. November" or "Dr. Weber".
    if (!final && end === text.length && !/\s$/.test(String(value || ''))) break;
    const before = text.slice(start, match.index + 1);
    const lastWord = before.trim().split(/\s+/).pop() || '';
    const next = text.slice(match.index + match[0].length);
    if (match[0][0] === '.' && (
      /^\d+\.$/.test(lastWord) || /^[A-ZÄÖÜ][a-zäöü]?\.$/.test(lastWord) || /^(?:z|d|u)\.$/.test(lastWord) ||
      /(?:^|\s)(?:z\.\s*B|d\.\s*h|u\.\s*a|u\.\s*s\.\s*w|bzw|usw|etc|vgl|ca|bspw|Nr|Prof|Dr|Hr|Fr)\.$/i.test(before) ||
      (/^[a-zäöü]/.test(next) && /\p{L}\.$/u.test(lastWord))
    )) continue;
    const sentence = text.slice(start, end).trim();
    if (sentence) sentences.push(sentence);
    start = match.index + match[0].length;
  }
  if (early && !final && !sentences.length && start === 0) {
    // A comma, semicolon or colon followed by a space, or a spaced dash
    // between words (not "9 – 11 Uhr"), ends the first clause.
    const clause = /[,;:](?=[^\S\n])|(?<=\D)[^\S\n][–—](?=[^\S\n]+\D)/g;
    clause.lastIndex = FIRST_CLAUSE_CHARS;
    const cut = clause.exec(text);
    if (cut) {
      const piece = text.slice(0, cut.index + cut[0].length).trim();
      if (piece) sentences.push(piece);
      start = cut.index + cut[0].length;
    }
  }
  const remainder = text.slice(start).trim();
  if (final && remainder) sentences.push(remainder);
  return { sentences, remainder: final ? '' : remainder, text, consumed: final ? text.length : start };
}

const FIRST_CLAUSE_CHARS = 40;
const MONTHS = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'];
const MONTH_WORD = '(Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember|' +
  'Jan\\.|Feb\\.|Mär\\.|Apr\\.|Jun\\.|Jul\\.|Aug\\.|Sep\\.|Sept\\.|Okt\\.|Nov\\.|Dez\\.)';
const ONES = ['null', 'eins', 'zwei', 'drei', 'vier', 'fünf', 'sechs', 'sieben', 'acht', 'neun', 'zehn', 'elf', 'zwölf',
  'dreizehn', 'vierzehn', 'fünfzehn', 'sechzehn', 'siebzehn', 'achtzehn', 'neunzehn'];
const TENS = ['', '', 'zwanzig', 'dreißig', 'vierzig', 'fünfzig', 'sechzig', 'siebzig', 'achtzig', 'neunzig'];
const WEEKDAYS = {Mo: 'Montag', Di: 'Dienstag', Mi: 'Mittwoch', Do: 'Donnerstag', Fr: 'Freitag', Sa: 'Samstag', So: 'Sonntag'};
// Words before an ordinal number and the ending they ask for ("am dritten", "der dritte", "ein dritter").
const ORDINAL_AFTER = new Map([
  ...'der die das jede diese eine meine deine seine ihre unsere'.split(' ').map(word => [word, 'e']),
  ...('am im vom zum zur beim dem den des einem einen einer jedem jeden diesem diesen ab bis seit ' +
    'meinem meinen deinem deinen seinem seinen ihrem ihren unserem unseren').split(' ').map(word => [word, 'en']),
  ...'ein mein dein sein unser'.split(' ').map(word => [word, 'er']),
]);
const ABBREVIATIONS = [
  [/\bz\.\s?B\./g, 'zum Beispiel'], [/\bd\.\s?h\./g, 'das heißt'], [/\bu\.\s?a\./g, 'unter anderem'],
  [/\bu\.\s?U\./g, 'unter Umständen'], [/\bbzw\./g, 'beziehungsweise'], [/\busw\./g, 'und so weiter'],
  [/\betc\./g, 'et cetera'], [/\bca\./g, 'zirka'], [/\bevtl\./g, 'eventuell'], [/\bggf\./g, 'gegebenenfalls'],
  [/\binkl\./g, 'inklusive'], [/\bexkl\./g, 'exklusive'], [/\bvgl\./g, 'vergleiche'], [/\bbspw\./g, 'beispielsweise'],
  [/\bNr\./g, 'Nummer'], [/\bTel\./g, 'Telefon'], [/\bStr\./g, 'Straße'], [/\bDr\./g, 'Doktor'],
  [/\bProf\./g, 'Professor'], [/\bHrn\./g, 'Herrn'], [/\bHr\./g, 'Herr'], [/\bFr\.(?=\s*\p{Lu})/gu, 'Frau'],
  [/\bMio\./g, 'Millionen'], [/\bMrd\./g, 'Milliarden'], [/\bStd\./g, 'Stunden'],
  // "5 Min." are minutes, "Min. 8 Zeichen" is "mindestens".
  [/(?<=\d\s?)Min\./g, 'Minuten'], [/\bMin\.(?=\s*\d)/g, 'mindestens'], [/\bMin\./g, 'Minuten'],
  [/\bkm\/h\b/g, 'Kilometer pro Stunde'],
];

function germanNumber(n) {
  if (n < 20) return ONES[n];
  if (n < 100) {
    const unit = n % 10, ten = TENS[Math.floor(n / 10)];
    return unit ? (unit === 1 ? 'ein' : ONES[unit]) + 'und' + ten : ten;
  }
  if (n < 1000) {
    const hundreds = Math.floor(n / 100), rest = n % 100;
    return (hundreds === 1 ? 'ein' : ONES[hundreds]) + 'hundert' + (rest ? germanNumber(rest) : '');
  }
  const thousands = Math.floor(n / 1000), rest = n % 1000;
  return (thousands === 1 ? 'ein' : germanNumber(thousands)) + 'tausend' + (rest ? germanNumber(rest) : '');
}

// "dritte", "siebzehnte", "einundzwanzigste"; the ending follows the word before it.
function germanOrdinal(n, before = '') {
  const rest = n % 100, prefix = n - rest ? germanNumber(n - rest) : '';
  const stem = !rest ? prefix + 'st' : rest >= 20 ? prefix + germanNumber(rest) + 'st'
    : prefix + ({1: 'ers', 3: 'drit', 7: 'sieb', 8: 'ach'}[rest] || ONES[rest]) + 't';
  return stem + (ORDINAL_AFTER.get(before.toLowerCase()) || 'er');
}

// Years before 2000 are said in hundreds: 1990 → "neunzehnhundertneunzig".
function spokenYear(year) {
  const y = Number(year);
  return y >= 1100 && y < 2000 ? germanNumber(Math.floor(y / 100)) + 'hundert' + (y % 100 ? germanNumber(y % 100) : '') : String(year);
}

function wordBefore(text, offset) {
  return /(\p{L}+)[^\S\n]+$/u.exec(text.slice(0, offset))?.[1] || '';
}

// "3.5." alone may be a version or a chapter. Without a year it counts as a
// date only after a date word or a weekday, or before a comma, "um" or "bis".
const DATE_WORDS = new Set(('am vom bis den dem ab seit zum zwischen und ' +
  'montag dienstag mittwoch donnerstag freitag samstag sonntag').split(' '));
function dateContext(text, offset, end) {
  const before = /(\p{L}+),?[^\S\n]+$/u.exec(text.slice(0, offset))?.[1] || '';
  return DATE_WORDS.has(before.toLowerCase()) || /^\s*(?:,|um\b|bis\b|[–—-]|$)/u.test(text.slice(end));
}
// "14:30" without "Uhr" counts as a time only after such words, not in "3:10" or "Joh 3:16".
const TIME_WORDS = new Set('um ab bis gegen von seit zwischen und'.split(' '));

function spokenDate(day, month, year, text, offset) {
  const d = Number(day), m = Number(month);
  if (!(d >= 1 && d <= 31 && m >= 1 && m <= 12)) return null;
  const fullYear = year?.length === 2 ? '20' + year : year;
  return germanOrdinal(d, wordBefore(text, offset)) + ' ' + MONTHS[m - 1] + (fullYear ? ' ' + spokenYear(fullYear) : '');
}

function clock(hour, minute) {
  const h = Number(hour), m = Number(minute || 0);
  if (!(h >= 0 && h <= 24 && m >= 0 && m <= 59)) return null;
  return m ? `${h} Uhr ${m}` : `${h} Uhr`;
}

function amount(whole, cents, currency) {
  const units = Number(String(whole).replace(/\./g, ''));
  const small = /^\d+$/.test(cents || '') ? Number(cents.length === 1 ? cents + '0' : cents) : 0;
  if (!units && small) return `${small} Cent`;
  return small ? `${units} ${currency} ${small}` : `${units} ${currency}`;
}

// Text for the voice only; the chat keeps showing the original answer.
// Piper reads "14:30 Uhr" as "vierzehn Uhr dreißig Uhr", "12,50 €" as
// "zwölf Komma fünf null Euro" and emojis by their names. This rewrites such
// pieces the way people say them. English answers keep their wording and
// lose only emojis, links and table/list marks.
export function speakableText(value, language = 'de') {
  let text = String(value || '').normalize('NFC');
  text = text.replace(/[\p{Extended_Pictographic}\u{1F1E6}-\u{1F1FF}\u{1F3FB}-\u{1F3FF}️‍⃣]/gu, '');
  text = text.replace(/\bhttps?:\/\/(?:www\.)?([^\s/?#:]+)\S*?(?=[.,!?;:)]*(?:\s|$))/gi, '$1').replace(/\bwww\.(?=[\p{L}\d-]+\.)/giu, '');
  text = text.replace(/\|/g, ', ').replace(/(?:^|\s)[-–—:]{3,}(?=\s|$)/g, ' ').replace(/\s*(?:→|->|⇒)\s*/g, ', ');
  if (language !== 'en') {
    // An IBAN character by character, in its groups of four.
    text = text.replace(/\b[A-Z]{2}\d{2}(?: ?[A-Z\d]{4}){2,7}(?: ?[A-Z\d]{1,3})?\b/g, iban =>
      iban.replace(/ /g, '').match(/.{1,4}/g).map(group => group.split('').join(' ')).join(', '));
    // Phone numbers digit by digit: "0171 2345678" → "0 1 7 1, 2 3 4 5 6 7 8". Only a whole
    // number that starts with 0 or +; "2026-0012345" stays one number.
    text = text.replace(/(?<![\p{L}\d+/-])(?<!\d )(?:\+\d{1,3}|0\d)(?:[ /-]?\d){5,}(?![\d/-])/gu, number => {
      if (number.replace(/\D/g, '').length < 7) return number;
      return number.split(/[ /-]/).map(group => (group.startsWith('+') ? 'plus ' : '') +
        group.replace('+', '').split('').join(' ')).join(', ');
    });
    text = text.replace(/\b(\d{4})-(\d{2})-(\d{2})\b/g, (all, year, month, day, offset, whole) =>
      spokenDate(day, month, year, whole, offset) ?? all);
    text = text.replace(/\b(Mo|Di|Mi|Do|Fr|Sa|So)\.?\s*[–—-]\s*(Mo|Di|Mi|Do|Fr|Sa|So)\b\.?/g,
      (_, first, last) => `${WEEKDAYS[first]} bis ${WEEKDAYS[last]}`);
    text = text.replace(/\b(Mo|Di|Mi|Do|Fr|Sa|So)\.?,?\s+(?=\d{1,2}\.(?:\d{1,2}\.|\s*\p{Lu}))/gu, (_, day) => WEEKDAYS[day] + ', ');
    text = text.replace(/\b(am|vom|bis|ab|jeden|nächsten|kommenden|diesen|letzten)(\s+)(Mo|Di|Mi|Do|Fr|Sa|So)\.(?!\p{L})/giu,
      (_, word, space, day) => word + space + WEEKDAYS[day]);
    // Ranges: "vom 1.–3. Mai" → "vom ersten bis dritten Mai", "1.–3.12." likewise.
    text = text.replace(new RegExp('(?<![\\p{L}\\d.])(\\d{1,2})\\.\\s*[–—-]\\s*(\\d{1,2})\\.\\s*(?:' + MONTH_WORD +
      '(?![a-zäöüß])|(\\d{1,2})\\.(\\d{4}|\\d{2})?(?!\\d|\\.\\d))', 'gu'), (all, first, last, word, month, year, offset, whole) => {
      const number = word ? MONTHS.findIndex(name => name.startsWith(word.replace(/\.$/, '').slice(0, 3))) + 1 : Number(month);
      const end = spokenDate(last, number, year, whole, offset);
      if (!end || !(Number(first) >= 1 && Number(first) <= 31)) return all;
      return germanOrdinal(Number(first), wordBefore(whole, offset)) + ' bis ' + germanOrdinal(Number(last), 'bis') +
        end.slice(end.indexOf(' '));
    });
    text = text.replace(/(?<![\p{L}\d.])(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d|\.\d|\p{L})/gu, (all, day, month, year, offset, whole) =>
      year || dateContext(whole, offset, offset + all.length) ? spokenDate(day, month, year, whole, offset) ?? all : all);
    text = text.replace(new RegExp('(?<![\\d.])(\\d{1,2})\\.\\s*' + MONTH_WORD + '(?![a-zäöüß])(?:\\s+(\\d{4}))?', 'g'),
      (all, day, month, year, offset, whole) => {
        const index = MONTHS.findIndex(name => name.startsWith(month.replace(/\.$/, '').slice(0, 3)));
        return spokenDate(day, index + 1, year, whole, offset) ?? all;
      });
    // Times: "9–11 Uhr" → "9 bis 11 Uhr", "14:30 Uhr" → "14 Uhr 30", "9.30 Uhr" → "9 Uhr 30".
    text = text.replace(/(?<![\d.,:])(\d{1,2})(?:[:.](\d{2}))?\s*[–—-]\s*(\d{1,2})(?:[:.](\d{2}))?\s*Uhr\b/g,
      (all, h1, m1, h2, m2) => {
        if (!m1 && !m2) return clock(h1) && clock(h2) ? `${Number(h1)} bis ${Number(h2)} Uhr` : all;
        const from = clock(h1, m1), to = clock(h2, m2);
        return from && to ? `${from} bis ${to}` : all;
      });
    const timeContext = (whole, offset) => TIME_WORDS.has(wordBefore(whole, offset).toLowerCase());
    text = text.replace(/(?<![\p{L}\d.,:])(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})(?![\d:])/gu, (all, h1, m1, h2, m2, offset, whole) => {
      const from = clock(h1, m1), to = clock(h2, m2);
      return from && to && timeContext(whole, offset) ? `${from} bis ${to}` : all;
    });
    text = text.replace(/(?<![\p{L}\d.,:])(\d{1,2}):(\d{2})(\s*Uhr\b)?(?![\d:])/gu, (all, hour, minute, uhr, offset, whole) =>
      uhr || timeContext(whole, offset) ? clock(hour, minute) ?? all : all);
    text = text.replace(/(?<![\d.,:])(\d{1,2})\.(\d{2})\s*Uhr\b/g, (all, hour, minute) => clock(hour, minute) ?? all);
    // Money: "12,50 €" → "12 Euro 50", "0,99 €" → "99 Cent", "1.234,00 EUR" → "1234 Euro".
    const sum = '(\\d{1,3}(?:\\.\\d{3})+|\\d+)(?:,(\\d{1,2}|-{1,2}))?';
    text = text.replace(new RegExp('(?<![\\d.,])' + sum + '\\s*(€|EUR\\b|Euro\\b|\\$|USD\\b|Dollar\\b)', 'g'),
      (_, whole, cents, unit) => amount(whole, cents, /[€E]/.test(unit) ? 'Euro' : 'Dollar'));
    text = text.replace(new RegExp('(€|\\$)\\s*' + sum + '(?![\\d,])', 'g'),
      (_, unit, whole, cents) => amount(whole, cents, unit === '€' ? 'Euro' : 'Dollar'));
    text = text.replace(/(?<![\p{L}\d.,:/-])(\d{1,4})\s*(?:–|—|-(?=\s*\d+\s+\p{L}))\s*(\d{1,4})(?![\d.,:])/gu, '$1 bis $2');
    text = text.replace(/\b(Jahr|Jahre|Jahres|Jahren|seit|anno|Sommer|Winter|Frühjahr|Herbst)(\s+)(1[1-9]\d\d)(?!\d|[.,]\d)/gi,
      (_, word, space, year) => word + space + spokenYear(year));
    text = text.replace(/\b(1[1-9]\d\d)er\b/g, (_, year) => spokenYear(year) + 'er');
    text = text.replace(/(\d)\s*%/g, '$1 Prozent').replace(/(\d)\s*°C\b/g, '$1 Grad');
    for (const [pattern, words] of ABBREVIATIONS) text = text.replace(pattern, words);
    // "der 3. Termin" → "der dritte Termin"; only after such words, not in "Tee 2. Kaffee".
    text = text.replace(/(?<![\p{L}])(\p{L}+)(\s+)(\d{1,3})\.\s+(?=\p{Lu})/gu, (all, word, space, number) =>
      ORDINAL_AFTER.has(word.toLowerCase()) && Number(number) > 0 ? `${word}${space}${germanOrdinal(Number(number), word)} ` : all);
    text = text.replace(/(?<![\d.,])\d{1,3}(?:\.\d{3})+(?![\d.,]*\d)/g, number => number.replace(/\./g, ''));
    text = text.replace(/\s*&\s*/g, ' und ');
  }
  // A list mark at the start of a piece is not read: "- Milch", "2. Brot".
  // "1. FC Köln" is a name, not a list mark.
  if (language !== 'en') text = text.replace(/^\s*(\d{1,2})\.\s+(?=[A-ZÄÖÜ]{2,}\b)/u, (_, number) => germanOrdinal(Number(number)) + ' ');
  text = text.replace(/^\s*(?:[-–—•*+▪◦]|\d{1,2}[.)])\s+/u, '');
  text = text.replace(/\s+/g, ' ').replace(/\s+([,.!?;:])/g, '$1').replace(/([,;:])(?:\s*[,;:])+/g, '$1')
    .replace(/^[\s,;:]+|[\s,;:]+$/g, '');
  return /[\p{L}\p{N}]/u.test(text) ? text : '';
}

// Ignore repeated runs of words from the sentence playing during capture.
// Sharing individual words with the sentence is common in a correction.
// The output may hold several wordings of the same sentence, one per line
// (what the chat shows and what the voice says).
export function isVoiceEcho(transcript, output) {
  const phrase = value => (String(value || '').toLowerCase().normalize('NFC').match(/[\p{L}\p{N}]+/gu) || []).join(' ');
  const heard = phrase(transcript);
  return !heard || String(output || '').split('\n').some(wording => ` ${phrase(wording)} `.includes(` ${heard} `));
}

export function voiceInForeground() {
  return !document.hidden && window.__myaiAndroidAudioForeground !== false;
}

// Sprachmodus E1: after MyAI read a card aloud, a clear spoken „Ja“
// answers it. Only fixed short answers count; anything else that starts like an
// answer is asked again, and a new request goes to the chat as usual.
export const SPOKEN_WINDOW_MS = 8000;
export const SPOKEN_GUARD_MS = 300;
// Review 3.12.: only Silero-confirmed speech of at least this length can answer a card.
export const SPOKEN_MIN_SPEECH_MS = 400;
const SPOKEN_YES = new Set(['nur dieses mal', 'nur diesmal', 'ja nur dieses mal', 'ja nur diesmal', 'ja dieses mal',
  'ja diesmal', 'nur einmal', 'ja nur einmal', 'einmal', 'ja einmal', 'ja', 'ja bitte', 'ja gerne', 'ja gern', 'ja genau', 'ja klar', 'ja richtig', 'ja passt',
  'ja das passt', 'ja mach das', 'ja mach das bitte', 'ja bitte mach das', 'ja mach es', 'ja mach es bitte', 'ja mach',
  'ja bitte machen', 'ja machen', 'jawohl', 'mach das', 'mach das bitte', 'bitte mach das',
  'yes', 'yes please', 'yes do it', 'yes go ahead']);
const SPOKEN_NO = new Set(['nein', 'nein danke', 'nee', 'nö', 'nein abbrechen', 'abbrechen', 'bitte abbrechen',
  'lieber nicht', 'nein lieber nicht', 'nicht machen', 'nein nicht machen', 'nein bitte nicht', 'bitte nicht',
  'no', 'no thanks', 'no thank you', 'cancel']);
// Only an explicit wish gives a lasting right: „Ja, künftig (ohne Fragen)“, „immer“, „dauerhaft“.
// A plain „Ja“ never does; „nicht immer“, „nein“ or anything more is asked again.
const SPOKEN_ALWAYS = /^(?:ja\s+(?:bitte\s+|gerne\s+|gern\s+)?)?(?:k[üu]e?nftig|immer|dauerhaft|f[üu]r immer)(?:\s+ohne fragen)?(?:\s+(?:bitte|gerne|gern|erlauben|machen))?$|^ja\s+(?:bitte\s+)?(?:ab jetzt|von nun an|ohne fragen)$/u;
const SPOKEN_LEAD = /^(?:ja|jaja|jawohl|jep|jo|joa|nein|nee|nö|ne|okay|ok|yes|yeah|no|nope|mach|abbrechen|lieber|nicht|bitte)(?:\s|$)/u;

function spokenWords(value) {
  return (String(value || '').toLowerCase().normalize('NFC').match(/[\p{L}\p{N}]+/gu) || []).join(' ');
}

// 'yes', 'always' (explicit lasting „Ja, künftig“), 'no', 'unclear' (ask again) or null (not an answer: a new request).
export function spokenDecision(value) {
  const text = spokenWords(value);
  if (!text) return null;
  if (SPOKEN_ALWAYS.test(text)) return 'always';
  if (SPOKEN_YES.has(text)) return 'yes';
  if (SPOKEN_NO.has(text)) return 'no';
  if (SPOKEN_LEAD.test(text) || text.split(' ').length <= 2) return 'unclear';
  return null;
}

// Fail closed: only speech that started after MyAI's own voice ended (plus a short
// tail) and within the window counts, and never words that repeat the read card.
// `open`: a card that waits in the chat without MyAI having just read it. There is no window
// and no read card to echo; only a whole, clear Ja/Nein counts, anything else is a new request.
export function spokenAnswer({text, startedAt, promptEndedAt, prompt = '', byModel = false, speechMs = 0, open = false}) {
  if (open) {
    const decision = spokenDecision(text);
    if (decision !== 'yes' && decision !== 'always' && decision !== 'no') return {decision: null, reason: 'other'};
    if (!byModel) return {decision: 'unclear', reason: 'no-vad'};
    if (!(speechMs >= SPOKEN_MIN_SPEECH_MS)) return {decision: 'unclear', reason: 'short'};
    return {decision, reason: 'heard'};
  }
  if (!Number.isFinite(startedAt) || !Number.isFinite(promptEndedAt)) return {decision: null, reason: 'not-armed'};
  if (startedAt - promptEndedAt > SPOKEN_WINDOW_MS) return {decision: null, reason: 'late'};
  const decision = spokenDecision(text);
  if (startedAt < promptEndedAt + SPOKEN_GUARD_MS) return {decision: decision && 'unclear', reason: 'echo'};
  // A noise Whisper turned into „Ja“: without Silero, or with too little speech, ask again.
  if ((decision === 'yes' || decision === 'always' || decision === 'no') && !byModel) return {decision: 'unclear', reason: 'no-vad'};
  if ((decision === 'yes' || decision === 'always' || decision === 'no') && !(speechMs >= SPOKEN_MIN_SPEECH_MS)) return {decision: 'unclear', reason: 'short'};
  if ((decision === 'yes' || decision === 'always' || decision === 'no') && spokenWords(text).split(' ').length >= 3 && isVoiceEcho(text, prompt)) {
    return {decision: 'unclear', reason: 'echo'};
  }
  return {decision, reason: decision ? 'heard' : 'other'};
}

// Sprachmodus E2: with headphones every spoken sentence interrupts MyAI;
// over a loudspeaker only „Stopp“ or the name does. Chosen by the output device, no switch;
// when in doubt it is the loudspeaker. Android reports its route (wired, USB or Bluetooth
// headphones); a browser only knows the device names it shows.
export const SPEAKER_PAUSE_MS = 300;
// Speaking over MyAI: from this much sound on the words are recognized. A short „Stopp“ or
// „Nein“ lasts 200 to 300 ms, a knock less; Silero already tells speech from noise and needs
// a moment to answer, so less of a word is counted with it. A spoken „Ja“ to a card keeps
// its own, stricter SPOKEN_MIN_SPEECH_MS.
const CUT_IN_MIN_MS = 160;
const CUT_IN_MIN_MODEL_MS = 100;
export function longEnoughToCutIn(speechMs, byModel) {
  return speechMs >= (byModel ? CUT_IN_MIN_MODEL_MS : CUT_IN_MIN_MS);
}
// Review 3.12.: only unambiguous headsets and Bluetooth/USB headphones count. A built-in jack
// („Kopfhörer (Realtek)“, front socket) may as well be a loudspeaker box: loudspeaker.
const WORN = /kopfh(?:ö|oe)rer|ohrh(?:ö|oe)rer|headphone|headset|earphone|earbud|airpods|\bbuds\b|in-ear/iu;
const WIRELESS = /bluetooth|airpods|\bbuds\b|earbuds|\busb\b|wireless|kabellos/iu;
const BUILT_IN = /realtek|front|frontbuchse|analog|line|lautsprecher|speaker|hdmi|display|monitor|freisprech|auto|car\b/iu;
function worn(label) {
  const name = String(label || '');
  return WORN.test(name) && WIRELESS.test(name) && !BUILT_IN.test(name);
}
export function outputRoute(devices, androidRoute) {
  if (androidRoute === 'headphones' || androidRoute === 'speaker') return androidRoute;
  const list = Array.isArray(devices) ? devices : [];
  const outputs = list.filter(device => device?.kind === 'audiooutput');
  // The default output is what plays MyAI; Chrome names it "Standard – …" / "Default – …".
  const playing = outputs.find(device => device.deviceId === 'default') || (outputs.length === 1 ? outputs[0] : null);
  if (playing) return worn(playing.label) ? 'headphones' : 'speaker';
  // Without listed outputs (e.g. Firefox), only an unambiguous headset microphone tells.
  const input = list.find(device => device?.kind === 'audioinput' && device.deviceId === 'default');
  return input && worn(input.label) ? 'headphones' : 'speaker';
}
// Tells one playing device from another (only compared, never stored): what was learned
// about the echo of one device says nothing about the next.
export function outputDevice(devices, androidRoute) {
  const outputs = (Array.isArray(devices) ? devices : []).filter(device => device?.kind === 'audiooutput');
  const playing = outputs.find(device => device.deviceId === 'default') || outputs[0];
  return [outputRoute(devices, androidRoute), playing?.groupId || '', playing?.label || ''].join('|');
}

// Every sentence interrupts, also over a loudspeaker.
// Echo (MyAI's own voice, as Whisper heard it back): at least 80 % of the heard words appear
// in the same order in one sentence that was read, after normalising numbers, umlauts and
// short forms and allowing one wrong letter in longer words. A single word is an echo only
// when the sentence playing has it. Only when that finds no echo, a sentence starting with
// „Nein“, „Stopp“, „Halt“, „Warte“, „Moment“ or the name is the person's; otherwise most
// content words (80 % of four or more) from what was read still count as echo.
const ECHO_FILLER = new Set(('der die das den dem des ein eine einen einem einer eines und oder aber doch nicht nein ja ' +
  'ist sind war waren bin bist wird werden hat haben am um im in an auf aus bei mit nach von vom zu zum zur fuer ueber ' +
  'es ich du er sie wir ihr mich dich mir dir uns euch so da dann noch schon auch nur wie was wer wo wann dass ' +
  'the a an and or but not no yes is are was be to of in on at it i you we he she they this that').split(' '));
const PERSON_FIRST = /^(?:nein|nee|stopp?|halt|warte|wart|moment|no|stop|wait)$/u;
const NUMBER_WORDS = ['null', 'eins', 'zwei', 'drei', 'vier', 'fuenf', 'sechs', 'sieben', 'acht', 'neun', 'zehn', 'elf', 'zwoelf',
  'dreizehn', 'vierzehn', 'fuenfzehn', 'sechzehn', 'siebzehn', 'achtzehn', 'neunzehn', 'zwanzig'];
const SHORT_FORMS = {dran: 'daran', drauf: 'darauf', drin: 'darin', drum: 'darum', drueber: 'darueber', lang: 'lange',
  gern: 'gerne', heut: 'heute', grad: 'gerade', mal: 'einmal', nen: 'einen', ne: 'eine', zwo: '2', halb: 'halb'};
function echoWord(word) {
  let value = word.toLowerCase().replace(/ä/g, 'ae').replace(/ö/g, 'oe').replace(/ü/g, 'ue').replace(/ß/g, 'ss');
  value = SHORT_FORMS[value] ?? value;
  const number = NUMBER_WORDS.indexOf(value);
  return number >= 0 ? String(number) : value;
}
// „Nein“, „Warte“, „Moment“ …: said by a person on purpose, however short.
export function startsCutIn(text) { return PERSON_FIRST.test(echoWords(text)[0] || ''); }
const echoWords = value => (String(value || '').normalize('NFC').match(/[\p{L}\p{N}]+/gu) || []).map(echoWord);
function sameWord(a, b) {
  if (a === b) return true;
  if (a.length < 4 || b.length < 4 || Math.abs(a.length - b.length) > 1) return false;
  // At most one letter apart (Whisper's small slips: „Termine“/„Termin“, „Zahnarzt“/„Zahnartz“ is two).
  let i = 0, j = 0, edits = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { i++; j++; continue; }
    if (++edits > 1) return false;
    if (a.length > b.length) i++; else if (b.length > a.length) j++; else { i++; j++; }
  }
  return edits + (a.length - i) + (b.length - j) <= 1;
}
// How many heard words appear in the same order in `said` (longest common subsequence).
function inOrder(heard, said) {
  const row = new Array(said.length + 1).fill(0);
  for (const word of heard) {
    let previous = 0;
    for (let j = 1; j <= said.length; j++) {
      const keep = row[j];
      row[j] = sameWord(word, said[j - 1]) ? previous + 1 : Math.max(row[j], row[j - 1]);
      previous = keep;
    }
  }
  return row[said.length];
}
// Two or three heard words are an echo only when they stand side by side in what was read.
function sideBySide(heard, said) {
  for (let start = 0; start + heard.length <= said.length; start++) {
    if (heard.every((word, index) => sameWord(word, said[start + index]))) return true;
  }
  return false;
}

// 'run' (three or more words, counts for the self-protection), 'near' (one or two words: an
// echo, but too short to tell MyAI it hears itself), 'mostly' or null. `minWords` raises the
// bar (headphones: from three words).
export function voiceEchoOf(transcript, wordings, name = '', playingNow = '', {minWords = 1} = {}) {
  const words = echoWords(transcript);
  if (!words.length || words.length < minWords) return null;
  const said = (Array.isArray(wordings) ? wordings : [wordings]).filter(Boolean).map(String)
    .flatMap(wording => wording.split('\n')).map(echoWords).filter(list => list.length);
  if (words.length === 1) {
    const current = String(playingNow || '').split('\n').flatMap(echoWords);
    return current.some(word => sameWord(words[0], word)) ? 'near' : null;
  }
  if (words.length <= 3) {
    if (said.some(list => sideBySide(words, list))) return words.length === 3 ? 'run' : 'near';
  } else if (said.some(list => inOrder(words, list) / words.length >= 0.8)) return 'run';
  const named = echoWords(name);
  if (PERSON_FIRST.test(words[0]) || (named.length && named.every((part, index) => words[index] === part))) return null;
  const content = words.filter(word => !ECHO_FILLER.has(word));
  if (content.length < 4) return null;
  const pool = new Set(said.flat().filter(word => !ECHO_FILLER.has(word)));
  return content.filter(word => pool.has(word)).length / content.length >= 0.8 ? 'mostly' : null;
}
