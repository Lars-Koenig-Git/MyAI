// U7: one account on every device. Adding a device means signing in there with the same password;
// a QR code on this screen spares the phone the search (and works where the home network hides it).
const accountPath = '/api/myai/assistant/devices/account';
const pairedPath = '/api/myai/assistant/devices/preview/paired';

async function load(path, options) {
  const response = await fetch(path, {credentials: 'same-origin', cache: 'no-store', ...options});
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(typeof data?.detail === 'string' ? data.detail : 'Das hat nicht geklappt. Versuch es noch einmal.');
  return data;
}

// Looking at MyAI connects the paired devices now instead of after a long pause.
function wakeDevices() {
  void fetch(`${pairedPath}/wake`, {method: 'POST', credentials: 'same-origin'}).catch(() => {});
}

function when(seconds) {
  return new Date(seconds * 1000).toLocaleString('de-DE', {dateStyle: 'short', timeStyle: 'short'});
}

// Plain names; two alike get a number.
function names(devices, account) {
  const known = new Map(account.map(item => [item.pin, item.name]));
  const base = devices.map(device => known.get(device.pin_hex)
    || (device.last?.peer_device === 'phone' ? 'Handy' : device.last?.peer_device === 'pc' ? 'PC' : 'Gerät'));
  const seen = new Map();
  return base.map(name => {
    const count = (seen.get(name) || 0) + 1;
    seen.set(name, count);
    return base.filter(other => other === name).length > 1 ? `${name} ${count}` : name;
  });
}

