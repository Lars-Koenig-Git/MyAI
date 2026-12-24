"""One fixed local speech process per trusted voice operation, never a shell."""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from myai.app.configuration import (
    DESKTOP_VOICE_MODELS,
    ROOT,
    desktop_install_root,
    desktop_voice_assets,
    require_demo_environment,
)


def windows_whisper_manifest():
    return json.loads((ROOT / 'docs/voice-windows.json').read_text(encoding='utf-8'))


def linux_avx2_supported(cpuinfo=Path('/proc/cpuinfo')):
    required = {'sse4_2', 'avx', 'avx2', 'bmi2', 'fma', 'f16c'}
    try:
        flags = [
            set(values.split())
            for key, _, values in (line.partition(':') for line in cpuinfo.read_text().splitlines())
            if key.strip() == 'flags'
        ]
    except OSError:
        return False
    return bool(flags) and all(required <= cpu for cpu in flags)


MANAGED = desktop_install_root() is not None
ASSETS = desktop_voice_assets()
WINDOWS_WHISPER_DIR = ASSETS / (
    'windows-x64-' + windows_whisper_manifest()['asset']['sha256'][:24]
    if MANAGED and os.name == 'nt'
    else 'windows-x64'
)
LINUX_BASELINE = ROOT / 'speech-binaries/whisper-cli-linux-x64'
LINUX_AVX2 = LINUX_BASELINE.with_name('whisper-cli-linux-x64-avx2')
LINUX_WHISPER = LINUX_BASELINE if MANAGED else ASSETS / 'cli/whisper-cli'
if MANAGED and sys.platform == 'linux' and LINUX_AVX2.is_file() and linux_avx2_supported():
    LINUX_WHISPER = LINUX_AVX2
LINUX_WHISPER_ENV = {'PATH': '/usr/bin:/bin'}
LINUX_WHISPER_DECODING = ('-bs', '1', '-bo', '1')
if not MANAGED:
    LINUX_WHISPER_ENV['LD_LIBRARY_PATH'] = str(ASSETS / 'cli')
WINDOWS_WHISPER_WORKER = ROOT / 'myai/app/whisper_windows_worker.py'
WHISPER_MODEL = ASSETS / 'ggml-small-q5_1.bin'
SPEECH_LANGUAGES = ('de', 'en', 'auto')
SHORT_AUDIO_CONTEXT = 768
# Whisper reads at most half of its text window (224 tokens) as a hint. This many characters stay safely below.
MAX_PROMPT_CHARS = 500
PIPER_WORKER = ROOT / 'myai/app/piper_worker.py'
PIPER_MODEL = ASSETS / 'piper/model/de_DE-thorsten-high.onnx'
_scope = ContextVar('myai_voice_execution', default=None)
_verified = {}


def windows_piper_command():
    return [sys.executable, '-I', '-B', str(PIPER_WORKER), '--wav-stdout']


def windows_piper_live_command(voice=None):
    # Kill the interpreter that actually runs Piper. Windows venv launchers
    # spawn a second process, so give the base interpreter the venv packages.
    site_packages = Path(sys.prefix) / 'Lib' / 'site-packages'
    chosen = ['--voice', voice] if voice else []
    return [sys._base_executable, '-I', '-B', str(PIPER_WORKER), '--serve', *chosen, str(site_packages)]


def _verify_choice(voice):
    from myai.app.voice_choices import verify

    verify(voice)


def _choices():
    from myai.app.voice_choices import downloadable

    return downloadable()


def windows_voice_environment():
    return {name: os.environ[name] for name in ('SYSTEMROOT', 'WINDIR') if name in os.environ}


def windows_whisper_command(threads):
    # The worker needs only the standard library. Start the base executable
    # directly so cancelling terminates Whisper itself, not a venv redirector.
    return [sys._base_executable, '-I', '-B', str(WINDOWS_WHISPER_WORKER), str(threads)]


def installed_voice_paths():
    paths = {ASSETS, ASSETS / 'piper', ASSETS / 'piper/model', *(ASSETS / name for name in DESKTOP_VOICE_MODELS)}
    if os.name == 'nt':
        paths.add(WINDOWS_WHISPER_DIR)
        paths.update(WINDOWS_WHISPER_DIR / row['name'] for row in windows_whisper_manifest()['files'])
    return paths


def linux_whisper_ready():
    if not LINUX_WHISPER.is_file() or not os.access(LINUX_WHISPER, os.X_OK):
        return False
    if MANAGED:
        try:
            host = os.confstr('CS_GNU_LIBC_VERSION').split()[-1]
            minimum = voice_asset_pin(LINUX_WHISPER)['glibc']
            return tuple(map(int, host.split('.'))) >= tuple(map(int, minimum.split('.')))
        except (AttributeError, OSError, ValueError):
            return False
    return True


