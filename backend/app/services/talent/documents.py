"""Text from an uploaded PDF, Word or plain-text file, for project documents and CVs.

The bytes are read in memory and never stored. Text from a file is data: whatever reads it next (an AI prompt) must not
follow instructions inside it. Neither the file nor its text is logged.
"""
import base64
import binascii
import io
import zipfile
from contextlib import contextmanager
from fastapi import HTTPException

MAX_BYTES = 10 * 1024 * 1024
MAX_UNPACKED = 60 * 1024 * 1024  # a small .docx can unpack to gigabytes
MAX_PAGES = 80
MAX_CHARS = 60_000
PDF, DOCX = 'application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
UNSUPPORTED = 'Send a PDF, a Word file (.docx) or plain text.'


def decode(data: str) -> bytes:
    """The bytes of a base64 field from the API."""
    if len(data or '') > MAX_BYTES * 4 // 3 + 8:
        raise HTTPException(413, 'That file is larger than 10 MB.')
    try:
        return base64.b64decode(data or '', validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, 'That file did not arrive intact. Please send it again.')


def kind_of(filename: str, content_type: str) -> str | None:
    name, mime = (filename or '').lower(), (content_type or '').lower().split(';')[0].strip()
    if mime == PDF or name.endswith('.pdf'):
        return 'pdf'
    if mime == DOCX or name.endswith('.docx'):
        return 'docx'
    if mime in ('text/plain', 'text/markdown') or name.endswith(('.txt', '.md')):
        return 'text'
    return None


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(''):
        raise HTTPException(422, 'That PDF has a password. Please send a version without one.')
    parts, size = [], 0
    for page in reader.pages[:MAX_PAGES]:
        parts.append(page.extract_text() or '')
        size += len(parts[-1])
        if size > MAX_CHARS:
            break
    return '\n'.join(parts)


def _docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table, _Cell
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
            raise HTTPException(413, 'That Word file is too large to read.')
    lines = []
    for block in Document(io.BytesIO(data)).iter_inner_content():  # paragraphs and tables, in order
        if isinstance(block, Table):
            # The cells that are really there: row.cells repeats a merged cell once per column, and the file says how many.
            lines += [' | '.join(_Cell(tc, block).text.strip() for tc in row._tr.tc_lst) for row in block.rows]
        else:
            lines.append(block.text)
    return '\n'.join(lines)


def extract_text(filename: str, content_type: str, data: bytes) -> str:
    """The file's text, cut to MAX_CHARS. Raises HTTPException with a sentence the person can act on."""
    if len(data) > MAX_BYTES:
        raise HTTPException(413, 'That file is larger than 10 MB.')
    kind = kind_of(filename, content_type)
    if not kind:
        raise HTTPException(415, UNSUPPORTED)
    try:
        text = _pdf(data) if kind == 'pdf' else _docx(data) if kind == 'docx' else data.decode('utf-8', errors='replace')
    except HTTPException:
        raise
    except Exception:  # the parsers raise many types on a damaged file
        raise HTTPException(422, 'I could not read that file. It may be damaged.')
    text = text.replace('\x00', '').strip()
    if len(text) < 40:
        raise HTTPException(422, 'I found almost no text in that file. If it is a scan, please paste the text instead.')
    return text[:MAX_CHARS]


@contextmanager
def private():
    """AI calls made inside carry CVs or client documents, so they are not traced in LangSmith."""
    from langsmith import tracing_context
    with tracing_context(enabled=False):
        yield
