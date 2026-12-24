"""Pick the published skills that fit a question.

Compared on invented data in tools/context_eval/skills.py (M3): the former
word overlap against the whole skill found 20 % of the right skills. Meaning
search over name, purpose and use finds 89 %, the memory word search 69 %;
neither brought a skill to an unrelated question.
"""

import re

from myai import memory_recall

# Level 0.35 is cosine 0.675; at 0.3 unrelated questions get skills, at 0.4
# too many right ones fall away.
LEVEL = 0.35
# „Und jetzt?“ or „Warum so lange?“ says too little: at 0.35 it lies near any short skill.
SHORT_WORDS = 4
SHORT_LEVEL = 0.45
LIMIT = 2
_TEXT_CHARS = 2000


def skill_text(skill):
    """What is compared: name, purpose and when the skill applies, not its steps."""
    parts = (skill.get('name'), skill.get('description'), skill.get('when_to_use'))
    return ' '.join(str(part).strip() for part in parts if isinstance(part, str) and part.strip())[:_TEXT_CHARS]


def relevant_skills(question, skills, *, semantic, cancel=None):
    """At most LIMIT skills; word search while meaning search is off or not set up."""
    entries = [
        {'id': index, 'text': skill_text(skill), 'owner': '', 'character': '', 'kind': 'skill'}
        for index, skill in enumerate(skills)
    ]
    entries = [entry for entry in entries if entry['text']]
    if not entries:
        return []
    # The first LIMIT results always fit this budget.
    budget = LIMIT * _TEXT_CHARS
    if semantic:
        level = SHORT_LEVEL if len(question.split()) <= SHORT_WORDS else LEVEL
        ranked = memory_recall.rank(question, entries, semantic=True, threshold=level, max_chars=budget, cancel=cancel)
    else:
        ranked = memory_recall.rank(question, entries, semantic=False, max_chars=budget)
    return [skills[entry['id']] for entry in ranked[:LIMIT]]


# A6: "Führe den Skill „Seiten beobachten“ aus" or an automation with a skill names it.
# G: the interface calls skills "Arbeitsweisen" ("Führe die Arbeitsweise „…“ aus").
_NAMED = re.compile(r'\b(?:Skill|Arbeitsweise)\s+[„"»‚\']([^“"«‘\'\n]{1,120})[“"«‘\']', re.IGNORECASE)


def named_skill(message):
    match = _NAMED.search(message or '')
    return match[1].strip() if match else None


def same_skill(stored, named):
    """Skill names are stored as slugs: "Seiten beobachten" is seiten-beobachten."""
    from myai.services.memory.skill_format import slugify

    return bool(stored and named) and slugify(str(stored), '') == slugify(str(named), '')


def is_named(skill, named):
    """Named by its stored slug or by its shown title (the description keeps umlauts)."""
    return same_skill(skill.get('name'), named) or same_skill(skill.get('description'), named)


def pick_skills(question, skills, *, semantic, cancel=None):
    """A skill named in the question comes first, then the ones that fit; at most LIMIT."""
    name = named_skill(question)
    chosen = next((skill for skill in skills if is_named(skill, name)), None)
    found = relevant_skills(question, skills, semantic=semantic, cancel=cancel)
    if chosen is None:
        return found
    return [chosen, *[skill for skill in found if skill is not chosen]][:LIMIT]
