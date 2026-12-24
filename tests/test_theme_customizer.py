"""Das Aussehen per Chat ändern (``myai.theme_customizer``): nur geprüfte Werte, echte Variablen aus tokens.css, lesbare
Farben, Wünsche ohne Speichern und je Person ein Rückgängig. Alles gegen eine echte Datenbank."""

from pathlib import Path
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai import theme_customizer as tc

TOKENS = Path(__file__).resolve().parent.parent / 'myai' / 'web' / 'tokens.css'


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}')
    with sessionmaker(bind=engine)() as session:
        tc.init_store(session)
        tc.init_store(session)  # repeatable
        session.commit()
        yield session


def theme(**changes):
    return {**tc.DEFAULT_THEME, **changes}


# The theme itself ----------------------------------------------------------------------------------------------------


def test_default_and_every_value_of_every_choice_is_valid():
    assert tc.validate_theme(tc.DEFAULT_THEME) == tc.DEFAULT_THEME
    assert tc.validate_theme({}) == tc.DEFAULT_THEME
    for field, options in (
        ('mode', tc.MODES),
        ('surface_tone', tc.TONES),
        ('radius', tc.RADII),
        ('density', tc.DENSITIES),
        ('font', tc.FONTS),
        ('accent', tuple(tc.ACCENTS)),
    ):
        for option in options:
            assert tc.validate_theme({field: option})[field] == option
    assert tc.validate_theme({'accent': '#4A90E2'})['accent'] == '#4a90e2'
    assert tc.validate_theme({'accent': ' Blau '})['accent'] == 'blau'
    assert tc.validate_theme({'accent': 'tuerkis'})['accent'] == 'türkis'
    assert tc.validate_theme({'font_scale': 1})['font_scale'] == 1.0
    assert tc.validate_theme({'font_scale': 0.9})['font_scale'] == 0.9
    assert tc.validate_theme({'font_scale': 1.2})['font_scale'] == 1.2


@pytest.mark.parametrize(
    'bad',
    [
        {'colour': 'red'},
        {'css': 'body{display:none}'},
        {'accent': '#12345'},
        {'accent': '#1234567'},
        {'accent': '#ggg000'},
        {'accent': '1f5fbf'},
        {'accent': 'rgb(1,2,3)'},
        {'accent': 'red;}'},
        {'accent': '#1f5fbf;'},
        {'accent': '#1f5fbf}body{x:y'},
        {'accent': 'expression(alert(1))'},
        {'accent': 'url(http://evil.example/x.png)'},
        {'accent': 'https://evil.example/x'},
        {'accent': 'var(--bg)'},
        {'accent': 5},
        {'accent': None},
        {'mode': 'dark;'},
        {'mode': 'Dark'},
        {'mode': True},
        {'surface_tone': 'url(x)'},
        {'radius': '8px'},
        {'density': ['compact']},
        {'font': 'Comic Sans'},
        {'font': 'url(x)'},
        {'font': None},
        {'font_scale': True},
        {'font_scale': False},
        {'font_scale': '1.1'},
        {'font_scale': None},
        {'font_scale': 0.89},
        {'font_scale': 1.21},
        {'font_scale': 0},
        {'font_scale': -1},
        {'font_scale': float('nan')},
        {'font_scale': float('inf')},
        {1: 'x'},
    ],
)
def test_nothing_unknown_or_malformed_gets_through(bad):
    with pytest.raises(tc.ThemeError):
        tc.validate_theme(bad)
    with pytest.raises(tc.ThemeError):
        tc.to_css_vars(bad)


def test_something_that_is_not_a_mapping_is_refused_and_the_message_never_repeats_the_input():
    for bad in (None, 'dark', ['mode'], 3):
        with pytest.raises(tc.ThemeError):
            tc.validate_theme(bad)
    with pytest.raises(tc.ThemeError) as refused:
        tc.validate_theme({'accent': 'url(http://evil.example)'})
    assert 'evil' not in str(refused.value) and 'url' not in str(refused.value)


def test_a_partial_theme_keeps_the_rest_of_the_base():
    base = theme(mode='light', radius='round')
    assert tc.validate_theme({'density': 'compact'}, base) == {**base, 'density': 'compact'}


# Readability ---------------------------------------------------------------------------------------------------------


