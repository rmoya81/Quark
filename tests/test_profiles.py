"""Setting up provider profiles from the TUI, the web UI (server methods), Telegram and commands."""

import argparse
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from quark import config, profile_setup
from quark.agent import Agent
from quark.commands import provider_command, duo_command
from quark.providers.base import CompletionResult, Provider
from quark.routing import ProfileError, load_duo_settings, load_profiles
from quark.session import Session
from quark.tools.base import ToolRegistry


class FakeProvider(Provider):
    name = "ollama"

    def __init__(self, responses=None):
        super().__init__(api_key="x", model="glm-cloud")
        self.responses = list(responses or [])

    def complete(self, messages, tools, system, on_delta=None):
        return self.responses.pop(0)


@pytest.fixture
def model_server():
    """A local OpenAI-compatible /v1/models that lists the models given to it."""
    state = {"models": [{"id": "qwen-local"}], "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"data": state["models"]}).encode()
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield state
    server.shutdown()


def make_agent(tmp_path):
    return Agent(provider=FakeProvider(), tools=ToolRegistry(), session=Session("p", workspace=tmp_path))


# -- core ----------------------------------------------------------------------------------


def test_save_profile_keeps_keys_out_of_the_config(tmp_path):
    saved = profile_setup.save_profile("claude", {"provider": "anthropic", "model": "claude-sonnet-5-5"}, api_key="sk-secret")
    assert saved == {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "QUARK_PROFILE_CLAUDE_API_KEY"}
    assert "sk-secret" not in config.SAVED_CONFIG_PATH.read_text()
    assert "QUARK_PROFILE_CLAUDE_API_KEY=sk-secret" in config.GLOBAL_ENV_PATH.read_text()
    assert os.environ.pop("QUARK_PROFILE_CLAUDE_API_KEY") == "sk-secret"


def test_profile_settings_are_checked():
    with pytest.raises(ProfileError):
        profile_setup.save_profile("main", {"provider": "ollama"})
    with pytest.raises(ProfileError):
        profile_setup.save_profile("bad name", {"provider": "ollama"})
    with pytest.raises(ProfileError):
        profile_setup.save_profile("x", {"provider": "custom"})  # no URL
    with pytest.raises(ProfileError):
        profile_setup.save_profile("x", {"provider": "custom", "base_url": "localhost:8080"})
    with pytest.raises((ProfileError, ValueError)):
        profile_setup.save_profile("x", {"provider": "ollama", "context_window": -1})


def test_duo_and_removal_rules():
    profile_setup.save_profile("local", {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "q"})
    with pytest.raises(ProfileError):
        profile_setup.save_duo("local", "local")
    with pytest.raises(ProfileError):
        profile_setup.save_duo("nope")
    assert profile_setup.save_duo("local") == {"worker": "local", "expert": "main", "enabled": True}
    with pytest.raises(ProfileError):
        profile_setup.remove_profile("local")  # the duo's worker
    profile_setup.save_duo(None)
    profile_setup.remove_profile("local")
    assert load_profiles() == {} and load_duo_settings() == {}


def test_probe_and_suggested_names(model_server):
    spec = {"provider": "custom", "base_url": model_server["url"]}
    result = profile_setup.probe(spec)
    assert result == {"ok": True, "models": [{"id": "qwen-local"}], "error": ""}
    assert profile_setup.suggest_name(spec) == "local"
    profile_setup.save_profile("local", {**spec, "model": "qwen-local"})
    assert profile_setup.suggest_name(spec) == "local-2"
    assert profile_setup.suggest_name({"provider": "ollama", "model": "glm-5.3-flash:cloud"}) == "glm-5.3-flash"

    model_server["status"] = 401
    assert "check the API key" in profile_setup.probe(spec)["error"]
    down = profile_setup.probe({"provider": "custom", "base_url": "http://127.0.0.1:9/v1"})
    assert not down["ok"] and "can't connect" in down["error"]


# -- commands ------------------------------------------------------------------------------


def test_provider_add_test_and_remove(tmp_path, model_server):
    agent = make_agent(tmp_path)
    text = provider_command(agent, f"add strata custom {model_server['url']} --context 32k")
    assert text.startswith("Profile strata saved: custom · qwen-local (the server's only model), 32,000 tokens")
    assert load_profiles()["strata"]["model"] == "qwen-local"
    assert "working. Models: qwen-local" in provider_command(agent, "test strata")
    assert "strata: custom · qwen-local" in provider_command(agent, "")

    model_server["models"] = [{"id": "a"}, {"id": "b"}]
    listing = provider_command(agent, f"add other custom {model_server['url']}")
    assert "2 models" in listing and "- b" in listing and "other" not in load_profiles()
    assert "Profile other saved" in provider_command(agent, f"add other custom {model_server['url']} b")

    assert "Duo on." in duo_command(agent, "worker strata")
    assert duo_command(agent, "save").startswith("Saved to ~/.quark/config.json: worker strata")
    assert load_duo_settings()["worker"] == "strata"
    assert provider_command(agent, "remove strata").startswith("Error")  # in use by the duo
    assert provider_command(agent, "remove other") == "Profile other removed."
    assert provider_command(agent, "add x").startswith("Usage")


# -- web UI / desktop (server methods) -----------------------------------------------------


def test_server_profile_methods(tmp_path, model_server):
    from quark.server import RequestError, Server

    agent = make_agent(tmp_path)
    server = Server(argparse.Namespace(), io.StringIO(), build=lambda args: agent)
    server.start()
    data = server.m_profiles()
    assert data["profiles"] == [] and data["main"]["model"] == "glm-cloud"
    assert data["presets"][0]["provider"] == "custom" and data["duo"]["active"] is False

    spec = {"provider": "custom", "base_url": model_server["url"]}
    assert server.m_profile_test(spec)["models"] == [{"id": "qwen-local"}]
    data = server.m_profile_save("strata", {**spec, "model": "qwen-local", "context_window": 32768})
    assert data["profiles"][0]["name"] == "strata"

    data = server.m_duo_set(worker="strata", expert="main")
    assert data["duo"]["active"] and agent.provider.model == "qwen-local"
    assert data["profiles"][0]["role"] == "worker"
    assert server.status()["duo"]["expert_model"] == "glm-cloud"

    # Renaming in the form moves the role along.
    data = server.m_profile_save("local", {**spec, "model": "qwen-local"}, previous="strata")
    assert [p["name"] for p in data["profiles"]] == ["local"]
    assert load_duo_settings()["worker"] == "local" and agent.duo.worker_name == "local"

    with pytest.raises(RequestError):
        server.m_profile_remove("local")
    data = server.m_duo_set(worker=None)
    assert not data["duo"]["active"]
    data = server.m_profile_use("main")
    assert "Now using profile main" in data["message"]
    assert server.m_profile_remove("local")["profiles"] == []
    with pytest.raises(RequestError):
        server.m_profile_save("bad name", spec)


# -- Telegram ------------------------------------------------------------------------------


def test_telegram_guided_profile_setup(tmp_path, monkeypatch, model_server):
    from test_telegram import make_bridge, run_until

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/profiles")
    run_until(bridge, api, lambda: api.keyboards())
    assert "Model profiles" in api.sent()[-1]
    assert api.keyboards()[-1]["inline_keyboard"][-1][0]["callback_data"] == "pf:add"

    api.push_button("pf:add")
    run_until(bridge, api, lambda: "What kind of model" in api.sent()[-1])
    api.push_button("pf:t:0")  # local OpenAI-compatible server
    run_until(bridge, api, lambda: "server's URL" in api.sent()[-1])
    api.push_text("not a url")
    run_until(bridge, api, lambda: "doesn't look like a URL" in api.sent()[-1])
    api.push_text(model_server["url"])
    # One model and no context size listed: it asks for the window, then the name.
    run_until(bridge, api, lambda: "Context window for qwen-local" in api.sent()[-1])
    api.push_button("pf:c:32768")
    run_until(bridge, api, lambda: "Name for this profile" in api.sent()[-1])
    api.push_button("pf:n")
    run_until(bridge, api, lambda: "Profile local saved" in api.sent()[-1])
    assert load_profiles()["local"] == {"provider": "custom", "base_url": model_server["url"], "model": "qwen-local", "context_window": 32768}

    worker_button = api.keyboards()[-1]["inline_keyboard"][0][1]
    api.push_button(worker_button["callback_data"])
    run_until(bridge, api, lambda: "Duo on." in api.sent()[-1])
    assert agent.duo_active() and agent.duo.worker_name == "local"

    # Plain text goes to the agent again once the flow is over (and /cancel ends one).
    api.push_button("pf:add")
    run_until(bridge, api, lambda: "What kind of model" in api.sent()[-1])
    api.push_text("/cancel")
    run_until(bridge, api, lambda: "cancelled" in api.sent()[-1])
    assert bridge._wizard is None


def test_telegram_keys_are_not_asked_for_in_the_chat(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_button("pf:add")
    run_until(bridge, api, lambda: "What kind of model" in api.sent()[-1])
    index = [p["provider"] for p in profile_setup.PRESETS].index("anthropic")
    api.push_button(f"pf:t:{index}")
    run_until(bridge, api, lambda: "ANTHROPIC_API_KEY" in api.sent()[-1])
    assert bridge._wizard is None


# -- TUI -----------------------------------------------------------------------------------


async def test_tui_profiles_screen_adds_tests_and_pairs(tmp_path, monkeypatch, model_server):
    from textual.widgets import Input, OptionList

    from quark.tui import QuarkTUI
    from quark.tui_profiles import ProfileForm, ProfilesScreen

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    agent = make_agent(tmp_path)
    app = QuarkTUI(agent=agent, provider_label="ollama/glm-cloud")
    async with app.run_test(size=(120, 50)) as pilot:
        app._handle_command("/profiles")
        await pilot.pause()
        assert isinstance(app.screen, ProfilesScreen)
        await pilot.press("a")
        await pilot.pause()
        form = app.screen
        assert isinstance(form, ProfileForm)
        form.query_one("#url", Input).value = model_server["url"]
        form.run_test(form.current_spec(), None)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert form.query_one("#model", Input).value == "qwen-local"
        assert form.query_one("#name", Input).value == "local"
        form.query_one("#context", Input).value = "32768"
        form.save()
        await pilot.pause()
        assert isinstance(app.screen, ProfilesScreen)
        assert load_profiles()["local"]["model"] == "qwen-local"

        screen = app.screen
        ids = [screen.query_one(OptionList).get_option_at_index(i).id for i in range(screen.query_one(OptionList).option_count)]
        screen.query_one(OptionList).highlighted = ids.index("local")
        await pilot.press("w")
        await pilot.pause()
        assert agent.duo_active() and agent.duo.worker_name == "local"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ProfilesScreen)
        assert any("Profile local saved" in w.source for w in app.query(".bubble.system .content"))


async def test_tui_header_names_the_profile_in_use(tmp_path, monkeypatch):
    from quark.routing import Duo, Profiles
    from quark.tui import QuarkTUI

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    seen = []

    class Streaming(FakeProvider):
        def complete(self, messages, tools, system, on_delta=None):
            on_delta("ok")
            seen.append(app.sub_title.split(" · ")[1])
            return CompletionResult(content="ok")

    main, worker = Streaming(), Streaming()
    worker.name, worker.model = "custom", "qwen-local"
    agent = Agent(provider=main, tools=ToolRegistry(), session=Session("p", workspace=tmp_path))
    agent.profiles = Profiles(main, specs={"local": {"provider": "custom", "model": "qwen-local"}})
    worker.profile = "local"
    agent.profiles._built["local"] = worker
    agent.attach_duo(Duo.from_settings(agent.profiles, {"worker": "local"}))
    # What the command line passes: the main provider's type with the active model.
    app = QuarkTUI(agent=agent, provider_label="ollama/qwen-local")
    async with app.run_test() as pilot:
        assert app.sub_title.startswith("Build · Qwen Local (Local) · ")
        for text in ("/worker hi", "/expert hi"):
            app._start_message(text, "build")
            await app.workers.wait_for_complete()
            await pilot.pause()
        assert seen == ["Qwen Local (Local)", "GLM Cloud (Ollama)"]
        # Between turns the worker is the active model again.
        assert app.sub_title.startswith("Build · Qwen Local (Local) · ")
        app._handle_command("/provider main")
        assert app.sub_title.startswith("Build · GLM Cloud (Ollama) · ")


def test_in_wsl_a_windows_server_is_found_on_the_host(monkeypatch, model_server):
    port = model_server["url"].rsplit(":", 1)[1].split("/")[0]
    monkeypatch.setattr(profile_setup, "in_wsl", lambda: True)
    # Nothing listens on [::1]:port here; the "Windows host" is 127.0.0.1, where the server is.
    monkeypatch.setattr(profile_setup, "windows_host_ip", lambda: "127.0.0.1")
    result = profile_setup.probe({"provider": "custom", "base_url": f"http://[::1]:{port}/v1"})
    assert result["ok"] and result["base_url"] == f"http://127.0.0.1:{port}/v1"
    assert "Windows host" in result["note"]

    monkeypatch.setattr(profile_setup, "windows_host_ip", lambda: "127.0.0.9")
    result = profile_setup.probe({"provider": "custom", "base_url": "http://localhost:9/v1"})
    assert not result["ok"] and "0.0.0.0" in result["error"] and "mirrored" in result["error"]


def test_windows_host_ip_reads_the_default_gateway(monkeypatch, tmp_path):
    route = "Iface\tDestination\tGateway\nNOTE\neth0\t00000000\t0100A8C0\t0003\n"
    real_open = open

    def fake_open(path, *args, **kwargs):
        if path == "/proc/net/route":
            return io.StringIO(route.replace("NOTE\n", ""))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    assert profile_setup.windows_host_ip() == "192.168.0.1"


def test_main_can_be_edited_from_settings(tmp_path, monkeypatch):
    """Settings › Profiles › main: the context alone applies now (even mid-answer); other
    changes go to the top of the config and Quark is built again on the same conversation."""
    from quark.server import RequestError, Server

    for var in ("QUARK_CONTEXT_WINDOW", "QUARK_PROVIDER", "QUARK_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    config.save_config({"provider": "openai", "model": "glm-cloud", "base_url": "http://127.0.0.1:11434/v1"})
    built = []

    def build(args):
        agent = make_agent(tmp_path)
        agent.session = Session(args.session or "p", workspace=tmp_path)
        built.append(args.session)
        return agent

    server = Server(argparse.Namespace(session=None), io.StringIO(), build=build)
    server.start()
    data = server.m_profiles()
    assert data["main"]["saved"]["base_url"] == "http://127.0.0.1:11434/v1" and data["main"]["locked"] == []

    spec = {"provider": "openai", "model": "glm-cloud", "base_url": "http://127.0.0.1:11434/v1", "context_window": 65536}
    server._require_idle = lambda: (_ for _ in ()).throw(RequestError("busy"))  # Quark is answering
    data = server.m_profile_save("main", spec, previous="main")
    assert server.agent.context_window == 65536 and data["main"]["context_window"] == 65536
    assert config.load_saved_config()["context_window"] == 65536 and len(built) == 1
    with pytest.raises(RequestError):  # a new model has to wait
        server.m_profile_save("main", {**spec, "model": "other"}, previous="main")
    del server._require_idle

    server.agent.session = Session("Strata", workspace=tmp_path)
    server.m_profile_save("main", {**spec, "model": "other", "context_window": None}, previous="main")
    saved = config.load_saved_config()
    assert saved["model"] == "other" and "context_window" not in saved
    assert built[-1] == "Strata" and server.agent.session.name == "Strata"
    with pytest.raises(RequestError):
        server.m_profile_save("renamed", spec, previous="main")


def test_main_settings_locked_by_flags(tmp_path, monkeypatch):
    from quark.server import Server

    monkeypatch.setenv("QUARK_CONTEXT_WINDOW", "8192")
    monkeypatch.delenv("QUARK_PROVIDER", raising=False)
    monkeypatch.delenv("QUARK_BASE_URL", raising=False)
    agent = make_agent(tmp_path)
    server = Server(argparse.Namespace(model="x"), io.StringIO(), build=lambda args: agent)
    server.start()
    assert server.m_profiles()["main"]["locked"] == ["model", "context_window"]
