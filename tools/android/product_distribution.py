"""Reusable checks for packaging a prepared Android product distribution.

Inputs are read only when a function is called. Native pins, distribution name,
and SDK location are supplied by the build owner rather than loaded from probes.
"""

import base64
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import subprocess

if __package__:
    from tools.android import p4a_distribution as runtime
else:
    import p4a_distribution as runtime

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DISTRIBUTIONS = Path(__file__).with_name('runtime-distributions.json')
SITE = ROOT / '.venv/lib/python3.13/site-packages'
# Files the packaged app cannot do without (the AGPL text itself ships as myai/LICENSE, see package_notices).
REQUIRED_SOURCES = (
    'myai/app/application.py',
    'licenses/ACKNOWLEDGMENTS.md',
    'licenses/nod/LICENSE',
    'licenses/nod/NOTICE',
    'licenses/nod/SOURCES.json',
)


def base_pins(native_pins):
    return {
        'pydantic': '2.14.3',
        'pydantic-core': '2.50.4',
        'annotated-types': '0.8.0',
        'typing-extensions': '4.16.0',
        'typing-inspection': '0.4.5',
        'six': '1.17.0',
        **native_pins,
    }


def norm(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def safe_relative(name):
    raw = str(name)
    p = PurePosixPath(raw)
    if p.is_absolute() or PureWindowsPath(raw).drive or '\\' in raw or '\x00' in raw or not p.parts or '..' in p.parts:
        raise ValueError('Unsicherer Dateipfad: ' + str(name))
    return p


def regular(root, rel):
    rel = safe_relative(rel)
    p = root.joinpath(*rel.parts)
    for parent in (p, *p.parents):
        if parent == root.parent:
            break
        if parent.is_symlink():
            raise ValueError('Symlink im Eingang: ' + str(parent))
    if not p.is_file():
        raise ValueError('Eingangsdatei fehlt: ' + str(p))
    return p


def app_sources(names, root=ROOT):
    """Hash the tracked files that the app packages (see tools/source_files.py)."""
    selected = {name: runtime._sha(regular(Path(root), name)) for name in names}
    if not set(REQUIRED_SOURCES) <= selected.keys():
        raise ValueError('Quelldateien oder Lizenzdateien fehlen')
    return selected


def required_distributions(arch='x86_64', *, native_pins, evidence=RUNTIME_DISTRIBUTIONS):
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    data = json.loads(evidence.read_text(encoding='utf-8'))
    if not data.get('all_stages_passed'):
        raise ValueError('Desktop-Beleg nicht erfolgreich')
    result = {norm(k): v for k, v in data['imported_distributions'].items()}
    lock = (ROOT / 'requirements-demo.lock').read_text()
    pins = {norm(name): version for name, version in re.findall(r'^([\w_.-]+)==([^\s]+)', lock, re.M)}
    environment = default_environment()
    environment.update(
        sys_platform='android',
        platform_system='Android',
        platform_machine='x86_64' if arch == 'x86_64' else 'aarch64',
        extra='',
    )
    # Imported modules alone miss late HTTP/TLS dependencies. Include active
    # runtime requirements of this bounded core, keeping its known sync-only
    # SQLAlchemy fallback rather than accidentally requiring native Greenlet.
    pending = list(result)
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        dist = metadata.distribution(name)
        if dist.version != pins.get(name):
            raise ValueError('Installierter Paketpin widerspricht: ' + name)
        for raw in dist.requires or []:
            requirement = Requirement(raw)
            if requirement.marker and not requirement.marker.evaluate(environment):
                continue
            dependency = norm(requirement.name)
            if name == 'sqlalchemy' and dependency == 'greenlet':
                continue
            version = pins.get(dependency)
            if version is None or (requirement.specifier and version not in requirement.specifier):
                raise ValueError('Nicht erfüllte Laufzeitabhängigkeit: ' + raw)
            result[dependency] = version
            pending.append(dependency)
    for name, version in base_pins(native_pins).items():
        key = norm(name)
        if key in result and result.pop(key) != version:
            raise ValueError('Gebauter Paketpin stimmt nicht: ' + name)
    result['tzdata'] = '2026.6'
    for name, version in result.items():
        if not re.search(
            r'^' + re.escape(name).replace(r'\-', '[-_.]') + r'==' + re.escape(version) + r'(?:\s|$)', lock, re.M | re.I
        ):
            raise ValueError('Produkt-Lock enthält Pin nicht: ' + name)
    return result


def installed_versions(site):
    # Metadata caches can retain an empty listing when a bundle is populated
    # within the filesystem timestamp resolution of the initial inspection.
    metadata.MetadataPathFinder.invalidate_caches()
    result = {}
    for d in metadata.distributions(path=[str(site)]):
        name = norm(d.metadata['Name'])
        if name in result:
            raise ValueError('Doppelte Paketmetadaten: ' + name)
        result[name] = d.version
    return result


def collect_pure(site, destination, requirements):
    """Copy only recorded site-packages files, preserving existing bundle files."""
    site = Path(site)
    destination = Path(destination)
    existing = installed_versions(destination)
    records = {}
    for name, version in sorted(requirements.items()):
        if name in existing:
            if existing[name] != version:
                raise ValueError('Bundle-Pin widerspricht: ' + name)
            records[name] = {'version': version, 'already_in_bundle': True}
            continue
        matches = [d for d in metadata.distributions(path=[str(site)]) if norm(d.metadata['Name']) == name]
        if len(matches) != 1 or matches[0].version != version or matches[0].files is None:
            raise ValueError('Quellpaket oder Version fehlt: ' + name)
        dist = matches[0]
        files, omitted = {}, {}
        for entry in dist.files:
            raw = str(entry)
            # Wheel scripts outside site-packages are never bundled.
            path = PurePosixPath(raw)
            if path.parts and path.parts[0] == '..':
                continue
            rel = safe_relative(raw)
            if '__pycache__' in rel.parts or rel.suffix in ('.pyc', '.pyo'):
                continue
            source = regular(site, rel)
            digest = runtime._sha(source)
            if entry.hash is not None:
                recorded = hashlib.new(entry.hash.mode, source.read_bytes()).digest()
                encoded = base64.urlsafe_b64encode(recorded).rstrip(b'=').decode('ascii')
                if encoded != entry.hash.value:
                    raise ValueError('Installierter RECORD-Hash stimmt nicht: ' + raw)
            native = rel.suffix.lower() in ('.so', '.pyd', '.dll', '.dylib') or source.read_bytes()[:4] == b'\x7fELF'
            if native:
                if (
                    name == 'sqlalchemy'
                    and version == '2.0.57'
                    and rel.parts[:2] == ('sqlalchemy', 'cyextension')
                    and rel.suffix == '.so'
                ):
                    omitted[raw] = digest
                    continue
                raise ValueError('Native Hostdatei im Pure-Paket: ' + raw)
            files[raw] = digest
        if not files or not any('.dist-info/' in p and p.endswith('METADATA') for p in files):
            raise ValueError('Paketmetadaten fehlen: ' + name)
        for raw, digest in files.items():
            source = regular(site, raw)
            target = destination.joinpath(*safe_relative(raw).parts)
            if os.path.lexists(target):
                raise ValueError('Bundle-Datei würde überschrieben: ' + raw)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as out, source.open('rb') as inp:
                shutil.copyfileobj(inp, out)
            if runtime._sha(source) != digest or runtime._sha(target) != digest:
                raise ValueError('Paketdatei während Kopie verändert: ' + raw)
        records[name] = {
            'version': version,
            'files': files,
            'omitted_sqlalchemy_native': omitted,
            'license_metadata': {
                k: v
                for k, v in files.items()
                if '.dist-info/' in k and ('license' in k.lower() or k.endswith('METADATA'))
            },
        }
    return records


def check_product_dist(dist, arch, manifest, *, native_pins, dist_name, sdk):
    files = runtime.check_dist(dist, arch, manifest, expected_name=dist_name)
    site = dist / ('_python_bundle__' + arch) / '_python_bundle/site-packages'
    versions = installed_versions(site)
    for name, version in base_pins(native_pins).items():
        if versions.get(norm(name)) != version:
            raise ValueError('Native/Basis-Pin fehlt: ' + name)
    for pattern in (
        'bcrypt/_bcrypt*.so',
        '_cffi_backend*.so',
        'cryptography/hazmat/bindings/_rust*.so',
        'numpy/_core/_multiarray_umath*.so',
    ):
        if not list(site.glob(pattern)):
            raise ValueError('Native Produktdatei fehlt: ' + pattern)
    readelf = Path(sdk) / 'ndk/28.2.13676358/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf'
    for pattern in (
        'bcrypt/_bcrypt*.so',
        '_cffi_backend*.so',
        'cryptography/hazmat/bindings/_rust*.so',
        'numpy/_core/_multiarray_umath*.so',
        'pydantic_core/_pydantic_core.so',
    ):
        for extension in site.glob(pattern):
            output = subprocess.check_output(
                [str(readelf), '--dynamic', str(extension)], env={'PATH': '/usr/bin:/bin'}, text=True, timeout=15
            )
            if 'libpython3.13.so' not in re.findall(r'\(NEEDED\).*?\[([^]]+)\]', output):
                raise ValueError('Explizite Android-libpython-Verknüpfung fehlt: ' + str(extension))
    return files


def make_product_manifest(dist, arch, receipt_bytes, *, native_pins, dist_name, sdk):
    """Bind a locally built and checked distribution to its finalized build receipt."""
    receipt = json.loads(receipt_bytes)
    runtime.check_receipt(receipt, arch)
    if receipt.get('product_native_pins') != native_pins or '--dist-name=' + dist_name not in receipt['p4a_args']:
        raise ValueError('Build-Receipt gehört zu einer anderen Produktdistribution')
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError('Erwarteter realer Distributionsordner fehlt')
    manifest = {
        'arch': arch,
        'receipt_sha256': hashlib.sha256(receipt_bytes).hexdigest(),
        'files': runtime.inventory(dist),
    }
    check_product_dist(dist, arch, manifest, native_pins=native_pins, dist_name=dist_name, sdk=sdk)
    return manifest
