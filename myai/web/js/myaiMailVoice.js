import { voiceInForeground } from './myaiVoiceFlow.js?v=20261203v1';

const MAX_RECORDING_MS = 30000;

function encodeWav(samples, rate) {
  const count = Math.floor(samples.length * 16000 / rate);
  const buffer = new ArrayBuffer(44 + count * 2), view = new DataView(buffer);
  const write = (at, value) => { for (let i = 0; i < value.length; i++) view.setUint8(at + i, value.charCodeAt(i)); };
  write(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true); write(8, 'WAVE'); write(12, 'fmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true); view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  write(36, 'data'); view.setUint32(40, count * 2, true);
  for (let i = 0; i < count; i++) {
    const start = Math.floor(i * rate / 16000), end = Math.max(start + 1, Math.floor((i + 1) * rate / 16000));
    let sum = 0;
    for (let j = start; j < end; j++) sum += samples[j] || 0;
    const sample = Math.max(-1, Math.min(1, sum / (end - start)));
    view.setInt16(44 + i * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
  }
  return buffer;
}

export function createMailVoiceCapture({getScope, isCurrent, onTranscript, onState, getLanguage = () => 'de', getRecognitionMode = () => 'local', transcribe = transcribeLocally}) {
  let active = null, pending = null, sequence = 0;
  const AudioContext = window.AudioContext || window.webkitAudioContext;

  function valid(job) { return job.id === sequence && !job.controller.signal.aborted && voiceInForeground() && isCurrent(job.scope); }
  function current(job) { return active === job && valid(job); }
  function cleanup(job) {
    if (job.cleaned) return;
    job.cleaned = true;
    clearTimeout(job.timer);
    try { if (job.processor) { job.processor.onaudioprocess = null; job.processor.disconnect(); } } catch (_) {}
    try { job.source?.disconnect(); } catch (_) {}
    try { job.stream?.getTracks().forEach(track => track.stop()); } catch (_) {}
    try { const closing = job.context?.close(); closing?.catch?.(() => {}); } catch (_) {}
  }
  function cancel(message = '') {
    const job = active || pending;
    sequence++;
    active = pending = null;
    if (job) { job.controller.abort(); cleanup(job); }
    if (message) onState(message);
  }
  async function start() {
    if (pending || !voiceInForeground()) return;
    if (active) { await stop(); return; }
    const scope = getScope();
    if (!scope) { onState('Öffne Mail im Chat und wähle ein Postfach.'); return; }
    if (!AudioContext || !navigator.mediaDevices?.getUserMedia) { onState('Mikrofonaufnahme wird hier nicht unterstützt.'); return; }
    const job = {id: ++sequence, scope, controller: new AbortController(), chunks: [], length: 0};
    active = job;
    window.dispatchEvent(new CustomEvent('myai:mail-voice-capture-start'));
    onState('Mikrofon öffnet sich …');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio: true, video: false});
      if (!current(job)) {
        stream.getTracks().forEach(track => track.stop());
        if (active === job) cancel();
        return;
      }
      job.stream = stream;
      for (const track of job.stream.getTracks()) track.addEventListener?.('ended', () => {
        if (current(job)) cancel('Mikrofon getrennt. Aufnahme verworfen.');
      }, {once:true});
      job.context = new AudioContext();
      await job.context.resume();
      if (!current(job)) {
        if (active === job) cancel();
        return;
      }
      job.rate = job.context.sampleRate;
      job.source = job.context.createMediaStreamSource(job.stream);
      job.processor = job.context.createScriptProcessor(2048, 1, 1);
      job.processor.onaudioprocess = event => {
        if (!current(job)) return;
        event.outputBuffer?.getChannelData?.(0)?.fill(0);
        const samples = event.inputBuffer.getChannelData(0).slice();
        const remain = Math.max(0, Math.floor(job.rate * MAX_RECORDING_MS / 1000) - job.length);
        if (remain) { const part = samples.slice(0, remain); job.chunks.push(part); job.length += part.length; }
        if (job.length >= job.rate * MAX_RECORDING_MS / 1000) void stop();
      };
      job.source.connect(job.processor); job.processor.connect(job.context.destination);
      job.timer = setTimeout(() => { if (current(job)) void stop(); }, MAX_RECORDING_MS);
      onState('Aufnahme läuft. Erneut drücken, um den Text zu erkennen.');
    } catch (error) {
      if (active === job) {
        const showError = current(job);
        cancel();
        if (showError) onState(error.message || 'Mikrofon konnte nicht geöffnet werden.');
      }
    }
  }
  async function stop() {
    const job = active;
    if (!job) {
      if (pending) cancel('Spracherkennung abgebrochen.');
      return;
    }
    if (!voiceInForeground()) { cancel(); return; }
    if (!Number.isFinite(job.rate)) {
      cancel('Mikrofonfreigabe abgebrochen.');
      return;
    }
    active = null;
    pending = job;
    clearTimeout(job.timer);
    if (!isCurrent(job.scope) || job.length < job.rate * 0.15) {
      const scopeCurrent = isCurrent(job.scope);
      pending = null;
      sequence++;
      job.controller.abort(); cleanup(job);
      if (sequence === job.id + 1) onState(scopeCurrent ? 'Keine Sprache erkannt.' : 'Aufnahme verworfen, weil sich der Mailkontext geändert hat.');
      return;
    }
    const samples = new Float32Array(job.length); let offset = 0;
    for (const chunk of job.chunks) { samples.set(chunk, offset); offset += chunk.length; }
    const audio = encodeWav(samples, job.rate);
    cleanup(job);
    onState(getRecognitionMode() === 'mistral' ? 'Sprache wird über Mistral erkannt …' : 'Sprache wird lokal erkannt …');
    try {
      const result = await transcribe(audio, job.controller.signal, getLanguage() || 'de');
      const text = typeof result === 'string' ? result : result?.text || '';
      const notice = typeof result === 'object' ? result?.notice || '' : '';
      if (pending !== job || !valid(job)) return;
      if (notice) window.uiModule?.showToast?.(notice, 5000);
      if (text) { onTranscript(text, job.scope); onState(notice || 'Bitte prüfe den Text und sende die Mailfrage bei Bedarf selbst.'); }
      else onState(notice || 'Keine Sprache erkannt.');
    } catch (error) {
      if (pending === job && valid(job)) onState(error.message || 'Spracherkennung fehlgeschlagen.');
    } finally { if (pending === job) pending = null; }
  }
  function stopInBackground() {
    if (active || pending) cancel('Diktat beim Verlassen der Ansicht beendet.');
  }
  function updateForeground() { if (!voiceInForeground()) stopInBackground(); }
  document.addEventListener('visibilitychange', updateForeground);
  window.addEventListener('myai:android-foreground', updateForeground);
  window.addEventListener('pagehide', stopInBackground);
  return {start, stop, cancel, busy: () => !!active || !!pending};
}

async function transcribeLocally(audio, signal, language) {
  const response = await fetch('/api/myai/voice/transcribe?language=' + encodeURIComponent(language), {
    method: 'POST', headers: {'Content-Type': 'audio/wav'}, body: audio, signal,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Spracherkennung fehlgeschlagen.');
  return {
    text: typeof data.text === 'string' ? data.text.trim() : '',
    notice: typeof data.notice === 'string' ? data.notice : '',
  };
}
