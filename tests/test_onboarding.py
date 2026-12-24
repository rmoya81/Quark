import httpx

from quark import config, onboarding


def _fake_input(answers: list[str]):
    it = iter(answers)

    def _input(prompt: str = "") -> str:
        return next(it)

    return _input


def test_onboarding_anthropic_with_key(monkeypatch):
    # provider=1 (anthropic), api key entered, model default, workspace default,
    # tool_mode=3 (progressive), allow_shell=no
    answers = ["1", "sk-ant-test", "", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    result = onboarding.run_onboarding()

    assert result["provider"] == "anthropic"
    assert result["model"] == "claude-sonnet-5-5"
    assert result["workspace"] == "."
    assert result["tool_mode"] == "progressive"
    assert result["allow_shell"] is False
    assert "api_key" not in result  # never persisted in the JSON config

    saved = config.load_saved_config()
    assert saved == result

    env_content = config.GLOBAL_ENV_PATH.read_text()
    assert "ANTHROPIC_API_KEY=sk-ant-test" in env_content


def test_onboarding_anthropic_key_already_in_env_skips_prompt(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-already-set")
    # provider=1, (no key prompt expected), model, workspace, tool_mode, allow_shell
    answers = ["1", "", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))

    onboarding.run_onboarding()

    # the global .env should NOT have been created/written to
    assert not config.GLOBAL_ENV_PATH.is_file()


def test_onboarding_gemini_with_key(monkeypatch):
    # provider=4 (gemini), api key entered, model default, workspace default,
    # tool_mode=3 (progressive), allow_shell=no
    answers = ["4", "g-test-key", "", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    result = onboarding.run_onboarding()

    assert result["provider"] == "gemini"
    assert result["model"] == "gemini-2.5-flash"
    env_content = config.GLOBAL_ENV_PATH.read_text()
    assert "GEMINI_API_KEY=g-test-key" in env_content


def test_onboarding_openrouter_with_key(monkeypatch):
    answers = ["5", "or-test-key", "", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    result = onboarding.run_onboarding()

    assert result["provider"] == "openrouter"
    assert result["model"] == "openai/gpt-4o-mini"
    env_content = config.GLOBAL_ENV_PATH.read_text()
    assert "OPENROUTER_API_KEY=or-test-key" in env_content


def test_onboarding_newer_providers_with_key(monkeypatch):
    # choices 6-12: mistral, groq, xai, deepseek, fireworks, together, cerebras
    for choice, (name, _) in onboarding.PROVIDER_CHOICES.items():
        if int(choice) < 6 or name == "chatgpt":  # chatgpt signs in instead (test below)
            continue
        env_var = config.API_KEY_ENV_VARS[name]
        answers = [choice, f"{name}-test-key", "", ".", "3", "n"]
        monkeypatch.setattr("builtins.input", _fake_input(answers))
        monkeypatch.delenv(env_var, raising=False)

        result = onboarding.run_onboarding()

        assert result["provider"] == name
        assert result["model"] == config.DEFAULT_MODELS[name]
        env_content = config.GLOBAL_ENV_PATH.read_text()
        assert f"{env_var}={name}-test-key" in env_content
        config.GLOBAL_ENV_PATH.unlink()


def test_onboarding_chatgpt_plan_signs_in_and_picks_a_model(monkeypatch):
    from quark import chatgpt_auth
    from quark.providers.chatgpt import ChatGPTPlanProvider

    choice = next(k for k, (name, _) in onboarding.PROVIDER_CHOICES.items() if name == "chatgpt")
    logins = []
    monkeypatch.setattr(chatgpt_auth, "status", lambda store=None: {"signed_in": False})
    monkeypatch.setattr(chatgpt_auth, "login", lambda **kw: logins.append(kw) or {"email": "a@b.c"})
    monkeypatch.setattr(ChatGPTPlanProvider, "list_models", lambda self: [{"id": "m-big"}, {"id": "m-small"}])
    monkeypatch.setattr("builtins.input", _fake_input([choice, "2", ".", "3", "n"]))

    result = onboarding.run_onboarding()

    assert logins and result["provider"] == "chatgpt" and result["model"] == "m-small"
    assert not config.GLOBAL_ENV_PATH.exists() or "chatgpt" not in config.GLOBAL_ENV_PATH.read_text().lower()


def test_onboarding_ollama_with_detected_models(monkeypatch):
    def fake_get(url, timeout=None):
        assert url.endswith("/api/tags")

        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"models": [{"name": "llama3.2:latest"}, {"name": "qwen3.5-coder"}]}

        return FakeResponse()

    monkeypatch.setattr(httpx, "get", fake_get)

    # provider=3 (ollama), base url default, pick model #2, workspace, tool_mode, allow_shell
    answers = ["3", "", "2", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))

    result = onboarding.run_onboarding()

    assert result["provider"] == "ollama"
    assert result["model"] == "qwen3.5-coder"
    assert result["base_url"] == "http://localhost:11434/v1"
    assert not config.GLOBAL_ENV_PATH.is_file()  # ollama never needs a key


def test_onboarding_ollama_no_server_falls_back_to_manual_model(monkeypatch):
    def fake_get(url, timeout=None):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", fake_get)

    # provider=3, base url default, manual model name, workspace, tool_mode, allow_shell
    answers = ["3", "", "mistral-nemo", ".", "3", "n"]
    monkeypatch.setattr("builtins.input", _fake_input(answers))

    result = onboarding.run_onboarding()

    assert result["model"] == "mistral-nemo"


def test_detect_ollama_models_returns_empty_list_on_failure(monkeypatch):
    def fake_get(url, timeout=None):
        raise httpx.ConnectError("nope")

    monkeypatch.setattr(httpx, "get", fake_get)

    assert onboarding.detect_ollama_models("http://localhost:11434/v1") == []


def test_detect_ollama_models_strips_v1_suffix_for_native_api(monkeypatch):
    captured = {}

    def fake_get(url, timeout=None):
        captured["url"] = url

        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return {"models": []}

        return FakeResponse()

    monkeypatch.setattr(httpx, "get", fake_get)
    onboarding.detect_ollama_models("http://localhost:11434/v1")

    assert captured["url"] == "http://localhost:11434/api/tags"