def test_contrast_ratio_follows_wcag():
    assert tc.contrast_ratio('#000000', '#ffffff') == pytest.approx(21.0)
    assert tc.contrast_ratio('#ffffff', '#000000') == pytest.approx(21.0)
    assert tc.contrast_ratio('#777777', '#777777') == pytest.approx(1.0)
    assert tc.contrast_ratio('#767676', '#ffffff') == pytest.approx(4.54, abs=0.01)
    assert tc.relative_luminance('#ffffff') == pytest.approx(1.0)
    assert tc.relative_luminance('#000000') == 0.0
    with pytest.raises(tc.ThemeError):
        tc.contrast_ratio('red', '#ffffff')


def test_every_surface_palette_is_readable():
    for (mode, tone), palette in tc._SURFACES.items():
        for surface in ('surface', 'raised', 'inset'):
            for text in ('ink', 'muted', 'muted_strong'):
                ratio = tc.contrast_ratio(palette[text], palette[surface])
                assert ratio >= tc.TEXT_CONTRAST, (mode, tone, text, surface, ratio)
        assert tc.contrast_ratio(palette['line'], palette['surface']) > 1.0


def test_a_colour_you_cannot_see_is_refused_in_german_with_a_readable_suggestion():
    with pytest.raises(tc.ReadabilityError, match='dunklen Hintergrund') as dark:
        tc.validate_theme({'accent': '#101820', 'mode': 'dark'})
    with pytest.raises(tc.ReadabilityError, match='hellen Hintergrund') as light:
        tc.validate_theme({'accent': '#f5f5f5', 'mode': 'light'})
    for refused, mode in ((dark.value, 'dark'), (light.value, 'light')):
        assert tc.validate_theme({'accent': refused.suggestion, 'mode': mode})['accent'] == refused.suggestion
    # one that fits "dark" but not "light" is no good for "system"
    with pytest.raises(tc.ReadabilityError):
        tc.validate_theme({'accent': '#e8f0ff', 'mode': 'system'})
    assert tc.validate_theme({'accent': '#e8f0ff', 'mode': 'dark'})


def test_suggest_readable_accent_changes_as_little_as_needed():
    assert tc.suggest_readable_accent('#5b9bf0', 'dark') == '#5b9bf0'
    near = tc.suggest_readable_accent('#101820', 'dark')
    assert tc.contrast_ratio(near, tc._SURFACES[('dark', 'cool')]['surface']) >= tc.UI_CONTRAST
    both = tc.suggest_readable_accent('#101820', 'system', 'warm')
    for mode in ('dark', 'light'):
        assert tc.validate_theme({'accent': both, 'mode': 'system', 'surface_tone': 'warm'})
        assert tc.contrast_ratio(both, tc._SURFACES[(mode, 'warm')]['surface']) >= tc.UI_CONTRAST
    with pytest.raises(tc.ThemeError):
        tc.suggest_readable_accent('#101820', 'sepia')
    with pytest.raises(tc.ThemeError):
        tc.suggest_readable_accent('pink', 'dark')


@pytest.mark.parametrize('accent', list(tc.ACCENTS))
@pytest.mark.parametrize('tone', tc.TONES)
@pytest.mark.parametrize('dark', [True, False])
def test_named_colours_and_coloured_text_are_readable_on_every_background(accent, tone, dark):
    surfaces = tc._SURFACES[('dark' if dark else 'light', tone)]
    colour = tc.ACCENTS[accent][0 if dark else 1]
    for key in ('surface', 'raised'):
        assert tc.contrast_ratio(colour, surfaces[key]) >= tc.UI_CONTRAST, (accent, tone, dark, key)
    assert tc.contrast_ratio(tc.accent_ink(accent, dark, tone), surfaces['surface']) >= tc.TEXT_CONTRAST
    assert tc.contrast_ratio(tc.accent_ink(accent, dark, tone), surfaces['raised']) >= tc.TEXT_CONTRAST


def test_the_text_colour_of_a_custom_accent_is_derived_to_be_readable():
    for mode, accent in (('dark', '#4a90e2'), ('dark', '#f0954a'), ('dark', '#4cbf7a'), ('light', '#1f5fbf')):
        variables = tc.to_css_vars(tc.validate_theme({'accent': accent, 'mode': mode}))
        assert tc.contrast_ratio(variables['--myai-violet'], variables['--bg']) >= tc.TEXT_CONTRAST
        assert tc.contrast_ratio(variables['--myai-violet'], variables['--panel']) >= tc.TEXT_CONTRAST
        assert tc.contrast_ratio(variables['--red'], variables['--bg']) >= tc.UI_CONTRAST


