# Android meaning-search bridge

`libmyai_recall.so` runs the pinned EmbeddingGemma 2 model (`docs/memory-runtime.json`)
for `myai/memory_recall.py` on Android, where Python has no `onnxruntime` or
`tokenizers` package. `myai/app/android_recall.py` loads it with ctypes.

- `tokenizer.hpp`: the Gemma BPE tokenizer with byte fallback, read from the
  compact table `tokenizer.myai` that `tools/android/memory_assets.py` writes from
  `tokenizer.json`. The table carries the SHA-256 of its `tokenizer.json`;
  the Python adapter refuses a table of another tokenizer.
- `recall_bridge.cpp`: C functions `myai_recall_open`, `_tokens`, `_decode`,
  `_embed` and `_close` over the onnxruntime C++ API. Inputs are UTF-8 with an
  explicit length; nothing throws across the C boundary. Texts are truncated to
  the model limit like the desktop tokenizer; no text is logged.

The APK packager (`--memory`) builds the bridge with the NDK against the headers
and `libonnxruntime.so` of the pinned onnxruntime-android 1.23.2 AAR.
`tests/android/test_memory_assets.py` builds it for the host and compares tokens,
decoded text and vectors with the desktop path.
