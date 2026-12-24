"""Mail signature per mailbox (M4f), formatted like the mail itself (mail editor, 6.12.).

Like a normal mail program: the person writes a signature once per mailbox
and MyAI adds it to every new mail, reply and forward when the preview is
built, so the preview shows exactly what leaves. Stored in the owner's
settings as {account id: {'html': …}}, the HTML exactly as mailHtml writes it
and read by mail_html like a mail's own text. A plain string is a signature from before formatting
and stays plain text with its line breaks.
"""

from fastapi import HTTPException

from myai import mail_html

KEY = 'myai_mail_signatures'
MAX_LENGTH = 2000
MAX_HTML = 20000
_CONTROL = mail_html.CONTROL


def clean(text):
    """A plain signature from before formatting."""
    text = str(text or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(text) > MAX_LENGTH:
        raise HTTPException(422, f'Die Signatur darf höchstens {MAX_LENGTH} Zeichen lang sein.')
    if _CONTROL.search(text):
        raise HTTPException(422, 'Die Signatur enthält ungültige Zeichen.')
    return text


def parts(value):
    """(text, HTML) of a stored signature; raises HTTPException when it is not allowed."""
    if isinstance(value, str):
        text = clean(value)
        return text, mail_html.text_html(text)
    if not isinstance(value, dict) or set(value) != {'html'} or not isinstance(value['html'], str):
        raise HTTPException(422, 'Die Signatur ist ungültig.')
    if len(value['html']) > MAX_HTML:
        raise HTTPException(422, 'Die Signatur ist zu lang.')
    try:
        # Only what mailHtml writes, read in one pass (control characters included: refused).
        tree = mail_html.parse(value['html'])
    except mail_html.Invalid:
        raise HTTPException(422, 'Die Signatur ist ungültig.') from None
    text = mail_html.text(tree)
    if len(text) > MAX_LENGTH:
        raise HTTPException(422, f'Die Signatur darf höchstens {MAX_LENGTH} Zeichen lang sein.')
    return (text, value['html']) if text else ('', '')


def _all(owner):
    from myai.assistant import _owner_preferences

    value = _owner_preferences(owner).get(KEY)
    return value if isinstance(value, dict) else {}


def get(owner, account_id):
    """(text, HTML) of the mailbox's signature, both empty without one."""
    value = _all(owner).get(account_id)
    try:
        # Values written past this module are checked like new ones.
        return parts(value) if value is not None else ('', '')
    except HTTPException:
        return '', ''


def put(owner, account_id, html):
    from myai.api.prefs_routes import _update_for_user

    text, html = parts({'html': html})

    def update(prefs):
        signatures = prefs.get(KEY) if isinstance(prefs.get(KEY), dict) else {}
        signatures = {key: value for key, value in signatures.items() if key != account_id}
        if text:
            signatures[account_id] = {'html': html}
        if signatures:
            prefs[KEY] = signatures
        else:
            prefs.pop(KEY, None)

    _update_for_user(owner, update, inherit_legacy=False)
    return text, html


def carry_over(owner, old_id, new_id):
    """The same mailbox connected anew keeps its signature, unless the new one has its own."""
    html = get(owner, old_id)[1]
    if html and not get(owner, new_id)[1]:
        put(owner, new_id, html)


def forget(owner, account_id):
    """Best effort after a mailbox was removed; the mailbox itself is already gone."""
    try:
        if account_id in _all(owner):
            put(owner, account_id, '')
    except (OSError, ValueError, HTTPException):
        pass
