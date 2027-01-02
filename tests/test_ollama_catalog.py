"""Ollama's catalog: reading ollama.com's lists (saved copies of the real pages) and following a
download from a local Ollama (a fake one that answers like Ollama's /api/pull)."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from quark import ollama_catalog as oc

FIXTURES = Path(__file__).parent / "fixtures" / "ollama"


@pytest.fixture(autouse=True)
def pages(monkeypatch):
    files = {
        "/api/tags": "api-tags.json",
        "/search?c=cloud": "cloud.html",
        "/search?c=tools&q=qwen3.5": "search.html",
        "/library/gpt-oss/tags": "gpt-oss-tags.html",
    }

    def fake_get(path, params=None):
        key = path + ("?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items())) if params else "")
        if key not in files:
            raise oc.CatalogError(f"not saved: {key}")
        return (FIXTURES / files[key]).read_text()

    monkeypatch.setattr(oc, "_get", fake_get)


def test_cloud_names_follow_ollamas_rule():
    assert oc.cloud_name("glm-5.3") == "glm-5.3:cloud"
    assert oc.cloud_name("gpt-oss:120b") == "gpt-oss:120b-cloud"


def test_cloud_models_list_the_official_list_with_descriptions():
    models = oc.cloud_models()
    ids = [m["id"] for m in models]
    assert "gpt-oss:120b-cloud" in ids and "glm-5.3:cloud" in ids
    # Classifiers can't hold a conversation: left out.
    assert not any(m["family"].startswith("clef") for m in models)
    described = [m for m in models if m["description"]]
    assert described and all(m["context"] for m in described)
    assert all(m["tools"] for m in models[: len([m for m in models if m["tools"]])])


def test_library_keeps_downloadable_models_only():
    found = oc.library("qwen3.5")
    names = [m["family"] for m in found["models"]]
    assert "qwen3.5" in names
    q = next(m for m in found["models"] if m["family"] == "qwen3.5")
    assert "9b" in q["sizes"] and "tools" in q["caps"] and q["downloads"] > 1_000_000
    assert all(m["sizes"] or not m["cloud"] for m in found["models"])


def test_tags_have_sizes_and_cloud_variants():
    tags = {t["tag"]: t for t in oc.tags("gpt-oss")}
    assert tags["20b"]["size"].endswith("GB") and tags["20b"]["bytes"] > 10**9
    assert tags["120b-cloud"]["cloud"] and not tags["20b"]["cloud"]
    assert tags["latest"]["digest"] == tags["20b"]["digest"]


def test_tags_refuse_what_isnt_a_model_name():
    with pytest.raises(oc.CatalogError):
        oc.tags("../etc")


class FakeOllama(BaseHTTPRequestHandler):
    slow = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/me":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(json.dumps({"error": "unauthorized", "signin_url": "https://ollama.com/connect?name=pc&key=abc"}).encode())
            return
        if body["model"] == "missing:1b":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"pull model manifest: file does not exist"}')
            return
        self.send_response(200)
        self.end_headers()
        for done in range(0, 101, 20):
            self.wfile.write(json.dumps({"status": "pulling abc", "total": 100, "completed": done}).encode() + b"\n")
            self.wfile.flush()
            time.sleep(0.3 if FakeOllama.slow else 0.01)
        self.wfile.write(b'{"status":"success"}\n')

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"cloud":{"disabled":false}}')


@pytest.fixture
def ollama():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


def wait(pulls, url, model):
    for _ in range(200):
        job = next(j for j in pulls.list(url) if j["model"] == model)
        if job["state"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("the download never ended")


def test_a_download_is_followed_to_the_end(ollama):
    pulls = oc.Pulls()
    pulls.start(ollama, "qwen3.5:0.8b")
    job = wait(pulls, ollama, "qwen3.5:0.8b")
    assert job["state"] == "done" and job["completed"] == job["total"] == 100


def test_a_download_can_be_cancelled(ollama):
    FakeOllama.slow = True
    try:
        pulls = oc.Pulls()
        pulls.start(ollama, "qwen3.5:27b")
        time.sleep(0.4)
        assert pulls.cancel(ollama, "qwen3.5:27b")
        assert wait(pulls, ollama, "qwen3.5:27b")["state"] == "cancelled"
    finally:
        FakeOllama.slow = False


def test_a_failed_download_says_why(ollama):
    pulls = oc.Pulls()
    pulls.start(ollama, "missing:1b")
    job = wait(pulls, ollama, "missing:1b")
    assert job["state"] == "failed" and "doesn't have that model" in job["error"]


def test_a_cloud_model_needs_a_signed_in_ollama(ollama):
    with pytest.raises(oc.SignInNeeded) as caught:
        oc.ensure_cloud(ollama, "glm-5.4:cloud")
    assert caught.value.url == "https://ollama.com/connect?name=pc&key=abc"
