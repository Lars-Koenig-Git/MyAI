// Native EmbeddingGemma 2 encoder for MyAI on Android, loaded with ctypes.
// Uses the libonnxruntime.so already shipped for speech and the Gemma BPE
// tokenizer in tokenizer.hpp. Every call returns 0 on success; nothing throws
// across the C boundary.

#include <onnxruntime_cxx_api.h>

#include <cmath>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "tokenizer.hpp"

namespace {

constexpr int kDimension = 768;

struct Recall {
  Ort::Env env{ORT_LOGGING_LEVEL_ERROR, "myai-recall"};
  std::unique_ptr<Ort::Session> session;
  std::unique_ptr<myai::Tokenizer> tokenizer;
  std::vector<std::string> input_names;
  int max_tokens = 0;
};

std::string text_of(const char* data, int length) { return std::string(data, static_cast<size_t>(length)); }

}  // namespace

extern "C" {

// The tokenizer table arrives as bytes the caller has verified (SHA-256 in its header).
void* myai_recall_open(const char* model, const char* table, int table_size, int threads, int max_tokens) {
  if (model == nullptr || table == nullptr || table_size <= 0 || threads < 1 || max_tokens < 2) return nullptr;
  try {
    auto recall = std::make_unique<Recall>();
    Ort::SessionOptions options;
    options.SetIntraOpNumThreads(threads);
    options.SetInterOpNumThreads(1);
    options.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
    recall->session = std::make_unique<Ort::Session>(recall->env, model, options);
    recall->tokenizer = std::make_unique<myai::Tokenizer>(table, static_cast<size_t>(table_size));
    Ort::AllocatorWithDefaultOptions allocator;
    for (size_t i = 0; i < recall->session->GetInputCount(); ++i)
      recall->input_names.push_back(recall->session->GetInputNameAllocated(i, allocator).get());
    recall->max_tokens = max_tokens;
    return recall.release();
  } catch (...) {
    return nullptr;
  }
}

void myai_recall_close(void* handle) { delete static_cast<Recall*>(handle); }

// Token ids of UTF-8 text; returns the count (may exceed capacity) or -1.
int myai_recall_tokens(void* handle, const char* text, int length, int add_special, int32_t* out, int capacity) {
  if (handle == nullptr || length < 0 || capacity < 0 || (text == nullptr && length > 0) ||
      (out == nullptr && capacity > 0))
    return -1;
  try {
    const auto ids = static_cast<Recall*>(handle)->tokenizer->encode(text_of(text, length), add_special != 0);
    for (size_t i = 0; i < ids.size() && static_cast<int>(i) < capacity; ++i) out[i] = ids[i];
    return static_cast<int>(ids.size());
  } catch (...) {
    return -1;
  }
}

// Text of token ids without special tokens; returns the byte length (may exceed capacity) or -1.
int myai_recall_decode(void* handle, const int32_t* ids, int count, char* out, int capacity) {
  if (handle == nullptr || count < 0 || capacity < 0 || (ids == nullptr && count > 0) ||
      (out == nullptr && capacity > 0))
    return -1;
  try {
    const auto text = static_cast<Recall*>(handle)->tokenizer->decode(std::vector<int32_t>(ids, ids + count));
    std::memcpy(out, text.data(), std::min<size_t>(text.size(), static_cast<size_t>(capacity)));
    return static_cast<int>(text.size());
  } catch (...) {
    return -1;
  }
}

// Embed one prompt (prefix already added) into 768 floats; truncates like the desktop tokenizer.
int myai_recall_embed(void* handle, const char* text, int length, float* out) {
  if (handle == nullptr || length < 0 || (text == nullptr && length > 0) || out == nullptr) return -1;
  try {
    auto* recall = static_cast<Recall*>(handle);
    auto ids = recall->tokenizer->encode(text_of(text, length), true);
    if (static_cast<int>(ids.size()) > recall->max_tokens) {
      // Hugging Face truncation keeps the leading tokens and the template's final EOS.
      const int32_t eos = ids.back();
      ids.resize(static_cast<size_t>(recall->max_tokens));
      ids.back() = eos;
    }
    std::vector<int64_t> input(ids.begin(), ids.end()), mask(ids.size(), 1);
    const int64_t shape[2] = {1, static_cast<int64_t>(ids.size())};
    const int64_t empty_shape[2] = {0, 512};
    float empty = 0.0f;
    auto memory = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    std::vector<Ort::Value> values;
    std::vector<const char*> names;
    for (const auto& name : recall->input_names) {
      names.push_back(name.c_str());
      if (name == "input_ids") {
        values.push_back(Ort::Value::CreateTensor<int64_t>(memory, input.data(), input.size(), shape, 2));
      } else if (name == "attention_mask") {
        values.push_back(Ort::Value::CreateTensor<int64_t>(memory, mask.data(), mask.size(), shape, 2));
      } else {
        values.push_back(Ort::Value::CreateTensor<float>(memory, &empty, 0, empty_shape, 2));
      }
    }
    const char* output = "sentence_embedding";
    auto result = recall->session->Run(Ort::RunOptions{nullptr}, names.data(), values.data(), values.size(), &output, 1);
    const auto shape_out = result[0].GetTensorTypeAndShapeInfo().GetShape();
    if (shape_out.size() != 2 || shape_out[0] != 1 || shape_out[1] != kDimension) return -1;
    std::memcpy(out, result[0].GetTensorData<float>(), kDimension * sizeof(float));
    return 0;
  } catch (...) {
    return -1;
  }
}

}  // extern "C"
