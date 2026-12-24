"""Der Bericht einer Literaturrecherche und alle Texte, die die Person dazu liest (Literatur 2).

Everything about a work comes from the hit list of OpenAlex; what the model wrote is checked here: a source
must be a work of the list, a quote must stand word for word in an abstract, a full text finding must be one
the code checked while reading (``literature_fulltext``), and no text from outside can become a link, a picture
or a table in the chat. The run itself is in ``literature_review``.
"""

from collections import Counter
import re

from myai.quote_check import flat, whole_words
from myai.usage_costs import in_words

TOP = 20


STUDY = {
    'meta-analysis': ('Meta-Analyse', 'meta-analysis'),
    'review': ('Übersichtsarbeit', 'review'),
    'rct': ('Studie mit Zufallsgruppen', 'randomised trial'),
    'cohort': ('Langzeitbeobachtung', 'cohort study'),
    'cross-sectional': ('Befragung oder Momentaufnahme', 'cross-sectional study'),
    'case': ('Fallbericht', 'case report'),
    'experiment': ('Experiment', 'experiment'),
    'animal': ('Tierstudie', 'animal study'),
    'theory': ('Theorie oder Kommentar', 'theory or commentary'),
    'other': ('Sonstiges', 'other'),
}


_TEXT = {
    'de': {
        'language': 'German',
        'understood': 'So verstehe ich deine Frage: **{question}**',
        'facts': 'Zeitraum: {period}. Ich suche in der Datenbank OpenAlex, folge den Zitaten der besten Treffer, '
        'bewerte die Kurzfassungen der Arbeiten, lese bis zu {most} frei verfügbare ganze Artikel und schreibe einen '
        'Bericht mit Quellen. '
        'Das dauert etwa {minutes} Minuten{cost}',
        'cost': ' und kostet {amount} (Schätzung, kann deutlich abweichen).',
        'cost_free': ' und kostet für das Modell nichts, weil es bei dir läuft.',
        'cost_unknown': '. Was das Modell kostet, kann ich nicht schätzen: Für dieses Modell ist kein Preis hinterlegt.',
        'fulltext_in': ' Darin sind vorsichtshalber bis zu {amount} für die ganzen Artikel und das Verfolgen der '
        'Zitate eingerechnet; meist deckt sie das kostenlose Tagesguthaben deines OpenAlex-Schlüssels.',
        'fulltext_extra': ' Die ganzen Artikel und das Verfolgen der Zitate deckt meist das kostenlose Tagesguthaben '
        'deines OpenAlex-Schlüssels, sonst kosten sie bis zu {amount}.',
        'all_years': 'alle Jahre',
        'since': 'ab {year}',
        'until': 'bis {year}',
        'ask_one': 'Damit die Suche passt, eine kurze Frage:',
        'ask_two': 'Damit die Suche passt, zwei kurze Fragen:',
        'ask_end': 'Antworte einfach hier im Chat.',
        'model_changed': 'Du hast inzwischen ein anderes Modell gewählt. Hier ist die neue Schätzung.',
    },
    'en': {
        'language': 'English',
        'understood': 'This is how I understand your question: **{question}**',
        'facts': 'Period: {period}. I search the OpenAlex database, follow the citations of the best hits, rate the '
        'abstracts of the works, read up to {most} full articles that are free and write a report with sources. '
        'This takes about {minutes} minutes{cost}',
        'cost': ' and costs {amount} (an estimate, it can differ a lot).',
        'cost_free': ' and the model costs nothing, because it runs on your device.',
        'cost_unknown': '. I cannot estimate what the model costs: no price is known for it.',
        'fulltext_in': ' To be safe this includes up to {amount} for the full articles and following the citations; '
        'usually the free daily amount of your OpenAlex key covers them.',
        'fulltext_extra': ' Usually the free daily amount of your OpenAlex key covers the full articles and following '
        'the citations; otherwise they cost up to {amount}.',
        'all_years': 'all years',
        'since': 'from {year}',
        'until': 'until {year}',
        'ask_one': 'One short question so the search fits:',
        'ask_two': 'Two short questions so the search fits:',
        'ask_end': 'Just answer here in the chat.',
        'model_changed': 'You have chosen another model since. Here is the new estimate.',
    },
}


def _line(value, limit):
    """Model or stored text as one plain line."""
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in str(value or '')).split())[:limit]


# „Wie belastbar?“ and „Passt zu deiner Frage?“ (Literatur 16e). Both are computed when they are shown, never stored:
# the study type is the model's guess (STUDY), the rest comes from the hit list and from what was read.
_BY_STUDY = {  # the strength a study type can carry, as an index into the levels below
    'meta-analysis': 2, 'rct': 2, 'review': 1, 'cohort': 1, 'cross-sectional': 1, 'experiment': 1,
    'case': 0, 'animal': 0, 'theory': 0,
}  # fmt: skip
_RELIABLE = {
    'de': {
        'levels': ('niedrig', 'mittel', 'hoch', 'unklar'),
        'study': 'Art der Studie (MyAI schätzt das): {study}',
        'no_study': 'Art der Studie unbekannt oder nicht eindeutig',
        'retracted': 'zurückgezogen, die Ergebnisse gelten nicht mehr als verlässlich',
        'preprint': 'Preprint, noch nicht begutachtet',
        'title_only': 'nur der Titel bekannt, der Inhalt wurde nicht gelesen',
        'fits': ('kaum', 'kaum', 'teilweise', 'gut'),
        'reliable': 'Wie belastbar: ',
        'fit': 'Passt zu deiner Frage: ',
        'because': ' (Gründe: {reasons})',
    },
    'en': {
        'levels': ('low', 'medium', 'high', 'unclear'),
        'study': 'Kind of study (MyAI estimates it): {study}',
        'no_study': 'kind of study unknown or unclear',
        'retracted': 'retracted, its results no longer count as reliable',
        'preprint': 'preprint, not peer reviewed yet',
        'title_only': 'only the title is known, the content was not read',
        'fits': ('little', 'little', 'partly', 'good'),
        'reliable': 'How reliable: ',
        'fit': 'Fits your question: ',
        'because': ' (reasons: {reasons})',
    },
}


