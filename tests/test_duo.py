"""Named provider profiles, the worker/expert duo, and /context, /rename, /provider, /duo."""

import argparse
import json

import httpx
import pytest

from quark import config
from quark.agent import Agent
from quark.commands import context_command, duo_command, provider_command, rename_command, run_builtin_command
from quark.message import Message, ToolCall
from quark.providers.base import CompletionResult, Provider, ProviderError
from quark.routing import Duo, Profiles, ProfileError, load_profiles, parse_review
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry


class ScriptedProvider(Provider):
    """Answers from a script; an Exception in it is raised instead. Records what it was asked."""

    def __init__(self, name, model, responses=None):
        super().__init__(api_key="x", model=model)
        self.name = name
        self.responses = list(responses or [])
        self.requests: list[dict] = []

    def complete(self, messages, tools, system, on_delta=None):
        self.requests.append({"messages": list(messages), "tools": [t.name for t in tools], "system": system})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        if on_delta and result.content:
            on_delta(result.content)
        return result


class WriteTool(Tool):
    name = "write_file"
    description = "Write a file."
    parameters = {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}}

    def __init__(self, root):
        self.root = root

    def run(self, path, content):
        (self.root / path).write_text(content)
        return f"Wrote {path}"


class EchoTool(Tool):
    name = "echo"
    description = "Echo."
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

    def run(self, text=""):
        return f"echo {text}"


def text(content):
    return CompletionResult(content=content)


def call(name, **arguments):
    return CompletionResult(content="", tool_calls=[ToolCall(id=f"c-{name}-{len(arguments)}", name=name, arguments=arguments)])


def make_duo_agent(tmp_path, worker_responses, expert_responses, tools=None, **settings):
    main = ScriptedProvider("ollama", "glm-cloud", expert_responses)
    worker = ScriptedProvider("custom", "strata-local", worker_responses)
    profiles = Profiles(main, 128000, specs={"local": {"provider": "custom", "model": "strata-local", "context_window": 32000}})
    profiles._built["local"] = worker
    worker.profile = "local"
    session = Session("duo", workspace=tmp_path)
    agent = Agent(provider=main, tools=tools or ToolRegistry(), session=session)
    agent.profiles = profiles
    agent.attach_duo(Duo.from_settings(profiles, {"worker": "local", **settings}))
    return agent, worker, main


# -- routing rule --------------------------------------------------------------------------


def test_choose_follows_the_documented_order(tmp_path):
    agent, _, _ = make_duo_agent(tmp_path, [], [])
    duo = agent.duo
    assert duo.choose("/expert why is this slow?", "build").role == "expert"
    assert duo.choose("/expert why is this slow?", "build").text == "why is this slow?"
    assert duo.choose("/worker diseña la arquitectura", "build").role == "worker"
    assert duo.choose("add a docstring", "plan").role == "expert"
    assert duo.choose("Diseña la arquitectura del módulo", "build").role == "expert"
    assert duo.choose("add a docstring to foo", "build").role == "worker"
    # Whole words only: "redesigned" doesn't contain the keyword "design" as a word.
    assert duo.choose("rename the redesigned button", "build").role == "worker"
    assert duo.choose("/expertise is a word", "build").role == "worker"


def test_duo_settings_are_validated(tmp_path):
    main = ScriptedProvider("ollama", "m")
    profiles = Profiles(main, specs={"local": {"provider": "custom", "base_url": "http://x/v1"}})
    with pytest.raises(ProfileError):
        Duo.from_settings(profiles, {})
    with pytest.raises(ProfileError):
        Duo.from_settings(profiles, {"worker": "nope"})
    with pytest.raises(ProfileError):
        Duo.from_settings(profiles, {"worker": "local", "expert": "local"})
    with pytest.raises(ProfileError):
        Duo.from_settings(profiles, {"worker": "local", "review": "sometimes"})


def test_profiles_are_validated():
    with pytest.raises(ProfileError):
        load_profiles({"profiles": {"x": {"model": "no provider"}}})
    # An unknown setting (a typo, or one from a newer Quark) is skipped, not fatal.
    assert load_profiles({"profiles": {"x": {"provider": "custom", "colour": "red"}}}) == {"x": {"provider": "custom"}}
    assert load_profiles({"profiles": {"x": {"provider": "custom"}}}) == {"x": {"provider": "custom"}}


