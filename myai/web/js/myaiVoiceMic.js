// Mikrofon: Pegel, kurzer Test mit Anhören und die Rückmeldung „hört mich mein Mikrofon?“.
// Der Test bleibt ganz im Browserfenster: nichts wird gesendet oder gespeichert, die Aufnahme
// verschwindet beim Schließen, beim nächsten Test und sobald das Sprechen beginnt.

export const LEVEL_FULL_RMS = 0.1;     // so laut ist normales Sprechen nah am Mikrofon: Balken voll
export const SILENT_RMS = 0.005;       // darunter hört das Mikrofon praktisch nichts
export const QUIET_RMS = 0.03;         // darunter ist die Stimme zu leise für eine gute Erkennung
export const SOUND_RMS = 0.02;         // ab hier zählt ein Pegel als Ton (wie in der Aufnahme)
export const CLIPPED_SAMPLE = 0.99;
export const CLIPPED_FRAMES = 3;
export const MIC_TEST_MS = 4000;
export const NO_SOUND_MS = 6000;

export const WORDS = {
  silent: 'Ich höre nichts. Ist das Mikrofon stumm geschaltet oder das falsche ausgewählt?',
  quiet: 'Ich höre dich, aber sehr leise. Sprich näher am Mikrofon oder stell die Eingangslautstärke höher.',
  loud: 'Das ist zu laut und übersteuert. Geh etwas weiter weg oder stell die Eingangslautstärke niedriger.',
  ok: 'Das Mikrofon funktioniert. Ich höre dich gut.',
};

export function rmsOf(samples) {
  if (!samples?.length) return 0;
  let energy = 0;
  for (let i = 0; i < samples.length; i++) energy += samples[i] * samples[i];
  return Math.sqrt(energy / samples.length);
}

// Bar length 0..1 for a loudness; the same scale everywhere a level is drawn.
export function levelFraction(rms) {
  if (!Number.isFinite(rms) || rms <= 0) return 0;
  return Math.min(1, rms / LEVEL_FULL_RMS);
}

// Collects what a stretch of audio sounded like: its loudest frame and whether it hit the ceiling.
export class LevelStats {
  constructor() { this.peakRms = 0; this.clippedFrames = 0; this.frames = 0; this.lastRms = 0; }

  feed(samples) {
    let peak = 0;
    for (let i = 0; i < samples.length; i++) {
      const value = Math.abs(samples[i]);
      if (value > peak) peak = value;
    }
    this.lastRms = rmsOf(samples);
    this.frames++;
    if (this.lastRms > this.peakRms) this.peakRms = this.lastRms;
    if (peak >= CLIPPED_SAMPLE) this.clippedFrames++;
    return this.lastRms;
  }
}

// What the person should do: silent → quiet/loud → good.
export function verdict(stats) {
  const state = !stats.frames || stats.peakRms < SILENT_RMS ? 'silent'
    : stats.clippedFrames >= CLIPPED_FRAMES ? 'loud'
    : stats.peakRms < QUIET_RMS ? 'quiet' : 'ok';
  return {state, text: WORDS[state]};
}

// During a recording the person is about to speak: after a while without any sound, say so (once).
export function shouldWarnNoSound({heardSound, warned, openedAt, now, limit = NO_SOUND_MS}) {
  return !heardSound && !warned && Number.isFinite(openedAt) && now - openedAt >= limit;
}