export function initMyaiAccountDevices(nav) {
  if (!nav) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'myai-account-devices-open';
  button.className = 'myai-nav-item';
  // „Geräte“ in Daten und Sicherung: add a device and undo a pairing in one place.
  button.textContent = 'Geräte';
  nav.prepend(button);
  wakeDevices();
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') wakeDevices(); });

  const dialog = document.createElement('dialog');
  dialog.id = 'myai-account-devices-dialog';
  dialog.className = 'myai-backup-dialog myai-account-devices';
  dialog.setAttribute('aria-labelledby', 'myai-account-devices-title');
  dialog.innerHTML = `
    <div class="myai-dialog-head"><h2 id="myai-account-devices-title">Geräte</h2><button type="button" class="close-btn" data-account-x aria-label="Schließen">✖</button></div>
    <h3>Gerät hinzufügen</h3>
    <p>So nutzt du MyAI auch auf deinem Handy, Laptop oder Tablet, mit denselben Chats, Notizen und Einstellungen:</p>
    <p class="small myai-account-qr-state" data-account-qr-state role="status" hidden></p>
    <button type="button" class="myai-account-qr-new" data-account-qr-new hidden>Neuen QR-Code zeigen</button>
    <div class="myai-account-qr" data-account-qr hidden>
      <div class="myai-account-qr-code"><img data-account-qr-image alt="QR-Code zum Anmelden deines Handys" width="200" height="200" hidden></div>
      <ol class="myai-account-steps">
        <li>Installiere MyAI auf dem Handy.</li>
        <li>Öffne am Handy die Kamera und richte sie auf den QR-Code. Tippe auf den Hinweis, der erscheint: MyAI öffnet sich.</li>
        <li>Gib dort dein MyAI-Passwort ein, dasselbe wie hier.</li>
        <li>Tippe hier auf <strong>„Zulassen“</strong>, wenn MyAI fragt. Fertig.</li>
      </ol>
    </div>
    <p class="small myai-account-qr-fallback" data-account-qr-fallback hidden>Geht nicht? Am Handy „Anmelden“ wählen und dein Passwort eingeben. Auf einem Laptop genauso.</p>
    <ol class="myai-account-steps" data-account-steps>
      <li>Installiere MyAI auf dem anderen Gerät und öffne es.</li>
      <li>Wähle dort <strong>„Ich nutze MyAI schon auf einem anderen Gerät: Anmelden“</strong>.</li>
      <li>Gib dort dein MyAI-Passwort ein, dasselbe wie hier.</li>
      <li>Tippe hier auf <strong>„Zulassen“</strong>, wenn MyAI fragt. Fertig.</li>
    </ol>
    <p class="myai-account-ready" data-account-ready role="status"></p>
    <div class="myai-account-off" data-account-off hidden>
      <p>Anmelden neuer Geräte ist ausgeschaltet, weil zu oft ein falsches Passwort eingegeben wurde. Warst du das selbst, schalte es wieder ein.</p>
      <button type="button" data-account-on>Wieder einschalten</button>
    </div>
    <p class="small myai-account-failures" data-account-failures hidden></p>
    <p class="small myai-account-password-news" data-account-password-news hidden></p>
    <p class="small">Beide Geräte müssen im selben WLAN sein. Von unterwegs geht das Anmelden noch nicht.</p>
    <h3>Deine Geräte</h3>
    <p class="small" data-account-unpair-hint hidden>Gerät nicht mehr erreichbar, verkauft oder verloren? Dann hebe hier die Kopplung auf. Die Daten auf dem Gerät bleiben dort.</p>
    <ul class="myai-account-list" data-account-list></ul>
    <p class="small" data-account-password hidden>Änderst du dein Passwort, gilt das neue auf allen deinen Geräten. Dort gibst du es beim nächsten Öffnen von MyAI ein.</p>
    <details class="myai-account-other">
      <summary>Das andere Gerät hat schon ein eigenes Konto?</summary>
      <p>Öffne MyAI dort neu und wähle beim Anmelden „Anderes Konto …“. Dann meldest du dich mit deinem Passwort an. Die Daten auf dem anderen Gerät werden dabei durch dein Konto ersetzt.</p>
    </details>
    <p class="small" data-account-previous hidden></p>
    <p data-account-message role="status"></p>
    <div class="myai-account-actions"><button type="button" data-account-close>Schließen</button></div>`;
  document.body.append(dialog);
  const get = key => dialog.querySelector(`[data-account-${key}]`);
  // The opened „unterwegs“ rows (and their „Details“) stay open when the list is drawn anew.
  const opened = new Set();
  let timer = null;
  let shown = '';
  let asking = null;
  // The QR code: asked for once per opening while this device is ready; gone when the dialog closes.
  let qr = {state: 'none', image: '', error: '', requested: false};

  const qrTexts = {
    open: 'Der QR-Code gilt drei Minuten und nur für ein Gerät.',
    used: 'Der QR-Code wurde gerade benutzt. Tippe hier auf „Zulassen“, sobald MyAI fragt.',
    expired: 'Der QR-Code ist abgelaufen.',
    wrong: 'Mit diesem QR-Code kam dreimal ein falsches Passwort. Er gilt nicht mehr.',
  };

  function showQr(ready) {
    const shows = ready && qr.requested && !qr.error;
    const open = shows && qr.state === 'open' && Boolean(qr.image);
    get('qr').hidden = !shows;
    get('qr-fallback').hidden = !shows;
    get('steps').hidden = shows;
    const image = get('qr-image');
    if (open) image.src = qr.image;
    else image.removeAttribute('src');
    image.hidden = !open;
    const text = ready ? qr.error || (qr.image ? qrTexts[qr.state] || '' : '') : '';
    get('qr-state').hidden = !text;
    get('qr-state').textContent = text;
    get('qr-new').hidden = !ready || !(qr.error || (qr.image && !open));
  }

  async function newCode() {
    qr = {...qr, requested: true, error: ''};
    try {
      const data = await load(`${accountPath}/code`, {method: 'POST'});
      qr = {state: data.state, image: data.qr, error: '', requested: true};
    } catch (error) {
      qr = {state: 'none', image: '', error: error.message, requested: true};
    }
    if (!dialog.open) {
      void closeCode();
      return;
    }
    shown = '';
    void refresh();
  }

  function closeCode() {
    qr = {state: 'none', image: '', error: '', requested: false};
    return fetch(`${accountPath}/code`, {method: 'DELETE', credentials: 'same-origin', keepalive: true}).catch(() => {});
  }

  function fold(key, title) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = title;
    details.open = opened.has(key);
    details.addEventListener('toggle', () => {
      if (details.open) opened.add(key);
      else opened.delete(key);
    });
    details.append(summary);
    return details;
  }

  // Away from home both devices reach each other through the person's own Tailscale account.
  function away(device, name) {
    const {state, here, there} = device.away;
    const titles = {
      setup: 'Auch unterwegs verbinden',
      ready: 'Klappt auch unterwegs',
      untried: 'Eingerichtet, noch nicht ausprobiert',
      blocked: 'Unterwegs klappt es noch nicht',
      off: 'Tailscale ist auf diesem Gerät aus',
      unreachable: `${name} gerade nicht erreichbar`,
    };
    const details = fold(device.pin_hex, titles[state]);
    details.className = `myai-account-away myai-account-away-${state}`;
    const text = document.createElement('p');
    text.className = 'small';
    if (state === 'setup') {
      const steps = document.createElement('ol');
      steps.className = 'myai-account-steps';
      for (const [sentence, link] of [
        ['Installiere Tailscale auf diesem Gerät.', 'https://tailscale.com/download'],
        [`Installiere Tailscale auf „${name}“.`, 'https://tailscale.com/download'],
        ['Melde dich auf beiden mit demselben Konto an und lass Tailscale an.', ''],
      ]) {
        const step = document.createElement('li');
        step.textContent = sentence;
        if (link) {
          const open = document.createElement('a');
          open.href = link;
          open.target = '_blank';
          open.rel = 'noopener noreferrer';
          open.textContent = 'Zur offiziellen Seite';
          step.append(' ', open);
        }
        steps.append(step);
      }
      text.textContent = 'Danach reicht ein Abgleich zu Hause.';
      details.append(steps, text);
    } else {
      text.textContent = {
        ready: 'Solange beide Geräte an sind, gleicht MyAI auch ohne euer WLAN ab.',
        untried: 'MyAI probiert den Weg bei einem Abgleich selbst aus.',
        blocked: 'Prüfe: auf beiden Geräten dasselbe Tailscale-Konto, Tailscale an, und die Firewall am PC lässt MyAI durch.',
        off: 'Zu Hause im WLAN gleicht MyAI trotzdem ab. Für unterwegs schalte Tailscale ein.',
        unreachable: `Ist „${name}“ an und MyAI dort offen? MyAI versucht es von selbst wieder.`,
      }[state];
      const technical = fold(`${device.pin_hex}-technical`, 'Details');
      const addresses = document.createElement('p');
      addresses.className = 'small';
      addresses.textContent = `Adresse in Tailscale: dieses Gerät ${here || 'keine'}, ${name} ${there}`;
      technical.append(addresses);
      details.append(text, technical);
    }
    return details;
  }

  function row(device, name) {
    const item = document.createElement('li');
    const text = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = name;
    const state = document.createElement('span');
    state.className = 'small';
    const last = device.last;
    state.textContent = last?.completed_at ? `Zuletzt abgeglichen am ${when(last.completed_at)}` : 'Wartet auf den ersten Abgleich';
    text.append(title, document.createElement('br'), state);
    item.append(text);
    const conflicts = device.pending_conflict_count || last?.conflicts || 0;
    if (conflicts) {
      const note = document.createElement('p');
      note.className = 'small';
      note.textContent = conflicts === 1 ? 'Ein Eintrag passt nicht zusammen.' : `${conflicts} Einträge passen nicht zusammen.`;
      const look = document.createElement('button');
      look.type = 'button';
      look.textContent = 'Ansehen';
      look.addEventListener('click', () => {
        dialog.close();
        document.getElementById('myai-device-preview-open')?.click();
      });
      note.append(' ', look);
      item.append(note);
    }
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'myai-account-remove';
    remove.dataset.accountRemove = device.pin_hex;
    remove.textContent = asking === device.pin_hex ? `Kopplung mit „${name}“ wirklich aufheben` : 'Kopplung aufheben';
    remove.addEventListener('click', async () => {
      if (asking !== device.pin_hex) {
        asking = device.pin_hex;
        get('message').textContent = `„${name}“ gleicht dann nicht mehr mit diesem Gerät ab. Die Daten dort bleiben. Tippe noch einmal zum Bestätigen.`;
        shown = '';
        void refresh();
        return;
      }
      remove.disabled = true;
      try {
        await load(`${pairedPath}/${device.pin_hex}`, {method: 'DELETE'});
        get('message').textContent = `Die Kopplung mit „${name}“ ist aufgehoben.`;
      } catch (error) {
        get('message').textContent = error.message;
      }
      asking = null;
      shown = '';
      void refresh();
    });
    item.append(remove, away(device, name));
    return item;
  }

  async function refresh() {
    if (!dialog.open) return;
    try {
      const [account, {devices}] = await Promise.all([load(accountPath), load(`${pairedPath}/list`)]);
      if (!dialog.open) return;
      if (qr.image && account.code) qr.state = account.code.state;
      const serialized = JSON.stringify([{...account, code: account.code?.state}, devices, asking, qr]);
      if (serialized === shown) return;
      shown = serialized;
      const ready = account.ready && !account.joining_off;
      if (ready && !qr.requested) void newCode();
      showQr(ready);
      get('ready').hidden = account.joining_off;
      get('ready').textContent = ready
        ? `Dieses Gerät (${account.this_device}) ist bereit. Lass MyAI hier offen, während du das andere Gerät anmeldest.`
        : 'Dieses Gerät ist noch nicht bereit. Melde dich hier einmal ab und mit deinem Passwort wieder an, dann klappt es.';
      get('ready').classList.toggle('myai-account-not-ready', !ready);
      get('off').hidden = !account.joining_off;
      get('failures').hidden = !account.failures || account.joining_off;
      get('failures').textContent = account.failures
        ? `${account.failures === 1 ? 'Einmal hat' : `${account.failures}-mal hat`} ein anderes Gerät ein falsches Passwort eingegeben, `
          + `zuletzt am ${when(account.last_failure)}. Warst du das nicht, ändere dein Passwort unter Einstellungen → Konto.`
        : '';
      const news = account.password_notice || account.password_news;
      get('password-news').hidden = !news;
      get('password-news').textContent = news || '';
      get('previous').hidden = !account.previous_data;
      get('previous').textContent = account.previous_data || '';
      const list = get('list');
      const labels = names(devices, account.account_devices);
      list.replaceChildren(...devices.map((device, index) => row(device, labels[index])));
      if (!devices.length) {
        const empty = document.createElement('li');
        empty.className = 'small';
        empty.textContent = 'Noch kein anderes Gerät.';
        list.append(empty);
      }
      get('password').hidden = !account.account_devices.length;
      get('unpair-hint').hidden = !devices.length;
    } catch (error) {
      get('message').textContent = error.message;
    }
  }

  button.addEventListener('click', () => {
    wakeDevices();
    shown = '';
    asking = null;
    get('message').textContent = '';
    dialog.showModal();
    void refresh();
    timer = setInterval(refresh, 4000);
  });
  get('close').addEventListener('click', () => dialog.close());
  get('x').addEventListener('click', () => dialog.close());
  get('qr-new').addEventListener('click', () => void newCode());
  get('on').addEventListener('click', async () => {
    get('on').disabled = true;
    try {
      await load(`${accountPath}/joining`, {method: 'POST'});
      get('message').textContent = 'Anmelden neuer Geräte ist wieder eingeschaltet.';
    } catch (error) {
      get('message').textContent = error.message;
    }
    get('on').disabled = false;
    shown = '';
    void refresh();
  });
  dialog.addEventListener('close', () => {
    clearInterval(timer);
    timer = null;
    void closeCode();
  });
}

