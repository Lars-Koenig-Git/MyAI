#!/usr/bin/env python3
"""Set up the text recognition of the photo search (RapidOCR 1.2.3) on this PC. Run by hand, never by MyAI itself.

Run it with the Python of MyAI's own environment. ``--check`` (the default) installs nothing and opens no connection:
it says whether the recognition works and how big the download would be. ``--install`` adds exactly the wheels pinned
below (pip verifies each SHA-256) and the Latin text reader (verified here, put beside the wheel's own models);
``--cache-dir`` takes all of them from a folder instead of the network. numpy, onnxruntime,
Pillow, PyYAML and six come with MyAI and are not touched.

OpenCV is installed as ``opencv-python-headless`` (the same ``cv2`` module, needs no libGL or X11). RapidOCR names
``opencv-python`` as its requirement, so that one line in its installed metadata is renamed: otherwise ``pip check``
in MyAI's setup scripts would fail on their next run.

The wheel's own text reader is for Chinese and English and misses most umlauts, „ß“ and „€“; hence the Latin one
(PP-OCRv5 by PaddlePaddle, as ONNX from RapidOCR's model collection). Its list of characters is inside the file.

Licences: RapidOCR and all PP-OCR models Apache-2.0; OpenCV Apache-2.0 (its wheel bundles FFmpeg, LGPL-2.1,
and further libraries, see ``cv2/LICENSE-3RD-PARTY.txt``); pyclipper MIT (Clipper: BSL-1.0); Shapely BSD-3-Clause
(bundles GEOS, LGPL-2.1).
"""

import argparse
import hashlib
import importlib
from importlib import metadata
import importlib.util
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# The only two PC environments MyAI is set up in (setup_myai_linux.sh, setup_myai_windows.cmd).
PLATFORMS = {('linux', 'x86_64', (3, 13)): 'linux', ('win32', 'amd64', (3, 14)): 'windows'}
# (distribution, version, {platform: (download bytes, unpacked bytes, SHA-256 of the wheel)})
_RAPIDOCR = (12_326_259, 13_767_636, 'c707d3a6eb72d13119afe9602d3cc36d8b2a4a4d74e9575cf1b0e67ed6a27819')
PACKAGES = (
    ('rapidocr_onnxruntime', '1.2.3', {'linux': _RAPIDOCR, 'windows': _RAPIDOCR}),
    (
        'opencv-python-headless',
        '4.14.0.94',
        {
            'linux': (57_534_165, 160_247_414, '5e02669eac0ba67b2a22d7245af1e8ee1a2ef1185ee526a063d8f0555224bd52'),
            'windows': (41_028_030, 115_941_993, 'cbed65415b8f6a9541c705afe3e64795840524d0ff3bc58f507826284a1dc64b'),
        },
    ),
    (
        'pyclipper',
        '1.4.0',
        {
            'linux': (972_142, 3_548_911, '14c8bdb5a72004b721c4e6f448d2c2262d74a7f0c9e3076aeff41e564a92389f'),
            'windows': (106_782, 236_892, '6c317e182590c88ec0194149995e3d71a979cfef3b246383f4e035f9d4a11826'),
        },
    ),
    (
        'shapely',
        '2.2.0',
        {
            'linux': (2_299_018, 7_776_736, 'f340e7f99aaee3df5acd6b247cddf723051a7c93d1e1ef09025b80d84e4c0ded'),
            'windows': (1_843_568, 5_316_670, '48dd1d961391f314ab7fa8812c86ca2a727bee2bdca1478730eacaea007da18e'),
        },
    ),
)
LATIN_NAME = 'latin_PP-OCRv5_rec_mobile.onnx'
LATIN_URL = f'https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/{LATIN_NAME}'
_LATIN = (7_904_513, 7_904_513, 'b20bd37c168a570f583afbc8cd7925603890efbcdc000a59e22c269d160b5f5a')
LATIN = (LATIN_NAME, 'v3.10.0', {'linux': _LATIN, 'windows': _LATIN})
# The model files in use, under the names myai.photos.ocr looks for: two from the RapidOCR wheel and the Latin one.
MODELS = {
    'ch_PP-OCRv3_det_infer.onnx': '3439588c030faea393a54515f51e983d8e155b19a2e8aba7891934c1cf0de526',
    'ch_ppocr_mobile_v2.0_cls_infer.onnx': 'e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c',
    LATIN_NAME: _LATIN[2],
}
FROM_MYAI = ('numpy', 'onnxruntime', 'PIL', 'yaml', 'six')
CHECK_WORDS = ('Überweisung', 'für', 'Öl', 'große', 'Äpfel', '5 €')
# These bring their own ``cv2`` and would overwrite, or be overwritten by, the headless one.
OTHER_OPENCV = ('opencv-python', 'opencv-contrib-python', 'opencv-contrib-python-headless')
RESERVE = 500_000_000


