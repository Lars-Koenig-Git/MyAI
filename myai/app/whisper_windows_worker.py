"""Run the pinned CPU Whisper DLL with a private stdin/stdout pipe."""

import ctypes as c
import hashlib
from pathlib import Path
import struct
import sys

# Started by file path in an isolated interpreter, so the repository root is added by hand.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from myai.app.voice_process import (
    WHISPER_MODEL,
    WINDOWS_WHISPER_DIR,
    verify_windows_whisper,
    MAX_PROMPT_CHARS,
    valid_prompt,
    voice_asset_pin,
    whisper_audio_context,
)

MAX_PACKET = 3 + 4 * MAX_PROMPT_CHARS + 16000 * 30 * 2


# C types from whisper.h at whisper.cpp b5454 (MIT, docs/voice-notices).
# The binary manifest verifies the matching x64 DLL before launch.
class ContextParameters(c.Structure):
    _fields_ = [
        ('use_gpu', c.c_bool),
        ('flash_attn', c.c_bool),
        ('gpu_device', c.c_int),
        ('dtw_token_timestamps', c.c_bool),
        ('dtw_aheads_preset', c.c_int),
        ('dtw_n_top', c.c_int),
        ('dtw_n_heads', c.c_size_t),
        ('dtw_heads', c.c_void_p),
        ('dtw_mem_size', c.c_size_t),
    ]


class VadParameters(c.Structure):
    _fields_ = [
        ('threshold', c.c_float),
        ('min_speech_duration_ms', c.c_int),
        ('min_silence_duration_ms', c.c_int),
        ('max_speech_duration_s', c.c_float),
        ('speech_pad_ms', c.c_int),
        ('samples_overlap', c.c_float),
    ]


class DecodeParameters(c.Structure):
    _fields_ = [
        ('strategy', c.c_int),
        ('n_threads', c.c_int),
        ('n_max_text_ctx', c.c_int),
        ('offset_ms', c.c_int),
        ('duration_ms', c.c_int),
        ('translate', c.c_bool),
        ('no_context', c.c_bool),
        ('no_timestamps', c.c_bool),
        ('single_segment', c.c_bool),
        ('print_special', c.c_bool),
        ('print_progress', c.c_bool),
        ('print_realtime', c.c_bool),
        ('print_timestamps', c.c_bool),
        ('token_timestamps', c.c_bool),
        ('thold_pt', c.c_float),
        ('thold_ptsum', c.c_float),
        ('max_len', c.c_int),
        ('split_on_word', c.c_bool),
        ('max_tokens', c.c_int),
        ('debug_mode', c.c_bool),
        ('audio_ctx', c.c_int),
        ('tdrz_enable', c.c_bool),
        ('suppress_regex', c.c_char_p),
        ('initial_prompt', c.c_char_p),
        ('carry_initial_prompt', c.c_bool),
        ('prompt_tokens', c.c_void_p),
        ('prompt_n_tokens', c.c_int),
        ('language', c.c_char_p),
        ('detect_language', c.c_bool),
        ('suppress_blank', c.c_bool),
        ('suppress_nst', c.c_bool),
        ('temperature', c.c_float),
        ('max_initial_ts', c.c_float),
        ('length_penalty', c.c_float),
        ('temperature_inc', c.c_float),
        ('entropy_thold', c.c_float),
        ('logprob_thold', c.c_float),
        ('no_speech_thold', c.c_float),
        ('best_of', c.c_int),
        ('beam_size', c.c_int),
        ('patience', c.c_float),
        ('new_segment_callback', c.c_void_p),
        ('new_segment_callback_user_data', c.c_void_p),
        ('progress_callback', c.c_void_p),
        ('progress_callback_user_data', c.c_void_p),
        ('encoder_begin_callback', c.c_void_p),
        ('encoder_begin_callback_user_data', c.c_void_p),
        ('abort_callback', c.c_void_p),
        ('abort_callback_user_data', c.c_void_p),
        ('logits_filter_callback', c.c_void_p),
        ('logits_filter_callback_user_data', c.c_void_p),
        ('grammar_rules', c.c_void_p),
        ('n_grammar_rules', c.c_size_t),
        ('i_start_rule', c.c_size_t),
        ('grammar_penalty', c.c_float),
        ('vad', c.c_bool),
        ('vad_model_path', c.c_char_p),
        ('vad_params', VadParameters),
    ]


