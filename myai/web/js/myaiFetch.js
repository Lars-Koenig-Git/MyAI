// Gemeinsamer fetch-Eingang für fehlende Anmeldung (401) und bestätigte Chat-Löschungen.

const DELETED_CHAT_PATTERN = /\/api\/(?:session|myai\/assistant\/sessions)\/([^/?#]+)$/;
const INSTALLED = Symbol('myaiAppFetchInstalled');

export const CHAT_DELETED_EVENT = 'myai:chat-deleted';

export function requestUrl(input) {
  if (typeof input === 'string') return input;
  if (input && typeof input === 'object' && 'url' in input) return String(input.url || '');
  return String(input || '');
}

export function requestMethod(input, options) {
  return String(options?.method || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase();
}

export function isUnauthorizedSessionResponse(input, response) {
  return Boolean(response && response.status === 401 && !requestUrl(input).includes('/api/auth/'));
}

export function deletedChatIdFromRequest(input, options, response) {
  if (!response?.ok) return '';
  if (requestMethod(input, options) !== 'DELETE') return '';
  const path = requestUrl(input).split(/[?#]/, 1)[0];
  const match = DELETED_CHAT_PATTERN.exec(path);
  if (!match) return '';
  try {
    return decodeURIComponent(match[1]);
  } catch (_) {
    return match[1];
  }
}

export function createAppFetch(baseFetch, {
  onUnauthorized = () => {
    if (typeof window !== 'undefined' && window.location) window.location.href = '/login';
  },
  onChatDeleted = id => {
    if (typeof window !== 'undefined' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent(CHAT_DELETED_EVENT, { detail: { id } }));
    }
  },
} = {}) {
  async function appFetch(input, options) {
    const response = await baseFetch.apply(this, arguments);
    if (isUnauthorizedSessionResponse(input, response)) {
      onUnauthorized(response, input);
    }
    const deletedChatId = deletedChatIdFromRequest(input, options, response);
    if (deletedChatId) {
      onChatDeleted(deletedChatId, response);
    }
    return response;
  }
  appFetch[INSTALLED] = true;
  return appFetch;
}

export function installAppFetch(target = globalThis.window, options = {}) {
  if (!target || typeof target.fetch !== 'function') return null;
  if (target.fetch[INSTALLED]) return target.fetch;
  const wrapped = createAppFetch(target.fetch, options);
  target.fetch = wrapped;
  return wrapped;
}
