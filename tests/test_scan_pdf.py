"""Kamera 1: scanned pages, clean chat pictures, scans for the model, models without pictures (synthetic data)."""

import asyncio
import builtins
from io import BytesIO
import json

import pytest
from PIL import Image
from pypdf import PdfReader

from test_context_sources import add_upload, setup_sources  # noqa: F401  synthetic uploads and database
from test_document_images import _exif, _picture
from test_pdf_routes import ALICE, OTHER_SITE, database, pdfs  # noqa: F401  routes behind MyAI's boundary
from myai import context_sources, phone_model, scan_pdf
from myai.engine import llm_core


def _without_pillow(monkeypatch):
    real_import = builtins.__import__

    def no_pillow(name, *args, **kwargs):
        if name == 'PIL' or name.startswith('PIL.'):
            raise ImportError('Pillow is not packaged on Android')
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', no_pillow)


def _photo(size=(60, 80), colour=(30, 120, 200)):
    image = Image.new('RGB', size, colour)
    output = BytesIO()
    image.save(output, 'JPEG', exif=_exif(), quality=90)
    return output.getvalue()


def _no_place(data):
    with Image.open(BytesIO(data)) as image:
        exif = image.getexif()
        return not exif.get_ifd(0x8825) and 0x010F not in exif and b'Fiktive Kamera' not in data


# ---------------------------------------------------------------------------
# Pages into one PDF


def test_pages_become_one_pdf_without_place_data_and_without_pillow():
    pages = [_photo(), _photo((120, 60))]
    with pytest.MonkeyPatch.context() as patch:
        _without_pillow(patch)
        pdf = scan_pdf.build_pdf(pages, 'Scan 7.12.2026 14.05')
    reader = PdfReader(BytesIO(pdf))
    assert len(reader.pages) == 2 and reader.metadata.title == 'Scan 7.12.2026 14.05'
    upright, lying = (page.mediabox for page in reader.pages)
    assert float(upright.width) < float(upright.height) <= 842 and float(lying.width) > float(lying.height)
    pictures = scan_pdf.page_pictures(reader)
    assert len(pictures) == 2 and all(_no_place(picture) for picture in pictures)
    # Still the photo: the JPEG data is put in as it is, not decoded and written anew.
    assert Image.open(BytesIO(pictures[0])).size == (60, 80)


def test_a_turned_photo_turns_its_page():
    with Image.new('RGB', (40, 30), (0, 0, 0)) as image:
        exif = Image.Exif()
        exif[0x0112] = 6
        output = BytesIO()
        image.save(output, 'JPEG', exif=exif.tobytes())
    page = PdfReader(BytesIO(scan_pdf.build_pdf([output.getvalue()]))).pages[0]
    assert page.get('/Rotate') == 90


@pytest.mark.parametrize(
    ('pages', 'message'),
    [
        ([], scan_pdf.NO_PAGES),
        ([b''], scan_pdf.NOT_A_PAGE),
        ([b'\xff\xd8\xff kein Bild'], scan_pdf.NOT_A_PAGE),
        ([_picture('PNG')], scan_pdf.NOT_A_PAGE),
        ([b'\xff\xd8\xff' + b'\x00' * scan_pdf.MAX_PAGE_BYTES], scan_pdf.PAGE_TOO_BIG),
        ([b'x'] * (scan_pdf.MAX_PAGES + 1), scan_pdf.TOO_MANY),
    ],
)
def test_what_is_not_a_page_is_refused_in_plain_german(pages, message):
    with pytest.raises(scan_pdf.ScanError, match=message):
        scan_pdf.build_pdf(pages)


def test_a_scan_larger_than_an_attachment_may_be_is_refused(monkeypatch):
    monkeypatch.setattr(scan_pdf, 'MAX_PDF_BYTES', 2000)
    with pytest.raises(scan_pdf.ScanError, match='größer als 10 MB'):
        scan_pdf.build_pdf([_photo()] * 3)