def belastbarkeit(work, language='de'):
    """How far a work can carry a statement: {'level': …, 'reasons': [...]}, computed from the work alone.

    ``study`` (a key of STUDY), ``preprint``, ``retracted`` and ``abstract`` (the text read, empty for a title alone).
    The citation count is no part of it: it measures how well known a work is, not how far it can be trusted. A retracted work with only its title is unclear; without a usable study type too. Otherwise
    the study type gives the start, a preprint and a title alone one step less, retracted is low.
    """
    t = _RELIABLE[language]
    study, retracted = work.get('study'), bool(work.get('retracted'))
    title_only = not work.get('abstract')
    reasons = [t['study'].format(study=STUDY[study][language != 'de']) if study in _BY_STUDY else t['no_study']]
    if retracted:
        reasons.append(t['retracted'])
    if work.get('preprint'):
        reasons.append(t['preprint'])
    if title_only:
        reasons.append(t['title_only'])
    if study not in _BY_STUDY or (retracted and title_only):
        return {'level': t['levels'][3], 'reasons': reasons}
    steps = 0 if retracted else _BY_STUDY[study] - bool(work.get('preprint')) - title_only
    return {'level': t['levels'][max(0, steps)], 'reasons': reasons}


def passung(work, language='de'):
    """'gut', 'teilweise' or 'kaum' from the note the model gave (0 to 3), or '' when it gave none."""
    note = work.get('note')
    return _RELIABLE[language]['fits'][note] if type(note) is int and 0 <= note <= 3 else ''


def _period(card, text):
    if card['year_from'] and card['year_to']:
        return f"{card['year_from']}–{card['year_to']}"
    if card['year_from']:
        return text['since'].format(year=card['year_from'])
    if card['year_to']:
        return text['until'].format(year=card['year_to'])
    return text['all_years']


