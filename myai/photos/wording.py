"""What a photo search sentence asks for (Foto B): the motif, colours, and what must not be on the photo.

„Zeig mir bilder mit natur aber ohne menschen“ is the motif „natur“ without „menschen“; „rotes auto“ is the motif
„auto“ with the colour red, „rot“ alone only the colour. The image model understands neither „ohne“ nor
„bilder mit“, so these words never reach it. Words it knows as they are („rotwein“, „grüner tee“) stay whole.
"""

from dataclasses import dataclass, field
import re

# One spelling per colour of myai.photos.colours; only whole words count, so „Rotwein“ is no colour.
_ENDING = r'(?:e[nrsm]?)?'
_COLOURS = {
    'rot': rf'(?:hell|dunkel|knall|leucht|feuer|blut|kirsch|wein)?rot{_ENDING}|rötlich{_ENDING}|red(?:dish)?',
    'orange': r'orange(?:r|s|m|ne[nrsm]?)?|orange(?:n)?farb(?:en|ig)\w*|orangish',
    'gelb': rf'(?:hell|dunkel|knall|zitronen|sonnen)?gelb{_ENDING}|gelblich{_ENDING}|yellow(?:ish)?',
    'grün': rf'(?:hell|dunkel|gras|moos|oliv|gift|knall|smaragd)?gr(?:ü|ue)n{_ENDING}|gr(?:ü|ue)nlich{_ENDING}|green(?:ish)?',
    'türkis': rf'türkis(?:farben)?{_ENDING}|turquoise|teal|cyan',
    'blau': rf'(?:hell|dunkel|himmel|marine|königs|nacht|knall|tief|azur)?blau{_ENDING}|bläulich{_ENDING}|blue|bluish',
    'lila': rf'lila(?:farben)?{_ENDING}|violett{_ENDING}|purple|violet',
    'rosa': rf'rosa(?:farben)?{_ENDING}|pink{_ENDING}',
    'braun': rf'(?:hell|dunkel|kastanien)?braun{_ENDING}|bräunlich{_ENDING}|brown(?:ish)?',
    'schwarz': rf'(?:tief|pech)?schwarz{_ENDING}|black',
    'grau': rf'(?:hell|dunkel)?grau{_ENDING}|gräulich{_ENDING}|gr[ae]y',
    'weiß': rf'(?:schnee)?wei(?:ß|ss){_ENDING}|white',
}
BLACK_AND_WHITE = 'schwarzweiß'
COLOURFUL = 'bunt'
_COLOURS[BLACK_AND_WHITE] = rf'schwarzweiß{_ENDING}|s/w|monochrom{_ENDING}|monochrome|graustufen'
_COLOURS[COLOURFUL] = rf'bunt{_ENDING}|farbenfroh{_ENDING}|farbenprächtig{_ENDING}|colou?rful'
_COLOUR = {name: re.compile(pattern) for name, pattern in _COLOURS.items()}
# Colour words that belong to a name, or say something about people: the model gets them whole.
_WHOLE = re.compile(
    r'\b(?:'
    r'rote[nrsm]?\s+(?:kreuz|meer|platz|be+te|grütze|linsen|panda|faden|armee)'
    r'|grüne[nrsm]?\s+(?:tee|so(?:ß|ss)e|daumen|woche|gewölbe|punkt)'
    r'|blaue[nrsm]?\s+(?:wunder|engel|reiter|stunde|fleck\w*|grotte)'
    r'|schwarze[nrsm]?\s+(?:meer|tee|peter|brett|witwe|loch)'
    r'|wei(?:ß|ss)e[nrsm]?\s+(?:hai|weihnacht\w*)'
    r'|gelbe[nrsm]?\s+(?:seiten|sack)'
    r'|(?:red|white)\s+(?:cross|bull|carpet|wine|house|shark|bread)|black\s+(?:forest|friday|tea|hole)|green\s+tea'
    r'|orange\s+juice|blue\s+whale'
    r'|(?:ich|du|er|sie|wer)\s+wei(?:ß|ss)'
    r'|(?:schwarze|wei(?:ß|ss)e)[nrsm]?\s+(?:mensch\w*|leute\w*|person\w*|frau\w*|mann\w*|männer\w*|kind\w*)'
    r'|(?:black|white)\s+(?:people|person|man|men|woman|women|kids?|child\w*)'
    r')\b'
)
_PICTURE = (
    r'(?:bild(?:er[n]?|e[s]?)?|fotos?|photos?|fotografien?|pictures?|pics?|images?|aufnahmen?|schnappsch(?:uss|üsse))'
)
_ARTICLE = r'(?:d(?:er|ie|as|en|em)|ein(?:e[nrsm]?)?|mein(?:e[nrsm]?)?|unsere?[nrsm]?|the|an?|my|our)'
# What people put in front of the motif. Taken off again and again until nothing more comes off.
_LEADING = re.compile(
    r'(?:'
    r'bitte|please|hallo|hey|und|and|oder|or|aber|nur|only|nach|auch|mal'
    r'|(?:kannst|könntest|würdest)\s+du(?:\s+(?:mir|uns))?|(?:can|could)\s+you'
    r'|(?:such|find|zeig|gib)e?n?(?:\s+(?:mir|uns|me))?(?:\s+mal)?|zeigst\s+du(?:\s+mir)?|(?:show|give)(?:\s+me)?|search(?:\s+for)?'
    r'|ich\s+(?:suche|möchte|will|brauche|hätte\s+gern(?:e)?|würde\s+(?:mir\s+)?gern(?:e)?)(?:\s+sehen)?|i\s+(?:want|am\s+looking\s+for)'
    r'|hast\s+du|habe?\s+ich|gibt\s+es|wo\s+(?:sind|ist)|welche'
    r'|alle[ns]?|all|ein\s+paar|einige|some|any'
    rf'|{_ARTICLE}'
    # „bilder mit hund“, „fotos vom urlaub“, „fotos, auf denen hunde sind“ …
    rf'|{_PICTURE}[,:]?\s+(?:mit|von|vom|über|zu[mr]?|aus|wo|in\s+denen|auf\s+den(?:en)?(?:\s+man)?|auf\s+dem|auf\s+welchen|of|with|from|showing|where)'
    # … and „fotos am strand“ keeps „am strand“ (but „bild an der wand“ stays whole).
    rf'|{_PICTURE}(?=\s+(?:am|im|in|bei|beim)\s)'
    r')\s+'
)
_TRAILING = re.compile(
    r'\s+(?:bitte|please|zu\s+sehen|drauf|darauf|drin|dabei|sind|ist|sein|sichtbar'
    r'|im\s+(?:bild|vordergrund|hintergrund)|auf\s+(?:dem|den)\s+(?:bild(?:ern)?|fotos?)'
    r'|in\s+(?:the\s+(?:picture|photo)|them|it)|in|und|and|oder|or|aber|but|die|(?:auf\s+denen|wo)(?:\s+man)?'
    # the end of „kannst du mir … zeigen“, „ich möchte … sehen“, „auf denen man … sieht“
    r'|zeigen|anzeigen|(?:he)?raussuchen|sehen|ansehen|anschauen|sieht|(?:sehen|erkennen)\s+kann)$'
)
# Words that name no motif next to a colour („rote bilder“, „etwas blaues“, „viel grün“).
_NO_MOTIF = re.compile(
    rf'(?:{_PICTURE}|{_ARTICLE}|in|mit|von|aus|viele?[nrsm]?|etwas|alles|was|sehr|ganz|sachen|dinge|farben?|farbig\w*|farbton|töne?n?'
    r'|und|oder|and|or|lots?|of|much|with|things?|stuff|something|colou?rs?|very)'
)
SCREENSHOT = re.compile(r'(?:bildschirmfotos?|bildschirmaufnahmen?|screen\s?shots?)')
_NOT = re.compile(
    r'(?:^|[\s,;:–-]+)(?:(?:aber|und|doch|jedoch|nur|auch|bitte|gar|ganz|komplett|völlig|möglichst|but|and)\s+)*'
    # „… aber es sollen keine menschen drauf sein“
    r'(?:(?:(?:es|da|dort|darauf|drauf)\s+)?(?:soll(?:en|te|ten)?|darf|dürfen|dürften)\s+(?:(?:da|dort|bitte|aber)\s+)*)?'
    r'(?:ohne(?!\s+ende\b)|kein(?:e[nrsm]?)?|(?<!noch )nicht(?!\s+nur\b)|au(?:ß|ss)er|without|not|no|except)\s+'
)
# Where the excluded part ends and the wanted one goes on („keine menschen, aber hunde“).
_ON_AGAIN = re.compile(
    r'[,;]?\s+(?:(?:aber|sondern|dafür|jedoch|but)\s+|(?:und|and)\s+(?=(?:mit|with)\s))|,\s*(?=(?:nur|mit|only|with)\s)'
)
# „ohne menschen am strand“: the place belongs to what is wanted.
_WHERE = re.compile(r'\s+(?=(?:am|im|in|auf|an|bei|beim|vor|unter|neben|at|on|near|during)\s)')
_LIST = re.compile(r'\s*[,;/]\s*|\s+(?:und|oder|noch|and|or|nor)\s+')
_PLACE = re.compile(
    rf'^(?:am|im|in|auf|an|bei|beim|mit|von|vom|vor|zu[mr]?|on|at|with|of|irgendwelche[nr]?|viele[nr]?|any|{_ARTICLE})\s+'
)
_NOBODY = re.compile(r'\b(?:niemand(?:en|em)?|nobody|no\s?one)\b')
_DESERTED = re.compile(r'\s*\bmenschenleere?[nrsm]?\b\s*')
# The model knows these better with their English word beside them (tools/photo_eval): the mean of both is compared.
_ALSO = {
    'menschen': ('menschen', 'people'),
    'natur': ('natur', 'nature'),
    'meer': ('meer', 'sea'),
    'schnee': ('schnee', 'snow'),
}
_PEOPLE = re.compile(r'(?:mensch(?:en)?|leuten?|personen?|people|persons?)')


