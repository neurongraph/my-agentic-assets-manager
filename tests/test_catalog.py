import shutil
import subprocess
from pathlib import Path
import pytest

from maam.catalog.manager import CatalogManager
from maam.config.io import save_model
from maam.config.models import AssetKind, AssetManifest, RegistryConfig, UserConfig


@pytest.fixture
def mock_home(tmp_path):
    home = tmp_path / ".maam"
    home.mkdir()
    return home


@pytest.fixture
def catalog_manager(mock_home, monkeypatch):
    monkeypatch.setenv("MAAM_HOME", str(mock_home))
    user_config = UserConfig()
    return CatalogManager(user_config)


def test_add_local_asset(catalog_manager, tmp_path):
    asset_src = tmp_path / "my-skill"
    asset_src.mkdir()
    manifest = AssetManifest(
        name="my-skill", kind="skill", version="1.0.0", description="test skill"
    )
    save_model(asset_src / "ASSET.yaml", manifest)

    catalog_manager.add_local_asset(asset_src)

    # Verify it exists in local registry
    resolved = catalog_manager.resolve_asset("skill", "my-skill")
    assert resolved is not None
    assert resolved[0] == "local"
    assert resolved[2].version == "1.0.0"


def test_add_msm_skill(catalog_manager, tmp_path):
    skill_src = tmp_path / "msm-skill"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text(
        "---\nname: msm\ndescription: old\n---\n# Legacy"
    )

    catalog_manager.add_local_asset(skill_src)

    resolved = catalog_manager.resolve_asset("skill", "msm")
    assert resolved is not None
    assert resolved[2].description == "old"
    assert (resolved[1] / "ASSET.yaml").exists()


def test_precedence(mock_home, monkeypatch, tmp_path):
    monkeypatch.setenv("MAAM_HOME", str(mock_home))

    # Setup remote registry
    remote_path = mock_home / "registries" / "remote1"
    remote_asset = remote_path / "assets" / "skills" / "shared-skill"
    remote_asset.mkdir(parents=True)
    save_model(
        remote_asset / "ASSET.yaml",
        AssetManifest(
            name="shared-skill", kind="skill", version="remote", description="rem"
        ),
    )

    # Setup local registry
    local_path = mock_home / "registry" / "assets" / "skills" / "shared-skill"
    local_path.mkdir(parents=True)
    save_model(
        local_path / "ASSET.yaml",
        AssetManifest(
            name="shared-skill", kind="skill", version="local", description="loc"
        ),
    )

    user_config = UserConfig(registries={"remote1": {"url": "http://fake"}})
    manager = CatalogManager(user_config)

    resolved = manager.resolve_asset("skill", "shared-skill")
    assert resolved[0] == "local"
    assert resolved[2].version == "local"


def test_remove_asset(catalog_manager, tmp_path):
    asset_src = tmp_path / "to-remove"
    asset_src.mkdir()
    save_model(
        asset_src / "ASSET.yaml",
        AssetManifest(name="to-remove", kind="agent", version="1.0", description="rem"),
    )

    catalog_manager.add_local_asset(asset_src)
    assert catalog_manager.resolve_asset("agent", "to-remove") is not None

    catalog_manager.remove_local_asset("agent", "to-remove")
    assert catalog_manager.resolve_asset("agent", "to-remove") is None


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def remote_repo(tmp_path):
    repo = tmp_path / "remote"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    (repo / "skills" / "one").mkdir(parents=True)
    (repo / "skills" / "one" / "SKILL.md").write_text("one")
    (repo / "test").mkdir()
    (repo / "test" / "test_a.py").write_text("x")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _commit_file(repo, relpath, content):
    path = repo / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", f"add {relpath}")


def _manager(remote_repo, monkeypatch, mock_home):
    monkeypatch.setenv("MAAM_HOME", str(mock_home))
    config = UserConfig(
        managed_kinds=["skill", "agent"],
        registries={"reg": RegistryConfig(url=f"file://{remote_repo}")},
    )
    return CatalogManager(config)


def test_update_registries_clones_lean_and_sparse(remote_repo, mock_home, monkeypatch):
    manager = _manager(remote_repo, monkeypatch, mock_home)

    assert manager.update_registries() == {"reg": None}

    reg = mock_home / "registries" / "reg"
    assert (reg / "skills" / "one" / "SKILL.md").exists()
    assert not (reg / "test").exists()
    assert manager._is_lean_clone(reg)


def test_update_registries_fetches_new_commits(remote_repo, mock_home, monkeypatch):
    manager = _manager(remote_repo, monkeypatch, mock_home)
    manager.update_registries()

    _commit_file(remote_repo, "skills/two/SKILL.md", "two")
    _commit_file(remote_repo, "test/test_b.py", "y")

    assert manager.update_registries() == {"reg": None}

    reg = mock_home / "registries" / "reg"
    assert (reg / "skills" / "two" / "SKILL.md").exists()
    assert not (reg / "test").exists()
    count = subprocess.run(
        ["git", "-C", str(reg), "rev-list", "--count", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert count == "1"


def test_update_registries_survives_force_push(remote_repo, mock_home, monkeypatch):
    manager = _manager(remote_repo, monkeypatch, mock_home)
    manager.update_registries()

    _git(remote_repo, "commit", "-q", "--amend", "-m", "rewritten")
    _commit_file(remote_repo, "skills/three/SKILL.md", "three")

    assert manager.update_registries() == {"reg": None}
    assert (mock_home / "registries" / "reg" / "skills" / "three").exists()


def test_update_registries_slims_full_clone(remote_repo, mock_home, monkeypatch):
    manager = _manager(remote_repo, monkeypatch, mock_home)
    reg = mock_home / "registries" / "reg"
    reg.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "-q", f"file://{remote_repo}", str(reg)], check=True
    )
    (reg / ".DS_Store").write_text("untracked noise")
    assert not manager._is_lean_clone(reg)

    assert manager.update_registries() == {"reg": None}

    assert manager._is_lean_clone(reg)
    assert not (reg / "test").exists()
    assert (reg / "skills" / "one" / "SKILL.md").exists()
    assert not list(reg.parent.glob(".reg.*"))


def test_update_registries_keeps_full_clone_with_tracked_changes(
    remote_repo, mock_home, monkeypatch
):
    manager = _manager(remote_repo, monkeypatch, mock_home)
    reg = mock_home / "registries" / "reg"
    reg.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "-q", f"file://{remote_repo}", str(reg)], check=True
    )
    (reg / "skills" / "one" / "SKILL.md").write_text("locally edited")

    results = manager.update_registries()

    assert "local changes" in results["reg"]
    assert (reg / "skills" / "one" / "SKILL.md").read_text() == "locally edited"


def test_update_registries_reports_clone_failure(tmp_path, mock_home, monkeypatch):
    manager = _manager(tmp_path / "does-not-exist", monkeypatch, mock_home)

    results = manager.update_registries()

    assert results["reg"] and "clone failed" in results["reg"]
    assert not (mock_home / "registries" / "reg").exists()
