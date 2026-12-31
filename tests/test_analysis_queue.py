"""Requirements are analysed one at a time: one in progress, the others pending; pending ones can be cancelled, the
running one stopped, or everything at once; each finished card shows its result."""
import threading
import time

import pytest

from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"


class Gated(SimulationProvider):
    """The simulator, but every call waits until the test opens the gate."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()

    def generate(self, **kwargs):
        assert self.gate.wait(timeout=20), "the test never opened the gate"
        return super().generate(**kwargs)


@pytest.fixture()
def gated():
    provider = Gated()
    set_provider_override(provider)
    yield provider
    provider.gate.set()
    set_provider_override(None)


def cards(client, project):
    return {r["key"]: r for r in client.get(f"{API}/projects/{project['id']}/requirements").json()}


def wait_until(check, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition never met")


def test_one_at_a_time_cancel_stop_and_results(client, gated):
    project = client.post(f"{API}/projects", json={"name": "Queue", "skip_inception": True}).json()
    for title in ("Scan", "History", "Lists", "Share"):
        client.post(f"{API}/projects/{project['id']}/requirements", json={"title": title, "description": f"{title} prices"})
    started = client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={"keys": ["R-1", "R-2", "R-3"]}).json()
    assert [s["key"] for s in started["started"]] == ["R-1", "R-2", "R-3"]
    c = cards(client, project)
    assert [c[k]["analysis_status"] for k in ("R-1", "R-2", "R-3", "R-4")] == ["analyzing", "pending", "pending", "not_analyzed"]
    assert c["R-1"]["analysis"]["state"] == "in_progress" and c["R-1"]["analysis"]["agent"] == "Product Owner"
    assert (c["R-2"]["analysis"]["position"], c["R-3"]["analysis"]["position"]) == (1, 2)

    # cancel a pending card: it goes back to where it was, and never runs
    stopped = client.post(f"{API}/workflow-runs/{c['R-3']['analysis']['workflow_run_id']}/stop").json()
    assert stopped["status"] == "cancelled"
    c = cards(client, project)
    assert c["R-3"]["analysis_status"] == "not_analyzed" and "Cancelled" in c["R-3"]["analysis"]["error"]

    gated.gate.set()  # R-1 finishes, then R-2 starts
    first = wait_for_run(client, c["R-1"]["analysis"]["workflow_run_id"])
    assert first["status"] == "awaiting_approval"
    second = wait_for_run(client, c["R-2"]["analysis"]["workflow_run_id"])
    assert second["status"] == "awaiting_approval"
    runs = client.get(f"{API}/projects/{project['id']}/agent-runs", params={"limit": 50}).json()
    r1_end = max(r["finished_at"] for r in runs if r["workflow_run_id"] == first["id"])
    r2_start = min(r["started_at"] for r in runs if r["workflow_run_id"] == second["id"])
    assert r2_start >= r1_end  # strictly one after the other
    assert not any(r["workflow_run_id"] == c["R-3"]["analysis"]["workflow_run_id"] for r in runs)

    # the finished card shows its result
    result = cards(client, project)["R-1"]["analysis"]["result"]
    assert result["features"] >= 1 and result["tasks"] >= 1 and result["points"] > 0 and result["summary"]
    assert result["models"] and result["decision"] == "pending" and result["report_id"]

    # stop the whole process: the pending card is cancelled, the one in progress is stopped
    gated.gate.clear()
    client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={"keys": ["R-3", "R-4"]})
    wait_until(lambda: cards(client, project)["R-3"]["analysis_status"] == "analyzing")
    response = client.post(f"{API}/projects/{project['id']}/requirements/analysis/stop").json()
    assert response == {"cancelled": ["R-4"], "stopping": ["R-3"]}
    gated.gate.set()
    c = wait_until(lambda: (lambda x: x if x["R-3"]["analysis_status"] == "failed" else None)(cards(client, project)))
    assert "Stopped by" in c["R-3"]["analysis"]["error"] and c["R-4"]["analysis_status"] == "not_analyzed"
    assert client.post(f"{API}/projects/{project['id']}/requirements/analysis/stop").json() == {"cancelled": [], "stopping": []}


@pytest.mark.parametrize("language", ["en", "ar"])
def test_each_requirement_gets_its_own_questions(client, language):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Questions", "skip_inception": True, "language": language}).json()
        items = ([("Scan a barcode", "The shopper scans the barcode with the camera, then sees the price"),
                  ("Price history", "Show the lowest and highest price paid, with the purchase dates")] if language == "en" else
                 [("مسح بار كود المنتج", "يمسح المتسوق الباركود بالكاميرا ثم يرى السعر"),
                  ("سجل الأسعار", "عرض أقل وأعلى سعر دُفع مع تواريخ الشراء")])
        for title, description in items:
            client.post(f"{API}/projects/{project['id']}/requirements", json={"title": title, "description": description})
        client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={"keys": ["R-1", "R-2"]})
        c = wait_until(lambda: (lambda x: x if all(r["analysis_status"] == "awaiting_approval" for r in x.values()) else None)(
            cards(client, project)))
        asked = {}
        for key, (title, _) in zip(("R-1", "R-2"), items):
            run = client.get(f"{API}/workflow-runs/{c[key]['analysis']['workflow_run_id']}").json()
            asked[key] = [q["question"] for q in run["questions"]]
            assert asked[key] and all(key in q for q in asked[key])  # every question names its own requirement
            assert any(title in q for q in asked[key])
            assert {q["asked_by"] for q in run["questions"]} == {"product_owner", "business_analyst"}
        assert not set(asked["R-1"]) & set(asked["R-2"])  # no question is shared between the two requirements
    finally:
        set_provider_override(None)


def test_rerun_one_agent_keeps_the_others(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Rerun", "skip_inception": True}).json()
        client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        first = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
        assert first["status"] == "awaiting_approval"
        url = f"{API}/workflow-runs/{first['id']}/rerun-agent"
        assert client.post(url, json={"agent_key": "nobody"}).status_code == 422
        response = client.post(url, json={"agent_key": "ux_designer",
                                          "choice": {"provider": "simulation", "model": "claude-sonnet-5-5"}})
        assert response.status_code == 202, response.text
        new = wait_for_run(client, response.json()["id"])
        assert new["status"] == "awaiting_approval" and new["rerun_agent"] == "ux_designer"
        assert {s["agent_key"]: s["status"] for s in new["steps"]} == {
            "product_owner": "reused", "business_analyst": "reused", "ux_designer": "succeeded",
            "solution_architect": "reused", "qa_tester": "reused", "scrum_master": "reused"}
        assert new["models"]["agents"]["ux_designer"]["model"] == "claude-sonnet-5-5"  # the model chosen for the rerun
        runs = client.get(f"{API}/projects/{project['id']}/agent-runs", params={"limit": 50}).json()
        assert [r["agent_key"] for r in runs if r["workflow_run_id"] == new["id"]] == ["ux_designer"]  # only it ran
        old = next(s for s in new["steps"] if s["agent_key"] == "product_owner")
        assert old["agent_run_id"] == next(s for s in first["steps"] if s["agent_key"] == "product_owner")["agent_run_id"]
        approvals = {a["workflow_run_id"]: a["status"] for a in client.get(f"{API}/projects/{project['id']}/approvals").json()}
        assert approvals == {first["id"]: "superseded", new["id"]: "pending"}
        assert client.post(url, json={"agent_key": "qa_tester"}).status_code == 409  # replaced: rerun from the new one
        card = cards(client, project)["R-1"]
        assert card["analysis_status"] == "awaiting_approval" and card["analysis"]["result"]["tasks"] >= 1
        client.post(f"{API}/approvals/{new['approval_id']}/decision", json={"decision": "approve"})
        backlog = client.get(f"{API}/projects/{project['id']}/backlog").json()
        assert len(backlog) == 1  # the replaced draft backlog was discarded
    finally:
        set_provider_override(None)


def test_rerun_on_an_approved_card_updates_the_backlog_in_place_on_approval(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Revise", "skip_inception": True}).json()
        pid = project["id"]
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        first = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        client.post(f"{API}/approvals/{first['approval_id']}/decision", json={"decision": "approve"})
        tasks = [t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]]
        assert client.post(f"{API}/projects/{pid}/tasks/{tasks[0]}/transition", json={"to": "blocked", "note": "waiting"}).status_code == 200

        # rerun one agent of the approved analysis: the approved backlog stays in force meanwhile
        url = f"{API}/workflow-runs/{first['id']}/rerun-agent"
        revision = wait_for_run(client, client.post(url, json={"agent_key": "scrum_master"}).json()["id"])
        assert revision["status"] == "awaiting_approval" and revision["revises_run_id"] == first["id"]
        assert [s["status"] for s in revision["steps"]].count("reused") == 5
        assert len(client.get(f"{API}/projects/{pid}/backlog").json()) == 1  # still only the approved feature
        client.post(f"{API}/approvals/{revision['approval_id']}/decision", json={"decision": "reject"})
        assert cards(client, project)["R-1"]["analysis_status"] == "approved"  # rejected: the approved one stays

        # rerun again from the approved analysis, and approve: the same epics, stories and tasks are updated in place
        revision = wait_for_run(client, client.post(url, json={"agent_key": "scrum_master"}).json()["id"])
        decision = client.post(f"{API}/approvals/{revision['approval_id']}/decision", json={"decision": "approve"})
        assert decision.status_code == 200, decision.text
        approved = client.get(f"{API}/workflow-runs/{revision['id']}").json()
        replaced = approved["replaced"]
        # the blocked task has progress: kept as it is by default; the others are updated
        assert set(tasks[1:]) <= set(replaced["updated"]) and tasks[0] in replaced["kept"]
        assert replaced["cancelled_tasks"] == [] and replaced["added"] == []
        backlog = client.get(f"{API}/projects/{pid}/backlog").json()
        assert len(backlog) == 1 and backlog[0]["key"] == "F-1"  # the same epic, updated
        after = {t["key"]: t for s in backlog[0]["stories"] for t in s["tasks"]}
        assert sorted(after) == sorted(tasks) and after[tasks[0]]["status"] == "blocked"  # a started task keeps its status
        assert cards(client, project)["R-1"]["analysis_status"] == "approved"
        assert client.post(url, json={"agent_key": "qa_tester"}).status_code == 409  # replaced: rerun from the new one
        again = client.post(f"{API}/workflow-runs/{revision['id']}/rerun-agent", json={"agent_key": "qa_tester"})
        assert again.status_code == 202 and wait_for_run(client, again.json()["id"])["status"] == "awaiting_approval"
    finally:
        set_provider_override(None)


def test_context_is_compact_and_only_has_the_earlier_agents(client, monkeypatch):
    from app.agents import context
    from app.core.config import settings
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Compact", "skip_inception": True, "language": "ar"}).json()
        client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "مسح بار كود المنتج", "description": "يمسح المتسوق الباركود"})
        first = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
        attempts = lambda run, key: client.get(  # noqa: E731
            f"{API}/agent-runs/{next(s for s in run['steps'] if s['agent_key'] == key)['agent_run_id']}").json()["attempts"]
        qa = attempts(first, "qa_tester")[0]["user_message"]
        assert "\\u0" not in qa and "مسح بار كود المنتج" in qa  # real Arabic text, not \uXXXX escapes
        assert '"stories":[' in qa or '"features":[' in qa  # compact JSON, no indentation
        assert "# Output of the Solution Architect" in qa and "# Output of the Scrum Master" not in qa

        # a rerun agent does not see the agents after it, and an over-long context is shortened to the budget
        monkeypatch.setattr(settings, "agent_context_max_chars", 3000)
        rerun = client.post(f"{API}/workflow-runs/{first['id']}/rerun-agent", json={"agent_key": "ux_designer"})
        new = wait_for_run(client, rerun.json()["id"])
        ux = attempts(new, "ux_designer")[0]["user_message"]
        assert "# Output of the Business Analyst" in ux
        assert not any(f"# Output of the {n}" in ux for n in ("Solution Architect", "QA Engineer", "Scrum Master"))
        assert "were shortened to fit the prompt limit" in ux
    finally:
        set_provider_override(None)

    text, shortened = context.fit({"a": "x" * 5000, "b": list(range(500))}, 1200)
    assert shortened and len(text) <= 1200 and '"a":"xxx' in text and "more" in text


def test_quality_level_skipped_agents_times_and_digests(client):
    set_provider_override(SimulationProvider())
    try:
        project = client.post(f"{API}/projects", json={"name": "Options", "skip_inception": True,
                                                       "analysis_options": {"quality": "functional", "skip": ["scrum_master"]}}).json()
        pid = project["id"]
        assert project["analysis_options"] == {"quality": "functional", "skip": ["scrum_master"], "graphic_designer": False,
                                               "task_ux_designer": False, "ui_designer": False, "testing": "basic",
                                               "agent_work": "folder"}
        assert client.patch(f"{API}/projects/{pid}", json={"analysis_options": {"quality": "strictest"}}).status_code == 422
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Scan", "description": "Scan a barcode"})
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "History", "description": "Price history"})
        run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
        assert run["status"] == "awaiting_approval"
        steps = {s["agent_key"]: s for s in run["steps"]}
        assert steps["scrum_master"]["status"] == "skipped" and steps["scrum_master"]["agent_run_id"] is None
        assert all(steps[k]["duration_seconds"] is not None for k in steps if k != "scrum_master")  # time per agent
        attempts = lambda key: client.get(f"{API}/agent-runs/{steps[key]['agent_run_id']}").json()["attempts"][0]["user_message"]  # noqa: E731
        qa = attempts("qa_tester")
        assert "# Quality level chosen by the owner: functional" in qa and "Add no criteria" in qa
        assert '"microcopy"' not in qa and '"concepts"' not in qa.split("# Output of the Product Owner")[1]  # digests
        runs = client.get(f"{API}/projects/{pid}/agent-runs").json()
        assert not any(r["agent_key"] == "scrum_master" and r["workflow_run_id"] == run["id"] for r in runs)
        console = client.get(f"{API}/workflow-runs/{run['id']}/console").json()["lines"]
        assert any("Scrum Master skipped" in l["text"] for l in console)

        # skip an agent for one run only; later agents are told and do not get its output
        assert client.post(f"{API}/projects/{pid}/requirements/R-2/analyze",
                           json={"models": {"skip": ["nobody"]}}).status_code == 422
        run2 = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-2/analyze",
                                                json={"models": {"skip": ["ux_designer"]}}).json()["id"])
        steps2 = {s["agent_key"]: s for s in run2["steps"]}
        assert steps2["ux_designer"]["status"] == "skipped" and steps2["scrum_master"]["status"] == "skipped"
        sa = client.get(f"{API}/agent-runs/{steps2['solution_architect']['agent_run_id']}").json()["attempts"][0]["user_message"]
        assert "# Skipped agents" in sa and "UX Designer" in sa and "# Output of the UX Designer" not in sa

        # quality off: the QA Engineer does not run
        client.patch(f"{API}/projects/{pid}", json={"analysis_options": {"quality": "off", "skip": []}})
        client.post(f"{API}/projects/{pid}/requirements", json={"title": "Lists", "description": "Shopping lists"})
        run3 = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-3/analyze").json()["id"])
        assert {s["agent_key"]: s["status"] for s in run3["steps"]}["qa_tester"] == "skipped"
        assert {s["agent_key"]: s["status"] for s in run3["steps"]}["scrum_master"] == "succeeded"
        sm = client.get(f"{API}/agent-runs/{next(s for s in run3['steps'] if s['agent_key'] == 'scrum_master')['agent_run_id']}").json()
        assert '"microcopy"' not in sm["attempts"][0]["user_message"]  # the Scrum Master gets screen names only
    finally:
        set_provider_override(None)
