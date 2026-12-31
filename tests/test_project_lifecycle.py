"""A project's resources: stop it, release them keeping its data, remove it with a backup, release it when idle
(app/services/project_lifecycle.py)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.execution.repo import git
from tests.test_execution import active, repo_path, run, simulated, task  # noqa: F401  (fixtures)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def state(client, project):
    return client.get(f"{API}/projects/{project['id']}/resources").json()["lifecycle"]


def test_a_stopped_project_starts_nothing_until_it_is_resumed(client, active, simulated):  # noqa: F811
    project, _ = active
    assert state(client, project)["state"] == "active"
    stopped = client.post(f"{API}/projects/{project['id']}/resources/stop_project")
    assert stopped.status_code == 200, stopped.text
    assert state(client, project)["state"] == "stopped"
    refused = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent")
    assert refused.status_code == 409 and "stopped" in refused.text
    # the database refuses a run of a stopped project, whatever starts it
    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    from app.services.project_lifecycle import ProjectStopped
    with SessionLocal() as db:
        db.add(WorkflowRun(project_id=uuid.UUID(project["id"]), workflow_type="anything", status="queued"))
        with pytest.raises(ProjectStopped):
            db.commit()
        db.rollback()
    assert client.post(f"{API}/projects/{project['id']}/resources/resume").status_code == 200
    assert state(client, project)["state"] == "active"
    assert run(client, project, "T-1")["status"] == "succeeded"


def test_release_frees_the_working_copies_and_keeps_the_data(client, active, simulated):  # noqa: F811
    from app.execution.repo import dev_root
    project, _ = active
    assert run(client, project, "T-1")["status"] == "succeeded"
    root = dev_root(uuid.UUID(project["id"]))
    assert (root / "tasks" / "T-1").is_dir()
    released = client.post(f"{API}/projects/{project['id']}/resources/release").json()
    assert released["working_copies"] and released["freed_bytes"] > 0 and released["image"] == {"removed": False}
    assert not (root / "tasks" / "T-1").exists()
    assert git(["rev-parse", "--verify", "task/T-1"], repo_path(project))  # (the work is kept in Git)
    assert state(client, project)["state"] == "released"
    assert task(client, project, "T-1")["status"] == "code_review"  # (and the backlog)
    assert client.post(f"{API}/projects/{project['id']}/resources/resume").status_code == 200
    again = state(client, project)
    assert again["state"] == "active" and again["released_at"] is None


def test_remove_keeps_a_backup_that_restores_the_project(client, active, simulated):  # noqa: F811
    project, _ = active
    assert run(client, project, "T-1")["status"] == "succeeded"
    removed = client.post(f"{API}/projects/{project['id']}/remove", json={"keep_backup": True})
    assert removed.status_code == 200, removed.text
    archive = removed.json()["backup"]["name"]
    assert client.get(f"{API}/projects/{project['id']}").status_code == 404
    listed = client.get(f"{API}/project-archives").json()
    assert archive in [a["name"] for a in listed]
    restored = client.post(f"{API}/project-archives/{archive}/restore")
    assert restored.status_code == 201, restored.text
    back = restored.json()
    assert back["id"] != project["id"]
    board = client.get(f"{API}/projects/{back['id']}/board").json()
    assert "T-1" in [t["key"] for c in board["columns"] for t in c["tasks"]]
    assert git(["rev-parse", "--verify", "task/T-1"], repo_path({"id": str(back["id"])}))
    assert client.delete(f"{API}/project-archives/{archive}").status_code == 204


def test_removing_without_a_backup_needs_the_name(client, active):  # noqa: F811
    project, _ = active
    refused = client.post(f"{API}/projects/{project['id']}/remove", json={"keep_backup": False, "confirm": "wrong"})
    assert refused.status_code == 422
    name = client.get(f"{API}/projects/{project['id']}").json()["name"]
    gone = client.post(f"{API}/projects/{project['id']}/remove", json={"keep_backup": False, "confirm": name})
    assert gone.status_code == 200 and gone.json()["backup"] is None
    assert client.get(f"{API}/projects/{project['id']}").status_code == 404


def test_an_idle_project_is_released_after_the_chosen_days(client, active):  # noqa: F811
    from app.db.session import SessionLocal
    from app.services import project_lifecycle
    project, _ = active
    assert client.put(f"{API}/projects/{project['id']}/resources/settings",
                      json={"auto_release_days": 400}).status_code == 422
    saved = client.put(f"{API}/projects/{project['id']}/resources/settings", json={"auto_release_days": 3}).json()
    assert saved["auto_release_days"] == 3
    with SessionLocal() as db:
        assert project_lifecycle.release_idle(db, datetime.now(timezone.utc) + timedelta(days=1)) == []
        name = client.get(f"{API}/projects/{project['id']}").json()["name"]
        assert name in project_lifecycle.release_idle(db, datetime.now(timezone.utc) + timedelta(days=4))
    assert state(client, project)["state"] == "released"
