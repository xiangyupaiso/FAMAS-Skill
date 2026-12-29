"""Unit and negative tests for agentskills.io metadata, PEP 621 packaging, and plugin manifests."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import validate  # noqa: E402


def _copy_repo(dst: Path) -> Path:
    repo_copy = dst / "FAMAS-Skill"
    shutil.copytree(
        ROOT,
        repo_copy,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.egg-info", "build", "dist", ".venv"),
    )
    return repo_copy


class TestPackagingAndManifests(unittest.TestCase):
    def test_pyproject_metadata_and_scripts(self) -> None:
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        proj = data["project"]
        self.assertEqual(proj["name"], "famas-skill")
        self.assertEqual(proj["version"], "2.0.0")
        self.assertEqual(proj["requires-python"], ">=3.10")
        self.assertTrue(any(d.lower().startswith("pyyaml") for d in proj["dependencies"]))
        self.assertEqual(proj["scripts"]["famas-validate"], "tools.validate:main")
        self.assertEqual(proj["scripts"]["famas-check-report"], "tools.check_report:main")

    def test_plugin_and_marketplace_manifests(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "famas")
        self.assertEqual(plugin["version"], "2.0.0")
        self.assertEqual(plugin["license"], "MIT")
        self.assertEqual(plugin["skills"], "./")

        marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(marketplace["metadata"]["version"], "2.0.0")
        famas_plugins = [p for p in marketplace["plugins"] if p.get("name") == "famas"]
        self.assertEqual(len(famas_plugins), 1)
        self.assertEqual(famas_plugins[0]["version"], "2.0.0")
        self.assertEqual(famas_plugins[0]["license"], "MIT")
        self.assertEqual(famas_plugins[0]["source"], "./")
        self.assertIn("./", famas_plugins[0]["skills"])

    def test_no_legacy_platform_dirs(self) -> None:
        for dead in (".claude", ".trae", ".agents"):
            self.assertFalse((ROOT / dead).exists(), f"Forbidden legacy dir exists: {dead}")

    def test_skill_frontmatters_follow_agentskills_spec(self) -> None:
        import yaml

        for rel_path in ("SKILL.md", "core/SKILL.md"):
            with self.subTest(path=rel_path):
                fm, err = validate.parse_frontmatter(ROOT / rel_path, yaml)
                self.assertIsNone(err)
                assert fm is not None
                self.assertTrue(set(fm.keys()) <= validate.AGENTSKILLS_ALLOWED_TOP_KEYS)
                self.assertEqual(fm["name"], "famas")
                self.assertEqual(fm["license"], "MIT")
                self.assertTrue(isinstance(fm["compatibility"], str) and 0 < len(fm["compatibility"]) <= 500)
                self.assertEqual(fm["metadata"]["version"], "2.0.0")

    def test_validate_and_check_report_support_root_from_other_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as other_cwd:
            proc_v = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "validate.py"), "--root", str(ROOT), "--strict"],
                cwd=other_cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_v.returncode, 0, f"{proc_v.stdout}\n{proc_v.stderr}")

            proc_c = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "check_report.py"), "--root", str(ROOT), "--strict"],
                cwd=other_cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_c.returncode, 0, f"{proc_c.stdout}\n{proc_c.stderr}")


class TestNegativeValidationCases(unittest.TestCase):
    def _run_validate_strict(self, repo_dir: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "validate.py"), "--root", str(repo_dir), "--strict"],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_license_in_root_skill_fails_with_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _copy_repo(Path(tmp))
            skill = repo / "SKILL.md"
            skill.write_text(
                skill.read_text(encoding="utf-8").replace('license: "MIT"\n', ""),
                encoding="utf-8",
            )
            proc = self._run_validate_strict(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("license", proc.stdout)

    def test_non_standard_top_level_key_in_root_skill_fails_with_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _copy_repo(Path(tmp))
            skill = repo / "SKILL.md"
            skill.write_text(
                skill.read_text(encoding="utf-8").replace('license: "MIT"\n', 'license: "MIT"\nversion: "2.0.0"\n'),
                encoding="utf-8",
            )
            proc = self._run_validate_strict(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("agentskills.io", proc.stdout)

    def test_mismatched_plugin_manifest_version_fails_with_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _copy_repo(Path(tmp))
            plugin_path = repo / ".claude-plugin" / "plugin.json"
            plugin_path.write_text(
                plugin_path.read_text(encoding="utf-8").replace('"2.0.0"', '"1.9.9"'),
                encoding="utf-8",
            )
            proc = self._run_validate_strict(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("plugin.json", proc.stdout)

    def test_mismatched_pyproject_version_fails_with_code_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _copy_repo(Path(tmp))
            pp = repo / "pyproject.toml"
            pp.write_text(
                pp.read_text(encoding="utf-8").replace('version = "2.0.0"', 'version = "2.0.1"'),
                encoding="utf-8",
            )
            proc = self._run_validate_strict(repo)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("pyproject.toml", proc.stdout)


if __name__ == "__main__":
    unittest.main()