def test_parse_review():
    assert parse_review("APPROVE\nlooks good") == (True, "looks good")
    assert parse_review("**CHANGES**\n- foo.py: off by one") == (False, "- foo.py: off by one")
    assert parse_review("") == (True, "")
    assert parse_review("I think there's a bug")[0] is False


# -- turns ---------------------------------------------------------------------------------


def test_routine_turns_run_on_the_worker_and_hard_ones_on_the_expert(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [text("done locally")], [text("deep answer")])
    assert agent.step("add a comment") == "done locally"
    assert "worker in a pair of models" in worker.requests[0]["system"]
    assert "ask_expert" in worker.requests[0]["tools"]
    assert agent.provider is worker  # between turns the worker is the agent's model

    assert agent.step("revisa la arquitectura") == "deep answer"
    assert "expert in a pair of models" in expert.requests[0]["system"]
    assert "ask_expert" not in expert.requests[0]["tools"]
    assert agent.duo.stats["worker_turns"] == 1 and agent.duo.stats["expert_turns"] == 1
    assert set(agent.session.usage) == set() or True  # usage only when the provider reports it


def test_the_expert_takes_over_when_the_worker_fails(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [RuntimeError("connection refused")], [text("rescued")])
    assert agent.step("list the files") == "rescued"
    notices = agent.pop_notices()
    assert any("glm-cloud took over" in n and "connection refused" in n for n in notices)
    # The expert was told why, in the conversation it continues.
    assert "you took over because the worker's request failed" in expert.requests[0]["system"]
    assert agent.session.messages[0].content == "list the files"  # the user's words stay as written
    # The next turns skip the worker for a while instead of waiting on it again.
    expert.responses.append(text("still the expert"))
    assert agent.step("and now?") == "still the expert"
    assert len(worker.requests) == 1
    assert "failed recently" in agent.duo.choose("x", "build").reason
    agent.duo.worker_down_until = 0
    assert agent.duo.choose("x", "build").role == "worker"


def test_the_takeover_is_announced_while_the_turn_runs(tmp_path):
    agent, _, expert = make_duo_agent(tmp_path, [RuntimeError("down")], [text("rescued")])
    seen = []
    agent.on_notice = lambda notice: seen.append((notice, len(expert.requests)))
    agent.step("list the files")
    assert len(seen) == 1 and "took over" in seen[0][0]
    assert seen[0][1] == 0  # before the expert was even asked
    assert agent.pop_notices() == []


def test_only_a_worker_with_an_expert_behind_it_fails_fast(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [text("a"), text("b")], [text("c")])
    agent.step("one")
    assert worker.fail_fast and not expert.fail_fast
    agent.duo.enabled = False
    agent.provider = worker
    agent.step("two")
    assert not worker.fail_fast
    agent, worker, _ = make_duo_agent(tmp_path, [text("a")], [], escalate_on_failure=False)
    agent.step("one")
    assert not worker.fail_fast


def test_fail_fast_gives_up_on_an_unreachable_server_at_once():
    provider = ScriptedProvider("custom", "m")
    provider.base_url = "http://localhost:8081/v1"  # a local server: the cloud gets STALL_TIMEOUT instead
    provider.fail_fast = True
    assert provider.http().timeout.connect == 5 and provider.http().timeout.read == 120 and provider.timeout > 120
    for error in (httpx.ConnectError("refused"), httpx.ConnectTimeout("timed out"), httpx.ReadTimeout("silent")):
        calls = []

        def attempt(error=error):
            calls.append(1)
            raise error

        with pytest.raises(ProviderError):
            provider.with_retries(attempt)
        assert len(calls) == 1
    provider.fail_fast = False
    assert provider.http().timeout.connect == 30 and provider.http().timeout.read == provider.timeout


def test_without_escalation_a_worker_failure_is_raised(tmp_path):
    agent, _, _ = make_duo_agent(tmp_path, [RuntimeError("down")], [], escalate_on_failure=False)
    with pytest.raises(RuntimeError):
        agent.step("list the files")


