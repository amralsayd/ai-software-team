"""Custom sprints from chosen epics, stories and tasks; custom delivery phases from chosen epics."""
from tests.test_analysis import wait_for_run
from tests.test_graphics import simulated  # noqa: F401  (fixture)

API = "/api/v1"


def approved_project(client, name, requirements):
    project = client.post(f"{API}/projects", json={"name": name, "skip_inception": True}).json()
    pid = project["id"]
    for i, title in enumerate(requirements, 1):
        client.post(f"{API}/projects/{pid}/requirements", json={"title": title, "description": f"{title} for shoppers"})
        run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-{i}/analyze").json()["id"])
        client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    return pid


def tasks_of(client, pid):
    return {t["key"]: t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]}


def test_custom_sprint_from_chosen_items(client, simulated):  # noqa: F811
    pid = approved_project(client, "Custom sprint", ["Scan"])
    epic = client.get(f"{API}/projects/{pid}/backlog").json()[0]
    first, second = epic["stories"][0], epic["stories"][1]
    lone = second["tasks"][0]["key"]
    made = client.post(f"{API}/projects/{pid}/sprints/custom", json={
        "name": "My sprint", "goal": "Scanning works", "story_keys": [first["key"]], "task_keys": [lone], "length_days": 7})
    assert made.status_code == 201, made.text
    sprint = made.json()
    expected = [t["key"] for t in first["tasks"]] + [lone]
    assert sprint["key"] == "SP-1" and sprint["status"] == "approved" and sprint["name"] == "My sprint"
    assert sorted(sprint["planned"]) == sorted(expected) and sprint["not_ready"] == []
    tasks = tasks_of(client, pid)
    assert all(tasks[k]["status"] == "ready" and tasks[k]["sprint"] == "SP-1" for k in expected)
    # a task already planned cannot go in another sprint; the whole epic takes only what is still waiting
    taken = client.post(f"{API}/projects/{pid}/sprints/custom", json={"task_keys": [lone]})
    assert taken.status_code == 409 and "SP-1" in taken.json()["detail"]
    rest = client.post(f"{API}/projects/{pid}/sprints/custom", json={"epic_keys": [epic["key"]]}).json()
    assert rest["key"] == "SP-2" and sorted(rest["planned"]) == sorted(t["key"] for t in second["tasks"][1:])
    nothing = client.post(f"{API}/projects/{pid}/sprints/custom", json={"epic_keys": [epic["key"]]})
    assert nothing.status_code == 409 and "None of the chosen items" in nothing.json()["detail"]
    assert client.post(f"{API}/projects/{pid}/sprints/custom", json={"epic_keys": ["F-99"]}).status_code == 409
    # the sprint starts like any approved sprint
    assert client.post(f"{API}/sprints/{sprint['id']}/start").json()["status"] == "active"


def test_custom_delivery_phase_from_chosen_epics(client, simulated):  # noqa: F811
    pid = approved_project(client, "Custom phase", ["Scan", "History"])
    epics = [f["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json()]
    assert len(epics) == 2
    made = client.post(f"{API}/projects/{pid}/delivery-phases/custom", json={
        "name": "History first", "goal": "See past prices", "epic_keys": [epics[1]], "exit_criteria": ["History shows"]})
    assert made.status_code == 201, made.text
    phase = made.json()
    assert phase["epic_keys"] == [epics[1]] and phase["sprint_suggestions"]
    suggested = [k for s in phase["sprint_suggestions"] for k in s["task_keys"]]
    open_tasks = [t["key"] for t in client.get(f"{API}/projects/{pid}/backlog").json()[1]["stories"][0]["tasks"]]
    assert set(open_tasks) <= set(suggested)  # every open task of the epic is in a suggested sprint
    plan = client.get(f"{API}/projects/{pid}/delivery-plan").json()["current"]
    assert plan["status"] == "approved" and [p["key"] for p in plan["phases"]] == [phase["key"]]
    assert plan["phases"][0]["status"] == "active"
    # a second phase, placed next, takes both epics: the first phase loses its only epic and goes away
    second = client.post(f"{API}/projects/{pid}/delivery-phases/custom", json={
        "name": "Everything", "epic_keys": epics, "position": "next"}).json()
    plan = client.get(f"{API}/projects/{pid}/delivery-plan").json()["current"]
    assert second["key"] != phase["key"]  # the removed phase's key is not reused
    assert [p["key"] for p in plan["phases"]] == [second["key"]] and [e["key"] for e in plan["phases"][0]["epics"]] == epics
    assert client.post(f"{API}/projects/{pid}/delivery-phases/custom", json={"name": "x", "epic_keys": ["F-99"]}).status_code == 409
