#!/usr/bin/env python3
"""Version write-back for a release restricted to one package directory.

The legacy publisher owns the whole repository, including its version files and
tags.  A scoped release may only change files below its package directory and
may only move its own release tag.  This module deliberately does not build a
package or talk to a registry: the existing publish workflow keeps doing that.
It only makes the Git write-back (and its retry states) explicit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Set


class ReleaseError(RuntimeError):
    pass


def run(*args: str, cwd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=False
    )
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ReleaseError(f"git {' '.join(args)} failed: {detail}")
    return result


def normalize_scope(root: Path, scope: str) -> Path:
    if not scope or "\\" in scope or scope.startswith("/"):
        raise ReleaseError("scope-path must be a non-empty repository-relative directory")
    relative = Path(scope)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ReleaseError("scope-path must not be absolute or contain '..'")
    target = (root / relative).resolve()
    resolved_root = root.resolve()
    if target == resolved_root or resolved_root not in target.parents:
        raise ReleaseError("scope-path resolves outside the repository")
    if not target.is_dir():
        raise ReleaseError(f"scope-path {scope!r} is not a directory")
    return target


def package_version(package_root: Path) -> str:
    try:
        data = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError(f"cannot read package.json: {exc}") from exc
    version = data.get("version")
    if not isinstance(version, str) or not version:
        raise ReleaseError("package.json has no version")
    return version


def _inside(root: Path, scope: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if path != scope and scope not in path.parents:
        raise ReleaseError(f"path {relative!r} is outside {scope.relative_to(root)}")
    return path


def _replace_package_version(path: Path, version: str) -> None:
    original = path.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'("version"\s*:\s*)"[^"]*"', rf'\g<1>"{version}"', original, count=1
    )
    if count != 1:
        raise ReleaseError(f"{path} has no version field")
    try:
        json.loads(updated)
    except ValueError as exc:
        raise ReleaseError(f"version replacement made {path} invalid JSON: {exc}") from exc
    path.write_text(updated, encoding="utf-8")


def _replace_readme_version(
    path: Path, package_name: str, version: str, tag: str
) -> None:
    if not path.is_file():
        return
    script = Path(__file__).with_name("update_readme_version.sh")
    env = os.environ.copy()
    env.update(
        PACKAGE_NAME=package_name,
        NEW_VERSION=version,
        GIT_REF=tag,
    )
    result = subprocess.run(
        ["bash", str(script), str(path)],
        env=env, text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise ReleaseError(
            "updating the package README failed: "
            + (result.stderr or result.stdout).strip()
        )


VERSION_PROPERTY = re.compile(
    r"<(Version|PackageVersion|AssemblyVersion|FileVersion|InformationalVersion)>"
    r"([^<]*)</\1>"
)


def _replace_msbuild_versions(path: Path, version: str) -> bool:
    original = path.read_text(encoding="utf-8")
    numeric = version.split("-", 1)[0]

    def replacement(match: re.Match[str]) -> str:
        name = match.group(1)
        value = numeric if name in ("AssemblyVersion", "FileVersion") else version
        return f"<{name}>{value}</{name}>"

    updated = VERSION_PROPERTY.sub(replacement, original)
    if updated == original:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


def update_version_files(root: Path, scope: Path, version: str, tag: str) -> List[str]:
    package = scope
    manifest = package / "package.json"
    if not manifest.is_file():
        raise ReleaseError(f"{scope.relative_to(root)} has no package.json")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    name = data.get("name")
    if not isinstance(name, str) or not name:
        raise ReleaseError("package.json has no name")
    if data.get("version") != version:
        _replace_package_version(manifest, version)
    _replace_readme_version(package / "README.md", name, version, tag)

    for dirpath, dirnames, filenames in os.walk(package):
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in {".git", "node_modules", "Library", "Temp", "obj", "bin"}
            and not name.endswith("~")
        )
        for filename in sorted(filenames):
            if not filename.endswith((".csproj", ".props", ".targets")):
                continue
            _replace_msbuild_versions(Path(dirpath) / filename, version)

    changed = run("diff", "--name-only", cwd=str(root)).stdout.splitlines()
    normalized: List[str] = []
    for relative in changed:
        if not relative:
            continue
        _inside(root, scope, relative)
        normalized.append(relative)
    return normalized


def validate_scope_dirty(root: Path, scope: Path) -> None:
    """Only version metadata may be dirty before writing the version commit."""
    changed = run("diff", "--name-only", cwd=str(root)).stdout.splitlines()
    for relative in changed:
        _inside(root, scope, relative)
        name = Path(relative).name
        if name == "package.json":
            old = run("show", f"HEAD:{relative}", cwd=str(root)).stdout
            new = (root / relative).read_text(encoding="utf-8")
            old_data = json.loads(old)
            new_data = json.loads(new)
            changed_keys = {
                key for key in set(old_data) | set(new_data)
                if old_data.get(key) != new_data.get(key)
            }
            if changed_keys - {"version"}:
                raise ReleaseError("package.json changes more than its version")
        elif name == "README.md":
            diff = run("diff", "--unified=0", "--", relative, cwd=str(root)).stdout
            lines = [
                line[1:] for line in diff.splitlines()
                if line[:1] in ("+", "-") and not line.startswith(("+++", "---"))
            ]
            if not lines:
                raise ReleaseError("README changed without a version line")
        elif name.endswith((".csproj", ".props", ".targets")):
            diff = run("diff", "--unified=0", "--", relative, cwd=str(root)).stdout
            for line in diff.splitlines():
                if line[:1] not in ("+", "-") or line.startswith(("+++", "---")):
                    continue
                if not VERSION_PROPERTY.search(line[1:]):
                    raise ReleaseError(f"{relative} changes more than version properties")
        else:
            raise ReleaseError(f"unexpected write-back file {relative}")


def _manifest_at(root: Path, revision: str, relative_manifest: str) -> str:
    result = run("show", f"{revision}:{relative_manifest}", cwd=str(root), check=False)
    if result.returncode:
        return ""
    try:
        return str(json.loads(result.stdout).get("version") or "")
    except ValueError:
        return ""


def _is_version_commit(root: Path, scope: Path, commit: str, version: str) -> bool:
    message = run("show", "-s", "--format=%s", commit, cwd=str(root)).stdout.strip()
    if message != f"chore: update package version to {version}.":
        return False
    changed = run(
        "diff-tree", "--no-commit-id", "--name-only", "-r", commit,
        cwd=str(root),
    ).stdout.splitlines()
    if not changed:
        return False
    try:
        for relative in changed:
            _inside(root, scope, relative)
    except ReleaseError:
        return False
    if not any(Path(path).name == "package.json" for path in changed):
        return False
    return _manifest_at(root, commit, f"{scope.relative_to(root).as_posix()}/package.json") == version


def _find_version_commit(root: Path, scope: Path, remote: str, version: str) -> str:
    manifest = f"{scope.relative_to(root).as_posix()}/package.json"
    revisions = run(
        "rev-list", remote, "--", manifest, cwd=str(root)
    ).stdout.splitlines()
    for commit in revisions:
        if _manifest_at(root, commit, manifest) != version:
            continue
        parent = run("rev-parse", f"{commit}^", cwd=str(root), check=False)
        if parent.returncode == 0 and _manifest_at(root, parent.stdout.strip(), manifest) == version:
            continue
        if _is_version_commit(root, scope, commit, version):
            return commit
    return ""


def _push_branch(root: Path, branch: str, remote: str) -> str:
    for attempt in range(3):
        run("fetch", "origin", branch, cwd=str(root))
        target = f"{remote}/{branch}"
        ancestor = run("merge-base", "--is-ancestor", target, "HEAD", cwd=str(root), check=False)
        if ancestor.returncode != 0:
            rebase = run("rebase", target, cwd=str(root), check=False)
            if rebase.returncode:
                run("rebase", "--abort", cwd=str(root), check=False)
                raise ReleaseError(
                    "the version-only commit cannot be replayed onto the target branch: "
                    + (rebase.stderr or rebase.stdout).strip()
                )
        pushed = run(
            "push", "origin", f"HEAD:refs/heads/{branch}", cwd=str(root), check=False
        )
        if pushed.returncode == 0:
            return run("rev-parse", "HEAD", cwd=str(root)).stdout.strip()
        if attempt == 2:
            raise ReleaseError(
                "could not push the version commit without force: "
                + (pushed.stderr or pushed.stdout).strip()
            )
    raise ReleaseError("branch push retries exhausted")


def write_back(
    root: Path, scope: Path, version: str, tag: str, branch: str
) -> str:
    if not re.fullmatch(r"[0-9A-Za-z._/-]+", branch) or ".." in branch or branch.startswith("/"):
        raise ReleaseError("target-branch is not a safe branch name")
    if tag != f"unity-bridge/v{version}":
        raise ReleaseError(
            "scoped release tag must be exactly unity-bridge/v plus its version"
        )

    manifest = f"{scope.relative_to(root).as_posix()}/package.json"
    old = run("rev-parse", f"refs/tags/{tag}", cwd=str(root), check=False)
    if old.returncode:
        raise ReleaseError(f"release tag {tag} does not exist in the checkout")
    old_target = old.stdout.strip()
    run("fetch", "origin", branch, cwd=str(root))

    current_version = package_version(scope)
    remote_target = f"refs/remotes/origin/{branch}"
    remote_version = _manifest_at(root, remote_target, manifest)

    if current_version != version:
        if remote_version == version:
            final = _find_version_commit(root, scope, remote_target, version)
            if not final:
                raise ReleaseError(
                    f"{branch} already has version {version}, but no validated version commit was found"
                )
        else:
            if remote_version and remote_version != current_version:
                raise ReleaseError(
                    f"{branch} has version {remote_version}; refusing to replace it with {version}"
                )
            update_version_files(root, scope, version, tag)
            validate_scope_dirty(root, scope)
            changed = [
                line for line in run("diff", "--name-only", cwd=str(root)).stdout.splitlines()
                if line
            ]
            if not changed:
                raise ReleaseError("the requested version is neither in the checkout nor writable")
            run(
                "commit", "--only", "-m",
                f"chore: update package version to {version}.", "--", *changed,
                cwd=str(root),
            )
            final = _push_branch(root, branch, "origin")
            run("fetch", "origin", branch, cwd=str(root))
    else:
        final = run("rev-parse", "HEAD", cwd=str(root)).stdout.strip()

    if run("merge-base", "--is-ancestor", final, remote_target, cwd=str(root), check=False).returncode:
        raise ReleaseError("the final version commit is not on the target branch")
    if _manifest_at(root, final, manifest) != version:
        raise ReleaseError("the final commit does not carry the requested version")
    # A retry can start at the old tag while the branch already contains the
    # version commit from the interrupted run.  Packaging must read that commit,
    # not the old tag content that merely happens to be checked out.
    if run("rev-parse", "HEAD", cwd=str(root)).stdout.strip() != final:
        run("checkout", "--detach", final, cwd=str(root))

    tag_target = run("rev-parse", f"refs/tags/{tag}", cwd=str(root)).stdout.strip()
    if tag_target != final:
        if run("merge-base", "--is-ancestor", tag_target, final, cwd=str(root), check=False).returncode:
            raise ReleaseError(
                "the existing release tag is not an ancestor of the final commit"
            )
        allowed_old = {old_target, final}
        if tag_target not in allowed_old:
            raise ReleaseError("the release tag moved to an unrelated commit")
        run("tag", "-f", tag, final, cwd=str(root))
        pushed = run(
            "push", f"--force-with-lease=refs/tags/{tag}:{tag_target}",
            "origin", f"refs/tags/{tag}", cwd=str(root), check=False,
        )
        if pushed.returncode:
            raise ReleaseError(
                "could not update the release tag safely: "
                + (pushed.stderr or pushed.stdout).strip()
            )
    print(f"version {version} is at {final}; {tag} points to it")
    return final


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--version")
    parser.add_argument("--tag")
    parser.add_argument("--branch")
    parser.add_argument("--working-directory", default="")
    parser.add_argument("--resolve-only", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        root = Path(args.root).resolve()
        scope = normalize_scope(root, args.scope)
        if args.working_directory:
            working = normalize_scope(root, args.working_directory)
            if working != scope:
                raise ReleaseError(
                    "working-directory and scope-path must name the same package directory"
                )
        if args.resolve_only:
            print(scope.relative_to(root).as_posix())
            return 0
        if not args.version or not args.tag or not args.branch:
            raise ReleaseError("--version, --tag and --branch are required for write-back")
        write_back(root, scope, args.version, args.tag, args.branch)
    except (ReleaseError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
