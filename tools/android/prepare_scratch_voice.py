#!/usr/bin/env python3
"""Convert pinned Thorsten exports for the Android Sherpa runtime."""

import argparse
from hashlib import sha256
import json
from pathlib import Path


PINS = Path(__file__).with_name('scratch-voice-inputs.json')
MEDIUM_PINS = PINS.with_name('medium-voice-inputs.json')
MODEL = 'de_DE-thorsten_scratch-medium.onnx'


def convert(inputs, pins):
    import onnx

    if onnx.__version__ != pins['onnx_version']:
        raise ValueError('Use the pinned ONNX conversion version.')
    data = {}
    for name, expected in pins['inputs'].items():
        source = inputs / name
        if source.is_symlink() or not source.is_file():
            raise ValueError('Missing or linked voice input: ' + name)
        payload = source.read_bytes()
        if sha256(payload).hexdigest() != expected:
            raise ValueError('Different voice input: ' + name)
        data[name] = payload

    model_name = pins.get('model', MODEL)
    config = json.loads(data[model_name + '.json'])
    model = onnx.load_model_from_string(data[model_name])
    if model.metadata_props:
        raise ValueError('Unexpected metadata in the source model.')
    # Sherpa's Piper adapter needs these attributes in the ONNX graph wrapper.
    onnx.helper.set_model_props(
        model,
        {
            'model_type': 'vits',
            'comment': 'piper',
            'language': 'German',
            'voice': config['espeak']['voice'],
            'has_espeak': '1',
            'n_speakers': str(config['num_speakers']),
            'sample_rate': str(config['audio']['sample_rate']),
        },
    )
    # Sherpa's Piper adapter passes individual Unicode code points from eSpeak.
    # The maps also contain compound tokens that this reader rejects.
    tokens = ''.join(f'{symbol} {ids[0]}\n' for symbol, ids in config['phoneme_id_map'].items() if len(symbol) == 1)
    outputs = {
        pins.get('output_model', 'voice.onnx'): model.SerializeToString(deterministic=True),
        'tokens.txt': tokens.encode('utf-8'),
        'MODEL_CARD': data[pins.get('card', 'README.md')],
    }
    if 'UPSTREAM-README.md' in data:
        outputs['UPSTREAM-README.md'] = data['UPSTREAM-README.md']
        settings = {key: config['inference'][key] for key in ('noise_scale', 'noise_w', 'length_scale')}
        outputs['piper-settings.json'] = (json.dumps(settings, indent=2) + '\n').encode('utf-8')
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=('scratch', 'medium'), default='scratch')
    parser.add_argument('--input', type=Path, required=True, help='directory containing the pinned upstream files')
    parser.add_argument('--output', type=Path, required=True, help='new directory for prepared voice files')
    args = parser.parse_args()
    try:
        manifest = MEDIUM_PINS if args.variant == 'medium' else PINS
        pins = json.loads(manifest.read_text(encoding='utf-8'))
        if args.output.exists() or args.output.is_symlink():
            raise ValueError('Voice output directory must be new.')
        converted = convert(args.input, pins)
        output_hashes = {name: sha256(data).hexdigest() for name, data in converted.items()}
        if output_hashes != pins['outputs']:
            raise ValueError('Converted bytes do not match the pinned voice.')
        args.output.mkdir(mode=0o700)
        for name, data in converted.items():
            (args.output / name).write_bytes(data)
    except (ImportError, OSError, ValueError) as exc:
        parser.exit(1, str(exc) + '\n')
    print(f'Prepared Thorsten {args.variant} using the pinned voice inputs.')


if __name__ == '__main__':
    main()
