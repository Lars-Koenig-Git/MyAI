// Foreground MyAI voice: local Whisper and local Piper/Thorsten only.
import { mountVoiceChoice, recognitionMode, voiceFor } from './myaiVoiceChoice.js?v=20261222v13';
import { VadStream, vadReady } from './myaiVoiceVad.js'; // no ?v=: the tests share this module instance
import { mountMicTest, levelFraction, shouldWarnNoSound, SOUND_RMS } from './myaiVoiceMic.js?v=20261221v2';
import { mountVoiceDictionary } from './myaiVoiceDictionary.js?v=20261221v2';
import { PreRoll, SPEAKER_PAUSE_MS, SPOKEN_MIN_SPEECH_MS, VAD_START, VoiceActivityGate, voiceAddress, voiceEchoOf, isVoiceEcho, longEnoughToCutIn, outputDevice, outputRoute, speakableText, speechReplyLanguage, spokenAnswer, spokenDecision, splitVoiceSendCommand, splitVoiceWakePhrase, startsCutIn, takeSpeechSentences, voiceControl, voiceInForeground } from './myaiVoiceFlow.js?v=20261203v1';

const MAX_RECORDING_MS = 30000;
const DIALOG_IDLE_MS = 60000;
const MAX_WAKE_PHRASE_MS = 8000;
const STT_REWARM_MS = 120000;
const MAX_RESPONSE_CHARS = 4000;
const MAX_DICTATION_CHARS = 8000;
// Diktat: a pause this long ends one piece of text (a little longer than in conversation: people think while dictating).
const DICTATION_PAUSE_MS = 1000;
const NO_SOUND_HINT = 'Ich höre nichts. Ist das Mikrofon stumm geschaltet oder das falsche ausgewählt?';
// Audio kept from BEFORE the moment the voice detector first answered „speech“. Silero needs
// about 100 to 250 ms of a sound to be sure, the gate waits 100 ms more, and a busy computer
// adds delay; a sentence's first words live exactly in that time (Runde 2: „Was steht morgen
// an?“ became „Guten Morgen an.“). Counted back from the first detection, not from the start.
const PRE_ROLL_MS = 500;
const WAKE_PRE_ROLL_MS = 700;
const LANGUAGE_SETTING = 'myai-voice-language';
const RATE_SETTING = 'myai-voice-rate';
const DIALOGUE_SETTING = 'myai-voice-dialogue';
const COMMAND_SETTING = 'myai-voice-send-by-command';
const INTERRUPT_SETTING = 'myai-voice-allow-interruption';
const INTERRUPT_MODE_SETTING = 'myai-voice-interrupt-mode';
const DUCKED = 0.3;
// Never says „Stopp“ itself: heard back, that word would stop the answer.
const SELF_HEARD = 'Ich höre mich selbst. Sag meinen Namen, wenn du mich unterbrechen willst.';
const LANGUAGES = [['de', 'Deutsch'], ['en', 'English'], ['auto', 'Automatisch']];
// Sending after a pause waits this long after the last sound. Pauses inside a
// sentence (breath, "ähm") stay well under a second; 1.2 s reads as "fertig".
// The recorder keeps listening while recognition runs, so speech that resumes
// within that time still joins the same message.
export const SEND_PAUSE_MS = 1200;
const COMMAND_HINT = 'Sag „senden“, wenn du fertig bist – oder tippe auf den Pfeil.';
const PAUSE_HINT = '(sende nach einer kurzen Pause)';
// Shorter sounds are noise (knock, click). A crisp „Ja.“ is still longer.
const MIN_SPEECH_MS = 250;
// Whisper invents „Vielen Dank.“ for short noises; said for real it takes longer.
const PHANTOM_THANKS_MS = 500;
const PHANTOM_THANKS = /^vielen dank[.!]?$/iu;
// Said, not only shown: a hands-free listener hears what happened and the conversation goes on.
const NOTES = {
  failed: {de: 'Das hat gerade nicht geklappt. Details stehen im Chat.', en: 'That did not work just now. Details are in the chat.'},
  empty: {de: 'Die Antwort steht im Chat. Bitte schau dort nach.', en: 'The answer is in the chat. Please have a look there.'},
  long: {de: 'Die Antwort ist sehr lang. Den Rest findest du im Chat.', en: 'The answer is very long. The rest is in the chat.'},
};
const LASTING_BY_HAND = 'Dauerhaft erlauben geht nur von Hand, in den Einstellungen unter Protokoll und Rechte.';
// After stopping: MyAI no longer knows the answer, and it had started something that changes data.
const ACTION_UNSURE = 'Ich weiß nicht sicher, ob die letzte Aktion noch ausgeführt wurde. Bitte sieh kurz nach.';
const NOT_SENT = 'Nicht gesendet. Details stehen im Chat.';
// Sprachmodus E1: what the voice adds to a card it reads, and its answers.
const CARD = {
  ask: 'Sag Ja oder Nein.',
  again: 'Ich habe dich nicht sicher verstanden. Sag bitte nur Ja oder Nein, oder tippe auf den Knopf.',
  open: 'Dann lasse ich die Karte im Chat offen.',
  gone: 'Darüber ist schon entschieden.',
  several: count => `Im Chat warten ${count} Karten auf deine Entscheidung. Bitte tippe dort auf die Knöpfe.`,
  button: 'Dafür tippe bitte auf den Knopf auf der Karte.',
  tap: 'Zum Bestätigen tippe bitte auf den Knopf auf der Karte.',
  clearer: 'Ich habe dich nicht sicher gehört. Sag bitte deutlich Ja oder Nein, oder tippe auf den Knopf.',
};
// One fixed short sentence while a tool runs, at most once per answer, and only when the
// real answer has not begun by then: a fast tool answers without it.
export const TOOL_PHRASE_DELAY_MS = 900;
const TOOL_PHRASES = {
  manage_calendar: ['Moment, ich kümmere mich um den Kalender.', 'One moment, I am looking after the calendar.'],
  manage_todos: ['Moment, ich kümmere mich um die Aufgaben.', 'One moment, I am looking after your tasks.'],
  manage_notes: ['Moment, ich kümmere mich um die Notizen.', 'One moment, I am looking after your notes.'],
  manage_mail: ['Moment, ich kümmere mich um die Mails.', 'One moment, I am looking after your mail.'],
  manage_contacts: ['Moment, ich sehe in den Kontakten nach.', 'One moment, I am checking your contacts.'],
  search_photos: ['Moment, ich suche die Fotos.', 'One moment, I am looking for the photos.'],
  manage_documents: ['Moment, ich kümmere mich um die Dokumente.', 'One moment, I am looking after your documents.'],
  manage_memory: ['Moment, ich kümmere mich um meine Erinnerungen.', 'One moment, I am looking after my memory.'],
  manage_schedules: ['Moment, ich kümmere mich um die Automationen.', 'One moment, I am looking after the automations.'],
  web_search: ['Moment, ich suche im Internet.', 'One moment, I am searching the web.'],
  web_fetch: ['Moment, ich lese die Seite.', 'One moment, I am reading the page.'],
  search_chats: ['Moment, ich sehe in früheren Gesprächen nach.', 'One moment, I am checking earlier conversations.'],
  delegate_task: ['Moment, das dauert etwas.', 'One moment, this takes a little longer.'],
  delegate_team: ['Moment, das dauert etwas.', 'One moment, this takes a little longer.'],
  start_work: ['Moment, das dauert etwas.', 'One moment, this takes a little longer.'],
};
// Developer view: the last few voice turns, times only (no words).
export const TIMING_KEY = 'myai-voice-timings';
const TIMING_TURNS = 5;

// Saved at the first sound; a short sentence that fills a tool wait can sound before the model's first
// text, so the same record is saved again (same `at`) when that text arrives and when the answer itself
// sounds. `fillerSound` is that short sentence (or null), `contentSound` the first words of the answer.
function saveTiming(timing) {
  const since = at => (Number.isFinite(at) && Number.isFinite(timing.speechEnd) ? Math.max(0, Math.round(at - timing.speechEnd)) : null);
  timing.savedAt ??= Date.now();
  const record = {at: timing.savedAt, recognized: since(timing.recognized), firstText: since(timing.firstText),
    firstSound: since(timing.firstSound), fillerSound: since(timing.fillerSound), contentSound: since(timing.contentSound)};
  let list = [];
  try { list = JSON.parse(window.localStorage.getItem(TIMING_KEY) || '[]'); } catch (_) {}
  if (!Array.isArray(list)) list = [];
  list = [record, ...list.filter(item => item?.at !== record.at)].slice(0, TIMING_TURNS);
  try { window.localStorage.setItem(TIMING_KEY, JSON.stringify(list)); } catch (_) {}
  window.dispatchEvent(new CustomEvent('myai:voice-timing', {detail: record}));
}

// A soft short tone when a spoken request goes out: "verstanden, ich arbeite".
let cueContext = null;
export function playWorkingCue() {
  try {
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!AudioContext) return;
    cueContext ||= new AudioContext();
    if (typeof cueContext.createOscillator !== 'function') return;
    void cueContext.resume?.();
    const start = cueContext.currentTime + 0.02;
    const tone = cueContext.createOscillator(), volume = cueContext.createGain();
    tone.type = 'sine';
    tone.frequency.setValueAtTime(660, start);
    tone.frequency.setValueAtTime(880, start + 0.09);
    volume.gain.setValueAtTime(0.0001, start);
    volume.gain.exponentialRampToValueAtTime(0.05, start + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.0001, start + 0.22);
    tone.connect(volume).connect(cueContext.destination);
    tone.start(start); tone.stop(start + 0.24);
  } catch (_) { /* a missing tone never stops the conversation */ }
}

// Plain explanations instead of the browser's own error text.
export function microphoneProblem(error, android = navigator.userAgent?.includes('MyAIAndroid')) {
  const name = error?.name || '';
  if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError') {
    return {text: 'Mikrofon ist gesperrt. So erlaubst du es:', steps: android ? [
      'Öffne die Android-Einstellungen → Apps → MyAI → Berechtigungen.',
      'Tippe auf „Mikrofon“ und wähle „Bei Nutzung der App zulassen“.',
      'Komm zurück und tippe wieder auf „Sprechen“.',
    ] : [
      'Klicke oben links in der Adresszeile auf das Schloss- oder Einstellungssymbol.',
      'Stell „Mikrofon“ auf „Zulassen“ und lade die Seite neu.',
      'Tippe dann wieder auf „Sprechen“.',
    ]};
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError' || name === 'DevicesNotFoundError') {
    return {text: 'Kein Mikrofon gefunden. So klappt es:', steps: [
      'Schließ ein Mikrofon oder Headset an oder schalte es ein.',
      'Wähle es im Pfeil-Menü neben „Sprechen“ unter „Mikrofon“ aus.',
      'Tippe dann wieder auf „Sprechen“.',
    ]};
  }
  if (name === 'NotReadableError' || name === 'TrackStartError' || name === 'AbortError') {
    return {text: 'Das Mikrofon wird gerade von einem anderen Programm benutzt.', steps: [
      'Beende Anrufe oder Aufnahmen in anderen Programmen.',
      'Tippe dann wieder auf „Sprechen“.',
    ]};
  }
  return null;
}


function readSwitch(key, fallback) {
  try { return (window.localStorage.getItem(key) ?? (fallback ? '1' : '0')) === '1'; }
  catch (_) { return fallback; }
}

function saveSwitch(key, checked) {
  try { window.localStorage.setItem(key, checked ? '1' : '0'); } catch (_) {}
}

