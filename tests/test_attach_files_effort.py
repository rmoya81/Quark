"""Attaching PDFs/text files from the app, and the reasoning-effort setting."""

import base64
import json

import httpx
import pytest

from quark.attachments import expand_with_images
from quark.documents import DocumentError, attach_files, file_block, split_attached_files
from quark.message import Message
from quark.providers.anthropic import AnthropicProvider
from quark.providers.openai import OpenAIProvider
from quark.tools import default_registry

from test_providers import FakeStreamResponse
from test_server import call, make_server
from quark.providers.base import CompletionResult


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of Helvetica text per page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        content = len(objects)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_pdf_text_is_extracted_with_page_markers():
    block = file_block("informe.pdf", make_pdf(["Hola mundo", "Segunda pagina"]))
    assert block.startswith('<attached_file name="informe.pdf" pages="2">')
    assert "[Page 1]\nHola mundo" in block and "[Page 2]\nSegunda pagina" in block


def test_a_pdf_without_text_says_it_needs_ocr(monkeypatch, tmp_path):
    monkeypatch.setattr("quark.documents.attachments_dir", lambda: tmp_path)
    block = file_block("scan.pdf", make_pdf(["", ""]))
    assert "probably scanned" in block and "OCR" in block


def test_text_files_and_refusals():
    assert "print(1)" in file_block("a.py", b"print(1)\n")
    with pytest.raises(DocumentError, match="binary"):
        file_block("data.txt", b"\x00\x01\x02")
    with pytest.raises(DocumentError, match="can attach"):
        file_block("movie.mp4", b"....")
    with pytest.raises(DocumentError, match="Couldn't read"):
        file_block("broken.pdf", b"not a pdf at all")


def test_attached_blocks_split_back_into_names():
    text = attach_files("resume esto", [{"name": "a.md", "data": b64(b"# A")}, {"name": "b.pdf", "data": b64(make_pdf(["x y z"]))}])
    shown, names = split_attached_files(text)
    assert shown == "resume esto" and names == ["a.md", "b.pdf"]


def test_mentions_inside_attached_files_are_not_expanded(tmp_path):
    (tmp_path / "dataclass").write_text("secret")
    tools = default_registry(workspace=tmp_path)
    text = attach_files("mira", [{"name": "m.py", "data": b64(b"@dataclass\nclass A: ...\n")}])
    expanded, images = expand_with_images(text, tools)
    assert expanded == text and images == []


def test_server_send_with_files_shows_chips(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [CompletionResult(content="ok")])
    reply = call(server, out, "send", text="resume", files=[{"name": "n.txt", "data": b64(b"nota importante")}])
    assert reply["result"]["queued"] is False
    out.wait_for("turn_end")
    start = out.events("turn_start")[0]
    assert start["text"] == "resume" and start["files"] == ["n.txt"]
    assert "nota importante" in agent.session.messages[0].content
    history = call(server, out, "history", request_id=2)["result"]["messages"]
    assert history[0]["content"] == "resume" and history[0]["files"] == ["n.txt"]
    bad = call(server, out, "send", request_id=3, text="x", files=[{"name": "v.mp4", "data": b64(b"..")}])
    assert "can attach" in bad["error"]["message"]


def capture(monkeypatch, statuses=None):
    sent = []
    statuses = list(statuses or [])

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        sent.append(json)
        status = statuses.pop(0) if statuses else 200
        if status != 200:
            request = httpx.Request(method, url)
            raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(status, request=request))
        return FakeStreamResponse(['data: {"choices":[{"index":0,"delta":{"content":"hi"}}]}', "data: [DONE]"])

    monkeypatch.setattr(httpx.Client, "stream", lambda self, *a, **k: fake_stream(*a, **k))
    return sent


def test_openai_sends_reasoning_effort_only_when_set(monkeypatch):
    sent = capture(monkeypatch)
    provider = OpenAIProvider(api_key="k", model="m")
    provider.complete([Message(role="user", content="q")], [], "sys")
    provider.set_effort("high")
    provider.complete([Message(role="user", content="q")], [], "sys")
    assert "reasoning_effort" not in sent[0] and sent[1]["reasoning_effort"] == "high"
    with pytest.raises(ValueError):
        provider.set_effort("extreme")


def test_a_server_that_rejects_effort_gets_the_request_again_without_it(monkeypatch):
    sent = capture(monkeypatch, statuses=[400])
    provider = OpenAIProvider(api_key="k", model="m")
    provider.set_effort("low")
    result = provider.complete([Message(role="user", content="q")], [], "sys")
    assert result.content == "hi"
    assert sent[0]["reasoning_effort"] == "low" and "reasoning_effort" not in sent[1]
    assert provider.effort_rejected
    provider.set_effort("high")
    assert not provider.effort_rejected


def test_anthropic_effort_goes_in_output_config():
    provider = AnthropicProvider(api_key="k", model="claude-opus-5-5")
    provider.set_effort("medium")
    captured = {}
    provider.with_retries = lambda attempt: attempt()
    provider._stream = lambda body, headers, on_delta: captured.setdefault("body", body)
    provider.complete([Message(role="user", content="q")], [], "sys")
    assert captured["body"]["output_config"] == {"effort": "medium"}


def test_server_set_effort_reports_it_in_status(tmp_path, monkeypatch):
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    reply = call(server, out, "set_effort", effort="high")["result"]
    assert reply["status"]["effort"] == "high" and agent.provider.effort == "high"
    reply = call(server, out, "set_effort", request_id=2, effort=None)["result"]
    assert reply["status"]["effort"] is None
    bad = call(server, out, "set_effort", request_id=3, effort="ultra")
    assert "Unknown effort" in bad["error"]["message"]


def test_at_mentioned_pdfs_are_read_as_text(tmp_path):
    (tmp_path / "doc.pdf").write_bytes(make_pdf(["Contenido del PDF"]))
    tools = default_registry(workspace=tmp_path)
    expanded, _ = expand_with_images("lee @doc.pdf", tools)
    assert "Contenido del PDF" in expanded and '<attached_file name="doc.pdf"' in expanded
