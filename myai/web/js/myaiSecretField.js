// A field for a key or an app password: covered like a password, but the browser must not take it for a login.
// Otherwise its password manager opens again and again and offers to save the key. MyAI keeps it encrypted itself.
// `myai-secret` (myai.css) covers the text; the data attributes tell the common password managers to stay away.
const ATTRIBUTES = {
  type: 'text',
  autocomplete: 'off',
  autocapitalize: 'off',
  autocorrect: 'off',
  spellcheck: 'false',
  'data-1p-ignore': '',
  'data-bwignore': '',
  'data-lpignore': 'true',
  'data-form-type': 'other',
};

export function secretField(input) {
  for (const [name, value] of Object.entries(ATTRIBUTES)) input.setAttribute(name, value);
  input.classList.add('myai-secret');
  return input;
}

// The same for a field written as HTML.
export const SECRET_FIELD = `class="myai-secret" ${Object.entries(ATTRIBUTES).map(([name, value]) => `${name}="${value}"`).join(' ')}`;
