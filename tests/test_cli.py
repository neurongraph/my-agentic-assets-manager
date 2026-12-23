from typer.testing import CliRunner
from maam.cli.app import app

runner = CliRunner()

def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "MAAM version: 0.1.0" in result.output

def test_doctor():
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "MAAM Doctor" in result.output
    assert "MAAM home" in result.output
    assert "healthy" in result.output

def test_help():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "MAAM" in result.output


def test_skills_available(tmp_path, monkeypatch):
    from maam.config.io import save_model
    from maam.config.models import AssetManifest, ProjectConfig
    from maam.catalog.manager import CatalogManager
    from maam.config.models import UserConfig

    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("MAAM_HOME", str(home))
    monkeypatch.chdir(project)

    asset_src = tmp_path / "sample-asset"
    asset_src.mkdir()
    save_model(asset_src / "ASSET.yaml", AssetManifest(
        name="sample-asset", kind="skill", version="0.1.0", description="a test skill"
    ))
    (asset_src / "SKILL.md").write_text("# Hello")
    CatalogManager(UserConfig()).add_local_asset(asset_src)

    result = runner.invoke(app, ["skills", "available", "--catalog"])
    assert result.exit_code == 0
    assert "catalog skills" in result.output
    assert "sample-asset" in result.output
    assert not (project / ".maam").exists()

    save_model(project / ".maam" / "project.yaml", ProjectConfig(local_assets=["sample-asset"]))
    result = runner.invoke(app, ["skills", "available"])
    assert result.exit_code == 0
    assert "maam project skills" in result.output
    assert "sample-asset" in result.output
    assert not (project / ".claude").exists()