def load_library():
    directory = Path.cwd()
    backend = c.CDLL(str(directory / 'ggml.dll'))
    backend.ggml_backend_load_all_from_path.argtypes = (c.c_char_p,)
    backend.ggml_backend_load_all_from_path.restype = None
    backend.ggml_backend_load_all_from_path(str(directory).encode('utf-8'))
    library = c.CDLL(str(directory / 'whisper.dll'))
    functions = (
        ('context_default_params', ContextParameters, ()),
        ('full_default_params', DecodeParameters, (c.c_int,)),
        ('init_from_buffer_with_params_no_state', c.c_void_p, (c.c_void_p, c.c_size_t, ContextParameters)),
        ('init_state', c.c_void_p, (c.c_void_p,)),
        ('free_state', None, (c.c_void_p,)),
        ('free', None, (c.c_void_p,)),
        ('full_with_state', c.c_int, (c.c_void_p, c.c_void_p, DecodeParameters, c.POINTER(c.c_float), c.c_int)),
        ('full_n_segments_from_state', c.c_int, (c.c_void_p,)),
        ('full_get_segment_text_from_state', c.c_char_p, (c.c_void_p, c.c_int)),
    )
    for name, result, arguments in functions:
        function = getattr(library, f'whisper_{name}')
        function.restype = result
        function.argtypes = arguments
    return library


def load_model(library):
    pin = voice_asset_pin(WHISPER_MODEL)
    size = pin['bytes']
    with WHISPER_MODEL.open('rb') as source:
        # Bulk read into RAM. Many small C file reads across the WSL share
        # took seconds even when Windows already had the file cached.
        content = c.create_string_buffer(size)
        if source.readinto(content) != size or source.read(1):
            raise ValueError('Incomplete Whisper model')
    if hashlib.sha256(content).hexdigest() != pin['sha256']:
        raise ValueError('Unexpected Whisper model')
    params = library.whisper_context_default_params()
    params.use_gpu = False
    model = library.whisper_init_from_buffer_with_params_no_state(content, size, params)
    if not model:
        raise ValueError('Whisper model load failed')
    return model


def parse_packet(packet):
    """Language, recognition hint (bytes, may be empty) and 16-bit samples of one request."""
    language = {b'd': b'de', b'e': b'en', b'a': b'auto'}.get(packet[:1])
    if language is None or len(packet) < 5:
        raise ValueError('Invalid audio packet')
    (size,) = struct.unpack('!H', packet[1:3])
    hint = packet[3 : 3 + size]
    samples = packet[3 + size :]
    if len(hint) != size or len(samples) < 2 or len(samples) % 2:
        raise ValueError('Invalid audio packet')
    if hint:
        try:
            valid = valid_prompt(hint.decode('utf-8'))
        except UnicodeDecodeError:
            valid = False
        if not valid:
            raise ValueError('Invalid recognition hint')
    return language, hint, samples


def decode(library, model, packet, threads):
    language, hint, audio = parse_packet(packet)
    state = library.whisper_init_state(model)
    if not state:
        raise ValueError('Whisper state initialization failed')
    try:
        # Only weights stay alive across turns. A fresh state isolates the
        # recordings and preserves the CLI's per-recording decoding defaults.
        params = library.whisper_full_default_params(0)
        beam = library.whisper_full_default_params(1)
        params.strategy = beam.strategy
        params.beam_size = beam.beam_size
        params.n_threads = threads
        params.language = language
        params.initial_prompt = hint or None
        params.no_timestamps = True
        params.print_progress = params.print_timestamps = False
        count = len(audio) // 2
        params.audio_ctx = whisper_audio_context(count)
        pcm = (c.c_int16 * count).from_buffer_copy(audio)
        samples = (c.c_float * count)(*(sample / 32768 for sample in pcm))
        if library.whisper_full_with_state(model, state, params, samples, count):
            raise ValueError('Whisper decoding failed')
        return b''.join(
            library.whisper_full_get_segment_text_from_state(state, index)
            for index in range(library.whisper_full_n_segments_from_state(state))
        )
    finally:
        library.whisper_free_state(state)


def serve(threads):
    source, destination = sys.stdin.buffer, sys.stdout.buffer
    if (
        Path.cwd() != WINDOWS_WHISPER_DIR
        or WINDOWS_WHISPER_DIR.resolve() != WINDOWS_WHISPER_DIR
        or WHISPER_MODEL.resolve() != WHISPER_MODEL
    ):
        raise PermissionError('Unexpected Whisper asset location')
    verify_windows_whisper()
    library = load_library()
    model = load_model(library)
    try:
        while header := source.read(4):
            (size,) = struct.unpack('!I', header)
            if size > MAX_PACKET:
                raise ValueError('Audio packet too large')
            packet = source.read(size)
            if len(packet) != size:
                raise ValueError('Incomplete audio packet')
            answer = decode(library, model, packet, threads) if packet else b''
            destination.write(struct.pack('!I', len(answer)))
            destination.write(answer)
            destination.flush()
            del packet, answer
    finally:
        library.whisper_free(model)


if __name__ == '__main__':
    threads = int(sys.argv[1])
    if not 1 <= threads <= 8:
        raise ValueError('Invalid thread count')
    serve(threads)