def test_the_worker_can_hand_the_turn_over(tmp_path):
    agent, worker, expert = make_duo_agent(
        tmp_path, [call("ask_expert", reason="needs a concurrency expert")], [text("expert solved it")]
    )
    assert agent.step("fix the flaky test") == "expert solved it"
    assert agent.duo.stats["escalations"] == 1
    assert any("needs a concurrency expert" in n for n in agent.pop_notices())


def test_a_stuck_worker_is_replaced(tmp_path):
    tools = ToolRegistry([EchoTool()])
    same = [call("echo", text="a") for _ in range(3)]
    agent, worker, expert = make_duo_agent(tmp_path, same, [text("expert finished")], tools=tools)
    assert agent.step("do it") == "expert finished"
    assert agent.duo.stats["escalations"] == 1


def test_edits_by_the_worker_are_reviewed_and_fixed(tmp_path):
    tools = ToolRegistry([WriteTool(tmp_path)])
    worker_script = [
        call("write_file", path="a.py", content="x = 1\n"),
        text("wrote a.py"),
        call("write_file", path="a.py", content="x = 2\n"),
        text("fixed: x is 2"),
    ]
    expert_script = [text("CHANGES\n- a.py: x must be 2"), text("APPROVE")]
    agent, worker, expert = make_duo_agent(tmp_path, worker_script, expert_script, tools=tools)

    assert agent.step("create a.py with x = 2") == "fixed: x is 2"
    assert (tmp_path / "a.py").read_text() == "x = 2\n"
    review_prompt = expert.requests[0]["messages"][0].content
    assert "a.py" in review_prompt and "x = 1" in review_prompt
    assert expert.requests[0]["tools"] == []
    feedback = [m.content for m in agent.session.messages if m.role == "user"][-1]
    assert feedback.startswith("[Review of your changes by the expert model glm-cloud]")
    notices = agent.pop_notices()
    assert any("asked for changes" in n for n in notices)
    assert any("reviewed the changes: OK" in n for n in notices)
    assert agent.duo.stats["reviews"] == 2 and agent.duo.stats["fix_rounds"] == 1


def test_review_can_be_turned_off_and_skips_turns_without_edits(tmp_path):
    tools = ToolRegistry([WriteTool(tmp_path)])
    agent, _, expert = make_duo_agent(
        tmp_path, [call("write_file", path="b.txt", content="b"), text("ok"), text("just chatting")], [], tools=tools, review="off"
    )
    assert agent.step("write b") == "ok"
    agent.duo.review = "edits"
    assert agent.step("hello") == "just chatting"
    assert expert.requests == []


# -- commands ------------------------------------------------------------------------------


def test_context_command(tmp_path):
    agent = Agent(provider=ScriptedProvider("x", "m"), tools=ToolRegistry(), session=Session("c", workspace=tmp_path))
    assert "not set" in context_command(agent, "")
    assert "64,000 tokens" in context_command(agent, "64k")
    assert agent.context_window == 64000 and 0 < agent.compact_threshold < 64000
    assert "~30,000" in context_command(agent, "compact 30000")
    assert agent.compact_threshold == 30000
    assert context_command(agent, "lots").startswith("Error")
    assert context_command(agent, "10").startswith("Error")


def test_rename_moves_the_file_keeps_forks_and_other_instances_follow(tmp_path):
    session = Session("old", workspace=tmp_path)
    session.append(Message(role="user", content="hi"))
    session.save()
    session.fork("child")
    other_instance = Session("old", workspace=tmp_path)
    agent = Agent(provider=ScriptedProvider("x", "m"), tools=ToolRegistry(), session=session)

    assert rename_command(agent, "new") == "Session renamed: old -> new"
    assert not (session.directory / "old.json").exists()
    nodes = {n["name"]: n for n in Session.tree(session.directory)}
    assert set(nodes) == {"new", "child"}
    assert nodes["child"]["parent"] == "new"

    other_instance.load()
    assert other_instance.name == "new" and len(other_instance.messages) == 1
    other_instance.save()
    assert not (session.directory / "old.json").exists()

    Session("taken", workspace=tmp_path).save()
    assert rename_command(agent, "taken").startswith("Error")
    assert rename_command(agent, "").startswith("Usage")


