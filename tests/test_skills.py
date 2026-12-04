import pytest

from quark import config
from quark.tools import default_registry
from quark.tools.skills import discover_skills, parse_frontmatter, skill_roots


def write_skill(root, folder, name="review", description="Review code changes", body="Steps."):
    directory = root / folder
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: \"{description}\"\n---\n{body}\n")
    return directory


def test_parse_frontmatter():
    assert parse_frontmatter("---\nname: a\ndescription: 'b: c'\n---\nbody") == {"name": "a", "description": "b: c"}
    assert parse_frontmatter("no frontmatter") == {}
    assert parse_frontmatter("---\nname: a\n") == {}


def test_discovery_order_and_validation(tmp_path):
    user_dir = tmp_path / "home"
    workspace = tmp_path / "ws"
    write_skill(user_dir / "skills", "review", description="from home")
    write_skill(workspace / "skills", "review", description="from workspace")
    write_skill(workspace / ".agents" / "skills", "deploy", name="deploy", description="Deploy it")
    bad = workspace / "skills" / "broken"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text("no frontmatter")

    skills = discover_skills(skill_roots(workspace, user_dir))

    # Project/user skills come first; Quark's own bundled skills (if any) trail behind them,
    # never shadowing a same-named project/user skill.
    assert [(s.name, s.description) for s in skills[:2]] == [("review", "from home"), ("deploy", "Deploy it")]


def test_skills_off_by_default_and_hidden_without_skills(tmp_path, monkeypatch):
    import quark.tools.skills as skills_module

    # Isolate from Quark's own bundled skills so "no skills anywhere" is actually empty.
    monkeypatch.setattr(skills_module, "BUNDLED_SKILLS_DIR", tmp_path / "no-such-bundled-dir")

    write_skill(tmp_path / "skills", "review")
    assert default_registry(workspace=tmp_path, user_dir=tmp_path / "home").get("load_skill") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert default_registry(workspace=empty, skills_mode="auto", user_dir=tmp_path / "home").get("load_skill") is None


def test_bundled_skills_are_available_in_any_workspace(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    registry = default_registry(workspace=empty, skills_mode="auto", user_dir=tmp_path / "home")

    assert "pruebas-concurrencia" in registry.get("load_skill").description


def test_load_skill_auto_reads_instructions_and_resources(tmp_path):
    directory = write_skill(tmp_path / "skills", "review", body="Check tests.")
    (directory / "checklist.md").write_text("- item")
    (tmp_path / "outside.txt").write_text("secret")
    registry = default_registry(workspace=tmp_path, skills_mode="auto", user_dir=tmp_path / "home")

    assert "review: Review code changes" in registry.get("load_skill").description
    assert "Check tests." in registry.execute("load_skill", {"name": "review"})
    assert registry.execute("load_skill", {"name": "review", "path": "checklist.md"}) == "- item"
    assert "outside the skill" in registry.execute("load_skill", {"name": "review", "path": "../../outside.txt"})
    assert "unknown skill" in registry.execute("load_skill", {"name": "nope"})


def test_load_skill_ask_rejects_without_a_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    write_skill(tmp_path / "skills", "review")
    registry = default_registry(workspace=tmp_path, skills_mode="ask", user_dir=tmp_path / "home")

    assert "rejected" in registry.execute("load_skill", {"name": "review"})


def test_long_descriptions_are_shortened(tmp_path):
    write_skill(tmp_path / "skills", "long", name="long", description="x" * 500)
    registry = default_registry(workspace=tmp_path, skills_mode="auto", user_dir=tmp_path / "home")

    assert "x" * 157 + "..." in registry.get("load_skill").description
    assert "x" * 158 not in registry.get("load_skill").description


def test_resolve_extension_mode(monkeypatch):
    monkeypatch.delenv("QUARK_SKILLS_MODE", raising=False)
    assert config.resolve_extension_mode("QUARK_SKILLS_MODE", "skills_mode") == "off"
    config.save_config({"skills_mode": "ask"})
    assert config.resolve_extension_mode("QUARK_SKILLS_MODE", "skills_mode") == "ask"
    monkeypatch.setenv("QUARK_SKILLS_MODE", "auto")
    assert config.resolve_extension_mode("QUARK_SKILLS_MODE", "skills_mode") == "auto"
    with pytest.raises(ValueError):
        config.resolve_extension_mode("QUARK_SKILLS_MODE", "skills_mode", "sometimes")
