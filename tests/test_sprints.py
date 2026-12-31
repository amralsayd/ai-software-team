import copy
import time

import pytest

from app.agents.sprint_specs import SprintPlanOutput, check_plan
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests import analysis_fixtures as fx
from tests.test_analysis import analyze

API = "/api/v1"


@pytest.fixture()
def backlog(client):
    """A project whose R-2 analysis (6 tasks, 18 points) is approved: T-1..T-6 are in the backlog."""
    project = client.post(f"{API}/projects", json={"name": "Exams"}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Online exams", "description": "Learners take exams"})
    client.post(f"{API}/projects/{project['id']}/requirements",
                json={"title": "Resume exam", "description": "Learners resume after disconnection", "priority": "high"})
    set_provider_override(FakeProvider(fx.all_responses()))
    try:
        run = analyze(client, project["id"])
    finally:
        set_provider_override(None)
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    return project


def wait_plan(client, sprint_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sprint = client.get(f"{API}/sprints/{sprint_id}").json()
        if sprint["plan"]["status"] not in ("queued", "running"):
            return sprint
        time.sleep(0.05)
    raise AssertionError(sprint)


def plan(client, project, capacity=12, provider=None):
    set_provider_override(provider or SimulationProvider())
    try:
        response = client.post(f"{API}/projects/{project['id']}/sprints/plan", json={"capacity_points": capacity})
        assert response.status_code == 202, response.text
        return wait_plan(client, response.json()["id"])
    finally:
        set_provider_override(None)


def move(client, project, key, to, **extra):
    return client.post(f"{API}/projects/{project['id']}/tasks/{key}/transition", json={"to": to, **extra})


def test_scrum_master_plans_within_capacity_and_dependencies(client, backlog):
    sprint = plan(client, backlog, capacity=12)
    assert sprint["key"] == "SP-1" and sprint["status"] == "proposed"
    out = sprint["plan"]
    assert out["points"] <= 12
    assert {e["task_key"] for e in out["output"]["excluded"]} | set(out["selected"]) == {f"T-{i}" for i in range(1, 7)}
    for key in out["selected"]:  # every selected task's dependencies are selected too
        deps = {"T-2": ["T-1"], "T-3": ["T-1", "T-2"], "T-5": ["T-4"], "T-6": ["T-5"]}.get(key, [])
        assert set(deps) <= set(out["selected"])
    approvals = client.get(f"{API}/projects/{backlog['id']}/approvals", params={"status": "pending"}).json()
    assert approvals[0]["approval_type"] == "SPRINT_PLAN" and approvals[0]["requested_data"]["capacity"] == 12


def test_approval_moves_selected_tasks_to_ready_and_board(client, backlog):
    sprint = plan(client, backlog, capacity=20)
    decision = client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"}).json()
    assert decision["status"] == "approved" and decision["not_ready"] == []
    board = client.get(f"{API}/projects/{backlog['id']}/board").json()
    assert board["sprint"]["status"] == "approved" and board["sprint"]["planned_points"] == 18
    ready = {t["key"]: t for t in board["columns"][0]["tasks"]}
    assert set(ready) == {f"T-{i}" for i in range(1, 7)}
    assert ready["T-2"]["blocked_by"] == ["T-1"] and ready["T-1"]["allowed"] == ["backlog", "blocked", "cancelled", "in_progress"]
    assert ready["T-1"]["produced_by"]["agent_key"] == "scrum_master"
    assert client.get(f"{API}/sprints/{sprint['id']}").json()["plan"]["produced_by"]["agent"] == "Scrum Master"
    assert client.get(f"{API}/projects/{backlog['id']}/sprints").json()["candidates"] == []


def test_task_state_machine_guards(client, backlog):
    # not in a sprint yet: Definition of Ready fails
    response = move(client, backlog, "T-1", "ready")
    assert response.status_code == 422 and "not in an approved or active sprint" in str(response.json())
    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    client.post(f"{API}/sprints/{sprint['id']}/start")

    assert move(client, backlog, "T-1", "testing").status_code == 409  # not an allowed transition
    assert "Assign the task" in str(move(client, backlog, "T-1", "in_progress").json())
    blocked = move(client, backlog, "T-2", "in_progress", assignee="frontend_developer")
    assert blocked.status_code == 422 and "Blocked by unfinished dependencies: T-1" in str(blocked.json())
    assert move(client, backlog, "T-1", "in_progress", assignee="backend_developer").json()["status"] == "in_progress"
    assert "Describe what changed" in str(move(client, backlog, "T-1", "code_review").json())
    move(client, backlog, "T-1", "code_review", note="Autosave endpoint added")
    move(client, backlog, "T-1", "ready_for_testing")
    move(client, backlog, "T-1", "testing")
    bug = move(client, backlog, "T-1", "bug_reported", note="Second device overwrites answers")
    assert bug.json()["status"] == "bug_reported"
    move(client, backlog, "T-1", "in_progress")
    move(client, backlog, "T-1", "code_review", note="Fixed with optimistic locking")
    move(client, backlog, "T-1", "ready_for_testing")
    move(client, backlog, "T-1", "testing")
    no_evidence = move(client, backlog, "T-1", "done")
    assert "evidence.tests_passed must be true" in str(no_evidence.json())
    done = move(client, backlog, "T-1", "done", evidence={"tests_passed": True, "report": "12/12 passed"})
    assert done.json()["status"] == "done" and done.json()["allowed"] == []
    # T-2 is no longer blocked
    assert move(client, backlog, "T-2", "in_progress", assignee="frontend_developer").json()["status"] == "in_progress"
    events = client.get(f"{API}/projects/{backlog['id']}/tasks/T-1/events").json()
    assert [e["to"] for e in events] == ["ready", "in_progress", "code_review", "ready_for_testing", "testing", "bug_reported",
                                         "in_progress", "code_review", "ready_for_testing", "testing", "done"]
    assert events[-1]["evidence"]["report"] == "12/12 passed"


def test_block_unblock_cancel(client, backlog):
    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    assert "Say what blocks the task" in str(move(client, backlog, "T-4", "blocked").json())
    assert move(client, backlog, "T-4", "blocked", note="Waiting for the exam service API key").json()["status"] == "blocked"
    assert move(client, backlog, "T-4", "unblock").json()["status"] == "ready"
    assert move(client, backlog, "T-6", "cancelled", note="Covered by T-3").json()["status"] == "cancelled"


def test_story_and_feature_close_when_all_tasks_are_done(client, backlog):
    from app.db.session import SessionLocal
    from app.models.backlog import Task, UserStory
    from app.services import task_flow

    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    for key in ("T-4", "T-5", "T-6"):
        move(client, backlog, key, "in_progress", assignee="dev")
        move(client, backlog, key, "code_review", note="done")
        move(client, backlog, key, "ready_for_testing")
        move(client, backlog, key, "testing")
        move(client, backlog, key, "done", evidence={"tests_passed": True})
    with SessionLocal() as db:
        story = db.scalar(__import__("sqlalchemy").select(UserStory).where(UserStory.key == "S-2"))
        assert story.status == "done" and story.feature.status == "approved"  # S-1 still open
    summary = client.get(f"{API}/sprints/{sprint['id']}").json()
    assert summary["done_points"] == 10 and summary["status_counts"] == {"ready": 3, "done": 3}


def test_start_complete_and_return_unfinished(client, backlog):
    sprint = plan(client, backlog, capacity=20)
    assert client.post(f"{API}/sprints/{sprint['id']}/start").status_code == 409  # not approved yet
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    started = client.post(f"{API}/sprints/{sprint['id']}/start").json()
    assert started["status"] == "active" and started["end_date"]
    move(client, backlog, "T-1", "in_progress", assignee="dev")
    move(client, backlog, "T-4", "blocked", note="Waiting for access")
    completed = client.post(f"{API}/sprints/{sprint['id']}/complete").json()
    assert completed["status"] == "completed"
    assert completed["returned_to_backlog"] == [f"T-{i}" for i in range(1, 7)]  # every unfinished task
    candidates = {t["key"] for t in client.get(f"{API}/projects/{backlog['id']}/sprints").json()["candidates"]}
    assert candidates == {f"T-{i}" for i in range(1, 7)}
    assert client.get(f"{API}/projects/{backlog['id']}/sprints").json()["velocity"] == 0
    second = plan(client, backlog, capacity=20)
    assert second["key"] == "SP-2"


def test_request_changes_and_reject(client, backlog):
    sprint = plan(client, backlog, capacity=20)
    assert client.post(f"{API}/projects/{backlog['id']}/sprints/plan").status_code == 409  # one plan at a time
    set_provider_override(SimulationProvider())
    try:
        result = client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision",
                             json={"decision": "request_changes", "comment": "Only the resume story this sprint"}).json()
        replanned = wait_plan(client, sprint["id"])
    finally:
        set_provider_override(None)
    assert result["new_workflow_run_id"] == replanned["plan"]["workflow_run_id"]
    assert replanned["plan"]["feedback"] == "Only the resume story this sprint" and replanned["status"] == "proposed"
    client.post(f"{API}/approvals/{replanned['plan']['approval_id']}/decision", json={"decision": "reject", "comment": "Not now"})
    assert client.get(f"{API}/sprints/{sprint['id']}").json()["status"] == "cancelled"


def test_invalid_plan_fails_cleanly(client, backlog):
    over = {"goal": "Everything", "selected_task_keys": [f"T-{i}" for i in range(1, 7)], "rationale": "All",
            "excluded": [], "risks": []}
    provider = FakeProvider({SprintPlanOutput: over})
    sprint = plan(client, backlog, capacity=5, provider=provider)
    assert sprint["plan"]["status"] == "failed" and "but the capacity is 5" in sprint["plan"]["error"]
    assert "Your previous answer had problems" in provider.calls[1]["user"]  # it was asked to repair first
    set_provider_override(SimulationProvider())
    try:
        assert client.post(f"{API}/sprints/{sprint['id']}/replan").status_code == 202
        assert wait_plan(client, sprint["id"])["status"] == "proposed"
    finally:
        set_provider_override(None)


def test_check_plan_rules():
    candidates = {"T-1": {"points": 3, "depends_on": []}, "T-2": {"points": 5, "depends_on": [{"key": "T-1", "status": "backlog"}]}}
    out = SprintPlanOutput(goal="g", selected_task_keys=["T-2", "T-9"], rationale="r", excluded=[], risks=[])
    problems = check_plan(out, candidates, capacity=4)
    assert "T-9 is not a candidate task" in problems
    assert "The selection is 5 points but the capacity is 4" in problems
    assert "T-2 depends on T-1, which is neither done nor selected" in problems
    assert "Give a reason for every candidate left out: T-1" in problems


def test_arabic_sprint_plan(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "حجز", "language": "ar"}).json()
        client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "حجز قاعة", "description": "يحجز الموظف قاعة تدريب"})
        run = analyze(client, project["id"], key="R-1")
        client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
        sprint = client.post(f"{API}/projects/{project['id']}/sprints/plan", json={"capacity_points": 10}).json()
        sprint = wait_plan(client, sprint["id"])
    finally:
        set_provider_override(None)
    assert sprint["goal"].startswith("يستطيع المستخدمون") and "تخطيط محاكى" in sprint["plan"]["output"]["rationale"]
    assert sprint["plan"]["points"] == 10
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    board = client.get(f"{API}/projects/{project['id']}/board").json()
    assert board["columns"][0]["tasks"][0]["reason"] == "ضمن خطة SP-1"