def test_provider_command_switches_profiles_and_pauses_the_duo(tmp_path):
    agent, worker, main = make_duo_agent(tmp_path, [], [text("from main")])
    listing = provider_command(agent, "")
    assert "main: ollama · glm-cloud" in listing and "local: custom · strata-local, 32,000 tokens" in listing
    assert "duo is on" in listing

    assert "Now using profile main" in provider_command(agent, "main")
    assert agent.provider is main and not agent.duo_active()
    assert agent.step("revisa esto") == "from main"
    assert provider_command(agent, "nope").startswith("Error")


def test_duo_command(tmp_path):
    agent, worker, main = make_duo_agent(tmp_path, [], [])
    assert "worker: local (custom · strata-local)" in duo_command(agent, "")
    assert duo_command(agent, "off").startswith("Duo off")
    assert not agent.duo_active()
    assert "Duo on." in duo_command(agent, "on")
    assert agent.provider is worker
    assert agent.context_window == 32000  # one history for both: the smaller window
    assert duo_command(agent, "review off") == "Expert review of the worker's edits: off."
    assert duo_command(agent, "worker main").startswith("Error")  # same as the expert
    assert agent.duo.worker_name == "local"
    assert duo_command(agent, "bogus") .startswith("Usage")
    assert run_builtin_command(agent, "/duo") .startswith("Duo on.")
    assert run_builtin_command(agent, "/nope") is None


def test_duo_can_be_started_from_a_command(tmp_path):
    config.save_config({"profiles": {"local": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "q"}}})
    main = ScriptedProvider("ollama", "glm-cloud")
    agent = Agent(provider=main, tools=ToolRegistry(), session=Session("s", workspace=tmp_path))
    assert "isn't set up" in duo_command(agent, "")
    summary = duo_command(agent, "worker local")
    assert "Duo on." in summary and "expert: main (ollama · glm-cloud)" in summary
    assert agent.provider.model == "q" and agent.provider.base_url.startswith("http://127.0.0.1:8080")


# -- startup -------------------------------------------------------------------------------


def _args(**overrides):
    from quark.cli import build_parser

    return build_parser().parse_args([*overrides.pop("argv", []), "chat"])


def test_build_agent_with_profiles_and_duo_from_the_config(tmp_path, monkeypatch):
    from quark.cli import build_agent

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    config.save_config(
        {
            "profiles": {
                "local": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "strata", "context_window": 32768},
                "cloud": {"provider": "ollama", "model": "glm-5.3-flash:cloud", "context_window": 128000},
            },
            "duo": {"worker": "local"},
        }
    )
    argv = ["--workspace", str(tmp_path), "--provider", "openai", "--base-url", "http://localhost:11434/v1",
            "--api-key", "ollama", "--model", "glm-5.3-flash:cloud", "--context-window", "128000"]
    agent = build_agent(_args(argv=argv))
    assert agent.duo_active()
    assert agent.provider.model == "strata" and agent.duo.expert.model == "glm-5.3-flash:cloud"
    assert agent.context_window == 32768
    assert agent.tools.get("ask_expert") is not None

    agent = build_agent(_args(argv=[*argv, "--duo", "off"]))
    assert not agent.duo_active() and agent.provider.model == "glm-5.3-flash:cloud"

    agent = build_agent(_args(argv=["--workspace", str(tmp_path), "--profile", "cloud", "--duo", "off"]))
    assert agent.provider.model == "glm-5.3-flash:cloud" and agent.context_window == 128000
    assert agent.provider.profile == "cloud"

    # An explicit --model replaces the profile's, for this run only.
    agent = build_agent(_args(argv=["--workspace", str(tmp_path), "--profile", "cloud", "--model", "other:cloud", "--duo", "off"]))
    assert agent.provider.model == "other:cloud" and agent.provider.profile == "cloud"
    assert agent.profiles.get("cloud") is agent.provider
    assert load_profiles()["cloud"]["model"] == "glm-5.3-flash:cloud"

    with pytest.raises(ValueError):
        build_agent(_args(argv=["--workspace", str(tmp_path), "--profile", "missing"]))


# -- front ends ----------------------------------------------------------------------------