# The words of the report, once per language. Texts with {…} are filled in by ``report``; a pair is
# (one, several).
_REPORT = {
    'de': {
        'title': '# Literaturrecherche: ',
        'nothing': 'Ich habe keine passenden Arbeiten gefunden. Unten steht, wie gesucht wurde. Vielleicht hilft eine '
        'weiter gefasste Frage oder ein anderer Zeitraum.',
        'short': '**Kurzfazit.** ',
        'no_text': 'Das Modell konnte keinen Text zu den Arbeiten schreiben. Die Arbeiten und die Suche stehen unten.',
        'no_time_text': 'Aus Zeitgründen wurde kein Fließtext geschrieben. Die Arbeiten und die Suche stehen unten.',
        'orienting': '*Orientierende Recherche, nicht systematisch, nur OpenAlex, Stand {date}. '
        'Gelesen wurden nur die Kurzfassungen (Abstracts), keine ganzen Artikel.*',
        'orienting_full': '*Orientierende Recherche, nicht systematisch, nur OpenAlex, Stand {date}. '
        'Bei {n} von {top} Arbeiten wurde der ganze Artikel gelesen, sonst nur die Kurzfassung (Abstract).*',
        'say': '## Was die Arbeiten sagen',
        'against': '## Gegenpositionen und Einschränkungen',
        'best_one': 'Die passendste Arbeit',
        'best': 'Die {n} passendsten Arbeiten',
        'fewer': 'Geeignet waren nur {n} Arbeiten; deshalb stehen hier weniger als {top}.',
        'untitled': 'Ohne Titel',
        'cited': '{n}-mal zitiert',
        'free': 'frei lesbar',
        'why': '- Warum: ',
        'source': 'Quelle',
        'no_author': 'ohne Autorenangabe',
        'no_year': 'o. J.',
        'preprint': ' · ⚠ Preprint, nicht begutachtet',
        'abstract_only': '[nur Abstract]',
        'title_only': '[nur Titel]',
        'full': '[Volltext]',
        'full_in': '[Volltext, Abschnitt „{section}“]',
        'full_read': 'Volltext gelesen',
        'over_citations': 'über Zitate gefunden',
        'in_full': '- Im ganzen Artikel',
        'in_section': ', Abschnitt „{section}“',
        'how': '## So wurde gesucht',
        'searched': '- Gesucht am {date} in OpenAlex, in Titeln und Kurzfassungen; Zeitraum: {period}; '
        'Artikel, Übersichtsarbeiten und Preprints.',
        'search': 'Suche',
        'second_page': ' (zweite Seite)',
        'failed': 'nicht gelungen',
        'hits': '{total} Treffer, {found} geholt, {new} neu',
        'searches_cut': '- Aus Zeitgründen sind {n} geplante Suchen ausgefallen.',
        'saturated': '- Die Suche endete früher, weil die letzte Suche kaum noch Neues brachte.',
        'numbers': '- Zahlen: ',
        'chain': ('gefunden', 'doppelt', 'zurückgezogen', 'übrig', 'bewertet', 'geeignet', 'ausgewählt'),
        'left_head': '- Von den übrigen Arbeiten: ',
        'left': {
            'preprints_kept': (
                '1 ist ein Preprint ohne veröffentlichte Fassung (nicht begutachtet)',
                '{n} sind Preprints ohne veröffentlichte Fassung (nicht begutachtet)',
            ),
            'without_abstract': ('1 hat keine Kurzfassung', '{n} haben keine Kurzfassung'),
            'preprints_replaced': (
                'bei 1 steht statt des Preprints die veröffentlichte Fassung',
                'bei {n} steht statt des Preprints die veröffentlichte Fassung',
            ),
        },
        'by_meaning': 'der lokalen Bedeutungssuche',
        'by_words': 'gemeinsamen Wörtern (die lokale Bedeutungssuche ist nicht eingerichtet)',
        'sorted': '- Vorsortiert nach {by}; bewertet vom Modell {model} mit Noten von 0 bis 3 '
        '(3 = beantwortet die Frage direkt); geeignet ab Note 2; Reihenfolge: Note, dann Übersichtsarbeiten, '
        'Zitierungen pro Jahr, Aktualität.',
        'control': '- Gegenprobe: {checked} zufällige Arbeiten von weiter hinten bewertet, {hits} davon geeignet',
        'control_more': '; deshalb wurden weitere bewertet.',
        'no_time': '- Aus Zeitgründen wurden nur {rated} von {wanted} Arbeiten bewertet.',
        'unrated': '- {n} Arbeiten konnte das Modell nicht bewerten; sie fehlen in der Auswahl.',
        'fulltext': '- Volltext {read} von {top}: Bei {read} Arbeiten wurde der ganze Artikel gelesen. OpenAlex hatte '
        '{available} der {top} frei verfügbar; gelesen werden höchstens {most}. Je Artikel gingen die {passages} '
        'passendsten Abschnitte nach {by} an das Modell; jedes Zitat daraus hat MyAI wörtlich im Text geprüft.',
        'fulltext_broken': (' Bei 1 ließ sich der Text nicht lesen.', ' Bei {n} ließ sich der Text nicht lesen.'),
        'fulltext_empty': (
            ' Bei 1 fand sich keine prüfbare Stelle zur Frage.',
            ' Bei {n} fand sich keine prüfbare Stelle zur Frage.',
        ),
        'fulltext_skipped': (' 1 wurde nicht mehr gelesen', ' {n} wurden nicht mehr gelesen'),
        'stopped': {
            'time': ', weil die Zeit nicht reichte.',
            'key': ': {message}',
        },
        'fulltext_unchecked': '- Volltext: OpenAlex konnte nicht sagen, welche Artikel frei verfügbar sind; gelesen '
        'wurden nur die Kurzfassungen.',
        'passages_meaning': 'der lokalen Bedeutungssuche',
        'passages_words': 'gemeinsamen Wörtern',
        'removed_head': '- Aus dem Text des Modells entfernt: ',
        'removed': {
            'citations': (
                '1 Quellenangabe, die zu keiner Arbeit der Liste passt',
                '{n} Quellenangaben, die zu keiner Arbeit der Liste passen',
            ),
            'statements': ('1 Aussage ohne prüfbare Quelle', '{n} Aussagen ohne prüfbare Quelle'),
            'quotes': (
                '1 Zitat, das nicht wörtlich in der Kurzfassung steht',
                '{n} Zitate, die nicht wörtlich in der Kurzfassung stehen',
            ),
            'full_quotes': (
                '1 Zitat, das nicht wörtlich im ganzen Artikel steht',
                '{n} Zitate, die nicht wörtlich im ganzen Artikel stehen',
            ),
        },
        'snowball': (
            '- Über Zitate gesucht: Zur besten Arbeit (passt gut zur Frage) wurden {cited} Arbeiten geholt, auf die sie sich '
            'beruft, und {citing} spätere, die sie zitieren.',
            '- Über Zitate gesucht: Zu den {starts} besten Arbeiten (passt gut zur Frage) wurden {cited} Arbeiten geholt, auf die '
            'sie sich berufen, und {citing} spätere, die sie zitieren.',
        ),
        'snowball_new': ' Neu waren davon {new}: {rated} bewertet, {suitable} geeignet, {taken} in der Auswahl '
        '(höchstens {most}, markiert „über Zitate gefunden“).',
        'snowball_nothing_new': ' Neu war keine davon.',
        'snowball_more': {
            'retracted': (' 1 zurückgezogene wurde aussortiert.', ' {n} zurückgezogene wurden aussortiert.'),
            'no_time': (
                ' Aus Zeitgründen wurde 1 nicht mehr bewertet.',
                ' Aus Zeitgründen wurden {n} nicht mehr bewertet.',
            ),
            'unrated': (
                ' 1 konnte vom Modell nicht bewertet werden.',
                ' {n} konnten vom Modell nicht bewertet werden.',
            ),
            'failed': (' 1 Abfrage ist nicht gelungen.', ' {n} Abfragen sind nicht gelungen.'),
        },
        'snowball_cut': {
            'time': ' Aus Zeitgründen wurden nicht alle Zitate geholt.',
            'openalex': ' Das Holen der Zitate endete vorzeitig: {message}',
        },
        'snowball_failed': {
            'time': '- Über Zitate gesucht: ausgefallen, weil die Zeit nicht reichte. Die Auswahl beruht nur auf der '
            'Suche.',
            'openalex': '- Über Zitate gesucht: ausgefallen. {message} Die Auswahl beruht nur auf der Suche.',
            'failed': '- Über Zitate gesucht: ausgefallen, weil OpenAlex keine gültige Antwort gab. Die Auswahl beruht '
            'nur auf der Suche.',
            'error': '- Über Zitate gesucht: ausgefallen wegen eines Fehlers. Die Auswahl beruht nur auf der Suche.',
        },
        'snowball_no_start': '- Über Zitate gesucht: nicht möglich, weil keine Arbeit die Frage direkt beantwortet.',
        'automatic': '- Alles wurde automatisch entschieden, kein Mensch hat die Auswahl geprüft.',
        'cost_free': 'nichts (das Modell läuft bei dir)',
        'cost_unknown': 'unbekannt (für dieses Modell ist kein Preis hinterlegt)',
        'seconds': '{s} Sekunden',
        'minutes': '{m} Min {s} s',
        'spent': '- Dauer: {duration}. Kosten für das Modell: {cost}. Die {done} Suchen{citations} gehen vom '
        'kostenlosen Tagesguthaben deines OpenAlex-Schlüssels ab.',
        'spent_files': (
            '- Dauer: {duration}. Kosten für das Modell: {cost}. Die {done} Suchen{citations} und 1 Volltext gehen vom '
            'kostenlosen Tagesguthaben deines OpenAlex-Schlüssels ab; ohne Guthaben kostet der Volltext {amount} '
            '(0,01 US-Dollar).',
            '- Dauer: {duration}. Kosten für das Modell: {cost}. Die {done} Suchen{citations} und {files} Volltexte '
            'gehen vom kostenlosen Tagesguthaben deines OpenAlex-Schlüssels ab; ohne Guthaben kosten die Volltexte '
            '{amount} (je 0,01 US-Dollar).',
        ),
        'citations': ('1 Abfrage zu Zitaten', '{n} Abfragen zu Zitaten'),
        'missing': '## Was fehlt',
        'abstracts_only': '- Die ganzen Artikel wurden nicht gelesen, nur die Kurzfassungen. Was dort nicht steht, '
        'fehlt hier.',
        'abstracts_some': '- Bei {n} Arbeiten wurde nur die Kurzfassung gelesen. Was nur im ganzen Artikel steht, '
        'fehlt dort.',
        'no_fulltext': '- Kein freier Volltext bei OpenAlex: Nr. {numbers}. Diese Artikel bekommst du zum Beispiel '
        'über eine Bibliothek.',
        'not_read': '- Frei verfügbar, aber hier nicht aus dem ganzen Artikel belegt: Nr. {numbers}.',
        'time_short': '- Die Zeit hat nicht für alles gereicht (siehe „So wurde gesucht“). Unter den Arbeiten, die '
        'nicht mehr bewertet oder gefunden wurden, können passende sein.',
        'closed': '- Nicht frei lesbar: Nr. {numbers}. Diese Artikel bekommst du zum Beispiel über eine Bibliothek.',
        'titles': '- Nur der Titel lag vor bei Nr. {numbers}.',
        'weak': '- Diese Suchen brachten kaum etwas: ',
    },
    'en': {
        'title': '# Literature search: ',
        'nothing': 'I found no suitable works. Below you see how the search went. A wider question or another '
        'period may help.',
        'short': '**In short.** ',
        'no_text': 'The model could not write a text about the works. The works and the search are listed below.',
        'no_time_text': 'For lack of time no running text was written. The works and the search are listed below.',
        'orienting': '*An orienting search, not a systematic one, OpenAlex only, as of {date}. '
        'Only the abstracts were read, no full articles.*',
        'orienting_full': '*An orienting search, not a systematic one, OpenAlex only, as of {date}. '
        'For {n} of {top} works the full article was read, otherwise only the abstract.*',
        'say': '## What the works say',
        'against': '## Opposing findings and limits',
        'best_one': 'The best fitting work',
        'best': 'The {n} best fitting works',
        'fewer': 'Only {n} works were suitable, so fewer than {top} are listed.',
        'untitled': 'Untitled',
        'cited': 'cited {n} times',
        'free': 'free to read',
        'why': '- Why: ',
        'source': 'Source',
        'no_author': 'no author given',
        'no_year': 'n.d.',
        'preprint': ' · ⚠ preprint, not peer reviewed',
        'abstract_only': '[abstract only]',
        'title_only': '[title only]',
        'full': '[full text]',
        'full_in': '[full text, section “{section}”]',
        'full_read': 'full text read',
        'over_citations': 'found over citations',
        'in_full': '- In the full article',
        'in_section': ', section “{section}”',
        'how': '## How the search went',
        'searched': '- Searched on {date} in OpenAlex, in titles and abstracts; period: {period}; '
        'articles, reviews and preprints.',
        'search': 'Search',
        'second_page': ' (second page)',
        'failed': 'failed',
        'hits': '{total} hits, {found} fetched, {new} new',
        'searches_cut': '- For lack of time {n} planned searches were left out.',
        'saturated': '- The search ended early because the last search brought hardly anything new.',
        'numbers': '- Numbers: ',
        'chain': ('found', 'double', 'retracted', 'left', 'rated', 'suitable', 'chosen'),
        'left_head': '- Of the works left: ',
        'left': {
            'preprints_kept': (
                '1 is a preprint without a published version (not peer reviewed)',
                '{n} are preprints without a published version (not peer reviewed)',
            ),
            'without_abstract': ('1 has no abstract', '{n} have no abstract'),
            'preprints_replaced': (
                'for 1 the published version stands in place of the preprint',
                'for {n} the published version stands in place of the preprint',
            ),
        },
        'by_meaning': 'the local meaning search',
        'by_words': 'shared words (the local meaning search is not set up)',
        'sorted': '- Sorted first by {by}; rated by the model {model} with notes from 0 to 3 '
        '(3 = answers the question directly); suitable from note 2; order: note, then reviews, citations per '
        'year, recency.',
        'control': '- Cross-check: {checked} random works from further down were rated, {hits} of them suitable',
        'control_more': '; so more were rated.',
        'no_time': '- For lack of time only {rated} of {wanted} works were rated.',
        'unrated': '- The model could not rate {n} works; they are missing from the choice.',
        'fulltext': '- Full text {read} of {top}: for {read} works the full article was read. OpenAlex had {available} '
        'of the {top} free; at most {most} are read. Of each article the {passages} best fitting passages by '
        '{by} went to the model; MyAI checked every quote from them word for word in the text.',
        'fulltext_broken': (' For 1 the text could not be read.', ' For {n} the text could not be read.'),
        'fulltext_empty': (
            ' For 1 no passage on the question could be checked.',
            ' For {n} no passage on the question could be checked.',
        ),
        'fulltext_skipped': (' 1 was not read any more', ' {n} were not read any more'),
        'stopped': {
            'time': ', because the time was not enough.',
            'key': ': {message}',
        },
        'fulltext_unchecked': '- Full text: OpenAlex could not say which articles are free; only the abstracts '
        'were read.',
        'passages_meaning': 'the local meaning search',
        'passages_words': 'shared words',
        'removed_head': "- Removed from the model's text: ",
        'removed': {
            'citations': ('1 reference that fits no work of the list', '{n} references that fit no work of the list'),
            'statements': (
                '1 statement without a source that can be checked',
                '{n} statements without a source that can be checked',
            ),
            'quotes': (
                '1 quote that is not word for word in the abstract',
                '{n} quotes that are not word for word in the abstract',
            ),
            'full_quotes': (
                '1 quote that is not word for word in the full article',
                '{n} quotes that are not word for word in the full article',
            ),
        },
        'snowball': (
            '- Searched over citations: for the best work (fits the question well), {cited} works it builds on and {citing} later '
            'works that cite it were fetched.',
            '- Searched over citations: for the {starts} best works (fits the question well), {cited} works they build on and '
            '{citing} later works that cite them were fetched.',
        ),
        'snowball_new': ' New among them: {new}; {rated} rated, {suitable} suitable, {taken} in the choice (at most '
        '{most}, marked “found over citations”).',
        'snowball_nothing_new': ' None of them was new.',
        'snowball_more': {
            'retracted': (' 1 retracted work was left out.', ' {n} retracted works were left out.'),
            'no_time': (' For lack of time 1 was not rated.', ' For lack of time {n} were not rated.'),
            'unrated': (' The model could not rate 1.', ' The model could not rate {n}.'),
            'failed': (' 1 request failed.', ' {n} requests failed.'),
        },
        'snowball_cut': {
            'time': ' For lack of time not all citations were fetched.',
            'openalex': ' Fetching the citations ended early: {message}',
        },
        'snowball_failed': {
            'time': '- Searched over citations: left out, because the time was not enough. The choice rests on the '
            'search alone.',
            'openalex': '- Searched over citations: left out. {message} The choice rests on the search alone.',
            'failed': '- Searched over citations: left out, because OpenAlex gave no valid answer. The choice rests '
            'on the search alone.',
            'error': '- Searched over citations: left out because of an error. The choice rests on the search alone.',
        },
        'snowball_no_start': '- Searched over citations: not possible, because no work answers the question directly.',
        'automatic': '- Everything was decided automatically; no person checked the choice.',
        'cost_free': 'nothing (the model runs on your device)',
        'cost_unknown': 'unknown (no price is known for this model)',
        'seconds': '{s} seconds',
        'minutes': '{m} min {s} s',
        'spent': '- Duration: {duration}. Cost of the model: {cost}. The {done} searches{citations} come '
        'out of the free daily amount of your OpenAlex key.',
        'spent_files': (
            '- Duration: {duration}. Cost of the model: {cost}. The {done} searches{citations} and 1 full text come out '
            'of the free daily amount of your OpenAlex key; without it the full text costs {amount} (0.01 US '
            'dollars).',
            '- Duration: {duration}. Cost of the model: {cost}. The {done} searches{citations} and {files} full texts '
            'come out of the free daily amount of your OpenAlex key; without it the full texts cost {amount} (0.01 US '
            'dollars each).',
        ),
        'citations': ('1 request for citations', '{n} requests for citations'),
        'missing': '## What is missing',
        'abstracts_only': '- The full articles were not read, only the abstracts. What is not in them is missing here.',
        'abstracts_some': '- For {n} works only the abstract was read. What is only in the full article is missing '
        'there.',
        'no_fulltext': '- No free full text at OpenAlex: no. {numbers}. A library may have these articles.',
        'not_read': '- Free, but not backed by the full article here: no. {numbers}.',
        'time_short': '- The time was not enough for everything (see “How the search went”). Among the works that '
        'were not rated or found any more there may be suitable ones.',
        'closed': '- Not free to read: no. {numbers}. A library may have these articles.',
        'titles': '- Only the title was available for no. {numbers}.',
        'weak': '- These searches brought hardly anything: ',
    },
}


