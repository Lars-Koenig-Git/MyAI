// The words for appointments that became the person's own (calendar file, „Ganz in MyAI übernehmen“).

const named = titles => titles.slice(0, 5).map(title => `„${title}“`).join(', ') + (titles.length > 5 ? ' und andere' : '');

export function takeoverSummary(calendars) {
  const total = calendars.reduce((sum, item) => sum + Number(item.imported || 0), 0);
  const known = calendars.reduce((sum, item) => sum + Number(item.skipped || 0), 0);
  const names = calendars.map(item => `„${item.calendar}“`).join(', ');
  if (!total && known) return `Nichts Neues: Die Termine sind schon in ${names}.`;
  if (!total && calendars.some(item => Number(item.left_out_count))) return 'Es wurde kein Termin übernommen.';
  if (!total) return 'In diesem Kalender ist kein Termin.';
  const more = known ? ` ${known} ${known === 1 ? 'war' : 'waren'} schon da.` : '';
  return `${total} ${total === 1 ? 'Termin' : 'Termine'} in ${names} übernommen, eine Serie zählt einmal.${more}`;
}

// What the person has to know because it is not all there.
export function takeoverNotes(item) {
  const notes = [];
  const left = Number(item.left_out_count || 0);
  if (left) notes.push(`${left === 1 ? 'Ein Termin fehlt' : `${left} Termine fehlen`}, weil MyAI ${left === 1 ? 'ihn' : 'sie'} nicht lesen konnte: ${named(item.left_out || [])}.`);
  const changed = Number(item.changed_count || 0);
  if (changed) notes.push(`${changed === 1 ? 'Ein Termin, der schon da war, sieht' : `${changed} Termine, die schon da waren, sehen`} beim Anbieter anders aus. In MyAI bleibt ${changed === 1 ? 'er, wie er' : 'alles, wie es'} ist: ${named(item.changed || [])}.`);
  const gone = Number(item.gone_count || 0);
  if (gone) notes.push(`${gone === 1 ? 'Ein übernommener Termin steht' : `${gone} übernommene Termine stehen`} nicht mehr beim Anbieter, in MyAI aber noch: ${named(item.gone || [])}.`);
  if (item.shortened?.length) notes.push(`Diese Serien reichen nur ein paar Jahre voraus: ${named(item.shortened)}.`);
  const silent = Number(item.silent || 0);
  if (silent) notes.push(`Bei ${silent === 1 ? 'einem Termin' : `${silent} Terminen`} kam die Erinnerung nicht mit, weil sie erst nach dem Beginn klingelt.`);
  const unfiled = Number(item.unfiled || 0);
  if (unfiled) notes.push(`Bei ${unfiled === 1 ? 'einem Termin' : `${unfiled} Terminen`} ging die Zuordnung zum Projekt nicht mit.`);
  if (item.only_busy) notes.push('Titel fehlen: In diesem Kalender steht überall nur „Beschäftigt“.');
  return notes;
}