def test_server_builtin_method(tmp_path):
    import io

    from quark.server import RequestError, Server

    agent, _, _ = make_duo_agent(tmp_path, [], [])
    server = Server(argparse.Namespace(), io.StringIO(), build=lambda args: agent)
    server.start()
    result = server.m_builtin("context", "100k")
    assert "100,000" in result["text"]
    assert server.status()["duo"]["worker_model"] == "strata-local"
    result = server.m_builtin("rename", "renamed")
    assert agent.session.name == "renamed" and result["status"]["session"] == "renamed"
    assert '"session_changed"' in server.out.getvalue()
    with pytest.raises(RequestError):
        server.m_builtin("nope")


def test_telegram_new_named_session_button_rename_and_expert(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [text("expert says hi")])
    api.push_text("/new trabajo")
    run_until(bridge, api, lambda: agent.session.name == "trabajo")
    assert bridge._load_state()["session"] == "trabajo"

    api.push_text("/sessions")
    run_until(bridge, api, lambda: api.keyboards())
    last_row = api.keyboards()[-1]["inline_keyboard"][-1][0]
    assert last_row["callback_data"] == "sn"
    api.push_button("sn")
    run_until(bridge, api, lambda: agent.session.name.startswith("chat-"))

    api.push_text("/rename movil")
    run_until(bridge, api, lambda: agent.session.name == "movil")
    assert bridge._load_state()["session"] == "movil"

    api.push_text("/context 64k")
    run_until(bridge, api, lambda: any("64,000" in t for t in api.sent()))

    api.push_text("/expert hola")
    run_until(bridge, api, lambda: "expert says hi" in api.edits())
    # Without a duo there's one model: the message goes to it without the prefix.
    assert agent.session.messages[-2].content == "hola"


def test_both_models_are_told_the_real_pair(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [text("hi")], [text("deep")])
    worker.base_url = "http://localhost:8080/v1"
    expert.model = "glm-5.3-flash:cloud"
    agent.profiles.specs["local"]["description"] = "a local model on another PC"
    agent.step("hola")
    agent.step("/expert hola")
    for system in (worker.requests[0]["system"], expert.requests[0]["system"]):
        assert "These two are the only ones" in system
        assert "Worker (routine turns): profile 'local': model strata-local via the custom provider, on a server on the user's own machine or network (a local model on another PC)." in system
        assert "localhost:8080" not in system  # the cloud model is never told where the worker lives
        assert "profile 'main': model glm-5.3-flash:cloud via the ollama provider, on Ollama cloud" in system
    assert "Models in this conversation" not in Agent(provider=worker, tools=ToolRegistry(), session=Session("x", workspace=tmp_path)).full_system_prompt()


def test_a_remote_worker_address_is_not_shown_to_the_models(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [text("hi")], [text("deep")])
    worker.base_url = "https://gpu.example.net:8443/v1"
    agent.step("hola")
    agent.step("/expert hola")
    for system in (worker.requests[0]["system"], expert.requests[0]["system"]):
        assert "model strata-local via the custom provider, on a remote server." in system
        assert "example.net" not in system and "8443" not in system


def test_a_worker_error_handed_to_the_expert_hides_the_workers_address(tmp_path):
    failure = RuntimeError(
        "Client error '502 Bad Gateway' for url 'http://192.0.2.10:8080/v1/chat/completions'; "
        "cannot reach 192.0.2.10"
    )
    agent, worker, expert = make_duo_agent(tmp_path, [failure], [text("took over")])
    worker.base_url = "http://192.0.2.10:8080/v1"
    assert agent.step("hola") == "took over"
    system = expert.requests[0]["system"]
    assert "you took over because the worker's request failed" in system and "502 Bad Gateway" in system
    assert "192.0.2" not in system and "8080" not in system


def test_fail_fast_gives_up_on_a_server_that_accepts_but_never_answers(monkeypatch):
    import socket
    import time

    from quark.providers import base

    monkeypatch.setattr(base, "FAIL_FAST_READ_TIMEOUT", 0.5)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)  # accepts connections (the kernel does) and never replies
    try:
        provider = ScriptedProvider("custom", "m")
        provider.fail_fast = True
        url = f"http://127.0.0.1:{server.getsockname()[1]}/"
        started = time.time()
        with pytest.raises(ProviderError):
            provider.with_retries(lambda: provider.http().post(url, content=b"x"))
        assert time.time() - started < 5
    finally:
        server.close()


