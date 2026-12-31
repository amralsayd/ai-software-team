"""The project folder's repositories as the source of truth: your own commits on develop reach the agents and the
versions, sub-projects (each its own repository), the direct work mode, and how to run the project."""
import io
import json
import subprocess
import time
import uuid
import zipfile
from pathlib import Path

from app.execution.repo import dev_root, git
from tests.test_execution import active, simulated  # noqa: F401  (fixtures)
from tests.test_sprint_run import console, fast, wait_run  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
ME = ["-c", "user.name=Owner", "-c", "user.email=owner@example.com"]


def code(client, pid):
    return client.get(f"{API}/projects/{pid}/code").json()


def run_cards(client, sprint, only=None, make_version=False):
    body = {"make_version": make_version, **({"only": only} if only else {})}
    started = client.post(f"{API}/sprints/{sprint['id']}/run", json=body)
    assert started.status_code in (200, 202), started.text
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed", "paused"), timeout=120)
    assert done["run"]["status"] == "succeeded", (done["run"]["message"], console(client, done["run"]["id"])[-8:])
    return done


def commit_by_hand(repo: Path, path: str, content: str, message: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(content)
    git(["add", path], repo)
    git([*ME, "commit", "-q", "-m", message], repo)
    return git(["rev-parse", "HEAD"], repo)


def wait_version(client, pid, name, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        versions = client.get(f"{API}/projects/{pid}/versions").json()["versions"]
        version = next((v for v in versions if v["name"] == name), None)
        if version and version["status"] != "building":
            return version
        time.sleep(0.1)
    raise AssertionError(versions)


def test_your_commits_on_develop_reach_the_agents_and_the_version(client, active, simulated, tmp_path):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    saved = client.put(f"{API}/projects/{pid}/code", json={"run": {"app": {
        "setup": "pip install -r requirements.txt", "run": "python -m src", "test": "python -m unittest"}}})
    assert saved.status_code == 200, saved.text
    run_cards(client, sprint, only=["T-1"])
    ws = Path(code(client, pid)["parts"][0]["path"])
    assert git(["symbolic-ref", "--short", "HEAD"], ws) == "develop" and "feature/T-1" in git(["branch"], ws)
    # the owner commits in the project folder, on develop
    mine = commit_by_hand(ws, "docs/notes.md", "# Notes\n", "Notes written by hand")
    done = run_cards(client, sprint, make_version=True)
    repo = dev_root(uuid.UUID(pid)) / "repo"
    assert "docs/notes.md" in git(["ls-tree", "-r", "--name-only", "task/T-2"], repo)  # the agents started from it
    assert git(["merge-base", "--is-ancestor", mine, "develop"], ws) == ""  # never rewritten
    assert done["run"]["version"] == "v1"
    v1 = wait_version(client, pid, "v1")
    assert v1["status"] == "ready", v1
    assert any("made by hand" in line["text"] for line in v1["log"]), v1["log"]
    files = git(["ls-tree", "-r", "--name-only", "v1"], ws).split()
    assert {"docs/notes.md", "HOW-TO-RUN.md", "src/t1.py"} <= set(files)
    assert "python -m unittest" in git(["show", "v1:HOW-TO-RUN.md"], ws)
    # the version on its own: a ZIP with HOW-TO-RUN.md, and a Git bundle with its history
    archive = zipfile.ZipFile(io.BytesIO(client.get(f"{API}/versions/{v1['id']}/download").content))
    assert "v1/HOW-TO-RUN.md" in archive.namelist() and "v1/docs/notes.md" in archive.namelist()
    bundle = client.get(f"{API}/versions/{v1['id']}/bundle")
    assert bundle.status_code == 200, bundle.text
    (tmp_path / "v1.bundle").write_bytes(bundle.content)
    subprocess.run(["git", "clone", "-q", str(tmp_path / "v1.bundle"), str(tmp_path / "clone")], check=True)
    assert (tmp_path / "clone" / "HOW-TO-RUN.md").is_file() and (tmp_path / "clone" / "src" / "t1.py").is_file()
    assert v1["chosen"]["hand_changes"]["app"] == [mine]  # recorded: the next version does not take it again
    assert git(["status", "--porcelain"], ws) == ""


def test_sub_projects_each_have_their_own_repository(client, active, simulated):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    bad = client.put(f"{API}/projects/{pid}/code", json={"parts": [{"name": "backend", "folder": "backend"},
                                                                   {"name": "web", "folder": ""}]})
    assert bad.status_code == 422
    saved = client.put(f"{API}/projects/{pid}/code", json={"parts": [
        {"name": "backend", "folder": "backend", "description": "The API"}, {"name": "web", "folder": "web"}]})
    assert saved.status_code == 200, saved.text
    moved = client.put(f"{API}/projects/{pid}/tasks/T-3/part", json={"part": "web"})
    assert moved.status_code == 200 and moved.json()["part"]["current"] == "web"
    assert client.put(f"{API}/projects/{pid}/tasks/T-3/part", json={"part": "mobile"}).status_code == 422
    run_cards(client, sprint, make_version=True)
    parts = {p["name"]: p for p in code(client, pid)["parts"]}
    backend, web = Path(parts["backend"]["path"]), Path(parts["web"]["path"])
    # expanded layout: <project>/<sub-project>/source, no source/ at the top
    assert (backend.parent.name, backend.name, web.parent.name, web.name) == ("backend", "source", "web", "source")
    assert not (backend.parent.parent / "source").exists()
    assert "feature/T-3" in git(["branch"], web) and "feature/T-3" not in git(["branch"], backend)
    assert "feature/T-1" in git(["branch"], backend) and "feature/T-1" not in git(["branch"], web)
    assert "src/t3.py" in git(["ls-tree", "-r", "--name-only", "v1"], web).split()
    assert "src/t1.py" in git(["ls-tree", "-r", "--name-only", "v1"], backend).split()
    assert git(["symbolic-ref", "--short", "HEAD"], web) == "develop"
    assert parts["web"]["repository"]["tags"] == ["v1"] and "sprint/SP-1" in parts["web"]["repository"]["branches"]
    assert (dev_root(uuid.UUID(pid)) / "parts" / "web" / "repo" / ".git").exists()
    v1 = wait_version(client, pid, "v1")
    names = zipfile.ZipFile(io.BytesIO(client.get(f"{API}/versions/{v1['id']}/download").content)).namelist()
    assert "v1/web/src/t3.py" in names and "v1/backend/src/t1.py" in names
    assert (Path(v1["snapshot_path"]) / "web" / "src" / "t3.py").is_file()
    # a part with code cannot be removed
    gone = client.put(f"{API}/projects/{pid}/code", json={"parts": [{"name": "backend", "folder": "backend"}]})
    assert gone.status_code == 409


def test_direct_mode_works_in_the_project_folder(client, active, simulated):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])  # isolated first: a copy in the Docker workspace volume
    copy = dev_root(uuid.UUID(pid)) / "repo"
    assert copy.exists()
    switched = client.put(f"{API}/projects/{pid}/code", json={"mode": "direct"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["mode"] == "direct" and not copy.exists()  # the copy is gone; the folder has everything
    ws = Path(switched.json()["parts"][0]["path"])
    commit_by_hand(ws, "package.json", json.dumps({"scripts": {"dev": "vite", "test": "vitest", "build": "vite build"}}),
                   "Add package.json")
    run_cards(client, sprint, only=["T-2"])  # T-2 depends on T-1, whose code is in the folder
    assert "feature/T-2" in git(["branch"], ws) and "task/" not in git(["branch"], ws)
    worktree = ws.parent / ".worktrees" / "app" / "tasks" / "T-2"
    assert (worktree / "package.json").is_file() and (worktree / "src" / "t1.py").is_file()
    assert "package.json" in git(["ls-tree", "-r", "--name-only", "feature/T-2"], ws)
    assert git(["status", "--porcelain"], ws) == ""  # the worktrees are ignored
    assert not copy.exists()
    made = client.post(f"{API}/projects/{pid}/versions", json={"task_keys": ["T-1", "T-2"]})
    assert made.status_code == 202, made.text
    v1 = wait_version(client, pid, "v1")
    assert v1["status"] == "ready", v1
    assert {"src/t1.py", "package.json"} <= set(git(["ls-tree", "-r", "--name-only", "v1"], ws).split())
    assert git(["symbolic-ref", "--short", "HEAD"], ws) == "develop" and git(["rev-parse", "main"], ws) == git(["rev-parse", "v1^{}"], ws)
    # how to run it, read from its code
    draft = client.get(f"{API}/projects/{pid}/code/suggest").json()
    assert "npm run dev" in draft["run"] and "npm test" in draft["test"] and "package.json" in draft["found"]


def test_a_repository_made_before_develop_moves_to_it(client, active, simulated):  # noqa: F811
    """Projects developed before develop existed: main was checked out in the project folder and the copy had none."""
    from app.services import project_repo
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    ws = Path(code(client, pid)["parts"][0]["path"])
    repo = dev_root(uuid.UUID(pid)) / "repo"
    git(["checkout", "-q", "main"], ws)
    for path in (ws, repo):
        git(["branch", "-D", "develop"], path)
    git(["config", "--unset", "aiteam.layout"], ws)
    assert project_repo.sync(pid) is None
    assert git(["symbolic-ref", "--short", "HEAD"], ws) == "develop" and git(["status", "--porcelain"], ws) == ""
    assert git(["rev-parse", "develop"], ws) == git(["rev-parse", "develop"], repo) == git(["rev-parse", "main"], repo)


def test_a_version_named_in_arabic_with_spaces(client, active, simulated):  # noqa: F811
    """Git does not allow spaces in a tag or branch: the name you gave is kept, its Git name is made safe."""
    from urllib.parse import quote
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    made = client.post(f"{API}/projects/{pid}/versions", json={"task_keys": ["T-1"], "name": "أول نسخة"})
    assert made.status_code == 202, made.text
    version = wait_version(client, pid, "أول نسخة")
    assert version["status"] == "ready", version["log"][-3:]
    assert version["tag"] == "أول-نسخة"
    repo = dev_root(uuid.UUID(pid)) / "repo"
    assert "src/t1.py" in git(["ls-tree", "-r", "--name-only", "أول-نسخة"], repo)
    zipped = client.get(f"{API}/versions/{version['id']}/download")
    assert zipped.status_code == 200 and quote("أول نسخة") in zipped.headers["content-disposition"]
    assert zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()[0].startswith("أول نسخة/")
    assert client.get(f"{API}/versions/{version['id']}/bundle").status_code == 200
    from app.services.versions import git_name
    from app.models.backlog import ProjectVersion
    for name, expected in (("v2", "v2"), ("release 1.0", "release-1.0"), ("a/b:c?", "a-bc"), ("???", "v7"),
                           ("x..y.lock", "x.y")):
        assert git_name(_FakeDb(), ProjectVersion(name=name, number=7, project_id=uuid.uuid4())) == expected, name


class _FakeDb:
    def scalar(self, *_):
        return None
