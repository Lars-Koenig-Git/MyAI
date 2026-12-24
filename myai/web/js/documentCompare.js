// Vergleich zweier Dokumente, nur zum Lesen: die Unterschiede werden gezeigt, nichts wird geschrieben oder übernommen.
// Die Zeilen-Gegenüberstellung ist eine reine Funktion; geladen wird nur mit GET.

/** Line-level LCS diff: entries {type: 'equal' | 'insert' | 'delete', line}, in Reihenfolge. */
export function computeLineDiff(oldText, newText) {
  const oldLines = oldText.split('\n');
  const newLines = newText.split('\n');
  const m = oldLines.length, n = newLines.length;

  // Build LCS table
  const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
  for (let i = 1; i <= m; i++) {
    for (let j = 1; j <= n; j++) {
      dp[i][j] = oldLines[i - 1] === newLines[j - 1]
        ? dp[i - 1][j - 1] + 1
        : Math.max(dp[i - 1][j], dp[i][j - 1]);
    }
  }

  // Backtrack to produce diff entries
  const entries = [];
  let i = m, j = n;
  while (i > 0 || j > 0) {
    if (i > 0 && j > 0 && oldLines[i - 1] === newLines[j - 1]) {
      entries.push({ type: 'equal', line: oldLines[i - 1] });
      i--; j--;
    } else if (j > 0 && (i === 0 || dp[i][j - 1] >= dp[i - 1][j])) {
      entries.push({ type: 'insert', line: newLines[j - 1] });
      j--;
    } else {
      entries.push({ type: 'delete', line: oldLines[i - 1] });
      i--;
    }
  }
  entries.reverse();
  return entries;
}

/** Zusammenhängende Änderungen als Blöcke: alt = nur im älteren Text, neu = nur im neueren Text. */
export function vergleichsBloecke(entries) {
  const bloecke = [];
  let block = null;
  for (const entry of entries) {
    if (entry.type === 'equal') {
      block = null;
      continue;
    }
    if (!block) {
      block = { alt: [], neu: [] };
      bloecke.push(block);
    }
    (entry.type === 'delete' ? block.alt : block.neu).push(entry.line);
  }
  return bloecke;
}

/** Ein Dokument für den Vergleich lesen (nur GET). Ergebnis: {title, text}. */
export async function ladeDokumentText(apiBase, id, fetchFn = fetch) {
  const res = await fetchFn(`${apiBase}/api/document/${encodeURIComponent(id)}`, { credentials: 'same-origin', cache: 'no-store' });
  if (!res.ok) throw new Error('Das Dokument ließ sich nicht laden');
  const data = await res.json();
  return { title: data.title || 'Ohne Titel', text: data.current_content || '' };
}
