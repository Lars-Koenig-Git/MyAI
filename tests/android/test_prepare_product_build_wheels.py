"""Focused safety checks for the product host-wheel downloader."""

import importlib.util
import io
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "tools/android/corebuild/prepare_product_build_wheels.py"
SPEC = importlib.util.spec_from_file_location("prepare_product_build_wheels", SCRIPT)
WHEELS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WHEELS)


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def test_selects_universal_wheel_before_compatible_native_wheel():
    tags = list(WHEELS.sys_tags())
    native = next(tag for tag in tags if tag.interpreter == "cp313" and tag.platform.startswith("manylinux"))
    candidates = [
        {
            "filename": "demo-1.0-cp313-cp313-" + native.platform + ".whl",
            "url": "https://files.pythonhosted.org/native.whl",
            "size": 2,
            "digests": {"sha256": "a" * 64},
            "packagetype": "bdist_wheel",
        },
        {
            "filename": "demo-1.0-py3-none-any.whl",
            "url": "https://files.pythonhosted.org/universal.whl",
            "size": 3,
            "digests": {"sha256": "b" * 64},
            "packagetype": "bdist_wheel",
        },
    ]
    chosen = WHEELS._wheel_choice("demo", "1.0", {"urls": candidates}, tags)
    assert chosen["filename"] == "demo-1.0-py3-none-any.whl"
    assert chosen["selected_tag"] == "py3-none-any"


def test_download_verifies_publisher_size_and_sha256(monkeypatch, tmp_path):
    content = b"verified test wheel bytes"
    record = {
        "filename": "sample-1.0-py3-none-any.whl",
        "url": "https://files.pythonhosted.org/sample.whl",
        "sha256": WHEELS.hashlib.sha256(content).hexdigest(),
        "size": len(content),
    }
    monkeypatch.setattr(WHEELS.urllib.request, "urlopen", lambda *_args, **_kwargs: Response(content))
    WHEELS._download_file(record, tmp_path)
    assert (tmp_path / record["filename"]).read_bytes() == content
    assert not list(tmp_path.glob("*.partial"))


def test_bad_download_is_removed_without_publishing_file(monkeypatch, tmp_path):
    record = {
        "filename": "sample-1.0-py3-none-any.whl",
        "url": "https://files.pythonhosted.org/sample.whl",
        "sha256": "0" * 64,
        "size": 4,
    }
    monkeypatch.setattr(WHEELS.urllib.request, "urlopen", lambda *_args, **_kwargs: Response(b"evil"))
    with pytest.raises(WHEELS.PreparationError, match="SHA-256 mismatch"):
        WHEELS._download_file(record, tmp_path)
    assert not (tmp_path / record["filename"]).exists()
    assert not list(tmp_path.iterdir())


def test_download_rejects_path_like_filename_before_writing(tmp_path):
    record = {
        "filename": "../escape.whl",
        "url": "https://files.pythonhosted.org/escape.whl",
        "sha256": "0" * 64,
        "size": 1,
    }
    with pytest.raises(WHEELS.PreparationError, match="Unsafe wheel filename"):
        WHEELS._download_file(record, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_prepare_does_not_replace_an_existing_cache(monkeypatch, tmp_path):
    cache = tmp_path / "product-build-wheels"
    cache.mkdir()
    marker = cache / ".myai-product-build-wheels.json"
    marker.write_text("keep me")
    monkeypatch.setattr(WHEELS, "CACHE", cache)
    pins = tmp_path / "pins.json"
    pins.write_text('{"product": {"files": {}}}')
    monkeypatch.setattr(WHEELS, "BUILD_WHEEL_PINS", pins)
    with pytest.raises(WHEELS.PreparationError, match="Refusing to replace existing"):
        WHEELS.prepare({"files": {}})
    assert marker.read_text() == "keep me"