# The report ------------------------------------------------------------------------------------------


_LINK = re.compile(r'(?:https?://|www\.)\S+|\b10\.\d{4,9}/\S+', re.I)
# The chat also makes a link of an address without „https://“ („evil.com/x“) when it ends in one of these
# (web/js/markdown.js, the same list). Such an address is taken out as well.
_BARE_LINK = re.compile(
    r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*'
    r'\.(?:com|org|net|io|ai|co|dev|app|gov|edu|news|info|tech|xyz|me)(?![a-z0-9-])(?:/\S*)?',
    re.I,
)


def _has_address(text):
    return bool(_LINK.search(text) or _BARE_LINK.search(text))


def _no_addresses(text):
    """The text without anything the chat would make a link of; repeated until nothing is left."""
    while True:
        clean = _BARE_LINK.sub('', _LINK.sub('', text))
        if clean == text:
            return clean
        text = clean


# The chat draws Markdown with its own small reader (web/js/markdown.js): no backslash escapes, pictures and
# links from square brackets, math from $ and backslash, tables from |. So these characters are replaced.
_PLAIN = str.maketrans(
    {'[': '(', ']': ')', '<': '‹', '>': '›', '`': "'", '*': '', '~': '-', '|': '/', '\\': '/', '$': '', '#': ''}
)
_REFS = re.compile(r'\[\s*(\d{1,3}(?:\s*[,;]\s*\d{1,3})*)\s*\]')
_NO_NAME = {
    'stand', 'jahr', 'jahre', 'seit', 'ab', 'bis', 'zeitraum', 'since', 'until', 'year', 'years', 'period', 'in',
    'im', 'januar', 'februar', 'märz', 'april', 'mai', 'juni', 'juli', 'august', 'september', 'oktober', 'november',
    'dezember', 'january', 'february', 'march', 'may', 'june', 'july', 'october', 'december',
}  # fmt: skip
_NAME = r'[A-ZÄÖÜ][\w\-]+'
_CITATIONS = re.compile(
    rf'\(?\b({_NAME})\s+et\s+al\.?,?\s*\(?((?:19|20)\d{{2}})[a-z]?\)?'
    rf'|\(({_NAME})(?:\s+(?:and|und|&)\s+{_NAME})?,?\s+((?:19|20)\d{{2}})[a-z]?\)'
    rf'|\b({_NAME})\s+(?:and|und|&)\s+{_NAME},?\s*\(((?:19|20)\d{{2}})[a-z]?\)'
)


