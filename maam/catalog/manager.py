import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from maam.catalog.skills import import_msm_skill, is_msm_skill, synthesize_manifest
from maam.config.io import load_model, load_yaml, save_yaml
from maam.config.models import (
    AssetDeployment,
    AssetKind,
    AssetManifest,
    DeploymentMode,
    RegistryConfig,
    UserConfig,
)
from maam.config.paths import get_local_registry_path, get_maam_home


class CatalogManager:
    def __init__(self, user_config: UserConfig):
        self.user_config = user_config
        self.local_path = get_local_registry_path()
        self.registries_path = get_maam_home() / "registries"

    def get_asset_sources(self) -> List[Tuple[str, Path]]:
        sources = []
        if self.local_path.exists():
            sources.append(("local", self.local_path))

        remote_names = sorted(self.user_config.registries.keys())
        for name in remote_names:
            sources.append((name, self.registries_path / name))

        return sources

    def list_assets(
        self,
    ) -> Dict[Tuple[AssetKind, str], List[Tuple[str, Path, AssetManifest]]]:
        assets = {}
        for reg_name, reg_path in self.get_asset_sources():
            if not reg_path.exists():
                continue

            assets_root = reg_path / "assets"
            if assets_root.exists():
                self._discover_in_root(reg_name, assets_root, assets)

            # Legacy layouts typically only have skills or agents
            for kind_name in ["skills", "agents"]:
                kind_path = reg_path / kind_name
                if kind_path.exists() and kind_path != assets_root:
                    self._discover_legacy_in_kind_dir(reg_name, kind_path, assets)

            self._discover_legacy_at_root(reg_name, reg_path, assets)

        return assets

    def _discover_in_root(self, reg_name: str, root: Path, assets: Dict):
        for kind_dir in root.iterdir():
            if not kind_dir.is_dir():
                continue

            kind_str = kind_dir.name.rstrip("s")
            kind = (
                kind_str
                if kind_str in self.user_config.managed_kinds
                else kind_dir.name
            )

            if kind not in self.user_config.managed_kinds:
                continue

            for item in kind_dir.iterdir():
                if item.is_dir():
                    manifest_path = item / "ASSET.yaml"
                    if manifest_path.exists():
                        try:
                            manifest = load_model(AssetManifest, manifest_path)
                            self._add_to_assets(assets, reg_name, item, manifest)
                        except Exception:
                            continue
                    elif (item / "SKILL.md").exists():
                        manifest = synthesize_manifest(item)
                        manifest.kind = kind  # Force kind based on folder for legacy
                        self._add_to_assets(assets, reg_name, item, manifest)
                elif (
                    item.is_file() and item.suffix == ".md" and item.name != "README.md"
                ):
                    # File-based asset (common for agents)
                    manifest = AssetManifest(
                        name=item.stem,
                        kind=kind,
                        version="0.1.0",
                        description=f"{kind.capitalize()}: {item.stem}",
                        deployment=AssetDeployment(
                            strategy=DeploymentMode.COPY
                            if kind == "agent"
                            else DeploymentMode.SYMLINK
                        ),
                    )
                    self._add_to_assets(assets, reg_name, item, manifest)

    def _discover_legacy_in_kind_dir(self, reg_name: str, kind_dir: Path, assets: Dict):
        kind_str = kind_dir.name.rstrip("s")
        kind = kind_str if kind_str in self.user_config.managed_kinds else "skill"

        for item in kind_dir.iterdir():
            if item.is_dir():
                if (item / "SKILL.md").exists() and not (item / "ASSET.yaml").exists():
                    manifest = synthesize_manifest(item)
                    manifest.kind = kind
                    self._add_to_assets(assets, reg_name, item, manifest)
            elif item.is_file() and item.suffix == ".md" and item.name != "README.md":
                # File-based asset
                manifest = AssetManifest(
                    name=item.stem,
                    kind=kind,
                    version="0.1.0",
                    description=f"{kind.capitalize()}: {item.stem}",
                    deployment=AssetDeployment(
                        strategy=DeploymentMode.COPY
                        if kind == "agent"
                        else DeploymentMode.SYMLINK
                    ),
                )
                self._add_to_assets(assets, reg_name, item, manifest)

    def _discover_legacy_at_root(self, reg_name: str, root: Path, assets: Dict):
        skip = {
            "assets",
            "skills",
            "agents",
            "registries",
            "registry",
            "profiles",
            "tests",
            "docs",
        }
        for asset_dir in root.iterdir():
            if (
                not asset_dir.is_dir()
                or asset_dir.name in skip
                or asset_dir.name.startswith(".")
            ):
                continue
            if (asset_dir / "SKILL.md").exists() and not (
                asset_dir / "ASSET.yaml"
            ).exists():
                manifest = synthesize_manifest(asset_dir)
                # Ensure default legacy kind is allowed
                if manifest.kind not in self.user_config.managed_kinds:
                    if "skill" in self.user_config.managed_kinds:
                        manifest.kind = "skill"
                    else:
                        continue
                self._add_to_assets(assets, reg_name, asset_dir, manifest)

    def _add_to_assets(
        self, assets: Dict, reg_name: str, path: Path, manifest: AssetManifest
    ):
        if manifest.kind not in self.user_config.managed_kinds:
            return

        key = (manifest.kind, manifest.name)
        if key not in assets:
            assets[key] = []
        assets[key].append((reg_name, path, manifest))

    def resolve_asset(
        self, kind: AssetKind, name: str
    ) -> Optional[Tuple[str, Path, AssetManifest]]:
        all_assets = self.list_assets()
        matches = all_assets.get((kind, name))
        if matches:
            return matches[0]
        return None

    def add_local_asset(self, source_path: Path) -> AssetManifest:
        if is_msm_skill(source_path):
            return import_msm_skill(source_path, self.local_path / "assets")

        manifest_path = source_path / "ASSET.yaml"
        if manifest_path.exists():
            manifest = load_model(AssetManifest, manifest_path)
        elif (source_path / "SKILL.md").exists():
            manifest = synthesize_manifest(source_path)
        else:
            # Fallback: assume name from folder, default kind 'skill'
            manifest = AssetManifest(
                name=source_path.name,
                kind="skill",
                version="0.1.0",
                description=f"Local asset from {source_path.name}",
            )

        target_dir = self.local_path / "assets" / f"{manifest.kind}s" / manifest.name

        if target_dir.exists():
            shutil.rmtree(target_dir)

        target_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_path, target_dir, symlinks=True)

        return manifest

    def remove_local_asset(self, kind: AssetKind, name: str) -> bool:
        paths = [
            self.local_path / "assets" / f"{kind}s" / name,
            self.local_path / "assets" / kind / name,
            self.local_path / f"{kind}s" / name,
            self.local_path / kind / name,
        ]
        for p in paths:
            if p.exists():
                shutil.rmtree(p)
                return True
        return False

    def _git(self, args: List[str], cwd: Optional[Path] = None):
        cmd = ["git"] + (["-C", str(cwd)] if cwd else []) + args
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    @staticmethod
    def _git_error(result, action: str) -> str:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        return f"{action} failed: {detail[-1] if detail else 'unknown error'}"

    def _sparse_patterns(self) -> List[str]:
        # Fetch 'assets/', and plural/singular forms of each managed kind
        patterns = ["assets"]
        for kind in self.user_config.managed_kinds:
            patterns.append(kind)
            if not kind.endswith("s"):
                patterns.append(f"{kind}s")
        return patterns

    def _clone_registry(
        self, config: RegistryConfig, dest: Path, patterns: List[str]
    ) -> Optional[str]:
        clone_cmd = [
            "clone",
            "-q",
            "--depth",
            "1",
            "--filter=blob:none",
            "--sparse",
        ]
        if config.branch:
            clone_cmd += ["-b", config.branch]
        clone_cmd += [config.url, str(dest)]

        result = self._git(clone_cmd)
        if result.returncode != 0:
            return self._git_error(result, "clone")

        result = self._git(["sparse-checkout", "set"] + patterns, cwd=dest)
        if result.returncode != 0:
            return self._git_error(result, "sparse-checkout")
        return None

    def _is_lean_clone(self, reg_dir: Path) -> bool:
        result = self._git(["config", "--get", "remote.origin.promisor"], cwd=reg_dir)
        return result.returncode == 0 and result.stdout.strip() == "true"

    def _has_tracked_changes(self, reg_dir: Path) -> bool:
        result = self._git(["status", "--porcelain", "--untracked-files=no"], cwd=reg_dir)
        return result.returncode != 0 or bool(result.stdout.strip())

    def _reclone_registry(
        self, config: RegistryConfig, reg_dir: Path, patterns: List[str]
    ) -> Optional[str]:
        """Replace a heavy (full or non-partial) clone with a lean one.

        The fresh clone is built beside the old one and swapped in only on
        success, so a failed attempt never destroys a working registry.
        """
        if not config.branch:
            result = self._git(["symbolic-ref", "--short", "HEAD"], cwd=reg_dir)
            if result.returncode == 0 and result.stdout.strip():
                config = config.model_copy(update={"branch": result.stdout.strip()})

        fresh = reg_dir.with_name(f".{reg_dir.name}.new")
        old = reg_dir.with_name(f".{reg_dir.name}.old")
        for leftover in (fresh, old):
            if leftover.exists():
                shutil.rmtree(leftover)

        error = self._clone_registry(config, fresh, patterns)
        if error:
            shutil.rmtree(fresh, ignore_errors=True)
            return error

        reg_dir.rename(old)
        fresh.rename(reg_dir)
        shutil.rmtree(old, ignore_errors=True)
        return None

    def _refresh_registry(
        self, config: RegistryConfig, reg_dir: Path, patterns: List[str]
    ) -> Optional[str]:
        result = self._git(["sparse-checkout", "set"] + patterns, cwd=reg_dir)
        if result.returncode != 0:
            return self._git_error(result, "sparse-checkout")

        branch = config.branch
        if not branch:
            result = self._git(["symbolic-ref", "--short", "HEAD"], cwd=reg_dir)
            if result.returncode != 0 or not result.stdout.strip():
                return self._git_error(result, "resolving current branch")
            branch = result.stdout.strip()

        result = self._git(
            [
                "fetch",
                "-q",
                "--depth",
                "1",
                "--filter=blob:none",
                "origin",
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
            ],
            cwd=reg_dir,
        )
        if result.returncode != 0:
            return self._git_error(result, "fetch")

        result = self._git(["reset", "-q", "--hard", f"origin/{branch}"], cwd=reg_dir)
        if result.returncode != 0:
            return self._git_error(result, "reset")
        return None

    def update_registries(self) -> Dict[str, Optional[str]]:
        """Clone or refresh every configured registry.

        Returns a mapping of registry name to an error message, or None on
        success. Existing registries that are not lean (shallow, blob-less,
        sparse) clones are rebuilt as lean clones.
        """
        self.registries_path.mkdir(parents=True, exist_ok=True)
        patterns = self._sparse_patterns()
        results: Dict[str, Optional[str]] = {}

        for name, config in self.user_config.registries.items():
            reg_dir = self.registries_path / name

            if not reg_dir.exists():
                error = self._clone_registry(config, reg_dir, patterns)
                if error:
                    shutil.rmtree(reg_dir, ignore_errors=True)
            elif self._is_lean_clone(reg_dir):
                error = self._refresh_registry(config, reg_dir, patterns)
            elif self._has_tracked_changes(reg_dir):
                error = "not slimmed: registry has local changes to tracked files"
            else:
                error = self._reclone_registry(config, reg_dir, patterns)

            results[name] = error

        return results
