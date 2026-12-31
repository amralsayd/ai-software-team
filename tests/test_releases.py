import json
import time

import httpx
import pytest

from app.agents.release_specs import DevOpsOutput, check_devops, scan_secrets
from app.execution.repo import dev_root, git
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from app.release import github
from tests.test_execution import active, repo_path, run  # noqa: F401  (fixture)
from tests.test_sprints import backlog, move  # noqa: F401  (fixture)

API = "/api/v1"
TOKEN = "ghp_" + "x" * 36


@pytest.fixture()
def done_sprint(client, active):  # noqa: F811
    """SP-1 active, T-1 implemented by the simulated agent and done (merged into sprint/SP-1)."""
    project, sprint = active
    set_provider_override(SimulationProvider())
    run(client, project, "T-1")
    for to in ("ready_for_testing", "testing"):
        move(client, project, "T-1", to)
    assert move(client, project, "T-1", "done", evidence={"tests_passed": True}).json()["status"] == "done"
    yield project, sprint
    set_provider_override(None)
    github.set_override(None)


def wait_release(client, release_id, until, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/releases/{release_id}").json()
        if data["status"] in until:
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def decide(client, release, decision="approve"):
    approval = release["pending_approval"]
    assert approval, release
    return client.post(f"{API}/approvals/{approval['id']}/decision", json={"decision": decision}).json()


def sprint_worktree(project):
    import uuid
    return dev_root(uuid.UUID(project["id"])) / "sprints" / "SP-1"


def test_simulated_release_end_to_end(client, done_sprint):
    project, sprint = done_sprint
    release = client.post(f"{API}/sprints/{sprint['id']}/release").json()
    assert release["status"] == "preparing" and release["head_branch"] == "ai-team/sp-1"
    release = wait_release(client, release["id"], {"awaiting_approval", "checks_failed", "failed"})
    assert release["status"] == "awaiting_approval", release
    assert release["devops"]["files"] == ["Dockerfile", ".dockerignore", ".github/workflows/ci.yml"]
    assert release["produced_by"]["agent"] == "DevOps Engineer"
    assert [c["exit_code"] for c in release["local_checks"]] == [0] and release["secret_findings"] == []
    assert "**T-1** Answer autosave API" in release["notes_md"] and release["pending_approval"]["type"] == "RELEASE"
    repo = repo_path(project)
    assert "SP-1: container and CI by the DevOps Engineer" in git(["log", "-1", "--format=%s", "sprint/SP-1"], repo)
    assert "run: python -m unittest discover -s tests -p test_t1.py" in git(["show", "sprint/SP-1:.github/workflows/ci.yml"], repo)

    assert decide(client, release)["status"] == "approved"
    release = wait_release(client, release["id"], {"awaiting_merge", "failed", "ci_failed"})
    assert release["status"] == "awaiting_merge" and release["pr_url"] == "local://ai-team/sp-1"
    assert release["ci_checks"][0]["conclusion"] == "success" and release["pending_approval"]["type"] == "MERGE"
    assert git(["rev-parse", "ai-team/sp-1"], repo) == release["head_sha"]
    assert "src/t1.py" not in git(["ls-tree", "-r", "--name-only", "main"], repo)  # nothing merged before approval

    decide(client, release)
    release = wait_release(client, release["id"], {"merged", "failed"})
    assert release["status"] == "merged" and release["merge_sha"]
    files = git(["ls-tree", "-r", "--name-only", "main"], repo)
    assert "src/t1.py" in files and "Dockerfile" in files and "qa" not in files.split()


def test_failing_tests_block_the_release(client, done_sprint):
    project, sprint = done_sprint
    ws = sprint_worktree(project)
    (ws / "tests" / "test_t1.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                                             "        self.fail('broken')\n")
    git(["commit", "-qam", "SP-1: break"], ws)
    release = client.post(f"{API}/sprints/{sprint['id']}/release").json()
    release = wait_release(client, release["id"], {"awaiting_approval", "checks_failed", "failed"})
    assert release["status"] == "checks_failed" and "Tests fail on the sprint branch" in release["error"]
    assert release["pending_approval"] is None
    assert client.get(f"{API}/projects/{project['id']}/approvals", params={"status": "pending"}).json() == []


def test_secrets_block_the_release(client, done_sprint):
    project, sprint = done_sprint
    ws = sprint_worktree(project)
    (ws / "src" / "settings.py").write_text(f'GITHUB = "{TOKEN}"\n')
    git(["add", "-A"], ws)
    git(["commit", "-qm", "SP-1: settings"], ws)
    release = wait_release(client, client.post(f"{API}/sprints/{sprint['id']}/release").json()["id"],
                           {"awaiting_approval", "checks_failed", "failed"})
    assert release["status"] == "checks_failed" and release["secret_findings"][0].startswith("GitHub token")


def test_rejected_release_pushes_nothing(client, done_sprint):
    project, sprint = done_sprint
    release = wait_release(client, client.post(f"{API}/sprints/{sprint['id']}/release").json()["id"], {"awaiting_approval"})
    decide(client, release, "reject")
    assert client.get(f"{API}/releases/{release['id']}").json()["status"] == "rejected"
    assert git(["branch", "--list", "ai-team/*"], repo_path(project)) == ""
    again = client.post(f"{API}/sprints/{sprint['id']}/release")  # can be prepared again
    assert again.status_code == 202
    wait_release(client, again.json()["id"], {"awaiting_approval"})  # let the background job finish


class FakeGitHub:
    """Records the API calls; check runs are set by the test."""

    def __init__(self):
        self.calls = []
        self.check_runs = [{"name": "CI / test", "status": "in_progress", "conclusion": None, "html_url": "https://ci/1"}]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body, request.headers.get("authorization")))
        path, method = request.url.path, request.method
        if path == "/repos/acme/exams" and method == "GET":
            return httpx.Response(200, json={"default_branch": "main"})
        if path == "/repos/acme/exams/pulls" and method == "GET":
            return httpx.Response(200, json=[])
        if path == "/repos/acme/exams/pulls" and method == "POST":
            return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/acme/exams/pull/7"})
        if path == "/repos/acme/exams/issues":
            return httpx.Response(201, json={"number": 3, "html_url": "https://github.com/acme/exams/issues/3"})
        if path.endswith("/check-runs"):
            return httpx.Response(200, json={"check_runs": self.check_runs})
        if path.endswith("/status"):
            return httpx.Response(200, json={"statuses": []})
        if path == "/repos/acme/exams/pulls/7/merge":
            return httpx.Response(200, json={"merged": True, "sha": "abc123merge"})
        return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture()
