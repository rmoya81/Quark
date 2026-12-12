"""Files attached from the desktop app or `quark web` that aren't images: PDFs and text.

Their text goes into the user's message inside `<attached_file name="...">` tags, so any model
can read them (no provider-specific document blocks). PDFs are read with pypdf; scanned PDFs,
which have no text layer, are reported as such instead of being sent empty: Quark doesn't do
OCR. Clients show the tags as file chips (see `split_attached_files`).
"""

from __future__ import annotations

import base64
import html
import io
import re
import hashlib
from pathlib import Path, PurePath

MAX_FILES = 8
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILE_CHARS = 200_000  # per file, about 50k tokens
MIN_CHARS_PER_PAGE = 20  # below this on average, a PDF is probably scanned images

TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".log", ".sql", ".sh", ".bash", ".ps1",
    ".bat", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".svelte", ".vue", ".java", ".kt",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".scala", ".r", ".lua",
    ".pl", ".tex", ".diff", ".patch", ".env.example", ".gitignore", ".dockerfile",
}

_BLOCK = re.compile(r"\n*<attached_file name=\"([^\"]*)\"[^>]*>\n.*?\n</attached_file>", re.S)


class DocumentError(ValueError):
    """A file that can't be attached; the message is shown to the user."""


def is_supported(name: str, media_type: str = "") -> bool:
    suffix = PurePath(name.lower()).suffix
    return (
        suffix == ".pdf"
        or media_type == "application/pdf"
        or suffix in TEXT_SUFFIXES
        or media_type.startswith("text/")
        or media_type in ("application/json", "application/xml")
    )


def pdf_text(data: bytes) -> tuple[str, int]:
    """The text of every page, with page markers, and the page count."""
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:  # pragma: no cover - pypdf is a dependency
        raise DocumentError("Reading PDFs needs the 'pypdf' package (pip install pypdf).") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:
                raise DocumentError("it's password-protected") from exc
        pages = []
        for number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            pages.append(f"[Page {number}]\n{text}" if text else f"[Page {number}]")
        return "\n\n".join(pages), len(reader.pages)
    except DocumentError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise DocumentError(f"it isn't a readable PDF ({exc})") from exc


def attachments_dir() -> Path:
    from .config import CONFIG_DIR

    return CONFIG_DIR / "attachments"


def _keep_copy(name: str, data: bytes) -> Path | None:
    """Saves an uploaded file so a tool (OCR) can open it later; same content, same place."""
    folder = attachments_dir() / hashlib.sha256(data).hexdigest()[:16]
    path = folder / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if not path.is_file():
            path.write_bytes(data)
        return path
    except OSError:
        return None


def scanned_note(path: Path | None) -> str:
    where = f" The file is at {path}." if path else ""
    return (
        "This PDF has (almost) no text layer: it's probably scanned, so its pages can't be read "
        f"as text.{where} If the ocr_file tool is available (Quark's optional `ocr` MCP server), "
        "use it on that path to read the pages. If not, tell the user they can turn on OCR with "
        "`quark mcp add ocr` and running Quark with `--mcp-mode ask` (it needs Tesseract "
        "installed), or attach the pages as images if this model accepts images."
    )


def file_block(name: str, data: bytes, media_type: str = "", source_path: Path | None = None) -> str:
    """The `<attached_file>` block for one file. Raises DocumentError if it can't be read.
    `source_path` is where the file already is on disk (an @mention), if anywhere."""
    name = PurePath(name or "file").name.replace('"', "'")
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError(f"{name} is over {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    attributes = ""
    if PurePath(name.lower()).suffix == ".pdf" or media_type == "application/pdf":
        try:
            text, pages = pdf_text(data)
        except DocumentError as exc:
            raise DocumentError(f"Couldn't read {name}: {exc}.") from None
        attributes = f' pages="{pages}"'
        letters = len(re.sub(r"\[Page \d+\]|\s", "", text))
        if pages and letters < MIN_CHARS_PER_PAGE * pages:
            note = scanned_note(source_path or _keep_copy(name, data))
            text = f"{note}\n\n{text}" if letters else note
    elif is_supported(name, media_type):
        if b"\x00" in data[:8192]:
            raise DocumentError(f"{name} looks like a binary file, not text.")
        text = data.decode("utf-8", errors="replace")
    else:
        raise DocumentError(f"{name}: Quark can attach PDFs, text and code files, and images.")
    if len(text) > MAX_FILE_CHARS:
        text = text[:MAX_FILE_CHARS] + f"\n\n[... cut here: the file has {len(text):,} characters, only the first {MAX_FILE_CHARS:,} are included]"
        attributes += ' truncated="true"'
    return f'<attached_file name="{html.escape(name, quote=True)}"{attributes}>\n{text}\n</attached_file>'


def attach_files(text: str, files: list[dict]) -> str:
    """Appends the blocks of `files` ([{"name", "media_type"?, "data": base64}]) to `text`."""
    if len(files) > MAX_FILES:
        raise DocumentError(f"At most {MAX_FILES} files per message.")
    blocks = []
    for item in files:
        try:
            data = base64.b64decode(item.get("data") or "", validate=True)
        except ValueError as exc:
            raise DocumentError(f"{item.get('name') or 'A file'} wasn't valid base64.") from exc
        blocks.append(file_block(item.get("name") or "file", data, item.get("media_type") or ""))
    return "\n\n".join([text.strip(), *blocks]).strip()


def split_attached_files(content: str) -> tuple[str, list[str]]:
    """A user message without its `<attached_file>` blocks, and the names of those files."""
    names = [html.unescape(m.group(1)) for m in _BLOCK.finditer(content)]
    if not names:
        return content, []
    return _BLOCK.sub("", content).strip(), names
