"""Synthetic checks for the private in-process Android LLM adapter."""

import asyncio
import ctypes

import pytest

import test_assistant_credentials  # installs the synthetic preferences import path
from myai.api import prefs_routes

from myai.app import android_local_model as local
from myai import local_models


def small_default(monkeypatch, size=4, sha256='0' * 64):
    """Shrink the default listed model to a synthetic file."""
    from dataclasses import replace

    model = local_models.BY_ID[local.DEFAULT_MODEL]
    monkeypatch.setitem(
        local_models.BY_ID, model.id, replace(model, phone=replace(model.phone, size=size, sha256=sha256))
    )
    return local_models.BY_ID[model.id].phone


def test_status_uses_cheap_install_layout_and_owner_opt_in(monkeypatch, tmp_path):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'libmyai_llama.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    file = small_default(monkeypatch)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    library = tmp_path / 'libmyai_llama.so'
    library.write_bytes(b'native')
    model = tmp_path / 'models' / file.filename
    model.parent.mkdir()
    model.write_bytes(b'gguf')

    assert local.status('alice') == {
        'available': True,
        'installed': True,
        'enabled': False,
        'model': file.filename,
        'model_id': local.DEFAULT_MODEL,
        'size_bytes': 4,
        'installed_models': [local.DEFAULT_MODEL],
    }
    assert local.record('alice') is None
    local.set_enabled('alice', True)
    assert local.record('alice')['owner'] == 'alice'
    assert local.record('bob') is None
    local.set_enabled('alice', False)
    assert local.record('alice') is None


def test_enable_requires_complete_model_and_does_not_adopt_legacy_preferences(monkeypatch, tmp_path):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'lib.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    small_default(monkeypatch)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    (tmp_path / 'lib.so').write_bytes(b'lib')
    prefs_routes._save({'legacy': 'unowned'})
    assert local.status('alice')['available'] is True
    assert local.status('alice')['installed'] is False

    try:
        local.set_enabled('alice', True)
    except Exception as exc:
        from fastapi import HTTPException

        assert isinstance(exc, HTTPException) and exc.status_code == 409
    else:
        raise AssertionError('an absent model must not be enabled')
    local.set_enabled('alice', False)
    assert prefs_routes._load_for_user('alice') == {local.MODEL_PREFERENCE: False}
    assert prefs_routes._load_for_user('bob') == {}


def test_answer_revalidates_owner_and_closes_short_lived_native_model(monkeypatch, tmp_path):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'lib.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    file = small_default(monkeypatch)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    (tmp_path / 'lib.so').write_bytes(b'lib')
    model_path = tmp_path / 'models' / file.filename
    model_path.parent.mkdir()
    model_path.write_bytes(b'gguf')
    local.set_enabled('alice', True)
    issued = local.record('alice')
    with_owner_mismatch = dict(issued, owner='bob')
    from fastapi import HTTPException

    try:
        asyncio.run(local.answer('alice', with_owner_mismatch, [{'role': 'user', 'content': 'secret'}], max_tokens=12))
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError('a record from another owner must be rejected')

    monkeypatch.setattr(local, '_hash_model', lambda path, file, cancel: None)
    closed = []

    class Native:
        def myai_llama_open(self, *args):
            return 77

        def myai_llama_answer(self, model, roles, texts, count, max_tokens, callback, userdata, output, capacity):
            assert count == 1 and roles[0] == b'user' and texts[0] == b'hello'
            ctypes.memmove(output, b'world', 5)
            return 5

        def myai_llama_close(self, model):
            closed.append(model)

    monkeypatch.setattr(local, '_load_library', lambda path: Native())
    result = asyncio.run(local.answer('alice', issued, [{'role': 'user', 'content': 'hello'}], max_tokens=12))
    assert result == 'world'
    assert closed == [77]


def test_choosing_another_listed_model_and_freeing_space(monkeypatch, tmp_path):
    import pytest
    from dataclasses import replace
    from fastapi import HTTPException

    from myai.app import android_model_install as install

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'lib.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    (tmp_path / 'lib.so').write_bytes(b'lib')
    (tmp_path / 'models').mkdir()
    default = small_default(monkeypatch)
    other = local_models.BY_ID['qwen3-1.7b']
    monkeypatch.setitem(local_models.BY_ID, other.id, replace(other, phone=replace(other.phone, size=3)))
    (tmp_path / 'models' / default.filename).write_bytes(b'gguf')
    with pytest.raises(HTTPException) as missing:
        local.set_enabled('alice', True, 'qwen3-1.7b')  # not loaded yet
    assert missing.value.status_code == 409
    with monkeypatch.context() as older:
        older.setattr('myai.local_models.PHONE_ENGINE', 9000)
        with pytest.raises(HTTPException) as newer:
            local.set_enabled('alice', True, 'bonsai-4b')  # an older engine cannot run it
        assert newer.value.status_code == 422
    (tmp_path / 'models' / other.phone.filename).write_bytes(b'abc')
    local.set_enabled('alice', True, 'qwen3-1.7b')
    assert local.record('alice')['model_id'] == 'qwen3-1.7b'
    assert local.status('bob')['model_id'] == local.DEFAULT_MODEL  # per profile
    with pytest.raises(HTTPException) as in_use:
        asyncio.run(install.remove('qwen3-1.7b', owner='alice'))
    assert in_use.value.status_code == 409
    left = asyncio.run(install.remove(local.DEFAULT_MODEL, owner='alice'))
    assert left['installed_models'] == ['qwen3-1.7b']


def test_a_model_another_profile_picked_stays(monkeypatch, tmp_path):
    import pytest
    from dataclasses import replace
    from fastapi import HTTPException

    from myai.app import android_model_install as install

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_LLAMA_LIB', str(tmp_path / 'lib.so'))
    monkeypatch.setenv('MYAI_ANDROID_MODEL_DIR', str(tmp_path / 'models'))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    (tmp_path / 'lib.so').write_bytes(b'lib')
    (tmp_path / 'models').mkdir()
    default = small_default(monkeypatch)
    other = local_models.BY_ID['qwen3-1.7b']
    monkeypatch.setitem(local_models.BY_ID, other.id, replace(other, phone=replace(other.phone, size=3)))
    (tmp_path / 'models' / default.filename).write_bytes(b'gguf')
    (tmp_path / 'models' / other.phone.filename).write_bytes(b'abc')
    local.set_enabled('bob', True, 'qwen3-1.7b')
    local.set_enabled('alice', False)
    with pytest.raises(HTTPException) as shared:
        asyncio.run(install.remove('qwen3-1.7b', owner='alice'))
    assert shared.value.status_code == 409 and 'anderes Profil' in shared.value.detail


def test_a_finished_download_never_switches_the_model_in_use(monkeypatch, tmp_path):
    """L1b: loading is one step, „Verwenden“ the next; a download changes no choice."""
    from myai.app import android_model_install as install

    switched = []
    monkeypatch.setattr(install.runtime, 'set_enabled', lambda *args: switched.append(args))

    async def receive(client, job, out, file):
        out.write(b'x')

    monkeypatch.setattr(install, '_receive', receive)
    job = install.Download('alice', 'qwen3-4b')
    asyncio.run(install._download(job, tmp_path / 'm.gguf', local_models.BY_ID['qwen3-4b'].phone))
    assert job.state == 'installed' and (tmp_path / 'm.gguf').read_bytes() == b'x'
    assert switched == []