export function initMyaiVoice({sendMessage, canSend, saveDraft, prepareRecording, stopReply, getAssistantName,
  commandDialogue = false, sendByCommand = commandDialogue, sendPauseMs = null, composerDraft, cue = null,
  spokenOffers = null, openOffers = null, getPersonaId = null, toolPhraseDelayMs = TOOL_PHRASE_DELAY_MS}) {
  const button = document.querySelector('#voice-mode-btn');
  if (!button) return;

  const panel = document.createElement('div');
  panel.id = 'myai-voice-controls';
  const status = document.createElement('span');
  status.id = 'myai-voice-status';
  status.setAttribute('role', 'status');
  const language = document.createElement('select');
  language.id = LANGUAGE_SETTING;
  language.setAttribute('aria-label', 'Gesprächssprache');
  for (const [value, label] of LANGUAGES) {
    const option = document.createElement('option'); option.value = value; option.textContent = label; language.append(option);
  }
  language.value = 'de';
  try {
    const saved = window.sessionStorage.getItem(LANGUAGE_SETTING);
    if (LANGUAGES.some(([value]) => saved === value)) language.value = saved;
  } catch (_) {}
  let automaticReplyLanguage = language.value === 'en' ? 'en' : 'de';
  language.addEventListener('change', () => {
    try { window.sessionStorage.setItem(LANGUAGE_SETTING, language.value); } catch (_) {}
    if (language.value !== 'auto') automaticReplyLanguage = language.value;
  });
  const microphone = document.createElement('select');
  microphone.id = 'myai-voice-input';
  microphone.setAttribute('aria-label', 'Mikrofon');
  const defaultMic = document.createElement('option');
  defaultMic.value = ''; defaultMic.textContent = 'Systemmikrofon';
  microphone.append(defaultMic);
  const headset = document.createElement('a');
  headset.id = 'myai-voice-headset';
  headset.href = '/myai/android/headset-permission';
  headset.textContent = 'Bluetooth-Headset freigeben';
  headset.hidden = true;
  const headsetHint = document.createElement('span');
  headsetHint.id = 'myai-voice-headset-hint';
  headsetHint.hidden = !navigator.userAgent?.includes('MyAIAndroid');
  headsetHint.textContent = 'Bluetooth: Die Auswahl bestätigt nicht, dass Android das Headset-Mikrofon verwendet.';
  const level = document.createElement('meter');
  level.id = 'myai-voice-level'; level.min = 0; level.max = 0.1; level.value = 0;
  level.setAttribute('aria-label', 'Lautstärke am Mikrofon');
  // Review 3.12.: the choices say what they are.
  const field = (text, control, id) => {
    const label = document.createElement('label');
    label.className = 'myai-voice-field'; label.id = id;
    label.append(document.createTextNode(text), control);
    return label;
  };
  const languageLabel = field('Sprache', language, 'myai-voice-language-label');
  const microphoneLabel = field('Mikrofon', microphone, 'myai-voice-input-label');

  const dialogLabel = document.createElement('label');
  const dialog = document.createElement('input');
  dialog.type = 'checkbox'; dialog.id = 'myai-voice-dialog';
  dialogLabel.className = 'myai-voice-option';
  const dialogHint = document.createElement('small');
  dialogHint.className = 'myai-voice-option-hint';
  dialogHint.textContent = 'Nach jeder Antwort hört MyAI wieder zu.';
  dialogLabel.append(dialog, document.createTextNode(' Gesprächsmodus'), dialogHint);
  // One control. „Mit jedem Satz“ (default), „Nur mit ‚Stopp‘ oder meinem
  // Namen“ or „Aus“; an older unticked „unterbrechen“ box becomes „Aus“.
  const interruptMode = document.createElement('select');
  interruptMode.id = 'myai-voice-interrupt-mode';
  for (const [value, text] of [['every', 'Mit jedem Satz'], ['command', 'Nur mit „Stopp“ oder meinem Namen'], ['off', 'Aus']]) {
    const option = document.createElement('option'); option.value = value; option.textContent = text; interruptMode.append(option);
  }
  interruptMode.value = readSwitch(INTERRUPT_SETTING, commandDialogue) ? 'every' : 'off';
  try {
    const stored = window.localStorage.getItem(INTERRUPT_MODE_SETTING);
    if (['every', 'command', 'off'].includes(stored)) interruptMode.value = stored;
  } catch (_) {}
  const interruptModeLabel = field('Unterbrechen', interruptMode, 'myai-voice-interrupt-mode-label');
  const interruptHint = document.createElement('small');
  interruptHint.className = 'myai-voice-option-hint';
  interruptModeLabel.append(interruptHint);
  const nameInterrupt = () => {
    interruptHint.textContent = {
      every: `Du kannst ${spokenName()} jederzeit unterbrechen: einfach losreden.`,
      command: `Sag „Stopp“ oder „${spokenName()}“, um ${spokenName()} zu unterbrechen.`,
      off: `${spokenName()} spricht zu Ende. Anhalten kannst du mit dem Knopf „Stopp“.`,
    }[interruptMode.value];
  };
  nameInterrupt();
  // Paused for this answer only (microphone lost, too long); the choice itself stays.
  const interrupt = {checked: interruptMode.value !== 'off'};
  const commandLabel = document.createElement('label');
  const commandOnly = document.createElement('input');
  commandOnly.type = 'checkbox'; commandOnly.id = 'myai-voice-command-only';
  // Only a stored choice keeps sending by command; otherwise a pause sends.
  commandOnly.checked = readSwitch(COMMAND_SETTING, sendByCommand);
  commandLabel.className = 'myai-voice-option';
  const commandHint = document.createElement('small');
  commandHint.className = 'myai-voice-option-hint';
  commandHint.textContent = 'Gesendet wird erst, wenn du „Senden“ sagst, nicht schon nach einer Pause.';
  commandLabel.append(commandOnly, document.createTextNode(' Erst per Sprachbefehl senden'), commandHint);
  const rateLabel = document.createElement('label');
  rateLabel.className = 'myai-voice-rate-field';
  const rateCaption = document.createElement('span');
  rateCaption.className = 'myai-voice-rate-caption';
  rateCaption.textContent = 'Vorlesetempo ';
  const rate = document.createElement('input');
  rate.type = 'range'; rate.min = '0.8'; rate.max = '1.5'; rate.step = '0.05'; rate.value = '1.0';
  rate.id = RATE_SETTING; rate.setAttribute('aria-label', 'Vorlesetempo');
  try {
    const saved = Number(window.localStorage.getItem(RATE_SETTING));
    if (saved >= Number(rate.min) && saved <= Number(rate.max)) rate.value = String(saved);
  } catch (_) {}
  const rateFormat = new Intl.NumberFormat('de-DE', {minimumFractionDigits:1, maximumFractionDigits:2});
  const rateValue = document.createElement('span');
  rateValue.id = 'myai-voice-rate-value';
  const showRate = () => { rateValue.textContent = rateFormat.format(Number(rate.value)) + '×'; };
  showRate();
  // „Vorlesetempo 1,05×“ stays on one line, the slider below it.
  rateCaption.append(rateValue);
  rateLabel.append(rateCaption, rate);

  const stop = document.createElement('button');
  stop.id = 'myai-voice-stop'; stop.type = 'button'; stop.textContent = 'Stopp'; stop.hidden = true;
  const wake = document.createElement('input');
  wake.type = 'checkbox'; wake.id = 'myai-voice-wake'; wake.autocomplete = 'off'; wake.checked = false;
  const wakeLabel = document.createElement('label');
  wakeLabel.append(wake, document.createTextNode(' Bei geöffneter App auf Namen hören'));
  // Diktat: one clear button at the top; it only writes into the input box and never sends.
  const dictate = document.createElement('button');
  dictate.id = 'myai-voice-dictate'; dictate.type = 'button'; dictate.className = 'myai-voice-dictate';
  dictate.textContent = 'Ins Eingabefeld diktieren';
  dictate.title = 'Du sprichst, der Text landet im Eingabefeld. Gesendet wird erst, wenn du selbst sendest.';
  panel.append(dictate, languageLabel, microphoneLabel, headset, headsetHint, dialogLabel, interruptModeLabel, commandLabel, rateLabel, wakeLabel, stop, status);
  // Weitere Stimmen: which voice speaks, loaded here on choice.
  const voiceChoice = mountVoiceChoice(panel);
  // Mikrofon testen (with the level) and the own word list; both closed until wanted.
  const micTest = mountMicTest(panel, {
    meter: level,
    getDeviceId: () => microphone.value,
    describeError: microphoneProblem,
    isBusy: () => Boolean(capture || opening || pendingStream || dictating || dialogEnabled || wake.checked),
    openStream: ({deviceId}) => {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Dieser Browser kann das Mikrofon nicht nutzen.');
      const constraints = {echoCancellation: true, noiseSuppression: true};
      if (deviceId) constraints.deviceId = {exact: deviceId};
      return navigator.mediaDevices.getUserMedia({audio: constraints, video: false});
    },
    createContext: () => {
      const AudioContext = window.AudioContext || window.webkitAudioContext;
      if (!AudioContext) throw new Error('Mikrofon-Aktivitätserkennung wird hier nicht unterstützt.');
      return new AudioContext();
    },
    onOpened: () => { void refreshMicrophones(); },
  });
  const voiceDictionary = mountVoiceDictionary(panel);
  const speakingVoice = spoken => voiceFor(spoken === 'en' ? 'en' : 'de', getPersonaId?.() || '');
  // One piece to say. Its language and voice are fixed here: what changes later (the answer's
  // language, the chosen personality) only counts for pieces that are not waiting yet.
  const speechPiece = (text, spoken, extra = {}) => ({text, language: spoken === 'en' ? 'en' : 'de', voice: speakingVoice(spoken), ...extra});
  const settings = document.querySelector('#myai-voice-settings');
  if (settings) {
    settings.append(panel);
    // Review 3.12.: open, the settings float above the whole input box (moved to <body> like
    // the + menu, so no chat message covers them), cut nothing and cover none of the box.
    const place = () => {
      const bar = button.closest('.chat-input-bar');
      if (!settings.open || !bar?.getBoundingClientRect) return;
      const box = bar.getBoundingClientRect();
      panel.style.bottom = Math.max(8, window.innerHeight - box.top + 8) + 'px';
      panel.style.right = Math.max(8, window.innerWidth - box.right) + 'px';
      panel.style.maxHeight = Math.max(140, box.top - 16) + 'px';
    };
    const float = open => {
      if (!document.body?.append) return;
      if (open) { document.body.append(panel); panel.classList.add('myai-voice-floating'); place(); }
      else {
        panel.classList.remove('myai-voice-floating');
        for (const name of ['bottom', 'right', 'maxHeight']) panel.style[name] = '';
        settings.append(panel);
      }
    };
    settings.addEventListener('toggle', () => {
      float(settings.open);
      if (settings.open) { vadReady(); void voiceChoice.refresh(); void voiceDictionary.refresh(); }
      else micTest.cancel();
    });
    window.addEventListener('resize', place);
    document.addEventListener('click', event => {
      if (settings.open && !event.target.closest('.myai-voice-picker, #myai-voice-controls')) settings.open = false;
    }, {capture:true});
    const escape = event => {
      if (event.key !== 'Escape' || !settings.open) return;
      event.stopPropagation();
      settings.open = false;
      settings.querySelector('summary')?.focus();
    };
    settings.addEventListener('keydown', escape);
    panel.addEventListener('keydown', escape);
  } else {
    const bottom = button.closest('.chat-input-bottom');
    if (bottom) bottom.after(panel);
    else button.parentElement.append(panel);
  }

  // U5c: a visible status line at the composer while voice is active.
  const live = document.createElement('div');
  live.id = 'myai-voice-live'; live.className = 'myai-voice-live'; live.hidden = true;
  live.setAttribute('role', 'status'); live.setAttribute('aria-live', 'polite');
  const liveDot = document.createElement('span'); liveDot.className = 'myai-voice-live-dot'; liveDot.setAttribute('aria-hidden', 'true');
  const liveBody = document.createElement('div'); liveBody.className = 'myai-voice-live-body';
  const liveText = document.createElement('strong'); liveText.className = 'myai-voice-live-text';
  const liveHint = document.createElement('span'); liveHint.className = 'myai-voice-live-hint';
  const liveSteps = document.createElement('ol'); liveSteps.className = 'myai-voice-live-steps'; liveSteps.hidden = true;
  // The live level: is the microphone hearing me?
  const liveLevel = document.createElement('div');
  liveLevel.className = 'myai-voice-live-level'; liveLevel.hidden = true; liveLevel.setAttribute('aria-hidden', 'true');
  const liveLevelBar = document.createElement('span');
  liveLevel.append(liveLevelBar);
  liveBody.append(liveText, liveHint, liveLevel, liveSteps);
  const liveStop = document.createElement('button');
  liveStop.type = 'button'; liveStop.id = 'myai-voice-live-stop'; liveStop.className = 'myai-voice-live-stop';
  liveStop.textContent = 'Stopp';
  live.append(liveDot, liveBody, liveStop);
  // Like every note from MyAI, the voice line stands above the input box.
  const composerBar = button.closest('.chat-input-bar');
  const notices = document.querySelector('#myai-composer-notices');
  if (notices) notices.prepend(live);
  else if (composerBar) composerBar.before(live);

  let liveTimer = null;
  function showLive(text, state, help) {
    const active = state !== 'idle' && state !== 'paused';
    clearTimeout(liveTimer);
    // Short notes such as "Gestoppt." disappear by themselves; problems stay.
    if (state === 'idle' && text && !help) liveTimer = setTimeout(() => { if (phase === 'idle') live.hidden = true; }, 6000);
    let headline = '', hint = '';
    if (help) { headline = help.text; }
    else if ((state === 'recording' || state === 'paused' || state === 'idle') && pendingOffer && !help) {
      // E1: while a read card waits, the line says what to do.
      headline = pendingOffer.offer.voice ? 'Sag Ja oder Nein …' : 'Bitte auf der Karte tippen';
      hint = pendingOffer.offer.voice ? 'oder tippe auf den Knopf auf der Karte.' : pendingOffer.offer.hint || CARD.button;
    } else if (state === 'recording' || state === 'standby') {
      if (state === 'standby') headline = 'Ich höre auf „' + spokenName() + '“ …';
      else if (capture?.kind === 'dictate') { headline = 'Ich schreibe mit …';
        // Phones have no Esc key; the hint names only what the person can do there.
        hint = (window.matchMedia?.('(pointer: coarse)')?.matches ? 'Tippe auf „Fertig“, wenn du fertig bist.' : 'Tippe auf „Fertig“ oder drücke Esc zum Abbrechen.') + ' Gesendet wird nichts.'; }
      else if (capture?.kind === 'push') { headline = 'Ich höre zu …'; hint = 'Tippe noch einmal auf „Sprechen“, wenn du fertig bist.'; }
      else if (commandOnly.checked) { headline = 'Ich höre zu …'; hint = COMMAND_HINT; }
      else headline = 'Ich höre zu … ' + PAUSE_HINT;
    } else if (state === 'working') {
      // „Ich habe „Ja.“ verstanden: Nur dieses Mal …“: what a spoken answer did, shown as it happens.
      headline = /Mikrofon wird/.test(text) ? 'Mikrofon wird eingeschaltet …' : /^Ich habe „/.test(text) ? text
        : dictating ? 'Ich schreibe auf …' : 'Ich denke nach …';
    }
    else if (state === 'speaking') { headline = /^Stimme wird/.test(text) ? text : 'Ich spreche …'; hint = limitedInterruption(); }
    else headline = text;
    if (state === 'recording' && noSoundWarning && !help) hint = NO_SOUND_HINT;
    // Closing notes only follow a visible voice session; otherwise stay quiet.
    if (!active && !help && live.hidden) headline = '';
    live.setAttribute('data-state', help ? 'problem' : state);
    live.hidden = !headline;
    liveText.textContent = headline;
    liveHint.textContent = hint;
    liveHint.hidden = !hint;
    liveLevel.hidden = state !== 'recording' || Boolean(help);
    liveSteps.replaceChildren(...(help?.steps || []).map(step => {
      const item = document.createElement('li'); item.textContent = step; return item;
    }));
    liveSteps.hidden = !help?.steps?.length;
    liveStop.textContent = active ? (dictating ? 'Fertig' : 'Stopp') : 'Schließen';
    liveStop.setAttribute('aria-label', active ? (dictating ? 'Diktat beenden' : 'Sprechen beenden') : 'Hinweis schließen');
  }

  let capture = null, pendingStream = null, opening = null, microphoneAccess = null;
  let epoch = 0, turnSequence = 0, phase = 'idle', dialogEnabled = false;
  let ttsRequest = null, sttRequest = null, sttWarmup = null, playing = null, activeTurn = null;
  let sttQueue = Promise.resolve();
  let pendingDictation = '';
  // Diktat: the text goes into the input box, never to the assistant. `finishing`: the last piece is still recognized.
  let dictating = false, finishing = false, noSoundWarning = false;
  let preferDialogue = readSwitch(DIALOGUE_SETTING, commandDialogue), keepAwake = false;
  let microphoneRefresh = 0;
  // E1: the card MyAI just read aloud, armed only after its wording was spoken in full.
  let pendingOffer = null;
  // Self-protection: MyAI heard itself twice on this output device, so only „Stopp“/name count
  // until an answer went by without that or another device plays.
  let selfHeard = 0, selfHeardSaid = false;
  // E2: 'headphones' or 'speaker' (the default when unsure), from the output device.
  let route = outputRoute([], window.__myaiAndroidAudioRoute);
  let device = outputDevice([], window.__myaiAndroidAudioRoute);
  // The running answer used a tool that can change something (not only look things up).
  let replyActed = false;
  const chatRequests = new Set();

  function refreshButton() {
    const replying = Boolean(activeTurn || chatRequests.size);
    const listening = Boolean(capture || opening || dialogEnabled || wake.checked || dictating);
    button.setAttribute('aria-pressed', String(listening));
    button.classList.toggle('active', listening);
    button.title = replying ? 'Antwort unterbrechen' : dictating ? 'Diktat beenden' : dialogEnabled ? 'Gesprächsmodus beenden' :
      wake.checked ? 'Namensmodus beenden' : listening ? 'Aufnahme beenden' :
      preferDialogue ? 'Gesprächsmodus starten' : 'Aufnahme starten';
    // Phones show only the microphone: its name stays „Sprechen“ until something runs.
    button.setAttribute('aria-label', replying || listening ? button.title : 'Sprechen');
  }

  function setState(text, state = 'idle', help = null) {
    phase = state;
    status.textContent = text;
    window.dispatchEvent(new CustomEvent('myai:voice-status', {detail: {text, state}}));
    refreshButton();
    stop.hidden = state === 'idle' && !dialogEnabled && !wake.checked && !dictating;
    showLive(text, state, help);
  }

  function current(id) { return id === epoch && voiceInForeground(); }

  function spokenName() { return getAssistantName?.()?.trim() || 'MyAI'; }

  function endVoiceSession() {
    dialogEnabled = false;
    dialog.checked = false;
    pendingDictation = '';
    dictating = false; finishing = false;
    keepAwake = false;
    selfHeard = 0; selfHeardSaid = false;
  }

  // 'every' (any sentence) or 'command' („Stopp“ or the name). Over a loudspeaker every
  // sentence needs Silero to tell speech from noise; without it, or after MyAI heard itself
  // twice, only „Stopp“ and the name count.
  function interruptionMode(recording) {
    if (interruptMode.value === 'command' || selfHeard >= 2) return 'command';
    if (route !== 'headphones' && !heardByModel(recording)) return 'command';
    return 'every';
  }

  function heardByModel(recording) { return Boolean(recording.vad && !recording.vad.failed); }

  // „Mit jedem Satz“ is chosen, but right now only „Stopp“ and the name work: the voice line says so.
  function limitedInterruption() {
    if (capture?.kind !== 'interrupt' || interruptMode.value !== 'every' || interruptionMode(capture) === 'every') return '';
    return `Unterbrechen geht gerade nur mit „Stopp“ oder „${spokenName()}“.`;
  }

  function useOutput(devices) {
    route = outputRoute(devices, window.__myaiAndroidAudioRoute);
    const next = outputDevice(devices, window.__myaiAndroidAudioRoute);
    if (next === device) return;
    device = next;
    selfHeard = 0; selfHeardSaid = false;
    if (phase === 'speaking') showLive(status.textContent, phase);
  }

  function quietOutput(recording) {
    // While the check runs, whatever sentence is playing stays quieter (across sentence ends).
    if (!recording.ducking) return;
    if (playing && playing.volume !== DUCKED) playing.volume = DUCKED;
  }

  function restoreVolume() {
    if (playing) playing.volume = 1;
  }

  function noteSelfHeard(turn) {
    selfHeard++;
    turn.selfHeard = true;
    if (selfHeard < 2 || selfHeardSaid || !turnCurrent(turn) || turn.error || turn.workerDone) return;
    selfHeardSaid = true;
    // Said once, after the sentence that is playing.
    turn.queue.unshift(speechPiece(SELF_HEARD, 'de', {note: true})); wakeSpeech(turn);
  }

  function standbyStatus() {
    const hint = 'Namensmodus aktiv. Sag „' + spokenName() + '“. Das Mikrofon hört lokal zu.';
    if (phase !== 'standby' || status.textContent !== hint) setState(hint, 'standby');
  }

  // The meter in the settings and the bar in the voice line show the same level.
  function setLevel(rms) {
    level.value = Math.min(1, rms);
    liveLevelBar.style.width = Math.round(levelFraction(rms) * 100) + '%';
  }

  // A recording the person started shows once when nothing has been heard for a while.
  function watchSound(recording, rms) {
    if (rms >= SOUND_RMS) {
      recording.heardSound = true;
      if (noSoundWarning) { noSoundWarning = false; showLive(status.textContent, phase, null); }
      return;
    }
    if (shouldWarnNoSound({heardSound: recording.heardSound, warned: recording.noSoundWarned, openedAt: recording.openedAt, now: performance.now()})) {
      recording.noSoundWarned = true; noSoundWarning = true;
      showLive(status.textContent, phase, null);
    }
  }

  function closeRecording(recording) {
    clearTimeout(recording.timer);
    if (recording.processor) recording.processor.disconnect();
    if (recording.source) recording.source.disconnect();
    recording.stream?.getTracks().forEach(track => track.stop());
    recording.context?.close().catch(() => {});
  }

  function prewarmRecognition() {
    if (sttWarmup && !sttWarmup.signal.aborted) return;
    const controller = new AbortController();
    sttWarmup = controller;
    void fetch('/api/myai/voice/warmup', {method: 'POST', signal: controller.signal})
      .catch(() => {}).finally(() => {
        if (sttWarmup === controller) sttWarmup = null;
      });
  }

  function haltPlayback() {
    ttsRequest?.abort(); ttsRequest = null;
    if (playing) {
      const audio = playing; playing = null;
      audio.__myaiVoiceFinished?.();
      audio.pause(); audio.src = '';
    }
  }

  function cancelTurn() {
    turnSequence++;
    if (activeTurn) {
      activeTurn.cancelled = true;
      activeTurn.warmup?.abort();
      clearTimeout(activeTurn.fillerTimer);
      activeTurn.queue.length = 0;
      activeTurn.prepared = null;
      activeTurn.complete = true;
      activeTurn.wake?.(); activeTurn.wake = null;
      activeTurn.resolveDone?.();
      activeTurn = null;
    }
    haltPlayback();
  }

  // True when nobody can say whether the last action of the stopped answer still happened.
  async function stopCurrentReply() {
    const acted = replyActed;
    const outcome = await stopReply?.();
    return acted && outcome === 'unknown';
  }

  function stopCapture({discard = true} = {}) {
    if (discard) {
      sttRequest?.abort();
      sttWarmup?.abort();
    }
    if (capture) {
      const recording = capture; capture = null;
      if (recording.ducking) { recording.ducking = false; restoreVolume(); }
      recording.resolveReview?.();
      if (recording.kind === 'dialog' && !discard && recording.dialogChunks.length) {
        void finishDialogPhrase(recording, recording.speechDuration || 0, true);
      } else closeRecording(recording);
    }
    if (pendingStream) {
      pendingStream.stream.getTracks().forEach(track => track.stop());
      pendingStream.context?.close().catch(() => {});
      pendingStream = null;
    }
    opening = null; setLevel(0);
    noSoundWarning = false;
  }

  // Only the stop button ends the answer itself; leaving the voice mode or the window never does.
  function goesOn(message) {
    return message && chatRequests.size ? message + ' Die Antwort läuft weiter.' : message;
  }

  function endDialog(message = '') {
    epoch++;
    pendingOffer = null;
    endVoiceSession();
    wake.checked = false;
    stopCapture({discard: true});
    cancelTurn();
    sttRequest?.abort();
    if (message) setState(goesOn(message), 'paused');
    else setState('');
  }

  async function cancel({message = 'Gestoppt.', stopChat = false, quiet = stopChat, endSession = false} = {}) {
    const wasBusy = chatRequests.size > 0;
    if (!quiet) message = goesOn(message);
    const id = ++epoch;
    pendingOffer = null;
    if (endSession) {
      endVoiceSession();
      wake.checked = false;
    }
    stopCapture({discard: true});
    cancelTurn();
    sttRequest?.abort();
    let stopError = '', unsure = false;
    if (stopChat && wasBusy) {
      try { unsure = await stopCurrentReply(); }
      catch (error) { stopError = error.message || 'Laufender Auftrag konnte nicht gestoppt werden.'; }
    }
    if (id !== epoch) return;
    if (stopError) message = stopError;
    if (unsure) setState((message === 'Gestoppt.' ? '' : message + ' ') + ACTION_UNSURE, 'paused');
    else setState(message);
  }

  function wav(samples, sourceRate) {
    const count = Math.floor(samples.length * 16000 / sourceRate);
    const buffer = new ArrayBuffer(44 + count * 2), view = new DataView(buffer);
    const write = (at, value) => { for (let i = 0; i < value.length; i++) view.setUint8(at + i, value.charCodeAt(i)); };
    write(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true); write(8, 'WAVE'); write(12, 'fmt ');
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true); view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    write(36, 'data'); view.setUint32(40, count * 2, true);
    for (let i = 0; i < count; i++) {
      const start = Math.floor(i * sourceRate / 16000), end = Math.max(start + 1, Math.floor((i + 1) * sourceRate / 16000));
      let sum = 0;
      for (let j = start; j < end; j++) sum += samples[j] || 0;
      const sample = Math.max(-1, Math.min(1, sum / (end - start)));
      view.setInt16(44 + i * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
    }
    return buffer;
  }

  async function transcribe(recording, id, recognitionLanguage, valid = () => true) {
    if (!current(id)) return '';
    const chunks = recording.kind === 'push' ? recording.chunks : recording.dialogChunks;
    const count = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
    if (count < recording.rate * 0.15) return '';
    const samples = new Float32Array(count); let offset = 0;
    for (const chunk of chunks) { samples.set(chunk, offset); offset += chunk.length; }
    const audio = wav(samples, recording.rate);
    if (!new Uint8Array(audio, 44).some(value => value !== 0)) return '';
    // Serialize across recordings and epochs too: an aborted fetch may not
    // have settled yet, and must retain its controller until it does.
    const previous = sttQueue;
    let release;
    sttQueue = new Promise(resolve => { release = resolve; });
    let controller;
    try {
      await previous;
      if (!current(id) || !valid()) return '';
      if (recording.kind !== 'wake') {
        setState(recognitionMode() === 'mistral' ? 'Sprache wird über Mistral erkannt …' : 'Sprache wird lokal erkannt …', 'working');
      }
      controller = new AbortController();
      sttRequest = controller;
      const standby = recording.kind === 'wake' ? '&standby=true' : '';
      const response = await fetch('/api/myai/voice/transcribe?language=' + encodeURIComponent(recognitionLanguage) + standby, {
        method: 'POST', headers: {'Content-Type': 'audio/wav'}, body: audio, signal: controller.signal,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Spracherkennung fehlgeschlagen.');
      if (!current(id) || typeof data.text !== 'string') return '';
      if (typeof data.notice === 'string' && data.notice) {
        setState(data.notice, 'paused');
        window.uiModule?.showToast?.(data.notice, 5000);
      }
      const text = data.text.trim();
      if (!text || /^(?:\s*\[(?:musik|music|blank_audio|silence|stille)\]\s*)+$/i.test(text)) return '';
      return text;
    } finally {
      if (controller && sttRequest === controller) sttRequest = null;
      release();
    }
  }

  function turnCurrent(turn) {
    return !turn.cancelled && turn.id === turnSequence && voiceInForeground();
  }

  function failSpeech(turn, error) {
    if (!turnCurrent(turn) || turn.error) return;
    turn.error = error; turn.queue.length = 0; turn.complete = true;
    turn.prepared = null;
    stopInterruptionMonitor(turn);
    haltPlayback();
    turn.wake?.(); turn.wake = null;
    setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused');
  }

  function prepareSentence(piece, turn) {
    const controller = new AbortController();
    ttsRequest = piece.request = controller;
    const wanted = () => turnCurrent(turn) && !piece.dropped;
    // Convert rejection immediately to a result: a prefetched request may fail
    // while the worker is still waiting for the preceding audio to finish.
    return (async () => {
      try {
        const response = await fetch('/api/myai/voice/synthesize', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text: piece.text, voice: piece.voice}), signal: controller.signal,
        });
        if (!wanted()) return null;
        if (!response.ok) throw new Error('Die Stimme konnte nicht vorlesen.');
        const blob = await response.blob();
        if (!wanted()) return null;
        return {blob, piece};
      } catch (error) {
        if (wanted()) failSpeech(turn, error);
        return null;
      } finally {
        if (ttsRequest === controller) ttsRequest = null;
      }
    })();
  }

  function prefetchNext(turn) {
    if (!turnCurrent(turn) || turn.error || !playing?.__myaiVoiceStarted || turn.prepared || !turn.queue.length) return;
    turn.prepared = prepareSentence(turn.queue.shift(), turn);
  }

  // A paused check holds the next sentence back; over a loudspeaker with „every sentence“
  // the voice keeps talking (quieter) while the words are checked.
  const holdsOutput = recording => recording.review && !(recording.mode === 'every' && recording.route !== 'headphones');
  async function waitForInterruption(turn) {
    while (capture?.monitor === turn && holdsOutput(capture)) await capture.review;
  }

  // The answer is over, but the person may be speaking over its last word: that sentence is
  // heard to its end and recognized before anything closes this microphone.
  async function settleCutIn(turn) {
    while (capture?.monitor === turn && capture.review) await capture.review;
  }

  function answerPlayed(turn) {
    turn.played = true;
    if (capture?.monitor === turn && capture.review && !capture.recognizing) setState('Ich höre dir zu …', 'recording');
  }

  async function playSentence(prepared, turn) {
    await waitForInterruption(turn);
    if (!turnCurrent(turn) || turn.error || !prepared || prepared.piece.dropped) return;
    const {blob, piece} = prepared;
    piece.started = true;
    const echo = piece.shown ? piece.text + '\n' + piece.shown : piece.text;
    const url = URL.createObjectURL(blob);
    let audio;
    try {
      audio = new Audio(url); playing = audio;
      audio.playbackRate = Number(rate.value) || 1;
      setState(spokenName() + ' spricht …', 'speaking');
      const finished = new Promise((resolve, reject) => {
        audio.__myaiVoiceFinished = resolve;
        audio.addEventListener('ended', resolve, {once: true});
        audio.addEventListener('error', () => reject(new Error('Audiowiedergabe fehlgeschlagen.')), {once: true});
      });
      // Observe both promises even if playback is rejected immediately.
      const started = Promise.resolve(audio.play()).then(() => {
        if (playing !== audio || !turnCurrent(turn) || turn.error || audio.ended) return;
        audio.__myaiVoiceStarted = true;
        turn.output = {audio, sentence: echo};
        if (capture?.monitor === turn && capture.ducking) audio.volume = DUCKED;
        (turn.history ||= []).push(echo);
        if (turn.history.length > 3) turn.history.shift();
        markSound(turn.timing, piece);
        if (capture?.monitor === turn && holdsOutput(capture)) {
          capture.pausedAudio = audio;
          capture.echoText ||= echo;
          audio.pause();
        } else if (capture?.monitor === turn && capture.review) {
          (capture.echoWordings ||= []).push(echo);
        }
        prefetchNext(turn);
      });
      await Promise.race([started, finished]);
      if (!audio.ended && turnCurrent(turn) && !turn.error) await finished;
    } catch (error) {
      audio?.pause();
      failSpeech(turn, error);
    } finally {
      URL.revokeObjectURL(url);
      if (audio && turn.output?.audio === audio) {
        turn.recentOutput = {sentence: echo, endedAt: performance.now()};
        turn.output = null;
      }
      if (playing === audio) playing = null;
    }
  }

  function markSound(timing, piece) {
    if (!timing) return;
    const part = piece.filler ? 'fillerSound' : piece.note ? 'firstSound' : 'contentSound';
    if (timing[part] !== undefined) return;
    timing[part] = performance.now();
    timing.firstSound ??= timing[part];
    saveTiming(timing);
  }

  function startSpeechWorker(turn) {
    if (turn.worker) return;
    turn.worker = (async () => {
      while (turnCurrent(turn) && !turn.error) {
        let preparation = turn.prepared;
        if (preparation) turn.prepared = null;
        else {
          const piece = turn.queue.shift();
          if (!piece) {
            if (turn.complete || turn.textEnded) answerPlayed(turn);
            if (turn.complete) break;
            await new Promise(resolve => { turn.wake = resolve; });
            continue;
          }
          turn.played = false;
          setState('Stimme wird vorbereitet …', 'speaking');
          preparation = prepareSentence(piece, turn);
        }
        const blob = await preparation;
        if (!turnCurrent(turn) || turn.error) break;
        await playSentence(blob, turn);
      }
      turn.workerDone = true;
      turn.resolveDone?.();
      turn.onComplete?.();
    })();
  }

  function enqueueDelta(turn, delta) {
    if (turn.cancelled || turn.error || turn.id !== turnSequence || typeof delta !== 'string' || !delta) return;
    const available = Math.max(0, MAX_RESPONSE_CHARS - turn.raw.length);
    if (delta.length > available) turn.limited = true;
    if (!available) return;
    turn.raw += delta.slice(0, available);
    const parsed = takeSpeechSentences(turn.raw, {from: turn.emitted, early: !turn.emitted});
    turn.emitted = parsed.consumed;
    if (parsed.text.trim()) dropFiller(turn);
    if (queueSpeech(turn, parsed.sentences)) wakeSpeech(turn);
  }

  // The whole text is there: the last piece („Ja.“) needs no following character any more.
  function endText(turn) {
    if (turn.cancelled || turn.error || turn.textEnded || turn.id !== turnSequence) return;
    turn.textEnded = true;
    dropFiller(turn);
    const rest = takeSpeechSentences(turn.raw, {final: true, from: turn.emitted});
    turn.emitted = rest.consumed;
    queueSpeech(turn, rest.sentences);
    if (turn.spokenPieces) wakeSpeech(turn);
  }

  // Only the voice gets the prepared wording; the chat shows the answer as written.
  function queueSpeech(turn, sentences) {
    let added = 0;
    for (const sentence of sentences) {
      // "Automatisch": an English answer to a German question keeps its English wording.
      if (turn.automatic) turn.language = speechReplyLanguage(sentence, turn.language);
      const text = speakableText(sentence, turn.language);
      if (!text) continue;
      // The echo check compares what the microphone hears with both wordings.
      turn.queue.push(speechPiece(text, turn.language, text === sentence ? {} : {shown: sentence})); added++;
    }
    turn.spokenPieces = (turn.spokenPieces || 0) + added;
    return added;
  }

  function wakeSpeech(turn) {
    prefetchNext(turn); turn.wake?.(); turn.wake = null; startSpeechWorker(turn);
  }

  // The answer itself is there: a short waiting sentence that does not sound yet is not said any more.
  function dropFiller(turn) {
    clearTimeout(turn.fillerTimer);
    const {filler} = turn;
    if (!filler || filler.started || filler.dropped) return;
    filler.dropped = true;
    filler.request?.abort();
    const at = turn.queue.indexOf(filler);
    if (at >= 0) turn.queue.splice(at, 1);
  }

  // A tool starts: the text before it is complete, and a short sentence fills
  // a longer wait unless the answer already said something.
  function toolStarted(turn, tool) {
    if (turn.cancelled || turn.error || turn.id !== turnSequence) return;
    const pending = takeSpeechSentences(turn.raw, {from: turn.emitted});
    if (pending.remainder && !/[`[]/.test(pending.remainder)) {
      const flushed = takeSpeechSentences(turn.raw, {final: true, from: turn.emitted});
      turn.emitted = flushed.consumed;
      if (queueSpeech(turn, flushed.sentences)) wakeSpeech(turn);
    }
    const phrase = TOOL_PHRASES[tool]?.[turn.language === 'en' ? 1 : 0];
    if (!phrase || turn.waitSaid || turn.spokenPieces) return;
    turn.waitSaid = true;
    turn.fillerTimer = setTimeout(() => {
      if (!turnCurrent(turn) || turn.error || turn.textEnded || turn.complete || turn.spokenPieces) return;
      turn.filler = speechPiece(phrase, turn.language, {filler: true});
      turn.queue.push(turn.filler);
      wakeSpeech(turn);
    }, toolPhraseDelayMs);
  }

  // A short fixed sentence after the answer, e.g. after a failure.
  async function speakNote(text, id, spoken = 'de') {
    if (!current(id)) return false;
    cancelTurn();
    const queue = (Array.isArray(text) ? text : [text]).map(part => speechPiece(part, spoken));
    const turn = {id: ++turnSequence, epoch: id, cancelled: false, raw: '', emitted: 0, queue,
      complete: true, worker: null, wake: null, error: null};
    activeTurn = turn;
    const done = new Promise(resolve => { turn.resolveDone = resolve; });
    startSpeechWorker(turn);
    await done;
    if (activeTurn === turn) activeTurn = null;
    refreshButton();
    return turnCurrent(turn) && !turn.error;
  }

  // German text from a card, said the way people say dates and times.
  function speakCard(text, id) {
    const pieces = takeSpeechSentences(text, {final: true}).sentences.map(piece => speakableText(piece, 'de')).filter(Boolean);
    return pieces.length ? speakNote(pieces, id) : Promise.resolve(false);
  }

  // E1: read the cards of this answer. A single ready card with the voice allowed is
  // read with its whole wording and armed for a spoken „Ja“; others only get the hint.
  async function readOffers(offers, id) {
    pendingOffer = null;
    const single = offers.length === 1 ? offers[0] : null;
    // Review 3.12.: a spoken answer needs Silero VAD; without it the card is read and tapped.
    const offer = single?.voice && !vadReady() ? {...single, voice: false, hint: CARD.tap} : single;
    const prompt = offer ? [offer.prompt, offer.voice ? CARD.ask : offer.hint || CARD.button].filter(Boolean).join(' ')
      : CARD.several(offers.length);
    const spoke = await speakCard(prompt, id);
    if (!spoke || !current(id)) return spoke;
    if (offer && (!offer.voice || offer.isReady())) pendingOffer = {offer, epoch: id, endedAt: performance.now(), prompt, asked: 0};
    return true;
  }

  // E1: the first thing said after a read card. True when it was the card's answer.
  // Without a read card, a clear Ja/Nein still answers the one card that waits in the chat
  // (Runde 2: the card was typed for, so the voice had not read it, and „Ja“ went to the model).
  async function answerOffer(text, recording, id) {
    const armed = pendingOffer;
    pendingOffer = null;
    // The window starts when speech starts (also for a tap-to-talk recording).
    const startedAt = recording.kind === 'push'
      ? recording.firstVoicedAt ?? recording.firstSoundAt ?? recording.openedAt : recording.startedAt;
    const verdict = (pending, open) => spokenAnswer({text, startedAt, promptEndedAt: pending.endedAt, prompt: pending.prompt,
      byModel: Boolean(recording.vad && !recording.vad.failed), speechMs: recording.voicedMs || 0, open});
    let pending = armed, open = false;
    let heard = armed && armed.epoch === id && current(id) ? verdict(armed, false) : {decision: null};
    if (!heard.decision) {
      // Not an answer to a card just read (late, or nothing was read): a clear Ja/Nein still
      // answers the one card that waits in the chat.
      const clear = spokenDecision(text);
      if (!openOffers || (clear !== 'yes' && clear !== 'always' && clear !== 'no')) return false;
      const waiting = await openOffers().catch(() => []);
      if (!current(id) || !waiting.length) return false;
      if (waiting.length > 1) { await speakCard(CARD.several(waiting.length), id); return true; }
      pending = {offer: waiting[0], epoch: id, endedAt: null, prompt: '', asked: 0};
      open = true;
      heard = verdict(pending, true);
    }
    const {decision, reason} = heard;
    if (!decision) return false;
    const {offer} = pending;
    // Sending and deleting stay with the button: any answer only hears where to tap.
    if (!offer.voice) {
      const spoke = await speakCard(offer.hint || CARD.button, id);
      // The card still waits for its button; the status line keeps saying so.
      if (spoke && current(id) && pending.asked < 2) pendingOffer = {...pending, endedAt: performance.now(), asked: pending.asked + 1};
      return true;
    }
    if (!offer.isReady()) { await speakCard(CARD.gone, id); return true; }
    // „Ja, künftig“ only means something on a first-time question; elsewhere it is asked again.
    let choice = decision;
    if (choice === 'always' && !offer.asksRight) {
      if (open) return false;
      choice = 'unclear';
    }
    if (choice === 'unclear') {
      if (pending.asked >= 1) { await speakCard(CARD.open, id); return true; }
      const again = reason === 'short' || reason === 'no-vad' ? CARD.clearer : CARD.again;
      const spoke = await speakCard(again, id);
      if (spoke && current(id) && offer.isReady()) {
        pendingOffer = {...pending, endedAt: performance.now(), prompt: pending.prompt + '\n' + again, asked: pending.asked + 1};
        setState(status.textContent, phase);
      }
      return true;
    }
    // The person sees what the voice made of the words: here, and on the card afterwards.
    const words = text.trim();
    // Lead 3.12.: a lasting right is never given by voice; „Ja, künftig“ counts as „Nur dieses Mal“ and says where to set it.
    const label = (offer.asksRight ? {yes: 'Nur dieses Mal', always: 'Nur dieses Mal', no: 'Nein'} : {yes: 'Ja', no: 'Nein'})[choice];
    setState(`Ich habe „${words}“ verstanden: ${label} …`, 'working');
    const result = await offer.decide(choice !== 'no', {lasting: choice === 'always', heard: words});
    if (!current(id)) return true;
    let reply = result?.text;
    if (result?.ok && offer.asksRight && choice !== 'no') {
      reply = choice === 'always' ? `Erledigt, nur dieses Mal. ${LASTING_BY_HAND}` : 'Erledigt. Nur dieses Mal.';
    }
    if (reply) await speakCard(reply, id);
    return true;
  }

  async function answer(text, id, responseLanguage, fromDraft = false, timing = null) {
    if (!text || !current(id)) return;
    pendingOffer = null;
    // A trouble in the last answer (microphone lost, too long) pauses interrupting only for that answer.
    interrupt.checked = interruptMode.value !== 'off';
    if (!canSend()) {
      if (!fromDraft) saveDraft(text);
      setState('Spracheingabe bleibt im Eingabefeld.');
      return;
    }
    const automatic = responseLanguage === 'auto';
    if (automatic) {
      automaticReplyLanguage = speechReplyLanguage(text, automaticReplyLanguage);
      responseLanguage = automaticReplyLanguage;
    }
    cancelTurn();
    replyActed = false;
    const turn = {
      id: ++turnSequence, epoch: id, cancelled: false, raw: '', emitted: 0,
      queue: [], complete: false, worker: null, wake: null, error: null,
      language: responseLanguage === 'en' ? 'en' : 'de', automatic, spokenPieces: 0, waitSaid: false,
      timing: timing ? {...timing, sent: performance.now()} : null,
    };
    const chatToken = Symbol('voice chat request');
    activeTurn = turn;
    const done = new Promise(resolve => { turn.resolveDone = resolve; });
    const onDelta = delta => {
      if (!current(id) || turn.id !== turnSequence) return;
      if (turn.timing && !turn.timing.firstText && typeof delta === 'string' && delta) {
        turn.timing.firstText = performance.now();
        if (turn.timing.firstSound) saveTiming(turn.timing);
      }
      enqueueDelta(turn, delta);
    };
    const onTool = tool => {
      if (!current(id) || turn.id !== turnSequence) return;
      if (!/^(?:web|search|read)_/.test(tool)) replyActed = true;
      toolStarted(turn, tool);
    };
    const onTextEnd = events => {
      if (!current(id) || turn.id !== turnSequence) return;
      if (events) turn.events = events;
      endText(turn);
    };
    // Only a request that went out can fail aloud; "no model chosen" keeps the dictation quietly.
    let submitted = false;
    const onSent = () => { submitted = true; };
    const note = key => NOTES[key][turn.language];
    setState(spokenName() + ' antwortet …', 'working');
    cue?.();
    let reply = '';
    try {
      // Let the server prepare its local voice while the model answers.
      const controller = new AbortController();
      turn.warmup = controller;
      const warmVoice = speakingVoice(turn.language);
      void fetch('/api/myai/voice/warmup?target=tts' + (warmVoice === 'thorsten' ? '' : '&voice=' + encodeURIComponent(warmVoice)),
        {method: 'POST', signal: controller.signal})
        .catch(() => {}).finally(() => {
          if (turn.warmup === controller) turn.warmup = null;
        });
      chatRequests.add(chatToken);
      if (dialogEnabled && interrupt.checked) void startCapture('interrupt', turn);
      const onToolEvents = events => { if (turn.id === turnSequence) turn.events = events; };
      try { reply = await sendMessage(fromDraft ? undefined : text, {onDelta, onTool, onSent, onToolEvents, onTextEnd, responseLanguage, spoken: true}); }
      finally { chatRequests.delete(chatToken); }
      if (!current(id) || turn.cancelled || turn.id !== turnSequence) return;
      if (typeof reply === 'string' && reply.startsWith(turn.raw) && reply.length > MAX_RESPONSE_CHARS) turn.limited = true;
      if (typeof reply === 'string' && reply.startsWith(turn.raw) && reply.length > turn.raw.length) {
        turn.raw += reply.slice(turn.raw.length, MAX_RESPONSE_CHARS);
      } else if (!turn.raw && typeof reply === 'string') turn.raw = reply.slice(0, MAX_RESPONSE_CHARS);
      dropFiller(turn);
      const finalSpeech = takeSpeechSentences(turn.raw, {final: true, from: turn.emitted});
      if (!turn.error) queueSpeech(turn, finalSpeech.sentences);
      turn.emitted = finalSpeech.consumed;
      const failed = typeof reply !== 'string';
      if (!turn.error && !failed && turn.limited && turn.spokenPieces) turn.queue.push(speechPiece(note('long'), turn.language, {note: true}));
      turn.complete = true;
      prefetchNext(turn);
      turn.wake?.(); turn.wake = null;
      startSpeechWorker(turn);
      await done;
      await settleCutIn(turn);
      if (!current(id) || turn.cancelled || turn.id !== turnSequence) return;
      // A whole answer without hearing itself: every sentence may interrupt again.
      if (!turn.error && turn.spokenPieces && !turn.selfHeard) selfHeard = 0;
      if (turn.error) { setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused'); return false; }
      if (failed && !submitted && !turn.spokenPieces) { setState(NOT_SENT, 'paused'); return false; }
      // E1: a card in this answer is read with its wording; a clear „Ja“ may answer it.
      const offers = !failed && spokenOffers && turn.events?.length ? await spokenOffers(turn.events).catch(() => []) : [];
      if (!current(id) || turn.cancelled || turn.id !== turnSequence) return;
      if (offers.length) {
        stopInterruptionMonitor(turn);
        if (!await readOffers(offers, id)) {
          if (current(id)) setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused');
          return false;
        }
        if (!current(id)) return;
        setState('');
        return true;
      }
      // A failed or empty answer is said as well; the conversation goes on.
      const closing = failed ? 'failed' : !turn.spokenPieces ? 'empty' : '';
      if (closing) {
        stopInterruptionMonitor(turn);
        if (!await speakNote(note(closing), id, turn.language)) {
          if (current(id)) setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused');
          return false;
        }
        if (!current(id)) return;
        setState(NOTES[closing].de, 'paused');
        return true;
      }
      if (turn.limited) { setState(NOTES.long.de, 'paused'); return true; }
      setState('');
      return true;
    } catch (error) {
      if (!turn.cancelled) {
        clearTimeout(turn.fillerTimer);
        turn.cancelled = true; turn.complete = true; turn.queue.length = 0;
        turn.wake?.(); turn.wake = null; turn.resolveDone?.();
        if (activeTurn === turn) activeTurn = null;
        haltPlayback();
      }
      if (current(id) && turn.id === turnSequence && error.name !== 'AbortError') {
        const message = error.message || 'Sprachdialog fehlgeschlagen.';
        if (turn.error) {
          setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused');
          return false;
        }
        if (!submitted) { setState(message, 'paused'); return false; }
        stopInterruptionMonitor(turn);
        const spoke = await speakNote(note('failed'), id, turn.language);
        if (!current(id)) return;
        setState(message, 'paused');
        return spoke;
      }
    } finally {
      stopInterruptionMonitor(turn);
      turn.warmup?.abort();
      if (activeTurn === turn) activeTurn = null;
      refreshButton();
    }
  }

  function resetWakePhrase(recording) {
    recording.startedAt = null;
    recording.hadPhrase = false;
    recording.overflowed = false;
    recording.dialogChunks = []; recording.size = 0;
    recording.preRoll.clear();
  }

  async function afterPhrase(recording, duration, forced = false) {
    const id = recording.epoch;
    if (!current(id)) return;
    if (!forced && duration < MIN_SPEECH_MS && !recording.hadPhrase) {
      if (recording.kind === 'wake') { resetWakePhrase(recording); return; }
      if (capture === recording) capture = null;
      closeRecording(recording);
      setState('Kurze Störung verworfen. Ich höre weiter zu.', 'recording');
      if (recording.kind === 'dictate') await continueDictation('', id);
      else await startCapture('dialog');
      return;
    }
    recording.hadPhrase = true;
    if (recording.recognizing) return;
    const version = recording.recognitionVersion;
    const responseLanguage = language.value;
    const wakeName = recording.kind === 'wake' ? spokenName() : null;
    recording.recognizing = true;
    // Freeze the request while the live recorder retains any continuation.
    const snapshot = {...recording, dialogChunks: recording.dialogChunks.slice()};
    try {
      const speechEnd = recording.gate.lastSpeechAt || performance.now();
      let text = await transcribe(snapshot, id, responseLanguage,
        () => version === recording.recognitionVersion && !recording.finished);
      if (!current(id) || version !== recording.recognitionVersion ||
          (!recording.sealed && (recording.gate.speaking || recording.gate.candidateAt))) return;
      const timing = {speechEnd, recognized: performance.now()};
      if (PHANTOM_THANKS.test(text.trim()) && (recording.speechDuration || duration) < PHANTOM_THANKS_MS) text = '';
      if (wakeName !== null) {
        text = wakeName === spokenName() ? splitVoiceWakePhrase(text, wakeName) : null;
        if (text === null) { resetWakePhrase(recording); standbyStatus(); return; }
        dialogEnabled = true;
        dialog.checked = true;
      }
      if (capture === recording) capture = null;
      if (!recording.sealed) closeRecording(recording);
      recording.finished = true;
      if (recording.kind === 'dictate') { await continueDictation(text, id); return; }
      const control = voiceControl(text, spokenName());
      if (control === 'end') {
        endDialogWithDraft('Sprachmodus beendet.');
        return;
      }
      // The briefing module reads it aloud; the dialogue listens again afterwards.
      if (control === 'briefing') { window.dispatchEvent(new CustomEvent('myai:read-briefing')); return; }
      if (control === 'keep-awake') keepAwake = true;
      if (control) {
        pendingOffer = null;
        if (dialogEnabled) await startCapture('dialog');
        return;
      }
      if (text && wakeName === null && (pendingOffer || openOffers) && await answerOffer(text, recording, id)) {
        if (current(id) && dialogEnabled) await startCapture('dialog');
        else if (current(id)) setState('');
        return;
      }
      if (!text) {
        if (dialogEnabled) {
          if (wakeName === null) setState('Keine Sprache erkannt. Ich höre weiter zu.', 'working');
          if (current(id) && dialogEnabled) await startCapture('dialog');
        } else setState('Keine Sprache erkannt.');
        return;
      }
      const command = splitVoiceSendCommand(text, spokenName(), commandOnly.checked);
      const fromDraft = commandOnly.checked && Boolean(composerDraft);
      const message = collectDictation(command.text, fromDraft);
      if (commandOnly.checked && !command.send && message.length < MAX_DICTATION_CHARS) {
        if (!fromDraft) pendingDictation = message;
        await startCapture('dialog');
        return;
      }
      pendingDictation = '';
      if (commandOnly.checked && message.length >= MAX_DICTATION_CHARS) {
        if (!fromDraft) saveDraft(message);
        endDialog('Diktat steht im Eingabefeld. Bitte dort prüfen und senden.');
        return;
      }
      if (!message) {
        if (dialogEnabled) await startCapture('dialog');
        return;
      }
      const succeeded = await answer(message, id, responseLanguage, fromDraft, timing);
      if (succeeded && current(id) && dialogEnabled) await startCapture('dialog');
      else if (wake.checked && current(id)) {
        endVoiceSession();
        wake.checked = false;
        setState(status.textContent, phase);
      }
    } catch (error) {
      if (!current(id) || version !== recording.recognitionVersion) return;
      const mode = wakeName === null ? 'Gesprächsmodus' : 'Namensmodus';
      endDialogWithDraft(mode + ' pausiert. ' + (error.message || 'Spracherkennung fehlgeschlagen.'));
    } finally {
      recording.recognizing = false;
      if (current(id) && !recording.finished && !recording.overflowed && recording.startedAt !== null && version !== recording.recognitionVersion &&
          (recording.sealed || (!recording.gate.speaking && !recording.gate.candidateAt))) {
        void afterPhrase(recording, recording.speechDuration, true);
      }
    }
  }

  async function finishPushToTalk(recording) {
    if (capture !== recording) return;
    capture = null; closeRecording(recording); setLevel(0);
    const id = recording.epoch;
    const responseLanguage = language.value;
    const speechEnd = performance.now();
    try {
      const text = await transcribe(recording, id, responseLanguage);
      if (!current(id)) return;
      const timing = {speechEnd, recognized: performance.now()};
      if (!text) {
        setState('Keine Sprache erkannt.');
        if (dialogEnabled) await startCapture('dialog');
        return;
      }
      if (voiceControl(text, spokenName()) === 'briefing') { window.dispatchEvent(new CustomEvent('myai:read-briefing')); return; }
      if ((pendingOffer || openOffers) && await answerOffer(text, recording, id)) {
        if (current(id) && dialogEnabled) await startCapture('dialog');
        else if (current(id)) setState('');
        return;
      }
      const command = splitVoiceSendCommand(text, spokenName(), commandOnly.checked);
      if (commandOnly.checked && composerDraft) {
        const draft = collectDictation(command.text, true);
        if (command.send && draft) {
          const succeeded = await answer(draft, id, responseLanguage, true, timing);
          if (succeeded && current(id) && dialogEnabled) await startCapture('dialog');
        } else setState(draft ? 'Diktat steht im Eingabefeld.' : 'Diktiere zuerst eine Nachricht.', 'paused');
        return;
      }
      const message = command.text;
      if (commandOnly.checked && message && (!command.send || document.querySelector('#message')?.value?.trim())) {
        saveDraft(message);
        setState('Diktat steht im Eingabefeld. Bitte dort prüfen und senden.', 'paused');
        return;
      }
      if (message) {
        const succeeded = await answer(message, id, responseLanguage, false, timing);
        if (succeeded && current(id) && dialogEnabled) await startCapture('dialog');
      }
      else setState('Diktiere zuerst eine Nachricht.');
    } catch (error) {
      if (current(id) && error.name !== 'AbortError') setState(error.message || 'Spracherkennung fehlgeschlagen.');
    }
  }

  async function finishDialogPhrase(recording, duration, forced = false) {
    recording.speechDuration = duration;
    if (forced && !recording.sealed) {
      recording.sealed = true;
      if (capture === recording) capture = null;
      closeRecording(recording);
      // The capture limit closes the microphone. A pending transcript stays
      // usable when the only new audio was silence. The recorder already
      // invalidates that request as soon as it detects further speech.
    }
    await afterPhrase(recording, duration, forced);
  }

  function resumeInterruptedOutput(recording) {
    if (capture !== recording) return;
    const {monitor: turn, pausedAudio: audio} = recording;
    recording.resolveReview();
    recording.review = null; recording.resolveReview = null;
    if (recording.ducking) restoreVolume();
    recording.pausedAudio = null; recording.heldAudio = null; recording.ducking = false; recording.echoText = '';
    recording.dialogChunks = []; recording.size = 0;
    recording.preRoll.clear();
    recording.gate = new VoiceActivityGate();
    recording.startedAt = null; recording.postPauseSpeech = 0; recording.sealed = false;
    if (audio && playing === audio && !audio.ended && turnCurrent(turn)) {
      setState(spokenName() + ' spricht …', 'speaking');
      void Promise.resolve(audio.play()).catch(error => failSpeech(turn, error));
    } else if (playing && !playing.paused && turnCurrent(turn)) setState(spokenName() + ' spricht …', 'speaking');
    else setState(spokenName() + ' antwortet …', 'working');
  }

  // Recognize what was said over MyAI's voice and decide: its own echo, not meant, or an interruption.
  async function confirmInterruption(recording) {
    if (recording.recognizing || capture !== recording) return;
    const version = recording.recognitionVersion, id = recording.epoch;
    const turn = recording.monitor;
    if (!longEnoughToCutIn(recording.heardSpeech, heardByModel(recording))) { resumeInterruptedOutput(recording); return; }
    recording.recognizing = true;
    const snapshot = {...recording, dialogChunks: recording.dialogChunks.slice()};
    const speechEnd = recording.gate.lastSpeechAt || performance.now();
    try {
      let text = await transcribe(snapshot, id, language.value,
        () => capture === recording && version === recording.recognitionVersion && turnCurrent(turn));
      const timing = {speechEnd, recognized: performance.now()};
      if (capture !== recording || !current(id) || !turnCurrent(turn) || version !== recording.recognitionVersion) return;
      // „Stopp“ and the name count first, also when MyAI itself just said the word.
      if (PHANTOM_THANKS.test(text) && recording.heardSpeech < PHANTOM_THANKS_MS) text = '';
      const control = text ? voiceControl(text, spokenName()) : null;
      const address = voiceAddress(text, spokenName());
      // Once the answer has been said, MyAI listens as usual: any sentence counts, also one that began over its last word.
      const every = recording.mode === 'every' || Boolean(turn.played);
      // „Stopp“ or the name alone always count: stop talking and listen. The name with more words is checked for echo first.
      const listen = control === 'stop' || (!control && address.kind === 'name');
      if (!control && !listen) {
        // Headphones carry no echo of the neighbours: only the sentence playing is compared.
        const said = every && recording.route !== 'headphones'
          ? [...(recording.echoWordings || []), recording.echoText] : [recording.echoText];
        // With headphones no sound comes back, so a single repeated word („Freitag?“) is the person's.
        const playingNow = recording.route === 'headphones' ? '' : recording.echoText;
        const echo = !text ? 'empty' : every
          ? voiceEchoOf(text, said, spokenName(), playingNow, {minWords: recording.route === 'headphones' ? 3 : 1})
          : isVoiceEcho(text, recording.echoText) ? 'run' : null;
        if (echo) {
          // MyAI's own voice: keep talking; heard itself twice (same words) → only „Stopp“/name.
          if (echo === 'run' && recording.mode === 'every' && recording.route !== 'headphones') noteSelfHeard(turn);
          resumeInterruptedOutput(recording); return;
        }
      }
      if (control === 'keep-awake') {
        keepAwake = true;
        resumeInterruptedOutput(recording);
        return;
      }
      if (control === 'end') {
        endDialogWithDraft('Sprachmodus beendet.');
        return;
      }
      // Every sentence is meant for MyAI, unless only „Stopp“/name count.
      const meant = address.text || (every ? text : null);
      // A „Ja“ said before MyAI read this answer's card is no answer to it: the card is read now.
      const early = turn.played && turn.events?.length && ['yes', 'always'].includes(spokenDecision(text));
      // While MyAI talks, a very short sound may be the tail of its own voice; afterwards the conversation's own limit counts.
      const tooShort = turn.played ? recording.heardSpeech < MIN_SPEECH_MS : recording.postPauseSpeech < 250;
      if (!listen && (!meant || early || (tooShort && !startsCutIn(meant)))) {
        resumeInterruptedOutput(recording);
        return;
      }
      selfHeard = 0; // a real interruption: the person, not the echo
      const command = splitVoiceSendCommand(listen ? '' : meant, spokenName(), commandOnly.checked);
      const fromDraft = commandOnly.checked && Boolean(composerDraft);
      const message = collectDictation(command.text, fromDraft);
      pendingDictation = listen && !fromDraft ? message : '';
      const nextId = ++epoch;
      stopCapture(); cancelTurn();
      let unsure = false;
      try { unsure = await stopCurrentReply(); }
      catch (error) {
        if (current(nextId)) {
          if (!fromDraft) pendingDictation = message;
          const saved = savePendingDictation();
          setState((error.message || 'Auftrag konnte nicht gestoppt werden.') +
            (saved ? ' Korrektur steht im Eingabefeld.' : ''), 'paused');
        }
        return;
      }
      if (!current(nextId) || !dialogEnabled) return;
      if (unsure) {
        // The correction waits in the input box: sent now, it could repeat the action.
        const kept = !listen && Boolean(message);
        if (kept && !fromDraft) saveDraft(message);
        await speakNote(ACTION_UNSURE, nextId);
        if (!current(nextId) || !dialogEnabled) return;
        if (kept) { setState(ACTION_UNSURE + ' Korrektur steht im Eingabefeld.', 'paused'); return; }
      }
      if (listen || !message) { await startCapture('dialog'); return; }
      if (commandOnly.checked && !command.send && message.length < MAX_DICTATION_CHARS) {
        if (!fromDraft) pendingDictation = message;
        await startCapture('dialog');
        return;
      }
      if (message.length >= MAX_DICTATION_CHARS || !canSend()) {
        if (!fromDraft) saveDraft(message);
        setState('Korrektur steht im Eingabefeld.', 'paused'); return;
      }
      const succeeded = await answer(message, nextId, language.value, fromDraft, timing);
      if (succeeded && current(nextId) && dialogEnabled) await startCapture('dialog');
    } catch (error) {
      if (capture === recording && current(id) && version === recording.recognitionVersion) {
        resumeInterruptedOutput(recording);
      }
    } finally {
      recording.recognizing = false;
      if (capture === recording && recording.review && version !== recording.recognitionVersion &&
          (recording.sealed || (!recording.gate.speaking && !recording.gate.candidateAt))) void confirmInterruption(recording);
    }
  }

  function processInterruption(recording, samples, rms, now, frameLimit) {
    const turn = recording.monitor;
    if (!canMonitorInterruption(turn)) { stopCapture(); return; }
    if (recording.sealed) return;
    if (!recording.review) {
      recording.preRoll.push(samples);
      recording.gate.update(rms, now, recording.vad?.speech);
      recording.preRoll.candidate(!!recording.gate.candidateAt);
      if (!recording.gate.candidateAt) return;
      recording.review = new Promise(resolve => { recording.resolveReview = resolve; });
      recording.pausedAt = now; recording.postPauseSpeech = 0;
      const output = turn.output;
      const recentSentence = now - turn.recentOutput?.endedAt < 250 ? turn.recentOutput.sentence : '';
      recording.echoText = output?.sentence || recentSentence;
      recording.route = route;
      recording.mode = interruptionMode(recording);
      // The sentence playing and its neighbours: what MyAI's own voice could sound like.
      recording.echoWordings = [...(turn.history || []), recentSentence, turn.queue[0]?.text].filter(Boolean);
      // All speech since the first sound, for the loudspeaker's rules.
      recording.heardSpeech = samples.length * 1000 / recording.rate;
      recording.voicedStart = recording.voicedMs || 0;
      recording.dialogChunks = recording.preRoll.take(); recording.size = recording.preRoll.takenSize;
      const audio = output?.audio.ended === false ? output.audio : null;
      // Headphones stop at once. A loudspeaker keeps talking through short noises: with every
      // sentence it gets quieter after 0.4 s of real speech (Silero) and stops only once the
      // words are known; with „Stopp“/name it pauses after about 0.3 s of sound.
      if (recording.route === 'headphones') { recording.pausedAudio = audio; audio?.pause(); }
      else { recording.pausedAudio = null; recording.heldAudio = audio; }
      if (turn.played) answerPlayed(turn);
      return;
    }
    const remaining = frameLimit - recording.size;
    if (remaining > 0) { const chunk = samples.subarray(0, remaining); recording.dialogChunks.push(chunk); recording.size += chunk.length; }
    const wasCandidate = !!recording.gate.candidateAt;
    const activity = recording.gate.update(rms, now, recording.vad?.speech);
    // Allow an acoustic tail to decay before counting continued speech.
    if ((!recording.echoText || now - recording.pausedAt >= 200) && activity.voiced) {
      recording.postPauseSpeech += samples.length * 1000 / recording.rate;
    }
    if (activity.voiced) recording.heardSpeech += samples.length * 1000 / recording.rate;
    const voiced = (recording.voicedMs || 0) - (recording.voicedStart || 0);
    if (recording.mode === 'every' && recording.route !== 'headphones') {
      if (voiced >= SPOKEN_MIN_SPEECH_MS) recording.ducking = true;
      quietOutput(recording);
    } else if (recording.heldAudio && recording.heardSpeech >= SPEAKER_PAUSE_MS) {
      const audio = recording.heldAudio;
      recording.heldAudio = null;
      if (playing === audio && !audio.ended) { recording.pausedAudio = audio; audio.pause(); }
    }
    if (!wasCandidate && recording.gate.candidateAt && recording.recognizing) {
      recording.recognitionVersion++; sttRequest?.abort();
    }
    if (recording.size >= frameLimit && turn.played) {
      // Nothing is left to go on with: like in the conversation, the long sentence is recognized as it is.
      recording.sealed = true;
      if (recording.recognizing) { recording.recognitionVersion++; sttRequest?.abort(); }
      else void confirmInterruption(recording);
      return;
    }
    if (recording.size >= frameLimit) {
      resumeInterruptedOutput(recording); stopCapture(); interrupt.checked = false;
      setState('Unterbrechung zu lang. Die Antwort läuft weiter.', phase);
      return;
    }
    if (activity.ended || (!recording.gate.speaking && !recording.gate.candidateAt && now - recording.pausedAt >= 700)) {
      // A short noise over the loudspeaker never paused the voice: nothing to check.
      if (recording.route !== 'headphones' && !recording.recognizing && !longEnoughToCutIn(recording.heardSpeech, heardByModel(recording))) {
        resumeInterruptedOutput(recording);
        return;
      }
      void confirmInterruption(recording);
    }
  }

  function canMonitorInterruption(turn) {
    return dialogEnabled && interrupt.checked && turn?.epoch === epoch && turnCurrent(turn) && !turn.error;
  }

  function stopInterruptionMonitor(turn) {
    if (capture?.monitor === turn || opening?.monitor === turn) stopCapture();
  }

  function disableInterruption(turn, message) {
    interrupt.checked = false;
    if (capture?.monitor === turn && capture.review) resumeInterruptedOutput(capture);
    stopInterruptionMonitor(turn);
    if (message) setState(message, phase);
  }

  async function startCapture(kind, monitor = null) {
    if (capture || opening || !voiceInForeground() || (kind === 'dialog' && !dialogEnabled) || (kind === 'wake' && !wake.checked) ||
        (kind === 'dictate' && !dictating) || (kind === 'interrupt' && !canMonitorInterruption(monitor))) return;
    micTest.cancel();
    vadReady(); // loads while the microphone opens, so the first answer can already be interrupted by any sentence
    window.dispatchEvent(new CustomEvent('myai:voice-capture-start'));
    const id = epoch;
    const attempt = {kind, monitor};
    const stillOpening = () => opening === attempt && current(id) && (kind !== 'interrupt' || canMonitorInterruption(monitor));
    opening = attempt;
    if (kind !== 'interrupt') setState('Mikrofon wird angefragt …', 'working');
    let stream, context, pending;
    try {
      const readiness = await prepareRecording();
      if (!stillOpening()) return;
      if (readiness) {
        if (kind === 'interrupt') disableInterruption(monitor, readiness);
        else if (kind !== 'push') endDialogWithDraft(readiness);
        else setState(readiness);
        return;
      }
      const constraints = {echoCancellation: true, noiseSuppression: true};
      if (microphone.value) constraints.deviceId = {exact: microphone.value};
      // A permission prompt can outlive its cancelled attempt. Its eventual
      // stream must close before a newer capture asks for the microphone.
      if (microphoneAccess) await microphoneAccess.catch(() => {});
      if (!stillOpening()) return;
      const access = navigator.mediaDevices.getUserMedia({audio: constraints, video: false});
      microphoneAccess = access;
      try { stream = await access; }
      finally { if (microphoneAccess === access) microphoneAccess = null; }
      if (!stillOpening()) { stream.getTracks().forEach(track => track.stop()); return; }
      pending = {stream, context: null, id};
      pendingStream = pending;
      const AudioContext = window.AudioContext || window.webkitAudioContext;
      if (!AudioContext) throw new Error('Mikrofon-Aktivitätserkennung wird hier nicht unterstützt.');
      context = new AudioContext(); pending.context = context;
      await context.resume();
      if (!stillOpening()) { stream.getTracks().forEach(track => track.stop()); context.close().catch(() => {}); if (pendingStream === pending) pendingStream = null; return; }
      if (pendingStream === pending) pendingStream = null;
      const source = context.createMediaStreamSource(stream);
      const processor = context.createScriptProcessor(2048, 1, 1);
      const frameLimit = Math.floor(context.sampleRate * (kind === 'wake' ? MAX_WAKE_PHRASE_MS : MAX_RECORDING_MS) / 1000);
      const recording = {
        kind, epoch: id, stream, context, source, processor, rate: context.sampleRate, monitor,
        chunks: [], size: 0, dialogChunks: [],
        gate: new VoiceActivityGate(kind === 'dictate' ? {endSilenceMs: DICTATION_PAUSE_MS}
          : kind === 'dialog' && !commandOnly.checked && sendPauseMs ? {endSilenceMs: sendPauseMs} : undefined),
        preRoll: new PreRoll(context.sampleRate, kind === 'wake' ? WAKE_PRE_ROLL_MS : PRE_ROLL_MS), speechDuration: 0, lastRecognitionActivity: performance.now(), startedAt: null,
        openedAt: performance.now(),
        recognitionVersion: 0, recognizing: false, hadPhrase: false, sealed: false, finished: false,
      };
      // E3: Silero VAD once loaded (speech instead of loudness); it also confirms a spoken „Ja“.
      const vad = vadReady();
      recording.vad = vad ? new VadStream(vad, context.sampleRate) : null;
      capture = recording;
      for (const track of stream.getTracks()) {
        track.addEventListener?.('ended', () => {
          if (capture !== recording || !current(id)) return;
          if (kind === 'interrupt') disableInterruption(monitor, 'Mikrofonverbindung beendet. Die Antwort läuft weiter.');
          else endDialogWithDraft('Mikrofonverbindung beendet.');
        }, {once: true});
      }
      processor.onaudioprocess = event => {
        if (capture !== recording || !current(id)) return;
        const output = event.outputBuffer?.getChannelData?.(0);
        output?.fill(0);
        const samples = event.inputBuffer.getChannelData(0).slice();
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        const rms = samples.length ? Math.sqrt(energy / samples.length) : 0;
        setLevel(rms);
        if (kind === 'push' || kind === 'dictate') watchSound(recording, rms);
        recording.vad?.push(samples);
        // E1: how much real speech (Silero) this recording heard, and when it began.
        const frameMs = samples.length * 1000 / recording.rate;
        if (recording.vad?.speech >= VAD_START) {
          recording.voicedMs = (recording.voicedMs || 0) + frameMs;
          recording.firstVoicedAt ??= performance.now() - frameMs;
        }
        if (rms >= 0.02) recording.firstSoundAt ??= performance.now();

        if (kind === 'push') {
          const remaining = frameLimit - recording.size;
          if (remaining > 0) {
            const chunk = samples.slice(0, remaining);
            recording.chunks.push(chunk); recording.size += chunk.length;
          }
          if (recording.size >= frameLimit) void finishPushToTalk(recording);
          return;
        }

        const now = performance.now();
        if (kind === 'interrupt') { processInterruption(recording, samples, rms, now, frameLimit); return; }
        recording.preRoll.push(samples);
        const wasCandidate = !!recording.gate.candidateAt;
        const activity = recording.gate.update(rms, now, recording.vad?.speech);
        recording.preRoll.candidate(!!recording.gate.candidateAt);
        if (recording.overflowed) {
          if (activity.ended) { resetWakePhrase(recording); standbyStatus(); }
          return;
        }
        if (recording.dialogChunks.length && recording.size < frameLimit) {
          const chunk = samples.subarray(0, frameLimit - recording.size);
          recording.dialogChunks.push(chunk);
          recording.size += chunk.length;
        }
        // Invalidate as soon as a new above-threshold candidate appears, before
        // its 100 ms confirmation can race a completed recognition request.
        if (recording.hadPhrase && !wasCandidate && recording.gate.candidateAt && recording.recognizing) {
          recording.recognitionVersion++;
          sttRequest?.abort();
        }
        if (activity.started) {
          if (recording.startedAt === null) {
            recording.dialogChunks = recording.preRoll.take();
            recording.size = recording.preRoll.takenSize;
            recording.startedAt = recording.gate.speechStartedAt;
            if (kind === 'dialog' || kind === 'dictate') {
              clearTimeout(recording.timer);
              recording.timer = setTimeout(() => {
                if (capture === recording) void finishDialogPhrase(recording, recording.speechDuration, true);
              }, MAX_RECORDING_MS - (now - recording.startedAt));
            }
            if (now - recording.lastRecognitionActivity >= STT_REWARM_MS) prewarmRecognition();
            recording.lastRecognitionActivity = now;
          }
          if (kind === 'dialog') setState('Sprache erkannt. Ich höre den Satz zu Ende …', 'recording');
        }
        if (recording.gate.speaking) {
          recording.speechDuration = now - recording.gate.speechStartedAt;
        }
        if (kind === 'wake' && recording.size >= frameLimit && activity.voiced) {
          // A long radio/conversation segment must neither queue recognition
          // repeatedly nor send a request cut off in the middle of speech.
          recording.overflowed = true;
          recording.dialogChunks = []; recording.preRoll.clear();
          recording.recognitionVersion++;
          sttRequest?.abort();
          return;
        }
        if ((kind === 'dialog' || kind === 'dictate') && recording.startedAt !== null &&
            (recording.size >= frameLimit || now - recording.startedAt >= MAX_RECORDING_MS)) {
          void finishDialogPhrase(recording, recording.speechDuration, true);
          return;
        }
        if (activity.ended) {
          void finishDialogPhrase(recording, activity.duration);
          return;
        }
        if (recording.hadPhrase && wasCandidate && !recording.gate.candidateAt &&
            !recording.gate.speaking && !recording.recognizing) {
          void afterPhrase(recording, recording.speechDuration, true);
        }
      };
      source.connect(processor); processor.connect(context.destination);
      prewarmRecognition();
      if (kind === 'push' || kind === 'dictate' || (kind === 'dialog' && !keepAwake)) {
        recording.timer = setTimeout(() => {
          if (capture !== recording) return;
          if (kind === 'push') void finishPushToTalk(recording);
          else if (kind === 'dictate') endDictation('Diktat nach einer Minute Stille beendet.');
          else if (wake.checked) {
            savePendingDictation();
            epoch++; endVoiceSession(); stopCapture();
            void startCapture('wake');
          } else endDialogWithDraft('Gesprächsmodus nach einer Minute Stille pausiert. Tippe auf „Sprechen“, um weiterzumachen.');
        }, kind === 'push' ? MAX_RECORDING_MS : DIALOG_IDLE_MS);
      }
      // Playback remains the visible state; what can interrupt it is known only now.
      if (kind === 'interrupt') showLive(status.textContent, phase);
      else if (kind === 'dictate') setState('Diktat läuft. Der Text kommt ins Eingabefeld.', 'recording');
      else if (kind === 'push') setState('Aufnahme läuft. Erneut drücken zum Senden (höchstens 30 Sekunden).', 'recording');
      else if (kind === 'wake') standbyStatus();
      else {
        const hint = commandOnly.checked
          ? 'Ich höre zu. Zum Senden sag „Senden“, „Los“ oder „Send it“.'
          : 'Gesprächsmodus aktiv. Nach einer Sprechpause wird gesendet.';
        setState(keepAwake ? 'Ich bleibe wach. ' + hint : hint, 'recording');
      }
      void refreshMicrophones();
    } catch (error) {
      stream?.getTracks().forEach(track => track.stop());
      context?.close().catch(() => {});
      if (pendingStream === pending) pendingStream = null;
      if (stillOpening()) {
        if (kind === 'interrupt') { disableInterruption(monitor, 'Hineinsprechen nicht verfügbar.'); return; }
        const problem = microphoneProblem(error);
        // Browser errors (DOMException) are English; MyAI's own errors are German.
        const message = problem ? problem.text.replace(/:$/, '.')
          : (!error?.name || error.name === 'Error') && error?.message ? error.message : 'Mikrofon konnte nicht geöffnet werden.';
        if (kind === 'push') setState(message, 'idle', problem);
        else {
          endDialogWithDraft(message);
          if (problem) setState(status.textContent, phase, problem);
        }
      }
    } finally {
      if (opening === attempt) {
        opening = null;
        refreshButton();
      }
    }
  }

  async function refreshMicrophones() {
    const refresh = ++microphoneRefresh;
    let devices;
    try { devices = await navigator.mediaDevices?.enumerateDevices?.(); }
    catch (_) { return; }
    if (!devices || refresh !== microphoneRefresh) return;
    useOutput(devices);
    const selected = microphone.value;
    const choices = [defaultMic];
    for (const device of devices) {
      if (device.kind !== 'audioinput' || !device.deviceId || device.deviceId === 'default') continue;
      const option = document.createElement('option'); option.value = device.deviceId;
      option.textContent = device.label || `Mikrofon ${choices.length}`;
      choices.push(option);
    }
    microphone.replaceChildren(...choices);
    if (choices.some(option => option.value === selected)) microphone.value = selected;
    else {
      microphone.value = '';
      if (selected && (capture || pendingStream || opening)) {
        const monitoredTurn = capture?.monitor || opening?.monitor;
        if (monitoredTurn) disableInterruption(monitoredTurn, 'Gewähltes Mikrofon getrennt. Die Antwort läuft weiter.');
        else endDialogWithDraft('Gewähltes Mikrofon getrennt. Bitte Mikrofon auswählen und erneut starten.');
      }
    }
  }

  async function interruptAndRecord() {
    const id = ++epoch;
    if (!dialogEnabled) wake.checked = false;
    stopCapture({discard: true}); cancelTurn();
    sttRequest?.abort();
    let unsure = false;
    try { unsure = await stopCurrentReply(); }
    catch (error) {
      if (current(id)) setState(error.message || 'Laufender Auftrag konnte nicht gestoppt werden.');
      return;
    }
    if (current(id) && unsure) await speakNote(ACTION_UNSURE, id);
    if (!current(id)) return;
    await startCapture(dialogEnabled ? 'dialog' : 'push');
  }

  // Diktat --------------------------------------------------------------------------------------
  // What is recognized goes to the end of the input box, piece by piece, and nothing is ever sent.
  // The person may keep typing: only the end grows, nothing already there is touched or removed.
  async function startDictation() {
    if (!composerDraft || dictating) return;
    if (settings) settings.open = false;
    epoch++; pendingOffer = null;
    endVoiceSession(); wake.checked = false;
    stopCapture({discard: true}); cancelTurn(); sttRequest?.abort();
    dictating = true; finishing = false;
    await startCapture('dictate');
  }

  async function continueDictation(text, id) {
    if (text) composerDraft.append(text);
    if (!current(id) || !dictating) return;
    if (finishing) endDictation(text || composerDraft.read().trim() ? 'Diktat steht im Eingabefeld.' : 'Diktat beendet.');
    else await startCapture('dictate');
  }

  function endDictation(message) {
    endDialog(message);
    composerDraft?.focus?.();
  }

  // „Fertig“: the piece being spoken is still recognized and added, then it ends.
  function finishDictation() {
    if (!dictating) return;
    const recording = capture?.kind === 'dictate' ? capture : null;
    if (opening && !capture) { endDictation('Mikrofonanfrage beendet.'); return; }
    if (!recording) { finishing = true; return; }
    if (recording.startedAt !== null && recording.dialogChunks.length && !recording.sealed) {
      finishing = true;
      void finishDialogPhrase(recording, recording.speechDuration || 0, true);
      return;
    }
    endDictation('Diktat beendet.');
  }

  // Esc: stop at once. Text already in the input box stays; the piece still being recognized is dropped.
  function cancelDictation() {
    if (dictating) endDictation('Diktat abgebrochen. Was schon im Eingabefeld steht, bleibt.');
  }

  function collectDictation(text, fromDraft) {
    if (!fromDraft) return [pendingDictation, text].filter(Boolean).join(' ');
    if (text) composerDraft.append(text);
    return composerDraft.read().trim();
  }

  function savePendingDictation() {
    if (!pendingDictation) return false;
    saveDraft(pendingDictation);
    pendingDictation = '';
    return true;
  }

  function endDialogWithDraft(message) {
    endDialog(message + (savePendingDictation() ? ' Diktat steht im Eingabefeld.' : ''));
  }

  button.disabled = false; setState('');
  button.addEventListener('click', event => {
    event.preventDefault(); event.stopImmediatePropagation();
    if (dictating) { finishDictation(); return; }
    if (opening && opening.kind !== 'interrupt') {
      endDialogWithDraft('Mikrofonanfrage beendet.');
      return;
    }
    if (phase === 'speaking' || phase === 'working' || (!capture && chatRequests.size)) { void interruptAndRecord(); return; }
    if (capture) {
      if (capture.kind === 'push') void finishPushToTalk(capture);
      else endDialogWithDraft('Gesprächsmodus beendet.');
      return;
    }
    epoch++; cancelTurn();
    if (!dialogEnabled && preferDialogue) {
      dialogEnabled = true;
      dialog.checked = true;
      wake.checked = true;
    }
    void startCapture(dialogEnabled ? 'dialog' : 'push');
  }, true);
  dictate.addEventListener('click', () => { void startDictation(); });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && dictating) cancelDictation();
  }, true);
  dialog.addEventListener('change', () => {
    if (dictating) { dictating = false; finishing = false; stopCapture({discard: true}); }
    preferDialogue = dialog.checked;
    saveSwitch(DIALOGUE_SETTING, preferDialogue);
    if (dialog.checked) {
      dialogEnabled = true;
      // Keep an ongoing push recording valid; it will enter dialogue after its reply.
      if (capture?.kind !== 'push') epoch++;
      cancelTurn();
      if (phase === 'speaking' || phase === 'working') { void interruptAndRecord(); return; }
      if (capture?.kind === 'wake') stopCapture();
      void startCapture('dialog');
    } else endDialogWithDraft('Gesprächsmodus beendet.');
  });
  wake.addEventListener('change', () => {
    if (!wake.checked) {
      if (capture?.kind === 'wake' || opening?.kind === 'wake') endDialog('Namensmodus beendet.');
      return;
    }
    if (dialogEnabled) return;
    if (capture || opening || activeTurn || dictating || !canSend()) {
      wake.checked = false;
      setState('Namensmodus nach der laufenden Aufnahme oder Antwort einschalten.', phase);
      return;
    }
    epoch++;
    void startCapture('wake');
  });
  interruptMode.addEventListener('change', () => {
    try { window.localStorage.setItem(INTERRUPT_MODE_SETTING, interruptMode.value); } catch (_) {}
    interrupt.checked = interruptMode.value !== 'off';
    nameInterrupt();
    const turn = activeTurn;
    if (!turn) return;
    if (interrupt.checked) void startCapture('interrupt', turn);
    else disableInterruption(turn);
  });
  commandOnly.addEventListener('change', () => {
    saveSwitch(COMMAND_SETTING, commandOnly.checked);
    if (dialogEnabled) savePendingDictation();
  });
  rate.addEventListener('input', () => {
    showRate();
    if (playing) playing.playbackRate = Number(rate.value) || 1;
  });
  rate.addEventListener('change', () => {
    try { window.localStorage.setItem(RATE_SETTING, rate.value); } catch (_) {}
  });
  stop.addEventListener('click', () => {
    if (dictating) { finishDictation(); return; }
    const message = savePendingDictation() ? 'Diktat steht im Eingabefeld.' : 'Gestoppt.';
    void cancel({message, stopChat: true, endSession: true});
  });
  liveStop.addEventListener('click', () => {
    if (phase === 'idle' || phase === 'paused') { setState(''); return; }
    stop.click();
  });
  microphone.addEventListener('change', () => {
    if (capture || pendingStream || opening || pendingDictation) {
      if (capture?.kind === 'wake' || opening?.kind === 'wake') {
        endDialog('Mikrofon gewechselt. Namensmodus erneut einschalten.');
        return;
      }
      if (dictating) { endDictation('Mikrofon gewechselt. Diktat beendet. Der Text steht im Eingabefeld.'); return; }
      if (dialogEnabled) {
        endDialogWithDraft('Mikrofon gewechselt. Gesprächsmodus pausiert. Tippe auf „Sprechen“, um weiterzumachen.');
        return;
      }
      epoch++; stopCapture({discard: true});
      setState('Mikrofon gewechselt. Bitte Aufnahme erneut starten.');
    }
  });
  headset.addEventListener('click', () => {
    savePendingDictation();
    void cancel({message: 'Bluetooth-Freigabe schaltet das Mikrofon nicht um. Die tatsächliche Aufnahmequelle ist nicht bestätigt.', endSession: true});
  });
  navigator.mediaDevices?.addEventListener?.('devicechange', refreshMicrophones);
  void refreshMicrophones();
  window.addEventListener('myai:voice-stop', event => {
    const saved = event.detail?.preserveDraft && savePendingDictation();
    void cancel({message: saved ? 'Sprachmodus beendet. Diktat steht im Eingabefeld.' : 'Sprachmodus beendet.',
      quiet: event.detail?.replyStopped === true, endSession: true});
  });
  window.addEventListener('myai:mail-voice-capture-start', () => {
    micTest.cancel();
    if (capture || opening || activeTurn || chatRequests.size || pendingDictation) {
      const message = savePendingDictation()
        ? 'Mailaufnahme gestartet. Diktat steht im Eingabefeld.'
        : 'Mailaufnahme gestartet. Andere Sprachaufnahme beendet.';
      void cancel({message, endSession: true});
    }
  });
  window.addEventListener('myai:persona-changed', () => {
    nameInterrupt();
    if (capture?.kind === 'wake') standbyStatus();
  });
  window.addEventListener('myai:session-changed', () => {
    automaticReplyLanguage = language.value === 'en' ? 'en' : 'de';
    void cancel({message: 'Gespräch gewechselt. Sprachmodus beendet.', endSession: true});
  });
  window.addEventListener('myai:read-aloud', event => {
    const text = event.detail?.text;
    if (!voiceInForeground() || typeof text !== 'string' || !text.trim()) return;
    if (dictating) endVoiceSession();
    epoch++; stopCapture({discard: true}); cancelTurn();
    const reading = language.value === 'en' ? 'en' : 'de';
    const turn = {id: ++turnSequence, cancelled: false, raw: text.slice(0, MAX_RESPONSE_CHARS), limited: text.length > MAX_RESPONSE_CHARS, emitted: 0, queue: [], complete: true, worker: null, wake: null, language: reading, automatic: language.value === 'auto'};
    const parsed = takeSpeechSentences(turn.raw, {final: true, from: turn.emitted});
    queueSpeech(turn, parsed.sentences); activeTurn = turn;
    if (turn.limited) turn.queue.push(speechPiece(NOTES.long[reading], reading, {note: true}));
    turn.onComplete = () => {
      if (turn.id !== turnSequence) return;
      if (activeTurn === turn) activeTurn = null;
      if (turn.error) wake.checked = false;
      if (!turn.cancelled && turn.error) setState('Vorlesen fehlgeschlagen. Tippe auf „Sprechen“, um weiterzumachen.', 'paused');
      else if (!turn.cancelled && turn.limited && !dialogEnabled && !wake.checked) setState(NOTES.long.de, 'paused');
      else if (dialogEnabled && !document.hidden && !turn.cancelled) void startCapture('dialog');
      else if (wake.checked && !document.hidden && !turn.cancelled) void startCapture('wake');
      else if (!turn.cancelled) setState('');
    };
    startSpeechWorker(turn);
  });
  function updateForeground(message) {
    if (!voiceInForeground()) {
      if (!capture && !pendingStream && !opening && !activeTurn && !chatRequests.size && !wake.checked && !dialogEnabled && !pendingDictation && !dictating) return;
      const saved = savePendingDictation();
      void cancel({message: message + (saved ? ' Diktat steht im Eingabefeld.' : ''), endSession: true});
    }
    else void refreshMicrophones();
  }
  document.addEventListener('visibilitychange', () => updateForeground('Sprachmodus pausiert, weil der Tab nicht sichtbar ist.'));
  window.addEventListener('myai:android-foreground', () => updateForeground('Sprachmodus pausiert, weil MyAI im Hintergrund ist.'));
  // E2: Android tells when headphones come or go.
  window.addEventListener('myai:android-audio-route', () => { useOutput([]); });
  window.addEventListener('pagehide', () => {
    micTest.cancel();
    const saved = savePendingDictation();
    void cancel({message: saved ? 'Sprachmodus beendet. Diktat steht im Eingabefeld.' : 'Sprachmodus beendet.', endSession: true});
  });
}