def _plain(text):
    return ' '.join(str(text or '').translate(_PLAIN).split())


def _markdown(text):
    """Text as plain text inside Markdown: no link, picture, heading or table can come of it.

    Addresses go out as the LAST step: taking characters away („evil.c*om/x“) can make an address only then.
    """
    return ' '.join(_no_addresses(_plain(text)).split())


def _foreign(text):
    """Text OpenAlex delivered (title, names, journal), plain and without addresses the chat would make links of."""
    return _markdown(text)


def _doi_label(doi):
    """The DOI as the words of its own link; the plain word when the chat would find an address inside it."""
    label = _plain(doi.removeprefix('https://doi.org/'))
    return 'DOI' if _BARE_LINK.search(label) or re.search(r'https?:|www\.', label, re.I) else label


def _href(url):
    """A checked https address inside a Markdown link (a DOI may hold parentheses)."""
    return url.replace('(', '%28').replace(')', '%29').replace(' ', '%20')


def _model_text(value, limit):
    """A sentence the model wrote, as one plain line without links (a link could carry something out)."""
    return _no_addresses(_line(value, limit)).strip() if isinstance(value, str) else ''


def _numbers(value, top):
    found = []
    for number in value if isinstance(value, list) else []:
        if type(number) is int and 1 <= number <= top and number not in found:
            found.append(number)
    return found


