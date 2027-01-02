"""The list of every provider (models.dev): which can be added and how, prices for the model
chooser, and the copy kept on disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quark import provider_catalog as pc

FIXTURE = Path(__file__).parent / "fixtures" / "models-dev.json"


@pytest.fixture(autouse=True)
def saved_list(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cache = tmp_path / ".quark" / "cache" / "models-dev.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(FIXTURE.read_text())
    monkeypatch.setattr(pc, "_data", None)
    monkeypatch.setattr(pc, "_read_at", 0.0)


def test_only_providers_quark_can_talk_to_are_offered():
    ids = [p["id"] for p in pc.providers()]
    assert ids[:2] == ["ollama-cloud", "lmstudio"]  # the ones asked for, first
    assert "nebius" in ids and "zai" in ids and "deepseek" in ids
    # Not OpenAI's API (MiniMax speaks Anthropic's here), or terms that allow only named tools.
    assert "minimax" not in ids and "zai-coding-plan" not in ids and "github-copilot" not in ids


def test_how_each_is_added():
    by_id = {p["id"]: p for p in pc.providers()}
    assert by_id["deepseek"]["how"] == "built-in" and by_id["deepseek"]["provider"] == "deepseek"
    nebius = by_id["nebius"]
    assert nebius["how"] == "compatible" and nebius["provider"] == "custom"
    assert nebius["base_url"].startswith("https://") and nebius["key_env"] == "NEBIUS_API_KEY"
    lm = by_id["lmstudio"]
    assert lm["name"] == "LM Studio" and lm["local"] and not lm["needs_key"]


def test_search():
    assert [p["id"] for p in pc.providers("nebi")] == ["nebius"]


def test_prices_for_the_chooser():
    data = json.loads(FIXTURE.read_text())
    model = next(iter(data["deepseek"]["models"]))
    facts = pc.model_facts(pc.catalog_id_of("deepseek"), model)
    assert facts["price_in"] >= 0 and facts["context_window"] > 0
    assert pc.model_facts(None, model) == {}
    assert pc.catalog_id_of("custom", "nebius") == "nebius"


def test_logo_names_are_checked():
    assert pc.logo("../x") is None
