"""Paket 16b: ein Bild als Datei eines Vorhabens (Anzeigen der Nachbarschaft): ohne Text, nie für das Modell, nur in einem
Vorhaben eines Add-ons. Nur synthetische Daten."""

import base64
from io import BytesIO

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from myai import project_sheet, project_sources as sources
from myai.base.database import Project, ProjectSource
from myai.engine.upload_handler import UploadHandler
from test_backup_archive import appdb  # noqa: F401

PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)


@pytest.fixture
def handler(tmp_path):
    found = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    found.file_detector = None
    return found


def _upload(handler, data=PNG, name='bild.png'):
    return handler.save_upload(UploadFile(BytesIO(data), filename=name), '127.0.0.1', owner='alice')['id']


def test_a_picture_is_a_file_without_text_only_where_a_vorhaben_asks_for_it(handler):
    ident = _upload(handler)
    with pytest.raises(HTTPException) as refused:  # ein gewöhnliches Projekt nimmt weiter nur Text, PDF und Office
        sources.file_values(handler, 'alice', ident)
    assert refused.value.status_code == 415
    werte = sources.file_values(handler, 'alice', ident, pictures=True)
    assert (werte['title'], werte['content'], werte['truncated']) == ('bild.png', '', False)
    assert werte['attachment']['mime'] == 'image/png' and werte['attachment']['attachment_id'] == ident
    # Ein fremdes Bild gibt es für diese Person nicht.
    with pytest.raises(HTTPException) as fremd:
        sources.file_values(handler, 'bob', ident, pictures=True)
    assert fremd.value.status_code == 404
    # Etwas, das kein Bildtyp ist, bleibt auch im Vorhaben abgelehnt.
    zip_id = _upload(handler, b'PK\x03\x04synthetic', 'a.zip')
    with pytest.raises(HTTPException):
        sources.file_values(handler, 'alice', zip_id, pictures=True)


def test_a_picture_row_must_have_no_text_and_a_text_file_still_needs_text(handler):
    werte = sources.file_values(handler, 'alice', _upload(handler), pictures=True)
    zeile = {'id': 'bild', 'kind': 'file', 'reference': werte['attachment']['attachment_id'], **werte}
    assert sources.normalize_source(zeile)['content'] == ''
    for kaputt in ({'content': 'Text'}, {'truncated': True}):
        with pytest.raises(ValueError):
            sources.normalize_source({**zeile, **kaputt})
    text = {**zeile, 'attachment': {**werte['attachment'], 'mime': 'text/plain', 'name': 'a.txt'}, 'title': 'a.txt'}
    with pytest.raises(ValueError):
        sources.normalize_source(text)  # ein Textfile ohne Text bleibt ungültig


def test_a_picture_never_goes_to_the_model_and_cannot_be_set_to_always(appdb, handler):  # noqa: F811
    ident = _upload(handler)
    werte = sources.file_values(handler, 'alice', ident, pictures=True)
    appdb.add(Project(id='cafe', owner='alice', name='Café', package_id='beispiel'))
    appdb.flush()
    appdb.add(ProjectSource(id='bild', project_id='cafe', kind='file', reference=ident, **werte))
    appdb.commit()
    project = appdb.get(Project, 'cafe')
    assert project_sheet.modes(appdb, 'alice', project) == {'bild': {'always': False, 'short': False}}
    assert project_sheet.always_messages(appdb, 'alice', project)[0] == []
    with pytest.raises(HTTPException) as immer:
        project_sheet.set_mode(appdb, 'alice', project, 'bild', True)
    assert immer.value.status_code == 409
    for frage in ('Zeig mir die Projektdateien', 'Was steht auf dem Bild png?'):
        assert sources.project_context(appdb, project, 'alice', None, frage, False) == ([], [])


def test_a_picture_is_judged_by_its_bytes_not_by_its_name(handler):
    echt = _upload(handler)
    falsch = _upload(handler, b'Das ist kein Bild.', 'anzeige.png')
    umbenannt = _upload(handler, PNG, 'anzeige.jpg')  # ein PNG mit der Endung eines JPEG: der Inhalt zählt
    assert sources.file_values(handler, 'alice', echt, pictures=True)['attachment']['mime'] == 'image/png'
    assert sources.file_values(handler, 'alice', umbenannt, pictures=True)['attachment']['mime'] == 'image/png'
    with pytest.raises(HTTPException) as refused:
        sources.file_values(handler, 'alice', falsch, pictures=True)
    assert refused.value.status_code == 415 and 'kein Bild' in refused.value.detail
    # Ohne das Merkmal des Bildwegs sagt die Meldung, was gemeint ist.
    with pytest.raises(HTTPException) as photo:
        sources.file_values(handler, 'alice', echt)
    assert photo.value.status_code == 415 and 'Fotos lassen sich hier nicht ablegen' in photo.value.detail
