import json
from pathlib import Path

from typer.testing import CliRunner

from maam.cli.app import app
from maam.discovery import discover

runner = CliRunner()


def make_skill(root: Path, name: str, description: str = "does a thing", extra: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n{extra}---\n# {name}\n")
    return d


def ids(skills):
    return {(s.id, s.scope) for s in skills}


def test_claude_personal_and_project(tmp_path):
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    sub = repo / "pkg"
    (repo / ".git").mkdir(parents=True)
    sub.mkdir()
    make_skill(home / ".claude" / "skills", "personal-one")
    make_skill(repo / ".claude" / "skills", "root-skill")
    make_skill(sub / ".claude" / "skills", "pkg-skill")
    make_skill(tmp_path / ".claude" / "skills", "above-repo")

    found = ids(discover("claude", sub, home))
    assert ("personal-one", "personal") in found
    assert ("root-skill", "project") in found
    assert ("pkg-skill", "project") in found
    assert not any(i == "above-repo" for i, _ in found)


def test_claude_manual_only_flag(tmp_path):
    home = tmp_path / "home"
    make_skill(home / ".claude" / "skills", "quiet", extra="disable-model-invocation: true\n")
    (skill,) = discover("claude", tmp_path, home)
    assert "manual-only" in skill.notes


def test_claude_plugins_respect_enabled_and_scope(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "proj"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    cache = home / ".claude" / "plugins" / "cache"

    def plugin(name, scope, project_path=None):
        install = cache / name
        make_skill(install / "skills", "hello")
        entry = {"scope": scope, "installPath": str(install)}
        if project_path:
            entry["projectPath"] = str(project_path)
        return [entry]

    installed = {
        "on@mkt": plugin("on", "user"),
        "off@mkt": plugin("off", "user"),
        "mine@mkt": plugin("mine", "project", project),
        "theirs@mkt": plugin("theirs", "project", other),
    }
    (home / ".claude" / "plugins").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": installed})
    )
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"on@mkt": True, "off@mkt": False, "mine@mkt": True, "theirs@mkt": True}})
    )

    found = {s.id for s in discover("claude", project, home)}
    assert found == {"on:hello", "mine:hello"}


def test_opencode_sources_and_precedence(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "proj"
    project.mkdir()
    make_skill(home / ".config" / "opencode" / "skills", "shared", "global")
    make_skill(project / ".opencode" / "skills", "shared", "project")
    make_skill(project / ".claude" / "skills", "compat")
    make_skill(home / ".agents" / "skills", "agents-global")
    (project / ".opencode" / "skills" / "flat.md").write_text("---\ndescription: flat\n---\nbody")

    found = discover("opencode", project, home)
    by_scope = {(s.id, s.scope): s for s in found}
    assert ("compat", "project (.claude)") in by_scope
    assert ("agents-global", "global (.agents)") in by_scope
    assert ("flat", "project (.opencode)") in by_scope
    assert by_scope[("shared", "global (opencode)")].overridden
    assert not by_scope[("shared", "project (.opencode)")].overridden


def test_opencode_notes_for_hidden_or_undescribed(tmp_path):
    home = tmp_path / "home"
    skills = home / ".config" / "opencode" / "skills"
    make_skill(skills, "no-desc", description="")
    make_skill(skills, "hidden", extra="metadata:\n  opencode/autoinvoke: false\n")
    by_id = {s.id: s for s in discover("opencode", tmp_path, home)}
    assert "not advertised" in by_id["no-desc"].notes
    assert "manual-only" in by_id["hidden"].notes


def test_cli_skills_available(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "proj"
    project.mkdir()
    make_skill(project / ".claude" / "skills", "local-skill")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MAAM_HOME", str(tmp_path / "maam"))
    monkeypatch.chdir(project)

    result = runner.invoke(app, ["skills", "available", "--agent", "claude"])
    assert result.exit_code == 0
    assert "local-skill" in result.output
    assert "opencode:" not in result.output

    result = runner.invoke(app, ["skills", "available", "--agent", "nope"])
    assert result.exit_code == 1
    assert not (project / ".maam").exists()
