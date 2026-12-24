// Text rules of the mail window (U5 Nr. 36): the quoted mail under a reply or forward, the
// subject of an answer, and what goes out when the person clicks „Senden“. No page access here.
import { blocksToMarkdown, escapeHtml, parseMarkdown, textToBlocks } from './myaiRichText.js?v=20261205v1';

export const MAX_BODY = 100000;
// The quoted mail sits below these lines; the server puts the signature above them.
export const FORWARD_MARKER = '---------- Weitergeleitete Nachricht ----------';
export const REPLY_MARKER = '---------- Ursprüngliche Nachricht ----------';

// The quoted original under a reply or forward, like Gmail and Outlook show it. It starts with
// an empty line so it can follow the person's own text directly.
export function quoteMail(message, marker) {
  const head = [marker, `Von: ${message?.from || ''}`, message?.date ? `Datum: ${message.date}` : '',
    `Betreff: ${message?.subject || ''}`].filter(Boolean);
  return `\n\n${head.join('\n')}\n\n${String(message?.body || '')}`;
}

// The person's own text is Markdown in the editor (the same as in documents). What leaves is HTML
// from this serializer: only paragraphs, headings, lists, quotes, tables, code, line breaks, bold,
// italic, struck text and links to web pages or mail addresses, no attributes besides the link and
// the first number of a list, no pictures, no styles. The server accepts exactly this form and
// nothing else (myai/mail_html.py): elements closed in order, at most MAX_DEPTH deep, no link
// inside a link, text escaped by escapeHtml, no control characters. It makes the text part from it.
const MAIL_LINK = /^(?:https?:\/\/|mailto:)[^\x00-\x20\x7f\\<>"]*$/i;
// With „u“ the second range matches only half a character pair (a cut emoji), never a whole one.
const CONTROL = /[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]/gu;
export const MAX_HTML = 300000;
const MAX_DEPTH = 50;
// Lists, quotes and tables deeper than this become plain paragraphs, so the mail stays within MAX_DEPTH.
const MAX_NESTING = 40;
// A ticked or open item of a to-do list keeps its box as a sign, in both parts of the mail.
const TASK = {true:'☑ ', false:'☐ '};

export function mailHref(url) {
  return typeof url === 'string' && url.length <= 2000 && MAIL_LINK.test(url) ? url : '';
}

// depth: elements already open around these nodes; inLink: inside a link, where no second link may start.
function mailInline(nodes, depth, inLink = false) {
  const wrap = (tag, inner) => depth < MAX_DEPTH ? `<${tag}>${inner}</${tag}>` : inner;
  return (nodes || []).map(node => {
    switch (node.t) {
      case 'text': return escapeHtml(node.v);
      case 'br': return '<br>';
      case 'strong': return wrap('strong', mailInline(node.c, depth + 1, inLink));
      case 'em': return wrap('em', mailInline(node.c, depth + 1, inLink));
      case 'strike': return wrap('s', mailInline(node.c, depth + 1, inLink));
      case 'code': return wrap('code', escapeHtml(node.v));
      case 'link': {
        const href = inLink || depth >= MAX_DEPTH ? '' : mailHref(node.href);
        return href ? `<a href="${escapeHtml(href)}">${mailInline(node.c, depth + 1, true)}</a>` : mailInline(node.c, depth, inLink);
      }
      // Pictures do not go into a mail's text; files go as attachments.
      case 'img': return escapeHtml(node.alt || '');
      case 'rm': case 'add': return mailInline(node.c, depth, inLink);
      default: return '';
    }
  }).join('');
}

const lines = value => String(value).split('\n').map(escapeHtml).join('<br>');

function mailBlock(block, depth) {
  if (depth >= MAX_NESTING && ['quote', 'table', 'list'].includes(block.type)) return `<p>${lines(blocksToMarkdown([block]))}</p>`;
  switch (block.type) {
    case 'p': return `<p>${mailInline(block.inl, depth + 1)}</p>`;
    case 'h': {
      const level = Math.min(6, Math.max(1, Math.trunc(Number(block.level)) || 1));
      return `<h${level}>${mailInline(block.inl, depth + 1)}</h${level}>`;
    }
    case 'hr': return '<hr>';
    case 'code': return `<pre>${escapeHtml(block.text)}</pre>`;
    case 'raw': return `<p>${lines(block.text)}</p>`;
    case 'quote': return `<blockquote>${block.children.map(child => mailBlock(child, depth + 1)).join('')}</blockquote>`;
    case 'table': return `<table>${[block.head, ...block.rows].map((row, k) => `<tr>${row.map(cell =>
      k ? `<td>${mailInline(cell, depth + 3)}</td>` : `<th>${mailInline(cell, depth + 3)}</th>`).join('')}</tr>`).join('')}</table>`;
    case 'list': {
      const tag = block.ordered ? 'ol' : 'ul';
      const number = Math.min(999999999, Math.max(0, Math.trunc(Number(block.startNum)) || 1));
      const start = block.ordered && number !== 1 ? ` start="${number}"` : '';
      const items = block.items.map(item => {
        const [first, ...rest] = item.children;
        const mark = item.task == null ? '' : escapeHtml(TASK[!!item.task]);
        const head = first?.type === 'p' ? (block.loose ? `<p>${mark}${mailInline(first.inl, depth + 3)}</p>` : mark + mailInline(first.inl, depth + 2))
          : mark + (first ? mailBlock(first, depth + 2) : '');
        return `<li>${head}${rest.map(child => mailBlock(child, depth + 2)).join('')}</li>`;
      }).join('');
      return `<${tag}${start}>${items}</${tag}>`;
    }
    default: return '';
  }
}

// The own text (Markdown) as the HTML that leaves.
export function mailHtml(markdown) {
  const text = String(markdown || '').replace(/\r\n?/g, '\n').replace(CONTROL, '');
  return parseMarkdown(text).blocks.map(block => mailBlock(block, 0)).join('');
}

// Text from before the editor (older drafts, dictation): Markdown that shows exactly this text.
export function plainToMarkdown(text) {
  return blocksToMarkdown(textToBlocks(String(text || '')));
}

// The signature (its HTML from the server) under the own text, with the usual line „-- “.
export function signatureHtml(signature) {
  return signature ? `<p>-- </p>${signature}` : '';
}

// The quoted mail (plain text, see quoteMail): its head lines, then the original text quoted.
export function quoteHtml(quote) {
  // Made uniform as the server does (mail_html.quote): line ends, no control characters.
  const parts = String(quote || '').replace(/\r\n?/g, '\n').replace(CONTROL, '').replace(/^\n+/, '').split(/\n{2,}/).filter(Boolean);
  if (!parts.length) return '';
  const [head, ...rest] = parts;
  const body = rest.map(part => `<p>${lines(part)}</p>`).join('');
  return `<p>${lines(head)}</p>` + (body ? `<blockquote>${body}</blockquote>` : '');
}

// The whole HTML part as the server builds it: own text, signature, quoted mail. The window compares
// it with the mail the server fixed.
export function shownMailHtml(markdown, signature = '', quote = '') {
  return mailHtml(markdown) + signatureHtml(signature) + quoteHtml(quote);
}

// „Senden“ without the question (only for a mail the person wrote alone, after „Nicht wieder
// fragen“): the mail the server fixed must be exactly the one the window shows. Any difference
// brings the question back. item: the server's snapshot; shown: {account, reply: {message_id, all}
// or null, to, cc, bcc, subject, html, files: [[name, size], …]} as the window shows them; for an
// answer to/cc/subject are the recipients loaded from the server (null while they are not there).
// The text part is the server's own reading of that HTML.
export function sameMailAsShown(item, shown) {
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  if (!item || !shown || item.account_id !== shown.account) return false;
  if (typeof item.html !== 'string' || typeof item.body !== 'string' || item.html !== shown.html) return false;
  if (!['to', 'cc', 'bcc'].every(name => Array.isArray(shown[name]) && same(item[name], shown[name]))) return false;
  if (item.subject !== shown.subject) return false;
  if (!same((item.attachments || []).map(file => [file.name, file.size]), shown.files || [])) return false;
  if (!item.reply !== !shown.reply) return false;
  return !item.reply || (item.reply.message_id === shown.reply.message_id && !!item.reply.all === !!shown.reply.all);
}

// Whose mail starts here, for the question before sending. Only a mail the person starts themselves
// (own: „Antworten“, „Allen antworten“, „Weiterleiten“, the mail button of a contact) and that
// comes without a text gets an id from the server and may later go without the question. Whatever
// MyAI fills in, a text or only a recipient or a subject, starts without an id: „Senden“ then asks.
export function startsAsOwn(values) {
  return values?.own === true && !String(values.body || '').trim();
}

// A mail the chat prepared, or a chat answer used as a mail, as the mail window starts it. MyAI
// chose what is filled in, so the result never says `own`.
export function chatMailStart({text = '', recipient, subject: given, body: prepared, accountId, replyTo, note} = {}) {
  if (prepared !== undefined) {
    // A reply the chat prepared answers in the original conversation, like „Antworten“ in the mail area.
    if (replyTo) return {mode:'reply', accountId, replyTo, subject:given, body:prepared};
    return {accountId, to:recipient || '', subject:given, body:prepared, ...(note ? {note} : {})};
  }
  const [first, ...rest] = String(text).trim().split('\n');
  const subject = first.match(/^(?:\*\*|__)?(?:Betreff|Subject)\s*(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(.+)$/iu);
  return {to:recipient || '', subject:subject ? subject[1].replace(/^(?:\*\*|__)|(?:\*\*|__)$/g, '').trim() : '',
    body:(subject ? rest.join('\n').trim() : String(text).trim())};
}

// MA2: „AW: …“ as German mail programs write it, for every mailbox (the server sends the same subject,
// myai/mail_send.py _reply_subject); a subject that already answers keeps its prefix, no „AW: AW:“.
export function replySubject(subject) {
  const text = String(subject || '').trim();
  return text && !/^\s*(?:re|aw|antw|sv)\s*:/i.test(text) ? `AW: ${text}` : text;
}

export function forwardSubject(subject) {
  const text = String(subject || '').trim();
  return /^(wg|fwd?)\s*:/i.test(text) ? text : `WG: ${text}`;
}

// Attachments the browser could not keep with a saved draft; the person attaches them again.
export function missingFilesNote(names) {
  return names.length ? `Diese Anhänge fehlen noch, bitte neu anhängen: ${names.join(', ')}` : '';
}
