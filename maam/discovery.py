import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

AGENTS = ("claude", "opencode")
OPENCODE_MAX_DEPTH = 6


@dataclass
class DiscoveredSkill:
    agent: str
    id: str
    scope: str
    path: Path
    description: str = ""
    notes: str = ""
    overridden: bool = False


def read_frontmatter(path: Path) -> Dict[str, Any]:
    try:
        content = path.read_text()
    except OSError:
        return {}
    if not content.startswith("---"):
        return {}
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def find_git_root(start: Path) -> Optional[Path]:
    for candidate in [start, *start.parents]:
        if (candidate / ".git").exists():
            return candidate
    return None


def ancestors_far_to_near(start: Path, stop: Optional[Path] = None) -> List[Path]:
    """Directories from the farthest ancestor down to `start` (inclusive)."""
    chain = [start, *start.parents]
    if stop is not None and stop in chain:
        chain = chain[: chain.index(stop) + 1]
    return list(reversed(chain))


def _skill_dirs(source: Path, max_depth: int) -> List[Path]:
    """Directories under `source` containing SKILL.md (not searching inside a skill)."""
    found: List[Path] = []

    def walk(directory: Path, depth: int):
        if depth > max_depth:
            return
        try:
            children = sorted(directory.iterdir())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name == "node_modules":
                continue
            if not child.is_dir():
                continue
            if (child / "SKILL.md").is_file():
                found.append(child)
            else:
                walk(child, depth + 1)

    walk(source, 1)
    return found


def _mark_overridden(skills: List[DiscoveredSkill]) -> None:
    """`skills` is ordered lowest to highest precedence; the last one per id wins."""
    winner: Dict[str, DiscoveredSkill] = {}
    for skill in skills:
        if skill.id in winner:
            winner[skill.id].overridden = True
        winner[skill.id] = skill


def _manual_only(meta: Dict[str, Any], opencode: bool) -> bool:
    if meta.get("disable-model-invocation") is True:
        return True
    if opencode:
        metadata = meta.get("metadata")
        if isinstance(metadata, dict) and metadata.get("opencode/autoinvoke") is False:
            return True
    return False


def _read_skill(agent: str, skill_id: str, scope: str, md_path: Path) -> DiscoveredSkill:
    meta = read_frontmatter(md_path)
    opencode = agent == "opencode"
    description = str(meta.get("description") or "").strip()
    notes = []
    if _manual_only(meta, opencode):
        notes.append("manual-only")
    if opencode and not description:
        notes.append("not advertised (no description)")
    return DiscoveredSkill(
        agent=agent,
        id=skill_id,
        scope=scope,
        path=md_path.parent if md_path.name == "SKILL.md" else md_path,
        description=" ".join(description.split()),
        notes=", ".join(notes),
    )


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def discover_claude(cwd: Path, home: Path) -> List[DiscoveredSkill]:
    skills: List[DiscoveredSkill] = []
    git_root = find_git_root(cwd)

    # lowest -> highest precedence: project (far -> near), then personal
    project_dirs = ancestors_far_to_near(cwd, git_root) if git_root else [cwd]
    for directory in project_dirs:
        source = directory / ".claude" / "skills"
        if source == home / ".claude" / "skills" or not source.is_dir():
            continue
        for skill_dir in _skill_dirs(source, 1):
            meta = read_frontmatter(skill_dir / "SKILL.md")
            skill_id = str(meta.get("name") or skill_dir.name)
            skills.append(_read_skill("claude", skill_id, "project", skill_dir / "SKILL.md"))

    personal = home / ".claude" / "skills"
    if personal.is_dir():
        for skill_dir in _skill_dirs(personal, 1):
            if skill_dir.name == "synced":
                continue
            meta = read_frontmatter(skill_dir / "SKILL.md")
            skill_id = str(meta.get("name") or skill_dir.name)
            skills.append(_read_skill("claude", skill_id, "personal", skill_dir / "SKILL.md"))
        synced = personal / "synced"
        if synced.is_dir():
            for skill_dir in _skill_dirs(synced, 1):
                skills.append(_read_skill("claude", skill_dir.name, "claude.ai synced", skill_dir / "SKILL.md"))

    _mark_overridden(skills)
    skills.extend(_claude_plugin_skills(cwd, home, git_root))
    return skills