def fake_github(tmp_path, client, done_sprint):
    bare = tmp_path / "exams.git"
    git(["init", "-q", "--bare", str(bare)], tmp_path)
    fake = FakeGitHub()
    github.set_override(lambda release, token: github.GitHubRemote(
        release.repository, token, transport=httpx.MockTransport(fake.handler), git_url=str(bare)))
    credential = client.post(f"{API}/credentials", json={"name": "gh", "host": "github.com", "token": TOKEN}).json()
    return fake, bare, credential, done_sprint


def test_github_release_pull_request_checks_and_merge(client, fake_github):
    fake, bare, credential, (project, sprint) = fake_github
    release = client.post(f"{API}/sprints/{sprint['id']}/release", json={
        "target": "github", "repository_url": "https://github.com/acme/exams", "credential_id": credential["id"],
        "create_issues": True}).json()
    assert release["repository"] == "acme/exams" and release["mode"] == "github"
    release = wait_release(client, release["id"], {"awaiting_approval", "checks_failed", "failed"})
    assert release["status"] == "awaiting_approval", release
    assert not [c for c in fake.calls if c[0] != "GET"]  # nothing written to GitHub before the approval

    decide(client, release)
    release = wait_release(client, release["id"], {"checks_pending", "failed"})
    assert release["pr_url"] == "https://github.com/acme/exams/pull/7" and release["base_branch"] == "main"
    assert git(["rev-parse", "refs/heads/ai-team/sp-1"], bare) == release["head_sha"]
    assert git(["branch", "--list", "main"], bare) == ""  # never pushed to the base branch
    pull = next(c for c in fake.calls if c[0] == "POST" and c[1].endswith("/pulls"))
    assert pull[2]["head"] == "ai-team/sp-1" and pull[2]["base"] == "main" and "Closes #3" in pull[2]["body"]
    assert pull[3] == f"Bearer {TOKEN}"
    assert release["issues"][0]["number"] == 3 and release["pending_approval"] is None

    assert client.post(f"{API}/releases/{release['id']}/refresh-checks").json()["status"] == "checks_pending"
    fake.check_runs[0].update(status="completed", conclusion="success")
    release = client.post(f"{API}/releases/{release['id']}/refresh-checks").json()
    assert release["status"] == "awaiting_merge" and release["pending_approval"]["type"] == "MERGE"

    decide(client, release)
    release = wait_release(client, release["id"], {"merged", "failed", "ci_failed"})
    assert release["status"] == "merged" and release["merge_sha"] == "abc123merge"
    merge = next(c for c in fake.calls if c[0] == "PUT")
    assert merge[2] == {"sha": release["head_sha"], "merge_method": "merge", "commit_title": "Merge SP-1 (ai-team/sp-1)"}
    audit = json.dumps(client.get(f"{API}/projects/{project['id']}/audit-logs").json())
    assert TOKEN not in audit


