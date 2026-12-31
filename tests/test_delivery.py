"""Delivery plans: the Requirements Learner and the Delivery Planner order analysed requirements into phases, and
sprint planning takes its tasks from the active phase."""
import time

import pytest

from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def analysed(client, project, title, priority):
    r = client.post(f"{API}/projects/{project['id']}/requirements",
                    json={"title": title, "description": f"{title} for shoppers", "priority": priority}).json()
    run = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/{r['key']}/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    return r["key"]


def wait_plan(client, project, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/projects/{project['id']}/delivery-plan").json()
        if data["latest_run"] and data["latest_run"]["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def agent_input(client, run, agent_key):
    step = next(s for s in run["steps"] if s["agent_key"] == agent_key)
    return client.get(f"{API}/agent-runs/{step['agent_run_id']}").json()["attempts"][0]["user_message"]


def epics_of(client, project):
    return {f["key"]: f for f in client.get(f"{API}/projects/{project['id']}/backlog").json()}


def test_plan_epics_into_phases_with_suggested_sprints(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Price Check", "skip_inception": True}).json()
    url = f"{API}/projects/{project['id']}/delivery-plan/generate"
    assert client.post(url).status_code == 409  # the backlog is empty
    first = analysed(client, project, "Scan a barcode", "high")
    second = analysed(client, project, "Price history", "medium")
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Share lists", "description": "Share", "priority": "low"})
    backlog = epics_of(client, project)
    epic_of = {f["requirement_key"]: k for k, f in backlog.items()}
    tasks_of = {k: [t["key"] for s in f["stories"] for t in s["tasks"]] for k, f in backlog.items()}
    points = {t["key"]: t["estimate_points"] for f in backlog.values() for s in f["stories"] for t in s["tasks"]}

    response = client.post(url, json={"sprint_capacity": 8})
    assert response.status_code == 202 and [s["agent_key"] for s in response.json()["steps"]] == [
        "requirements_learner", "delivery_planner"]
    data = wait_plan(client, project)
    run = data["latest_run"]
    assert run["status"] == "awaiting_approval", run
    plan = data["latest_plan"]
    assert plan["status"] == "proposed" and plan["sprint_capacity"] == 8
    assert [(p["key"], [e["key"] for e in p["epics"]]) for p in plan["phases"]] == [
        ("PH-1", [epic_of[first]]), ("PH-2", [epic_of[second]])]
    for phase in plan["phases"]:
        epic = phase["epics"][0]["key"]
        suggested = [t for sg in phase["sprint_suggestions"] for t in sg["task_keys"]]
        assert sorted(suggested) == sorted(tasks_of[epic])  # every open task of the phase in one suggested sprint
        assert all(sg["points"] <= 8 and sg["points"] == sum(points[t] for t in sg["task_keys"]) for sg in phase["sprint_suggestions"])
        assert len(phase["sprint_suggestions"]) >= 2 and phase["sprint_suggestions"][0]["tasks"][0]["title"]
    planner = agent_input(client, run, "delivery_planner")
    assert "# Backlog to plan" in planner and "Sprint capacity: 8 points per sprint" in planner
    assert f'"{epic_of[first]}":{{' in planner and '"depends_on"' in planner  # compact JSON
    learner = agent_input(client, run, "requirements_learner")
    assert '"analysis_rounds"' in learner and "R-3 (low, not analyzed)" in learner

    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    current = client.get(f"{API}/projects/{project['id']}/delivery-plan").json()["current"]
    assert [p["status"] for p in current["phases"]] == ["active", "planned"]
    assert current["phases"][0]["sprint_suggestions"][0]["next"] is True

    # the Scrum Master plans from the active phase's tasks and sees the planner's suggestion
    sprint = client.post(f"{API}/projects/{project['id']}/sprints/plan", json={"capacity_points": 8}).json()
    deadline = time.monotonic() + 10
    while client.get(f"{API}/sprints/{sprint['id']}").json()["plan"]["status"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(0.05)
    sm = next(r for r in client.get(f"{API}/projects/{project['id']}/agent-runs").json() if r["agent_key"] == "scrum_master")
    context = client.get(f"{API}/agent-runs/{sm['id']}").json()["attempts"][0]["user_message"]
    assert "# Delivery phase PH-1" in context and "# The Delivery Planner's suggestion for the next sprint" in context
    assert f'"requirement":"{first}"' in context and f'"requirement":"{second}"' not in context
    [pending] = client.get(f"{API}/projects/{project['id']}/approvals", params={"status": "pending"}).json()
    client.post(f"{API}/approvals/{pending['id']}/decision", json={"decision": "reject"})

    # or a sprint straight from the suggestion, approved like any sprint plan
    suggestion = current["phases"][0]["sprint_suggestions"][0]
    made = client.post(f"{API}/projects/{project['id']}/delivery-phases/PH-1/suggestions/0/sprint")
    assert made.status_code == 201, made.text
    made = made.json()
    assert made["status"] == "proposed" and made["plan"]["selected"] == suggestion["task_keys"]
    assert client.post(f"{API}/projects/{project['id']}/delivery-phases/PH-1/suggestions/1/sprint").status_code == 409  # one waits
    decision = client.post(f"{API}/approvals/{made['plan']['approval_id']}/decision", json={"decision": "approve"}).json()
    assert decision["status"] == "approved"
    assert set(client.get(f"{API}/sprints/{made['id']}").json()["task_keys"]) == set(suggestion["task_keys"])
    current = client.get(f"{API}/projects/{project['id']}/delivery-plan").json()["current"]
    nxt = [sg["index"] for sg in current["phases"][0]["sprint_suggestions"] if sg["next"]]
    assert nxt == [1]  # the next suggestion is the one with tasks still in the backlog
    assert client.post(f"{API}/projects/{project['id']}/delivery-phases/PH-1/suggestions/9/sprint").status_code == 404

    # finishing the phase makes the next one active; re-planning keeps it and learns from it
    done = client.post(f"{API}/projects/{project['id']}/delivery-phases/PH-1/complete").json()
    assert done == {"completed": "PH-1", "active": "PH-2"}
    client.post(url, json={"feedback": "Ship history sooner"})
    data = wait_plan(client, project)
    learner = agent_input(client, data["latest_run"], "requirements_learner")
    assert '"phase": "PH-1"' in learner and "Ship history sooner" in learner
    assert data["latest_plan"]["sprint_capacity"] == 8  # kept from the plan in force
    phases = data["latest_plan"]["phases"]
    assert [(p["key"], p["status"], [e["key"] for e in p["epics"]]) for p in phases] == [
        ("PH-1", "done", [epic_of[first]]), ("PH-3", "planned", [epic_of[second]])]
    client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision", json={"decision": "approve"})
    current = client.get(f"{API}/projects/{project['id']}/delivery-plan").json()["current"]
    assert current["version"] == 2 and [p["status"] for p in current["phases"]] == ["done", "active"]
    console = client.get(f"{API}/workflow-runs/{data['latest_run']['id']}/console").json()["lines"]
    assert console[0]["text"].startswith("Planning delivery of 1 epic(s)")


def test_planner_output_is_checked():
    from app.agents.plan_specs import DeliveryPlanOutput, check_delivery_plan
    epics = {"F-1": {"requirement": "R-1", "tasks": {"T-1": {"points": 5, "depends_on": [], "open": True},
                                                     "T-2": {"points": 5, "depends_on": ["T-1"], "open": True}}},
             "F-2": {"requirement": "R-2", "tasks": {"T-3": {"points": 3, "depends_on": [], "open": True}}},
             "F-3": {"requirement": "R-3", "tasks": {"T-4": {"points": 1, "depends_on": [], "open": True}}}}
    sprint = lambda name, keys: {"name": name, "goal": "g", "rationale": "r", "task_keys": keys}  # noqa: E731
    out = DeliveryPlanOutput.model_validate({"summary": "s", "risks": [], "deferred": [], "phases": [
        {"name": "A", "goal": "g", "rationale": "r", "exit_criteria": [], "epic_keys": ["F-2", "F-9"],
         "sprints": [sprint("S1", ["T-3", "T-1"])]},
        {"name": "B", "goal": "g", "rationale": "r", "exit_criteria": [], "epic_keys": ["F-1", "F-2"],
         "sprints": [sprint("S2", ["T-2"]), sprint("S3", ["T-1", "T-1"])]}]})
    problems = check_delivery_plan(out, epics, capacity=6, depends={"R-2": ["R-1"]})
    for expected in ("F-9 is not an epic to plan", "F-2 is in more than one phase", "T-1 is not an open task of phase 'A'",
                     "T-1 is in more than one sprint", "T-2 depends on T-1, which is not done and not in the same or an earlier sprint",
                     "F-2 needs R-1 (F-1), which is planned in a later phase"):
        assert expected in problems, (expected, problems)
    assert any(p.startswith("Place every epic") and "F-3" in p for p in problems)
