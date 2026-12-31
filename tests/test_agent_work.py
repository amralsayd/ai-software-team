"""Developers and the Tester work in the task's folder like Claude Code in an IDE (app/services/agent_work.py): the
bridge gives Edit/Write inside the copy and one command, the test script; the platform takes the copy's changes."""
import time
import uuid

import pytest

from app.bridge import agent_bridge as bridge
from app.core.config import settings
from app.execution.repo import TaskWorkspace
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_execution import active, task  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


# --- the bridge ---------------------------------------------------------------------------------------------------

def test_the_bridge_works_only_in_a_task_copy_inside_the_project_files(tmp_path, monkeypatch):
    root = tmp_path / "project-files"
    copy = root / "shop" / ".task-branches" / "T-3"
    copy.mkdir(parents=True)
    (root / "shop" / "source").mkdir()
    monkeypatch.setenv("AGENT_BRIDGE_PROJECTS_ROOT", str(root))
    assert bridge.work_folder({"agent": "claude", "work_folder": str(copy)}) == str(copy.resolve())
    assert bridge.work_folder({"agent": "gemini", "work_folder": str(copy)}) is None  # Claude Code only
    for bad in (str(root / "shop"), str(root / "shop" / "source"), str(tmp_path), str(copy / ".." / ".." / "..")):
        with pytest.raises(bridge.BridgeError):
            bridge.work_folder({"agent": "claude", "work_folder": bad})
    good = {"TASK_TEST_URL": "http://127.0.0.1:8000/api/v1/agent-work/abc/test", "TASK_TEST_TOKEN": "x" * 40}
    assert bridge.work_env({"work_env": good}) == good
    for bad_env in ({**good, "TASK_TEST_URL": "http://x/; rm -rf /"}, {**good, "TASK_TEST_TOKEN": "a b"}, {}):
        with pytest.raises(bridge.BridgeError):
            bridge.work_env({"work_env": bad_env})


def test_working_tools_edit_only_in_the_folder_and_run_only_the_test_script():
    argv, _, _ = bridge._claude({"agent": "claude", "work_folder": "/x/.task-branches/T-1", "system": "s",
                                 "prompt": "p", "max_turns": 50}, "/x/.task-branches/T-1")
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep,Edit,Write,Bash"
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert "Edit(./**)" in allowed and "Write(./**)" in allowed
    assert [a for a in allowed if a.startswith("Bash")] == [f"Bash({bridge.TEST_SCRIPT})", f"Bash({bridge.TEST_SCRIPT}:*)"]
    denied = argv[argv.index("--disallowedTools") + 1]
    assert "Edit(**/.env)" in denied and "Write(**/.git/**)" in denied
    assert argv[argv.index("--max-turns") + 1] == "50"
    assert bridge.TEST_SCRIPT in argv[argv.index("--system-prompt") + 1]
    assert bridge.TEST_SCRIPT.endswith("tools/task-test.sh")


# --- the copy and its changes -------------------------------------------------------------------------------------

def test_the_platform_takes_the_changes_made_in_the_copy(client, tmp_path):
    from app.db.session import SessionLocal
    from app.llm import reading
    from app.models.project import Project
    from app.services import agent_work
    p = client.post(f"{API}/projects", json={"name": "Work Copy", "description": "x"}).json()
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "a.dart").write_text("class A {}\n")
    (tmp_path / "lib" / "old.dart").write_text("class Old {}\n")
    (tmp_path / "qa").mkdir()
    (tmp_path / "qa" / "qa_test.dart").write_text("// tester\n")
    ws = TaskWorkspace(tmp_path, "T-7", "task/T-7")
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(p["id"]))
        reading.snapshot(project, "T-7", ws)
        copy = agent_work.copy_path(project, "T-7")
        assert agent_work.changes(project, "T-7") == ({}, [])  # (nothing changed yet)
        (copy / "lib" / "a.dart").write_text("class A { int x = 1; }\n")
        (copy / "lib" / "b.dart").write_text("class B {}\n")
        (copy / "lib" / "old.dart").unlink()
        (copy / "qa" / "qa_test.dart").write_text("// changed by the developer\n")
        (copy / "build").mkdir()
        (copy / "build" / "out.txt").write_text("generated")
        written, deleted = agent_work.changes(project, "T-7")
        assert sorted(written) == ["lib/a.dart", "lib/b.dart", "qa/qa_test.dart"] and deleted == ["lib/old.dart"]
        problems = agent_work.apply(ws, written, deleted, lambda path: not path.startswith("qa/"))
        assert problems == []
        assert (tmp_path / "lib" / "a.dart").read_text() == "class A { int x = 1; }\n"
        assert (tmp_path / "lib" / "b.dart").exists() and not (tmp_path / "lib" / "old.dart").exists()
        assert (tmp_path / "qa" / "qa_test.dart").read_text() == "// tester\n"  # the Tester's tests stay
        changes = agent_work.file_changes(written, deleted, lambda path: not path.startswith("qa/"))
        assert [(c.path, c.action) for c in changes] == [("lib/a.dart", "write"), ("lib/b.dart", "write"),
                                                         ("lib/old.dart", "delete")]
        (copy / "test").mkdir()
        (copy / "test" / "a_test.dart").write_text("void main() { testWidgets('x', (t) async { await t.pumpAndSettle(); }); }")
        problems = agent_work.copy_problems(project, "T-7", lambda path: True, "none")
        assert any("pumpAndSettle" in p for p in problems)  # (checked when it answers: it fixes it in a repair)
        reading.drop_snapshot(project, "T-7")


