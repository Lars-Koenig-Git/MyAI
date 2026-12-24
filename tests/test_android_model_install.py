"""Synthetic download checks without fetching model weights."""

import asyncio
import hashlib
import socket

import httpx
import pytest

import test_assistant_credentials  # prepare the synthetic import settings
from myai.app import android_model_install as install


@pytest.mark.parametrize('bad_download', [False, True])
def test_model_download_does_not_publish_partial_or_invalid_bytes(monkeypatch, tmp_path, bad_download):
    expected = b'GGUF synthetic fixture'
    from dataclasses import replace

    from myai import local_models

    model = local_models.BY_ID[install.runtime.DEFAULT_MODEL]
    file = replace(model.phone, size=len(expected), sha256=hashlib.sha256(expected).hexdigest())
    monkeypatch.setitem(local_models.BY_ID, model.id, replace(model, phone=file))
    # The finished download becomes the chosen model; no profile here.
    monkeypatch.setattr(install.runtime, 'set_enabled', lambda *args: None)
    sent = b'x' * len(expected) if bad_download else expected
    visited = []

    def resolve(host, port, **kwargs):
        assert host in {'huggingface.co', 'us.aws.cdn.hf.co'} and port == 443
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.215.14', port))]

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)

    def serve(request):
        visited.append(request.url.host)
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        if request.url.host == 'huggingface.co':
            return httpx.Response(302, headers={'location': 'https://us.aws.cdn.hf.co/fixture'})
        return httpx.Response(200, stream=httpx.ByteStream(sent))

    actual_client = httpx.AsyncClient
    monkeypatch.setattr(
        install.httpx, 'AsyncClient', lambda **kwargs: actual_client(transport=httpx.MockTransport(serve), **kwargs)
    )
    destination = tmp_path / 'model.gguf'
    destination.write_bytes(b'previous version')
    job = install.Download('alice')
    asyncio.run(install._download(job, destination, file))
    assert visited == ['huggingface.co', 'us.aws.cdn.hf.co']
    assert sorted(path.name for path in tmp_path.iterdir()) == ['model.gguf']
    if bad_download:
        assert job.state == 'failed'
        assert destination.read_bytes() == b'previous version'
    else:
        assert job.state == 'installed'
        assert destination.read_bytes() == expected


@pytest.mark.parametrize(
    'location',
    [
        'http://us.aws.cdn.hf.co/fixture',
        'https://localhost/fixture',
        'https://us.aws.cdn.hf.co.example.test/fixture',
        'https://x@us.aws.cdn.hf.co/fixture',
        'https://huggingface.co/someone/else',
        'https://huggingface.co.example.test/api/resolve-cache/models/x',
    ],
)
def test_redirect_cannot_leave_the_model_cdn(location):
    with pytest.raises(ValueError):
        from myai.local_models import BY_ID

        install._redirect(install.model_url(BY_ID['qwen2.5-1.5b'].phone), location)


def test_small_files_may_come_from_the_houses_own_cache():
    # Since 2026 the config of a voice is redirected there; refusing it lost the loaded voice.
    start = 'https://huggingface.co/rhasspy/piper-voices/resolve/abc/de/voice.onnx.json'
    path = '/api/resolve-cache/models/rhasspy/piper-voices/abc/de%2Fvoice.onnx.json'
    assert install._redirect(start, path) == 'https://huggingface.co' + path
