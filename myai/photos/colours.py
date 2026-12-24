"""How much of each colour a photo shows, so that „rot“ or „schwarzweiß“ can be searched (Foto B).

A photo becomes a few bytes: the share of each colour in NAMES, the middle of the picture counting more than
its edges, and how strong its strongest colours are (a black-and-white photo has none). Everything is computed
on this PC from the same small picture the search model sees.
"""

NAMES = ('rot', 'orange', 'gelb', 'grün', 'türkis', 'blau', 'lila', 'rosa', 'braun', 'schwarz', 'grau', 'weiß')
VIVID = NAMES[:8]
# Goes up when the numbers below change: every photo is then measured again in the background.
VERSION = 1
LENGTH = len(NAMES) + 1
_SIDE = 96
_STRENGTH = 0.32  # the strongest colours a screen shows, in OKLab chroma


def _oklab(rgb):
    import numpy as np

    value = rgb.astype(np.float32) / 255
    linear = np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)
    to_lms = np.array(
        [
            [0.4122214708, 0.5363325363, 0.0514459929],
            [0.2119034982, 0.6806995451, 0.1073969566],
            [0.0883024619, 0.2817188376, 0.6299787005],
        ],
        dtype=np.float32,
    )
    to_lab = np.array(
        [
            [0.2104542553, 0.7936177850, -0.0040720468],
            [1.9779984951, -2.4285922050, 0.4505937099],
            [0.0259040371, 0.7827717662, -0.8086757660],
        ],
        dtype=np.float32,
    )
    return np.cbrt(linear @ to_lms.T) @ to_lab.T


def _names(light, chroma, hue):
    """The colour name (position in NAMES) of every point; -1 for skin, sand and other in-between tones."""
    import numpy as np

    result = np.full(light.shape, -1, dtype=np.int8)
    number = {name: position for position, name in enumerate(NAMES)}
    plain = chroma < np.where(light < 0.35, 0.03, 0.035)
    result[plain] = number['grau']
    result[plain & (light > 0.9)] = number['weiß']
    result[(light < 0.28) & (chroma < 0.05)] = number['schwarz']
    coloured = result == -1
    for name, low, high, least in (
        ('rot', 10, 38, 0.11),
        ('orange', 38, 75, 0.12),
        ('gelb', 75, 112, 0.10),
        ('grün', 112, 168, 0.05),
        ('türkis', 168, 222, 0.05),
        ('blau', 222, 285, 0.045),
        ('lila', 285, 325, 0.06),
        ('rosa', 325, 370, 0.08),
    ):
        inside = ((hue >= low) & (hue < high)) | (hue + 360 < high)
        result[coloured & inside & (chroma >= least)] = number[name]
    # Wood and earth are dark orange, rosa is light red, olive still looks green.
    warm = coloured & (hue >= 20) & (hue < 100)
    result[warm & (light < 0.6) & (chroma >= 0.04) & (chroma < 0.13) & (result != number['rot'])] = number['braun']
    result[warm & (light < 0.45) & (hue >= 38) & (hue < 90) & (chroma >= 0.04)] = number['braun']
    result[coloured & (hue >= 100) & (hue < 112) & (light < 0.75) & (chroma >= 0.06)] = number['grün']
    result[coloured & (hue < 30) & (light > 0.72) & (chroma >= 0.07)] = number['rosa']
    return result


def measure(image):
    """The bytes kept for one photo (LENGTH of them), from an RGB picture."""
    import numpy as np

    small = image.convert('RGB').copy()
    small.thumbnail((_SIDE, _SIDE))
    lab = _oklab(np.asarray(small))
    light, chroma = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
    hue = np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360
    rows, columns = light.shape
    across, down = np.linspace(-1, 1, columns), np.linspace(-1, 1, rows)
    weight = 1.5 - np.maximum(np.abs(across)[None, :], np.abs(down)[:, None])
    names = _names(light, chroma, hue)
    shares = np.bincount(names[names >= 0], weights=weight[names >= 0], minlength=len(NAMES)) / weight.sum()
    strength = float(np.quantile(chroma, 0.97)) / _STRENGTH
    values = np.round(np.clip([*shares, strength], 0, 1) * 255)
    return values.astype(np.uint8).tobytes()
