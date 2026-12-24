"""Helpers for the optional markitdown document-extraction dependency.

markitdown (MIT, Microsoft) converts Office/EPUB documents to Markdown, which is
more token-efficient and model-legible than a raw text dump. It is **optional**
and may be missing from an install. When absent, callers
degrade gracefully (chat shows a hint; the RAG indexer skips the file) — the MIT
core never hard-depends on it. Mirrors the optional-dependency pattern in
`src/pdf_runtime.py`.
"""

import logging

logger = logging.getLogger(__name__)

MARKITDOWN_MISSING = (
    "Office/EPUB document extraction requires markitdown, an optional dependency that is not installed."
)

# Formats routed through markitdown. PDFs stay on pypdf (myai/pdf_fill.py);
# plain text/code/csv/json/markdown/html stay on the
# cheaper built-in text path. These are the formats currently dropped entirely.
MARKITDOWN_EXTS = frozenset({".docx", ".pptx", ".xlsx", ".xls", ".epub"})


def load_markitdown():
    """Return the MarkItDown class, or raise a user-facing setup hint."""
    try:
        from markitdown import MarkItDown  # optional dependency
    except ImportError as exc:
        raise RuntimeError(MARKITDOWN_MISSING) from exc
    return MarkItDown


def _extract_docx_native(path: str) -> str | None:
    """Pure-Python .docx text extractor — no external deps.

    A .docx file is just a zip of XML. The body prose lives in <w:t> runs
    inside <w:p> paragraphs. Iterating with ElementTree (rather than
    re.findall) keeps paragraph breaks intact and lets the XML parser handle
    namespaces + entity unescaping. Loses tables, footnotes, images and
    list bullets — keeps ~95% of "summarize this doc" content, which is the
    case people hit when markitdown isn't installed.
    """
    import zipfile
    import xml.etree.ElementTree as ET

    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            xml_bytes = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError, OSError):
        return None
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    paragraphs: list[str] = []
    for para in root.iter(f"{ns}p"):
        runs = [t.text or "" for t in para.iter(f"{ns}t")]
        line = "".join(runs).strip()
        if line:
            paragraphs.append(line)
    return "\n\n".join(paragraphs) if paragraphs else None


def convert_to_markdown(path: str) -> str | None:
    """Convert a document to Markdown text via markitdown.

    Returns the extracted Markdown, or ``None`` if markitdown is unavailable or
    the conversion fails — callers degrade gracefully rather than erroring.

    Fallback: when markitdown isn't installed and the file is a .docx, run
    the bundled pure-Python extractor so the most common case (Word docs)
    works out of the box. Other Office/EPUB formats still need markitdown.
    """
    try:
        markitdown_cls = load_markitdown()
    except RuntimeError:
        if isinstance(path, str) and path.lower().endswith(".docx"):
            text = _extract_docx_native(path)
            if text:
                logger.info(
                    "markitdown not installed — used native .docx extractor for %s",
                    path,
                )
                return text
        logger.warning("markitdown not installed; cannot extract %s", path)
        return None
    try:
        result = markitdown_cls().convert(path)
        text = getattr(result, "text_content", None)
        if text is None:
            text = getattr(result, "markdown", None)
        return text
    except Exception as e:
        logger.warning("markitdown failed to convert %s: %s", path, e)
        return None


# The chat path uses this bounded parser on uploaded bytes, including encrypted
# uploads already decrypted in memory. Never hand those bytes to a converter
# that writes temporary files or follows relationships outside the archive.
CHAT_OFFICE_EXTS = frozenset({".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp"})
_CHAT_XML_BYTES = 8 * 1024 * 1024
_CHAT_ZIP_MEMBERS = 500


def extract_chat_office(data: bytes, extension: str, limit: int) -> tuple[str, bool]:
    """Extract bounded visible text from modern Office documents.

    Raises ValueError for invalid, unsafe or unsupported archives. The output
    budget includes one extra character so callers can report truncation.
    """
    from io import BytesIO
    import re
    import zipfile
    import zlib
    from defusedxml import ElementTree as ET
    from defusedxml.common import DefusedXmlException

    if extension not in CHAT_OFFICE_EXTS:
        raise ValueError("Unsupported Office format")
    limit = max(0, limit)
    if extension == ".xlsx":
        from myai.engine.xlsx_reader import xlsx_preview

        return xlsx_preview(data, limit)
    remaining = limit + 1
    output = []

    def add(value):
        nonlocal remaining
        if value and remaining:
            part = value[:remaining]
            output.append(part)
            remaining -= len(part)

    def parse(archive, entry):
        raw = archive.read(entry)
        return ET.fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(entries) > _CHAT_ZIP_MEMBERS or len(names) != len(set(names)):
                raise ValueError("Invalid Office archive")
            by_name = {entry.filename: entry for entry in entries}
            if extension in {".odt", ".ods", ".odp"}:
                selected = ["content.xml"]
            elif extension == ".docx":
                selected = ["word/document.xml"]
            else:
                selected = sorted(
                    (n for n in names if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", n)),
                    key=lambda n: int(re.search(r"slide([0-9]+)\.xml$", n).group(1)),
                )
            if not selected or any(n not in by_name for n in selected):
                raise ValueError("Missing Office content")
            if sum(by_name[n].file_size for n in selected) > _CHAT_XML_BYTES:
                raise ValueError("Office content too large")
            for name in selected:
                root = parse(archive, by_name[name])
                if extension == ".ods":
                    table = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
                    office = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
                    for row in root.iter(table + "table-row"):
                        for cell in row:
                            if cell.tag != table + "table-cell":
                                continue
                            value = (
                                "".join(cell.itertext()).strip()
                                or cell.get(office + "value", "")
                                or cell.get(office + "date-value", "")
                                or cell.get(office + "boolean-value", "")
                            )
                            add(value)
                            add("\t")
                            if not remaining:
                                break
                        add("\n")
                        if not remaining:
                            break
                elif extension in {".odt", ".odp"}:
                    ns = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
                    for para in root.iter():
                        if para.tag in {ns + "p", ns + "h"}:
                            add("".join(para.itertext()) + "\n")
                            if not remaining:
                                break
                elif extension == ".docx":
                    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                    for para in root.iter(ns + "p"):
                        add(
                            "".join(
                                (node.text or "")
                                if node.tag == ns + "t"
                                else ("\t" if node.tag == ns + "tab" else "\n")
                                for node in para.iter()
                                if node.tag in {ns + "t", ns + "tab", ns + "br"}
                            )
                            + "\n"
                        )
                        if not remaining:
                            break
                elif extension == ".pptx":
                    ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
                    for para in root.iter(ns + "p"):
                        add("".join(node.text or "" for node in para.iter(ns + "t")) + "\n")
                        if not remaining:
                            break

                if not remaining:
                    break
    except (
        zipfile.BadZipFile,
        OSError,
        KeyError,
        RuntimeError,
        NotImplementedError,
        EOFError,
        zlib.error,
        ET.ParseError,
        DefusedXmlException,
    ) as exc:
        raise ValueError("Office document could not be read") from exc
    text = "".join(output)
    return text[:limit], len(text) > limit
