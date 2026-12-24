// „Kopie anlegen …“ im ⋯-Menü eines Projekts und eines Vorhabens (Schritt 3, A2): fragt den Namen, legt die Kopie an und
// sagt in einem Satz, was mitkam. Was kopiert wird und was nicht, entscheidet der Server (myai/project_copy.py);
// hier steht nur die Frage, die Meldung und „Öffnen“ und „Rückgängig“.

const UI = './ui.js?v=20261223v51';
const HOME = './myaiChatHome.js?v=20261224v56';
const SHOWN = 12000;  // so lange stehen „Öffnen“ und „Rückgängig“ da (ms)

async function call(path, options = {}) {
  const response = await fetch(path, {
    credentials: 'same-origin', cache: 'no-store', ...options,
    ...(options.body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(options.body)} : {}),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Das hat gerade nicht geklappt.');
  return result;
}

/** „Kopie angelegt: 3 Dateien, 2 Ansichten, 1 Bericht. Chats wurden nicht kopiert.“ (ein Vorhaben hat Berichte,
 * ein Projekt Dokumente; was es nicht gibt, steht nicht da). */
export function copyText(counts, area) {
  const rows = [
    [counts?.files, 'Datei', 'Dateien'],
    [counts?.views, 'Ansicht', 'Ansichten'],
    [counts?.documents, ...(area ? ['Bericht', 'Berichte'] : ['Dokument', 'Dokumente'])],
  ];
  const parts = rows.filter(([number]) => number > 0).map(([number, one, many]) => `${number} ${number === 1 ? one : many}`);
  return `Kopie angelegt${parts.length ? `: ${parts.join(', ')}` : ''}. Chats wurden nicht kopiert.`;
}

async function open(project) {
  const home = await import(HOME);
  const found = await home.findProject({id: project.id});
  if (found) await home.showProject(found);
}

/** Fragt den Namen (vorbelegt: der nächste Monat oder „… (Kopie)“), legt die Kopie an und meldet es. ``changed`` zeichnet
 * die Listen neu (nach dem Anlegen und nach „Rückgängig“). Gibt die Kopie zurück, bei „Abbrechen“ oder Fehler null. */
export async function copyProject(project, {changed = () => {}} = {}) {
  const ui = await import(UI);
  const path = `/api/projects/${encodeURIComponent(project.id)}/copy`;
  let proposed;
  try {
    proposed = (await call(path)).name;
  } catch (error) {
    ui.showError(error.message);
    return null;
  }
  const answer = await ui.styledPrompt('Wie soll die Kopie heißen?', {
    title: 'Kopie anlegen', defaultValue: proposed, confirmText: 'Kopie anlegen', maxLength: 120,
  });
  const name = String(answer || '').trim().replace(/\s+/gu, ' ');
  if (!name) return null;
  let made;
  try {
    made = await call(path, {method: 'POST', body: {name}});
  } catch (error) {
    ui.showError(error.message);
    return null;
  }
  changed();
  const undo = async () => {
    try {
      await call(`/api/projects/${encodeURIComponent(made.project.id)}/copy/undo`, {method: 'POST', body: {undo: made.undo}});
    } catch (error) {
      ui.showError(error.message);
      return;
    }
    if (window.myaiProjectPlace?.project?.()?.id === made.project.id) window.myaiProjectPlace.leave();
    changed();
    ui.showToast('Kopie wieder entfernt.');
  };
  ui.showUndoToast(copyText(made.counts, made.project.area), undo, {
    duration: SHOWN, also: {label: 'Öffnen', onAction: () => void open(made.project)},
  });
  return made;
}