// U7: once per page, while a newer password from another device is known but not typed here.
let shownNotice = '';
function showPasswordNotice(text) {
  let banner = document.getElementById('myai-password-notice');
  if (!text) {
    banner?.remove();
    return;
  }
  let dismissed = '';
  try { dismissed = sessionStorage.getItem('myai-password-notice') || ''; } catch { /* private mode */ }
  if (banner || text === shownNotice || text === dismissed) return;
  shownNotice = text;
  banner = document.createElement('div');
  banner.id = 'myai-password-notice';
  banner.className = 'myai-password-notice';
  banner.setAttribute('role', 'status');
  const message = document.createElement('span');
  message.textContent = text;
  const close = document.createElement('button');
  close.type = 'button';
  close.textContent = 'Verstanden';
  close.addEventListener('click', () => {
    banner.remove();
    try { sessionStorage.setItem('myai-password-notice', text); } catch { /* private mode */ }
  });
  banner.append(message, close);
  document.body.append(banner);
}

// U7: the question on this device when a new one signed in with the right password.
// Polling also tells MyAI that someone is here to answer, so joining stays open only then.
export function initMyaiJoinQuestion() {
  const dialog = document.createElement('dialog');
  dialog.id = 'myai-join-question';
  dialog.className = 'myai-backup-dialog myai-account-devices';
  dialog.setAttribute('aria-labelledby', 'myai-join-question-title');
  dialog.innerHTML = `
    <h2 id="myai-join-question-title">Neues Gerät</h2>
    <p data-join-text></p>
    <p class="small">Es bekommt dann deine Chats, Notizen, Einstellungen und Schlüssel. Warst du das nicht, tippe auf „Ablehnen“.</p>
    <div class="myai-account-actions">
      <button type="button" data-join-decline>Ablehnen</button>
      <button type="button" class="myai-join-allow" data-join-allow>Zulassen</button>
    </div>`;
  document.body.append(dialog);
  let current = null;
  const allow = dialog.querySelector('[data-join-allow]');
  const answer = async allow => {
    const request = current;
    if (!request) return;
    current = null;
    dialog.close();
    await fetch(`${accountPath}/request/${encodeURIComponent(request)}`, {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({allow}),
    }).catch(() => {});
  };
  allow.addEventListener('click', () => void answer(true));
  dialog.querySelector('[data-join-decline]').addEventListener('click', () => void answer(false));
  dialog.addEventListener('cancel', event => { event.preventDefault(); void answer(false); });
  async function poll() {
    // Only a visible page the person is looking at keeps joining open here (not a tab in the background).
    const present = document.visibilityState === 'visible' && document.hasFocus();
    try {
      const {request, password_notice: notice} = await load(`${accountPath}/request${present ? '?present=1' : ''}`);
      showPasswordNotice(notice);
      if (request && request.id !== current) {
        current = request.id;
        dialog.querySelector('[data-join-text]').textContent = request.qr
          ? `Ein neues Gerät (${request.name}) hat den QR-Code gescannt und möchte sich bei deinem Konto anmelden. Zulassen?`
          : `Ein neues Gerät (${request.name}) möchte sich bei deinem Konto anmelden. Zulassen?`;
        // „Ablehnen“ has the focus; „Zulassen“ needs a deliberate click after a moment.
        allow.disabled = true;
        setTimeout(() => { allow.disabled = false; }, 1000);
        if (!dialog.open) dialog.showModal();
        dialog.querySelector('[data-join-decline]').focus();
      } else if (!request && dialog.open) {
        current = null;
        dialog.close();
      }
    } catch {
      // Logged out or MyAI stopped: nothing to ask.
    }
  }
  void poll();
  setInterval(poll, 3000);
}