@pytest.mark.parametrize('accent', [*tc.ACCENTS, '#4a90e2', '#b3500d', '#1f7a45'])
@pytest.mark.parametrize('tone', tc.TONES)
@pytest.mark.parametrize('mode', ['dark', 'light'])
def test_the_accent_used_for_small_text_is_readable_at_text_contrast(accent, tone, mode):
    try:
        theme = tc.validate_theme({'accent': accent, 'mode': mode, 'surface_tone': tone})
    except tc.ReadabilityError:
        pytest.skip('this custom colour is refused for this background')
    variables = tc.to_css_vars(theme)
    for name in ('--myai-magenta', '--myai-violet'):
        assert tc.contrast_ratio(variables[name], variables['--bg']) >= tc.TEXT_CONTRAST, name
        assert tc.contrast_ratio(variables[name], variables['--panel']) >= tc.TEXT_CONTRAST, name
    assert tc.contrast_ratio(variables['--red'], variables['--bg']) >= tc.UI_CONTRAST


# Output for the page -------------------------------------------------------------------------------------------------


def tokens_variables():
    return set(re.findall(r'(--[a-z0-9-]+)\s*:', TOKENS.read_text(encoding='utf-8')))


def test_every_emitted_variable_really_exists_in_tokens_css_and_nothing_else_comes_out():
    declared = tokens_variables()
    assert tc.ALLOWED_VARS <= declared, sorted(tc.ALLOWED_VARS - declared)
    value = re.compile(r'#[0-9a-f]{6}|[0-9.]+|[0-9]+px')
    for mode in tc.MODES:
        for tone in tc.TONES:
            for radius in tc.RADII:
                for accent in (*tc.ACCENTS, '#808080'):
                    chosen = theme(mode=mode, surface_tone=tone, radius=radius, accent=accent)
                    for prefers_dark in (True, False):
                        variables = tc.to_css_vars(chosen, prefers_dark=prefers_dark)
                        assert set(variables) == tc.ALLOWED_VARS
                        assert all(isinstance(key, str) and isinstance(item, str) for key, item in variables.items())
                        assert all(value.fullmatch(item) for item in variables.values()), variables
                        assert not any(char in item for item in variables.values() for char in ';{}()"\' :/\\')


def test_the_default_theme_looks_like_the_studio_dark_values_in_tokens_css():
    variables = tc.to_css_vars(tc.DEFAULT_THEME)
    css = TOKENS.read_text(encoding='utf-8')
    for name in (
        '--myai-surface',
        '--myai-surface-raised',
        '--myai-line',
        '--myai-ink',
        '--myai-muted',
        '--myai-magenta',
    ):
        assert re.search(rf'{name}:\s*{variables[name]};', css), name
    assert variables['--radius-scale'] == '1' and variables['--radius-full'] == '999px'


def test_choices_change_the_variables():
    assert tc.to_css_vars(theme(radius='sharp'))['--radius-scale'] == '0'
    assert tc.to_css_vars(theme(radius='sharp'))['--radius-full'] == '0px'
    assert tc.to_css_vars(theme(radius='round'))['--radius-scale'] == '1.5'
    assert tc.to_css_vars(theme(mode='light'))['--bg'] == '#e9eef3'
    assert tc.to_css_vars(theme(surface_tone='warm'))['--bg'] != tc.to_css_vars(theme())['--bg']
    assert tc.to_css_vars(theme(accent='blau'))['--red'] == '#5b9bf0'
    assert tc.to_css_vars(theme(accent='blau', mode='light'))['--red'] == '#1f5fbf'


def test_system_mode_follows_the_device_and_needs_a_real_yes_or_no():
    dark = tc.to_css_vars(theme(mode='system'), prefers_dark=True)
    light = tc.to_css_vars(theme(mode='system'), prefers_dark=False)
    assert dark == tc.to_css_vars(theme(mode='dark')) and light == tc.to_css_vars(theme(mode='light'))
    assert tc.to_layout(theme(mode='system'), prefers_dark=False)['color_scheme'] == 'light'
    with pytest.raises(tc.ThemeError):
        tc.to_css_vars(theme(mode='system'), prefers_dark='yes')