def _checked_text(value, works, removed, limit=900):
    """Model text for the report: invented citations out, numbers kept only when they name a chosen work."""
    text = _model_text(value, limit)

    def citation(match):
        name = next(group for group in match.group(1, 3, 5) if group)
        year = int(next(group for group in match.group(2, 4, 6) if group))
        if name.casefold() in _NO_NAME:
            return match.group(0)
        if any(work['first_author'] == name.casefold() and work['year'] == year for work in works):
            return match.group(0)
        removed['citations'] += 1
        return ''

    text = _CITATIONS.sub(citation, text)
    cited, parts, position = [], [], 0
    for match in _REFS.finditer(text):
        parts.append(_markdown(text[position : match.start()]))
        valid = [int(n) for n in re.findall(r'\d+', match.group(1)) if 1 <= int(n) <= len(works)]
        removed['citations'] += len(re.findall(r'\d+', match.group(1))) - len(valid)
        cited += [number for number in valid if number not in cited]
        parts.append(' [' + ', '.join(map(str, valid)) + '] ' if valid else '')
        position = match.end()
    parts.append(_markdown(text[position:]))

    def tidy(joined):
        clean = ' '.join(joined.split())
        return re.sub(r' ([.,;:!?])', r'\1', clean).replace('( ', '(').replace(' )', ')').replace('()', '')

    # Taking citations and numbers out and closing the gaps can put an address together („evil .com/x“,
    # „evil[99].com/x“): addresses go out of the finished text, until nothing changes any more.
    result = tidy(' '.join(parts))
    while (again := tidy(_no_addresses(result))) != result:
        result = again
    return result, cited


def checked_quote(quote, sources):
    """The quote when it stands word for word in the abstract of one of the cited works, else ''."""
    quote = _line(quote, 400).strip('"„“”‚‘’\' ') if isinstance(quote, str) else ''
    wanted = flat(quote)
    if not wanted or len(wanted.split()) > 25 or len(wanted.split()) < 3:
        return ''
    if _has_address(quote) or _has_address(_plain(quote)):
        return ''  # the chat would make a link of it (as it is shown); a quote is never changed, so it is dropped
    # Whole words only: „ion did not improve“ is no quote from „the intervention did not improve“.
    return quote if any(whole_words(wanted, work['abstract']) for work in sources) else ''


def _source_line(work, language):
    """One source, built from the hit list alone: authors, year, journal, DOI, how much of it was read."""
    t = _REPORT[language]
    line = f"{_foreign(', '.join(work['names']) or t['no_author'])} ({work['year'] or t['no_year']})."
    if work['journal']:
        line += f" *{_foreign(work['journal'])}*."
    if work['doi']:
        line += f" [{_doi_label(work['doi'])}]({_href(work['doi'])})"
    if work['preprint']:
        line += t['preprint']
    return line


def _level(work, language):
    return _REPORT[language]['abstract_only' if work['abstract'] else 'title_only']


def _full_level(found, language):
    """„[Volltext, Abschnitt „Results“]“: the mark of a source whose checked full text quote a statement uses."""
    t = _REPORT[language]
    section = _markdown(found['section'])[:80]
    return t['full_in'].format(section=section) if section else t['full']


_FINDING = re.compile(r'\s*\[?\s*(\d{1,3})\.(\d)\s*\]?\s*')


def _named_findings(row, works, removed):
    """{number of a work: its finding} for the full text findings a statement names (ids like „3.1“)."""
    named = {}
    for value in (row.get('findings') if isinstance(row.get('findings'), list) else [])[:6]:
        found = _FINDING.fullmatch(value) if isinstance(value, str) else None
        number, place = (int(found.group(1)), int(found.group(2))) if found else (0, 0)
        if not 1 <= number <= len(works) or not 1 <= place <= len(works[number - 1].get('findings') or ()):
            removed['citations'] += 1
            continue
        named.setdefault(number, works[number - 1]['findings'][place - 1])  # one finding per work
    return named


