"""Check optional native components do not prevent the actual text host."""

from pathlib import Path
import subprocess
import sys

from tests.android.import_block_probe import GROUPS, scenario

ROOT = Path(__file__).resolve().parents[1]


def test_text_host_runs_without_optional_native_extensions():
    result = scenario(list(GROUPS))
    assert result['status'] == 'passed', result
    assert result['startup_complete'] and result['shutdown_complete']


def test_missing_pillow_reports_unavailable_before_image_request(tmp_path):
    from myai.app.configuration import local_environment

    env = local_environment(tmp_path / 'data', 19876)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    code = '''
import asyncio, sys
from tests.android.import_block_probe import BlockNative
sys.meta_path.insert(0, BlockNative(['pillow'], sys.argv[1]))
from myai import role_images
async def forbidden(*a, **kw):
    raise AssertionError('model request must not happen')
role_images._response_json = forbidden
record = {'api':'openai-images','provider':'openai','model':'synthetic-model', 'base_url':'https://api.openai.com/v1','key':'synthetic-key'}
try:
    asyncio.run(role_images.generate_image('synthetic-owner', record, 'test'))
except role_images.ImageGenerationError as exc:
    assert 'Bildverarbeitung fehlt' in str(exc), str(exc)
else:
    raise AssertionError('missing image runtime should fail')
'''
    result = subprocess.run(
        [sys.executable, '-c', code, str(tmp_path / 'blocks.jsonl')],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert 'PIL._imaging' in (tmp_path / 'blocks.jsonl').read_text()


_BLOCK = '''
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in sys.argv[1].split(','):
            raise ModuleNotFoundError('Synthetic missing module: ' + fullname, name=fullname)
sys.meta_path.insert(0, Block())
'''


def _run_blocked(tmp_path, blocked, code, port):
    from myai.app.configuration import local_environment

    env = local_environment(tmp_path / 'data', port)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    result = subprocess.run(
        [sys.executable, '-c', _BLOCK + code, blocked], cwd=ROOT, env=env, capture_output=True, text=True, timeout=90
    )
    assert result.returncode == 0, result.stderr[-3000:]


def test_host_starts_without_the_pdf_library_and_pdf_ways_say_so(tmp_path):
    # The whole server module loads (the PDF routes are part of it); only opening a PDF is refused.
    code = '''
from myai.app.server import create_app
app = create_app()
from myai import pdf_fill, pdf_routes
from starlette.routing import Match
scope = {'type': 'http', 'method': 'POST', 'path': '/api/myai/pdf/' + 'a' * 32 + '.pdf/fill', 'root_path': ''}
assert any(route.matches(scope)[0] == Match.FULL for route in app.router.routes)
pdf = b'%PDF-1.4 synthetic'
for call in (
    lambda: pdf_fill.describe(pdf),
    lambda: pdf_fill.extract_text(pdf),
    lambda: pdf_fill.fill(pdf, {}, []),
):
    try:
        call()
    except pdf_fill.PdfError as error:
        assert error.status == 503 and 'lassen sich auf diesem Gerät gerade nicht öffnen' in str(error), str(error)
    else:
        raise AssertionError('a PDF cannot be opened without the PDF library')
assert pdf_routes._fail(pdf_fill.PdfError('x', 503)).status_code == 503
assert 'pypdf' not in sys.modules
'''
    _run_blocked(tmp_path, 'pypdf', code, 19878)


def test_signing_and_keeping_a_signature_need_no_image_library(tmp_path):
    code = '''
from io import BytesIO
from myai import pdf_fill, pdf_png, pdf_routes
from pypdf import PdfReader
from tools import pdf_samples
width, height = 60, 20
alpha = bytearray(width * height)
alpha[5 * width + 5 : 5 * width + 50] = b'\\xff' * 45
drawn = pdf_png.write_rgba(bytes([10, 20, 120]) * (width * height), bytes(alpha), width, height)
colour, seen, *size = pdf_fill.signature_image(drawn)
assert size == [width, height] and seen == bytes(alpha)
piece = {'type': 'signature', 'page': 0, 'x': 100, 'y': 600, 'width': 180, 'height': 60, 'image': drawn}
result, fixed = pdf_fill.fill(pdf_samples.plain_pdf(), {}, [piece])
assert fixed
page = PdfReader(BytesIO(result)).pages[0]
pictures = [item.get_object() for item in page['/Resources']['/XObject'].values()]
assert any(
    inner.get_object().get('/Subtype') == '/Image'
    for picture in pictures
    for inner in ([picture] + list((picture.get('/Resources') or {}).get('/XObject', {}).values()))
)
assert 'PIL' not in sys.modules
'''
    _run_blocked(tmp_path, 'PIL', code, 19879)


def test_service_public_exports_still_resolve(tmp_path):
    from myai.app.configuration import local_environment

    code = '''
from myai.services import SearchService, SearchResult, SearchResponse
assert all(value is not None for name, value in list(globals().items()) if name.endswith(('Service','Result','Response','Memory','Chunk')))
'''
    env = local_environment(tmp_path / 'data', 19877)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
