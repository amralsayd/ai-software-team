"""The sprint's console shows the card being worked on, also when it was started on its own after the sprint run
ended ("Run this card", a retry): its lines, "current" and "running" (app/api/routes/analysis.py run_console)."""
import uuid

from tests.test_execution import active  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def test_a_card_run_on_its_own_after_the_sprint_run_shows_in_its_console(client, active):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    from app.services import console
    project, sprint = active
    pid = uuid.UUID(project["id"])
    with SessionLocal() as db:
        old = WorkflowRun(project_id=pid, workflow_type="sprint_run", status="succeeded",
                          state_snapshot={"sprint_id": sprint["id"]})
        db.add(old)
        db.commit()
        earlier = WorkflowRun(project_id=pid, workflow_type="task_execution", status="succeeded",
                              state_snapshot={"task": "T-2"})
        db.add(earlier)
        db.commit()
        later = WorkflowRun(project_id=pid, workflow_type="task_execution", status="running",
                            state_snapshot={"task": "T-1"})
        db.add(later)
        db.commit()
        console.write(earlier.id, "info", "T-2 finished earlier")
        console.write(later.id, "info", "T-1 is being worked on")
        run_id, later_id = old.id, later.id
    data = client.get(f"{API}/workflow-runs/{run_id}/console").json()
    assert data["running"] is True and data["current"] == "T-1"
    assert {"T-1", "T-2"} <= {line["task"] for line in data["lines"]}
    with SessionLocal() as db:
        db.get(WorkflowRun, later_id).status = "succeeded"
        db.commit()
    done = client.get(f"{API}/workflow-runs/{run_id}/console").json()
    assert done["running"] is False and done["current"] is None


def test_a_console_opens_on_its_newest_lines(client, active):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    from app.services import console
    project, _ = active
    with SessionLocal() as db:
        run = WorkflowRun(project_id=uuid.UUID(project["id"]), workflow_type="task_execution", status="succeeded",
                          state_snapshot={"task": "T-1"})
        db.add(run)
        db.commit()
        run_id = run.id
    for n in range(2050):
        console.write(run_id, "info", f"line {n}")
    first = client.get(f"{API}/workflow-runs/{run_id}/console").json()["lines"]
    assert len(first) == 2000 and first[-1]["text"] == "line 2049" and first[0]["text"] == "line 50"
    after = client.get(f"{API}/workflow-runs/{run_id}/console?after={first[0]['id'] - 1}").json()["lines"]
    assert after[0]["text"] == "line 50"  # (paging on from a line still goes forward)
    older = client.get(f"{API}/workflow-runs/{run_id}/console?before={first[0]['id']}").json()["lines"]
    assert [x["text"] for x in older] == [f"line {n}" for n in range(50)]  # (the full log: the lines before)
