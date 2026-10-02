from quark import cli, config


def test_maybe_run_onboarding_skipped_when_config_already_saved(monkeypatch):
    config.save_config({"provider": "anthropic"})
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")

    assert called == []


def test_maybe_run_onboarding_skipped_without_a_tty(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")
    cli._maybe_run_onboarding(None)
    cli._maybe_run_onboarding("tui")

    assert called == []


def test_maybe_run_onboarding_skipped_for_sessions_command(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("sessions")

    assert called == []


def test_maybe_run_onboarding_triggers_once_on_first_chat(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    cli._maybe_run_onboarding("chat")

    assert called == [True]


def test_run_init_calls_onboarding(monkeypatch):
    called = []
    monkeypatch.setattr("quark.onboarding.run_onboarding", lambda: called.append(True))

    exit_code = cli.run_init()

    assert exit_code == 0
    assert called == [True]


def test_init_subcommand_parses():
    parser = cli.build_parser()
    args = parser.parse_args(["init"])
    assert args.command == "init"


def test_plan_flag_parses():
    from quark.cli import build_parser

    assert build_parser().parse_args(["--plan", "chat", "hi"]).plan is True
    assert build_parser().parse_args(["chat"]).plan is False
