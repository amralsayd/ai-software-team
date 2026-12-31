"""A failed or stopped design run can be retried with the same request, models and inputs."""
from tests.test_analysis import wait_for_run
from tests.test_design_chain import graphics, wait_until
from tests.test_graphics import simulated  # noqa: F401  (fixture)

API = "/api/v1"


def test_retry_a_failed_design_run(client, simulated):  # noqa: F811
    project = client.post(f"{API}/projects", json={"name": "Retry design", "skip_inception": True,
                                                   "analysis_options": {"ui_designer": True}}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode screen"})
    run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    key = next(t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"]
               for t in s["tasks"] if t["type"] == "frontend")
    first = client.post(f"{API}/projects/{pid}/tasks/{key}/graphics",
                        json={"role": "ui_designer", "variants": 2, "devices": "mobile", "notes": "Calm colours"}).json()
    wait_until(lambda: graphics(client, pid, key)["runs"][0]["status"] == "completed")
    assert client.post(f"{API}/design-runs/{first['id']}/retry").status_code == 409  # it finished: nothing to retry

    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    with SessionLocal() as db:  # it failed (as when the agent's answer was lost)
        row = db.get(WorkflowRun, first["id"])
        row.status = "failed"
        row.state_snapshot = {**row.state_snapshot, "error": "Agent bridge: Claude Code gave no result"}
        db.commit()
    retried = client.post(f"{API}/design-runs/{first['id']}/retry")
    assert retried.status_code == 202, retried.text
    new_id = retried.json()["id"]
    data = wait_until(lambda: (lambda d: d if next(r for r in d["runs"] if r["id"] == new_id)["status"] == "completed" else None)(graphics(client, pid, key)))
    again = next(r for r in data["runs"] if r["id"] == new_id)
    assert again["request"]["role"] == "ui_designer" and again["request"]["variants"] == 2
    assert again["request"]["devices"] == "mobile" and again["request"]["notes"] == "Calm colours"
    assert again["request"]["retry_of"] == first["id"] and len(again["assets"]) == 2
    console = client.get(f"{API}/workflow-runs/{new_id}/console").json()
    assert any("Retry of the run" in line["text"] and "gave no result" in line["text"] for line in console["lines"])
