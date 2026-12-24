// Termin und Projekt (O1 3b): „Dem Projekt zuordnen …“ und „Aus dem Projekt nehmen“ im ⋯ eines Termins, im Kalender
// und in der Terminkarte im Chat. Der Termin bleibt im Kalender; das Projekt kennt ihn dann (Ansicht „Projekt“ →
// Wissen → Termine, und jeder Chat im Projekt). Bei einer Serie gilt es für die ganze Serie.
// Projektnamen sind Daten der Person: sie werden nur als Text eingesetzt.

const ui = () => import('./ui.js?v=20261223v51');
export const CHANGED = 'myai:event-project-changed';
// Die Überschrift über der Liste der Projekte, an jeder Stelle gleich (Kalender, Terminkarte im Chat, Projektansicht).
export const PROJECT_QUESTION = 'Welchem Projekt zuordnen?';

async function call(url, {method = 'GET', body = null} = {}) {
  const response = await fetch(url, {
    method, cache: 'no-store', credentials: 'same-origin',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  }
  return data;
}

// Ein einzelner Tag einer Serie heißt „uid::Datum“; zugeordnet wird die Serie.
export const seriesUid = uid => String(uid || '').split('::')[0];

export async function projectOf(uid) {
  const data = await call(`/api/projects/event-project?uid=${encodeURIComponent(seriesUid(uid))}`);
  return data.project || null;
}

async function projectList() {
  const rows = await call('/api/projects');
  return (Array.isArray(rows) ? rows : []).filter(row => row && String(row.name || '').trim());
}

// Ein Projekt, das bisher nur als Ordner von Chats bestand, bekommt seinen Eintrag (wie beim Öffnen des Projekts).
async function withId(project) {
  if (project.id) return project;
  const made = await call('/api/projects', {method: 'POST', body: {name: project.name}});
  window.dispatchEvent(new CustomEvent('myai:projects-updated', {detail: {...made}}));
  return made;
}

export async function file(project, uid, filed) {
  await call(`/api/projects/${encodeURIComponent(project.id)}/events`, {method: 'POST', body: {uid: seriesUid(uid), filed}});
  window.dispatchEvent(new CustomEvent(CHANGED, {detail: {uid: seriesUid(uid), project: filed ? {id: project.id, name: project.name} : null}}));
}

async function assign(chosen, uid) {
  const {showError, showUndoToast} = await ui();
  try {
    const project = await withId(chosen);
    await file(project, uid, true);
    showUndoToast(`Der Termin gehört jetzt zum Projekt „${project.name}“. Im Kalender bleibt er.`, async () => {
      try { await file(project, uid, false); } catch (error) { showError(error.message); }
    });
  } catch (error) { showError(error.message); }
}

async function takeOut(project, uid) {
  const {showError, showUndoToast} = await ui();
  try {
    await file(project, uid, false);
    showUndoToast(`Der Termin ist nicht mehr ${project.area ? 'im Vorhaben' : 'im Projekt'} „${project.name}“. Im Kalender bleibt er.`, async () => {
      try { await file(project, uid, true); } catch (error) { showError(error.message); }
    });
  } catch (error) { showError(error.message); }
}

// Die Einträge für das ⋯ eines Termins: [{label, run}]. pick(rows) zeigt im Menü der aufrufenden Stelle die zweite Stufe,
// die Liste der Projekte. Ohne Verbindung steht nur „Dem Projekt zuordnen …“ da.
export async function projectChoices(uid, {pick}) {
  if (!seriesUid(uid)) return [];
  let current = null;
  try { current = await projectOf(uid); } catch (_) { current = null; }
  if (current) return [{label: current.area ? 'Aus dem Vorhaben nehmen' : 'Aus dem Projekt nehmen', hint: current.name, run: () => takeOut(current, uid)}];
  return [{label: 'Dem Projekt zuordnen …', run: async () => {
    let list = [];
    try { list = await projectList(); } catch (error) { (await ui()).showError(error.message); return; }
    if (!list.length) {
      (await ui()).showToast('Es gibt noch kein Projekt. Lege unter „Projekte“ eines an, dann kannst du den Termin zuordnen.');
      return;
    }
    pick(list.map(project => ({label: project.name, run: () => assign(project, uid)})));
  }}];
}
