const API_BASE = window.location.origin;

async function requestJson(url, options = {}) {
  const response = await fetch(`${API_BASE}${url}`, {
    credentials: 'same-origin',
    ...options,
    headers: { ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.detail || data.error || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
}

function supportedProvider(calendar) {
  return ['google', 'microsoft'].includes(String(calendar?.source || '').toLowerCase());
}

function connectedExternalCalendar(calendar) {
  return ['google', 'microsoft', 'caldav', 'ics'].includes(String(calendar?.source || '').toLowerCase());
}

function previewRows(event) {
  if (!event) return [];
  const start = event.start?.date || event.start?.dateTime || '';
  const end = event.end?.date || event.end?.dateTime || '';
  const endLabel = event.start?.date ? 'Ende (exklusiv)' : 'Ende';
  return [
    ['Titel', event.title],
    ['Beginn', start],
    [endLabel, end],
    ['Ort', event.location],
    ['Beschreibung', event.description],
  ].filter(([, value]) => value !== undefined && value !== null && value !== '');
}

function showReviewDialog(preview, { onAccepted } = {}) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'modal';
    overlay.style.cssText = 'display:flex;z-index:12000;';
    overlay.setAttribute('role', 'presentation');

    const currentRows = previewRows(preview.current);
    const proposedRows = previewRows(preview.event);
    const rows = (items) => items.length
      ? `<dl style="display:grid;grid-template-columns:minmax(88px,auto) 1fr;gap:6px 12px;margin:8px 0 0;">
          ${items.map(([label, value]) => `<dt style="opacity:.65;">${escapeHtml(label)}</dt><dd style="margin:0;overflow-wrap:anywhere;white-space:pre-wrap;">${escapeHtml(value)}</dd>`).join('')}
        </dl>`
      : '<p style="opacity:.65;margin:8px 0 0;">Keine Termindetails.</p>';

    overlay.innerHTML = `<section class="modal-content" role="dialog" aria-modal="true" aria-labelledby="myai-calendar-write-title" style="width:520px;max-width:94vw;max-height:88vh;overflow:auto;">
      <header class="modal-header">
        <h2 id="myai-calendar-write-title" style="font-size:16px;margin:0;">${preview.action === 'delete' ? 'Termin löschen?' : preview.action === 'update' ? 'Terminänderung prüfen' : 'Termin erstellen?'}</h2>
        <button type="button" data-write-close aria-label="Schließen" class="close-btn">×</button>
      </header>
      <div class="modal-body" style="padding:16px;">
        <p style="margin:0 0 12px;">Ziel: <strong>${escapeHtml(typeof preview.calendar === 'string' ? preview.calendar : preview.calendar?.name || '')}</strong> · ${escapeHtml(preview.provider || '')}${preview.account ? ` · ${escapeHtml(typeof preview.account === 'string' ? preview.account : preview.account.email || '')}` : ''}</p>
        ${currentRows.length ? `<section aria-label="Aktueller Termin" style="padding:10px;border:1px solid var(--border);border-radius:var(--radius-m);margin-bottom:10px;"><strong>Aktuell</strong>${rows(currentRows)}</section>` : ''}
        ${preview.action === 'delete' ? '<p>Dieser Termin wird nach deiner Bestätigung im verbundenen Kalender gelöscht.</p>' : `<section aria-label="Vorgeschlagener Termin" style="padding:10px;border:1px solid var(--border);border-radius:var(--radius-m);"><strong>Vorgeschlagen</strong>${rows(proposedRows)}</section>`}
        <p data-write-status role="status" aria-live="polite" style="min-height:1.25em;margin:12px 0 0;"></p>
      </div>
      <footer style="display:flex;justify-content:flex-end;gap:8px;padding:0 16px 16px;">
        <button type="button" data-write-cancel class="cal-btn">Abbrechen</button>
        <button type="button" data-write-confirm class="cal-btn cal-btn-primary">${preview.action === 'delete' ? 'Löschen bestätigen' : 'Bestätigen'}</button>
      </footer>
    </section>`;
    document.body.appendChild(overlay);

    const status = overlay.querySelector('[data-write-status]');
    const confirm = overlay.querySelector('[data-write-confirm]');
    let handled = false;
    let busy = false;
    const onKey = event => {
      if (event.key === 'Escape' && !busy) {
        event.preventDefault();
        close(true);
      }
    };
    const close = async (cancelPreview) => {
      if (handled) return;
      if (busy) return;
      handled = true;
      if (cancelPreview && preview.id && preview.status === 'pending') {
        try { await requestJson(`/api/myai/calendar/write/previews/${encodeURIComponent(preview.id)}`, { method: 'DELETE' }); }
        catch (_) { /* A closed dialog cannot confirm a preview. */ }
      }
      document.removeEventListener('keydown', onKey);
      overlay.remove();
      resolve(false);
    };
    overlay.querySelector('[data-write-close]').addEventListener('click', () => close(true));
    overlay.querySelector('[data-write-cancel]').addEventListener('click', () => close(true));
    overlay.addEventListener('click', event => { if (event.target === overlay) close(true); });
    document.addEventListener('keydown', onKey);

    confirm.addEventListener('click', async () => {
      if (busy || handled) return;
      busy = true;
      confirm.disabled = true;
      overlay.querySelector('[data-write-cancel]').disabled = true;
      overlay.querySelector('[data-write-close]').disabled = true;
      status.textContent = 'Bestätigung wird verarbeitet…';
      try {
        const result = await requestJson(`/api/myai/calendar/write/previews/${encodeURIComponent(preview.id)}/confirm`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ digest: preview.digest }),
        });
        if (result.status === 'accepted') {
          handled = true;
          document.removeEventListener('keydown', onKey);
          status.textContent = 'Im verbundenen Kalender bestätigt.';
          onAccepted?.(result);
          window.dispatchEvent(new Event('calendar-refresh'));
          setTimeout(() => { overlay.remove(); resolve(true); }, 450);
          return;
        }
        const messages = {
          conflict: 'Der Termin wurde seit der Vorschau geändert. Bitte aktualisiere den Kalender und prüfe die Änderung erneut.',
          unknown: 'Der Anbieter meldet ein ungewisses Ergebnis. Prüfe den Kalender, bevor du eine neue Änderung vorbereitest.',
          failed: 'Der Anbieter hat die Änderung abgelehnt. Es wurde kein Erfolg bestätigt.',
          pending: 'Die Änderung ist noch in Bearbeitung. Es wurde noch kein Erfolg bestätigt.',
          executing: 'Die Änderung wird noch verarbeitet. Es wurde noch kein Erfolg bestätigt.',
        };
        status.textContent = result.message || messages[result.status] || 'Die Änderung wurde nicht bestätigt.';
        confirm.disabled = true;
        overlay.querySelector('[data-write-cancel]').disabled = false;
        overlay.querySelector('[data-write-close]').disabled = false;
        busy = false;
      } catch (error) {
        status.textContent = error.message || 'Die Änderung konnte nicht bestätigt werden.';
        confirm.disabled = [403, 404, 409, 422].includes(error.status);
        overlay.querySelector('[data-write-cancel]').disabled = false;
        overlay.querySelector('[data-write-close]').disabled = false;
        busy = false;
      }
    });
    confirm.focus();
  });
}

