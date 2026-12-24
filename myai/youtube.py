"""YouTube behind the web permission (B1): a video link in the chat gives its transcript.

Odysseus read transcripts and comments (yt-dlp) in its own chat route. MyAI
reads only the transcript, only while web access is on for this request, and
through the same DNS-pinned connections as every other web read: the
transcript library gets a client that reaches www.youtube.com and nothing
else. The transcript is information from the web, never an instruction.
"""

from http.cookiejar import CookieJar
import ipaddress
import re
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
import requests

from myai.app.network import network_access
from myai.services.search.content import _PinnedTransport
from myai.web_sites import check_request_page

_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'}
_REACHABLE = {'www.youtube.com', 'consent.youtube.com'}
_VIDEO = re.compile(r'[A-Za-z0-9_-]{11}')
MAX_BYTES = 4 * 1024 * 1024
MAX_TEXT = 12000


def video_id(url):
    """The video of a YouTube link, or None."""
    parts = urlsplit(url or '')
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or host not in _HOSTS:
        return None
    if host == 'youtu.be':
        candidate = parts.path.strip('/').split('/')[0]
    elif parts.path.rstrip('/') == '/watch':
        candidate = (parse_qs(parts.query).get('v') or [''])[0]
    else:
        match = re.fullmatch(r'/(?:shorts|live|embed)/([^/]+)/?', parts.path)
        candidate = match[1] if match else ''
    return candidate if _VIDEO.fullmatch(candidate) else None


class _PinnedSession(requests.Session):
    """What the transcript library sees as requests.Session, sent over pinned httpx connections."""

    def __init__(self, authorize):
        super().__init__()
        self.trust_env = False
        self._authorize = authorize

    def request(self, method, url, params=None, data=None, headers=None, json=None, **_):
        if params or data:
            raise ValueError('Nicht unterstützte YouTube-Anfrage.')
        current = url
        for _hop in range(4):
            parts = urlsplit(current)
            if parts.scheme != 'https' or parts.hostname not in _REACHABLE or parts.port not in (None, 443):
                raise PermissionError('YouTube leitete auf eine fremde Adresse um.')
            self._authorize()
            # The person's site lists hold for every request the transcript library makes.
            check_request_page(current)
            with network_access(current, public_only=True) as access:
                self._authorize()
                check_request_page(current, access.addresses)
                address = ipaddress.ip_address(sorted(access.addresses)[0])
                cookies = '; '.join(f'{cookie.name}={cookie.value}' for cookie in self.cookies)
                # Fixed headers last: requests' own defaults must not ask for gzip.
                sent = {
                    key: value
                    for key, value in {**dict(self.headers), **(headers or {})}.items()
                    if key.lower() not in {'user-agent', 'accept-encoding', 'connection', 'cookie'}
                }
                sent.update({'User-Agent': 'MyAI/1.0 (public web lookup)', 'Accept-Encoding': 'identity'})
                if cookies:
                    sent['Cookie'] = cookies
                with httpx.Client(
                    transport=_PinnedTransport(address),
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(15),
                    headers=sent,
                ) as client:
                    with client.stream(method, current, json=json) as response:
                        if response.is_redirect and response.headers.get('location'):
                            current = urljoin(current, response.headers['location'])
                            method, json = 'GET', None
                            continue
                        body, length = [], 0
                        # Decoded bytes: the limit counts what is really read.
                        chunks = [response.content] if response.is_stream_consumed else response.iter_bytes()
                        for chunk in chunks:
                            self._authorize()
                            length += len(chunk)
                            if length > MAX_BYTES:
                                raise ValueError('Die YouTube-Antwort ist zu groß.')
                            body.append(chunk)
                        result = requests.Response()
                        result.status_code = response.status_code
                        result._content = b''.join(body)
                        result.headers.update(
                            {key: value for key, value in response.headers.items() if key.lower() != 'content-encoding'}
                        )
                        result.encoding = response.encoding or 'utf-8'
                        result.url = current
                        result.reason = response.reason_phrase
                        result.cookies = CookieJar()
                        return result
        raise ValueError('YouTube hat zu viele Weiterleitungen.')


def transcript(video, authorize):
    """The transcript as lines "[mm:ss] text", German or English first, and its language."""
    from youtube_transcript_api import YouTubeTranscriptApi, YouTubeTranscriptApiException

    session = _PinnedSession(authorize)
    try:
        api = YouTubeTranscriptApi(http_client=session)
        try:
            fetched = api.fetch(video, languages=('de', 'en'))
        except YouTubeTranscriptApiException as error:
            if type(error).__name__ != 'NoTranscriptFound':
                raise
            fetched = next(iter(api.list(video))).fetch()
    except (YouTubeTranscriptApiException, StopIteration):
        raise ValueError('Für dieses Video gibt es kein lesbares Transkript.') from None
    finally:
        session.close()
    lines, length = [], 0
    for snippet in fetched:
        minutes, seconds = divmod(int(snippet.start), 60)
        line = f'[{minutes:02d}:{seconds:02d}] {" ".join(str(snippet.text).split())}'
        length += len(line) + 1
        if length > MAX_TEXT:
            lines.append('[Gekürzt]')
            break
        lines.append(line)
    if not lines:
        raise ValueError('Für dieses Video gibt es kein lesbares Transkript.')
    return '\n'.join(lines), getattr(fetched, 'language_code', '')
