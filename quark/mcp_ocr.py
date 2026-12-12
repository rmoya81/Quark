"""`quark ocr-server`: a small MCP server (stdio) that reads text from scanned PDFs and images.

Optional on purpose: it's only used once added (`quark mcp add ocr`) and MCP is on
(`--mcp-mode ask` or `auto`). It runs the OCR engines installed on the computer:

- Tesseract (`tesseract`), plus Poppler's `pdftoppm` to turn PDF pages into images;
  on Debian/Ubuntu/WSL: `sudo apt install tesseract-ocr tesseract-ocr-spa poppler-utils`,
  on macOS: `brew install tesseract tesseract-lang poppler`.

One tool, `ocr_file(path, language?, first_page?, last_page?)`, returns the text with page
markers. Any MCP client can use it, not only Quark. Standard library only.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__

PROTOCOL_VERSION = "2025-06-18"
MAX_PAGES = 50
PAGE_TIMEOUT = 120  # seconds per page
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".pnm"}

INSTALL_HINT = (
    "Install the OCR engine: `sudo apt install tesseract-ocr tesseract-ocr-spa poppler-utils` "
    "(Debian/Ubuntu/WSL) or `brew install tesseract tesseract-lang poppler` (macOS)."
)

TOOL = {
    "name": "ocr_file",
    "description": (
        "Read the text of a scanned PDF or an image (PNG, JPEG, TIFF...) with OCR. Use it when a "
        "PDF has no text layer. Slow: about a few seconds per page, so ask for a page range on "
        f"long documents (at most {MAX_PAGES} pages per call)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute path of the PDF or image."},
            "language": {
                "type": "string",
                "description": "Tesseract language codes joined by '+', e.g. 'spa', 'eng', 'spa+eng'. "
                "Default: Spanish and English when installed.",
            },
            "first_page": {"type": "integer", "minimum": 1, "description": "PDF only. Default 1."},
            "last_page": {"type": "integer", "minimum": 1, "description": "PDF only. Default: up to 50 pages."},
        },
        "required": ["path"],
    },
}


class OcrError(Exception):
    pass


def installed_languages() -> list[str]:
    try:
        out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in out.stdout.splitlines()[1:] if line.strip() and line.strip() != "osd"]


def default_language() -> str:
    langs = installed_languages()
    chosen = [lang for lang in ("spa", "eng") if lang in langs]
    return "+".join(chosen) or (langs[0] if langs else "eng")


def tesseract(image: Path, language: str) -> str:
    try:
        out = subprocess.run(
            ["tesseract", str(image), "stdout", "-l", language],
            capture_output=True,
            text=True,
            timeout=PAGE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError(f"OCR of {image.name} took over {PAGE_TIMEOUT}s.") from exc
    if out.returncode != 0:
        raise OcrError(f"tesseract failed: {out.stderr.strip()[:500]}")
    return out.stdout.strip()


def pdf_page_count(path: Path) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)
    except Exception:
        return None


def ocr_file(path: str, language: str | None = None, first_page: int | None = None, last_page: int | None = None) -> str:
    if not shutil.which("tesseract"):
        raise OcrError("Tesseract isn't installed. " + INSTALL_HINT)
    file = Path(path).expanduser()
    if not file.is_file():
        raise OcrError(f"No such file: {path}")
    language = (language or "").strip() or default_language()
    suffix = file.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return tesseract(file, language)
    if suffix != ".pdf":
        raise OcrError("ocr_file reads PDFs and images (PNG, JPEG, TIFF, BMP, GIF, WebP).")
    if not shutil.which("pdftoppm"):
        raise OcrError("Poppler's pdftoppm isn't installed (it turns PDF pages into images). " + INSTALL_HINT)
    first = max(1, int(first_page or 1))
    total = pdf_page_count(file)
    last = int(last_page) if last_page else (total or first + MAX_PAGES - 1)
    if total:
        last = min(last, total)
    last = min(last, first + MAX_PAGES - 1)
    if last < first:
        raise OcrError(f"No pages in that range (the PDF has {total} pages).")
    pages = []
    with tempfile.TemporaryDirectory(prefix="quark-ocr-") as tmp:
        out = subprocess.run(
            ["pdftoppm", "-r", "300", "-gray", "-png", "-f", str(first), "-l", str(last), str(file), f"{tmp}/page"],
            capture_output=True,
            text=True,
            timeout=PAGE_TIMEOUT * (last - first + 1),
        )
        if out.returncode != 0:
            raise OcrError(f"pdftoppm failed: {out.stderr.strip()[:500]}")
        images = sorted(Path(tmp).glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
        for image in images:
            number = int(image.stem.rsplit("-", 1)[1])
            pages.append(f"[Page {number}]\n{tesseract(image, language)}")
    more = f"\n\n[Pages {last + 1}-{total} not read: call again with first_page={last + 1}]" if total and last < total else ""
    return "\n\n".join(pages) + more


# ---------------------------------------------------------------------------- MCP over stdio


def _reply(message_id, result=None, error=None) -> None:
    message = {"jsonrpc": "2.0", "id": message_id}
    message["error" if error else "result"] = error or result
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def handle(message: dict) -> None:
    method, message_id = message.get("method"), message.get("id")
    if message_id is None:
        return  # notifications (initialized, cancelled) need no answer
    if method == "initialize":
        _reply(
            message_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "quark-ocr", "version": __version__},
                "instructions": (
                    "ocr_file reads scanned PDFs and images. Use it when an attached PDF is marked "
                    "as having no text layer, with the path given there."
                ),
            },
        )
    elif method == "ping":
        _reply(message_id, {})
    elif method == "tools/list":
        _reply(message_id, {"tools": [TOOL]})
    elif method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != TOOL["name"]:
            return _reply(message_id, error={"code": -32602, "message": f"Unknown tool: {params.get('name')}"})
        args = params.get("arguments") or {}
        try:
            text = ocr_file(args.get("path", ""), args.get("language"), args.get("first_page"), args.get("last_page"))
            result = {"content": [{"type": "text", "text": text or "(no text recognised)"}]}
        except (OcrError, OSError, ValueError, subprocess.SubprocessError) as exc:
            result = {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
        _reply(message_id, result)
    else:
        _reply(message_id, error={"code": -32601, "message": f"Method not found: {method}"})


def serve() -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _reply(None, error={"code": -32700, "message": "Parse error"})
            continue
        handle(message)
    return 0
