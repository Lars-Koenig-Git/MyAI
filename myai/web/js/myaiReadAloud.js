// „Vorlesen“ an jeder Antwort (Funktionsprüfung 3.12.): the same local voice as the voice mode
// (Piper, /api/myai/voice/synthesize), sentence by sentence, said the way people say dates and
// amounts. Only one answer reads at a time; „Vorlesen beenden“ or a new start stops it.
import { voiceFor } from './myaiVoiceChoice.js?v=20261222v13';
import { speakableText, takeSpeechSentences } from './myaiVoiceFlow.js?v=20261203v1';

const RATE_SETTING = 'myai-voice-rate';
const LONG_START = 100;
const MAX_SENTENCE = 4000;  // the server's limit per request (voice.MAX_TEXT)
let ready = null;  // null: not known yet, then the server's answer
let current = null;  // {element, stopped, audio, stopButton}
const USED = 'myai-read-aloud-used';
const STAYS_WARM = 5 * 60 * 1000;
let warmedAt = 0;

// Loading the voice is what takes long before the first word. It is loaded as soon as somebody reaches for
// „Vorlesen“, and after an answer for those who have used it before.
export async function warmReadAloud() {
  if (Date.now() - warmedAt < STAYS_WARM) return;
  warmedAt = Date.now();
  if (!ready) await checkVoice();
  if (!ready) return;
  fetch('/api/myai/voice/warmup?target=tts&voice=' + encodeURIComponent(voiceFor('de')),
    {method: 'POST', credentials: 'same-origin'}).catch(() => { warmedAt = 0; });
}

function usedBefore() {
  try { return window.localStorage.getItem(USED) === '1'; } catch (_) { return false; }
}

async function checkVoice() {
  try {
    const response = await fetch('/api/myai/voice/status', {credentials: 'same-origin', cache: 'no-store'});
    ready = response.ok ? (await response.json()).tts === true : false;
  } catch (_) {
    ready = false;
  }
  return ready;
}

export function isReading(element) {
  return Boolean(current && current.element === element && !current.stopped);
}

function rate() {
  try {
    const value = Number(window.localStorage.getItem(RATE_SETTING));
    if (value >= 0.8 && value <= 1.5) return value;
  } catch (_) {}
  return 1;
}

// The answer as sentences for the voice; code, links and tool blocks were removed by the caller.
// A long first sentence starts with its first clause, so the first word comes sooner.
export function readAloudSentences(text) {
  const sentences = takeSpeechSentences(String(text || ''), {final: true}).sentences;
  const clause = sentences[0]?.length > LONG_START
    ? takeSpeechSentences(sentences[0].replace(/[.!?…]+$/, ''), {early: true}).sentences[0] : '';
  if (clause) sentences.splice(0, 1, clause, sentences[0].slice(clause.length).replace(/^[\s,;:–—]+/, ''));
  return sentences
    .map(sentence => speakableText(sentence, 'de').slice(0, MAX_SENTENCE))
    .filter(sentence => sentence.trim());
}

function showStop(run) {
  const actions = run.element.querySelector('.msg-footer .msg-actions');
  if (!actions) return;
  const stop = document.createElement('button');
  stop.type = 'button';
  stop.className = 'msg-action-btn myai-read-stop';
  stop.textContent = '■ Stimme wird vorbereitet …';
  stop.title = 'Vorlesen beenden';
  stop.addEventListener('click', event => { event.stopPropagation(); stopReadAloud(); });
  actions.prepend(stop);
  run.stopButton = stop;
}

function finish(run) {
  run.stopped = true;
  run.audio?.pause();
  run.stopButton?.remove();
  run.element.classList.remove('myai-reading');
  if (current === run) current = null;
}

export function stopReadAloud() {
  if (current) finish(current);
}

// Never aborted: the server ends the voice with a broken off sentence, and the next start would load it again.
function fetchSentence(sentence) {
  return fetch('/api/myai/voice/synthesize', {
    method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({text: sentence, voice: voiceFor('de')}),
  }).then(response => {
    if (!response.ok) throw new Error('voice');
    return response.blob();
  });
}

function play(run, blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    audio.playbackRate = rate();
    run.audio = audio;
    let settled = false;
    const done = error => {
      if (settled) return;
      settled = true;
      URL.revokeObjectURL(url);
      if (run.audio === audio) run.audio = null;
      error ? reject(error) : resolve();
    };
    audio.addEventListener('ended', () => done(), {once: true});
    // „pause“ also comes right before „ended“; only a stop ends the sentence here.
    audio.addEventListener('pause', () => { if (run.stopped) done(); });
    audio.addEventListener('error', () => done(new Error('audio')), {once: true});
    Promise.resolve(audio.play()).catch(done);
  });
}

// Starts reading this answer, or stops it when it is already reading.
export async function toggleReadAloud(element, text, {notify} = {}) {
  if (isReading(element)) { stopReadAloud(); return; }
  stopReadAloud();
  const sentences = readAloudSentences(text);
  if (!sentences.length) { notify?.('In dieser Antwort gibt es nichts zum Vorlesen.'); return; }
  // The voice mode would hear the reading; reading aloud ends it (its dictation stays in the input).
  if (document.querySelector('#voice-mode-btn[aria-pressed="true"]')) {
    window.dispatchEvent(new CustomEvent('myai:voice-stop', {detail: {preserveDraft: true}}));
  }
  const run = {element, stopped: false, audio: null, stopButton: null};
  current = run;
  element.classList.add('myai-reading');
  showStop(run);
  try { window.localStorage.setItem(USED, '1'); } catch (_) {}
  try {
    let next = fetchSentence(sentences[0]);
    for (let index = 0; index < sentences.length && !run.stopped; index++) {
      const blob = await next;
      if (run.stopped) break;
      // The next sentence is prepared while this one plays.
      next = index + 1 < sentences.length ? fetchSentence(sentences[index + 1]) : null;
      next?.catch(() => {});
      if (run.stopButton) run.stopButton.textContent = '■ Vorlesen beenden';
      await play(run, blob);
    }
  } catch (error) {
    if (!run.stopped) {
      if (ready === null) await checkVoice();
      notify?.(ready === false
        ? 'Die Stimme zum Vorlesen ist auf diesem Gerät nicht eingerichtet.'
        : 'Vorlesen hat nicht geklappt. Versuche es noch einmal.');
    }
  } finally {
    warmedAt = Date.now();
    finish(run);
  }
}

// Speaking to MyAI or opening another chat ends the reading.
document.addEventListener('click', event => {
  if (current && event.target?.closest?.('#voice-mode-btn')) stopReadAloud();
}, true);
for (const reach of ['pointerover', 'pointerdown', 'focusin']) {
  document.addEventListener(reach, event => {
    if (event.target?.closest?.('.myai-read-aloud-btn')) warmReadAloud();
  }, {passive: true});
}
window.addEventListener('myai:reply-finished', () => { if (usedBefore()) warmReadAloud(); });
window.addEventListener('myai:session-changed', stopReadAloud);
window.addEventListener('pagehide', stopReadAloud);
