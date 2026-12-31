"""Epics, stories and tasks carry when they were created and last changed, and a requirement shows what its analysis
produced."""
import time

from tests.test_sprints import backlog, move, plan  # noqa: F401  (fixture)

API = "/api/v1"


def test_dates_on_backlog_items_and_the_requirement_shows_its_epics_stories_and_tasks(client, backlog):  # noqa: F811
    pid = backlog["id"]
    epics = client.get(f"{API}/projects/{pid}/backlog").json()
    epic = epics[0]
    story = epic["stories"][0]
    task = next(t for e in epics for s in e["stories"] for t in s["tasks"] if t["key"] == "T-4")
    for item in (epic, story, task):
        assert item["created_at"] and item["updated_at"] and item["updated_at"] >= item["created_at"]
    before = task["updated_at"]
    time.sleep(0.05)
    sprint = plan(client, backlog, capacity=20)
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    after = next(t for e in client.get(f"{API}/projects/{pid}/backlog").json() for s in e["stories"] for t in s["tasks"]
                 if t["key"] == "T-4")
    assert after["status"] == "ready" and after["updated_at"] > before and after["created_at"] == task["created_at"]

    requirements = {r["key"]: r for r in client.get(f"{API}/projects/{pid}/requirements").json()}
    produced = requirements["R-2"]["produced"]
    assert produced and produced["tasks"] == 6 and produced["stories"] >= 1
    keys = {t["key"] for e in produced["epics"] for s in e["stories"] for t in s["tasks"]}
    assert {"T-1", "T-2", "T-3", "T-4", "T-5", "T-6"} == keys
    assert all(e["key"].startswith("F-") or e["key"].startswith("E-") for e in produced["epics"])
    assert requirements["R-1"]["produced"] is None  # not analysed
