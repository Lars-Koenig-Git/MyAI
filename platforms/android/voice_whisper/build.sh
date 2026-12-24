#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: build.sh --archive PATH --ndk PATH --cmake PATH --output-dir PATH

Build the pinned whisper.cpp adapter for x86_64 and arm64-v8a. The output
directory must be empty; it is created if needed and contains only the two
finished shared libraries after the temporary build files are removed.
EOF
}

archive=
ndk=
cmake=
output_dir=
while (($#)); do
  case "$1" in
    --archive|--ndk|--cmake|--output-dir)
      if (($# < 2)) || [[ -z "$2" || "$2" == --* ]]; then
        printf 'Missing value for %s\n' "$1" >&2
        usage >&2
        exit 2
      fi
      case "$1" in
        --archive) archive=$2 ;;
        --ndk) ndk=$2 ;;
        --cmake) cmake=$2 ;;
        --output-dir) output_dir=$2 ;;
      esac
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

for name in archive ndk cmake output_dir; do
  if [[ -z "${!name}" ]]; then
    printf 'Required option missing: --%s\n' "${name//_/-}" >&2
    usage >&2
    exit 2
  fi
done

script_dir=$(cd "$(dirname "$0")" && pwd)
expected_archive_sha256=bd4d9a164a0aa0e7ba8122f46ae582372312fc83967dc23a6942f0fb82f0989d
expected_ndk_revision=28.2.13676358
expected_cmake_version=4.4.5
expected_source_dir=whisper.cpp-f92e1e4d1056700c39d4e86c1140f0a088fe1ab6

if [[ ! -f "$archive" ]]; then
  printf 'Whisper source archive not found: %s\n' "$archive" >&2
  exit 1
fi
if [[ ! -f "$ndk/source.properties" || ! -f "$ndk/build/cmake/android.toolchain.cmake" ]]; then
  printf 'NDK root must contain source.properties and build/cmake/android.toolchain.cmake: %s\n' "$ndk" >&2
  exit 1
fi
if [[ ! -x "$cmake" ]]; then
  printf 'CMake executable not found or not executable: %s\n' "$cmake" >&2
  exit 1
fi
archive=$(realpath "$archive")
ndk=$(cd "$ndk" && pwd)
cmake=$(realpath "$cmake")

printf '%s  %s\n' "$expected_archive_sha256" "$archive" | sha256sum --check --status || {
  printf 'Whisper archive SHA-256 does not match the pinned source.\n' >&2
  exit 1
}
ndk_revision=$(sed -n 's/^Pkg.Revision = //p' "$ndk/source.properties")
if [[ "$ndk_revision" != "$expected_ndk_revision" ]]; then
  printf 'Expected Android NDK %s; found %s.\n' "$expected_ndk_revision" "${ndk_revision:-unknown}" >&2
  exit 1
fi
cmake_version=$("$cmake" --version | sed -n '1s/^cmake version //p')
if [[ "$cmake_version" != "$expected_cmake_version" ]]; then
  printf 'Expected CMake %s; found %s.\n' "$expected_cmake_version" "${cmake_version:-unknown}" >&2
  exit 1
fi

mkdir -p "$output_dir"
if [[ -n "$(find "$output_dir" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  printf 'Output directory must be empty: %s\n' "$output_dir" >&2
  exit 1
fi
output_dir=$(cd "$output_dir" && pwd)
work=$(mktemp -d "$output_dir/.whisper-build.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
tar -xzf "$archive" -C "$work"
source_dir="$work/$expected_source_dir"
if [[ ! -f "$source_dir/CMakeLists.txt" ]]; then
  printf 'Pinned source archive is missing expected top-level directory %s.\n' "$expected_source_dir" >&2
  exit 1
fi

for abi in x86_64 arm64-v8a; do
  "$cmake" -S "$script_dir" -B "$work/build-$abi" \
    -DCMAKE_TOOLCHAIN_FILE="$ndk/build/cmake/android.toolchain.cmake" \
    -DANDROID_ABI="$abi" -DANDROID_PLATFORM=android-26 -DANDROID_STL=c++_static \
    -DCMAKE_BUILD_TYPE=Release -DWHISPER_SOURCE="$source_dir"
  "$cmake" --build "$work/build-$abi" --parallel 4
  install -m 755 "$work/build-$abi/libmyai_whisper.so" "$work/libmyai_whisper-$abi.so"
done

mkdir -p "$output_dir/x86_64" "$output_dir/arm64-v8a"
install -m 755 "$work/libmyai_whisper-x86_64.so" "$output_dir/x86_64/libmyai_whisper.so"
install -m 755 "$work/libmyai_whisper-arm64-v8a.so" "$output_dir/arm64-v8a/libmyai_whisper.so"
sha256sum "$output_dir/x86_64/libmyai_whisper.so" "$output_dir/arm64-v8a/libmyai_whisper.so"