class Problem(RuntimeError):
    """Why the text recognition cannot be set up or does not work, in words for the person."""


def platform_key():
    if os.environ.get('MYAI_RUNTIME') == 'android' or sys.platform == 'android':
        raise Problem('Die Texterkennung wird nur auf dem PC eingerichtet, nicht auf dem Handy.')
    key = PLATFORMS.get((sys.platform, platform.machine().lower(), sys.version_info[:2]))
    if key is None:
        raise Problem(
            'Geprüft sind nur Linux x86_64 mit Python 3.13 und Windows x64 mit Python 3.14; hier läuft '
            f'{sys.platform} {platform.machine()} mit Python {sys.version_info[0]}.{sys.version_info[1]}.'
        )
    return key


def installed(distribution):
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


def model_directory():
    spec = importlib.util.find_spec('rapidocr_onnxruntime')
    return Path(spec.origin).parent / 'models' if spec and spec.origin else None


def wrong_models(directory):
    """The model files that are missing or not the pinned ones."""
    wrong = []
    for name, sha256 in MODELS.items():
        path = directory / name if directory else None
        if path is None or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            wrong.append(name)
    return wrong


def pending():
    """What is not there as pinned: (packages for pip, [LATIN] or []). RapidOCR also counts when one of the models
    from its wheel is not right."""
    wrong = wrong_models(model_directory())
    own = [name for name in wrong if name != LATIN_NAME]
    packages = [
        (name, version, files)
        for name, version, files in PACKAGES
        if installed(name) != version or (name == 'rapidocr_onnxruntime' and own)
    ]
    return packages, [LATIN] if LATIN_NAME in wrong else []


def sizes(packages, key):
    """Lines that say what would be downloaded and how much room it takes."""

    def row(label, download, unpacked):
        return f'  {label}: Download {download / 1e6:.1f} MB ({download:,} Byte), entpackt {unpacked / 1e6:.1f} MB'

    lines = [row(f'{name} {version}', *files[key][:2]) for name, version, files in packages]
    total = [sum(files[key][index] for _, _, files in packages) for index in (0, 1)]
    return [*lines, row('zusammen', *total)]


def rename_opencv_requirement():
    """RapidOCR asks for ``opencv-python``; what is installed is its headless twin."""
    files = metadata.distribution('rapidocr_onnxruntime').files or []
    path = Path(next(file for file in files if file.name == 'METADATA').locate())
    text = path.read_text(encoding='utf-8')
    renamed = text.replace('Requires-Dist: opencv-python (', 'Requires-Dist: opencv-python-headless (')
    if renamed != text:
        path.write_text(renamed, encoding='utf-8')


def require_room(packages, key):
    download = sum(files[key][0] for _, _, files in packages)
    unpacked = sum(files[key][1] for _, _, files in packages)
    for folder, needed in ((sysconfig.get_paths()['purelib'], unpacked), (tempfile.gettempdir(), download)):
        free = shutil.disk_usage(folder).free
        if free < needed + RESERVE:
            raise Problem(
                f'Zu wenig Platz unter {folder}: frei {free / 1e6:.0f} MB, nötig {(needed + RESERVE) / 1e6:.0f} MB.'
            )


def fetch_latin(directory, cache=None):
    """Puts the Latin text reader (from the network or the cache folder) into directory, only when it is the pinned one."""
    size, _, sha256 = _LATIN
    try:
        if cache:
            data = (cache / LATIN_NAME).read_bytes()
        else:
            with urllib.request.urlopen(LATIN_URL, timeout=120) as response:
                data = response.read(size + 1)
    except OSError as error:
        raise Problem(f'{LATIN_NAME} ließ sich nicht holen ({error}).') from None
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise Problem(f'{LATIN_NAME} stimmt nicht mit dem geprüften Stand überein.')
    with tempfile.TemporaryDirectory(prefix='myai-ocr-', dir=directory) as scratch:
        part = Path(scratch) / LATIN_NAME
        part.write_bytes(data)
        part.replace(directory / LATIN_NAME)


