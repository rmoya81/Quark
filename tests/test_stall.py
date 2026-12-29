"""A cloud model that goes quiet: dropped after STALL_TIMEOUT and sent once more (2026-12-29)."""

import httpx
import pytest

from quark.providers import base
from quark.providers.base import CompletionResult, Provider, ProviderError


class Fake(Provider):
    name = "openai"

    def __init__(self, model="glm-5.3-flash:cloud", base_url="http://localhost:11434/v1"):
        super().__init__(api_key="x", model=model)
        self.base_url = base_url

    def complete(self, messages, tools, system, on_delta=None):
        return CompletionResult(content="")


@pytest.mark.parametrize(
    "model, url, cloud",
    [
        ("glm-5.3-flash:cloud", "http://localhost:11434/v1", True),
        ("qwen2.5:3b", "http://localhost:11434/v1", False),
        ("qwen2.5:3b", "http://192.168.1.58:11434/v1", False),
        ("qwen2.5:3b", "http://ragnotti.tailede618.ts.net:11434/v1", False),
        ("gpt-5", "https://api.openai.com/v1", True),
        ("claude", "", True),
    ],
)
def test_what_counts_as_the_cloud(model, url, cloud):
    assert Fake(model, url).in_the_cloud() is cloud


def test_a_cloud_request_waits_five_minutes_for_bytes_a_local_one_an_hour():
    cloud, local = Fake(), Fake("qwen2.5:3b")
    assert cloud.http().timeout.read == base.STALL_TIMEOUT
    assert local.http().timeout.read == 3600
    cloud.stall_timeout = None  # the user set their own request timeout
    assert cloud.http().timeout.read == 3600


def test_a_hung_request_is_sent_once_more_then_given_up(monkeypatch):
    monkeypatch.setattr(base.random, "uniform", lambda a, b: 0)
    provider = Fake()
    tries = []

    def hangs():
        tries.append(1)
        raise httpx.ReadTimeout("quiet")

    with pytest.raises(ProviderError, match="sent nothing for 5 minutes"):
        provider.with_retries(hangs)
    assert len(tries) == 2

    answers = iter([httpx.ReadTimeout("quiet"), "ok"])

    def then_answers():
        item = next(answers)
        if isinstance(item, Exception):
            raise item
        return item

    assert provider.with_retries(then_answers) == "ok"


def test_a_request_that_went_quiet_after_streaming_isnt_repeated():
    provider = Fake()
    tries = []

    def streams_then_hangs():
        tries.append(1)
        provider._emitted = True
        raise httpx.ReadTimeout("quiet")

    with pytest.raises(ProviderError, match="sent nothing"):
        provider.with_retries(streams_then_hangs)
    assert len(tries) == 1
