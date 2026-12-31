"""The project folder as a project you open in an IDE: analysis/, docs/, source/, CLAUDE.md, and prompts for
Claude Code."""
import subprocess
from pathlib import Path

import pytest

from app.core.config import settings
from app.execution.repo import git
from tests.test_execution import active, simulated  # noqa: F401  (fixtures)
from tests.test_project_code import run_cards
from tests.test_sprint_run import fast  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


@pytest.fixture()
def files(tmp_path, monkeypatch):
    from app.services import project_files
    monkeypatch.setattr(settings, "project_files_dir", str(tmp_path))
    monkeypatch.setattr(settings, "project_files_host_path", "/home/me/project-files")
    yield tmp_path
    project_files.wait_idle()


def test_the_project_folder_holds_analysis_docs_source_and_claude_md(client, active, simulated, files):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    assert client.post(f"{API}/projects/{pid}/storage/sync").status_code == 200
    base = files / project["machine_name"]
    assert (base / "source" / ".git").is_dir() and not (base / "workspace").exists()
    assert git(["symbolic-ref", "--short", "HEAD"], base / "source") == "develop"
    task = (base / "analysis" / "tasks" / "T-1.md").read_text()
    assert "Status: **done**" in task and "feature/T-1" in task and "## Development" in task
    assert "T-1" in (base / "analysis" / "BACKLOG.md").read_text()
    assert list((base / "analysis" / "stories").glob("*.md")) and list((base / "analysis" / "epics").glob("*.md"))
    assert (base / "analysis" / "sprints" / "SP-1.md").is_file()
    assert (base / "analysis" / "runs" / "tasks" / "T-1").is_dir()  # the agent runs
    assert "(delivered)" in (base / "docs" / "tasks" / "T-1.md").read_text()
    assert (base / "docs" / "HOW-TO-RUN.md").is_file()
    claude = (base / "CLAUDE.md").read_text()
    assert "analysis/BACKLOG.md" in claude and "develop" in claude and "source/" in claude
    # every file is writable by you (and Claude Code on your computer), Git's files too
    assert (base / "source" / "README.md").stat().st_mode & 0o666 == 0o666

    prompt = client.get(f"{API}/projects/{pid}/tasks/T-2/claude-prompt")
    assert prompt.status_code == 200, prompt.text
    data = prompt.json()
    assert "work/T-2" in data["prompt"] and "analysis/tasks/T-2.md" in data["prompt"] and "CLAUDE.md" in data["prompt"]
    assert "T-1" in data["prompt"]  # what the task it depends on produced
    assert data["saved"] and (base / "analysis" / "prompts" / "T-2.md").read_text() == data["prompt"]
    assert data["command"].startswith(f"cd /home/me/project-files/{project['machine_name']} && claude ")
    assert "safe.directory" in data["trust"]
    whole = client.get(f"{API}/sprints/{sprint['id']}/claude-prompt").json()
    assert "T-1" not in whole["tasks"] and "T-2" in whole["tasks"] and (base / "analysis" / "prompts" / "SP-1.md").is_file()


def test_an_older_folder_moves_to_the_new_layout(tmp_path):
    from app.services import project_docs
    base = tmp_path / "shop"
    ws = base / "workspace"
    ws.mkdir(parents=True)
    for args in (["init", "-q", "-b", "develop"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=ws, check=True)
    worktree = base / ".worktrees" / "app" / "tasks" / "T-1"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "feature/T-1", str(worktree)], cwd=ws, check=True)
    (base / "requirements" / "R-1" / "01_2026-12-20_10-00").mkdir(parents=True)
    project_docs.ensure_layout(base)
    assert (base / "source" / ".git").is_dir() and not ws.exists()
    assert (base / "analysis" / "runs" / "requirements" / "R-1").is_dir() and not (base / "requirements").exists()
    assert git(["symbolic-ref", "--short", "HEAD"], worktree) == "feature/T-1"  # the worktree still works
    assert Path(git(["rev-parse", "--git-common-dir"], worktree)).resolve() == (base / "source" / ".git").resolve()
