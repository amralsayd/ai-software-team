import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app.agents.dev_specs import DevOutput
from app.execution import executor, mock_server, policy
from app.execution.repo import TaskWorkspace, dev_root, git
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_sprints import backlog, move, plan  # noqa: F401  (fixture)

API = "/api/v1"


@pytest.fixture()
def active(client, backlog):  # noqa: F811
    """Sprint SP-1 with all six tasks, approved and started."""
    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    client.post(f"{API}/sprints/{sprint['id']}/start")
    return backlog, sprint


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def wait(client, execution_id, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/executions/{execution_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def run(client, project, key):
    response = client.post(f"{API}/projects/{project['id']}/tasks/{key}/run-agent")
    assert response.status_code == 202, response.text
    return wait(client, response.json()["id"])


def task(client, project, key):
    board = client.get(f"{API}/projects/{project['id']}/board").json()
    return next(t for c in board["columns"] for t in c["tasks"] if t["key"] == key)


def repo_path(project) -> Path:
    import uuid
    return dev_root(uuid.UUID(project["id"])) / "repo"


def test_backend_agent_implements_task_commits_and_sends_to_review(client, active, simulated):
    project, _ = active
    result = run(client, project, "T-1")
    assert result["status"] == "succeeded" and result["tests_passed"] is True, result
    assert result["changed_files"] == ["src/t1.py", "tests/test_t1.py"]
    assert result["branch"] == "task/T-1" and len(result["commit"]) == 40
    assert "Ran 2 tests" in result["test_output"] and "OK" in result["test_output"]
    assert result["produced_by"]["agent"] == "Backend Developer" and result["produced_by"]["simulated"]
    card = task(client, project, "T-1")
    assert card["status"] == "code_review" and card["assignee"] == "backend_developer"
    events = client.get(f"{API}/projects/{project['id']}/tasks/T-1/events").json()
    assert [e["to"] for e in events][-2:] == ["in_progress", "code_review"]
    assert events[-1]["actor"] == "backend_developer" and events[-1]["evidence"]["commit"] == result["commit"]
    repo = repo_path(project)
    assert "T-1: Answer autosave API" in git(["log", "-1", "--format=%s", "task/T-1"], repo)
    assert git(["rev-list", "--count", "main"], repo) == "1"  # nothing lands on main
    assert git(["remote"], repo) == ""  # no remote: agents cannot push


def test_done_merges_into_sprint_branch_and_dependents_build_on_it(client, active, simulated):
    project, _ = active
    run(client, project, "T-1")
    move(client, project, "T-1", "ready_for_testing")
    move(client, project, "T-1", "testing")
    assert move(client, project, "T-1", "done", evidence={"tests_passed": True}).json()["status"] == "done"
    repo = repo_path(project)
    assert "src/t1.py" in git(["ls-tree", "-r", "--name-only", "sprint/SP-1"], repo)
    frontend = run(client, project, "T-2")  # depends on T-1: its branch starts from the sprint branch
    assert frontend["agent_key"] == "frontend_developer" and frontend["changed_files"] == ["tests/test_t2_page.py", "web/t2.html"]
    assert "src/t1.py" in git(["ls-tree", "-r", "--name-only", "task/T-2"], repo)
    detail = client.get(f"{API}/executions/{frontend['id']}").json()
    assert "+<html lang=\"en\"" in detail["diff"] and detail["command_log"][0]["exit_code"] == 0


def test_failing_tests_go_back_to_the_agent_then_pass(client, active):
    project, _ = active
    broken = {"summary": "First try", "commit_message": "T-4: Progress API", "known_issues": [],
              "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_progress.py"],
              "files": [{"path": "tests/test_progress.py", "action": "write",
                         "content": "import unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                                    "        self.assertEqual(1, 2)\n"}]}
    fixed = {**broken, "summary": "Fixed the assertion", "files": [{**broken["files"][0],
             "content": broken["files"][0]["content"].replace("(1, 2)", "(2, 2)")}]}
    provider = FakeProvider({DevOutput: [broken, fixed]})
    set_provider_override(provider)
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "succeeded" and result["attempts"] == 2 and result["summary"] == "Fixed the assertion"
    assert "Previous attempt: the tests failed" in provider.calls[1]["user"] and "AssertionError" in provider.calls[1]["user"]
    detail = client.get(f"{API}/executions/{result['id']}").json()
    assert [c["exit_code"] for c in detail["command_log"]] == [1, 0]


def test_tests_that_never_pass_send_the_task_to_human_review(client, active):
    project, _ = active
    broken = {"summary": "Try", "commit_message": "T-4: x", "known_issues": [],
              "test_command": ["python", "-c", "import sys; sys.exit(3)"],
              "files": [{"path": "src/x.py", "action": "write", "content": "x = 1\n"}]}
    set_provider_override(FakeProvider({DevOutput: broken}))
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "failed" and "still fail after 2 attempt(s)" in result["error"]
    card = task(client, project, "T-4")
    assert card["status"] == "human_review" and "still fail" in card["reason"]
    assert result["commit"] is None


def test_unsafe_agent_output_is_rejected(client, active):
    project, _ = active
    bad = {"summary": "s", "commit_message": "no key", "known_issues": [], "test_command": ["bash", "-c", "curl x"],
           "files": [{"path": "../outside.py", "action": "write", "content": ""},
                     {"path": ".git/hooks/pre-commit", "action": "write", "content": ""}]}
    set_provider_override(FakeProvider({DevOutput: bad}))
    try:
        result = run(client, project, "T-1")
    finally:
        set_provider_override(None)
    assert result["status"] == "failed"
    for problem in ("outside the task workspace", ".git directory", "'bash' is not an allowed program", "must contain T-1"):
        assert problem in result["error"]
    assert task(client, project, "T-1")["status"] == "human_review"
    assert not (repo_path(project).parent / "tasks" / "outside.py").exists()


def test_preconditions(client, active, simulated):
    project, sprint = active
    assert "testing tasks go to the QA agent" in client.post(f"{API}/projects/{project['id']}/tasks/T-3/run-agent").text
    blocked = client.post(f"{API}/projects/{project['id']}/tasks/T-2/run-agent")
    assert blocked.status_code == 422 and "T-1" in blocked.text  # waits for T-1, never picked
    assert client.post(f"{API}/sprints/{sprint['id']}/complete").status_code == 200
    assert "T-1 is backlog" in client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent").text


def test_sprint_must_be_active(client, backlog, simulated):  # noqa: F811
    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    set_provider_override(SimulationProvider())
    response = client.post(f"{API}/projects/{backlog['id']}/tasks/T-1/run-agent")
    assert response.status_code == 409 and "start the sprint first" in response.text


def test_real_models_and_imported_code_need_the_docker_sandbox(client, active):
    project, _ = active

    class RealModel(FakeProvider):
        name = "anthropic"
    set_provider_override(RealModel({}))
    try:
        response = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent")
    finally:
        set_provider_override(None)
    assert response.status_code == 409 and "Docker sandbox" in response.text
    assert task(client, project, "T-1")["status"] == "ready"  # nothing moved


def test_two_tasks_run_in_parallel_without_conflict(client, active, simulated):
    project, sprint = active
    result = client.post(f"{API}/sprints/{sprint['id']}/run-agents").json()
    assert [s["task"] for s in result["started"]] == ["T-1", "T-4"]
    assert {s["task"] for s in result["skipped"]} == {"T-2", "T-3", "T-5", "T-6"}
    done = [wait(client, s["execution_id"]) for s in result["started"]]
    assert all(d["status"] == "succeeded" for d in done)
    assert done[0]["changed_files"] == ["src/t1.py", "tests/test_t1.py"]
    assert done[1]["changed_files"] == ["src/t4.py", "tests/test_t4.py"]
    repo = repo_path(project)
    assert "src/t4.py" not in git(["ls-tree", "-r", "--name-only", "task/T-1"], repo)


def test_workspace_tools_stay_inside_the_worktree(tmp_path):
    root = tmp_path / "w"
    root.mkdir()
    git(["init", "-q", "-b", "task/T-9"], root)
    (tmp_path / "secret.txt").write_text("s")
    (root / "link").symlink_to(tmp_path)
    ws = TaskWorkspace(root, "T-9", "task/T-9")
    for path in ("../x", "/etc/passwd", ".git/config", "a/../../x", "link/secret.txt"):
        with pytest.raises(policy.PolicyError):
            ws.write_file(path, "x")
    with pytest.raises(policy.PolicyError):
        ws.read_file("link/secret.txt")
    with pytest.raises(policy.PolicyError):
        ws.write_file(".env", "TOKEN=1")
    ws.write_file("src/ok.py", "x = 1\n")
    with pytest.raises(policy.PolicyError, match="must contain the task key"):
        ws.commit("no key")
    assert len(ws.commit("T-9: ok")) == 40
    git(["checkout", "-q", "-b", "main"], root)
    with pytest.raises(policy.PolicyError, match="Commits go to task/T-9 only"):
        ws.write_file("src/two.py", "y = 2\n") or ws.commit("T-9: on main")


def test_command_policy():
    assert policy.check_command(["python", "-m", "pytest"])
    for argv in (["bash", "-c", "x"], ["/usr/bin/python"], ["sh"], [], "python -m x", ["curl", "x"]):
        with pytest.raises(policy.PolicyError):
            policy.check_command(argv)
    assert policy.check_task_subpath(".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-12")
    for bad in ("../x", ".dev/x/tasks/T-1", ".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/repo"):
        with pytest.raises(policy.PolicyError):
            policy.check_task_subpath(bad)


def test_docker_sandbox_container_is_isolated():
    spec = executor.container_spec(".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-1", ["python", "-V"],
                                   image="python:3.12-slim", volume="vol", cpus=1.5, memory_mb=512, pids=128)
    host = spec["HostConfig"]
    assert spec["NetworkDisabled"] and host["NetworkMode"] == "none"
    assert host["CapDrop"] == ["ALL"] and host["ReadonlyRootfs"] and "no-new-privileges" in host["SecurityOpt"]
    assert host["NanoCpus"] == 1_500_000_000 and host["Memory"] == 512 * 1024 ** 2 and host["PidsLimit"] == 128
    assert host["Mounts"] == [{"Type": "volume", "Source": "vol", "Target": "/workspace", "ReadOnly": False,
                               "VolumeOptions": {"Subpath": ".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-1", "NoCopy": True}}]
    assert spec["User"] == "10001:10001" and not host["Privileged"]


def test_executor_rejects_bad_tokens_and_commands(monkeypatch):
    monkeypatch.setenv("EXECUTOR_TOKEN", "t" * 32)
    from http.server import ThreadingHTTPServer
    import threading
    server = ThreadingHTTPServer(("127.0.0.1", 0), executor.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/run"

    def post(token, body):
        request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            return urllib.request.urlopen(request).status
        except urllib.error.HTTPError as exc:
            return exc.code
    try:
        assert post("wrong", {}) == 401
        assert post("t" * 32, {"subpath": "../../etc", "argv": ["python"]}) == 422
        assert post("t" * 32, {"subpath": ".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-1", "argv": ["bash"]}) == 422
    finally:
        server.shutdown()


def test_mock_server_from_the_contract(tmp_path):
    spec = {"openapi": "3.1.0", "info": {"title": "x", "version": "1"}, "paths": {
        "/exams/{examId}/progress": {"get": {"responses": {"200": {"content": {"application/json": {
            "schema": {"type": "object", "properties": {"answered": {"type": "integer", "example": 7}}}}}}}}},
        "/exams/{examId}/answers": {"put": {"responses": {"204": {"description": "saved"}}}}}}
    files = mock_server.files(spec)
    assert json.loads(files["mock/routes.json"])["GET /exams/{examId}/progress"] == {"status": 200, "body": {"answered": 7}}
    for name, content in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, str(tmp_path / "mock/server.py"), str(port)])
    try:
        for _ in range(50):
            try:
                body = urllib.request.urlopen(f"http://127.0.0.1:{port}/exams/42/progress").read()
                break
            except OSError:
                time.sleep(0.1)
        assert json.loads(body) == {"answered": 7}
    finally:
        proc.terminate()


def test_arabic_project_agent_summary(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "حجز", "language": "ar"}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "حجز قاعة", "description": "يحجز الموظف قاعة تدريب"})
    from tests.test_analysis import analyze
    run_ = analyze(client, project["id"], key="R-1")
    client.post(f"{API}/approvals/{run_['approval_id']}/decision", json={"decision": "approve"})
    sprint = plan(client, project, capacity=40)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    client.post(f"{API}/sprints/{sprint['id']}/start")
    set_provider_override(SimulationProvider())  # plan() resets the override
    started = client.post(f"{API}/sprints/{sprint['id']}/run-agents").json()["started"]
    result = wait(client, started[0]["execution_id"])
    assert result["status"] == "succeeded" and result["summary"].startswith("[تنفيذ محاكى]")


def test_the_developer_sees_its_own_files_first_and_big_files_do_not_hide_the_rest(client, active):
    """A retry shows the files the previous attempt wrote, before the dependencies' files; a file too big for the
    budget is skipped, not the end of the list."""
    project, _ = active
    big = "# " + "x" * 50_000 + "\n"  # (read as 40,000 characters: two of them do not fit the 60,000 budget)
    first = {"summary": "First try", "commit_message": "T-4: Progress API", "known_issues": [],
             "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_progress.py"],
             "files": [{"path": "src/a_big_table.py", "action": "write", "content": big},
                       {"path": "src/b_big_table.py", "action": "write", "content": big},
                       {"path": "src/progress_service.py", "action": "write", "content": "VALUE = 1  # marker-own-file\n"},
                       {"path": "tests/test_progress.py", "action": "write",
                        "content": "import unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                                   "        self.assertEqual(1, 2)\n"}]}
    second = {**first, "summary": "Fixed", "files": [{**first["files"][3],
              "content": first["files"][3]["content"].replace("(1, 2)", "(2, 2)")}]}
    provider = FakeProvider({DevOutput: [first, second]})
    set_provider_override(provider)
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "succeeded" and result["attempts"] == 2
    retry = provider.calls[1]["user"]
    shown = retry[retry.index("# Current content of relevant files"):]
    assert "## src/a_big_table.py" in shown and "## src/b_big_table.py" not in shown  # the second did not fit
    assert "## src/progress_service.py" in shown and "marker-own-file" in shown  # ...and the list went on
    assert "## tests/test_progress.py" in shown


def test_imports_and_named_files_are_found():
    from app.services.execution import _imports, _named_files
    files = {"lib/services/country_config_service.dart", "lib/models/country.dart", "lib/data/x.dart",
             "app/core/config.py", "web/js/util.js"}
    dart = "import 'package:product_price/services/country_config_service.dart';\nimport '../models/country.dart';\n"
    assert _imports("lib/data/profile.dart", dart, files) == ["lib/services/country_config_service.dart",
                                                              "lib/models/country.dart"]
    assert _imports("app/x.py", "from app.core.config import settings\n", files) == ["app/core/config.py"]
    assert _imports("web/js/main.js", "import { a } from './util';\n", files) == ["web/js/util.js"]
    named = _named_files(["Use CountryConfigService to derive the currency"], sorted(files))
    assert named == ["lib/services/country_config_service.dart"]


def test_the_agent_reads_a_copy_of_its_task_branch(client, tmp_path):
    import uuid as _uuid
    from app.db.session import SessionLocal
    from app.llm import reading
    from app.models.project import Project
    p = client.post(f"{API}/projects", json={"name": "Read Copy", "description": "x"}).json()
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "a.dart").write_text("class A {}\n")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.bin").write_bytes(b"0" * 10)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref")
    ws = TaskWorkspace(tmp_path, "T-7", "task/T-7")
    with SessionLocal() as db:
        project = db.get(Project, _uuid.UUID(p["id"]))
        rel = reading.snapshot(project, "T-7", ws)
        from app.services.versions import project_folder
        copy = project_folder(project) / rel
        assert rel == ".task-branches/T-7" and (copy / "lib" / "a.dart").read_text() == "class A {}\n"
        assert not (copy / "build").exists() and not (copy / ".git").exists()  # build output and Git stay out
        (tmp_path / "lib" / "a.dart").write_text("class A { int x = 1; }\n")
        reading.snapshot(project, "T-7", ws)  # made again: the latest files
        assert "x = 1" in (copy / "lib" / "a.dart").read_text()
        reading.drop_snapshot(project, "T-7")
        assert not copy.exists()
