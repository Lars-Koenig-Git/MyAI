// „Nachfragen“ (CA2a): Text in einer Antwort markieren → Knopf „Nachfragen“ → die Stelle steht als Zitat über
// dem Eingabefeld (mit „×“) und geht mit der nächsten Frage. Gespeichert steht sie als Markdown-Zitat vor der
// Frage; myai/chat_quote.py hat dieselben Regeln und gibt sie dem Modell getrennt als Bezugstext.
// Dazu der Titel einer Antwort, die als Dokument gespeichert wird („Als Dokument speichern“).

export const MAX_QUOTE_CHARS = 4000;

/** The stored text of a question with its quote. */
export function composeQuote(quote, question) {
  if (!quote) return question;
  return quote.split('\n').map(line => (line ? '> ' + line : '>')).join('\n') + '\n\n' + question;
}

/** {quote, question} of a stored question; quote is null for one without a quote. */
export function splitQuote(content) {
  const none = {quote: null, question: content};
  if (typeof content !== 'string' || !content.startsWith('>')) return none;
  const lines = content.split('\n');
  const quoted = [];
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    if (line.startsWith('>')) {
      quoted.push(line.startsWith('> ') ? line.slice(2) : line.slice(1));
      continue;
    }
    const question = lines.slice(index + 1).join('\n');
    const quote = quoted.join('\n').trim();
    if (line === '' && quote && question.trim()) return {quote, question};
    break;
  }
  return none;
}

/** A marked passage as it goes along: tidied line ends, no empty edges, at most MAX_QUOTE_CHARS characters
 * (counted as the server counts them: an emoji is one, never cut in half). */
export function quoteText(text) {
  const tidy = String(text || '').replace(/\r\n?/g, '\n').replace(/ /g, ' ').replace(/\n{3,}/g, '\n\n').trim();
  const characters = Array.from(tidy);
  return characters.length > MAX_QUOTE_CHARS ? characters.slice(0, MAX_QUOTE_CHARS - 1).join('').trimEnd() + '…' : tidy;
}

// The saved answer a marked passage lies in: both ends in the text of the same answer.
function answerBody(node) {
  const element = node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
  const body = element?.closest?.('#chat-history .msg-ai > .body');
  return body?.parentElement.dataset.myaiMessageId ? body : null;
}

/**
 * The button at a marked passage and the quote above the input.
 * ``canQuote()`` says whether the open chat takes a question about a passage (not a saved Auftrag);
 * ``onPick()`` runs when a passage becomes the quote.
 */
export function initQuoteAsk({bar, input, canQuote = () => true, onPick = () => {}}) {
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'myai-quote-ask';
  button.className = 'myai-quote-ask';
  button.textContent = 'Nachfragen';
  button.title = 'Eine Frage zu dieser Stelle stellen';
  button.hidden = true;
  document.body.append(button);

  const chip = document.createElement('div');
  chip.id = 'myai-quote';
  chip.className = 'myai-quote';
  chip.hidden = true;
  const shown = document.createElement('blockquote');
  shown.className = 'myai-quote-text';
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'myai-quote-remove';
  remove.textContent = '×';
  remove.title = 'Zitat entfernen';
  remove.setAttribute('aria-label', 'Zitat entfernen');
  chip.append(shown, remove);
  bar?.prepend(chip);

  let quote = null;
  let marked = '';
  let timer = 0;
  // Marked by a finger (long press): the system's own menu needs room next to the passage.
  let touched = false;
  document.addEventListener('pointerdown', event => { touched = event.pointerType === 'touch'; }, {capture: true, passive: true});

  function show(text) {
    quote = text || null;
    shown.textContent = quote || '';
    chip.hidden = !quote;
  }

  function passage() {
    const selection = document.getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    const body = answerBody(range.startContainer);
    if (!body || body !== answerBody(range.endContainer)) return null;
    const text = quoteText(selection.toString());
    return text ? {text, range} : null;
  }

  // Below the end of the passage, where the phone's own selection menu (above it) is not in the way;
  // above it only when there is no room before the input.
  function place(range) {
    const rects = [...range.getClientRects()].filter(rect => rect.width || rect.height);
    const last = rects.at(-1) || range.getBoundingClientRect();
    const first = rects[0] || last;
    const gap = touched || matchMedia('(pointer: coarse)').matches ? 30 : 8;
    const box = button.getBoundingClientRect();
    const floor = (bar?.getBoundingClientRect().top ?? innerHeight) - 8;
    let top = last.bottom + gap;
    if (top + box.height > floor) top = first.top - box.height - gap;
    const history = document.querySelector('#chat-history')?.getBoundingClientRect();
    if (top < Math.max(8, history?.top ?? 0) || top + box.height > floor) { button.hidden = true; return; }
    button.style.top = `${Math.round(top)}px`;
    button.style.left = `${Math.round(Math.min(Math.max(8, last.right - box.width / 2), innerWidth - box.width - 8))}px`;
  }

  function update() {
    timer = 0;
    const found = canQuote() ? passage() : null;
    if (!found) { button.hidden = true; return; }
    marked = found.text;
    button.hidden = false;
    place(found.range);
  }
  const later = () => { if (!timer) timer = setTimeout(update, 120); };
  document.addEventListener('selectionchange', later);
  document.querySelector('#chat-history')?.addEventListener('scroll', later, {passive: true});
  window.addEventListener('resize', later);

  // Keep the passage marked while the button is pressed; the click takes it.
  button.addEventListener('pointerdown', event => event.preventDefault());
  button.addEventListener('click', () => {
    const text = passage()?.text || marked;
    button.hidden = true;
    if (!text) return;
    show(text);
    document.getSelection()?.removeAllRanges();
    onPick();
    input?.focus();
  });
  remove.addEventListener('click', () => { show(null); input?.focus(); });

  return {
    /** The quote that goes with the next question, or null. */
    current: () => quote,
    /** Leaves the input with the question; ``restore`` puts it back if nothing was sent. */
    take() { const text = quote; show(null); return text; },
    restore(text) { if (text && !quote) show(text); },
    clear() { show(null); },
    /** The quote of the chat that is on screen now. */
    show,
  };
}

/** The quote of an own message, above its text, as it was asked. */
export function showMessageQuote(message, quote) {
  if (!message || !quote) return;
  message.dataset.quote = quote;
  const box = document.createElement('blockquote');
  box.className = 'myai-message-quote';
  box.textContent = quote;
  message.querySelector(':scope > .body')?.before(box);
}

/** The title of an answer saved as a document („Als Dokument speichern“, research report). */
export function answerTitle(text, question, fallback) {
  // Markdown marks go, the words stay as written („my_file_name.py“, „a > b“).
  const plain = line => line.replace(/^\s*(?:#+|>+)\s*/, '').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*`~[\]]/g, '').replace(/\s+/g, ' ').trim();
  // A heading outside code: „# …“ in a ``` block is a comment of the code, not a heading.
  let inCode = false;
  const prose = text.split('\n').filter(line => {
    if (/^\s*(```|~~~)/.test(line)) { inCode = !inCode; return false; }
    return !inCode;
  });
  // The answer's own title when it begins with one; else the question it answers; else its first line.
  const first = prose.find(line => line.trim()) || '';
  const title = plain(/^#{1,6}\s+\S/.test(first) ? first : question || first);
  const characters = Array.from(title);
  return (characters.length <= 80 ? title : characters.slice(0, 80).join('').replace(/\s+\S*$/, '') + ' …') || fallback;
}