def test_the_test_command_for_given_files():
    from app.services import agent_work
    assert agent_work._with_files(["flutter", "test"], ["test/a_test.dart"]) == ["flutter", "test", "test/a_test.dart"]
    assert agent_work._with_files(["flutter", "test", "--reporter", "expanded", "--timeout=30s"], ["qa/b_test.dart"]) == \
        ["flutter", "test", "--timeout=30s", "qa/b_test.dart"]  # (a flag's loose value is never taken for a file)
    assert agent_work._with_files(["python", "-m", "unittest", "discover", "-s", "tests"], ["tests/test_a.py"]) == \
        ["python", "-m", "unittest", "tests.test_a"]
    assert agent_work._with_files(["flutter", "test"], []) == ["flutter", "test"]


# --- the whole flow (simulated agent working in the folder) --------------------------------------------------------

@pytest.fixture()
def working(monkeypatch):
    monkeypatch.setattr(settings, "simulate_agent_work", True)
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def _wait(client, execution_id, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/executions/{execution_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def test_a_developer_works_in_the_folder_and_runs_the_tests_itself(client, active, working):  # noqa: F811
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.models.agent import AgentRun
    from app.models.workflow import WorkflowRun
    project, _ = active
    response = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent")
    assert response.status_code == 202, response.text
    result = _wait(client, response.json()["id"])
    assert result["status"] == "succeeded" and result["tests_passed"] is True, result
    assert result["changed_files"] == ["src/t1.py", "tests/test_t1.py"]
    assert task(client, project, "T-1")["status"] == "code_review"
    with SessionLocal() as db:
        run = db.scalar(select(WorkflowRun).where(WorkflowRun.workflow_type == "task_execution",
                                                  WorkflowRun.state_snapshot["task"].as_string() == "T-1"))
        assert "work" not in run.state_snapshot  # (the session's token is gone)
        call = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == run.id))
        message = call.input_payload["user_message"]
        assert "# Your folder" in message and "# Current content of relevant files" not in message
        assert "# Repository\n" not in message  # (no file list: it finds the files itself)
        assert "tests run in the folder: exit code 0" in call.output_payload["output"]["summary"]
        run_id = run.id
    logs = client.get(f"{API}/executions/{response.json()['id']}").json()
    assert logs["status"] == "succeeded"
    # the script's token is valid only during the session
    late = client.post(f"{API}/agent-work/{run_id}/test", json={"files": []},
                       headers={"Authorization": "Bearer " + "x" * 43})
    assert late.status_code == 403


def test_a_project_can_keep_the_former_way(client, active, working):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models.project import Project
    from app.services import agent_work
    project, _ = active
    options = client.get(f"{API}/projects/{project['id']}").json()["analysis_options"]
    assert options.get("agent_work", "folder") == "folder"
    saved = client.patch(f"{API}/projects/{project['id']}", json={"analysis_options": {**options, "agent_work": "answer"}})
    assert saved.status_code == 200, saved.text
    with SessionLocal() as db:
        row = db.get(Project, uuid.UUID(project["id"]))
        assert agent_work.mode_of(row) == "answer" and not agent_work.uses_folder(row, "backend_developer", None)
    response = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent")
    result = _wait(client, response.json()["id"])
    assert result["status"] == "succeeded" and "tests run in the folder" not in (result.get("summary") or "")


