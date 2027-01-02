"""Settings › Models: flows of agents, providers (connections), who runs each role, and models
chosen in Settings winning over the ones `quark web` was started with."""

import argparse
import io
import json

import pytest

from quark import config, flows, profile_setup
from quark.agent import Agent
from quark.hooks import Hooks
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.routing import ProfileError
from quark.server import Server
from quark.session import Session
from quark.tools import default_registry

from test_team import init_git_repo


def write_config(data):
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.SAVED_CONFIG_PATH.write_text(json.dumps(data))


def saved():
    return json.loads(config.SAVED_CONFIG_PATH.read_text())


BASE = {
    "provider": "ollama",
    "model": "glm-5.3-flash:cloud",
    "base_url": "http://127.0.0.1:11434/v1",
    "profiles": {"strata": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen-a"}},
    "duo": {"worker": "strata", "expert": "main", "enabled": True},
}


def test_connections_group_profiles_of_the_same_server():
    write_config({**BASE, "profiles": {**BASE["profiles"], "strata-b": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1/", "model": "qwen-b"}}})
    groups = profile_setup.list_connections()
    assert [g["id"] for g in groups] == ["main", "strata"]
    assert groups[1]["profiles"] == ["strata", "strata-b"] and groups[1]["label"] == "strata"
    assert groups[1]["models"] == ["qwen-a", "qwen-b"]


def test_profile_for_reuses_or_makes_a_profile_for_the_model():
    write_config(BASE)
    assert profile_setup.profile_for("strata", "qwen-a") == "strata"
    made = profile_setup.profile_for("strata", "qwen-b")
    assert made != "strata"
    assert saved()["profiles"][made] == {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen-b"}
    # Asked again: the same one, no copy.
    assert profile_setup.profile_for("strata", "qwen-b") == made
    assert profile_setup.profile_for("main", "glm-5.3-flash:cloud") == "main"


def test_set_main_model_from_another_provider_carries_its_key(monkeypatch):
    write_config({**BASE, "context_window": 32768, "profiles": {"router": {"provider": "openrouter", "model": "a/b", "api_key_env": "QUARK_PROFILE_ROUTER_API_KEY"}}})
    monkeypatch.setenv("QUARK_PROFILE_ROUTER_API_KEY", "sk-router")
    profile_setup.set_main_model("router", "x/y")
    data = saved()
    assert (data["provider"], data["model"], data.get("base_url")) == ("openrouter", "x/y", None)
    assert data["api_key_env"] == "QUARK_PROFILE_ROUTER_API_KEY" and "context_window" not in data
    assert data[profile_setup.SETTINGS_SAVED] is True
    assert config.resolve_api_key("openrouter") == "sk-router"


def test_adding_a_provider_twice_updates_it_and_removing_checks_its_use(monkeypatch):
    write_config(BASE)
    monkeypatch.setattr(profile_setup, "set_global_env", lambda var, value: monkeypatch.setenv(var, value))
    name = profile_setup.add_connection({"provider": "openrouter"}, "sk-1")
    assert name == "openrouter" and saved()["profiles"]["openrouter"]["api_key_env"]
    assert profile_setup.add_connection({"provider": "openrouter"}, "sk-2") == "openrouter"
    assert list(saved()["profiles"]) == ["strata", "openrouter"]
    with pytest.raises(ProfileError, match="worker"):
        profile_setup.remove_connection("strata")
    with pytest.raises(ProfileError, match="main model"):
        profile_setup.remove_connection("main")
    flows.save_flow("Two", [{"name": "A", "profile": "openrouter"}])
    with pytest.raises(ProfileError, match="flow 'Two'"):
        profile_setup.remove_connection("openrouter")
    flows.remove_flow("Two")
    assert profile_setup.remove_connection("openrouter") == ["openrouter"]


def test_flows_save_rename_activate_and_remove():
    write_config(BASE)
    with pytest.raises(flows.FlowError):
        flows.save_flow("Empty", [])
    with pytest.raises(flows.FlowError, match="no provider profile"):
        flows.save_flow("Bad", [{"name": "A", "profile": "nope"}])
    flows.save_flow("Plan", [{"name": "Planner", "edits": False}, {"name": "Maker", "profile": "strata", "model": "qwen-b"}])
    flows.set_active("Plan")
    assert flows.active_flow()[0] == "Plan"
    flows.save_flow("Plan 2", flows.load_flows()["Plan"]["steps"], previous="Plan")
    assert flows.active_flow()[0] == "Plan 2" and list(flows.load_flows()) == ["Plan 2"]
    steps = flows.load_flows()["Plan 2"]["steps"]
    assert steps[0] == {"name": "Planner", "profile": "main", "does": "", "edits": False}
    assert steps[1]["model"] == "qwen-b"
    flows.remove_flow("Plan 2")
    assert flows.active_flow() is None and "active_flow" not in saved()


class StepProvider(Provider):
    """Answers as the step its system prompt names; the first step writes a file."""

    name = "fake"

    def __init__(self):
        super().__init__(api_key="fake", model="main-model")
        self.calls = []

    def complete(self, messages, tools, system, on_delta=None):
        step = "Maker" if '"Maker"' in system else "Checker" if '"Checker"' in system else "main"
        self.calls.append((step, self.model, sorted(t.name for t in tools)))
        if step == "Maker" and messages[-1].role != "tool":
            return CompletionResult(content="", tool_calls=[ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "hi\n"})])
        if step == "Maker":
            return CompletionResult(content="Wrote a.txt.")
        if step == "Checker":
            return CompletionResult(content=f"All good. Seen: {'Wrote a.txt' in messages[0].content}")
        return CompletionResult(content="main answer")


def make_agent(tmp_path, monkeypatch, provider):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    init_git_repo(workspace)
    agent = Agent(provider=provider, tools=default_registry(workspace=workspace), session=Session("f", workspace=workspace))
    agent.profiles = None
    agent.hooks = Hooks(workspace)
    return agent, workspace


def test_an_active_flow_runs_every_message_through_its_steps(tmp_path, monkeypatch):
    write_config({})
    provider = StepProvider()
    agent, workspace = make_agent(tmp_path, monkeypatch, provider)
    # Steps run on this fake provider, never on one built from the saved config: with an
    # OPENAI_API_KEY left in the environment by another test, "main" was a real OpenAI client.
    monkeypatch.setattr("quark.team._profiles", lambda agent: None)
    flows.save_flow("Check", [{"name": "Maker", "does": "write it"}, {"name": "Checker", "edits": False, "model": "check-model"}])
    flows.set_active("Check")
    streamed = []
    reply = agent.step("make a.txt", on_delta=streamed.append)
    assert (workspace / "a.txt").read_text() == "hi\n"
    assert [c[0] for c in provider.calls if c[0] != "main"][0] == "Maker"
    checker = [c for c in provider.calls if c[0] == "Checker"]
    assert checker and checker[0][1] == "check-model" and "write_file" not in checker[0][2]
    assert "### 1/2 · Maker" in "".join(streamed) and "### 2/2 · Checker" in "".join(streamed)
    assert reply.startswith("All good. Seen: True")
    assert [m.role for m in agent.session.messages] == ["user", "assistant"]
    # Commands are never sent through the flow, and without an active flow it's one model.
    flows.set_active(None)
    assert agent.step("hello") == "main answer"


def test_settings_win_over_the_flags_quark_web_was_started_with(tmp_path):
    write_config({"provider": "ollama", "model": "saved-model"})
    seen = []

    def build(args):
        seen.append((args.provider, args.model))
        raise RuntimeError("stop")

    args = argparse.Namespace(provider="ollama", model="flag-model", base_url=None, profile=None, duo=None, session=None)
    server = Server(args, io.StringIO(), build=build)
    server._try_build()
    assert seen[-1] == ("ollama", "flag-model")
    assert server.m_setup_get()["flags"] == {"provider": "ollama", "model": "flag-model"}
    profile_setup.mark_saved_from_settings()
    server._try_build()
    assert seen[-1] == (None, None)
    assert server.m_setup_get()["flags"] == {}


def test_until_settings_win_the_menu_shows_what_the_flags_run_and_saving_keeps_it(tmp_path):
    write_config({**BASE, "model": "glm-5.4:cloud", "context_window": 65536})
    args = argparse.Namespace(provider="ollama", model="glm-5.3-flash:cloud", base_url=None, profile=None, duo=None, session=None)
    server = Server(args, io.StringIO(), build=lambda a: (_ for _ in ()).throw(RuntimeError("no")))
    main = server._flag_main()
    assert main["model"] == "glm-5.3-flash:cloud" and main["base_url"] == BASE["base_url"] and "context_window" not in main
    # The first save from Settings writes what runs as the saved main, then Settings win.
    server._adopt_flags()
    profile_setup.mark_saved_from_settings()
    data = saved()
    assert data["model"] == "glm-5.3-flash:cloud" and data["base_url"] == BASE["base_url"] and "context_window" not in data
    assert server._flag_main() is None


def test_openai_started_with_ollamas_address_is_the_same_provider_as_ollama(monkeypatch):
    """Rubén's PC: `quark web --provider openai --base-url http://localhost:11434/v1`, no OpenAI
    key. Ollama added again in Settings is the same place, and its models run without a key."""
    from quark.routing import build_profile_provider, load_profiles

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    main = {"provider": "openai", "model": "glm-5.3-flash:cloud", "base_url": "http://localhost:11434/v1"}
    write_config({**main, "profiles": {
        # What 0.17.10's menu left behind: Ollama added twice, and a profile that can't start.
        "ollama": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1/", "model": "glm-5.4:cloud"},
        "deepseek-v4.1-flash": {"provider": "openai", "base_url": "http://localhost:11434/v1", "model": "deepseek-v4.1-flash:cloud"},
    }})
    groups = profile_setup.list_connections()
    assert len(groups) == 1 and groups[0]["provider"] == "ollama"
    assert groups[0]["profiles"] == ["main", "ollama", "deepseek-v4.1-flash"]
    # Adding it again gives back the one there is.
    assert profile_setup.add_connection({"provider": "ollama", "base_url": "http://localhost:11434/v1"}) == "main"
    assert set(saved()["profiles"]) == {"ollama", "deepseek-v4.1-flash"}
    # A model of it for another role: an Ollama profile, which starts with no key.
    made = profile_setup.profile_for("main", "kimi-k3:cloud")
    assert saved()["profiles"][made]["provider"] == "ollama"
    specs = load_profiles()
    for name in (made, "deepseek-v4.1-flash"):
        provider = build_profile_provider(name, specs[name])
        assert provider.model == specs[name]["model"]
    # A real OpenAI profile still asks for its key.
    with pytest.raises(ProfileError):
        build_profile_provider("gpt", {"provider": "openai", "model": "gpt-5"})


def test_a_local_server_started_as_openai_is_the_local_server_added_in_settings(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    write_config({"provider": "openai", "model": "qwen", "base_url": "http://0.0.0.0:8080/v1"})
    assert profile_setup.add_connection({"provider": "custom", "base_url": "http://localhost:8080/v1"}) == "main"
    assert profile_setup.list_connections()[0]["provider"] == "custom"


def test_a_model_that_cant_start_leaves_the_settings_as_they_were(tmp_path, monkeypatch):
    from test_server import call, make_server

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    write_config({**BASE, "profiles": {**BASE["profiles"], "claude": {"provider": "anthropic", "model": "claude-x"}}})
    before = saved()
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    reply = call(server, out, "models.role", role="worker", source="claude", model="claude-y")
    assert "Missing API key" in reply["error"]["message"]
    assert saved() == before


def test_a_flow_step_with_a_model_of_mains_provider_keeps_it_when_main_changes():
    write_config(BASE)
    flows.save_flow("Mixto", [
        {"name": "A", "profile": "main", "model": "kimi-k3:cloud"},
        {"name": "B", "profile": "main"},
    ])
    steps = saved()["flows"]["Mixto"]["steps"]
    pinned = steps[0]["profile"]
    assert pinned != "main" and steps[1]["profile"] == "main"
    assert saved()["profiles"][pinned] == {"provider": "ollama", "base_url": BASE["base_url"], "model": "kimi-k3:cloud"}


def test_any_provider_can_be_removed_once_another_takes_its_place(monkeypatch):
    """Rubén's case: Ollama runs main and the worker, Strata the expert. Removing Ollama asks
    for the model that takes its place; everything on it moves there and Ollama goes."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    write_config({
        "provider": "openai", "model": "glm-5.3-flash:cloud", "base_url": "http://localhost:11434/v1",
        "profiles": {
            "strata": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen-a"},
            "kimi": {"provider": "ollama", "base_url": "http://localhost:11434/v1", "model": "kimi-k3:cloud"},
        },
        "duo": {"worker": "kimi", "expert": "strata", "enabled": True},
        "flows": {"F": {"steps": [{"name": "A", "profile": "kimi", "model": "kimi-k3:cloud"}, {"name": "B", "profile": "main"}]}},
    })
    ollama = profile_setup.list_connections()[0]
    uses = profile_setup.connection_uses(ollama["profiles"])
    assert {u["kind"] for u in uses} == {"main", "worker", "step"}
    with pytest.raises(ProfileError):
        profile_setup.replace_connection("main", "kimi", "glm-5.4:cloud")  # same provider
    removed = profile_setup.replace_connection("main", "strata", "qwen-b")
    data = saved()
    assert removed == ["kimi"] and "kimi" not in data["profiles"]
    assert (data["provider"], data["model"], data["base_url"]) == ("custom", "qwen-b", "http://127.0.0.1:8080/v1")
    assert data["models_from_settings"] is True  # `--provider openai --base-url …` no longer brings it back
    # The worker moved to the new model; it can't be the expert's profile too.
    worker = data["duo"]["worker"]
    assert data["duo"]["expert"] == "strata" and worker != "strata"
    assert data["profiles"][worker]["model"] == "qwen-b"
    steps = data["flows"]["F"]["steps"]
    assert steps[0]["model"] == "qwen-b" and steps[0]["profile"] != "kimi" and steps[1] == {"name": "B", "profile": "main"}
    assert [c["provider"] for c in profile_setup.list_connections()] == ["custom"]


def test_deleting_the_flow_in_use_goes_back_to_the_way_before_it(tmp_path, monkeypatch):
    from test_server import call, make_server

    write_config({**BASE, "flows": {"F": {"steps": [{"name": "A", "profile": "main"}]}}})
    server, out, _ = make_server(tmp_path, monkeypatch, [])
    call(server, out, "models.way", 1, way="flow", flow="F")
    assert saved()["way_before_flow"] == "duo" and saved()["duo"]["enabled"] is False
    reply = call(server, out, "models.flow.remove", 2, name="F")
    assert reply["result"]["back_to"] == "duo" and reply["result"]["way"] == "duo"
    assert saved()["duo"]["enabled"] is True and "way_before_flow" not in saved()


def test_a_local_server_added_in_settings_keeps_the_name_given_to_it():
    write_config({"provider": "ollama", "model": "m", "base_url": "http://localhost:11434/v1"})
    name = profile_setup.add_connection({"provider": "custom", "base_url": "http://127.0.0.1:8081/v1", "name": "casa"})
    assert name == "casa"
    assert saved()["profiles"]["casa"]["base_url"] == "http://127.0.0.1:8081/v1"
    # Without a name it is named after its provider.
    assert profile_setup.add_connection({"provider": "custom", "base_url": "http://127.0.0.1:8082/v1"}) == "custom"


def test_a_provider_is_edited_in_place_and_what_runs_on_it_keeps_running_on_it(monkeypatch):
    monkeypatch.setattr(profile_setup, "set_global_env", lambda var, value: monkeypatch.setenv(var, value))
    write_config({
        "provider": "ollama", "model": "glm", "base_url": "http://localhost:11434/v1",
        "profiles": {
            "strata": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen"},
            "strata-2": {"provider": "custom", "base_url": "http://localhost:8080/v1", "model": "swift"},
            "or": {"provider": "openrouter", "model": "x"},
        },
        "duo": {"worker": "strata", "expert": "strata-2", "enabled": True},
    })
    # New address and name: both profiles of that server move, the roles stay on them.
    changed = profile_setup.edit_connection("strata-2", base_url="http://192.168.1.5:8080/v1", label="Torre")
    assert sorted(changed) == ["strata", "strata-2"]
    data = saved()
    assert {data["profiles"][n]["base_url"] for n in changed} == {"http://192.168.1.5:8080/v1"}
    assert data["profiles"]["strata"]["model"] == "qwen" and data["duo"]["worker"] == "strata"
    conn = next(c for c in profile_setup.list_connections() if "strata" in c["profiles"])
    assert conn["label"] == "Torre"
    # A new key goes to every profile of the provider; an empty name drops it.
    profile_setup.edit_connection("or", api_key="sk-new", label="")
    var = saved()["profiles"]["or"]["api_key_env"]
    assert __import__("os").environ[var] == "sk-new"
    # main's provider: the address is main's own; the name is kept apart.
    profile_setup.edit_connection("main", base_url="http://10.0.0.2:11434/v1", label="PC")
    data = saved()
    assert data["base_url"] == "http://10.0.0.2:11434/v1" and data["main_label"] == "PC"
    assert profile_setup.list_connections()[0]["label"] == "PC"
    # Two providers can't end up at the same address.
    with pytest.raises(ProfileError, match="already uses"):
        profile_setup.edit_connection("strata", base_url="http://10.0.0.2:11434/v1")
    with pytest.raises(ProfileError, match="address"):
        profile_setup.edit_connection("strata", base_url=" ")


class _Answer:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data


def test_the_context_of_a_role_can_be_the_models_maximum_or_any_size(tmp_path, monkeypatch):
    """Rubén: besides the fixed sizes, a typed one and «the model's maximum». The maximum comes
    from Ollama's own data on the model; what Ollama has it loaded with is shown too."""
    import httpx

    from test_server import call, make_server

    monkeypatch.delenv("QUARK_CONTEXT_WINDOW", raising=False)
    write_config({**BASE, "profiles": {"strata": {**BASE["profiles"]["strata"], "api_key_env": "QUARK_PROFILE_STRATA_API_KEY"}}})
    asked = []

    def post(url, json=None, **_):
        asked.append(url)
        return _Answer({"model_info": {"general.architecture": "glm", "glm.context_length": 1048576}})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", lambda url, **_: _Answer({"models": [{"name": BASE["model"], "context_length": 32768}]}))
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    info = call(server, out, "models.context", 1, role="main")["result"]
    assert asked == ["http://127.0.0.1:11434/api/show"]
    assert (info["max"], info["source"], info["loaded"], info["ollama"]) == (1048576, "ollama", 32768, False)
    assert info["current"] is None and info["locked"] is False

    # Typed, with a unit: saved and applied at once.
    reply = call(server, out, "models.context.set", 2, role="main", tokens="300k")["result"]
    assert saved()["context_window"] == 300000 and agent.context_window == 300000
    assert reply["roles"]["main"]["context_window"] == 300000
    # The model's maximum, then back to automatic.
    call(server, out, "models.context.set", 3, role="main", tokens=1048576)
    assert saved()["context_window"] == 1048576
    call(server, out, "models.context.set", 4, role="main", tokens=None)
    assert "context_window" not in saved() and saved()["model"] == BASE["model"]

    # The worker's own profile keeps its key; nonsense and silly sizes are refused.
    call(server, out, "models.context.set", 5, role="worker", tokens="64k")
    assert saved()["profiles"]["strata"] == {**BASE["profiles"]["strata"], "api_key_env": "QUARK_PROFILE_STRATA_API_KEY", "context_window": 64000}
    assert "number of tokens" in call(server, out, "models.context.set", 6, role="worker", tokens="lots")["error"]["message"]
    assert "between 2,000" in call(server, out, "models.context.set", 7, role="worker", tokens="1k")["error"]["message"]
    assert "Unknown role" in call(server, out, "models.context", 8, role="nobody")["error"]["message"]


def test_without_ollama_the_maximum_comes_from_the_servers_list_or_models_dev(tmp_path, monkeypatch):
    from quark import provider_catalog
    from test_server import call, make_server

    write_config({"provider": "custom", "model": "fake-model", "base_url": "http://127.0.0.1:8080/v1"})
    server, out, agent = make_server(tmp_path, monkeypatch, [])
    agent.provider.list_models = lambda: [{"id": "fake-model", "context_window": 131072}]
    info = call(server, out, "models.context", 1, role="main")["result"]
    assert (info["max"], info["source"], info["ollama"]) == (131072, "server", False)
    agent.provider.list_models = lambda: []
    monkeypatch.setattr(provider_catalog, "model_facts", lambda cid, model: {"context_window": 400000})
    server._models.clear()
    info = call(server, out, "models.context", 2, role="main")["result"]
    assert (info["max"], info["source"]) == (400000, "models.dev")
    monkeypatch.setattr(provider_catalog, "model_facts", lambda cid, model: {})
    info = call(server, out, "models.context", 3, role="main")["result"]
    assert info["max"] is None and info["source"] is None
