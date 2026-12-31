"""Design roles build on each other on a task (Graphic -> UX -> UI; a later role waits for an earlier one), and a
task's recorded outputs go to the tasks that depend on it (design roles and developers)."""
import time

from app.llm.router import set_provider_override
from tests.test_analysis import wait_for_run
from tests.test_analysis_queue import Gated
from tests.test_execution import active, run, simulated  # noqa: F401  (fixtures)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def graphics(client, pid, key):
    return client.get(f"{API}/projects/{pid}/tasks/{key}/graphics").json()


def wait_until(check, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition never met")


def context_of(client, run_):
    return client.get(f"{API}/agent-runs/{run_['steps'][0]['agent_run_id']}").json()["attempts"][0]["user_message"]


def test_graphic_then_ux_then_ui_with_waiting(client):
    gated = Gated()
    gated.gate.set()
    set_provider_override(gated)
    try:
        project = client.post(f"{API}/projects", json={"name": "Chain", "skip_inception": True, "analysis_options": {
            "graphic_designer": True, "task_ux_designer": True, "ui_designer": True}}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "Logo on the sign-in screen"})
        r = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        client.post(f"{API}/approvals/{r['approval_id']}/decision", json={"decision": "approve"})
        tasks = [t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]]
        key = next(t["key"] for t in tasks if t["type"] == "frontend")

        gated.gate.clear()  # the Graphic Designer is held while it works
        g = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "graphic_designer", "kind": "logo", "variants": 1}).json()
        wait_until(lambda: graphics(client, pid, key)["runs"][0]["status"] == "running")
        ux = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "task_ux_designer", "variants": 1}).json()
        ui = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "ui_designer", "variants": 1}).json()
        runs = {x["id"]: x for x in graphics(client, pid, key)["runs"]}
        assert runs[ux["id"]]["status"] == "queued" and runs[ux["id"]]["request"]["waiting_for"]["workflow_run_id"] == g["id"]
        assert runs[ui["id"]]["request"]["waiting_for"]["workflow_run_id"] == ux["id"]  # waits for the UX, which waits for the graphics
        gated.gate.set()
        data = wait_until(lambda: (lambda d: d if all(x["status"] == "completed" for x in d["runs"]) else None)(graphics(client, pid, key)))
        runs = {x["id"]: x for x in data["runs"]}
        ux_context, ui_context = context_of(client, runs[ux["id"]]), context_of(client, runs[ui["id"]])
        assert "# The graphics for this task from the Graphic Designer (latest result, not chosen yet)" in ux_context
        assert "<svg" in ux_context and "# The UX for this task" not in ux_context
        assert "# The graphics for this task from the Graphic Designer" in ui_context and "# The UX for this task from the UX Designer (task)" in ui_context
        assert runs[ui["id"]]["request"]["waited_for"]["workflow_run_id"] == ux["id"]
        assert [i["role"] for i in data["roles"]["ui_designer"]["inputs"]] == ["graphic_designer", "task_ux_designer"]

        # choosing changes what the next role receives; the choice is recorded with the task
        chosen = runs[g["id"]]["assets"][0]
        client.post(f"{API}/design-assets/{chosen['id']}/select")
        preview = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics/preview", json={"role": "task_ux_designer"}).json()
        assert f"(chosen by the owner): “{chosen['name']}”" in preview["user_message"]
        item = client.get(f"{API}/projects/{pid}/backlog-items/{key}").json()
        assert [d["name"] for d in item["outputs"]["designs"]] == [chosen["name"]]
        assert item["outputs"]["designs"][0]["files"][0].startswith(f"assets/design/{key}/")

        # stopping a run that is still waiting ends it at once
        gated.gate.clear()
        client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "graphic_designer", "kind": "icon", "variants": 1})
        waiting = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics", json={"role": "ui_designer", "variants": 1}).json()
        stopped = client.post(f"{API}/workflow-runs/{waiting['id']}/stop").json()
        assert stopped["status"] == "failed" and "while waiting" in stopped["error"]
        gated.gate.set()
        wait_until(lambda: all(x["status"] not in ("queued", "running") for x in graphics(client, pid, key)["runs"]))
    finally:
        gated.gate.set()
        set_provider_override(None)


def test_outputs_go_to_dependent_tasks(client, active, simulated):  # noqa: F811
    project, _ = active
    pid = project["id"]
    tasks = {t["key"]: t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]}
    dependent = next(t for t in tasks.values() if "T-1" in t["depends_on"])
    result = run(client, project, "T-1")
    assert result["status"] == "succeeded"
    outputs = client.get(f"{API}/projects/{pid}/backlog-items/T-1").json()["outputs"]
    assert outputs["development"]["commit"] and outputs["development"]["changed_files"] and outputs["development"]["summary"]
    item = client.get(f"{API}/projects/{pid}/backlog-items/{dependent['key']}").json()
    assert [d["key"] for d in item["inputs_from_dependencies"]] == ["T-1"]
    assert item["inputs_from_dependencies"][0]["development"]["commit"] == outputs["development"]["commit"]
    # the developer of the dependent task receives them (T-1 is marked done here; review and tests have their own tests)
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    with SessionLocal() as db:
        db.query(Task).filter(Task.project_id == pid, Task.key == "T-1").update({"status": "done"})
        db.commit()
    dev = run(client, project, dependent["key"])
    agent_runs = client.get(f"{API}/projects/{pid}/agent-runs", params={"limit": 100}).json()
    mine = next(r for r in agent_runs if r["workflow_run_id"] == dev["workflow_run_id"])
    message = client.get(f"{API}/agent-runs/{mine['id']}").json()["attempts"][0]["user_message"]
    assert "# What the tasks this one depends on produced" in message and "## T-1" in message
    assert outputs["development"]["commit"][:12] in message
