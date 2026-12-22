from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .approval import ApprovalCallback, approve_all, stdin_approver
from .base import Tool
from .workspace import WorkspaceError, resolve_within

MAX_SKILLS = 24
MAX_DESCRIPTION_CHARS = 160
MAX_CATALOG_CHARS = 8 * 1024
MAX_SKILL_BYTES = 64 * 1024
MAX_RESOURCE_BYTES = 32 * 1024

SKILL_QUESTION = "Load skill?"


@dataclass
class Skill:
    name: str
    description: str
    directory: Path


BUNDLED_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


def skill_roots(workspace: Path, user_dir: Path) -> list[Path]:
    # User and project skills come first so one of them can override a bundled
    # skill of the same name (discover_skills keeps the first match per name).
    return [
        user_dir / "skills",
        workspace / "skills",
        workspace / ".agents" / "skills",
        BUNDLED_SKILLS_DIR,
    ]


def parse_frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between leading `---` fences. Enough for name and
    description without a YAML dependency."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key.startswith((" ", "\t")):
            fields[key.strip()] = value.strip().strip("'\"")
    return {}


def discover_skills(roots: list[Path]) -> list[Skill]:
    """Valid skills from `roots`, first match per name wins, at most MAX_SKILLS."""
    skills: dict[str, Skill] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for directory in sorted(p for p in root.iterdir() if p.is_dir()):
            manifest = directory / "SKILL.md"
            if not manifest.is_file() or manifest.stat().st_size > MAX_SKILL_BYTES:
                continue
            fields = parse_frontmatter(manifest.read_text(encoding="utf-8", errors="replace"))
            name, description = fields.get("name", ""), fields.get("description", "")
            if not name or not description or name in skills:
                continue
            skills[name] = Skill(name=name, description=description, directory=directory.resolve())
            if len(skills) >= MAX_SKILLS:
                return list(skills.values())
    return list(skills.values())


def _catalog(skills: list[Skill]) -> str:
    lines: list[str] = []
    size = 0
    for skill in skills:
        description = skill.description
        if len(description) > MAX_DESCRIPTION_CHARS:
            description = description[: MAX_DESCRIPTION_CHARS - 3] + "..."
        line = f"- {skill.name}: {description}"
        if size + len(line) > MAX_CATALOG_CHARS:
            break
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines)


class LoadSkillTool(Tool):
    name = "load_skill"
    approval_question = SKILL_QUESTION

    def permission_subject(self, arguments):
        return str(arguments.get("name") or "")
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill name."},
            "path": {"type": "string", "description": "A file bundled with the skill. Omit for its instructions."},
        },
        "required": ["name"],
    }

    def __init__(self, skills: list[Skill], confirm: ApprovalCallback | None = None):
        self.skills = {skill.name: skill for skill in skills}
        self.confirm = confirm if confirm is not None else stdin_approver(SKILL_QUESTION, "--skills-mode auto")
        self.description = (
            "Load a skill's instructions (or a file bundled with it) when the task matches it. "
            f"Available skills:\n{_catalog(skills)}"
        )

    def run(self, name: str, path: str = "") -> str:
        skill = self.skills.get(name)
        if skill is None:
            return f"Error: unknown skill '{name}'"

        try:
            target = resolve_within(skill.directory, path or "SKILL.md")
        except WorkspaceError:
            return f"Error: '{path}' is outside the skill '{name}'"
        if not target.is_file():
            return f"Error: skill '{name}' has no file '{path}'"
        limit = MAX_SKILL_BYTES if not path else MAX_RESOURCE_BYTES
        if target.stat().st_size > limit:
            return f"Error: '{path or 'SKILL.md'}' is larger than {limit // 1024}KB"

        detail = f"{name}/{path}" if path else name
        if not self.ask(detail):
            return f"Error: loading skill {detail} was rejected by the user"
        return target.read_text(encoding="utf-8", errors="replace")


def build_skill_tool(
    workspace: Path, user_dir: Path, mode: str, confirm: ApprovalCallback | None = None
) -> LoadSkillTool | None:
    if mode == "off":
        return None
    skills = discover_skills(skill_roots(workspace, user_dir))
    if not skills:
        return None
    return LoadSkillTool(skills, confirm=approve_all if mode == "auto" else confirm)