def test_density_and_text_size_come_out_as_checked_layout_values():
    assert tc.to_layout(theme(density='compact', font_scale=1.1)) == {
        'color_scheme': 'dark',
        'density_class': 'density-compact',
        'font_scale': 1.1,
    }
    assert tc.to_layout(theme())['density_class'] is None
    assert tc.to_layout(theme(density='spacious'))['density_class'] == 'density-spacious'
    with pytest.raises(tc.ThemeError):
        tc.to_layout({'density': 'huge'})


def test_the_fonts_are_the_ones_of_the_page():
    web = TOKENS.parent
    listed = re.search(r'const FONT_CHOICES = \[([^\]]+)\]', (web / 'js' / 'theme.js').read_text(encoding='utf-8'))
    assert tuple(re.findall(r"'([a-z]+)'", listed.group(1))) == tc.FONTS
    css = TOKENS.read_text(encoding='utf-8')
    assert tc.DEFAULT_THEME['font'] == 'standard' and 'font_class' not in tc.to_layout(tc.DEFAULT_THEME)
    for font in tc.FONTS[1:]:
        assert f':root.font-{font} {{' in css, font
        assert tc.to_layout(theme(font=font))['font_class'] == f'font-{font}'


# Presets and wishes --------------------------------------------------------------------------------------------------


def test_presets_are_calm_german_and_valid():
    assert list(tc.PRESETS) == [
        'Standard',
        'Warm & ruhig',
        'Klar & sachlich',
        'Kontrastreich',
        'Kompakt',
        'Große Schrift',
    ]
    assert tc.PRESETS['Standard'] == tc.DEFAULT_THEME
    for name, preset in tc.PRESETS.items():
        assert set(tc.FIELDS) - set(preset) == (set() if name == 'Standard' else {'font'}), name
        assert tc.validate_theme(preset) == {'font': 'standard', **preset}, name
        assert tc.to_css_vars(preset)
    assert tc.PRESETS['Große Schrift']['font_scale'] == 1.2 and tc.PRESETS['Kompakt']['density'] == 'compact'


def snapshot(db):
    return (db.get(tc.ThemeSetting, 'alice'), db.query(tc.ThemeSetting).count())


@pytest.mark.parametrize(
    ('wish', 'patch'),
    [
        ('mach es etwas wärmer und runder', {'surface_tone': 'warm', 'radius': 'round'}),
        ('Mach es ein bisschen kühler und eckiger', {'radius': 'sharp'}),
        ('dunkel und kompakter', {'density': 'compact'}),
        ('hell und luftiger', {'mode': 'light', 'density': 'spacious'}),
        ('etwas größer', {'font_scale': 1.1}),
        ('viel größer', {'font_scale': 1.2}),
        ('kleiner bitte', {'font_scale': 0.9}),
        ('eckiger', {'radius': 'sharp'}),
        ('neutraler', {'surface_tone': 'neutral'}),
        ('blau', {'accent': 'blau'}),
        ('Mach die Farbe grün!', {'accent': 'grün'}),
        ('türkis', {}),
        ('ich hätte gern orange', {'accent': 'orange'}),
        ('violett', {'accent': 'violett'}),
        ('mach es rot', {'accent': 'rot'}),
        ('wie mein Gerät', {'mode': 'system'}),
    ],
)
def test_german_wishes_become_a_patch(wish, patch, db):
    answer = tc.interpret_wish(wish, tc.DEFAULT_THEME)
    assert answer['patch'] == patch, answer
    assert answer['preview'] == tc.validate_theme(patch, tc.DEFAULT_THEME)
    assert answer['action'] is None
    assert answer['summary'].strip()


def test_a_wish_only_proposes_it_never_saves_and_never_touches_the_database(db):
    before = snapshot(db)
    tc.apply_theme(db, 'alice', theme(radius='sharp'))
    saved = tc.get_theme(db, 'alice')
    for wish in ('wärmer und runder', 'dunkel und kompakter', 'größer', 'blau', 'standard', 'wie vorher', 'hell'):
        answer = tc.interpret_wish(wish, saved)
        assert tc.get_theme(db, 'alice') == saved, wish
        assert answer['summary'].endswith(('?', 'Erst dann übernehme ich es.', '.')), answer
    assert before[1] == 0 and snapshot(db)[1] == 1
    assert tc.interpret_wish('wärmer', saved)['patch'] == {'surface_tone': 'warm'}