@dataclass(frozen=True)
class Wish:
    motif: str = ''  # what should be on the photo; empty: only colours or exclusions
    spoken: str = ''  # the motif with its colour words, as the person wrote it
    colours: tuple = ()
    without: tuple = ()  # motifs that must not be on it
    without_colours: tuple = ()
    either_colour: bool = False  # „rot oder blau“: one of them is enough
    screenshots: bool | None = None  # True: only, False: none, None: not said
    names_screenshot: bool = field(default=False)  # „screenshot mit rechnung“: they may come first

    def __bool__(self):
        return bool(self.motif or self.colours or self.without or self.without_colours or self.screenshots is not None)


def sentences(motif):
    """The sentences whose mean stands for this motif in front of the model."""
    if _PEOPLE.fullmatch(motif):
        motif = 'menschen'
    return _ALSO.get(motif, (motif,))


def _strip(text):
    before = None
    while text != before:
        before = text
        text = _LEADING.sub('', text + ' ', count=1).strip() if _LEADING.match(text + ' ') else text
        text = _TRAILING.sub('', text).strip(' ,;:.!?')
    return text


def _ended(text):
    """Without what people put behind the motif."""
    before = None
    while text != before:
        before = text
        text = _TRAILING.sub('', text).strip(' ,;:.!?')
    return text