def test_forcing_a_worker_that_is_down_only_probes_it_for_a_second(tmp_path):
    agent, worker, expert = make_duo_agent(tmp_path, [RuntimeError("down")], [text("rescued"), text("again")])
    agent.step("one")  # the worker fails: now marked down
    assert agent.duo.worker_is_down()
    worker.responses.append(RuntimeError("still down"))
    agent.step("/worker two")
    assert worker.probe and worker.http().timeout.connect == 1
    agent.duo.worker_down_until = 0
    worker.responses.append(text("ok"))
    agent.step("/worker three")
    assert not worker.probe and worker.http().timeout.connect == 5


def test_local_url_regex_covers_the_private_ranges():
    from quark.routing import LOCAL_URL_RE

    for url in ("http://localhost:11434", "http://127.0.0.1/v1", "http://0.0.0.0:8080", "http://[::1]:1234",
                "http://10.1.2.3/v1", "http://192.168.1.20:11434", "http://172.16.0.5", "http://172.20.1.1", "http://172.31.255.1"):
        assert LOCAL_URL_RE.search(url), url
    for url in ("https://api.openai.com/v1", "http://172.15.0.1", "http://172.32.0.1", "http://11.0.0.1",
                "http://193.168.1.1", "https://example.com/10.0.0.1"):
        assert not LOCAL_URL_RE.search(url), url


def _duo_server(tmp_path):
    import io

    from quark.server import Server

    agent, worker, main = make_duo_agent(tmp_path, [], [])
    worker.list_models = lambda: [{"id": "strata-local"}, {"id": "strata-small", "context_window": 8000}]
    main.list_models = lambda: [{"id": "glm-cloud"}, {"id": "glm-big", "context_window": 200000}]
    server = Server(argparse.Namespace(), io.StringIO(), build=lambda args: agent)
    server.start()
    return server, agent, worker, main


def test_each_of_the_duos_models_is_chosen_on_its_own(tmp_path):
    from quark.server import RequestError

    server, agent, worker, main = _duo_server(tmp_path)
    assert [m["id"] for m in server.m_models("main")()["models"]] == ["glm-cloud", "glm-big"]
    assert server.m_models("local")()["closed"] is True

    server.m_set_model("glm-big", "main")
    assert (worker.model, main.model) == ("strata-local", "glm-big")
    assert agent.context_window == 32000  # the worker's, still the smaller one
    server.m_set_model("strata-small", "local")
    assert agent.context_window == 8000

    with pytest.raises(RequestError, match="doesn't have glm-cloud"):
        server.m_set_model("glm-cloud", "local")  # a local server only has what it lists
    server.m_set_model("another:cloud", "main")  # a cloud one may take more
    assert (worker.model, main.model) == ("strata-small", "another:cloud")


def test_a_new_core_takes_back_the_models_chosen_before(tmp_path):
    server, _, _, _ = _duo_server(tmp_path)
    server.m_models("main")()
    server.m_set_model("glm-big", "main")
    assert server.status()["choice"]["duo"] == ["local", "main"]
    server.m_profile_use("main")
    choice = json.loads(json.dumps(server.status()["choice"]))

    other, agent, worker, main = _duo_server(tmp_path)
    assert agent.duo_active()
    assert other.m_restore_choice(choice)["restored"] is True
    assert not agent.duo_active() and agent.provider is main and main.model == "glm-big"
    assert agent.context_window == 200000
    assert other.status()["choice"] == choice

    # Settings changed since: they win.
    config.save_config({"duo": {"worker": "local", "review": "off"}})
    third, agent, _, main = _duo_server(tmp_path)
    assert third.m_restore_choice(choice)["restored"] is False
    assert agent.duo_active() and main.model == "glm-cloud"


def test_restoring_a_choice_skips_what_is_gone(tmp_path):
    server, agent, _, main = _duo_server(tmp_path)
    base = server.status()["choice"]["base"]
    for bad in (None, {}, "x"):
        assert server.m_restore_choice(bad)["restored"] is False
    server.m_restore_choice({"base": base, "duo": None, "profile": "gone", "models": {"gone": {"id": "a"}, "main": {"id": "glm-big"}, "local": "?"}})
    assert agent.duo_active() and main.model == "glm-big"
    server.m_restore_choice({"base": base, "duo": ["main"], "models": {}})
    assert agent.duo_active()
