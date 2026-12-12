"""The optional OCR MCP server (quark ocr-server) and the scanned-PDF hint."""

import json
import shutil
import subprocess
import sys

import pytest

from quark import documents, mcp_catalog, mcp_ocr

from test_attach_files_effort import make_pdf

needs_ocr = pytest.mark.skipif(
    not (shutil.which("tesseract") and shutil.which("pdftoppm")), reason="Tesseract/Poppler not installed"
)


def scanned_pdf(tmp_path, lines):
    """A PDF whose pages are only images of text, like a scan."""
    PIL = pytest.importorskip("PIL")
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 48)
    except OSError:
        pytest.skip("no TrueType font for the test image")
    pages = []
    for line in lines:
        page = Image.new("RGB", (1240, 400), "white")
        ImageDraw.Draw(page).text((60, 150), line, fill="black", font=font)
        pages.append(page)
    path = tmp_path / "scan.pdf"
    pages[0].save(path, save_all=True, append_images=pages[1:], resolution=150)
    return path


def rpc(lines):
    proc = subprocess.run(
        [sys.executable, "-m", "quark", "ocr-server"],
        input="".join(json.dumps(m) + "\n" for m in lines),
        capture_output=True,
        text=True,
        timeout=180,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def test_server_speaks_mcp():
    out = rpc(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ocr_file", "arguments": {"path": "/nope.pdf"}}},
        ]
    )
    assert [m["id"] for m in out] == [1, 2, 3]
    assert out[0]["result"]["serverInfo"]["name"] == "quark-ocr"
    assert out[1]["result"]["tools"][0]["name"] == "ocr_file"
    assert out[2]["result"]["isError"] is True


@needs_ocr
def test_ocr_reads_a_scanned_pdf(tmp_path):
    path = scanned_pdf(tmp_path, ["Factura numero 2026", "Total a pagar 450 euros"])
    assert "probably scanned" in documents.file_block("scan.pdf", path.read_bytes(), source_path=path)
    text = mcp_ocr.ocr_file(str(path))
    assert "[Page 1]" in text and "[Page 2]" in text
    assert "Factura" in text and "450" in text
    only_second = mcp_ocr.ocr_file(str(path), first_page=2)
    assert "Factura" not in only_second and "450" in only_second


def test_missing_engine_says_how_to_install(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_ocr.shutil, "which", lambda name: None)
    with pytest.raises(mcp_ocr.OcrError, match="apt install tesseract-ocr"):
        mcp_ocr.ocr_file(str(tmp_path / "x.pdf"))


def test_uploaded_scans_are_kept_for_the_ocr_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(documents, "attachments_dir", lambda: tmp_path / "att")
    block = documents.file_block("escaneo.pdf", make_pdf(["", ""]))
    kept = list((tmp_path / "att").rglob("escaneo.pdf"))
    assert len(kept) == 1 and str(kept[0]) in block and "quark mcp add ocr" in block


def test_ocr_is_in_the_catalog():
    entry = mcp_catalog.build_entry(mcp_catalog.find("ocr"), None)
    assert entry == {"command": "quark", "args": ["ocr-server"]}


@needs_ocr
def test_quark_loads_the_catalog_entry_and_calls_it(tmp_path):
    from quark.tools.evidence import FileEvidence
    from quark.tools.mcp import load_mcp

    path = scanned_pdf(tmp_path, ["Hola desde el escaner"])
    config = tmp_path / "mcp.json"
    entry = {"command": sys.executable, "args": ["-m", "quark", "ocr-server"]}  # `quark` may not be on PATH here
    config.write_text(json.dumps({"mcpServers": {"ocr": entry}}))
    manager = load_mcp(config, "auto", FileEvidence())
    try:
        tool = {t.name: t for t in manager.tools}["mcp__ocr__ocr_file"]
        assert "escaner" in tool.run(path=str(path))
        assert "ocr_file" in manager.instructions()
    finally:
        manager.close()
