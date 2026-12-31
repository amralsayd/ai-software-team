"""Build output never enters Git, simple conflicts settle themselves, and a task branch takes the sprint's latest
work before a developer works on it again."""
import subprocess
from pathlib import Path

from app.execution import repo as repos
from app.execution.repo import git

ME = ["-c", "user.name=t", "-c", "user.email=t@t"]


def make_repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "sprint/SP-1", str(r)], check=True)
    (r / ".gitignore").write_text("__pycache__/\n")
    (r / "pubspec.yaml").write_text("name: app\ndependencies:\n  flutter:\n    sdk: flutter\n")
    (r / "pubspec.lock").write_text("lock: 1\n")
    git([*ME, "add", "-A"], r)
    git([*ME, "commit", "-q", "-m", "start"], r)
    return r


def commit(r: Path, files: dict, message: str) -> None:
    for path, text in files.items():
        (r / path).parent.mkdir(parents=True, exist_ok=True)
        (r / path).write_text(text)
    git([*ME, "add", "-A"], r)
    git([*ME, "commit", "-q", "-m", message], r)


def test_generated_paths():
    for path in ("build/app/x.dill", "app/build/y", ".dart_tool/package_config.json", "a/__pycache__/m.pyc",
                 "android/local.properties", "node_modules/x/index.js"):
        assert repos.is_generated(path), path
    for path in ("lib/main.dart", "pubspec.yaml", "test/build_test.dart", "README.md"):
        assert not repos.is_generated(path), path


def test_a_commit_never_takes_build_output_and_drops_what_was_committed_before(tmp_path):
    r = make_repo(tmp_path)
    commit(r, {"build/old.dill": "x"}, "build output committed by mistake")
    git(["checkout", "-q", "-b", "task/T-1"], r)
    ws = repos.TaskWorkspace(r, "T-1", "task/T-1")
    (r / "lib").mkdir()
    (r / "lib" / "main.dart").write_text("void main() {}\n")
    (r / ".dart_tool").mkdir()
    (r / ".dart_tool" / "x.json").write_text("{}")
    (r / "build" / "new.dill").write_text("y")
    ws.commit("T-1: main")
    files = git(["ls-files"], r).split()
    assert "lib/main.dart" in files and not any(f.startswith(("build/", ".dart_tool/")) for f in files)
    assert (r / "build" / "old.dill").exists()  # still on disk, only out of Git


def test_simple_conflicts_settle_and_code_conflicts_are_left_for_the_developer(tmp_path):
    r = make_repo(tmp_path)
    git(["checkout", "-q", "-b", "task/T-2"], r)
    commit(r, {".gitignore": "__pycache__/\nbuild/\n", "pubspec.lock": "lock: task\n",
               "pubspec.yaml": "name: app\ndependencies:\n  flutter:\n    sdk: flutter\n  sqflite: ^2.4.0\n",
               "lib/db.dart": "// db\n"}, "T-2: database")
    git(["checkout", "-q", "sprint/SP-1"], r)
    commit(r, {".gitignore": "__pycache__/\n.dart_tool/\n", "pubspec.lock": "lock: sprint\n",
               "pubspec.yaml": "name: app\ndependencies:\n  flutter:\n    sdk: flutter\n  intl: ^0.20.2\n"}, "T-1 merged")
    git(["checkout", "-q", "task/T-2"], r)
    ws = repos.TaskWorkspace(r, "T-2", "task/T-2")
    left = repos.refresh_task(ws, "sprint/SP-1")
    assert left == ["pubspec.yaml"]  # dependencies of both: the developer combines them
    ignore = (r / ".gitignore").read_text().splitlines()
    assert {"__pycache__/", "build/", ".dart_tool/"} <= set(ignore)
    assert "<<<<<<<" in (r / "pubspec.yaml").read_text()
    (r / "pubspec.yaml").write_text("name: app\ndependencies:\n  flutter:\n    sdk: flutter\n  intl: ^0.20.2\n"
                                    "  sqflite: ^2.4.0\n")
    ws.commit("T-2: combine the dependencies with the sprint")
    assert repos.is_ancestor(r, "sprint/SP-1", "task/T-2")  # the merge is done

    # without a code conflict the refresh finishes by itself
    git(["checkout", "-q", "sprint/SP-1"], r)
    commit(r, {".gitignore": "__pycache__/\n.dart_tool/\ncoverage/\n", "README.md": "# app\n"}, "T-3 merged")
    git(["checkout", "-q", "task/T-2"], r)
    assert repos.refresh_task(ws, "sprint/SP-1") == [] and repos.is_ancestor(r, "sprint/SP-1", "task/T-2")
