"""Zugangsprüfung des lokalen Servers: nur diese MyAI auf diesem Rechner, nur angeschlossene Wege.

Importieren tut nichts; ``myai.app.server`` setzt die Prüfung beim Aufbau der Anwendung ein.
"""

import os
import re

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

_SCRIPTS = frozenset({'script', 'worker', 'sharedworker', 'serviceworker', 'audioworklet', 'paintworklet'})

_ADDON_FILE = re.compile(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/web/[1-9][0-9]{0,15}/[A-Za-z0-9._/-]{1,512}')
# The pinned speech detection comes with MyAI; its route serves only these files, checked by SHA-256.
_VOICE_SCRIPTS = frozenset({'/api/myai/voice/vad/ort.wasm.min.mjs', '/api/myai/voice/vad/ort-wasm-simd-threaded.mjs'})


class DemoBoundary(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        port = os.environ["APP_PORT"]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if request.headers.get("host") not in hosts:
            return JSONResponse({"error": "LOCAL_HOST_REQUIRED"}, status_code=403)
        path = request.url.path
        # MyAI's own scripts lie under /static, those of a checked add-on under its own address. Nothing stored or
        # generated (an upload, a document) ever runs as one.
        if (
            path.startswith('/api/')
            and request.headers.get('sec-fetch-dest') in _SCRIPTS
            and not (request.method == 'GET' and (path in _VOICE_SCRIPTS or _ADDON_FILE.fullmatch(path)))
        ):
            return JSONResponse({"error": "NO_SCRIPT"}, status_code=403)
        private_read = request.method == 'GET' and (
            path.startswith(
                (
                    '/api/myai/extensions/',
                    '/api/myai/tables/',
                    '/api/myai/assistant/turns/',
                    '/api/myai/assistant/protocol/',
                    '/api/myai/assistant/schedules/',
                    '/api/myai/assistant/flows/',
                    '/api/myai/assistant/theme/',
                    '/api/myai/assistant/self/',
                    '/api/myai/coding/',
                    '/api/myai/terminal/',
                    '/api/photos/text/',
                    '/api/photos/caption/',
                    '/api/photos/faces/',
                    '/api/photos/people/',
                    '/api/photos/remote/',
                )
            )
            or path
            in {
                '/api/myai/packages',
                '/api/myai/extensions',
                '/api/myai/terminal',
                '/api/myai/contacts/export',
                '/api/myai/assistant/mcp',
                '/api/myai/assistant/composer-draft',
                '/api/myai/assistant/protocol',
                '/api/myai/assistant/protocol/questions',
                '/api/myai/assistant/schedules',
                '/api/myai/assistant/flows',
                '/api/myai/assistant/theme',
                '/api/myai/assistant/waiting',
                '/api/photos/extras/status',
                '/api/photos/events',
                '/api/photos/people',
                '/api/myai/assistant/phone-notices',
                '/api/myai/assistant/phone-notices/away',
                '/api/myai/assistant/costs',
                '/api/myai/assistant/local-models',
                '/api/myai/mail/rules',
                '/api/myai/mail/away',
                '/api/myai/assistant/background',
                '/api/myai/assistant/automations/pause',
                '/api/myai/assistant/briefing/schedule/desktop-timer',
                # The saved signature is read by the MyAI page itself only.
                '/api/myai/pdf/signatures',
            }
        )
        if private_read or request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if (origin is not None and origin not in {f"http://{host}" for host in hosts}) or request.headers.get(
                "sec-fetch-site"
            ) == "cross-site":
                return JSONResponse({"error": "SAME_ORIGIN_REQUIRED"}, status_code=403)
        if request.method == "GET" and path == "/api/models":
            # Legacy picker discovery can probe hosts even on a page refresh.
            # The assistant's explicit provider dialog owns model selection.
            return JSONResponse({"items": []}, headers={"Cache-Control": "no-store", "X-MyAI-Mode": "local-assistant"})
        allowed = (
            not path.startswith("/api/")
            or path.startswith(("/api/auth/", "/api/notes", "/api/calendar/"))
            or path in {"/api/myai/profile", "/api/myai/briefing", "/api/health", "/api/version"}
            or (
                request.method == "GET"
                and path
                in {
                    "/api/settings",
                    "/api/features",
                    "/api/prefs",
                    "/api/user-prefs",
                    "/api/sessions",
                    "/api/projects",
                    "/api/default-chat",
                    "/api/models",
                    # Tool names only; the chat view strips tool-call fences with them.
                    "/api/tools",
                }
            )
        )
        if (request.method == 'GET' and path == '/api/myai/packages') or (
            request.method == 'POST'
            and re.fullmatch(r'/api/myai/packages/(list|[a-z][a-z0-9-]{0,47}/(install|update|remove))', path)
        ):
            allowed = True
        if (
            (request.method == 'GET' and path in {'/api/myai/extensions', '/api/myai/extensions/data'})
            or (request.method == 'POST' and re.fullmatch(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/grant', path))
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/data', path))
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/data/restore', path)
            )
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/projects/[A-Za-z0-9_-]{1,256}/commands/[a-z][a-z0-9-]{0,31}',
                    path,
                )
            )
            # The runs of a package (myai.package_runs): the scheduled ones for „Automationen“ and one step of a run.
            or (request.method == 'GET' and path == '/api/myai/extensions/runs')
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}(/projects/[A-Za-z0-9_-]{1,256})?'
                    r'/runs/[a-z][a-z0-9-]{0,31}/[a-z][a-z0-9-]{0,31}',
                    path,
                )
            )
            # Tables of a project (myai.app.table_routes): the commands, a file opened as a table, a table file for the
            # project's table directory, a job followed or cancelled by the page and the finished file of a download.
            or (
                request.method == 'GET'
                and re.fullmatch(r'/api/myai/tables/projects/[A-Za-z0-9_-]{1,256}/commands', path)
            )
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/tables/projects/[A-Za-z0-9_-]{1,256}/(commands/[a-z][a-z0-9-]{0,31}|tables(/imports)?|table-files)',
                    path,
                )
            )
            or (
                request.method in {'GET', 'DELETE'}
                and re.fullmatch(
                    r'/api/myai/tables/projects/[A-Za-z0-9_-]{1,256}/tables/imports/[A-Za-z0-9_-]{1,64}', path
                )
            )
            or (
                request.method == 'GET'
                and re.fullmatch(
                    r'/api/myai/tables/projects/[A-Za-z0-9_-]{1,256}/tables/imports/[A-Za-z0-9_-]{1,64}/file', path
                )
            )
            # The Vorhaben of an add-on's own area (myai.app.packages.extensions.area_projects).
            or (
                request.method in {'GET', 'POST'}
                and re.fullmatch(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/area/projects', path)
            )
            or (
                request.method in {'PUT', 'DELETE'}
                and re.fullmatch(r'/api/myai/extensions/[a-z][a-z0-9-]{0,47}/area/projects/[A-Za-z0-9_-]{1,256}', path)
            )
            # The page part of an installed add-on (myai.app.packages.extensions.web_file).
            or (request.method == 'GET' and _ADDON_FILE.fullmatch(path))
        ):
            allowed = True
        if path.startswith(("/api/myai/assistant/", "/api/myai/voice/")):
            allowed = True
        if (
            (request.method in {'GET', 'POST'} and path == '/api/myai/contacts')
            or (request.method == 'POST' and path == '/api/myai/contacts/import')
            or (request.method == 'GET' and path == '/api/myai/contacts/export')
            or (request.method in {'PUT', 'DELETE'} and re.fullmatch(r'/api/myai/contacts/[A-Za-z0-9_-]{1,256}', path))
        ):
            allowed = True
        if (
            (request.method == 'GET' and path.startswith('/api/myai/mail/'))
            or (request.method == 'POST' and re.fullmatch(r'/api/myai/mail/oauth/(google|microsoft)/start', path))
            or (request.method == 'POST' and path in {'/api/myai/mail/imap/connect', '/api/myai/mail/imap/lookup'})
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/mail/native/(google|microsoft)/(start|callback|(?:send|modify)/mail-[a-f0-9]{64}/start)',
                    path,
                )
            )
            or (
                request.method == 'DELETE'
                and re.fullmatch(r'/api/myai/mail/accounts/mail-[a-f0-9]{64}(/send-access)?', path)
            )
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/(assist|chat|send-access|send-approvals)', path
                )
            )
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/mail/send-approvals/[a-f0-9]{32}', path))
            or (request.method == 'POST' and re.fullmatch(r'/api/myai/mail/send-approvals/[a-f0-9]{32}/confirm', path))
            or (request.method == 'PUT' and re.fullmatch(r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/signature', path))
            # The mail window's id for a mail, „Mit MyAI überarbeiten“ there, and the question before sending.
            or (request.method == 'POST' and path in {'/api/myai/mail/compose', '/api/myai/mail/compose/polish'})
            or (request.method == 'PUT' and path == '/api/myai/mail/send-question')
            or (
                request.method == 'POST'
                and re.fullmatch(
                    # messages/opened (AF3): remember a mail opened in a project chat for that project's overview.
                    r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/(messages/change|messages/opened|modify-access)',
                    path,
                )
            )
            or (
                request.method == 'DELETE'
                and re.fullmatch(r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/modify-access', path)
            )
        ):
            allowed = True
        if (
            request.method == 'POST'
            and (
                path == '/api/myai/mail/workflows/check'
                or re.fullmatch(
                    r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/(workflows|workflow-results/[a-f0-9]{64}/(retry|accept-task))',
                    path,
                )
            )
        ) or (
            request.method in {'PATCH', 'DELETE'}
            and re.fullmatch(r'/api/myai/mail/accounts/mail-[a-f0-9]{64}/workflows/[a-f0-9]{32}', path)
        ):
            allowed = True
        # Abwesenheit: the fixed auto-reply in Automationen (the server checks the approval itself).
        if (request.method == 'POST' and path in {'/api/myai/mail/away', '/api/myai/mail/away/check'}) or (
            request.method in {'PUT', 'PATCH', 'DELETE'} and re.fullmatch(r'/api/myai/mail/away/[a-f0-9]{32}', path)
        ):
            allowed = True
        if (
            (request.method == 'GET' and path == '/api/sessions/archived')
            or (request.method in {'PATCH', 'DELETE'} and re.fullmatch(r'/api/session/[^/]+', path))
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/session/[^/]+/(archive|unarchive|restore|important)', path)
            )
        ):
            allowed = True
        # Papierkorb (myai/trash.py): exactly its routes.
        if (
            (request.method == 'GET' and re.fullmatch(r'/api/myai/trash/chats(?:/[^/]+)?', path))
            or (request.method == 'POST' and re.fullmatch(r'/api/myai/trash/(?:chats/[^/]+/restore|empty)', path))
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/trash/(?:chats|documents)/[^/]+', path))
        ):
            allowed = True
        if (
            (
                request.method == "GET"
                and (
                    path == "/api/myai/calendar/connectors"
                    or re.fullmatch(r"/api/myai/calendar/oauth/(google|microsoft)/(authorize|callback)", path)
                )
            )
            or (
                request.method == "POST"
                and re.fullmatch(r"/api/myai/calendar/native/(google|microsoft)/(start|callback)", path)
            )
            or (
                request.method == "POST"
                and path in {"/api/myai/calendar/connectors/caldav", "/api/myai/calendar/connectors/ics"}
            )
            or (
                request.method in {"GET", "PUT"}
                and re.fullmatch(r"/api/myai/calendar/connectors/(oauth|dav)-[a-f0-9]{64}/selection", path)
            )
            or (
                request.method == "POST"
                and re.fullmatch(r"/api/myai/calendar/connectors/(oauth|dav|ics)-[a-f0-9]{64}/takeover", path)
            )
            or (
                request.method == "DELETE"
                and re.fullmatch(r"/api/myai/calendar/connectors/(oauth|dav|ics)-[a-f0-9]{64}", path)
            )
        ):
            allowed = True
        if (
            (
                request.method == "GET"
                and (
                    path == "/api/myai/calendar/write/targets"
                    or re.fullmatch(
                        r"/api/myai/calendar/write/(targets/extcal-[a-f0-9]{32}/authorize|oauth/(google|microsoft)/callback)",
                        path,
                    )
                )
            )
            or (
                request.method == "DELETE"
                and re.fullmatch(r"/api/myai/calendar/write/targets/extcal-[a-f0-9]{32}", path)
            )
            or (
                request.method == "POST"
                and re.fullmatch(r"/api/myai/calendar/write/targets/extcal-[a-f0-9]{32}/previews", path)
            )
            or (
                request.method in {"GET", "DELETE"}
                and re.fullmatch(r"/api/myai/calendar/write/previews/[a-f0-9]{32}", path)
            )
            or (
                request.method == "POST"
                and re.fullmatch(r"/api/myai/calendar/write/previews/[a-f0-9]{32}/confirm", path)
            )
        ):
            allowed = True
        if path == '/api/projects' or path.startswith('/api/projects/'):
            allowed = True
        # Page „Wissen und Verhalten“: what the model would get to read (myai/turn_preview.py).
        if request.method == 'POST' and path == '/api/myai/brain/preview':
            allowed = True
        # Page „Wissen und Verhalten“: the prompts the person may change (myai/prompts.py).
        if (path == '/api/myai/prompts' and request.method in {'GET', 'DELETE'}) or (
            request.method in {'PUT', 'DELETE'} and re.fullmatch(r'/api/myai/prompts/[a-z_]{1,40}', path)
        ):
            allowed = True
        # O1 Paket 2: the page „Über dich“ (myai/about_me.py), exactly its routes.
        if (request.method == 'GET' and path == '/api/myai/about-me') or (
            (
                request.method == 'PUT'
                and re.fullmatch(
                    r'/api/myai/about-me/(?:mine|wish|(?:lines|switches|modes)/[a-z]{1,16}|chats/[A-Za-z0-9_.:-]{1,128})',
                    path,
                )
            )
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/about-me/(?:undo|refresh|lines/[a-z]{1,16}/back|asked/(?:[a-z]{1,16}|fakt-[0-9a-f]{12}))',
                    path,
                )
            )
        ):
            allowed = True
        if (
            (path in {'/api/documents/library', '/api/documents/library/removed'} and request.method == 'GET')
            or (re.fullmatch(r'/api/documents/[0-9a-fA-F-]{36}', path) and request.method == 'GET')
            or (path == '/api/document' and request.method == 'POST')
            or (re.fullmatch(r'/api/document/[0-9a-fA-F-]{36}', path) and request.method in {'GET', 'PUT', 'PATCH'})
            or (
                re.fullmatch(r'/api/document/[0-9a-fA-F-]{36}/(?:archive|restore-removed|project|show|outside)', path)
                and request.method == 'POST'
            )
            or (re.fullmatch(r'/api/document/[0-9a-fA-F-]{36}/user-delete', path) and request.method == 'DELETE')
        ):
            allowed = True
        if (
            (
                request.method == 'GET'
                and re.fullmatch(r'/api/document/[0-9a-fA-F-]{36}/(?:versions|version/[0-9]+)', path)
            )
            or (request.method == 'POST' and re.fullmatch(r'/api/document/[0-9a-fA-F-]{36}/restore/[0-9]+', path))
            or (request.method == 'POST' and path == '/api/myai/documents/drafts')
            or (
                request.method == 'POST'
                and path in {'/api/myai/documents/images', '/api/myai/documents/images/from-gallery'}
            )
            or (request.method == 'GET' and re.fullmatch(r'/api/myai/documents/from-note/[^/]{1,256}', path))
            or (request.method == 'GET' and re.fullmatch(r'/api/myai/documents/[0-9a-fA-F-]{36}/recovery', path))
            or (
                request.method in {'GET', 'PUT', 'DELETE'}
                and re.fullmatch(r'/api/myai/documents/[0-9a-fA-F-]{36}/recovery/[0-9a-fA-F-]{36}', path)
            )
            or (
                request.method in {'GET', 'POST'}
                and re.fullmatch(r'/api/myai/documents/[0-9a-fA-F-]{36}/proposals', path)
            )
            or (
                request.method == 'POST'
                and re.fullmatch(
                    r'/api/myai/documents/[0-9a-fA-F-]{36}/proposals/(?:[0-9a-f]{32}/accept|accept-all)', path
                )
            )
            or (
                request.method == 'DELETE'
                and re.fullmatch(r'/api/myai/documents/[0-9a-fA-F-]{36}/proposals/[0-9a-f]{32}', path)
            )
        ):
            allowed = True
        if (
            (request.method == 'POST' and path in {'/api/documents/import-pdf', '/api/myai/pdf/open', '/api/myai/scan'})
            or (
                request.method == 'GET'
                and re.fullmatch(r'/api/myai/pdf/[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]{1,16})?/fields', path)
            )
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/myai/pdf/[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]{1,16})?/fill', path)
            )
            or (request.method in {'GET', 'POST'} and path == '/api/myai/pdf/signatures')
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/pdf/signatures/[0-9a-f]{32}', path))
        ):
            allowed = True
        if (
            (path == '/api/memory' and request.method == 'GET')
            or (path == '/api/memory/add' and request.method == 'POST')
            or (re.fullmatch(r'/api/memory/[0-9a-fA-F-]{36}', path) and request.method in {'GET', 'PUT', 'DELETE'})
            or (re.fullmatch(r'/api/memory/[0-9a-fA-F-]{36}/(?:pin|restore)', path) and request.method == 'POST')
        ):
            allowed = True
        if (
            (path in {'/api/skills', '/api/skills/index'} and request.method == 'GET')
            or (path == '/api/skills/add' and request.method == 'POST')
            or (re.fullmatch(r'/api/skills/[^/]+(?:/markdown)?', path) and request.method in {'GET', 'PUT', 'DELETE'})
        ):
            allowed = True
        if re.fullmatch(r'/api/skills/[^/]+/markdown', path) and request.method == 'POST':
            allowed = True
        if (path == '/api/upload' and request.method == 'POST') or (
            path.startswith('/api/upload/')
            and request.method == 'GET'
            and len(path.split('/')) == 4
            and path.split('/')[-1] not in {'stats', 'cleanup'}
        ):
            allowed = True
        if (
            (
                request.method == 'GET'
                and (
                    path in {'/api/gallery/library', '/api/gallery/tags', '/api/gallery/albums', '/api/gallery/stats'}
                    or re.fullmatch(
                        r'/api/generated-image/[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.(?i:png|jpe?g|gif|webp)', path
                    )
                )
            )
            or (request.method in {'GET', 'PATCH', 'DELETE'} and re.fullmatch(r'/api/gallery/[a-f0-9-]{8,64}', path))
            or (
                request.method == 'POST'
                and (
                    path in {'/api/gallery/upload', '/api/gallery/albums'}
                    or re.fullmatch(r'/api/gallery/[a-f0-9-]{8,64}/(?:favorite|rename)', path)
                )
            )
            or (request.method in {'PUT', 'DELETE'} and re.fullmatch(r'/api/gallery/albums/[a-f0-9-]{8,64}', path))
            or (request.method == 'POST' and re.fullmatch(r'/api/gallery/albums/[a-f0-9-]{8,64}/(?:add|remove)', path))
        ):
            allowed = True
        # Fotosuche (myai/photos/routes.py): exactly its routes.
        _photo_id = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
        if (
            (
                request.method == 'GET'
                and (
                    path
                    in {
                        '/api/photos/status',
                        '/api/photos/folders/browse',
                        '/api/photos/albums',
                        '/api/photos/extras/status',
                        '/api/photos/events',
                        '/api/photos/people',
                        '/api/photos/people/settings',
                        '/api/photos/people/unassigned',
                        '/api/photos/remote/status',
                        '/api/photos/remote/image',
                    }
                    or re.fullmatch(rf'/api/photos/(?:file|albums)/{_photo_id}', path)
                    or re.fullmatch(rf'/api/photos/file/{_photo_id}/original', path)
                    or re.fullmatch(r'/api/photos/(?:similar|labels|text|caption|faces)/[0-9a-f]{64}', path)
                    or re.fullmatch(r'/api/photos/people/[0-9a-f]{32}/photos', path)
                )
            )
            or (
                request.method == 'POST'
                and (
                    path
                    in {
                        '/api/photos/search',
                        '/api/photos/folders',
                        '/api/photos/index/pause',
                        '/api/photos/index/delete',
                        '/api/photos/albums',
                        '/api/photos/labels',
                        '/api/photos/labels/remove',
                        '/api/photos/people',
                        '/api/photos/people/settings',
                        '/api/photos/people/merge',
                        '/api/photos/people/assign',
                        '/api/photos/people/unassign',
                        '/api/photos/remote/search',
                    }
                    or re.fullmatch(rf'/api/photos/albums/{_photo_id}/(?:restore|exclude|include)', path)
                )
            )
            or (request.method == 'DELETE' and re.fullmatch(rf'/api/photos/(?:folders|albums)/{_photo_id}', path))
            or (request.method == 'DELETE' and re.fullmatch(r'/api/photos/people/[0-9a-f]{32}', path))
            or (
                request.method == 'PATCH'
                and (
                    re.fullmatch(rf'/api/photos/albums/{_photo_id}', path)
                    or re.fullmatch(r'/api/photos/people/[0-9a-f]{32}', path)
                )
            )
        ):
            allowed = True
        # Ablage (myai/library/routes.py): exactly its routes.
        if (
            (
                request.method == 'GET'
                and path
                in {
                    '/api/library/place',
                    '/api/library/suggestions',
                    '/api/library/folders/browse',
                    '/api/library/move',
                    '/api/library/notices',
                }
            )
            or (request.method == 'GET' and re.fullmatch(r'/api/library/missing/[A-Za-z0-9_.-]{1,256}', path))
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/library/missing/[A-Za-z0-9_.-]{1,256}/(?:assign|restore)', path)
            )
            or (
                request.method == 'POST'
                and path
                in {
                    '/api/library/check',
                    '/api/library/move',
                    '/api/library/copy',
                    '/api/library/retry',
                    '/api/library/show',
                    '/api/library/undo',
                    '/api/library/questions',
                }
            )
            or (request.method == 'DELETE' and path == '/api/library/move')
        ):
            allowed = True
        # Programmieren (myai/coding_routes.py): owner-scoped registered project folders.
        if (
            (request.method in {'GET', 'POST'} and path == '/api/myai/coding/workspaces')
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/coding/workspaces/[0-9a-f]{32}', path))
            or (request.method == 'GET' and re.fullmatch(r'/api/myai/coding/workspaces/[0-9a-f]{32}/files', path))
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/myai/coding/workspaces/[0-9a-f]{32}/(read|propose|apply|undo|command)', path)
            )
        ):
            allowed = True
        # Terminal (myai/terminal_routes.py): the person's own shell, only on this computer and only when switched on.
        if (
            (request.method in {'GET', 'PUT'} and path == '/api/myai/terminal')
            or (request.method == 'POST' and path == '/api/myai/terminal/sessions')
            or (request.method == 'DELETE' and re.fullmatch(r'/api/myai/terminal/sessions/[0-9a-f]{32}', path))
            or (request.method == 'GET' and re.fullmatch(r'/api/myai/terminal/sessions/[0-9a-f]{32}/output', path))
            or (
                request.method == 'POST'
                and re.fullmatch(r'/api/myai/terminal/sessions/[0-9a-f]{32}/(input|size)', path)
            )
        ):
            allowed = True
        if not allowed:
            return JSONResponse(
                {
                    "error": "DEMO_UNAVAILABLE",
                    "message": "Diese Funktion ist noch nicht angeschlossen. Nutze Chat, Notizen, Aufgaben, Kalender und Briefing.",
                },
                status_code=503,
            )
        response = await call_next(request)
        # Retain the original nonce, remove permission to load external assets.
        csp = response.headers.get("content-security-policy", "")
        if csp:
            csp = csp.replace(" https://cdn.jsdelivr.net", "").replace(" blob: https:", " blob:")
            # E3: the pinned Silero VAD runs as WebAssembly from this MyAI; this allows
            # compiling WebAssembly only, JavaScript eval stays forbidden.
            if "'nonce-" in csp:
                csp = csp.replace("script-src 'self' ", "script-src 'self' 'wasm-unsafe-eval' ", 1)
            response.headers["Content-Security-Policy"] = csp
        response.headers["X-MyAI-Mode"] = "local-assistant"
        if path == '/api/health' and os.environ.get('MYAI_INSTANCE_TOKEN'):
            response.headers['X-MyAI-Instance'] = os.environ['MYAI_INSTANCE_TOKEN']
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