def _without(text):
    before = None
    while text != before:
        before = text
        text = _ended(_PLACE.sub('', text))
    return text


def _colour_of(word):
    for name, pattern in _COLOUR.items():
        if pattern.fullmatch(word):
            return name
    return None


def _colours(text):
    """(colours, what is left as the motif)."""
    kept = []
    whole = [match.span() for match in _WHOLE.finditer(text)]
    found = []
    for word in re.finditer(r'\S+', text):
        bare = word.group().strip(',;.!?')
        parts = bare.split('-')
        names = [_colour_of(part) for part in ([bare] if len(parts) == 1 or _colour_of(bare) else parts)]
        inside = any(start <= word.start() < end for start, end in whole)
        if not inside and names and all(names):
            found.extend(name for name in names if name not in found)
        else:
            kept.append(word.group())
    if not found:
        return (), text
    if all(_NO_MOTIF.fullmatch(word.strip(',;.!?')) for word in kept):
        return tuple(found), ''
    motif = _strip(' '.join(kept))
    if BLACK_AND_WHITE in found and motif:
        # „schwarzweiße katze“ is a cat in black and white far more often than a colourless photo of one.
        found = [name for name in found if name != BLACK_AND_WHITE] + ['schwarz', 'weiß']
    return tuple(dict.fromkeys(found)), motif


