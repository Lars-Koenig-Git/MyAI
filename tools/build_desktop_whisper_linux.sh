#!/bin/sh
# Build the Linux desktop CLI from the pinned public whisper.cpp source archive.
set -eu
test "$#" -ge 3 && test "$#" -le 4 || { printf '%s\n' "Usage: $0 SOURCE_ARCHIVE CMAKE OUTPUT [baseline|avx2]" >&2; exit 2; }
archive=$(realpath -- "$1")
cmake=$(realpath -- "$2")
output=$(realpath -m -- "$3")
case ${4:-baseline} in
    baseline) extensions=OFF ;;
    avx2) extensions=ON ;;
    *) printf '%s\n' 'Unknown x86-64 build variant.' >&2; exit 2 ;;
esac
test -x "$cmake" && test ! -e "$output" && test ! -L "$output"
printf '%s  %s\n' bd4d9a164a0aa0e7ba8122f46ae582372312fc83967dc23a6942f0fb82f0989d "$archive" | sha256sum -c -
work=$(mktemp -d "${TMPDIR:-/tmp}/myai-whisper-linux.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
source="$work/whisper.cpp-f92e1e4d1056700c39d4e86c1140f0a088fe1ab6"
tar -xzf "$archive" -C "$work"
env -i PATH=/usr/bin:/bin SOURCE_DATE_EPOCH=1772323200 "$cmake" -S "$source" -B "$work/build" \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DCMAKE_SKIP_RPATH=ON \
    "-DCMAKE_C_FLAGS=-ffile-prefix-map=$work=/myai-build" \
    "-DCMAKE_CXX_FLAGS=-ffile-prefix-map=$work=/myai-build" \
    -DGGML_NATIVE=OFF -DGGML_BACKEND_DL=OFF -DGGML_SSE42="$extensions" -DGGML_AVX="$extensions" -DGGML_AVX2="$extensions" \
    -DGGML_BMI2="$extensions" -DGGML_FMA="$extensions" -DGGML_F16C="$extensions" -DGGML_OPENMP=OFF -DGGML_CCACHE=OFF \
    -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DWHISPER_CURL=OFF \
    -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON
env -i PATH=/usr/bin:/bin SOURCE_DATE_EPOCH=1772323200 "$cmake" --build "$work/build" --target whisper-cli -j 4
strip --strip-unneeded "$work/build/bin/whisper-cli"
dynamic=$(readelf -d "$work/build/bin/whisper-cli")
if printf '%s\n' "$dynamic" | grep -Eq 'RPATH|RUNPATH|Shared library: \[(libwhisper|libggml)'; then
    printf '%s\n' 'The desktop CLI must use the system runtime and must not look for sibling libraries.' >&2
    exit 1
fi
set -C
cat "$work/build/bin/whisper-cli" > "$output"
chmod 755 "$output"
sha256sum "$output"