def _findings(rows, works, language, removed):
    """Statements of the model, each with its sources below it; one without a valid source is dropped.

    A source whose checked full text finding the statement names shows [Volltext] with its quote and section;
    the others show what was read of them for it, [nur Abstract] or [nur Titel]."""
    lines, label = [], _REPORT[language]['source']
    for row in rows[:12] if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        text, cited = _checked_text(row.get('text'), works, removed, 600)
        given = row.get('sources') if isinstance(row.get('sources'), list) else []
        numbers = _numbers(given, len(works))
        removed['citations'] += len(given) - len(numbers)
        named = _named_findings(row, works, removed)
        numbers += [number for number in [*cited, *named] if number not in numbers]
        if not text or not numbers:
            removed['statements'] += 1
            continue
        sources = [works[number - 1] for number in numbers]
        quote = checked_quote(row.get('quote'), sources)
        if isinstance(row.get('quote'), str) and row['quote'].strip() and not quote:
            removed['quotes'] += 1
        lines.append(text + (f' „{_markdown(quote)}“' if quote else ''))
        lines.append('')
        for number, work in zip(numbers, sources):
            found = named.get(number)
            if found:
                evidence = f"{_full_level(found, language)}: „{_markdown(found['quote'])}“ – "
            else:
                evidence = f'{_level(work, language)}: '
            lines.append(f'- {label} [{number}] {evidence}{_source_line(work, language)}')
        lines.append('')
    return lines


def _count(number):
    return f'{number:,}'.replace(',', '.')


def _day(date, language):
    """„2026-12-06“ as a person writes it in German: „6.12.2026“."""
    year, month, day = date.split('-')
    return f'{int(day)}.{int(month)}.{year}' if language == 'de' else date


def _duration(seconds, t):
    minutes, rest = divmod(int(seconds), 60)
    return t['minutes'].format(m=minutes, s=rest) if minutes else t['seconds'].format(s=rest)


def _several(forms, numbers):
    """„1 Zitat …“ / „3 Zitate …“ for every kind that happened, in the order of the texts."""
    return [forms[kind][numbers[kind] != 1].format(n=numbers[kind]) for kind in forms if numbers[kind]]


def _snowball_line(ball, t):
    """What following the citations did (Literatur 5), or why it did not take place."""
    from myai.literature_review import SNOWBALL_TAKEN

    if not ball['starts']:
        return t['snowball_no_start']
    fetched = ball.get('cited', 0) + ball.get('citing', 0)
    if not fetched and (ball.get('stopped') or ball.get('failed')):
        why = ball.get('stopped') or 'failed'
        return t['snowball_failed'][why].format(message=_markdown(ball.get('message', '')))
    line = t['snowball'][ball['starts'] != 1].format(starts=ball['starts'], cited=ball['cited'], citing=ball['citing'])
    if ball['new']:
        line += t['snowball_new'].format(
            new=ball['new'], rated=ball['rated'], suitable=ball['suitable'], taken=ball['taken'], most=SNOWBALL_TAKEN
        )
    elif fetched:
        line += t['snowball_nothing_new']
    line += ''.join(_several(t['snowball_more'], {kind: ball.get(kind, 0) for kind in t['snowball_more']}))
    if ball.get('stopped'):
        line += t['snowball_cut'][ball['stopped']].format(message=_markdown(ball.get('message', '')))
    return line


