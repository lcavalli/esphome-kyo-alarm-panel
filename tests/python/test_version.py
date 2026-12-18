"""The version of the component, read from git at code generation."""

import os
from pathlib import Path
import subprocess

import pytest

from esphome import git as esphome_git


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def commit(path: Path, text: str) -> str:
    """Commit a change of the component, return the short hash."""
    (path / "component" / "file.txt").write_text(text, encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", text)
    return git(path, "rev-parse", "--short", "HEAD")


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    """A repository with an annotated tag v1.0.0, a lightweight tag v1.0.1 and main one commit ahead.

    Returns its path and the short hashes of the commits: first (v1.0.0), second (v1.0.1), third (main).
    """
    # Git without the configuration of the user, e.g. signed commits
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    # The clones of external_components
    monkeypatch.setenv("ESPHOME_DATA_DIR", str(tmp_path / "data"))

    path = tmp_path / "remote"
    (path / "component").mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    commits = {"first": commit(path, "first")}
    git(path, "tag", "-a", "-m", "v1.0.0", "v1.0.0")
    commits["second"] = commit(path, "second")
    git(path, "tag", "v1.0.1")
    commits["third"] = commit(path, "third")
    # The head of a pull request
    git(path, "update-ref", "refs/pull/1/head", "v1.0.1")
    return path, commits


def clone(remote: Path, ref: str | None = None) -> Path:
    """Clone or refresh the repository as external_components does, return the path of the component."""
    repo_dir, _ = esphome_git.clone_or_update(
        url=remote.as_uri(), ref=ref, refresh=None, domain="external_components"
    )
    return repo_dir / "component"


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("v1.0.0", "v1.0.0"),
        ("v1.0.1", "v1.0.1"),
        ("main", "main@{third}"),
        (None, "main@{third}"),
        ("{second}", "{second}"),
        ("refs/pull/1/head", "{second}"),
    ],
)
def test_external_components(hub_module, remote, ref, expected):
    path, commits = remote
    if ref is not None and ref.startswith("{"):
        # The full hash of a commit
        ref = git(path, "rev-parse", ref.format_map(commits))
    expected = expected.format_map(commits)
    assert hub_module.component_version(clone(path, ref)) == expected
    # Refreshed, at the same commit
    assert hub_module.component_version(clone(path, ref)) == expected


def test_external_components_refresh(hub_module, remote):
    path, _ = remote
    clone(path, "main")
    new = commit(path, "fourth")
    assert hub_module.component_version(clone(path, "main")) == f"main@{new}"


def test_external_components_moved(hub_module, remote):
    path, commits = remote
    component = clone(path, "main")
    # Fetched, then not checked out: FETCH_HEAD no longer tells the ref
    git(component, "fetch", "-q", "--depth=1", "--", "origin", "v1.0.0")
    assert hub_module.component_version(component) == commits["third"]


def test_local_checkout(hub_module, remote):
    path, commits = remote
    component = path / "component"
    assert hub_module.component_version(component) == f"main@{commits['third']}"
    (component / "untracked.txt").write_text("", encoding="utf-8")
    assert hub_module.component_version(component) == f"main@{commits['third']}"
    (component / "file.txt").write_text("changed", encoding="utf-8")
    assert hub_module.component_version(component) == f"main@{commits['third']}-dirty"
    git(path, "checkout", "-q", "--", ".")
    git(path, "checkout", "-q", "v1.0.0")
    assert hub_module.component_version(component) == "v1.0.0"
    git(path, "checkout", "-q", "--detach", "main")
    assert hub_module.component_version(component) == commits["third"]


def test_without_git(hub_module, tmp_path, monkeypatch):
    # Not a repository
    assert hub_module.component_version(tmp_path) == "unknown"
    monkeypatch.setenv("PATH", "")
    assert hub_module.component_version(Path(__file__).parent) == "unknown"


def test_code_generation(esphome, hub_module, monkeypatch):
    monkeypatch.setattr(hub_module, "component_version", lambda path: "v1.2.3")
    generated = esphome.generate(
        """
kyo_alarm:
  id: kyo

text_sensor:
  - platform: kyo_alarm
    component_version:
      id: component_version
      name: Component version
"""
    )
    assert generated.calls("kyo")[-2:] == [
        'set_component_version("v1.2.3")',
        "set_component_version_text_sensor(component_version)",
    ]
