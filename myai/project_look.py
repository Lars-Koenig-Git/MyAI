"""„Aussehen von Word und PDF“ of a project: logo, Kopfzeile, Fußzeile and font of what a document there becomes.

The look belongs to the project, not to a document or a device: it is one entry of the project's arrangement
(``myai.project_workspace``, key ``look``), so it travels with Abgleich and Sicherung like the folders and the pinboard,
and the copy of a project (``myai.project_copy``) takes it along. A document asks for it by its project; a template
or a document of another project never gets it.

The logo is an ordinary picture file of the project (a project source, checked by its bytes and cleaned like every
picture that is kept, ``project_sources.file_values``), PNG or JPEG up to 1 MB. The look names that file by its id. A
logo that is replaced or removed always stays under „Dateien“ (the same bytes are the same file, so it may be one the
person put there themselves); it goes only when the person takes it out there, and is then simply no logo any more.

The texts and the logo have a time each (``at``, ``logo_at``), so that two devices join them apart. Saving names what the
form was opened with (``expected``, the later of the two): a change made elsewhere since is not overwritten, and
„Rückgängig“ (the earlier values, saved again) does not undo a newer change.
"""

from __future__ import annotations

import unicodedata

from fastapi import HTTPException

from myai import project_sources as sources
from myai import project_workspace as shelf

MAX_LOGO_BYTES = 1024 * 1024
LOGO_MIMES = ('image/png', 'image/jpeg')
_REFUSED = {'Cc', 'Cf', 'Zl', 'Zp', 'Cs'}


def _logo_source(db, project, identifier):
    """The project's picture file this id names, or None (gone, or not a picture)."""
    if not identifier:
        return None
    row = sources.sources_for(db, project.id).filter_by(id=identifier, kind='file').one_or_none()
    return row if row is not None and sources.is_picture(row) else None


def read(db, project):
    """What the form and an export need: the stored look with its logo resolved (``{id, upload, name}`` or None).

    ``at`` is 0 while nothing was ever saved.
    """
    entry = shelf.look(project) or {'kopf': '', 'fuss': '', 'schrift': '', 'logo': '', 'at': 0, 'logo_at': 0}
    row = _logo_source(db, project, entry['logo'])
    logo = (
        {'id': row.id, 'upload': row.reference, 'name': row.title, 'mime': (row.attachment or {}).get('mime', '')}
        if row is not None
        else None
    )
    return {
        'kopf': entry['kopf'],
        'fuss': entry['fuss'],
        'schrift': entry['schrift'],
        'logo': logo,
        'at': shelf.look_time(entry),
    }


def _line(value, name):
    text = unicodedata.normalize('NFC', str(value or ''))
    if any(unicodedata.category(char) in _REFUSED and char not in '\t\n\r ' for char in text):
        raise HTTPException(422, f'In {name} stehen Zeichen, die sich nicht drucken lassen.')
    text = ' '.join(text.split())
    if len(text) > shelf.MAX_LINE:
        raise HTTPException(422, f'{name} darf höchstens {shelf.MAX_LINE} Zeichen haben.')
    return text


def check_logo(handler, owner, upload):
    """The values of a logo upload as a project file; HTTPException when it is no PNG or JPEG of at most 1 MB."""
    values = sources.file_values(handler, owner, upload, pictures=True)
    attachment = values['attachment']
    if attachment['mime'] not in LOGO_MIMES:
        raise HTTPException(415, 'Ein Logo ist ein PNG oder JPEG.')
    if attachment['size'] > MAX_LOGO_BYTES:
        raise HTTPException(413, 'Das Logo ist größer als 1 MB.')
    return values


def clean(data):
    """The three texts of a form, checked: ``(kopf, fuss, schrift)``."""
    kopf, fuss = _line(data.get('kopf'), 'Die Kopfzeile'), _line(data.get('fuss'), 'Die Fußzeile')
    schrift = str(data.get('schrift') or '')
    if schrift not in ('', *shelf.FONTS):
        raise HTTPException(422, 'Diese Schrift gibt es hier nicht.')
    return kopf, fuss, schrift


def save(db, project, owner, data, logo_values=None):
    """Store the look.

    ``data``: ``kopf``, ``fuss``, ``schrift``, ``upload`` (the logo's upload, None for none), ``expected`` (the time
    the form was opened with, 0 for "nothing saved yet"). ``logo_values`` are the checked values of ``upload``
    (``check_logo``), made before the write lock is taken. What did not change keeps its time.
    """
    kopf, fuss, schrift = clean(data)
    old = shelf.look(project)
    if shelf.look_time(old) != data['expected']:
        raise HTTPException(409, 'Das Aussehen wurde inzwischen geändert. Öffne es noch einmal.')
    upload = data.get('upload')
    source = None
    if upload:
        source = sources.sources_for(db, project.id).filter_by(kind='file', reference=upload).one_or_none()
        if source is None:
            source = sources.add_source(db, project, 'file', upload, logo_values)
        elif not sources.is_picture(source) or (source.attachment or {}).get('mime') not in LOGO_MIMES:
            raise HTTPException(415, 'Ein Logo ist ein PNG oder JPEG.')
    logo = source.id if source is not None else ''
    now = shelf.later({'at': shelf.look_time(old)})
    texts_same = old is not None and (old['kopf'], old['fuss'], old['schrift']) == (kopf, fuss, schrift)
    logo_same = old is not None and old['logo'] == logo
    shelf.keep_look(
        project,
        {
            'kopf': kopf,
            'fuss': fuss,
            'schrift': schrift,
            'at': old['at'] if texts_same else now,
            'logo': logo,
            'logo_at': old['logo_at'] if logo_same else now,
        },
    )
