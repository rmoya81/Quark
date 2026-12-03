from quark.user_commands import command_roots, discover_commands, render_command


def test_command_roots_order(tmp_path):
    roots = command_roots(tmp_path / "workspace", tmp_path / "home" / ".quark")
    assert roots == [
        tmp_path / "home" / ".quark" / "commands",
        tmp_path / "workspace" / ".agents" / "commands",
        tmp_path / "workspace" / ".claude" / "commands",
        tmp_path / "workspace" / ".cursor" / "commands",
    ]


def test_discover_commands_reads_frontmatter_and_body(tmp_path):
    directory = tmp_path / ".claude" / "commands"
    directory.mkdir(parents=True)
    (directory / "review.md").write_text("---\ndescription: Review a diff\n---\nReview this: $ARGUMENTS\n")

    commands = discover_commands([directory])

    assert len(commands) == 1
    assert commands[0].name == "review"
    assert commands[0].description == "Review a diff"
    assert commands[0].body == "Review this: $ARGUMENTS"


def test_discover_commands_without_frontmatter(tmp_path):
    directory = tmp_path / "commands"
    directory.mkdir()
    (directory / "hello.md").write_text("Say hello to $1.")

    commands = discover_commands([directory])

    assert commands[0].description == ""
    assert commands[0].body == "Say hello to $1."


def test_discover_commands_namespaces_subdirectories(tmp_path):
    directory = tmp_path / "commands"
    (directory / "review").mkdir(parents=True)
    (directory / "review" / "security.md").write_text("Security review.")

    commands = discover_commands([directory])

    assert commands[0].name == "review:security"


def test_discover_commands_first_root_wins(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "go.md").write_text("From first.")
    (second / "go.md").write_text("From second.")

    commands = discover_commands([first, second])

    assert len(commands) == 1
    assert commands[0].body == "From first."


def test_discover_commands_skips_oversized_files(tmp_path):
    directory = tmp_path / "commands"
    directory.mkdir()
    (directory / "big.md").write_text("x" * (32 * 1024 + 1))

    assert discover_commands([directory]) == []


def test_discover_commands_ignores_non_markdown(tmp_path):
    directory = tmp_path / "commands"
    directory.mkdir()
    (directory / "notes.txt").write_text("not a command")

    assert discover_commands([directory]) == []


def test_discover_commands_tolerates_missing_root(tmp_path):
    assert discover_commands([tmp_path / "missing"]) == []


def test_render_command_substitutes_arguments():
    from quark.user_commands import UserCommand

    command = UserCommand(name="greet", description="", body="Hello $1, from $ARGUMENTS")

    assert render_command(command, "Ruben and friends") == "Hello Ruben, from Ruben and friends"


def test_render_command_handles_missing_positional_args():
    from quark.user_commands import UserCommand

    command = UserCommand(name="greet", description="", body="Hello $1 and $2")

    assert render_command(command, "Ruben") == "Hello Ruben and "


def test_render_command_respects_quotes():
    from quark.user_commands import UserCommand

    command = UserCommand(name="greet", description="", body="$1 / $2")

    assert render_command(command, '"a b" c') == "a b / c"


def test_render_command_without_placeholders_is_unchanged():
    from quark.user_commands import UserCommand

    command = UserCommand(name="status", description="", body="Report project status.")

    assert render_command(command, "anything") == "Report project status."
