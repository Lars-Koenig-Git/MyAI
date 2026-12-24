"""How work that runs by itself stands and how it ended, as fixed words for the code.

Every decision (cards, notices, comparisons, retries) reads these values, never the sentence a person sees.
"""

# Going on: reserved but not begun; begun.
QUEUED, RUNNING = 'queued', 'running'
IN_FLIGHT = (QUEUED, RUNNING)

SUCCEEDED = 'succeeded'
PARTIAL = 'partial'  # a result, but not every chosen place was read or not every output was written
FAILED = 'failed'
SKIPPED = 'skipped'  # its time passed while everything was paused
NEEDS_USER = 'needs_user'  # waits for a permission or a setting only the person can give
CANCELLED = 'cancelled'
INTERRUPTED = 'interrupted'  # MyAI ended in the middle; nothing had been changed
OUTCOME_UNCLEAR = 'outcome_unclear'  # a change had begun and nobody knows whether it took effect
ENDED = (SUCCEEDED, PARTIAL, FAILED, SKIPPED, NEEDS_USER, CANCELLED, INTERRUPTED, OUTCOME_UNCLEAR)

# What came out of it.
RESULT = 'result'
NOTHING = 'nothing'  # looked, nothing new
REPLY_FOUND = 'reply_found'  # an answer in the mail conversation waited for
MAIL_FOUND = 'mail_found'  # a mail from the address; whether it is the answer only the person knows
NO_REPLY = 'no_reply'
UNCHECKED = 'unchecked'  # not everything could be looked at, so nothing is claimed
