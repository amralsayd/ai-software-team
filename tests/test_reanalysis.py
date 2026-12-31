"""Re-analysing an approved requirement with every agent: the approved backlog stays in force meanwhile; approving
the new analysis updates the epics, stories and tasks in place (same keys), adds new ones and retires the rest."""
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"


def backlog_of(client, pid):
    return client.get(f"{API}/projects/{pid}/backlog").json()


def test_reanalyse_an_approved_requirement_and_override_its_backlog(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Re-analyse", "skip_inception": True}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        first = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        client.post(f"{API}/approvals/{first['approval_id']}/decision", json={"decision": "approve"})
        before = backlog_of(client, pid)
        story = before[0]["stories"][0]
        tasks = [t["key"] for t in story["tasks"]]
        all_tasks = [t["key"] for f in before for s in f["stories"] for t in s["tasks"]]
        assert len(tasks) >= 2

        # an approved requirement can be analysed again, by every agent, with what should change
        started = client.post(f"{API}/projects/{pid}/requirements/R-1/analyze", json={"feedback": "Also scan QR codes"})
        assert started.status_code == 202, started.text
        revision = wait_for_run(client, started.json()["id"])
        assert revision["status"] == "awaiting_approval" and revision["revises_run_id"] == first["id"]
        assert [s["status"] for s in revision["steps"]].count("reused") == 0  # every agent ran again
        assert [f["key"] for f in backlog_of(client, pid)] == [before[0]["key"]]  # the approved backlog is still in force
        runs = client.get(f"{API}/projects/{pid}/agent-runs", params={"limit": 50}).json()
        po = next(r for r in runs if r["workflow_run_id"] == revision["id"] and r["agent_key"] == "product_owner")
        sm = next(r for r in runs if r["workflow_run_id"] == revision["id"] and r["agent_key"] == "scrum_master")
        po_message = client.get(f"{API}/agent-runs/{po['id']}").json()["attempts"][0]["user_message"]
        sm_message = client.get(f"{API}/agent-runs/{sm['id']}").json()["attempts"][0]["user_message"]
        assert "Also scan QR codes" in po_message and "# The approved backlog of this requirement" in po_message
        assert f"Task {tasks[0]}" in sm_message and f"Task {tasks[0]}" not in po_message

        # the revision renames its story and drops one task before the owner approves
        from app.db.session import SessionLocal
        from app.models.backlog import Feature, Task
        with SessionLocal() as db:
            feature = db.query(Feature).filter(Feature.workflow_run_id == revision["id"]).first()
            new_story = feature.stories[0]
            new_story.title = "Scan barcodes and QR codes"
            dropped = new_story.tasks[-1]
            db.delete(dropped)
            db.commit()
        decision = client.post(f"{API}/approvals/{revision['approval_id']}/decision", json={"decision": "approve"})
        assert decision.status_code == 200, decision.text
        replaced = client.get(f"{API}/workflow-runs/{revision['id']}").json()["replaced"]
        after = backlog_of(client, pid)
        assert [f["key"] for f in after] == [before[0]["key"]]  # the same epic
        kept = after[0]["stories"][0]
        assert kept["key"] == story["key"] and kept["title"] == "Scan barcodes and QR codes"  # updated in place
        assert [t["key"] for t in kept["tasks"] if t["status"] != "cancelled"] == tasks[:-1]  # same task keys
        assert {t["key"]: t["status"] for t in kept["tasks"]}[tasks[-1]] == "cancelled"  # the dropped one
        assert replaced["cancelled_tasks"] == [tasks[-1]] and replaced["added"] == []
        assert set(tasks[:-1]) <= set(replaced["updated"])
        with SessionLocal() as db:
            assert db.query(Task).filter(Task.project_id == pid, Task.key == tasks[-1]).one().status == "cancelled"
            keys = [t.key for t in db.query(Task).filter(Task.project_id == pid).all()]
            assert sorted(keys) == sorted(all_tasks)  # the same tasks: no copies of the revision left behind
        # the task's history records the update
        events = client.get(f"{API}/projects/{pid}/backlog-items/{tasks[0]}").json()["history"]
        assert any("Updated by the revised analysis" in str(e) for e in events)
        # and it can be re-analysed again
        again = client.post(f"{API}/projects/{pid}/requirements/R-1/analyze")
        assert again.status_code == 202 and wait_for_run(client, again.json()["id"])["revises_run_id"] == revision["id"]
    finally:
        set_provider_override(None)


def test_a_skipped_agent_uses_its_earlier_output(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Skip with output", "skip_inception": True}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        url = f"{API}/projects/{pid}/requirements/R-1/analyze"
        # first analysis skips the UX Designer: nothing earlier to use, so it gives an empty output
        first = wait_for_run(client, client.post(url, json={"models": {"skip": ["ux_designer"]}}).json()["id"])
        ux = next(s for s in first["steps"] if s["agent_key"] == "ux_designer")
        assert ux["status"] == "skipped" and ux["earlier_output_from"] is None and ux["agent_run_id"] is None
        client.post(f"{API}/approvals/{first['approval_id']}/decision", json={"decision": "reject"})
        # an analysis where it runs
        second = wait_for_run(client, client.post(url).json()["id"])
        ran = next(s for s in second["steps"] if s["agent_key"] == "ux_designer")
        assert ran["status"] == "succeeded"
        client.post(f"{API}/approvals/{second['approval_id']}/decision", json={"decision": "approve"})
        # skipped again: its output from the approved analysis goes on to the next agents
        third = wait_for_run(client, client.post(url, json={"models": {"skip": ["ux_designer"]}}).json()["id"])
        ux = next(s for s in third["steps"] if s["agent_key"] == "ux_designer")
        assert ux["status"] == "skipped" and ux["earlier_output_from"] is not None
        assert ux["agent_run_id"] == ran["agent_run_id"]  # "Earlier input and output" opens the run that produced it
        from app.db.session import SessionLocal
        from app.models.workflow import WorkflowRun
        with SessionLocal() as db:
            snaps = {r.id: r.state_snapshot for r in db.query(WorkflowRun).filter(WorkflowRun.project_id == pid)}
            import uuid
            assert snaps[uuid.UUID(third["id"])]["outputs"]["ux_designer"] == snaps[uuid.UUID(second["id"])]["outputs"]["ux_designer"]
            assert snaps[uuid.UUID(third["id"])]["outputs"]["ux_designer"]["story_specs"]  # not the empty output
        runs = client.get(f"{API}/projects/{pid}/agent-runs", params={"limit": 50}).json()
        sa = next(r for r in runs if r["workflow_run_id"] == third["id"] and r["agent_key"] == "solution_architect")
        message = client.get(f"{API}/agent-runs/{sa['id']}").json()["attempts"][0]["user_message"]
        assert "# Output of the UX Designer (skipped this time: its output from an earlier analysis" in message
        assert "# Skipped agents" not in message
    finally:
        set_provider_override(None)


def test_owner_chooses_what_the_reanalysis_overrides(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Choose override", "skip_inception": True}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        url = f"{API}/projects/{pid}/requirements/R-1/analyze"
        first = wait_for_run(client, client.post(url).json()["id"])
        client.post(f"{API}/approvals/{first['approval_id']}/decision", json={"decision": "approve"})
        story = backlog_of(client, pid)[0]["stories"][0]
        t1, t2 = [t["key"] for t in story["tasks"]][:2]
        # T-1 has progress (started)
        assert client.post(f"{API}/projects/{pid}/tasks/{t1}/transition", json={"to": "blocked", "note": "waiting"}).status_code == 200
        titles = {t["key"]: t["title"] for t in story["tasks"]}

        revision = wait_for_run(client, client.post(url).json()["id"])
        from app.db.session import SessionLocal
        from app.models.backlog import Feature, Task
        with SessionLocal() as db:  # the revision drops its last task of the story, renames all, and adds one
            new_story = db.query(Feature).filter(Feature.workflow_run_id == revision["id"]).first().stories[0]
            for t in new_story.tasks:
                t.title = t.title + " (revised)"
            db.delete(new_story.tasks[-1])
            new_story.tasks.append(Task(project_id=new_story.project_id, key="T-900", title="Brand new task", type="frontend",
                                        description="new", acceptance_criteria=[], estimate_points=1))
            db.commit()
        plan = client.get(f"{API}/workflow-runs/{revision['id']}/override-plan").json()["items"]
        by = {(i["old"] or i["new"])["key"]: i for i in plan}
        assert by[t1]["situation"] == "matched" and by[t1]["default"] == "keep" and by[t1]["old"]["progress"]["has_work"]
        assert by[t2]["default"] == "update" and by[t2]["old"]["progress"]["status"] == "backlog"
        last = story["tasks"][-1]["key"]
        assert by[last]["situation"] == "removed" and by[last]["default"] == "retire"
        assert by["T-900"]["situation"] == "new" and by["T-900"]["options"] == ["add", "skip"]
        epic = next(i for i in plan if i["kind"] == "epic")
        assert t1 in epic["old"]["progress"]["tasks_with_work"]

        # the owner: replace the started T-1 anyway, keep T-2 as it is, keep the removed task, do not add the new one
        choices = {by[t1]["id"]: "update", by[t2]["id"]: "keep", by[last]["id"]: "keep", by["T-900"]["id"]: "skip"}
        decided = client.post(f"{API}/approvals/{revision['approval_id']}/decision",
                              json={"decision": "approve", "override_choices": choices})
        assert decided.status_code == 200, decided.text
        replaced = client.get(f"{API}/workflow-runs/{revision['id']}").json()["replaced"]
        assert t1 in replaced["updated"] and t2 in replaced["kept"] and last in replaced["kept"]
        assert replaced["not_added"] == ["T-900"] and replaced["cancelled_tasks"] == []
        tasks = {t["key"]: t for s in backlog_of(client, pid)[0]["stories"] for t in s["tasks"]}
        assert tasks[t1]["title"].endswith("(revised)") and tasks[t1]["status"] == "blocked"  # updated, status kept
        assert tasks[t2]["title"] == titles[t2]  # kept unchanged
        others = backlog_of(client, pid)[0]["stories"][1]["tasks"]  # another story: updated by default (same titles)
        assert others and all(t["key"] in replaced["updated"] for t in others)
        assert tasks[last]["status"] == "backlog" and "T-900" not in tasks  # kept; not added
        assert client.get(f"{API}/workflow-runs/{revision['id']}/override-plan").json()["items"] == []  # decided
    finally:
        set_provider_override(None)
