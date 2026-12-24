"""Validation shared by saved proposal backup and direct device sync."""

import re


_HASH = re.compile(r'[0-9a-f]{64}\Z')


def validate_saved_proposal(row):
    state = row['state']
    if state not in ('pending', 'accepted', 'discarded'):
        raise ValueError('invalid document proposal state')
    revision, applied = row['revision'], row['applied_revision']
    if (
        not isinstance(revision, str)
        or not _HASH.fullmatch(revision)
        or (state == 'accepted' and (not isinstance(applied, str) or not _HASH.fullmatch(applied)))
        or (state != 'accepted' and applied is not None)
    ):
        raise ValueError('invalid document proposal revision')
    start, end = row['start'], row['end']
    if type(start) is not int or type(end) is not int or not 0 <= start < end < 2**63:
        raise ValueError('invalid document proposal selection')
    original, replacement = row['original'], row['replacement']
    if (
        not isinstance(original, str)
        or not isinstance(replacement, str)
        or len(original) > 12000
        or len(replacement) > 18000
        or (state == 'pending' and (not original.strip() or not replacement.strip()))
        or (state != 'pending' and (original or replacement))
    ):
        raise ValueError('invalid document proposal text')
