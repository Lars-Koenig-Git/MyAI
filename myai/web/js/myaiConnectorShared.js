// Small helpers the mail and calendar account windows share.


export function byId(id) { return document.getElementById(id); }

export function providerIcon(provider) {
  const label = provider === 'google' ? 'G' : provider === 'microsoft' ? 'M' : '@';
  return `<span class="myai-connector-mark" data-provider="${provider}">${label}</span>`;
}

export async function readCalendarResponse(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${response.status}`);
    error.status = response.status;
    error.mailReconnect = response.headers.get('X-MyAI-Mail-Reconnect');
    throw error;
  }
  return data;
}