def test_the_tester_works_in_the_folder_too(client, active, working, monkeypatch):  # noqa: F811
    from tests.test_quality import run_until_settled
    monkeypatch.setattr(settings, "auto_quality", True)
    project, _ = active
    card = run_until_settled(client, project, "T-1")
    assert card["status"] == "done", card
    q = client.get(f"{API}/projects/{project['id']}/tasks/T-1/quality").json()
    test_run = q["test_runs"][0]
    assert test_run["status"] == "passed" and test_run["files"] and all(f.startswith("qa/") for f in test_run["files"])
    assert "qa" in test_run["test_command"]


# --- the project's shared context -------------------------------------------------------------------------------

def test_a_working_agent_may_read_the_shared_context_but_change_only_its_copy(tmp_path):
    project = tmp_path / "shop"
    copy = project / ".task-branches" / "T-4"
    copy.mkdir(parents=True)
    for folder in ("docs", ".agent", "analysis"):
        (project / folder).mkdir()
    (project / "CLAUDE.md").write_text("# Shop")
    argv, _, _ = bridge._claude({"agent": "claude", "work_folder": str(copy), "system": "s", "prompt": "p"}, str(copy))
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    for folder in ("docs", ".agent", "analysis"):
        assert f"Read(/{project / folder}/**)" in allowed and f"Grep(/{project / folder}/**)" in allowed
        assert f"Edit(/{project / folder}/**)" not in allowed and f"Write(/{project / folder}/**)" not in allowed
    assert f"Read(/{project / 'CLAUDE.md'})" in allowed
    added = argv[argv.index("--add-dir") + 1:argv.index("--add-dir") + 4]
    assert sorted(added) == sorted(str(project / f) for f in ("docs", ".agent", "analysis"))
    assert "shared context" in argv[argv.index("--system-prompt") + 1]
    assert not any(a.startswith(("Edit(/", "Write(/")) for a in allowed)  # (edits stay in ./, the copy)


def test_the_brief_names_the_shared_files_to_read_first(client, active):  # noqa: F811
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.models.backlog import Task, TaskDependency
    from app.models.project import Project
    from app.services import agent_work
    from app.services.versions import project_folder
    project, _ = active
    with SessionLocal() as db:
        row = db.get(Project, uuid.UUID(project["id"]))
        t2 = db.scalar(select(Task).where(Task.project_id == row.id, Task.key == "T-2"))
        deps = db.scalars(select(Task.key).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                          .where(TaskDependency.task_id == t2.id)).all()
        base = project_folder(row)
        (base / ".agent" / "task-handoffs").mkdir(parents=True, exist_ok=True)
        (base / ".agent" / "pitfalls.md").write_text("- Never X")
        (base / "docs").mkdir(exist_ok=True)
        (base / "docs" / "coding-standards.md").write_text("- Y")
        for key in deps:
            (base / ".agent" / "task-handoffs" / f"{key}.md").write_text(f"{key} left this")
        note = agent_work.shared_note(db, row, t2, "developer")
        assert "# The project's shared context" in note
        assert ".agent/pitfalls.md" in note and "docs/coding-standards.md" in note
        assert all(f".agent/task-handoffs/{key}.md" in note for key in deps)
        assert "docs/architecture.md" not in note.split("When you need more")[0]  # (only files that exist)


def test_planning_agents_read_the_project_only_on_claude_code(client, active):  # noqa: F811
    from app.db.session import SessionLocal
    from app.llm import reading
    from app.llm.catalog import ModelChoice
    from app.models.project import Project
    project, _ = active
    with SessionLocal() as db:
        row = db.get(Project, uuid.UUID(project["id"]))
        set_provider_override(SimulationProvider())
        try:
            assert reading.for_planning(db, row, "product_owner", None) == (None, "")
        finally:
            set_provider_override(None)
        assert "analysis/BACKLOG.md" in reading.PLANNING_NOTE and "never plan again" in reading.PLANNING_NOTE
        assert ModelChoice  # (Claude Code choices are checked in the bridge tests: read_folder)


def test_the_console_names_the_agents_tools_and_refusals():
    import json as _json
    events = bridge.ClaudeEvents()

    def feed(event):
        return events.feed(_json.dumps(event))

    def start(name):
        return feed({"type": "stream_event", "event": {"type": "content_block_start",
                                                        "content_block": {"type": "tool_use", "name": name}}})

    def refused(text):
        return feed({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": text}]}})

    assert start("Bash") == [("info", "🔧 Bash")]
    assert refused("This command requires approval: ls ~") == [("warn", "⛔ Bash not done: This command requires approval: ls ~")]
    assert start("StructuredOutput") == [("info", "writing the answer (structured output)…")]
    assert refused("missing field")[0][1].startswith("the answer did not match the schema")