def test_the_sentence_is_plain_german_and_asks_before_anything_happens():
    answer = tc.interpret_wish('mach es etwas wärmer und runder', tc.DEFAULT_THEME)
    assert answer['summary'] == (
        'Ich würde warme Flächen und runde Ecken einstellen. Gefällt dir das? Erst dann übernehme ich es.'
    )
    assert tc.interpret_wish('größer', tc.DEFAULT_THEME)['summary'].startswith('Ich würde größere Schrift (110 %)')
    assert 'Hauptfarbe Blau' in tc.interpret_wish('blau', tc.DEFAULT_THEME)['summary']
    for banned in ('Token', 'Kontext', 'Akzent', 'CSS', 'Variable'):
        assert banned not in answer['summary']


def test_steps_are_relative_and_stop_at_the_ends():
    warm = theme(surface_tone='warm', radius='round', font_scale=1.2, density='spacious')
    assert tc.interpret_wish('wärmer und runder und größer und luftiger', warm) == {
        'patch': {},
        'preview': warm,
        'summary': 'Das ist schon so eingestellt, mehr geht hier nicht.',
        'action': None,
    }
    assert tc.interpret_wish('viel kühler', warm)['patch'] == {'surface_tone': 'cool'}
    assert tc.interpret_wish('viel eckiger', warm)['patch'] == {'radius': 'sharp'}
    assert tc.interpret_wish('wärmer, dann doch wieder kühler', theme())['patch'] == {}


def test_standard_resets_and_wie_vorher_asks_for_undo():
    custom = theme(mode='light', radius='round', accent='blau')
    reset = tc.interpret_wish('wieder Standard bitte', custom)
    assert reset['action'] == 'reset' and reset['preview'] == tc.DEFAULT_THEME
    assert reset['patch'] == {'mode': 'dark', 'radius': 'balanced', 'accent': 'türkis'}
    assert tc.interpret_wish('standard', tc.DEFAULT_THEME)['action'] is None
    undo = tc.interpret_wish('wie vorher', custom)
    assert undo['action'] == 'undo' and undo['patch'] == {} and undo['preview'] == custom


def test_named_presets_in_the_wish():
    answer = tc.interpret_wish('Nimm bitte Warm & ruhig', tc.DEFAULT_THEME)
    assert answer['preview'] == theme(**tc.PRESETS['Warm & ruhig']) and 'Warm & ruhig' in answer['summary']
    assert tc.interpret_wish('große schrift', tc.DEFAULT_THEME)['preview'] == theme(**tc.PRESETS['Große Schrift'])
    assert tc.interpret_wish('Kontrastreich', tc.DEFAULT_THEME)['preview'] == theme(**tc.PRESETS['Kontrastreich'])
    assert tc.interpret_wish('kompakt', tc.DEFAULT_THEME)['preview']['density'] == 'compact'
    assert 'schon eingestellt' in tc.interpret_wish('Kompakt', tc.PRESETS['Kompakt'])['summary']


@pytest.mark.parametrize(
    ('wish', 'font'),
    [
        ('OpenDyslexic bitte', 'opendyslexic'),
        ('Open Dyslexic', 'opendyslexic'),
        ('die Leseschrift', 'opendyslexic'),
        ('eine bessere Schrift', 'opendyslexic'),
        ('leichter lesbar', 'opendyslexic'),
        ('ich habe Legasthenie', 'opendyslexic'),
        ('Schrift mit Serifen', 'serif'),
        ('ohne Serifen', 'sans'),
        ('serifenlos', 'sans'),
        ('nimm die Systemschrift', 'sans'),
        ('Schreibmaschinenschrift', 'typewriter'),
        ('Monospace-Schrift', 'typewriter'),
    ],
)
def test_font_wishes(wish, font):
    answer = tc.interpret_wish(wish, tc.DEFAULT_THEME)
    assert answer['patch'] == {'font': font}, answer
    assert answer['preview'] == theme(font=font) and answer['action'] is None