def test_red_checks_prevent_the_merge(client, fake_github):
    fake, bare, credential, (project, sprint) = fake_github
    release = client.post(f"{API}/sprints/{sprint['id']}/release", json={
        "target": "github", "repository_url": "https://github.com/acme/exams", "credential_id": credential["id"]}).json()
    decide(client, wait_release(client, release["id"], {"awaiting_approval"}))
    wait_release(client, release["id"], {"checks_pending"})
    fake.check_runs[0].update(status="completed", conclusion="failure")
    release = client.post(f"{API}/releases/{release['id']}/refresh-checks").json()
    assert release["status"] == "ci_failed" and release["pending_approval"] is None
    fake.check_runs[0].update(conclusion="success")  # re-run went green
    release = client.post(f"{API}/releases/{release['id']}/refresh-checks").json()
    assert release["status"] == "awaiting_merge"
    fake.check_runs.append({"name": "late", "status": "completed", "conclusion": "failure", "html_url": None})
    decide(client, release)  # approved, but the checks turned red before the merge
    release = wait_release(client, release["id"], {"merged", "ci_failed", "failed"})
    assert release["status"] == "ci_failed" and "nothing was merged" in release["error"]
    assert not [c for c in fake.calls if c[0] == "PUT"]


def test_release_preconditions(client, active):  # noqa: F811
    project, sprint = active
    assert "no done tasks" in client.post(f"{API}/sprints/{sprint['id']}/release").text


def test_github_target_needs_a_github_repository_and_token(client, done_sprint):
    _, sprint = done_sprint
    response = client.post(f"{API}/sprints/{sprint['id']}/release", json={"target": "github",
                                                                          "repository_url": "https://gitlab.com/a/b"})
    assert response.status_code == 422 and "HTTPS GitHub repository URL" in response.text
    response = client.post(f"{API}/sprints/{sprint['id']}/release", json={"target": "github",
                                                                          "repository_url": "https://github.com/a/b"})
    assert response.status_code == 422 and "stored GitHub credential" in response.text


def test_devops_and_github_rules():
    def files(**kw):
        return DevOpsOutput(summary="s", notes=[], files=[{"path": p, "action": "write", "content": c} for p, c in kw.items()])
    assert check_devops(files(Dockerfile="FROM python:3.12-slim\nUSER app\n")) == []
    assert "Dockerfile must switch to a non-root USER" in check_devops(files(Dockerfile="FROM python:3.12-slim\nUSER root\n"))
    workflow = "on: pull_request_target\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
    problems = check_devops(DevOpsOutput(summary="s", notes=[], files=[
        {"path": ".github/workflows/ci.yml", "action": "write", "content": workflow},
        {"path": "src/app.py", "action": "write", "content": ""}]))
    assert ".github/workflows/ci.yml must not use pull_request_target" in problems
    assert ".github/workflows/ci.yml must set permissions: contents: read" in problems
    assert any("src/app.py: the DevOps Engineer writes only" in p for p in problems)
    assert scan_secrets(f"+key = '{TOKEN}'\n context\n") == ["GitHub token on diff line 1"]
    assert github.parse_repository("https://github.com/acme/exams.git") == "acme/exams"
    for bad in ("http://github.com/a/b", "https://gitlab.com/a/b", "https://github.com/a"):
        with pytest.raises(github.GitHubError):
            github.parse_repository(bad)
    for head in ("main", "ai-team", "feature/x"):
        with pytest.raises(github.GitHubError):
            github.check_head_branch(head, "main")
