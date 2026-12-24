# MyAI Android llama.cpp bridge

This CPU-only adapter uses official llama.cpp b11556 (runs Ternary Bonsai), commit
`a9d27ac693ff0a1d3cba449c912c2b891904a4c7`, MIT licensed; see
[LLAMA-LICENSE.txt](LLAMA-LICENSE.txt). Source archive:
`https://github.com/ggml-org/llama.cpp/archive/refs/tags/b11556.tar.gz`
SHA-256: `42472f55e3c83977e2475a47f3609ac6f25953f7883811ed7496fcdcdf49da9a`.
Model weights are separate and require their own provenance and license review.

Build with the already downloaded archive, NDK r28c (28.2.13676358), CMake
4.4.5 and an empty output directory:

```
./platforms/android/local_llama/build.sh --archive /path/to/source.tar.gz \
  --ndk /path/to/ndk/28.2.13676358 --cmake /path/to/cmake \
  --output-dir /path/to/empty-output
```

The build produces `x86_64/libmyai_llama.so` and
`arm64-v8a/libmyai_llama.so` for API 26, baseline CPU, static C++ runtime,
without GPU, server, common tools or curl. It uses at most two build jobs and
verifies the source archive and tool versions. No model or network code is
bundled. The adapter does not download models.

The C ABI consists of `myai_llama_open`, `myai_llama_answer`, and
`myai_llama_close`. The caller must serialize answer and close on each handle;
different handles may be used concurrently. A callback returns nonzero to
cancel, and must be safe to call from the inference threads. `open` returns a
null pointer on error or cancellation. `answer` returns the number of bytes
written excluding the terminating NUL; -1 is failure, -2 cancellation, -3
context overflow, -4 insufficient output capacity. Discard output on any
negative result and validate UTF-8 at the caller. The requested generation limit
is a normal stopping condition. Input is limited to 1 MiB and 1024 messages;
the output buffer is at most 1 MiB. Only system, user and assistant roles are
accepted. The model's embedded chat template is used when available; an
unsupported template fails. Only when metadata is missing is a ChatML fallback
used. Every answer creates and frees its own inference context, reusing model
weights without reusing conversation state. A model must allow both prompt and
requested maximum tokens within the configured context.