// 16-bit mono WAV at the microphone's own rate, for listening back in the browser only.
export function encodeWav(chunks, rate) {
  const count = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const buffer = new ArrayBuffer(44 + count * 2), view = new DataView(buffer);
  const write = (at, text) => { for (let i = 0; i < text.length; i++) view.setUint8(at + i, text.charCodeAt(i)); };
  write(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true); write(8, 'WAVE'); write(12, 'fmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true);
  view.setUint16(34, 16, true); write(36, 'data'); view.setUint32(40, count * 2, true);
  let at = 44;
  for (const chunk of chunks) {
    for (let i = 0; i < chunk.length; i++, at += 2) {
      const sample = Math.max(-1, Math.min(1, chunk[i]));
      view.setInt16(at, sample < 0 ? sample * 32768 : sample * 32767, true);
    }
  }
  return buffer;
}

/**
 * One short test recording: open the microphone, listen a few seconds with a live level, then say
 * how it sounded. Everything it opens is closed again on every way out (finish, cancel, error).
 *
 * states: idle → opening → recording → done | problem; `cancel()` returns to idle.
 */
export class MicTest {
  constructor({
    openStream, createContext, onLevel = () => {}, onState = () => {}, durationMs = MIC_TEST_MS,
    setTimer = (fn, ms) => setTimeout(fn, ms), clearTimer = id => clearTimeout(id),
    makeUrl = blob => URL.createObjectURL(blob), revokeUrl = url => URL.revokeObjectURL(url),
  }) {
    Object.assign(this, {openStream, createContext, onLevel, onState, durationMs, setTimer, clearTimer, makeUrl, revokeUrl});
    this.state = 'idle';
    this.url = null;
    this.result = null;
    this.error = null;
    this._session = null;
    this._run = 0;
  }

  _set(state) { this.state = state; this.onState(state, this); }

  get busy() { return this.state === 'opening' || this.state === 'recording'; }

  async start() {
    if (this.busy) return false;
    this._release();
    const run = ++this._run;
    this._set('opening');
    let stream = null, context = null;
    try {
      stream = await this.openStream();
      if (run !== this._run) { stream.getTracks().forEach(track => track.stop()); return false; }
      context = this.createContext();
      await context.resume?.();
      if (run !== this._run) { this._closeParts({stream, context}); return false; }
      const source = context.createMediaStreamSource(stream);
      const processor = context.createScriptProcessor(2048, 1, 1);
      const session = {stream, context, source, processor, chunks: [], stats: new LevelStats(), rate: context.sampleRate, timer: null};
      this._session = session;
      processor.onaudioprocess = event => {
        if (this._session !== session) return;
        event.outputBuffer?.getChannelData?.(0)?.fill(0);
        const samples = event.inputBuffer.getChannelData(0).slice();
        session.chunks.push(samples);
        this.onLevel(session.stats.feed(samples), session.stats);
      };
      source.connect(processor); processor.connect(context.destination);
      session.timer = this.setTimer(() => { if (this._session === session) this.finish(); }, this.durationMs);
      this._set('recording');
      return true;
    } catch (error) {
      this._closeParts({stream, context});
      this._session = null;
      if (run !== this._run) return false;
      this.error = error;
      this._set('problem');
      return false;
    }
  }

  finish() {
    const session = this._session;
    if (!session) return null;
    this._session = null;
    this._closeParts(session);
    this.result = verdict(session.stats);
    if (this.result.state !== 'silent' && session.chunks.length) {
      this.url = this.makeUrl(new Blob([encodeWav(session.chunks, session.rate)], {type: 'audio/wav'}));
    }
    session.chunks.length = 0;
    this.onLevel(0, session.stats);
    this._set('done');
    return this.result;
  }

  cancel() {
    this._run++;
    const session = this._session;
    this._session = null;
    if (session) this._closeParts(session);
    this._release();
    this.onLevel(0, null);
    if (this.state !== 'idle') this._set('idle');
  }

  _closeParts({stream, context, source, processor, timer}) {
    if (timer) this.clearTimer(timer);
    if (processor) { processor.onaudioprocess = null; processor.disconnect?.(); }
    source?.disconnect?.();
    stream?.getTracks().forEach(track => track.stop());
    context?.close?.().catch?.(() => {});
  }

  _release() {
    if (this.url) this.revokeUrl(this.url);
    this.url = null; this.result = null; this.error = null;
  }
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

/**
 * „Mikrofon testen“ in the voice settings: a short test, the level, a verdict in plain words and the
 * recording to listen to. `describeError` turns a browser error into {text, steps} (or null).
 */
export function mountMicTest(panel, {meter, getDeviceId, describeError, isBusy, openStream, createContext, onOpened = () => {}}) {
  const box = element('details', '', 'myai-voice-section myai-voice-test');
  box.id = 'myai-voice-test';
  box.append(element('summary', 'Mikrofon testen'));
  const body = element('div', '', 'myai-voice-section-body');
  const level = element('label', 'Lautstärke am Mikrofon', 'myai-voice-field');
  level.append(meter);
  const start = element('button', 'Test starten', 'myai-voice-test-start');
  start.type = 'button';
  const listen = element('button', 'Aufnahme anhören', 'myai-voice-test-listen');
  listen.type = 'button'; listen.hidden = true;
  const buttons = element('div', '', 'myai-voice-choice-buttons');
  buttons.append(start, listen);
  const status = element('p', '', 'myai-voice-test-status');
  status.setAttribute('role', 'status');
  const steps = element('ol', '', 'myai-voice-test-steps');
  steps.hidden = true;
  body.append(level, buttons, status, steps);
  box.append(body);
  panel.append(box);
  // Opened or answered: bring it into view (the settings are a small scrolling list).
  box.addEventListener('toggle', () => { if (box.open) box.scrollIntoView?.({block: 'nearest'}); });

  let audio = null;
  const stopAudio = () => {
    if (!audio) return;
    const playing = audio; audio = null;
    playing.pause?.();
    listen.textContent = 'Aufnahme anhören';
  };
  const show = (text, help = null) => {
    status.textContent = text;
    steps.replaceChildren(...(help?.steps || []).map(step => element('li', step)));
    steps.hidden = !help?.steps?.length;
    if (text && box.open) status.scrollIntoView?.({block: 'nearest'});
  };
  const test = new MicTest({
    openStream: () => openStream({deviceId: getDeviceId()}),
    createContext,
    onLevel: rms => { meter.value = Math.min(1, rms); },
    onState: (state, self) => {
      start.disabled = self.busy;
      listen.hidden = state !== 'done' || !self.url;
      if (state === 'opening') show('Mikrofon wird angefragt …');
      else if (state === 'recording') {
        onOpened();
        show('Sprich jetzt einen Satz. Der Test dauert ' + Math.round(self.durationMs / 1000) + ' Sekunden.');
      } else if (state === 'done') {
        show(self.result.text + (self.url ? ' Die Aufnahme bleibt nur in diesem Fenster.' : ''));
        start.textContent = 'Noch einmal testen';
      } else if (state === 'problem') {
        const help = describeError?.(self.error);
        // Browser errors (DOMException) are English; MyAI's own errors are German.
        const own = (!self.error?.name || self.error.name === 'Error') && self.error?.message;
        show(help ? help.text : own || 'Das Mikrofon konnte nicht geöffnet werden.', help);
        start.textContent = 'Noch einmal testen';
      } else { show(''); start.textContent = 'Test starten'; }
    },
  });
  start.addEventListener('click', () => {
    stopAudio();
    if (isBusy()) { show('Beende zuerst das Sprechen, dann kannst du das Mikrofon testen.'); return; }
    void test.start();
  });
  listen.addEventListener('click', () => {
    if (audio) { stopAudio(); return; }
    if (!test.url) return;
    audio = new Audio(test.url);
    listen.textContent = 'Anhören beenden';
    const own = audio;
    own.addEventListener('ended', () => { if (audio === own) stopAudio(); }, {once: true});
    Promise.resolve(own.play()).catch(() => { if (audio === own) stopAudio(); });
  });
  return {
    test,
    // Everything closed and forgotten: the microphone, the recording and its address.
    cancel() { stopAudio(); test.cancel(); },
  };
}
