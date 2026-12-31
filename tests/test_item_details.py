"""The details dialog of a backlog item: description, requirement, parent and children, attachments, history, the
agent outputs that produced it, and the runs that worked on it."""
import time

from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"


def test_epic_story_and_task_details(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Details", "skip_inception": True,
                                                       "analysis_options": {"graphic_designer": True}}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "A logo and app icon"})
        run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve", "comment": "Looks right"})
        epic = client.get(f"{API}/projects/{pid}/backlog").json()[0]
        story = epic["stories"][0]
        task = next(t for t in story["tasks"] if t["type"] == "frontend")
        client.post(f"{API}/projects/{pid}/tasks/{task['key']}/transition", json={"to": "blocked", "note": "Waiting for the logo"})
        client.post(f"{API}/projects/{pid}/tasks/{task['key']}/graphics", json={"kind": "logo", "variants": 1})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            g = client.get(f"{API}/projects/{pid}/tasks/{task['key']}/graphics").json()
            if g["runs"][0]["status"] not in ("queued", "running"):
                break
            time.sleep(0.1)
        client.post(f"{API}/design-assets/{g['runs'][0]['assets'][0]['id']}/select")

        e = client.get(f"{API}/projects/{pid}/backlog-items/{epic['key']}").json()
        assert e["type"] == "epic" and e["details"]["business_value"] and e["requirement"]["key"] == "R-1"
        assert [c["key"] for c in e["children"]] == [s["key"] for s in epic["stories"]] and e["children"][0]["tasks"]
        assert e["agent_outputs"][0]["agent_key"] == "product_owner" and e["agent_outputs"][0]["output"]["title"] == epic["title"]
        decision = next(h for h in e["history"] if h["kind"] == "decision")
        assert decision["text"] == "Analysis approved" and decision["note"] == "Looks right"
        assert e["runs"][0]["label"] == "Analysis of R-1" and len(e["runs"][0]["agents"]) == 6
        assert any(a["kind"] == "design" and a["task"] == task["key"] for a in e["attachments"])  # chosen design of a child

        s = client.get(f"{API}/projects/{pid}/backlog-items/{story['key']}").json()
        assert s["type"] == "story" and s["details"]["acceptance_criteria"] and s["parent"]["epic"]["key"] == epic["key"]
        agents = [o["agent_key"] for o in s["agent_outputs"]]
        assert agents[0] == "product_owner" and "qa_tester" in agents and "scrum_master" in agents
        assert {c["key"] for c in s["children"]} == {t["key"] for t in story["tasks"]}

        t = client.get(f"{API}/projects/{pid}/backlog-items/{task['key'].lower()}").json()
        assert t["type"] == "task" and t["details"]["status"] == "blocked" and t["parent"]["story"]["key"] == story["key"]
        assert t["agent_outputs"][0]["agent_key"] == "scrum_master" and t["agent_outputs"][0]["output"]["title"] == task["title"]
        assert t["agent_outputs"][0]["model"] and t["agent_outputs"][0]["agent_run_id"]
        moves = [h for h in t["history"] if h["kind"] == "status"]
        assert moves and moves[-1]["text"] == f"{task['key']}: backlog → blocked" and moves[-1]["note"] == "Waiting for the logo"
        assert [a["status"] for a in t["attachments"] if a["kind"] == "design"] == ["selected"]
        assert [r["label"] for r in t["runs"]] == ["Analysis of R-1", f"Design (graphic designer) for {task['key']}"]
        assert client.get(f"{API}/projects/{pid}/backlog-items/T-999").status_code == 404
        assert client.get(f"{API}/projects/{pid}/backlog-items/X-1").status_code == 404
    finally:
        set_provider_override(None)
