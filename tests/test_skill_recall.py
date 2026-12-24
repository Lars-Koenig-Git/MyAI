import os
from pathlib import Path
import sys

os.environ.setdefault('MYAI_SYNTHETIC_DEMO', '1')

from myai import skill_recall  # noqa: E402

SKILLS = [
    {'name': 'Rechnung prüfen', 'description': 'Prüft Betrag und Fälligkeit.', 'when_to_use': 'Bei einer Rechnung.'},
    {'name': 'Reise planen', 'description': 'Stellt einen Reiseplan zusammen.', 'when_to_use': 'Vor einer Reise.'},
    {'name': 'Reise buchen', 'description': 'Bucht die Reise.', 'when_to_use': 'Wenn die Reise feststeht.'},
    {'name': 'Reise abrechnen', 'description': 'Rechnet die Reise ab.', 'when_to_use': 'Nach der Reise.'},
    {'name': '', 'description': None, 'when_to_use': ''},
]


def test_word_search_without_model_finds_the_skill_and_nothing_for_unrelated_questions():
    assert skill_recall.relevant_skills('Kannst du diese Rechnung prüfen?', SKILLS, semantic=False) == [SKILLS[0]]
    assert skill_recall.relevant_skills('Wie spät ist es in Tokio?', SKILLS, semantic=False) == []


def test_at_most_two_skills_even_when_more_match():
    assert len(skill_recall.relevant_skills('Hilf mir bei der Reise', SKILLS, semantic=False)) == 2


def test_meaning_search_compares_name_purpose_and_use_at_the_measured_level(monkeypatch):
    calls = []

    def rank(question, entries, semantic, threshold=None, max_chars=None, cancel=None):
        calls.append((semantic, threshold, [entry['text'] for entry in entries]))
        return [entries[3], entries[1], entries[2]]

    monkeypatch.setattr(skill_recall.memory_recall, 'rank', rank)
    assert skill_recall.relevant_skills('Hilf mir mit den Spesen der Dienstreise', SKILLS, semantic=True) == [
        SKILLS[3],
        SKILLS[1],
    ]
    semantic, threshold, texts = calls[0]
    assert semantic is True and threshold == skill_recall.LEVEL
    # A question that says next to nothing needs a closer match.
    skill_recall.relevant_skills('Und jetzt?', SKILLS, semantic=True)
    assert calls[1][1] == skill_recall.SHORT_LEVEL
    # Empty skills are skipped; the steps are not part of the compared text.
    assert texts[0] == 'Rechnung prüfen Prüft Betrag und Fälligkeit. Bei einer Rechnung.' and len(texts) == 4


def test_a_named_skill_comes_first_even_without_matching_words():
    assert skill_recall.named_skill('Führe den Skill „Reise buchen“ aus.') == 'Reise buchen'
    assert skill_recall.named_skill('Wende den skill "Rechnung prüfen" an') == 'Rechnung prüfen'
    assert skill_recall.named_skill('Was ist ein Skill?') is None
    picked = skill_recall.pick_skills(
        'Geplanter Auftrag:\nWende den Skill „reise abrechnen“ an.', SKILLS, semantic=False
    )
    assert picked[0] is SKILLS[3] and len(picked) <= skill_recall.LIMIT
    assert skill_recall.pick_skills('Skill „Gibt es nicht“', SKILLS, semantic=False) == []
    slugged = [{'name': 'seiten-beobachten', 'description': 'x', 'when_to_use': 'y'}]
    assert skill_recall.pick_skills('Führe den Skill „Seiten beobachten“ aus', slugged, semantic=False) == slugged


def test_the_gedaechtnis_names_a_skill_arbeitsweise_by_its_shown_title():
    # The slug loses umlauts; the title shown is the description.
    stored = [{'name': 'wochenplan-f-r-familie', 'description': 'Wochenplan für Familie', 'when_to_use': 'Sonntags'}]
    assert skill_recall.named_skill('Führe die Arbeitsweise „Wochenplan für Familie“ aus.') == 'Wochenplan für Familie'
    assert (
        skill_recall.pick_skills('Führe die Arbeitsweise „Wochenplan für Familie“ aus.', stored, semantic=False)
        == stored
    )
