"""The hand-picked services under „Verbindungen“ (checked against the providers' own pages, 22.12.2026).

A service belongs here only when its provider states the official MCP address and a way to sign in without MyAI
registering anything by hand: dynamic client registration (``oauth``) or a personal key the person creates
(``key``). ``source`` names the page that says so. MyAI never calls these addresses before the person connects.

``reads`` are the tools MyAI may run without a card (under the value rules of mcp_rules), taken one by one from
the provider's own documentation (``reads_source``), each with the name the person sees. Every other tool waits
for the card. A tool that only hands out an upload address, exports or downloads a file is not on a list.
``domains`` are the provider's: an own address may not lead to a sign-in there.

Left out after reading: Dropbox (registration only for a fixed list of other programs, help.dropbox.com/
integrations/connect-dropbox-mcp-server, 22.12.2026).
"""

CHECKED = '2026-12-22'

SERVICES = (
    {
        'id': 'notion',
        'name': 'Notion',
        'about': 'MyAI findet und liest deine Notizen und Seiten und ergänzt sie nach deinem Klick.',
        'endpoint': 'https://mcp.notion.com/mcp',
        'sign_in': ('oauth',),
        # „Streamable HTTP at https://mcp.notion.com/mcp“, OAuth 2.0 with PKCE and dynamic client registration.
        'source': 'https://developers.notion.com/guides/mcp/build-mcp-client',
        'domains': ('notion.com', 'notion.so'),
        'reads_source': 'https://developers.notion.com/guides/mcp/tools-faqs',
        'reads': {
            'notion-search': 'Seiten suchen',
            'notion-fetch': 'Seite lesen',
            'notion-ai-search': 'Gründlich suchen',
            'notion-connector-search': 'In verknüpften Quellen suchen',
            'notion-query-data-sources': 'Datenbank abfragen',
            'notion-query-meeting-notes': 'Besprechungsnotizen suchen',
            'notion-list-pages': 'Seiten auflisten',
            'notion-list-page-backlinks': 'Verweise auf eine Seite zeigen',
            'notion-get-comments': 'Kommentare lesen',
            'notion-get-users': 'Personen nachsehen',
            'notion-get-teams': 'Teams nachsehen',
            'notion-get-self': 'Eigenes Konto nachsehen',
        },
    },
    {
        'id': 'todoist',
        'name': 'Todoist',
        'about': 'MyAI kennt deine Aufgaben dort und legt nach deinem Klick neue an.',
        'endpoint': 'https://ai.todoist.net/mcp',
        'sign_in': ('oauth',),
        # „Dynamic Client Registration“, redirect addresses „Must be HTTPS (localhost is allowed for testing)“
        # (developer.todoist.com/api/v1/authorization.md), so this one is registered with localhost, not 127.0.0.1.
        'redirect_host': 'localhost',
        'source': 'https://developer.todoist.com/api/v1/todoist-mcp.md',
        'domains': ('todoist.com', 'todoist.net'),
        'reads_source': 'https://github.com/Doist/todoist-mcp/blob/main/src/utils/tool-names.ts',
        'reads': {
            'find-tasks': 'Aufgaben suchen',
            'find-tasks-by-date': 'Aufgaben nach Tag ansehen',
            'find-completed-tasks': 'Erledigte Aufgaben ansehen',
            'find-projects': 'Projekte suchen',
            'find-folders': 'Ordner suchen',
            'find-sections': 'Abschnitte suchen',
            'find-comments': 'Kommentare lesen',
            'find-reminders': 'Erinnerungen ansehen',
            'find-labels': 'Etiketten ansehen',
            'find-filters': 'Filter ansehen',
            'find-templates': 'Vorlagen ansehen',
            'find-project-collaborators': 'Beteiligte ansehen',
            'find-activity': 'Verlauf ansehen',
            'get-overview': 'Überblick ansehen',
            'get-productivity-stats': 'Eigene Zahlen ansehen',
            'get-project-health': 'Projektstand ansehen',
            'get-project-activity-stats': 'Projektzahlen ansehen',
            'get-workspace-insights': 'Arbeitsbereich ansehen',
            'get-user-status': 'Status ansehen',
            'user-info': 'Eigenes Konto nachsehen',
            'fetch-object': 'Eintrag lesen',
            'list-workspaces': 'Arbeitsbereiche ansehen',
            'search': 'Suchen',
            'fetch': 'Treffer lesen',
        },
    },
    {
        'id': 'linear',
        'name': 'Linear',
        'about': 'MyAI sieht die Aufgaben deines Teams und legt nach deinem Klick neue an.',
        'endpoint': 'https://mcp.linear.app/mcp',
        'sign_in': ('oauth', 'key'),
        # OAuth 2.1 with dynamic client registration, or an API key as Bearer token.
        'source': 'https://linear.app/docs/mcp',
        'key_page': 'https://linear.app/docs/mcp',
        'domains': ('linear.app',),
        'reads': {},
    },
    {
        'id': 'airtable',
        'name': 'Airtable',
        'about': 'MyAI findet Einträge in deinen Listen und Tabellen und pflegt sie nach deinem Klick.',
        'endpoint': 'https://mcp.airtable.com/mcp',
        'sign_in': ('oauth', 'key'),
        # Dynamic Client Registration by default, or a personal access token as Bearer token.
        'source': 'https://airtable.com/developers/agents/mcp/other',
        'key_page': 'https://airtable.com/create/tokens',
        'domains': ('airtable.com',),
        'reads_source': 'https://airtable.com/developers/agents/mcp/tools',
        'reads': {
            'list_bases': 'Datenbanken auflisten',
            'search_bases': 'Datenbanken suchen',
            'list_workspaces': 'Arbeitsbereiche ansehen',
            'list_tables_for_base': 'Tabellen auflisten',
            'get_table_schema': 'Aufbau einer Tabelle ansehen',
            'list_records_for_table': 'Einträge lesen',
            'search_records': 'Einträge suchen',
            'search_candidate_linked_records': 'Verknüpfbare Einträge suchen',
            'list_views_for_table': 'Ansichten auflisten',
            'list_pages_for_base': 'Seiten auflisten',
            'list_records_for_page': 'Einträge einer Seite lesen',
            'get_record_for_page': 'Eintrag einer Seite lesen',
            'get_page_layout': 'Aufbau einer Seite ansehen',
            'describe_page_element': 'Seitenteil ansehen',
            'describe_page_type': 'Seitenart ansehen',
            'list_automations': 'Automationen auflisten',
            'get_automation': 'Automation ansehen',
            'get_form_schema': 'Formular ansehen',
            'list_permission_sets': 'Berechtigungen ansehen',
        },
    },
    {
        'id': 'raindrop',
        'name': 'Raindrop.io',
        'about': 'MyAI findet deine gespeicherten Lesezeichen wieder.',
        'endpoint': 'https://api.raindrop.io/rest/v2/ai/mcp',
        'sign_in': ('key',),
        # A test token from „Settings → Integrations“ as Bearer token (registration not documented for OAuth here).
        'source': 'https://help.raindrop.io/integrations/mcp',
        'key_page': 'https://app.raindrop.io/settings/integrations',
        'domains': ('raindrop.io',),
        'reads_source': 'https://help.raindrop.io/integrations/mcp',
        'reads': {
            'find_bookmarks': 'Lesezeichen suchen',
            'fetch_bookmark_content': 'Gespeicherte Seite lesen',
            'find_misplaced_bookmarks': 'Falsch einsortierte Lesezeichen finden',
            'find_mistagged_bookmarks': 'Falsch verschlagwortete Lesezeichen finden',
            'find_collections': 'Sammlungen ansehen',
            'find_tags': 'Schlagwörter ansehen',
            'find_highlights': 'Markierungen ansehen',
            'fetch_popular_keywords': 'Häufige Stichwörter ansehen',
        },
    },
    {
        'id': 'miro',
        'name': 'Miro',
        'about': 'MyAI liest deine Tafeln und ergänzt sie nach deinem Klick.',
        'endpoint': 'https://mcp.miro.com/',
        'sign_in': ('oauth',),
        # „OAuth 2.1 with dynamic client registration“.
        'source': 'https://developers.miro.com/docs/miro-mcp-server-frequently-asked-questions',
        'domains': ('miro.com',),
        'reads_source': 'https://developers.miro.com/docs/miro-mcp-tools',
        'reads': {
            'content_search': 'Tafeln suchen',
            'board_search_boards': 'Tafeln auflisten',
            'board_show': 'Tafel ansehen',
            'board_get_space': 'Bereich einer Tafel ansehen',
            'canvas_read_as_svg': 'Tafelinhalt lesen',
            'canvas_search': 'Auf einer Tafel suchen',
            'canvas_get_canvas_composer_skill': 'Bauanleitung lesen',
            'canvas_load_format_skill': 'Formatanleitung lesen',
            'content_item_list_roles': 'Zugriffsrechte ansehen',
            'space_list': 'Bereiche auflisten',
            'space_list_boards': 'Tafeln eines Bereichs auflisten',
            'space_list_children': 'Inhalt eines Bereichs auflisten',
            'blog_post_list': 'Beiträge ansehen',
            'table_get_latest_update_history': 'Verlauf einer Zeile ansehen',
            'comment_list_comments': 'Kommentare lesen',
            'image_get_data': 'Bild ansehen',
            'image_get_url': 'Bildadresse ansehen',
            'user_who_am_i': 'Eigenes Konto nachsehen',
            'user_search_organization_users': 'Personen suchen',
            'get_brand_context': 'Markenvorgaben ansehen',
        },
    },
)

BY_ID = {service['id']: service for service in SERVICES}