export async function prepareCalendarWrite({ action, calendarId, uid, event, onAccepted } = {}) {
  const payload = { action };
  if (uid) payload.uid = uid;
  if (event) payload.event = event;
  const preview = await requestJson(`/api/myai/calendar/write/targets/${encodeURIComponent(calendarId)}/previews`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return showReviewDialog(preview, { onAccepted });
}

export function getCalendarWritePreview(previewId) {
  return requestJson(`/api/myai/calendar/write/previews/${encodeURIComponent(previewId)}`, {cache:'no-store'});
}

export async function showCalendarWritePreview(previewId, {isActive}) {
  const preview = await getCalendarWritePreview(previewId);
  if (!isActive() || preview.status !== 'pending') return preview;
  await showReviewDialog(preview);
  return getCalendarWritePreview(previewId);
}

export async function mountCalendarWriteSettings(container, calendars, { onChanged } = {}) {
  if (!container) return;
  const returnCode = new URLSearchParams(window.location.search).get('myai_calendar_write');
  const returnMessages = {
    connected: 'Die Kalenderfreigabe wurde eingerichtet. Der Status steht beim jeweiligen Ziel.',
    invalid_state: 'Die Anmelderückkehr konnte nicht zugeordnet werden. Bitte starte die Freigabe erneut.',
    provider_error: 'Der Kalenderanbieter hat die Freigabe abgebrochen.',
    wrong_account: 'Die angemeldete Kontoauswahl passt nicht zur Verbindung.',
    token_exchange_failed: 'Die Anbieterfreigabe konnte nicht abgeschlossen werden.',
    calendar_not_writable: 'Der ausgewählte Kalender erlaubt keine Schreibzugriffe.',
    calendar_check_failed: 'Die Schreibberechtigung des Kalenders konnte nicht geprüft werden.',
  };
  container.innerHTML = '<span role="status" style="font-size:12px;opacity:.7;">Schreibfreigaben werden geladen…</span>';
  try {
    const { targets = [] } = await requestJson('/api/myai/calendar/write/targets');
    const byId = new Map(targets.map(target => [target.calendar_id, target]));
    const eligible = calendars
      .filter(calendar => supportedProvider(calendar) && byId.has(calendar.href))
      .map(calendar => ({ calendar, target: byId.get(calendar.href) }));
    if (!eligible.length) {
      container.innerHTML = `<div style="font-size:12px;opacity:.7;">Für diese Kalender ist keine getrennte Schreibfreigabe verfügbar.</div>
        <p role="status" aria-live="polite" style="font-size:12px;min-height:1.2em;margin:8px 0 0;">${escapeHtml(returnMessages[returnCode] || '')}</p>`;
      return;
    }
    container.innerHTML = `<strong style="font-size:12px;display:block;margin-bottom:6px;">Schreibzugriff für verbundene Kalender</strong>
      <div style="font-size:12px;opacity:.7;margin-bottom:8px;">Die Freigabe gilt nur für das angezeigte Ziel. Änderungen werden einzeln geprüft.</div>
      <div style="display:flex;flex-direction:column;gap:8px;">${eligible.map(({ calendar, target }) => `
        <div data-write-target="${escapeHtml(target.calendar_id)}" style="display:flex;align-items:center;gap:8px;justify-content:space-between;padding:7px 8px;border:1px solid var(--border);border-radius:var(--radius-m);">
          <span style="min-width:0;overflow-wrap:anywhere;"><strong>${escapeHtml(target.name || calendar.name)}</strong><small style="display:block;opacity:.65;">${escapeHtml(target.provider)} · ${target.authorized ? 'Schreiben freigegeben' : 'Nur Lesen'}</small></span>
          <button type="button" class="memory-toolbar-btn" data-write-target-action aria-label="${target.authorized ? 'Freigabe trennen' : 'Schreiben erlauben'} für ${escapeHtml(target.name || calendar.name)}">${target.authorized ? 'Freigabe trennen' : 'Schreiben erlauben'}</button>
        </div>`).join('')}</div>
      <p data-write-settings-status role="status" aria-live="polite" style="font-size:12px;min-height:1.2em;margin:8px 0 0;">${escapeHtml(returnMessages[returnCode] || '')}</p>`;
    const status = container.querySelector('[data-write-settings-status]');
    container.querySelectorAll('[data-write-target]').forEach(row => {
      const id = row.dataset.writeTarget;
      const target = byId.get(id);
      const button = row.querySelector('[data-write-target-action]');
      button.addEventListener('click', async () => {
        button.disabled = true;
        try {
          if (target.authorized) {
            await requestJson(`/api/myai/calendar/write/targets/${encodeURIComponent(id)}`, { method: 'DELETE' });
            status.textContent = `Schreibfreigabe für ${target.name} getrennt.`;
            await mountCalendarWriteSettings(container, calendars, { onChanged });
            onChanged?.();
          } else {
            window.location.assign(`${API_BASE}/api/myai/calendar/write/targets/${encodeURIComponent(id)}/authorize`);
          }
        } catch (error) {
          button.disabled = false;
          status.textContent = error.message || 'Die Freigabe konnte nicht geändert werden.';
        }
      });
    });
  } catch (error) {
    container.innerHTML = `<span role="alert" style="font-size:12px;">${escapeHtml(returnMessages[returnCode] || '')} ${escapeHtml(`Schreibfreigaben konnten nicht geladen werden: ${error.message || 'Verbindungsfehler'}`)}</span>`;
  }
}

export function isManagedExternalCalendar(calendar) {
  return supportedProvider(calendar);
}

export function isConnectedExternalCalendar(calendar) {
  return connectedExternalCalendar(calendar);
}

export default { prepareCalendarWrite, showCalendarWritePreview, mountCalendarWriteSettings, isManagedExternalCalendar, isConnectedExternalCalendar };
