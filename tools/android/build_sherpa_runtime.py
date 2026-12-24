#!/usr/bin/env python3
"""Build the pinned Android Sherpa JNI and collect its corresponding notices."""

import argparse
from hashlib import file_digest
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile


PINS = Path(__file__).with_name('sherpa-runtime-inputs.json')
ABIS = ('arm64-v8a', 'x86_64')
JNI = 'libsherpa-onnx-jni.so'
ORT = 'libonnxruntime.so'


def _open_pinned(path, sha256):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Missing or linked runtime input: ' + path.name)
    stream = path.open('rb')
    try:
        if file_digest(stream, 'sha256').hexdigest() != sha256:
            raise ValueError('Different runtime input: ' + path.name)
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def _extract_source(inputs, row, destination):
    with _open_pinned(inputs / row['file'], row['sha256']) as stream:
        if row['file'].endswith('.zip'):
            with ZipFile(stream) as archive:
                files = [entry for entry in archive.infolist() if not stat.S_ISLNK(entry.external_attr >> 16)]
                archive.extractall(destination, members=files)
        else:
            with tarfile.open(fileobj=stream, mode='r:gz') as archive:
                files = (entry for entry in archive if entry.isfile() or entry.isdir())
                archive.extractall(destination, members=files, filter='data')
    (source,) = destination.iterdir()
    if not source.is_dir() or source.is_symlink():
        raise ValueError('Expected one source directory in ' + row['file'])
    return source


def _extract_ort(package, abi, destination, notices, pins):
    with _open_pinned(package, pins['nuget_sha256']) as stream, ZipFile(stream) as nuget:
        aar = io.BytesIO(nuget.read('runtimes/android/native/onnxruntime.aar'))
        if file_digest(aar, 'sha256').hexdigest() != pins['aar_sha256']:
            raise ValueError('Unexpected Android archive inside the NuGet package.')
        aar.seek(0)
        with ZipFile(aar) as archive:
            for entry in archive.namelist():
                if entry.startswith('headers/') or entry == f'jni/{abi}/{ORT}':
                    archive.extract(entry, destination)
        for filename, digest in pins['notices_sha256'].items():
            target = notices / ('ONNXRUNTIME-' + filename)
            target.write_bytes(nuget.read(filename))
            with _open_pinned(target, digest):
                pass


def build(inputs, cmake, ninja, ndk, abi, output):
    pins = json.loads(PINS.read_text(encoding='utf-8'))
    if output.exists() or output.is_symlink():
        raise ValueError('The runtime output path must be new.')
    cmake = cmake.resolve(strict=True)
    ninja = ninja.resolve(strict=True)
    ndk = ndk.resolve(strict=True)
    versions = (
        subprocess.check_output([cmake, '--version'], text=True).splitlines()[0],
        subprocess.check_output([ninja, '--version'], text=True).strip(),
    )
    if versions != ('cmake version ' + pins['cmake_version'], pins['ninja_version']):
        raise ValueError('Use the pinned CMake and Ninja versions.')
    if 'Pkg.Revision = ' + pins['ndk_version'] not in (ndk / 'source.properties').read_text().splitlines():
        raise ValueError('Use the pinned Android NDK.')
    with TemporaryDirectory(prefix='myai-sherpa-', dir=output.parent) as temporary:
        scratch = Path(temporary).resolve()
        candidate = scratch / 'prepared'
        notices = candidate / 'notices'
        notices.mkdir(parents=True)
        sources = {}
        for name, row in pins['source_inputs'].items():
            sources[name] = _extract_source(inputs, row, scratch / name)
            for filename in row['notices']:
                target = notices / (name + '-' + filename.replace('/', '-'))
                shutil.copyfile(sources[name] / filename, target)
        ort = scratch / 'ort'
        _extract_ort(inputs / 'onnxruntime.nupkg', abi, ort, notices, pins['onnxruntime'])
        ort_native = ort / 'jni' / abi
        env = os.environ.copy()
        env.update(
            LC_ALL='C',
            SOURCE_DATE_EPOCH='0',
            SHERPA_ONNXRUNTIME_LIB_DIR=str(ort_native),
            SHERPA_ONNXRUNTIME_INCLUDE_DIR=str(ort / 'headers'),
        )
        flags = [
            f'-DFETCHCONTENT_SOURCE_DIR_{name.upper()}={path}' for name, path in sources.items() if name != 'source'
        ]
        reproducible_paths = shlex.join((f'-ffile-prefix-map={scratch}=.', f'-ffile-prefix-map={ndk}=android-ndk'))
        objects = scratch / 'build'
        subprocess.run(
            [
                cmake,
                '-S',
                sources['source'],
                '-B',
                objects,
                '-G',
                'Ninja',
                f'-DCMAKE_MAKE_PROGRAM={ninja}',
                f'-DCMAKE_TOOLCHAIN_FILE={ndk / "build/cmake/android.toolchain.cmake"}',
                f'-DANDROID_ABI={abi}',
                f'-DANDROID_PLATFORM=android-{pins["android_api"]}',
                f'-DCMAKE_C_FLAGS={reproducible_paths}',
                f'-DCMAKE_CXX_FLAGS={reproducible_paths}',
                '-DFETCHCONTENT_FULLY_DISCONNECTED=ON',
                *pins['cmake_options'],
                *flags,
            ],
            env=env,
            check=True,
        )
        subprocess.run(
            [cmake, '--build', objects, '--target', 'sherpa-onnx-jni', '--parallel', '6'], env=env, check=True
        )
        strip = ndk / 'toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip'
        subprocess.run([strip, '--strip-unneeded', '-o', candidate / JNI, objects / 'lib' / JNI], check=True)
        shutil.copyfile(ort_native / ORT, candidate / ORT)
        files = {candidate / name: digest for name, digest in pins['outputs'][abi].items()}
        files.update((notices / name, digest) for name, digest in pins['notices'].items())
        for filename, digest in files.items():
            with _open_pinned(filename, digest):
                pass
        shutil.copytree(candidate, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('inputs', 'cmake', 'ninja', 'ndk', 'output'):
        parser.add_argument('--' + option, type=Path, required=True)
    parser.add_argument('--arch', choices=ABIS, required=True)
    args = parser.parse_args()
    try:
        build(args.inputs, args.cmake, args.ninja, args.ndk, args.arch, args.output)
    except (ValueError, OSError, BadZipFile, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