def test_the_standard_font_is_not_the_standard_look():
    custom = theme(mode='light', accent='blau', font='opendyslexic')
    for wish in ('normale Schrift', 'Standardschrift', 'Standard Schrift', 'Schriftart auf Standard', 'Inter'):
        answer = tc.interpret_wish(wish, custom)
        assert answer['patch'] == {'font': 'standard'} and answer['action'] is None, (wish, answer)
    assert tc.interpret_wish('alles auf Standard', custom)['action'] == 'reset'
    assert tc.interpret_wish('größere Schrift', custom)['patch'] == {'font_scale': 1.1}
    both = tc.interpret_wish('größer und besser lesbar', tc.DEFAULT_THEME)
    assert both['patch'] == {'font_scale': 1.1, 'font': 'opendyslexic'}
    assert both['summary'].startswith('Ich würde die Leseschrift OpenDyslexic und größere Schrift (110 %) einstellen.')


def test_a_preset_keeps_the_reading_font_only_standard_puts_it_back(db):
    reading = theme(font='opendyslexic')
    answer = tc.interpret_wish('Kontrastreich', reading)
    assert answer['preview']['font'] == 'opendyslexic' and 'font' not in answer['patch']
    tc.apply_theme(db, 'alice', reading)
    assert tc.apply_theme(db, 'alice', tc.PRESETS['Kompakt'])['font'] == 'opendyslexic'
    assert tc.apply_theme(db, 'alice', tc.PRESETS['Standard'])['font'] == 'standard'
    assert tc.undo_theme(db, 'alice')['font'] == 'opendyslexic'


def test_nothing_understood_is_said_kindly_and_hostile_text_is_just_ignored():
    for wish in ('', '   ', None, 5, 'xyz', 'body { display: none }', "url('http://evil.example/x.png') wärmer;}"):
        answer = tc.interpret_wish(wish, tc.DEFAULT_THEME)
        assert set(answer['patch']) <= set(tc.FIELDS)
        tc.validate_theme(answer['preview'])
        assert 'evil' not in answer['summary'] and 'url' not in answer['summary']
    assert tc.interpret_wish('xyz', tc.DEFAULT_THEME)['summary'].startswith('Das habe ich nicht verstanden')
    assert tc.interpret_wish('wärmer', tc.DEFAULT_THEME)['patch'] == {'surface_tone': 'warm'}
    with pytest.raises(tc.ThemeError):
        tc.interpret_wish('blau', {'mode': 'dark;'})


def test_a_wish_that_makes_the_colour_unreadable_moves_it_and_says_so():
    custom = theme(mode='dark', accent='#e8f0ff')
    answer = tc.interpret_wish('hell', custom)
    assert answer['patch']['mode'] == 'light' and answer['patch']['accent'] != '#e8f0ff'
    assert 'angepasst' in answer['summary']
    assert tc.validate_theme(answer['preview']) == answer['preview']


# Storage and undo ----------------------------------------------------------------------------------------------------


def test_without_a_row_the_standard_look_is_used_and_nothing_is_written(db):
    assert tc.get_theme(db, 'alice') == tc.DEFAULT_THEME
    assert tc.get_theme(db, 'alice') is not tc.DEFAULT_THEME
    assert tc.can_undo(db, 'alice') is False
    assert tc.undo_theme(db, 'alice') is None
    assert tc.reset_theme(db, 'alice') == tc.DEFAULT_THEME
    assert db.query(tc.ThemeSetting).count() == 0


def test_preview_reads_only(db):
    tc.apply_theme(db, 'alice', theme(radius='round'))
    seen = tc.preview_theme(db, 'alice', {'accent': 'grün'})
    assert seen == theme(radius='round', accent='grün')
    assert tc.get_theme(db, 'alice') == theme(radius='round')
    with pytest.raises(tc.ThemeError):
        tc.preview_theme(db, 'alice', {'accent': 'url(x)'})
    assert tc.get_theme(db, 'alice') == theme(radius='round')


def test_apply_keeps_the_previous_look_and_undo_brings_it_back(db):
    first = tc.apply_theme(db, 'alice', {'surface_tone': 'warm'})
    assert first == theme(surface_tone='warm') and tc.can_undo(db, 'alice')
    second = tc.apply_theme(db, 'alice', {'radius': 'round', 'accent': 'blau'})
    assert second == theme(surface_tone='warm', radius='round', accent='blau')
    db.commit()
    assert tc.undo_theme(db, 'alice') == first
    assert tc.get_theme(db, 'alice') == first
    assert tc.can_undo(db, 'alice') is False and tc.undo_theme(db, 'alice') is None
    assert tc.get_theme(db, 'alice') == first