def report(run, written):
    """The whole report as Markdown. Everything about a work comes from the hit list; ``written`` is model text."""
    plan, works, counts = run['plan'], run['top'], run['counts']
    language = plan['language']
    t = _REPORT[language]
    removed = {'citations': 0, 'statements': 0, 'quotes': 0, 'full_quotes': 0}
    written = written if isinstance(written, dict) else {}
    summary, _ = _checked_text(written.get('summary'), works, removed, 2500)
    findings = _findings(written.get('statements'), works, language, removed)
    counter = _findings(written.get('counter'), works, language, removed)
    gaps, _ = _checked_text(written.get('gaps'), works, removed, 600)
    date = _day(run['date'], language)
    out = [t['title'] + _markdown(plan['question']), '']
    if not works:
        out += [t['nothing'], '']
    elif summary:
        out += [t['short'] + summary, '']
    else:
        out += [t['no_time_text' if run.get('report_cut') else 'no_text'], '']
    read = run.get('fulltext') or {}
    full = [work for work in works if work.get('findings')]
    if full:
        out += [t['orienting_full'].format(date=date, n=len(full), top=len(works)), '']
    else:
        out += [t['orienting'].format(date=date), '']
    if findings:
        out += [t['say'], '', *findings]
    if counter:
        out += [t['against'], '', *counter]
    if works:
        out += ['## ' + (t['best_one'] if len(works) == 1 else t['best'].format(n=len(works))), '']
        if len(works) < TOP:
            out += [t['fewer'].format(n=len(works), top=TOP), '']
        for number, work in enumerate(works, 1):
            name = _foreign(work['title']) or t['untitled']
            head = f"**{number}.** [{name}]({_href(work['url'])})" if work['url'] else f'**{number}.** {name}'
            facts = [
                STUDY[work['study']][language != 'de'],
                t['cited'].format(n=_count(work['cited_by'])),
                t['full_read'] if work.get('findings') else _level(work, language).strip('[]'),
                *([t['over_citations']] if work.get('snowball') else []),
            ]
            if work['free_url']:
                facts.append(f"[{t['free']}]({_href(work['free_url'])})")
            reliable = belastbarkeit(work, language)
            fit = passung(work, language)
            because = _RELIABLE[language]['because'].format(reasons='; '.join(reliable['reasons']))
            out += [head, '', f'- {_source_line(work, language)}', '- ' + ' · '.join(facts)]
            out.append(f"- {_RELIABLE[language]['reliable']}**{reliable['level']}**{because}")
            if fit:
                out.append(f"- {_RELIABLE[language]['fit']}**{fit}**")
            if work['reason']:
                out.append(t['why'] + _markdown(work['reason']))
            for found in (work.get('findings') or ())[:2]:
                section = _markdown(found['section'])[:80]
                where = t['in_full'] + (t['in_section'].format(section=section) if section else '')
                out.append(f"{where}: {_markdown(found['text'])} „{_markdown(found['quote'])}“")
            out.append('')
    out += [t['how'], '', t['searched'].format(date=date, period=_period(plan, _TEXT[language]))]
    for search in run['searches']:
        page = t['second_page'] if search['page'] > 1 else ''
        if search.get('failed'):
            result = t['failed']
        else:
            result = t['hits'].format(total=_count(search['total']), found=search['found'], new=search['new'])
        out.append(f"- {t['search']} `{search['query'].replace('`', '')}`{page}: {result}")
    if run.get('searches_cut'):
        out.append(t['searches_cut'].format(n=run['searches_cut']))
    if run.get('saturated'):
        out.append(t['saturated'])
    numbers = (
        _count(counts['found']),
        _count(counts['duplicates']),
        counts['retracted'],
        _count(counts['merged']),
        counts['rated'],
        counts['suitable'],
        len(works),
    )
    out.append(t['numbers'] + ' → '.join(f'{word} {number}' for word, number in zip(t['chain'], numbers)))
    kinds = _several(t['left'], counts)
    if kinds:
        out.append(t['left_head'] + '; '.join(kinds) + '.')
    out.append(
        t['sorted'].format(by=t['by_meaning' if run['by_meaning'] else 'by_words'], model=_markdown(run['model']))
    )
    if run.get('control'):
        checked, hits = run['control']
        out.append(
            t['control'].format(checked=checked, hits=hits) + (t['control_more'] if run.get('extended') else '.')
        )
    if run.get('no_time'):
        wanted = counts['rated'] + run.get('unrated', 0) + run['no_time']
        out.append(t['no_time'].format(rated=counts['rated'], wanted=wanted))
    if run.get('unrated'):
        out.append(t['unrated'].format(n=run['unrated']))
    if works and run.get('snowball'):
        out.append(_snowball_line(run['snowball'], t))
    if works and read.get('checked'):
        line = t['fulltext'].format(
            read=len(full),
            top=len(works),
            available=read['available'],
            most=read['most'],
            passages=read['passages'],
            by=t['passages_meaning' if read.get('by_meaning') else 'passages_words'],
        )
        states = Counter(work.get('fulltext') for work in works)
        for kind, state in (('fulltext_broken', 'broken'), ('fulltext_empty', 'empty')):
            if states[state]:
                line += t[kind][states[state] != 1].format(n=states[state])
        if states['skipped']:
            stop = t['stopped'][read.get('stopped') or 'time'].format(message=_markdown(read.get('message', '')))
            line += t['fulltext_skipped'][states['skipped'] != 1].format(n=states['skipped']) + stop
        out.append(line)
    elif works and read:
        out.append(t['fulltext_unchecked'])
    removed['full_quotes'] = read.get('dropped', 0)
    if any(removed.values()):
        out.append(t['removed_head'] + '; '.join(_several(t['removed'], removed)) + '.')
    out.append(t['automatic'])
    if run['cost'][0] == 'estimate':
        cost = in_words(run['cost'][1], language == 'de')
    else:
        cost = t['cost_free' if run['cost'][0] == 'free' else 'cost_unknown']
    done = sum(not search.get('failed') for search in run['searches'])
    duration = _duration(run['seconds'], t)
    files = read.get('files', 0)
    asked = (run.get('snowball') or {}).get('requests', 0)
    citations = t['citations'][asked != 1].format(n=asked) if asked else ''
    if citations:
        citations = (', ' if files else ' und ' if language == 'de' else ' and ') + citations
    if files:
        amount = in_words(read['usd'], language == 'de')
        out.append(
            t['spent_files'][files != 1].format(
                duration=duration, cost=cost, done=done, citations=citations, files=files, amount=amount
            )
        )
    else:
        out.append(t['spent'].format(duration=duration, cost=cost, done=done, citations=citations))
    out += ['', t['missing'], '']
    if full:
        if len(works) > len(full):
            out.append(t['abstracts_some'].format(n=len(works) - len(full)))
    else:
        out.append(t['abstracts_only'])
    if run.get('no_time') or run.get('searches_cut'):
        out.append(t['time_short'])
    numbered = list(enumerate(works, 1))
    if read.get('checked'):
        none = [number for number, work in numbered if work.get('fulltext') == 'none']
        if none:
            out.append(t['no_fulltext'].format(numbers=', '.join(map(str, none))))
        unread = [number for number, work in numbered if work.get('fulltext') not in ('none', 'read', None)]
        if unread:
            out.append(t['not_read'].format(numbers=', '.join(map(str, unread))))
    else:
        closed = [number for number, work in numbered if not work['free_url']]
        if closed:
            out.append(t['closed'].format(numbers=', '.join(map(str, closed))))
    titles = [number for number, work in enumerate(works, 1) if not work['abstract']]
    if titles:
        out.append(t['titles'].format(numbers=', '.join(map(str, titles))))
    weak = [
        search['query']
        for search in run['searches']
        if not search.get('failed') and search['page'] == 1 and search['total'] < 5
    ]
    if weak:
        out.append(t['weak'] + ', '.join(f"`{query.replace('`', '')}`" for query in weak))
    if gaps:
        out.append('- ' + gaps)
    return '\n'.join(out).strip() + '\n'