def install(key, cache=None):
    if sys.prefix == sys.base_prefix:
        raise Problem('Bitte mit dem Python aus MyAIs eigener Umgebung starten, nicht mit dem des Systems.')
    missing = [name for name in FROM_MYAI if importlib.util.find_spec(name) is None]
    if missing:
        raise Problem('Zuerst MyAI einrichten; es fehlt: ' + ', '.join(missing))
    other = [name for name in OTHER_OPENCV if installed(name)]
    if other:
        raise Problem(
            'Hier ist schon ein anderes OpenCV installiert. Erst entfernen: '
            f'"{sys.executable}" -m pip uninstall {" ".join(other)}'
        )
    packages, latin = pending()
    if packages or latin:
        require_room([*packages, *latin], key)
        print('Wird eingerichtet:', *sizes([*packages, *latin], key), sep='\n', flush=True)
    if packages:
        source = ['--no-index', '--find-links', str(cache)] if cache else ['--index-url', 'https://pypi.org/simple']
        with tempfile.TemporaryDirectory(prefix='myai-ocr-') as scratch:
            requirements = Path(scratch) / 'requirements.txt'
            requirements.write_text(
                ''.join(f'{name}=={version} --hash=sha256:{files[key][2]}\n' for name, version, files in packages)
            )
            command = [sys.executable, '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check']
            command += ['--no-cache-dir', '--no-compile', '--only-binary=:all:', '--no-deps', '--require-hashes']
            command += ['--force-reinstall', *source, '-r', str(requirements)]
            if subprocess.run(command).returncode != 0:
                raise Problem('Die Pakete ließen sich nicht geprüft installieren (Ausgabe oben).')
        importlib.invalidate_caches()
    rename_opencv_requirement()
    if latin:
        fetch_latin(model_directory(), cache)


def check():
    """Proves that the recognition works here: versions, model files, each model loads, and one synthetic picture
    is read by MyAI's own function."""
    wrong = [f'{name} {version}' for name, version, _ in PACKAGES if installed(name) != version]
    if wrong:
        raise Problem('Nicht eingerichtet, es fehlt: ' + ', '.join(wrong))
    directory = model_directory()
    broken = wrong_models(directory)
    if broken:
        raise Problem('Modelldateien fehlen oder stimmen nicht: ' + ', '.join(broken))
    try:
        import onnxruntime
        from PIL import Image, ImageDraw, ImageFont

        from myai.photos import ocr

        for name in MODELS:
            onnxruntime.InferenceSession(str(directory / name), providers=['CPUExecutionProvider'])
        picture = Image.new('RGB', (700, 120), 'white')
        # Pillow's built-in font has no umlauts.
        font = ImageFont.truetype(ROOT / 'myai/web/fonts/Inter-Regular.woff2', 24)
        ImageDraw.Draw(picture).text((20, 40), ' '.join(CHECK_WORDS), font=font, fill='black')
        text = ocr.extract_text(picture)
    except Exception as error:
        raise Problem(f'Die Texterkennung lässt sich nicht starten ({type(error).__name__}: {error}).') from None
    # Words, not the whole line: the text finder may cut a line in two and read a letter at the cut twice.
    if not all(word in text for word in CHECK_WORDS):
        raise Problem(f'Die Texterkennung liest das Prüfbild falsch: {text!r}')
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='only look and show the sizes (default)')
    mode.add_argument(
        '--install', action='store_true', help='install the pinned wheels and the Latin model, then check'
    )
    parser.add_argument('--cache-dir', type=Path, help='with --install: folder with the pinned files, no download')
    args = parser.parse_args(argv)
    try:
        key = platform_key()
        if args.install:
            install(key, args.cache_dir.resolve() if args.cache_dir else None)
        elif missing := [part for parts in pending() for part in parts]:
            print('Noch einzurichten (mit --install):', *sizes(missing, key), sep='\n')
        text = check()
    except Problem as problem:
        raise SystemExit(f'Texterkennung: {problem}') from None
    print(f'Texterkennung ist eingerichtet und geprüft. Prüfbild gelesen: {text!r}')


if __name__ == '__main__':
    main()