def test_the_model_gets_at_most_ten_cleaned_pages_and_nothing_from_a_text_pdf():
    from tools import pdf_samples

    reader = PdfReader(BytesIO(scan_pdf.build_pdf([_photo()] * 12)))
    assert len(scan_pdf.page_pictures(reader)) == scan_pdf.MAX_MODEL_PAGES
    assert len(scan_pdf.page_pictures(reader, budget=1)) == 0
    assert scan_pdf.page_pictures(PdfReader(BytesIO(pdf_samples.plain_pdf(pages=2)))) == []


# ---------------------------------------------------------------------------
# The route


def _scan(pdfs, pages, headers=ALICE, title='Mein Brief'):
    files = [('pages', (f'seite-{n}.jpg', data, 'image/jpeg')) for n, data in enumerate(pages)]
    return pdfs.client.post('/api/myai/scan', headers=headers, files=files, data={'title': title})


def test_the_scan_route_hands_back_a_pdf_and_stores_nothing(pdfs):
    response = _scan(pdfs, [_photo(), _photo()])
    assert response.status_code == 200, response.text
    assert (
        response.headers['content-type'] == 'application/pdf'
        and 'Mein%20Brief.pdf' in response.headers['content-disposition']
    )
    assert len(PdfReader(BytesIO(response.content)).pages) == 2
    assert not (pdfs.root / 'uploads' / 'uploads.json').exists()
    # Kept as a document through the usual import: a scan has no text, the import still works.
    stored = pdfs.client.post(
        '/api/documents/import-pdf',
        headers=ALICE,
        files={'file': ('Mein Brief.pdf', response.content, 'application/pdf')},
    )
    assert stored.status_code == 200, stored.text
    assert stored.json()['title'] == 'Mein Brief'


def test_the_scan_route_refuses_strangers_other_sites_and_broken_pages_never_with_500(pdfs):
    assert _scan(pdfs, [_photo()], headers={}).status_code == 401
    assert _scan(pdfs, [_photo()], headers={**ALICE, **OTHER_SITE}).status_code == 403
    broken = _scan(pdfs, [b'\xff\xd8\xff kaputt'])
    assert broken.status_code == 422 and broken.json()['detail'] == scan_pdf.NOT_A_PAGE
    many = _scan(pdfs, [_photo((8, 8))] * (scan_pdf.MAX_PAGES + 1))
    assert many.status_code == 400 and many.json()['detail'] == scan_pdf.TOO_MANY
    empty = pdfs.client.post('/api/myai/scan', headers=ALICE, data={'title': 'leer'})
    assert empty.status_code == 400 and empty.json()['detail'] == scan_pdf.NO_PAGES


# ---------------------------------------------------------------------------
# Every picture in the chat loses place and camera data


def _upload(pdfs, name, data, mime):
    return pdfs.client.post(
        '/api/upload', headers=ALICE, files=[('files', (name, data, mime))], data={'chat_context': 'myai'}
    )


