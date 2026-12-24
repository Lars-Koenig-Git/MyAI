"""
tool_implementations.py

Extracted tool implementation functions (do_* and helpers) from agent_tools.py.
These handle the actual execution logic for each tool type.
"""

import logging


# Search domain extracted to src/tools/search.py (slice 1, #4082/#4071).
# Re-imported here so this module stays a working facade.
from myai.engine.tools.search import do_search_chats  # noqa: F401

# Notes domain extracted to src/tools/notes.py (slice 1, #4082/#4071).
from myai.engine.tools.notes import do_manage_notes  # noqa: F401

# Calendar domain extracted to src/tools/calendar.py (slice 1, #4082/#4071).
from myai.engine.tools.calendar import do_manage_calendar  # noqa: F401

# Shared helpers live in src/tools/_common.py. Re-exported here so the
# function-local `from myai.engine.tool_implementations import _INTERNAL_BASE` (and
# friends) used by domain files still resolve through this facade.
from myai.engine.tools._common import _parse_tool_args, _INTERNAL_BASE, _internal_headers  # noqa: F401

logger = logging.getLogger(__name__)