def _claude_plugin_skills(cwd: Path, home: Path, git_root: Optional[Path]) -> List[DiscoveredSkill]:
    claude_home = home / ".claude"
    enabled: Dict[str, bool] = {}
    settings_files = [claude_home / "settings.json"]
    project_root = git_root or cwd
    settings_files += [
        project_root / ".claude" / "settings.json",
        project_root / ".claude" / "settings.local.json",
    ]
    for settings_file in settings_files:
        plugins = _load_json(settings_file).get("enabledPlugins")
        if isinstance(plugins, dict):
            enabled.update({k: bool(v) for k, v in plugins.items()})

    installed = _load_json(claude_home / "plugins" / "installed_plugins.json").get("plugins", {})
    if not isinstance(installed, dict):
        return []

    cwd_lower = str(cwd).lower()
    results: List[DiscoveredSkill] = []
    for key, entries in sorted(installed.items()):
        if not enabled.get(key):
            continue
        plugin_name = key.split("@", 1)[0]
        for entry in entries if isinstance(entries, list) else []:
            scope = entry.get("scope", "user")
            project_path = entry.get("projectPath")
            if scope != "user":
                if not project_path:
                    continue
                pp = str(project_path).lower().rstrip("/")
                if not (cwd_lower == pp or cwd_lower.startswith(pp + "/")):
                    continue
            skills_dir = Path(entry.get("installPath", "")) / "skills"
            if not skills_dir.is_dir():
                continue
            for skill_dir in _skill_dirs(skills_dir, 1):
                skill = _read_skill(
                    "claude",
                    f"{plugin_name}:{skill_dir.name}",
                    "plugin",
                    skill_dir / "SKILL.md",
                )
                results.append(skill)
    return results


def _opencode_sources(cwd: Path, home: Path) -> List[tuple]:
    """(scope, directory) ordered lowest to highest precedence."""
    chain = ancestors_far_to_near(cwd)
    sources: List[tuple] = []
    seen = set()

    def add(scope: str, directory: Path):
        resolved = directory.resolve() if directory.exists() else directory
        if resolved in seen or not directory.is_dir():
            return
        seen.add(resolved)
        sources.append((scope, directory))

    add("global (.claude)", home / ".claude" / "skills")
    for directory in chain:
        add("project (.claude)", directory / ".claude" / "skills")
    add("global (.agents)", home / ".agents" / "skills")
    for directory in chain:
        add("project (.agents)", directory / ".agents" / "skills")
    add("global (opencode)", home / ".config" / "opencode" / "skills")
    for directory in chain:
        add("project (.opencode)", directory / ".opencode" / "skills")
    return sources


def discover_opencode(cwd: Path, home: Path) -> List[DiscoveredSkill]:
    skills: List[DiscoveredSkill] = []
    for scope, source in _opencode_sources(cwd, home):
        for md in sorted(p for p in source.glob("*.md") if p.is_file()):
            skills.append(_read_skill("opencode", md.stem, scope, md))
        for skill_dir in _skill_dirs(source, OPENCODE_MAX_DEPTH):
            skills.append(_read_skill("opencode", skill_dir.name, scope, skill_dir / "SKILL.md"))
    _mark_overridden(skills)
    return skills


def discover(agent: str, cwd: Path, home: Optional[Path] = None) -> List[DiscoveredSkill]:
    home = (home or Path.home()).resolve()
    cwd = cwd.resolve()
    if agent == "claude":
        return discover_claude(cwd, home)
    if agent == "opencode":
        return discover_opencode(cwd, home)
    raise ValueError(f"Unknown agent: {agent}")
