#!/usr/bin/env python3
"""Plan or download the pinned Linux CPython 3.13 product build wheels.

This tool reads public PyPI JSON and downloads verified wheels only. It never
installs, imports, or builds any downloaded package. Run it with MyAI's root
CPython 3.13 virtual environment so wheel compatibility is checked against the
actual build host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from importlib.metadata import PackageNotFoundError, version as installed_version

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import Tag, sys_tags
from packaging.utils import parse_wheel_filename
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[3]
ANDROID = ROOT / "tools" / "android" / "corebuild"
NATIVE_SOURCES = ROOT / "tools/android/product-recipe-inputs.json"
BUILD_WHEEL_PINS = ROOT / "tools/android/build-wheel-inputs.json"
PRODUCT_LOCK = ROOT / "requirements-demo.lock"
HOST_LOCK = ANDROID / "host-build-requirements.lock"
CORE = ROOT / ".work" / "android" / "core-build"
CACHE = CORE / "product-build-wheels"
WHEELHOUSE = CACHE / "wheelhouse"
MARKER = CACHE / ".myai-product-build-wheels.json"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"

# These additional host wheels fill p4a's `build[virtualenv]`, Cython and
# package-manager needs, plus the root MyAI core's pure module install. Their
# versions come from the existing host/product locks. pip is the exact version
# already installed in the root CPython environment; patchelf is selected from
# the exact public PyPI metadata endpoint because it is absent locally.
PRODUCT_HOST_WHEELS = (
    "cffi",
    "pycparser",
    "pydantic",
    "annotated-types",
    "typing-extensions",
    "typing-inspection",
    "six",
)
EXTERNAL_ANDROID_ARTIFACTS = ("pydantic-core",)
LOCAL_HOST_TOOL_PINS = {"pip": "25.1.1", "patchelf": "0.19.3.0"}
PYPI_SELECTED_PINS = {"setuptools-rust": "1.13.0", "semantic-version": "2.10.0"}


class PreparationError(RuntimeError):
    """A metadata, compatibility, integrity, or safe-path check failed."""


def _normalized(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _read_lock(path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        head = line.split()[0]
        if "==" not in head:
            raise PreparationError(f"Lock line is not an exact pin in {path.name}: {line}")
        name, version = head.split("==", 1)
        key = _normalized(name)
        if key in pins and pins[key] != version:
            raise PreparationError(f"Conflicting pins for {name} in {path.name}.")
        pins[name] = version
    return pins


def _pin_set() -> tuple[dict[str, str], dict[str, str]]:
    host_lock = _read_lock(HOST_LOCK)
    product_lock = _read_lock(PRODUCT_LOCK)
    selected: dict[str, str] = dict(host_lock)
    for name in PRODUCT_HOST_WHEELS:
        key = _normalized(name)
        match = next(
            (version for locked_name, version in product_lock.items() if _normalized(locked_name) == key), None
        )
        if match is None:
            raise PreparationError(f"Missing exact {name} pin in requirements-demo.lock.")
        existing = next((locked_name for locked_name in selected if _normalized(locked_name) == key), None)
        if existing and selected[existing] != match:
            raise PreparationError(f"Lock version conflict for {name}: {selected[existing]} vs {match}.")
        if not existing:
            selected[name] = match

    try:
        local_pip = installed_version("pip")
    except PackageNotFoundError as exc:
        raise PreparationError("pip is not installed in the root CPython environment.") from exc
    if local_pip != LOCAL_HOST_TOOL_PINS["pip"]:
        raise PreparationError(f"Root CPython pip changed: expected {LOCAL_HOST_TOOL_PINS['pip']}, found {local_pip}.")
    selected.update(LOCAL_HOST_TOOL_PINS)
    selected.update(PYPI_SELECTED_PINS)
    external: dict[str, str] = {}
    for name in EXTERNAL_ANDROID_ARTIFACTS:
        key = _normalized(name)
        version = next((value for locked_name, value in product_lock.items() if _normalized(locked_name) == key), None)
        if version is None:
            raise PreparationError(f"Missing exact {name} pin in requirements-demo.lock.")
        external[name] = version
    return selected, external


def _require_host() -> tuple[list[Tag], dict[str, str]]:
    if sys.version_info[:2] != (3, 13):
        raise PreparationError("Use the root CPython 3.13 virtual environment.")
    if sys.platform != "linux" or platform.machine().lower() not in {"x86_64", "amd64"}:
        raise PreparationError("This wheelhouse is only for Linux x86_64 CPython 3.13.")
    libc, libc_version = platform.libc_ver()
    if libc != "glibc" or not libc_version:
        raise PreparationError("A glibc Linux host is required for this wheelhouse.")
    tags = list(sys_tags())
    if not tags or not any(tag.interpreter == "cp313" for tag in tags):
        raise PreparationError("The active interpreter does not advertise CPython 3.13 tags.")
    return tags, {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "libc": libc,
        "libc_version": libc_version,
        "packaging": __import__("packaging").__version__,
    }


def _pypi_json(name: str, version: str) -> dict[str, Any]:
    url = PYPI_JSON.format(name=name, version=version)
    request = urllib.request.Request(url, headers={"User-Agent": "MyAI-product-wheel-preparer/1"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise PreparationError(f"PyPI returned HTTP {response.status} for {name} {version}.")
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise PreparationError(f"Could not read primary PyPI metadata for {name} {version}: {exc}") from exc
    if data.get("info", {}).get("version") != version:
        raise PreparationError(f"PyPI metadata version mismatch for {name}: expected {version}.")
    return data


def _host_requirement_environment() -> dict[str, str]:
    from packaging.markers import default_environment

    env = default_environment()
    env.update(
        {
            "python_version": "3.13",
            "python_full_version": "3.13.4",
            "implementation_name": "cpython",
            "platform_python_implementation": "CPython",
            "sys_platform": "linux",
            "platform_machine": "x86_64",
        }
    )
    return env


def _validate_graph(
    source_doc: dict[str, Any], metadata: dict[str, dict[str, Any]], pins: dict[str, str]
) -> list[dict[str, str]]:
    """Check source PEP 517 requirements and active pinned metadata edges."""
    env = _host_requirement_environment()
    normalized_pins = {_normalized(k): Version(v) for k, v in pins.items()}
    requirements: list[Requirement] = []
    for package in source_doc.get("packages", []):
        for raw in package.get("build_system_requirements", []):
            # The source inventory uses this human-readable platform note on
            # the cffi constraint rather than PEP 508 marker syntax.
            if raw.endswith(" on CPython"):
                if env["implementation_name"] != "cpython":
                    continue
                raw = raw.removesuffix(" on CPython")
            req = Requirement(raw)
            if req.marker is None or req.marker.evaluate(env):
                requirements.append(req)
    # `packaging` is the existing host validation dependency. cffi's selected
    # pycparser and setuptools-rust's semantic_version come from publisher
    # Requires-Dist metadata and are checked below.
    requirements.append(Requirement("packaging==26.3"))

    checked: list[dict[str, str]] = []
    for req in requirements:
        key = _normalized(req.name)
        if key not in normalized_pins:
            raise PreparationError(f"No exact wheel pin for active build requirement {req}.")
        version = normalized_pins[key]
        if req.specifier and version not in req.specifier:
            raise PreparationError(f"Pinned {req.name} {version} does not satisfy {req}.")
        checked.append({"requirement": str(req), "selected": f"{req.name}=={version}"})

    for name, version in pins.items():
        for raw in metadata[name]["info"].get("requires_dist") or []:
            req = Requirement(raw)
            if req.marker is not None and not req.marker.evaluate(env):
                continue
            key = _normalized(req.name)
            if key not in normalized_pins:
                raise PreparationError(f"Unpinned active transitive dependency {req} of {name}=={version}.")
            selected = normalized_pins[key]
            if req.specifier and selected not in req.specifier:
                raise PreparationError(f"Pinned {req.name} {selected} does not satisfy {req} from {name}.")
            checked.append({"requirement": f"{name}=={version} declares {req}", "selected": f"{req.name}=={selected}"})
    return checked


def _wheel_choice(name: str, version: str, data: dict[str, Any], host_tags: list[Tag]) -> dict[str, Any]:
    expected_tags = set(host_tags)
    rank = {tag: index for index, tag in enumerate(host_tags)}
    candidates: list[tuple[int, int, dict[str, Any], Tag]] = []
    for item in data.get("urls", []):
        filename = item.get("filename", "")
        if not filename.endswith(".whl") or item.get("packagetype") != "bdist_wheel":
            continue
        try:
            wheel_name, wheel_version, _build, tags = parse_wheel_filename(filename)
        except Exception:
            continue
        if _normalized(wheel_name) != _normalized(name) or wheel_version != Version(version):
            continue
        matched = [tag for tag in tags if tag in expected_tags]
        if not matched:
            continue
        # Prefer a platform-independent wheel where one exists, then the most
        # preferred tag advertised by this CPython 3.13 host.
        best_tag = min(matched, key=rank.__getitem__)
        universal_rank = 0 if best_tag.platform == "any" else 1
        digest = item.get("digests", {}).get("sha256", "")
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest.lower()):
            raise PreparationError(f"PyPI did not provide a valid SHA-256 for {filename}.")
        if not isinstance(item.get("size"), int) or item["size"] <= 0:
            raise PreparationError(f"PyPI did not provide a valid byte size for {filename}.")
        url = item.get("url", "")
        if not url.startswith("https://files.pythonhosted.org/"):
            raise PreparationError(f"Wheel URL is not a public files.pythonhosted.org URL: {url}")
        candidates.append((universal_rank, rank[best_tag], item, best_tag))
    if not candidates:
        raise PreparationError(f"PyPI has no compatible binary wheel for {name}=={version} on this host.")
    _, _, selected, tag = min(candidates, key=lambda candidate: (candidate[0], candidate[1], candidate[2]["filename"]))
    return {
        "filename": selected["filename"],
        "url": selected["url"],
        "sha256": selected["digests"]["sha256"].lower(),
        "size": selected["size"],
        "selected_tag": str(tag),
        "all_wheel_tags": sorted(map(str, parse_wheel_filename(selected["filename"])[3])),
        "package": name,
        "version": version,
        "pypi_metadata": PYPI_JSON.format(name=name, version=version),
    }


def plan() -> dict[str, Any]:
    host_tags, host = _require_host()
    wheel_pins, external_pins = _pin_set()
    all_pins = {**wheel_pins, **external_pins}
    source_doc = json.loads(NATIVE_SOURCES.read_text(encoding="utf-8"))

    metadata: dict[str, dict[str, Any]] = {}
    files: dict[str, dict[str, Any]] = {}
    for name, version in all_pins.items():
        data = _pypi_json(name, version)
        metadata[name] = data
        requires_python = data["info"].get("requires_python")
        if requires_python and Version("3.13.4") not in SpecifierSet(requires_python):
            raise PreparationError(f"{name}=={version} does not declare support for CPython 3.13.4.")
        if name in wheel_pins:
            choice = _wheel_choice(name, version, data, host_tags)
            info = data["info"]
            choice["license_expression"] = info.get("license_expression")
            choice["license"] = info.get("license")
            choice["license_classifiers"] = [
                value for value in (info.get("classifiers") or []) if value.startswith("License ::")
            ]
            files[choice["filename"]] = choice

    checked = _validate_graph(source_doc, metadata, all_pins)
    return {
        "schema": 1,
        "date": "2026-11-17",
        "purpose": "Pinned Linux x86_64 CPython 3.13 host wheels for p4a prerequisites, isolated PEP 517 builds, and MyAI core pure-module installs",
        "status": "planned; no wheel bytes downloaded",
        "cache": str(CACHE),
        "wheelhouse": str(WHEELHOUSE),
        "caller_environment": {"PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(WHEELHOUSE)},
        "host": host,
        "pins": wheel_pins,
        "metadata_only_android_artifacts": external_pins,
        "files": files,
        "build_requirement_checks": checked,
        "metadata_sources": {name: PYPI_JSON.format(name=name, version=version) for name, version in all_pins.items()},
        "package_metadata": {
            name: {
                "version": data["info"].get("version"),
                "metadata_url": PYPI_JSON.format(name=name, version=all_pins[name]),
                "requires_python": data["info"].get("requires_python"),
                "requires_dist": data["info"].get("requires_dist") or [],
                "license_expression": data["info"].get("license_expression"),
                "license": data["info"].get("license"),
                "license_classifiers": [
                    value for value in (data["info"].get("classifiers") or []) if value.startswith("License ::")
                ],
            }
            for name, data in metadata.items()
        },
        "limitations": [
            "Plan mode uses public PyPI JSON publisher digests and wheel tags; it does not download or verify wheel bytes.",
            "No package was installed, imported, executed, or built by this preparation tool.",
            "A later Android build must provide this wheelhouse with PIP_NO_INDEX=1 and PIP_FIND_LINKS set to its absolute path.",
        ],
        "evidence_notes": [
            "Selected setuptools-rust 1.13.0 from the exact PyPI JSON version endpoint; its declared active dependency is semantic_version>=2.8.2,<3.",
            "Selected semantic_version 2.10.0 from its exact PyPI JSON version endpoint and confirmed it satisfies setuptools-rust metadata.",
            "Each files entry records the compatible binary wheel URL, PyPI SHA-256, publisher byte size, and host-selected wheel tag.",
            "The cffi 2.1.1 and pycparser 3.12 pins match requirements-demo.lock; the other base versions reuse experiments/android/host-build-requirements.lock.",
            "The wheel set includes all exact host-build-requirements.lock pins, the core pure-module pins from requirements-demo.lock, root-environment pip 25.1.1, and PyPI-selected patchelf 0.19.3.0.",
            "pydantic-core 2.50.4 is metadata-checked as the pinned Android-built native artifact and is deliberately excluded from this Linux host wheelhouse.",
            "License names and classifiers are recorded from each exact PyPI JSON project-version response; they are publisher metadata, not a substitute for auditing source archive notices before redistribution.",
        ],
    }


def _download_file(file_record: dict[str, Any], destination: Path) -> None:
    filename = file_record["filename"]
    if Path(filename).name != filename or not filename.endswith(".whl"):
        raise PreparationError(f"Unsafe wheel filename from PyPI: {filename!r}")
    url = file_record["url"]
    if not url.startswith("https://files.pythonhosted.org/"):
        raise PreparationError(f"Refusing non-PyPI wheel URL: {url}")
    target = destination / filename
    if target.exists() or target.is_symlink():
        raise PreparationError(f"Refusing to overwrite existing wheel: {target}")
    request = urllib.request.Request(url, headers={"User-Agent": "MyAI-product-wheel-preparer/1"})
    digest = hashlib.sha256()
    byte_count = 0
    fd, partial_name = tempfile.mkstemp(prefix=f".{filename}.", suffix=".partial", dir=destination)
    try:
        with os.fdopen(fd, "wb") as output, urllib.request.urlopen(request, timeout=60) as response:
            if response.status != 200:
                raise PreparationError(f"Wheel download returned HTTP {response.status}: {filename}")
            while chunk := response.read(1024 * 1024):
                byte_count += len(chunk)
                if byte_count > file_record["size"]:
                    raise PreparationError(f"Download exceeded the pinned size for {filename}.")
                output.write(chunk)
                digest.update(chunk)
            output.flush()
            os.fsync(output.fileno())
        if byte_count != file_record["size"]:
            raise PreparationError(f"Byte count mismatch for {filename}: {byte_count} != {file_record['size']}.")
        if digest.hexdigest() != file_record["sha256"]:
            raise PreparationError(f"SHA-256 mismatch for {filename}.")
        os.replace(partial_name, target)
    except Exception:
        try:
            os.unlink(partial_name)
        except FileNotFoundError:
            pass
        raise


def prepare(record: dict[str, Any]) -> dict[str, Any]:
    expected = json.loads(BUILD_WHEEL_PINS.read_text(encoding="utf-8"))["product"]["files"]
    if {name: item["sha256"] for name, item in record["files"].items()} != expected:
        raise PreparationError("Wheel resolution differs from MyAI's pinned build inputs.")
    if CACHE.exists() or CACHE.is_symlink():
        raise PreparationError(f"Refusing to replace existing product wheel cache or marker: {CACHE}")
    CORE.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".product-build-wheels.partial-", dir=CORE))
    try:
        wheelhouse = stage / "wheelhouse"
        wheelhouse.mkdir()
        for file_record in record["files"].values():
            _download_file(file_record, wheelhouse)
        record = dict(record)
        record["status"] = "downloaded; bytes independently matched PyPI publisher SHA-256 and size"
        record["verification"] = {
            filename: {
                "sha256": hashlib.sha256((wheelhouse / filename).read_bytes()).hexdigest(),
                "bytes": (wheelhouse / filename).stat().st_size,
                "verified_against_pypi": True,
            }
            for filename in sorted(record["files"])
        }
        marker = {
            "owner": "prepare_product_build_wheels.py",
            "wheelhouse": "wheelhouse",
            "files": sorted(record["files"]),
        }
        (stage / ".myai-product-build-wheels.json").write_text(
            json.dumps(marker, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (stage / "resolution.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        # Commit the wheelhouse and its validation report together.
        os.rename(stage, CACHE)
        return record
    except Exception:
        if stage.exists():
            shutil.rmtree(stage)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="download and verify the planned wheels")
    args = parser.parse_args(argv)
    record = plan()
    if args.prepare:
        record = prepare(record)
    print(json.dumps(record, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PreparationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