def test_applying_the_same_look_again_does_not_wipe_the_undo(db):
    tc.apply_theme(db, 'alice', {'mode': 'light'})
    tc.apply_theme(db, 'alice', {'radius': 'sharp'})
    tc.apply_theme(db, 'alice', {'radius': 'sharp'})
    assert tc.undo_theme(db, 'alice') == theme(mode='light')


def test_apply_refuses_bad_input_and_changes_nothing(db):
    tc.apply_theme(db, 'alice', {'mode': 'light'})
    for bad in ({'accent': 'red;}'}, {'font_scale': 5}, {'nope': 1}, {'accent': '#f5f5f5'}, 'dark', None):
        with pytest.raises(tc.ThemeError):
            tc.apply_theme(db, 'alice', bad)
    assert tc.get_theme(db, 'alice') == theme(mode='light') and tc.can_undo(db, 'alice')


def test_reset_can_itself_be_undone(db):
    custom = tc.apply_theme(db, 'alice', {'mode': 'light', 'radius': 'sharp'})
    assert tc.reset_theme(db, 'alice') == tc.DEFAULT_THEME
    assert tc.get_theme(db, 'alice') == tc.DEFAULT_THEME
    assert tc.undo_theme(db, 'alice') == custom
    assert tc.reset_theme(db, 'alice') == tc.DEFAULT_THEME
    assert tc.reset_theme(db, 'alice') == tc.DEFAULT_THEME  # already standard: the undo stays
    assert tc.undo_theme(db, 'alice') == custom


def test_people_do_not_see_each_others_look_or_undo(db):
    tc.apply_theme(db, 'alice', {'mode': 'light'})
    tc.apply_theme(db, 'alice', {'accent': 'violett'})
    tc.apply_theme(db, 'bob', {'surface_tone': 'warm'})
    assert tc.get_theme(db, 'alice') == theme(mode='light', accent='violett')
    assert tc.get_theme(db, 'bob') == theme(surface_tone='warm')
    assert tc.undo_theme(db, 'bob') == tc.DEFAULT_THEME
    assert tc.get_theme(db, 'alice') == theme(mode='light', accent='violett') and tc.can_undo(db, 'alice')
    tc.reset_theme(db, 'alice')
    assert tc.get_theme(db, 'bob') == tc.DEFAULT_THEME
    tc.apply_theme(db, 'bob', {'radius': 'round'})
    assert tc.get_theme(db, 'alice') == tc.DEFAULT_THEME and tc.get_theme(db, 'bob') == theme(radius='round')


def test_forget_owner_removes_only_that_person(db):
    tc.apply_theme(db, 'alice', {'mode': 'light'})
    tc.apply_theme(db, 'bob', {'mode': 'light', 'radius': 'sharp'})
    assert tc.forget_owner(db, 'alice') == 1
    assert tc.forget_owner(db, 'alice') == 0
    assert tc.get_theme(db, 'alice') == tc.DEFAULT_THEME and tc.can_undo(db, 'alice') is False
    assert tc.get_theme(db, 'bob') == theme(mode='light', radius='sharp')


def test_a_missing_person_is_refused(db):
    for owner in ('', '  ', None, 5):
        for call in (tc.get_theme, tc.undo_theme, tc.reset_theme, tc.forget_owner, tc.can_undo):
            with pytest.raises(ValueError, match='Person fehlt'):
                call(db, owner)
        with pytest.raises(ValueError, match='Person fehlt'):
            tc.apply_theme(db, owner, {})


def test_a_damaged_row_counts_as_standard_instead_of_reaching_the_page(db):
    db.add(
        tc.ThemeSetting(
            owner='alice', current={'mode': 'dark', 'accent': 'url(http://evil.example)'}, previous={'css': 'x'}
        )
    )
    db.flush()
    assert tc.get_theme(db, 'alice') == tc.DEFAULT_THEME
    assert tc.can_undo(db, 'alice') is False and tc.undo_theme(db, 'alice') is None
    assert tc.apply_theme(db, 'alice', {'radius': 'round'}) == theme(radius='round')