def verify_windows_whisper(directory=WINDOWS_WHISPER_DIR, *, content=True):
    rows = windows_whisper_manifest()['files']
    if directory.resolve() != directory or {path.name for path in directory.iterdir()} != {row['name'] for row in rows}:
        raise OSError('Windows-Whisper-Dateibestand stimmt nicht mit dem geprüften Stand überein')
    for row in rows:
        path = directory / row['name']
        stat = path.stat()
        if path.is_symlink() or not path.is_file() or stat.st_size != row['bytes']:
            raise OSError('Windows-Whisper-Datei fehlt oder hat eine abweichende Größe')
        key = (stat.st_mtime_ns, stat.st_size, row['sha256'])
        if content and _verified.get(path) != key:
            with path.open('rb') as binary:
                if hashlib.file_digest(binary, 'sha256').hexdigest() != row['sha256']:
                    raise OSError('Windows-Whisper-Datei stimmt nicht mit dem geprüften Stand überein')
            _verified[path] = key


def whisper_threads():
    """Bound local CPU use to the measured eight-thread candidate."""
    try:
        available = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        available = os.cpu_count() or 4
    return max(1, min(8, available))


def valid_prompt(value):
    """A recognition hint: one short line of printable text, nothing else may reach the process."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_PROMPT_CHARS
        and value == value.strip()
        and all(character.isprintable() for character in value)
    )


def whisper_audio_context(frames):
    # Keep the full window when an utterance extends beyond the short probes.
    return SHORT_AUDIO_CONTEXT if frames <= 5 * 16000 else 0


@contextmanager
def voice_execution():
    access = {'active': True, 'used': False}
    token = _scope.set(access)
    try:
        yield
    finally:
        access['active'] = False
        _scope.reset(token)


def _verify(path):
    if path.resolve() != path:
        raise PermissionError('Die lokale Sprachdatei ist verlinkt')
    metadata = path.stat()
    key = (metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_size, metadata.st_ino)
    if _verified.get(path) == key:
        return
    pin = voice_asset_pin(path)
    with path.open('rb') as binary:
        if metadata.st_size != pin['bytes'] or hashlib.file_digest(binary, 'sha256').hexdigest() != pin['sha256']:
            raise PermissionError('Lokale Sprachdatei stimmt nicht mit dem geprüften Stand überein')
    _verified[path] = key


def voice_asset_pin(path):
    if MANAGED and path == LINUX_WHISPER:
        key = 'avx2_binary' if path == LINUX_AVX2 else 'binary'
        return json.loads((ROOT / 'docs/voice-linux.json').read_text())[key]
    pins = json.loads((ROOT / 'docs/voice-runtime.json').read_text())['files']
    return next(row for row in pins if ASSETS / row['path'] == path)


def _verify_piper(interpreter):
    manifest = json.loads((ROOT / 'docs/voice-runtime.json').read_text())
    config = manifest['piper']
    if MANAGED:
        if Path(sys.prefix).resolve() != ROOT / '.venv':
            raise PermissionError('Nur die Python-Umgebung der installierten MyAI-Version ist erlaubt')
        _verify(PIPER_MODEL)
        _verify(PIPER_MODEL.with_suffix('.onnx.json'))
        return
    if hashlib.sha256(interpreter.read_bytes()).hexdigest() != config['python_sha256']:
        raise PermissionError('Piper-Laufzeit stimmt nicht mit dem geprüften Stand überein')
    rows = [row for row in manifest['files'] if row['path'].startswith('piper/')]
    expected = {row['path'] for row in rows}
    actual = {p.relative_to(ASSETS).as_posix() for p in (ASSETS / 'piper').rglob('*') if p.is_file()}
    if not rows or actual != expected:
        raise PermissionError('Piper-Dateibestand stimmt nicht mit dem geprüften Stand überein')
    for row in rows:
        path = ASSETS / row['path']
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        if _verified.get(path) != key:
            if hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
                raise PermissionError('Piper-Datei stimmt nicht mit dem geprüften Stand überein')
            _verified[path] = key


def audit_voice_process(args):
    access = _scope.get()
    if not access or not access['active'] or access['used']:
        raise PermissionError('Kein lokaler Sprachauftrag aktiv')
    executable, argv, cwd, env = args
    if os.name == 'nt':
        if env != windows_voice_environment():
            raise PermissionError('Ungültige Windows-Sprachumgebung')
        require_demo_environment()
        # The fixed Whisper script validates its DLL and model itself; its
        # process can be stopped during I/O.
        whisper = (
            executable == sys._base_executable
            and cwd == str(WINDOWS_WHISPER_DIR)
            and any(argv == subprocess.list2cmdline(windows_whisper_command(threads)) for threads in range(1, 9))
        )
        chosen = None
        if cwd is None and executable == sys._base_executable:
            chosen = next(
                (voice for voice in _choices() if argv == subprocess.list2cmdline(windows_piper_live_command(voice))),
                None,
            )
        piper = cwd is None and (
            (executable == sys.executable and argv == subprocess.list2cmdline(windows_piper_command()))
            or (executable == sys._base_executable and argv == subprocess.list2cmdline(windows_piper_live_command()))
            or chosen is not None
        )
        if not (whisper or piper):
            raise PermissionError('Nur die geprüfte lokale Windows-Sprachlaufzeit ist erlaubt')
        if piper:
            _verify(PIPER_MODEL)
            _verify(PIPER_MODEL.with_suffix('.onnx.json'))
            if chosen is not None:
                _verify_choice(chosen)
        access['used'] = True
        return
    if not isinstance(argv, (list, tuple)) or not argv or not isinstance(env, dict):
        raise PermissionError('Ungültiger Sprachprozess')
    whisper = LINUX_WHISPER
    espeak = ASSETS / 'tts/usr/bin/espeak-ng'
    piper = sys.executable
    allowed = (str(whisper), piper) if MANAGED else (str(whisper), str(espeak), piper)
    if executable != argv[0] or executable not in allowed or cwd not in (None, str(ROOT)):
        raise PermissionError('Nur die lokale Sprachlaufzeit ist erlaubt')
    if Path(executable) == whisper:
        model = WHISPER_MODEL
        pipe = len(argv) >= 12 and argv[4] == '-' and argv[-1] == '-otxt'
        if pipe:
            argv = argv[:-1]
        # The caller chooses once from available CPUs. Affinity may change
        # before this audit; enforce the fixed cap without querying it again.
        # After the fixed part only an audio window and a recognition hint may follow, in this order.
        tail = list(argv[15:])
        if tail[:2] == ['-ac', str(SHORT_AUDIO_CONTEXT)]:
            tail = tail[2:]
        if len(tail) == 2 and tail[0] == '--prompt' and valid_prompt(tail[1]):
            tail = []
        valid = (
            len(argv) >= 15
            and not tail
            and list(argv[1:4]) == ['-m', str(model), '-f']
            and argv[5] == '-l'
            and argv[6] in SPEECH_LANGUAGES
            and argv[7] == '-t'
            and argv[8] in tuple(map(str, range(1, 9)))
            and list(argv[9:15]) == ['-nt', '-np', *LINUX_WHISPER_DECODING]
        )
        expected_env = LINUX_WHISPER_ENV
        audio = argv[4] if valid else ''
        name = 'input.wav'
        _verify(model)
        if valid and env == expected_env and pipe:
            require_demo_environment()
            _verify(whisper)
            access['used'] = True
            return
    elif executable == piper:
        worker = PIPER_WORKER
        serve = ['-I', '-B', str(worker), '--serve']
        chosen = argv[6] if len(argv) == 7 and list(argv[1:6]) == [*serve, '--voice'] else None
        if list(argv[1:]) == serve or (chosen is not None and chosen in _choices()):
            if env != {'PATH': '/usr/bin:/bin'}:
                raise PermissionError('Ungültige Piper-Umgebung')
            require_demo_environment()
            _verify_piper(Path(piper))
            if chosen is not None:
                # A further voice lives in its own folder with its own pins (voice_choices).
                _verify_choice(chosen)
            access['used'] = True
            return
        valid = len(argv) == 5 and list(argv[1:4]) == ['-I', '-B', str(worker)]
        expected_env = {'PATH': '/usr/bin:/bin'}
        audio = argv[4] if valid else ''
        name = 'speech.wav'
        _verify_piper(Path(piper))
    else:
        valid = len(argv) == 6 and list(argv[1:4]) == ['-v', 'de', '-w'] and argv[-1] == '--stdin'
        library = str(ASSETS / 'tts/usr/lib/x86_64-linux-gnu')
        expected_env = {'PATH': '/usr/bin:/bin', 'LD_LIBRARY_PATH': library, 'ESPEAK_DATA_PATH': library}
        audio = argv[4] if valid else ''
        name = 'speech.wav'
    path = Path(audio).resolve()
    temporary = require_demo_environment() / 'voice-tmp'
    if (
        not valid
        or env != expected_env
        or path.name != name
        or path.parent.parent != temporary
        or not path.parent.name.startswith('request-')
        or not path.parent.is_dir()
    ):
        raise PermissionError('Sprachprozessparameter sind nicht freigegeben')
    if executable != piper:
        _verify(Path(executable))
    access['used'] = True
