"""How a PDF lives in the document library.

A PDF document is a Markdown document whose first line points at the stored
file; below it stands the PDF's readable text, so search and the chat can use
it:

    <!-- pdf_source upload_id="abc.pdf" -->

Documents from the earlier form editor carry `pdf_form_source` instead; they
open as PDFs the same way. The device sync and the backup already carry the
stored file with such a document.
"""

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

_FORM_MARKER = re.compile(r'<!--\s*pdf_form_source\s+upload_id="(?P<upload_id>[^"]+)"(?:\s+fields="\d+")?\s*-->')
_MARKER = re.compile(r'<!--\s*pdf_source\s+upload_id="(?P<upload_id>[^"]+)"\s*-->')


def find_source_upload_id(content: str) -> Optional[str]:
    """The stored file a PDF document points at, or None; malformed ids are refused before any lookup."""
    from myai.engine.upload_handler import is_valid_upload_id

    m = _FORM_MARKER.search(content or "") or _MARKER.search(content or "")
    if not m:
        return None
    upload_id = m.group("upload_id")
    if not is_valid_upload_id(upload_id):
        logger.warning("Ignoring invalid pdf_source upload_id in document content: %r", upload_id)
        return None
    return upload_id


def render_plain_pdf_markdown(upload_id: str, title: str, body_text: Optional[str] = None) -> str:
    """The Markdown of a PDF document: the pointer, the title and the PDF's readable text."""
    lines: list[str] = [f'<!-- pdf_source upload_id="{upload_id}" -->', "", f"# {title}", ""]
    if body_text and body_text.strip():
        lines.append(body_text.strip())
        lines.append("")
    return "\n".join(lines) + "\n"
