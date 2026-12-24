# Android whisper.cpp bridge

This adapter accepts 16 kHz mono signed 16-bit PCM and produces UTF-8 text. The
caller owns the context and must serialize all use of it, including destruction.
The output is NUL terminated on success; on any error it is empty if a valid
output buffer was supplied. Return values: 0 success, 1 invalid arguments,
2 inference failure or cancellation, 3 output buffer too small, 4 exception. A
nonzero cancellation callback requests cancellation before, during, and after
inference. A null or empty language selects automatic detection. No audio or
transcript is logged. The loaded model is supplied by the caller and is not
part of this adapter.

## Build

Obtain the pinned [whisper.cpp source archive](https://github.com/ggml-org/whisper.cpp/archive/f92e1e4d1056700c39d4e86c1140f0a088fe1ab6.tar.gz),
then pass its path, an Android NDK r28c installation, CMake 4.4.5, and a new
disposable output directory:

```sh
platforms/android/voice_whisper/build.sh \
  --archive /path/to/whisper.cpp-f92e1e4d1056700c39d4e86c1140f0a088fe1ab6.tar.gz \
  --ndk /path/to/android-ndk-r28c \
  --cmake /path/to/cmake \
  --output-dir /tmp/myai-whisper-build
```

The script checks the archive SHA-256, NDK revision and CMake version before
building. It builds `x86_64` and `arm64-v8a` for Android API 26, Release, using
the static C++ runtime, CPU backend, `GGML_NATIVE=OFF` and `GGML_OPENMP=OFF`.
Temporary build files are removed when the command exits. The output directory
must be empty; it contains `x86_64/libmyai_whisper.so` and
`arm64-v8a/libmyai_whisper.so`. This keeps the result separate from the
repository's runtime assets so it can be inspected or discarded independently.

## Build receipt, 2026-11-18

- whisper.cpp commit `f92e1e4d1056700c39d4e86c1140f0a088fe1ab6`, archive SHA-256 `bd4d9a164a0aa0e7ba8122f46ae582372312fc83967dc23a6942f0fb82f0989d`.
- whisper.cpp and bundled ggml: MIT, see [WHISPER-LICENSE.txt](WHISPER-LICENSE.txt). The caller must package the applicable license notices with distribution.
- NDK r28c (28.2.13676358), CMake 4.4.5, API 26, Release, `c++_static`, CPU, `GGML_NATIVE=OFF`, `GGML_OPENMP=OFF`.
- Bridge source SHA-256 `f6d59741ee9b42ce0f466eb4da0f32511c51641e3db483c3f49cb3d54523086e`; CMake configuration SHA-256 `4a59e06387b96169d17fbea7500d05b00a9fe2722e989721b672e962113e1df2`.
- x86_64 `libmyai_whisper.so`: SHA-256 `d0aa48f65b432c1d5a1f2ee8693f07288aebbab91e38959c524e0ec18ef42f9e`.
- arm64-v8a `libmyai_whisper.so`: SHA-256 `c2234757ef71fa78d915de2c8d54d943be9e7b544131b8d9bf8b077b90ac4bcb`.
- ELF architecture and exported entry points checked with `readelf`; dynamic dependencies are Android `libc`, `libm` and `libdl` only. No inference, device, or acoustic test is claimed here.

On 2026-11-23 the build wrapper was made checkout-independent; its SHA-256 is
`b272adea15b271e3fffa8fdf7decc255fec2664ce71e39ad879119b024bf1a73`.

The wrapper source, build inputs, and output hashes above identify this build;
these binary hashes are evidence for this build, not a promise of reproducible
byte-for-byte builds across paths or toolchain versions.
