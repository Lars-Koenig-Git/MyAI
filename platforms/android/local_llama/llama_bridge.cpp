#include "llama.h"

#include <algorithm>
#include <atomic>
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <string>
#include <vector>

namespace {
constexpr int kMaxInput = 1024 * 1024;
constexpr int kMaxContext = 131072;
constexpr int kBatch = 256;
struct Cancel {
    int (*fn)(void *);
    void *data;
    std::atomic_bool stopped{false};
    bool check() {
        if (stopped.load()) return true;
        if (fn && fn(data)) { stopped.store(true); return true; }
        return false;
    }
};
bool abort_decode(void *p) { return static_cast<Cancel *>(p)->check(); }
bool progress(float, void *p) { return !static_cast<Cancel *>(p)->check(); }
struct Model {
    llama_model *weights;
    int context;
    int threads;
};
std::once_flag backend_once;
using Context = std::unique_ptr<llama_context, decltype(&llama_free)>;
using Sampler = std::unique_ptr<llama_sampler, decltype(&llama_sampler_free)>;
}

// The caller serializes answer and close on each handle, and must not close a
// handle while it is in use. Different handles may be used concurrently.
extern "C" __attribute__((visibility("default")))
void *myai_llama_open(const char *path, int context, int threads,
                      int (*cancel)(void *), void *userdata) {
    try {
        if (!path || !*path || strnlen(path, 4097) > 4096 || context < 32 ||
            context > kMaxContext || threads < 1 || threads > 128) return nullptr;
        Cancel state{cancel, userdata};
        if (state.check()) return nullptr;
        std::call_once(backend_once, [] { llama_backend_init(); });
        auto params = llama_model_default_params();
        params.n_gpu_layers = 0;
        params.progress_callback = progress;
        params.progress_callback_user_data = &state;
        llama_model *weights = llama_model_load_from_file(path, params);
        if (!weights) return nullptr;
        if (state.check()) { llama_model_free(weights); return nullptr; }
        auto *result = new (std::nothrow) Model{weights, context, threads};
        if (!result) llama_model_free(weights);
        return result;
    } catch (...) { return nullptr; }
}

extern "C" __attribute__((visibility("default")))
void myai_llama_close(void *handle) {
    auto *model = static_cast<Model *>(handle);
    if (model) { llama_model_free(model->weights); delete model; }
}

extern "C" __attribute__((visibility("default")))
int myai_llama_answer(void *handle, const char *const *roles,
                      const char *const *texts, int count, int max_tokens,
                      int (*cancel)(void *), void *userdata,
                      char *output, int capacity) {
    if (output && capacity > 0) output[0] = '\0';
    try {
        if (!handle || !roles || !texts || !output || capacity < 1 ||
            capacity > kMaxInput || count < 1 || count > 1024 ||
            max_tokens < 1 || max_tokens > kMaxContext) return -1;
        Cancel state{cancel, userdata};
        if (state.check()) return -2;
        auto *model = static_cast<Model *>(handle);
        std::vector<llama_chat_message> messages;
        size_t total = 0;
        for (int i = 0; i < count; ++i) {
            if (!roles[i] || !texts[i]) return -1;
            size_t role_len = strnlen(roles[i], 33);
            size_t text_len = strnlen(texts[i], kMaxInput + 1);
            if (role_len > 32 || text_len > kMaxInput ||
                (std::strcmp(roles[i], "system") && std::strcmp(roles[i], "user") &&
                 std::strcmp(roles[i], "assistant"))) return -1;
            total += role_len + text_len;
            if (total > kMaxInput) return -1;
            messages.push_back({roles[i], texts[i]});
        }
        const char *tmpl = llama_model_chat_template(model->weights, nullptr);
        std::string prompt;
        if (tmpl && *tmpl) {
            // An unsupported model template is an error, not a silent format change.
            int n = llama_chat_apply_template(tmpl, messages.data(), messages.size(), true, nullptr, 0);
            if (n < 0 || n > kMaxInput) return -1;
            std::vector<char> formatted(static_cast<size_t>(n) + 1);
            int written = llama_chat_apply_template(tmpl, messages.data(), messages.size(), true,
                                                     formatted.data(), static_cast<int>(formatted.size()));
            if (written < 0 || written != n) return -1;
            prompt.assign(formatted.data(), static_cast<size_t>(written));
        } else {
            // Explicit fallback for models without template metadata (e.g. fixtures).
            for (const auto &m : messages) {
                prompt += "<|im_start|>"; prompt += m.role; prompt += '\n';
                prompt += m.content; prompt += "<|im_end|>\n";
            }
            prompt += "<|im_start|>assistant\n";
            if (prompt.size() > kMaxInput) return -1;
        }
        if (state.check()) return -2;
        auto *vocab = llama_model_get_vocab(model->weights);
        int n = llama_tokenize(vocab, prompt.data(), static_cast<int>(prompt.size()), nullptr, 0, true, true);
        if (n >= 0 || n == INT32_MIN) return -1;
        n = -n;
        if (n > model->context || max_tokens > model->context - n) return -3;
        std::vector<llama_token> tokens(static_cast<size_t>(n));
        if (llama_tokenize(vocab, prompt.data(), static_cast<int>(prompt.size()), tokens.data(), n, true, true) != n) return -1;
        auto params = llama_context_default_params();
        params.n_ctx = model->context;
        params.n_batch = kBatch;
        params.n_ubatch = kBatch;
        params.n_threads = model->threads;
        params.n_threads_batch = model->threads;
        params.abort_callback = abort_decode;
        params.abort_callback_data = &state;
        params.offload_kqv = false;
        params.op_offload = false;
        Context ctx(llama_init_from_model(model->weights, params), llama_free);
        if (!ctx) return state.check() ? -2 : -1;
        if (static_cast<uint32_t>(n + max_tokens) > llama_n_ctx(ctx.get())) return -3;
        Sampler sampler(llama_sampler_init_greedy(), llama_sampler_free);
        if (!sampler) return -1;
        for (int pos = 0; pos < n; pos += kBatch) {
            if (state.check()) return -2;
            int rc = llama_decode(ctx.get(), llama_batch_get_one(tokens.data() + pos, std::min(kBatch, n - pos)));
            if (rc != 0) return (rc == 2 || state.check()) ? -2 : -1;
        }
        int used = 0;
        for (int i = 0; i < max_tokens; ++i) {
            if (state.check()) return -2;
            llama_token token = llama_sampler_sample(sampler.get(), ctx.get(), -1);
            if (llama_vocab_is_eog(vocab, token)) return used;
            int size = llama_token_to_piece(vocab, token, output + used, capacity - used - 1, 0, false);
            if (size < 0) { output[used] = '\0'; return -4; }
            used += size;
            output[used] = '\0';
            if (i + 1 == max_tokens) return used;
            int rc = llama_decode(ctx.get(), llama_batch_get_one(&token, 1));
            if (rc != 0) return (rc == 2 || state.check()) ? -2 : -1;
        }
        return used;
    } catch (...) { return -1; }
}
