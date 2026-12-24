// Eine laufende Antwort. Sie gehört fest zu ihrem Chat (myaiOpenChats.js), auch wenn gerade ein anderer zu sehen ist.

export class ChatRun {
  constructor(chat, {request = (...args) => fetch(...args), cancelUpload = () => {}} = {}) {
    this.chat = chat;
    this.controller = new AbortController();
    this.sessionId = null;   // die Kennung des Gesprächs, sobald MyAI angefangen hat
    this.token = null;       // weist genau diese Antwort beim Stoppen aus
    this.messageId = null;   // die gespeicherte Frage
    this.replaces = '';      // CA1: die Nachricht, ab der diese Antwort den Verlauf ersetzt
    this.turn = null;        // was davon schon zu lesen ist (myaiLiveTurn.js)
    this.stopped = false;    // die Person hat sie gestoppt
    this.finished = false;   // ganz angekommen und gespeichert
    this.dropped = false;    // überholt: nichts mehr anzeigen
    this.endChat = false;    // „Gespräch beenden“: danach geht es in einem neuen Chat weiter
    this.ended = new Promise(resolve => { this.end = resolve; });
    this.request = request;
    this.cancelUpload = cancelUpload;
    this.stopping = null;
  }

  get signal() { return this.controller.signal; }
  get known() { return Boolean(this.sessionId && this.token); }

  drop() {
    this.dropped = true;
    this.controller.abort();
    this.cancelUpload();
  }

  // Ergebnis: 'stopped' (abgebrochen), 'finished' (war schon fertig) oder 'unknown' (MyAI kennt sie nicht mehr;
  // ob ihre letzte Aktion noch ausgeführt wurde, ist offen).
  stop() {
    this.stopped = true;
    if (!this.sessionId) {
      this.controller.abort();
      this.cancelUpload();
      return Promise.resolve('stopped');
    }
    this.stopping ??= (async () => {
      try {
        const response = await this.request(`/api/myai/assistant/sessions/${encodeURIComponent(this.sessionId)}/stop`,
          {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({run_token: this.token})});
        if (!response.ok && this.chat.run === this) throw new Error('Auftrag konnte nicht gestoppt werden. Bitte erneut versuchen.');
        let answer = null;
        try { if (response.ok) answer = await response.json(); } catch { /* ohne lesbare Antwort bleibt es offen */ }
        if (answer?.stopped === true) return 'stopped';
        return this.finished ? 'finished' : 'unknown';
      } finally { this.stopping = null; }
    })();
    return this.stopping;
  }

  // Der gespeicherte Verlauf, solange die Antwort läuft: ihre Frage und was sie ersetzt stehen schon in `turn`.
  before(messages) {
    if (!this.turn) return messages;
    const at = messages.findIndex(message => message.id && (message.id === this.replaces
      || (!this.turn.answerOnly && message.id === this.messageId)));
    return at < 0 ? messages : messages.slice(0, at);
  }
}

const pause = (time, signal) => new Promise((resolve, reject) => {
  const stop = () => { clearTimeout(timer); reject(signal.reason); };
  const timer = setTimeout(() => { signal?.removeEventListener('abort', stop); resolve(); }, time);
  signal?.addEventListener('abort', stop, {once: true});
});

// Schickt eine Nachricht ab. Entsteht in diesem Chat gerade noch eine Antwort (zweites Fenster, anderes Gerät an
// diesem PC), wartet sie und geht danach von selbst raus, bis die Person stoppt. `first` ist das schon gelesene Stück.
export async function openAnswer(post, {signal, waits = true, onWait = () => {}, time = 2000} = {}) {
  for (;;) {
    const result = await post();
    if (result.status === 409 && waits) {
      const refused = await result.clone().json().catch(() => null);
      if (refused?.detail?.code !== 'CHAT_BUSY') return {result};
    } else {
      if (!result.ok || !result.body) return {result};
      const reader = result.body.getReader();
      if (!waits) return {result, reader};
      const first = await reader.read();
      let code = '';
      try { code = JSON.parse(new TextDecoder().decode(first.value).split('\n')[0].slice(6)).code; } catch { /* der Anfang einer Antwort */ }
      if (code !== 'CHAT_BUSY') return {result, reader, first};
      reader.cancel().catch(() => {});
    }
    onWait();
    await pause(time, signal);
  }
}
