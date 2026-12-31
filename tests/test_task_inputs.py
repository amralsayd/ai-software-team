"""Linked inputs: the owner links another task's attachment (a logo made for T-a) to a task as input; the task's design
roles and its developer receive it."""
import uuid

from tests.test_analysis import wait_for_run
from tests.test_design_chain import graphics, wait_until
from tests.test_graphics import simulated  # noqa: F401  (fixture)

API = "/api/v1"


def test_link_another_tasks_logo_as_input(client, simulated):  # noqa: F811
    project = client.post(f"{API}/projects", json={"name": "Linked inputs", "skip_inception": True,
                                                   "analysis_options": {"graphic_designer": True}}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "Logo on the sign-in screen"})
    r = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{r['approval_id']}/decision", json={"decision": "approve"})
    keys = [t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]]
    source, target = keys[0], keys[1]

    client.post(f"{API}/projects/{pid}/tasks/{source}/graphics", json={"role": "graphic_designer", "kind": "logo", "variants": 2})
    data = wait_until(lambda: (lambda d: d if d["runs"] and d["runs"][0]["status"] == "completed" else None)(graphics(client, pid, source)))
    logo, other = data["runs"][0]["assets"][:2]
    client.post(f"{API}/design-assets/{logo['id']}/select")

    base = f"{API}/projects/{pid}/tasks/{target}/inputs"
    listed = client.get(base).json()
    assert listed["linked"] == [] and listed["available"][0]["design_asset_id"] == logo["id"]  # chosen designs first
    assert {a["design_asset_id"] for a in listed["available"]} == {logo["id"], other["id"]}
    # an attachment of the task itself cannot be linked to it; one from outside the project is not found
    assert client.post(f"{API}/projects/{pid}/tasks/{source}/inputs", json={"design_asset_id": logo["id"]}).status_code == 409
    assert client.post(base, json={"design_asset_id": str(uuid.uuid4())}).status_code == 404

    added = client.post(base, json={"design_asset_id": logo["id"], "note": "The logo in the header"})
    assert added.status_code == 200
    body = added.json()
    item = body["linked"][0]
    assert item["available"] and item["task"] == source and item["name"] == logo["name"] and item["note"] == "The logo in the header"
    assert item["files"] and all(f.startswith(f"assets/design/{source}/") for f in item["files"])
    assert logo["id"] not in {a["design_asset_id"] for a in body["available"]}
    assert client.post(base, json={"design_asset_id": logo["id"]}).status_code == 409  # already linked

    # the task's design roles receive it, with the SVG
    preview = client.post(f"{API}/projects/{pid}/tasks/{target}/graphics/preview", json={"role": "graphic_designer"}).json()
    message = preview["user_message"]
    assert "# Attachments from other tasks that the owner linked to this task" in message
    assert f"“{logo['name']}” from {source}" in message and "How to use it (the owner): The logo in the header" in message
    assert "<svg" in message.split("# Attachments from other tasks")[1]
    # the details dialog lists it
    details = client.get(f"{API}/projects/{pid}/backlog-items/{target}").json()
    assert [i["design_asset_id"] for i in details["linked_inputs"]] == [logo["id"]]

    # the developer gets the files in the task's worktree, and the paths in its context
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services import task_inputs

    class Ws:
        def __init__(self):
            self.files = {}

        def write_bytes(self, path, data):
            self.files[path] = data

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.project_id == pid, Task.key == target).one()
        ws = Ws()
        assert sorted(task_inputs.inject(db, task, ws)) == sorted(item["files"])
        assert ws.files[next(f for f in item["files"] if f.endswith(".svg"))].startswith(b"<svg")
        lines = "\n".join(task_inputs.context_lines(db, task, with_content=False))
        assert item["files"][0] in lines and "<svg" not in lines

    # a removed design shows as no longer available and is skipped
    client.post(base, json={"design_asset_id": other["id"]})
    assert client.delete(f"{API}/design-assets/{other['id']}").status_code == 204
    linked = {i["design_asset_id"]: i for i in client.get(base).json()["linked"]}
    assert linked[other["id"]]["available"] is False and linked[logo["id"]]["available"] is True
    with SessionLocal() as db:
        task = db.query(Task).filter(Task.project_id == pid, Task.key == target).one()
        assert other["name"] not in "\n".join(task_inputs.context_lines(db, task)) or other["name"] == logo["name"]

    # unlinking
    assert client.delete(f"{base}/{other['id']}").json()["linked"][0]["design_asset_id"] == logo["id"]
    assert client.delete(f"{base}/{other['id']}").status_code == 404
    assert client.delete(f"{base}/{logo['id']}").json()["linked"] == []
    history = client.get(f"{API}/projects/{pid}/audit", params={"limit": 50})
    if history.status_code == 200:
        assert any(e["action"] == "task.input_linked" for e in history.json())
