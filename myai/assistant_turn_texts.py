"""Fixed texts and limits of a chat turn: the length of a message, the model error texts, the reply at the
step limit, the instruction for spoken replies and the usage receipt kept with an answer.
"""

# What an answer says in the chat until its first words are there: during a step, and after one.
PLACEHOLDERS = (
    'Werkzeugaktion begonnen; Ergebnis noch unbekannt.',
    'Werkzeugergebnisse liegen vor. Die Antwort wird erstellt.',
)


def _usage_receipt(value):
    # Agent metrics also contain raw tool outputs/round texts. Those are not
    # token accounting and must not bypass each tool's existing storage policy.
    keys = {
        'response_time',
        'time_to_first_token',
        'input_tokens',
        'output_tokens',
        'tokens_per_second',
        'tps_source',
        'total_tokens',
        'request_context_tokens',
        'context_length',
        'context_percent',
        'usage_source',
        'model',
        'requested_model',
        'prefill_tps',
        'agent_prep_time',
        'agent_model_wait_time',
    }
    return (
        {key: item for key, item in value.items() if key in keys and isinstance(item, (str, int, float, bool))}
        if isinstance(value, dict)
        else {}
    )


def _safe_model_error(event):
    if isinstance(event, dict) and event.get("code") == "images_not_supported":
        from myai.context_sources import NO_IMAGES

        return NO_IMAGES
    if isinstance(event, dict) and event.get("code") == "context_length_exceeded":
        return "Die Anfrage passt laut Modellanbieter nicht ins Kontextfenster. Du kannst unter „Wissen und Verhalten“ am Eingabefeld ältere Nachrichten zusammenfassen oder weniger Quellen auswählen."
    if isinstance(event, dict) and event.get("code") == "incomplete_output":
        if event.get("finish_reason") == "stream_closed":
            return "Die Verbindung zum Modell wurde unterbrochen. Eine angefangene Antwort kann unvollständig sein."
        if event.get("finish_reason") in ("length", "max_tokens", "max_output_tokens"):
            return "Das Modell hat sein Ausgabelimit erreicht. Die Antwort ist unvollständig."
        if event.get("finish_reason") == "content_filter":
            return "Der Modellanbieter hat die Ausgabe eingeschränkt. Die Antwort ist unvollständig."
        return "Die Antwort wurde vorzeitig beendet und ist möglicherweise unvollständig. Bitte erneut versuchen oder die Antwortlänge verringern."
    status = event.get("status") if isinstance(event, dict) else None
    if status == 401:
        return "Der Anbieter nimmt den Schlüssel nicht an. Trag ihn unter Einstellungen → Modelle → „KI verbinden“ neu ein."
    if status == 402:
        return "Beim Anbieter ist kein Guthaben mehr. Lade dort Guthaben auf oder wähle ein kostenloses Modell."
    if status == 403:
        return "Anbieter hat den Zugriff abgelehnt. Bitte Schlüssel und Berechtigung prüfen."
    if status == 404:
        return "Modell beim Anbieter nicht gefunden. Bitte den exakten Modellnamen prüfen."
    if status == 429:
        return "Anbieter meldet ein Limit. Bitte Kontingent prüfen und später erneut versuchen."
    if status in (408, 504):
        return "Zeitlimit beim Modellanbieter erreicht. Eine angefangene Antwort kann unvollständig sein."
    if status == 400:
        return "Anbieter hat die Anfrage abgelehnt. Bitte Modell und Angaben prüfen."
    if status == 503:
        return "Der Anbieter ist gerade nicht erreichbar. Prüfe, ob dein Gerät online ist, und versuche es gleich noch einmal."
    return "Modellanfrage fehlgeschlagen. Verbindung und Anbieterstatus prüfen."


# One chat message; longer texts go in as a file or document (the composer says so while typing).
MAX_MESSAGE_CHARS = 20000
TOO_LONG = (
    f"Deine Nachricht ist zu lang (höchstens {MAX_MESSAGE_CHARS:_} Zeichen). ".replace("_", ".")
    + "Füge lange Texte als Datei oder Dokument hinzu."
)
# A message from the voice mode: the reply is read aloud by the local voice.
# The turn stopped at the step limit; said plainly, also when read aloud.
LIMIT_REPLY = 'Ich bin noch nicht fertig. Mit „Weiter“ mache ich dort weiter, wo ich stehe.'
LIMIT_REPLY_EN = 'I have not finished yet. With “Weiter” I go on from where I am.'
# Nachdenken „Gründlich“: the model also gets it in words, for providers without such a setting.


def thorough_instruction(owner):
    """„Gründlich“: what the person may change of it stands in myai.prompts."""
    from myai.prompts import asked

    return asked(owner, 'thorough', 'Die Person hat „Gründlich“ gewählt.')


def spoken_instruction(owner):
    """For a chat message from the voice mode, whose answer is read aloud."""
    from myai.prompts import asked

    return asked(
        owner,
        'spoken',
        'Diese Nachricht wurde gesprochen. Deine Antwort wird vorgelesen.',
        'Keine Listen, Tabellen, Überschriften, Markdown, Emojis oder Links. Schreib Zahlen, Daten und Uhrzeiten so, '
        'wie man sie spricht (zum Beispiel „halb drei“, „am siebzehnten November“).',
    )
