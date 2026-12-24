// Kurze Angaben in Listen und Treffern, ohne DOM: gleich in allen Bereichen.

// Fälligkeit eines To-dos: ein Tag ohne Uhrzeit zeigt nur das Datum. Unlesbares bleibt leer.
export function dueText(value) {
  if (!value) return '';
  const raw = String(value);
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(raw);
  const date = new Date(dateOnly ? raw + 'T00:00:00' : raw);
  if (Number.isNaN(date.valueOf())) return '';
  return new Intl.DateTimeFormat('de-DE', dateOnly ? {dateStyle: 'medium'} : {dateStyle: 'medium', timeStyle: 'short'}).format(date);
}

// „gestern“, „vor 3 Tagen“ …; gespeicherte Zeiten ohne Zone sind UTC.
export function relativeTime(iso, now = Date.now()) {
  if (!iso) return '';
  const then = new Date(/^\d{4}-\d\d-\d\dT[\d:.]+$/.test(iso) ? iso + 'Z' : iso);
  const minutes = Math.floor((now - then.getTime()) / 60000);
  if (minutes < 1) return 'gerade eben';
  if (minutes < 60) return `vor ${minutes} Min.`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `vor ${hours} Std.`;
  const days = Math.floor(hours / 24);
  if (days === 1) return 'gestern';
  if (days < 14) return `vor ${days} Tagen`;
  const weeks = Math.floor(days / 7);
  if (weeks < 8) return `vor ${weeks} Wochen`;
  return then.toLocaleDateString('de-DE');
}

// Textausschnitt ohne Markdown-Zeichen für Überschrift, Fett, Listen und Links; er kann mitten darin beginnen oder enden.
export function excerpt(text) {
  return String(text || '')
    .replace(/!?\[([^\]\n]*)\](\([^)\n]*\)?)/g, '$1')
    .replace(/(^|\.\.\.)[ \t]*(?:(?:[-*+>]|\d{1,3}\.)[ \t]+)+(?:\[[ xX]\][ \t]+)?/gm, '$1')
    .replace(/(^|\s|\.\.\.)#{1,6}\s+/g, '$1')
    .replace(/\*\*|__|~~|`/g, '')
    .replace(/(^|[^\p{L}\p{N}*])\*(?=\S)([^*\n]*?\S)\*(?![\p{L}\p{N}*])/gu, '$1$2')
    .replace(/\s+/g, ' ')
    .trim();
}