def _parts(text):
    """(wanted, [excluded, …]) around „ohne“, „kein“, „nicht“ …"""
    wanted, excluded = [], []
    deserted = _DESERTED.search(text)
    if deserted:
        text, excluded = _DESERTED.sub(' ', text).strip(), ['menschen']
    pieces = _NOT.split(text)
    if pieces[0].strip():
        wanted.append(pieces[0])
    for position, piece in enumerate(pieces[1:], 1):
        again = _ON_AGAIN.search(piece)
        out, rest = (piece[: again.start()], piece[again.end() :]) if again else (piece, '')
        # „keine menschen, natur“: nothing was wanted yet, so what follows the comma is (unless it is a list:
        # „keine menschen, hunde oder katzen“).
        if not rest and not wanted and position == len(pieces) - 1 and ',' in out:
            first, after = out.split(',', 1)
            if not _LIST.search(after.strip()):
                out, rest = first, after
        out = _ended(out)
        where = None if _PLACE.match(out) else _WHERE.search(out)
        if where:
            out, rest = out[: where.start()], f'{out[where.end() :]} {rest}'.strip()
        listed = [_without(item) for item in _LIST.split(out.strip())]
        listed = [item for item in listed if item]
        if not listed:
            return [text], []  # „nicht“ without anything after it: take the sentence as it is
        excluded.extend(listed)
        rest = re.sub(r'^(?:mit|nur|with|only)\s+', '', rest.strip())
        if rest:
            wanted.append(rest)
    return wanted, excluded


def understand(text):
    """The Wish behind a search sentence."""
    text = re.sub(r'[\s()\[\]]+', ' ', (text or '').lower().strip().strip('„“"\'»«').strip(' .!?'))
    # „schwarzweißfotos“ are „schwarzweiß fotos“.
    text = re.sub(r'\b(schwarz[\s-]?wei(?:ß|ss))-?(?=(?:bild|foto|photo|aufnahme))', r'\1 ', text)
    text = _NOBODY.sub('keine menschen', text)
    text = re.sub(
        rf'\bschwarz(?:\s+und\s+|[\s-]+)?wei(?:ß|ss)({_ENDING})(?![\wäöüß])|\bblack(?:\s+and\s+|[\s-]+|\s*&\s*)white\b',
        lambda match: BLACK_AND_WHITE + (match.group(1) or ''),
        text,
    )
    wanted, excluded = _parts(text)
    asked = ''
    for part in filter(None, (_strip(part) for part in wanted)):
        asked = part if not asked else f'{asked} {part}' if _WHERE.match(f' {part}') else f'{asked} mit {part}'
    if re.fullmatch(_PICTURE, asked):
        asked = ''
    colours, motif = _colours(asked)
    motif = _strip(motif)
    if re.fullmatch(rf'{_PICTURE}|{_ARTICLE}', motif):
        motif = ''
    screenshots, names_screenshot = None, bool(SCREENSHOT.search(motif))
    if SCREENSHOT.fullmatch(motif):
        screenshots, motif = True, ''
    without, without_colours = [], []
    for item in excluded:
        if SCREENSHOT.fullmatch(item):
            screenshots = False
            continue
        not_colours, rest = _colours(item)
        if not_colours and not rest:
            without_colours.extend(not_colours)
        else:
            without.append(item)
    return Wish(
        motif=motif,
        spoken=asked if colours and motif else motif,
        either_colour=len(colours) > 1 and bool(re.search(r'\s(?:oder|or)\s', asked)),
        colours=colours,
        without=tuple(dict.fromkeys(without)),
        without_colours=tuple(dict.fromkeys(without_colours)),
        screenshots=screenshots,
        names_screenshot=names_screenshot,
    )
