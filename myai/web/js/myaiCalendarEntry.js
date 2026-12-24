// „In den Kalender“ für Add-ons (host.calendarEntry): ein Termin im Termindialog von MyAI, mit Titel, Tag, Zeit und Notiz schon eingetragen und
// einem Vorhaben zugeordnet. Die Person sieht ihn, ändert ihn und speichert oder bricht ab; nichts wird still eingetragen. Ein Termin in einem
// verbundenen Kalender läuft über MyAIs eigene Vorschau und bekommt keine Zuordnung (dort entsteht keine Kennung, die MyAI kennt).
// Texte des Add-ons sind Daten: sie landen nur als Wert in Feldern, nie als HTML.

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CLOCK = /^([01]\d|2[0-3]):[0-5]\d$/;
const MAX_TITLE = 120;
const MAX_NOTE = 1000;

// Ein Tag, den es gibt (der 31. Februar nicht).
const realDay = day => {
  if (!DAY.test(day)) return false;
  const [year, month, date] = day.split('-').map(Number);
  const check = new Date(Date.UTC(year, month - 1, date));
  return check.getUTCFullYear() === year && check.getUTCMonth() === month - 1 && check.getUTCDate() === date;
};

// Der Termin, wie ihn der Dialog braucht, oder ein Fehler mit einem ganzen deutschen Satz.
// ``start``: „JJJJ-MM-TT“ (ganztägig) oder „JJJJ-MM-TT HH:MM“ (auch mit „T“); ``ende``: „HH:MM“ am selben Tag, optional; ``bis``: der letzte Tag
// eines ganztägigen Termins über mehrere Tage („JJJJ-MM-TT“, nicht vor dem Beginn).
export function preset({titel, start, ende = '', bis = '', notiz = ''} = {}) {
  const title = String(titel ?? '').replace(/\s+/g, ' ').trim().slice(0, MAX_TITLE);
  if (!title) throw new Error('Der Termin braucht einen Titel.');
  const [day, clock = ''] = String(start ?? '').trim().split(/[ T]/);
  if (!realDay(day)) throw new Error('Der Tag des Termins fehlt oder ist kein Datum.');
  const description = String(notiz ?? '').slice(0, MAX_NOTE);
  if (!clock) {
    const last = String(bis ?? '').trim();
    if (last && !realDay(last)) throw new Error('Der letzte Tag des Termins ist kein Datum.');
    if (last && last < day) throw new Error('Der Termin endet vor seinem Beginn.');
    return {title, day, allDay: true, ...(last > day ? {lastDay: last} : {}), description};
  }
  if (!CLOCK.test(clock)) throw new Error('Die Uhrzeit des Termins ist keine Uhrzeit.');
  const to = String(ende ?? '').trim();
  if (to && !CLOCK.test(to)) throw new Error('Das Ende des Termins ist keine Uhrzeit.');
  return {title, day, allDay: false, start: clock, ...(to ? {end: to} : {}), description};
}

// Öffnet den Termindialog. Gibt true zurück, wenn er aufging. Nach dem Speichern im eigenen Kalender gehört der Termin dem Vorhaben
// („Rückgängig“ nimmt ihn wieder heraus; im Kalender bleibt er).
export async function calendarEntry(projectId, daten, {calendar, project, ui} = {}) {
  const fix = preset(daten);
  calendar ||= await import('./calendar.js?v=20261224v56');
  project ||= await import('./myaiEventProject.js?v=20261223v51');
  ui ||= await import('./ui.js?v=20261223v51');
  const area = {id: projectId};
  const onCreated = async uid => {
    try {
      await project.file(area, uid, true);
      ui.showUndoToast('Der Termin gehört jetzt zu diesem Vorhaben. Im Kalender bleibt er.', async () => {
        try { await project.file(area, uid, false); } catch (error) { ui.showError(error.message); }
      });
    } catch (error) { ui.showError(error.message); }
  };
  return calendar.openNewEvent({...fix, onCreated});
}