def test_a_chat_photo_is_stored_without_place_data_and_animations_stay(pdfs):
    data = _photo()
    with pytest.MonkeyPatch.context() as patch:
        _without_pillow(patch)
        photo = _upload(pdfs, 'urlaub.jpeg', data, 'image/jpeg')
    assert photo.status_code == 200, photo.text
    item = photo.json()['files'][0]
    assert item['name'] == 'urlaub.jpg'
    response = pdfs.client.get(f'/api/upload/{item["id"]}', headers=ALICE)
    assert response.status_code == 200, (response.status_code, response.content[:200])
    stored = response.content
    assert _no_place(stored)
    frames = [Image.new('RGB', (10, 10), colour) for colour in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    output = BytesIO()
    frames[0].save(output, 'GIF', save_all=True, append_images=frames[1:], duration=100, loop=0, comment=b'Ort: Berlin')
    gif = _upload(pdfs, 'winken.gif', output.getvalue(), 'image/gif')
    assert gif.status_code == 200, gif.text
    stored = pdfs.client.get(f'/api/upload/{gif.json()["files"][0]["id"]}', headers=ALICE).content
    assert b'Berlin' not in stored and Image.open(BytesIO(stored)).n_frames == 3


def test_a_broken_chat_picture_is_refused_in_german_and_not_stored(pdfs):
    response = _upload(pdfs, 'kaputt.png', b'\x89PNG\r\n\x1a\nkaputt', 'image/png')
    assert response.status_code == 415 and 'kaputt.png' in response.json()['detail']
    assert 'Bild' in response.json()['detail']
    assert not (pdfs.root / 'uploads' / 'uploads.json').exists()


# ---------------------------------------------------------------------------
# A scan in the chat, and models that cannot see pictures


def test_a_scanned_pdf_reaches_the_model_as_page_pictures(setup_sources):  # noqa: F811
    handler = setup_sources
    scan_id = 'e' * 32 + '.pdf'
    add_upload(handler, scan_id, 'alice', 'Brief.pdf', 'application/pdf', scan_pdf.build_pdf([_photo(), _photo()]))
    result = context_sources.resolve_sources('alice', {}, 'sa', [scan_id], upload_handler=handler)
    assert [block['type'] for block in result['content_blocks']] == ['image_url', 'image_url']
    assert result['content_blocks'][0]['image_url']['url'].startswith('data:image/jpeg;base64,')
    assert '2 Seite(n) folgen als Bilder' in str(result['messages'])


def test_a_text_pdf_past_the_text_budget_stays_text_and_is_never_taken_for_a_scan(setup_sources, monkeypatch):  # noqa: F811
    from tools import pdf_samples

    handler = setup_sources
    text_id = 'f' * 32 + '.pdf'
    add_upload(handler, text_id, 'alice', 'Brief.pdf', 'application/pdf', pdf_samples.plain_pdf(pages=2))
    monkeypatch.setattr(context_sources, 'MAX_INLINE_ATTACHMENT_CHARS', 0)  # earlier sources used it all up

    def no_scan(*args, **kwargs):
        raise AssertionError('a PDF with text is no scan')

    monkeypatch.setattr(context_sources, 'page_pictures', no_scan)
    result = context_sources.resolve_sources('alice', {}, 'sa', [text_id], upload_handler=handler)
    assert result['content_blocks'] == [] and result['receipt'][-1]['truncated'] is True


def test_the_phone_model_says_it_cannot_read_pictures():
    messages = [
        {'role': 'user', 'content': 'Vorher'},
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'Was steht da?'},
                {'type': 'image_url', 'image_url': {'url': 'data:'}},
            ],
        },
    ]
    assert phone_model.has_images(messages) and not phone_model.has_images(messages[:1])

    async def run():
        return [
            chunk
            async for chunk in phone_model.stream('alice', 'x', messages, max_tokens=64, user_message='Was steht da?')
        ]

    chunks = asyncio.run(run())
    assert json.loads(chunks[0][6:])['delta'] == context_sources.NO_IMAGES and chunks[-1] == 'data: [DONE]\n\n'
    assert context_sources.NO_IMAGES.startswith('Dieses Modell kann keine Bilder lesen.')


def test_a_provider_refusing_pictures_is_said_in_one_plain_sentence():
    import myai.assistant as assistant

    with_picture = {'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:'}}]}]}
    ollama = {'messages': [{'role': 'user', 'content': 'x', 'images': ['abc']}]}
    refused = '{"error": {"message": "This model does not support image input"}}'
    assert llm_core._images_refused(400, refused, with_picture)
    assert llm_core._images_refused(500, '{"error":"model does not support vision"}', ollama)
    assert llm_core._images_refused(404, 'No endpoints found that support image input', with_picture)
    assert not llm_core._images_refused(400, refused, {'messages': [{'role': 'user', 'content': 'nur Text'}]})
    assert not llm_core._images_refused(401, refused, with_picture)
    assert not llm_core._images_refused(400, '{"error": "bad request"}', with_picture)
    assert assistant._safe_model_error({'status': 400, 'code': 'images_not_supported'}) == context_sources.NO_IMAGES


def test_the_scan_route_passes_the_boundary_and_has_its_own_upload_budget():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "'/api/myai/scan'" in (root / 'myai/app/boundary.py').read_text()
    assert '"/api/myai/scan": 20 * 4 * 1024 * 1024' in (root / 'myai/app/multipart.py').read_text()
    assert scan_pdf.MAX_PAGES * scan_pdf.MAX_PAGE_BYTES == 20 * 4 * 1024 * 1024
