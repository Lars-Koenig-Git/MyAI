#include "whisper.h"
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <new>
#include <thread>
#include <vector>

namespace {
void quiet_log(enum ggml_log_level, const char *, void *) {}
struct Cancellation { int (*callback)(void *); void *user; };
bool abort_inference(void *p) {
    auto *c = static_cast<Cancellation *>(p);
    return c->callback && c->callback(c->user) != 0;
}
}
extern "C" {
__attribute__((visibility("default"))) void *myai_whisper_create(const char *model) {
    if (!model || !*model) return nullptr;
    whisper_log_set(quiet_log, nullptr);
    auto params = whisper_context_default_params();
    params.use_gpu = false;
    return whisper_init_from_file_with_params(model, params);
}
__attribute__((visibility("default"))) void myai_whisper_destroy(void *context) {
    if (context) whisper_free(static_cast<whisper_context *>(context));
}
__attribute__((visibility("default"))) int myai_whisper_transcribe(
    void *context, const int16_t *pcm, int count, const char *language,
    int (*cancel)(void *), void *user, char *out, int capacity) {
    if (!out || capacity <= 0) return 1;
    out[0] = '\0';
    if (!context || !pcm || count <= 0) return 1;
    try {
        Cancellation cancellation{cancel, user};
        if (abort_inference(&cancellation)) return 2;
        std::vector<float> samples(static_cast<size_t>(count));
        for (int i = 0; i < count; ++i) samples[i] = pcm[i] / 32768.0f;
        auto params = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
        const unsigned int cpus = std::thread::hardware_concurrency();
        params.n_threads = static_cast<int>(std::min(8u, std::max(1u, cpus)));
        params.language = language && *language ? language : "auto";
        params.print_realtime = false;
        params.print_progress = false;
        params.print_timestamps = false;
        params.print_special = false;
        params.no_timestamps = true;
        params.abort_callback = abort_inference;
        params.abort_callback_user_data = &cancellation;
        auto *ctx = static_cast<whisper_context *>(context);
        if (whisper_full(ctx, params, samples.data(), count) != 0 || abort_inference(&cancellation)) return 2;
        size_t used = 0;
        const int segments = whisper_full_n_segments(ctx);
        for (int i = 0; i < segments; ++i) {
            const char *segment = whisper_full_get_segment_text(ctx, i);
            if (!segment) continue;
            const size_t len = std::strlen(segment);
            if (len >= static_cast<size_t>(capacity) - used) { out[0] = '\0'; return 3; }
            std::memcpy(out + used, segment, len);
            used += len;
        }
        out[used] = '\0';
        return 0;
    } catch (...) { out[0] = '\0'; return 4; }
}
}
