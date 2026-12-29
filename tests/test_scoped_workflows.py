import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review"))
sys.path.insert(0, str(ROOT / "publish"))

import repo_kind
import scoped_release


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, check=True, text=True, capture_output=True
    )
    return result.stdout.strip()


def package(root: Path, version: str) -> None:
    target = root / "sdk" / "unity-bridge"
    target.mkdir(parents=True)
    (target / "package.json").write_text(
        json.dumps({"name": "com.prpr.test", "version": version}), encoding="utf-8"
    )


class ReviewScopeTests(unittest.TestCase):
    def test_only_the_selected_package_is_discovered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"name": "wrong-root", "version": "1.0.0"}), encoding="utf-8"
            )
            package(root, "1.0.0")
            (root / "sdk" / "other").mkdir()
            (root / "sdk" / "other" / "Other.csproj").write_text("<Project/>", encoding="utf-8")

            kind = repo_kind.detect(str(root), "sdk/unity-bridge")
            self.assertEqual(kind.package_name, "com.prpr.test")
            self.assertTrue(
                Path(kind.package_root).is_relative_to(
                    (root / "sdk" / "unity-bridge").resolve()
                )
            )
            self.assertEqual(kind.solution, "")

    def test_scope_cannot_escape_the_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package(root, "1.0.0")
            for bad in ("../elsewhere", str(root), "missing"):
                with self.assertRaises(ValueError):
                    repo_kind.detect(str(root), bad)


class ScopedReleaseTests(unittest.TestCase):
    def make_release_repository(self) -> tuple[Path, Path, str]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        remote = base / "remote.git"
        work = base / "work"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(remote), str(work)], check=True, capture_output=True)
        git(work, "config", "user.name", "Test")
        git(work, "config", "user.email", "test@example.test")
        git(work, "checkout", "-B", "main")
        package(work, "0.0.9")
        (work / "package.json").write_text('{"name":"other"}', encoding="utf-8")
        git(work, "add", ".")
        git(work, "commit", "-m", "initial")
        git(work, "tag", "unity-bridge/v1.0.0")
        git(work, "push", "-u", "origin", "main", "--tags")
        return work, remote, "unity-bridge/v1.0.0"

    def test_writes_only_the_package_and_moves_only_its_tag(self) -> None:
        work, remote, tag = self.make_release_repository()
        old_tag = git(work, "rev-parse", f"refs/tags/{tag}")
        final = scoped_release.write_back(
            work.resolve(), (work / "sdk" / "unity-bridge").resolve(),
            "1.0.0", tag, "main",
        )
        self.assertNotEqual(final, old_tag)
        self.assertEqual(git(work, "rev-parse", f"refs/tags/{tag}"), final)
        self.assertEqual(git(work, "rev-parse", "origin/main"), final)
        manifest = json.loads(
            (work / "sdk" / "unity-bridge" / "package.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["version"], "1.0.0")
        self.assertEqual(
            git(work, "show", f"{final}:package.json"), '{"name":"other"}'
        )
        self.assertEqual(
            git(work, "diff-tree", "--no-commit-id", "--name-only", "-r", final),
            "sdk/unity-bridge/package.json",
        )

    def test_refuses_a_tag_for_another_package(self) -> None:
        work, _remote, _tag = self.make_release_repository()
        with self.assertRaises(scoped_release.ReleaseError):
            scoped_release.write_back(
                work.resolve(), (work / "sdk" / "unity-bridge").resolve(),
                "1.0.0", "host-sdk/v1.0.0", "main",
            )


if __name__ == "__main__":
    unittest.main()
