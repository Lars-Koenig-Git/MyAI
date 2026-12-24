// The empty state of an area, the same everywhere: a sign, a heading, one sentence and one button.
// Returns HTML; every text is escaped. `attrs` goes on the button (how the area finds its click).

const escape = text => String(text).replace(/[&<>"']/g,
  mark => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[mark]);

export function emptyHtml({ icon, title, text = '', action = '', attrs = '' }) {
  return `<div class="myai-empty"><span class="myai-empty-icon" aria-hidden="true">${escape(icon)}</span>`
    + `<h3>${escape(title)}</h3>${text ? `<p>${escape(text)}</p>` : ''}`
    + `${action ? `<button type="button" class="myai-provider-primary" ${attrs}>${escape(action)}</button>` : ''}</div>`;
}
