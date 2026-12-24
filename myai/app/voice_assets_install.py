"""Install optional public speech assets outside the versioned desktop release."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.request import build_opener, ProxyHandler

from myai.app.voice_process import (
    ASSETS,
    LINUX_WHISPER,
    LINUX_WHISPER_ENV,
    MANAGED,
    PIPER_MODEL,
    WHISPER_MODEL,
    WINDOWS_WHISPER_DIR,
    linux_whisper_ready,
    verify_windows_whisper,
    voice_asset_pin,
    windows_whisper_manifest,
)


WHISPER_URL = (
    'https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small-q5_1.bin'
)
THORSTEN_URL = (
    'https://huggingface.co/rhasspy/piper-voices/resolve/'
    'cf910fb59f1d79ab3b625a63993a108751c6c25d/de/de_DE/thorsten/high/'
)


def matches(path, pin):
    if path.resolve() != path or not path.is_file() or path.stat().st_size != pin['bytes']:
        return False
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest() == pin['sha256']


def write_verified(target, pin, url, cache):
    if target.resolve() != target:
        raise ValueError(f'MyAI-Sprachdatei oder Zielordner ist verlinkt: {target.name}')
    if matches(target, pin):
        return
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < pin['bytes']:
        raise ValueError(f'Zu wenig Speicher für {target.name}.')
    local = cache / target.name if cache is not None else None
    if local is not None and (local.resolve() != local or not local.is_file()):
        raise ValueError(f'Die geprüfte Offline-Eingabe fehlt: {target.name}')
    print(f'Richte {target.name} ein ({pin["bytes"] / 1_000_000:.1f} MB) …', flush=True)
    source = local.open('rb') if local is not None else build_opener(ProxyHandler({})).open(url, timeout=45)
    with source, tempfile.TemporaryDirectory(prefix='myai-voice-', dir=target.parent) as directory:
        prepared = Path(directory) / target.name
        digest = hashlib.sha256()
        remaining = pin['bytes']
        with prepared.open('xb') as output:
            while chunk := source.read(min(remaining + 1, 1024 * 1024)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(f'Sprachdatei ist größer als erwartet: {target.name}')
                digest.update(chunk)
                output.write(chunk)
        if remaining != 0 or digest.hexdigest() != pin['sha256']:
            raise ValueError(f'Sprachdatei stimmt nicht mit dem geprüften Stand überein: {target.name}')
        if target.resolve() != target:
            raise ValueError(f'MyAI-Sprachdatei oder Zielordner ist verlinkt: {target.name}')
        prepared.replace(target)


def install(cache=None):
    if not MANAGED:
        raise ValueError('Diese Spracheinrichtung gehört zur installierten Desktop-Version von MyAI.')
    if cache is not None and (not cache.is_absolute() or cache.resolve() != cache or not cache.is_dir()):
        raise ValueError('Der Offline-Ordner muss ein absoluter Ordner ohne Verknüpfungen sein.')
    if ASSETS.resolve() != ASSETS:
        raise ValueError('Der Ordner für die installierten Sprachdateien ist verlinkt.')
    if os.name != 'nt':
        if not matches(LINUX_WHISPER, voice_asset_pin(LINUX_WHISPER)):
            raise ValueError(
                'Die geprüfte Linux-Spracherkennung fehlt. Installiere MyAI aus dem Desktop-Paket mit Linux-Whisper.'
            )
        try:
            runnable = (
                linux_whisper_ready()
                and subprocess.run(
                    [str(LINUX_WHISPER), '--help'],
                    env=LINUX_WHISPER_ENV,
                    timeout=5,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            runnable = False
        if not runnable:
            raise ValueError('Dieses Linux kann Whisper nicht starten. Benötigt werden glibc 2.38 und GLIBCXX_3.4.32.')
    if os.name == 'nt':
        if WINDOWS_WHISPER_DIR.exists():
            verify_windows_whisper()
        else:
            from tools.prepare_windows_voice import install as install_windows_runtime

            ASSETS.mkdir(mode=0o700, parents=True, exist_ok=True)
            asset = windows_whisper_manifest()['asset']
            with tempfile.TemporaryDirectory(prefix='myai-voice-runtime-', dir=ASSETS) as directory:
                archive = Path(directory) / 'whisper-bin-x64.zip'
                write_verified(archive, asset, asset['url'], cache)
                try:
                    install_windows_runtime(archive)
                except FileExistsError:
                    verify_windows_whisper()
    write_verified(WHISPER_MODEL, voice_asset_pin(WHISPER_MODEL), WHISPER_URL, cache)
    for target in (PIPER_MODEL, PIPER_MODEL.with_suffix('.onnx.json'), PIPER_MODEL.with_name('MODEL_CARD')):
        write_verified(target, voice_asset_pin(target), THORSTEN_URL + target.name, cache)
    # E3: Silero VAD for speaking pauses (small, pinned); without it the loudness check stays.
    from myai.app.voice_vad import install as install_vad

    install_vad(cache)
    print('Lokale Spracherkennung, Sprechpausen-Erkennung und Thorsten sind eingerichtet.', flush=True)
