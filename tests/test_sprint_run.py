"""Running a sprint with the agents (dependency order, stop, resume, restart), per-task agents, and versions."""
import re
import time
from pathlib import Path

import pytest

from app.core.config import settings
from app.llm.router import set_provider_override
from tests.test_analysis_queue import Gated
from app.execution.repo import git
from tests.test_execution import active, repo_path, simulated  # noqa: F401  (fixtures)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    from app.services import sprint_run
    monkeypatch.setattr(settings, "auto_quality", True)
    monkeypatch.setattr(sprint_run, "POLL_SECONDS", 0.05)
    yield
    # no run loop of this test may still touch the database when the next test resets it
    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    with SessionLocal() as db:
        for run in db.query(WorkflowRun).filter(WorkflowRun.workflow_type == sprint_run.WORKFLOW_TYPE,
                                               WorkflowRun.status.in_(("running", "waiting"))):
            run.status = "paused"
        db.commit()
    for thread in list(sprint_run._threads.values()):
        thread.join(timeout=15)
    time.sleep(0.3)


def state(client, sprint):
    return client.get(f"{API}/sprints/{sprint['id']}/run").json()


def wait_run(client, sprint, statuses, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = state(client, sprint)
        if data["run"] and data["run"]["status"] in statuses:
            return data
        time.sleep(0.1)
    raise AssertionError(data)


def console(client, run_id):
    return [line["text"] for line in client.get(f"{API}/workflow-runs/{run_id}/console").json()["lines"]]


def test_sprint_runs_in_dependency_order_and_makes_a_version(client, active, simulated):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    plan = state(client, sprint)["plan"]
    keys = [t["key"] for t in plan]
    assert keys.index("T-1") < keys.index("T-2")  # T-2 depends on T-1
    testing = next(t for t in plan if t["type"] == "testing")
    assert testing["agent"] == "backend_developer" and not testing["assigned"]  # no agent of its own: Backend Developer
    # the owner assigns another agent and a model to it
    assigned = client.put(f"{API}/projects/{pid}/tasks/{testing['key']}/agent", json={
        "agent": "frontend_developer", "provider": "simulation", "model": "claude-sonnet-5-5"})
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["agent"] == "frontend_developer"
    assert client.put(f"{API}/projects/{pid}/tasks/T-1/agent", json={"agent": "nobody"}).status_code == 422

    started = client.post(f"{API}/sprints/{sprint['id']}/run", json={"make_version": True})
    assert started.status_code == 202, started.text
    assert client.post(f"{API}/sprints/{sprint['id']}/run").status_code == 409  # already running
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert done["run"]["status"] == "succeeded", (done["run"]["message"], console(client, done["run"]["id"])[-5:])
    assert all(t["status"] == "done" for t in done["plan"])
    lines = console(client, done["run"]["id"])
    first_done = next(i for i, l in enumerate(lines) if l.startswith("✔ T-1 ") and "→ done" in l)
    t2_start = next(i for i, l in enumerate(lines) if l.startswith("▶ T-2 "))
    assert first_done < t2_start and "after T-1" in lines[t2_start]  # the dependent waited for T-1 to be done
    assert any(l.startswith(f"▶ {testing['key']} → Frontend Developer") for l in lines)
    executions = client.get(f"{API}/projects/{pid}/tasks/{testing['key']}/executions").json()
    assert executions[0]["agent_key"] == "frontend_developer"
    # the console carries each card's agent output (developer, reviewers, Tester), marked with the card
    full = client.get(f"{API}/workflow-runs/{done['run']['id']}/console").json()["lines"]
    agents = {l["agent_key"] for l in full if l["task"] == "T-1"}
    assert {"backend_developer", "tester"} <= agents, agents
    assert any(l["task"] == "T-1" and l["agent_key"] == "code_reviewer" for l in full)
    assert all(l["task"] is None for l in full if l["agent_key"] == "sprint_run")
    # each card's times: when it started and finished, how long it took (also in its "done" line)
    for t in done["plan"]:
        assert t["started_at"] and t["finished_at"] and t["seconds"] is not None and t["seconds"] >= 0, t
    assert re.search(r" · \d+ (s|m) \d*", lines[first_done] + " "), lines[first_done]

    # the new version: every task's change on top of the base branch, tagged, with its files in the project folder
    data = client.get(f"{API}/projects/{pid}/versions").json()
    assert data["current"] == "v1" and data["releasable"] == []
    v1 = data["versions"][0]
    assert v1["status"] == "ready", v1
    assert sorted(v1["task_keys"]) == sorted(keys) and v1["contents"][0]["stories"]
    repo = repo_path(project)
    assert "v1" in git(["tag"], repo) and "src/t1.py" in git(["ls-tree", "-r", "--name-only", "main"], repo)
    folders = data["folders"]
    assert (Path(folders["workspace"]) / "src" / "t1.py").is_file() and (Path(folders["workspace"]) / ".git").is_dir()
    assert (Path(folders["releases"]) / "v1" / "src" / "t1.py").is_file()
    # the project folder's own Git repository: develop checked out (the sprint merged in, then the version), main at
    # v1, a feature branch per task, the sprint branch, the tag
    ws = Path(folders["workspace"])
    assert git(["symbolic-ref", "--short", "HEAD"], ws) == "develop" and git(["status", "--porcelain"], ws) == ""
    develop_log = git(["log", "--first-parent", "--format=%s", "develop"], ws)
    assert "Merge sprint/SP-1 into develop" in develop_log and "Merge version v1 into develop" in develop_log
    assert git(["rev-parse", "develop"], ws) == git(["rev-parse", "develop"], repo)
    assert "v1" in sorted(git(["tag", "--contains", "v1"], ws).split()) and git(["merge-base", "--is-ancestor", "main", "develop"], ws) == ""
    branches = git(["branch", "--format=%(refname:short)"], ws).split()
    assert {f"feature/{k}" for k in keys} <= set(branches) and "sprint/SP-1" in branches, branches
    assert "v1" in git(["tag"], ws) and git(["rev-parse", "main"], ws) == git(["rev-parse", "main"], repo)
    assert "T-1:" in git(["log", "--format=%s", "feature/T-1"], ws)  # the developer agent's commit
    assert "Merge T-1 into sprint/SP-1" in git(["log", "--format=%s", "sprint/SP-1"], ws)
    assert git(["remote"], ws) == ""
    download = client.get(f"{API}/versions/{v1['id']}/download")
    assert download.status_code == 200 and download.content[:2] == b"PK"
    assert client.post(f"{API}/projects/{pid}/versions", json={"sprint_keys": ["SP-1"]}).status_code == 409  # all released

    # restart from scratch: every task ready again, its branches gone, the sprint's code back at develop
    restarted = client.post(f"{API}/sprints/{sprint['id']}/restart")
    assert restarted.status_code == 200, restarted.text
    assert all(t["status"] == "ready" for t in restarted.json()["plan"])
    assert not [b for b in git(["branch", "--format=%(refname:short)"], ws).split() if b.startswith("feature/")]
    assert "v1" in git(["tag"], ws) and git(["symbolic-ref", "--short", "HEAD"], ws) == "develop"
    assert "task/T-1" not in git(["branch", "--list", "task/*"], repo)
    assert git(["rev-parse", "sprint/SP-1"], repo) == git(["rev-parse", "develop"], repo)


def test_stop_and_resume_a_sprint_run(client, active):  # noqa: F811
    project, sprint = active
    gated = Gated()
    set_provider_override(gated)
    try:
        client.post(f"{API}/sprints/{sprint['id']}/run", json={"make_version": False})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:  # an agent is at work (held by the gate)
            plan = state(client, sprint)["plan"]
            if any(t["status"] == "in_progress" for t in plan):
                break
            time.sleep(0.05)
        stopped = client.post(f"{API}/sprints/{sprint['id']}/run/stop")
        assert stopped.status_code == 200 and stopped.json()["run"]["status"] in ("stopping", "paused")
        gated.gate.set()  # the agent's call returns; its answer is not used
        paused = wait_run(client, sprint, ("paused",))
        assert "Stopped by" in paused["run"]["message"], (paused["run"], console(client, paused["run"]["id"])[-5:])
        held = [t for t in paused["plan"] if t["status"] == "in_progress"]
        assert held  # the stopped task stays in progress
        execs = client.get(f"{API}/projects/{project['id']}/tasks/{held[0]['key']}/executions").json()
        assert execs[0]["status"] == "stopped"
    finally:
        gated.gate.set()
        set_provider_override(None)


def test_resume_goes_on_from_where_it_stopped(client, active, simulated):  # noqa: F811
    project, sprint = active
    client.post(f"{API}/sprints/{sprint['id']}/run", json={"make_version": False})
    client.post(f"{API}/sprints/{sprint['id']}/run/stop")
    wait_run(client, sprint, ("paused",))
    resumed = client.post(f"{API}/sprints/{sprint['id']}/run/resume")
    assert resumed.status_code == 202, resumed.text
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert done["run"]["status"] == "succeeded", (done["run"]["message"], console(client, done["run"]["id"])[-6:])
    assert all(t["status"] == "done" for t in done["plan"])
    assert any("Resumed by" in l for l in console(client, done["run"]["id"]))


def test_sprint_models_reach_every_agent_and_delete_the_sprint(client, active):  # noqa: F811
    # no provider override: the agents can only run because the sprint's models (simulated) reach every one of them
    project, sprint = active
    pid = project["id"]
    models = {"default": {"provider": "simulation", "model": "claude-sonnet-5-5"},
              "agents": {"tester": {"provider": "simulation", "model": "claude-haiku-5-5"}}}
    assert client.post(f"{API}/sprints/{sprint['id']}/run", json={"models": {"agents": {"nobody": models["default"]}}}).status_code == 422
    client.post(f"{API}/sprints/{sprint['id']}/run", json={"models": models, "make_version": False})
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert done["run"]["status"] == "succeeded" and done["sprint"]["models"]["default"]["model"] == "claude-sonnet-5-5"
    runs = client.get(f"{API}/projects/{pid}/agent-runs", params={"limit": 200}).json()
    used = {}
    for r in runs:
        if r["agent_key"] in ("backend_developer", "frontend_developer", "code_reviewer", "security_reviewer", "tester"):
            used.setdefault(r["agent_key"], set()).add(r["model"])
    assert used["tester"] == {"claude-haiku-5-5"}  # its own model in the sprint's choice
    assert used["backend_developer"] == {"claude-sonnet-5-5"} and used["code_reviewer"] == {"claude-sonnet-5-5"}

    # deleting: done tasks whose code is in no version would lose it
    refused = client.delete(f"{API}/sprints/{sprint['id']}")
    assert refused.status_code == 409 and "in no version yet" in refused.json()["detail"]
    forced = client.delete(f"{API}/sprints/{sprint['id']}", params={"force": "true"})
    assert forced.status_code == 200, forced.text
    assert forced.json()["deleted"] == "SP-1" and len(forced.json()["back_to_backlog"]) == 6
    assert all(s["key"] != "SP-1" for s in client.get(f"{API}/projects/{pid}/sprints").json()["sprints"])
    tasks = {t["key"]: t for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"]}
    assert all(t["status"] == "backlog" and not t["sprint"] for t in tasks.values())
    repo = repo_path(project)
    assert "sprint/SP-1" not in git(["branch", "--list"], repo) and "task/" not in git(["branch", "--list"], repo)


def test_deleting_a_released_sprint_keeps_its_done_tasks(client, active, simulated):  # noqa: F811
    project, sprint = active
    client.post(f"{API}/sprints/{sprint['id']}/run", json={"make_version": True})
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert done["run"]["status"] == "succeeded" and done["run"]["version"] == "v1", (done["run"], console(client, done["run"]["id"])[-6:])
    deleted = client.delete(f"{API}/sprints/{sprint['id']}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["back_to_backlog"] == [] and len(deleted.json()["kept_done"]) == 6
    versions = client.get(f"{API}/projects/{project['id']}/versions").json()
    assert versions["current"] == "v1" and versions["versions"][0]["contents"]  # the version's history stays


def test_one_card_at_a_time_pause_after_each_and_a_single_card(client, active, simulated):  # noqa: F811
    project, sprint = active
    # a single card first
    single = client.post(f"{API}/sprints/{sprint['id']}/run", json={"only": ["T-1"]})
    assert single.status_code == 202, single.text
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert done["run"]["only"] == ["T-1"] and done["run"]["message"] == "T-1 finished", (done["run"], console(client, done["run"]["id"]))
    states = {t["key"]: t["status"] for t in done["plan"]}
    assert states["T-1"] == "done" and all(v == "ready" for k, v in states.items() if k != "T-1")
    t1 = next(t for t in done["plan"] if t["key"] == "T-1")
    assert {a["agent_key"] for a in t1["agents"]} >= {"backend_developer", "code_reviewer", "tester"}  # who worked on it
    assert all(a["model"] and a["status"] == "succeeded" for a in t1["agents"])
    # the rest, one card at a time, pausing after each
    client.post(f"{API}/sprints/{sprint['id']}/run", json={"pause_each": True, "make_version": False})
    paused = wait_run(client, sprint, ("paused", "succeeded", "failed"))
    assert paused["run"]["status"] == "paused" and "then resume for the next card" in paused["run"]["message"]
    assert sum(1 for t in paused["plan"] if t["status"] == "done") == 2  # T-1 and exactly one more
    while True:
        client.post(f"{API}/sprints/{sprint['id']}/run/resume")
        state_ = wait_run(client, sprint, ("paused", "succeeded", "failed"))
        if state_["run"]["status"] != "paused":
            break
    assert state_["run"]["status"] == "succeeded"
    lines = console(client, state_["run"]["id"])
    current = None
    for line in lines:  # never two cards at once: a card starts only after the previous one finished
        if line.startswith("▶ T-"):
            key = line.split()[1]
            assert current in (None, key), f"{key} started while {current} was not finished: {lines}"
            current = key
        elif current and line.startswith(("✔ " + current + " ", "⚠ " + current + " ")):
            current = None


def test_a_lost_review_starts_again(client, active, simulated, monkeypatch):  # noqa: F811
    """A card left in code review with no reviewer at work (a server restart ended the review) gets its review again
    from the sprint run, instead of the run waiting for ever."""
    from app.services import sprint_run
    project, sprint = active
    monkeypatch.setattr(settings, "auto_quality", False)  # the developer finishes; no review starts
    response = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent")
    assert response.status_code == 202
    deadline = time.monotonic() + 30
    while client.get(f"{API}/executions/{response.json()['id']}").json()["status"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert next(t for t in state(client, sprint)["plan"] if t["key"] == "T-1")["status"] == "code_review"
    monkeypatch.setattr(settings, "auto_quality", True)
    monkeypatch.setattr(sprint_run, "LOST_AFTER_SECONDS", 1)  # (0 would race the review starting the tests itself)
    client.post(f"{API}/sprints/{sprint['id']}/run", json={"only": ["T-1"]})
    done = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    lines = console(client, done["run"]["id"])
    assert done["run"]["status"] == "succeeded", (done["run"], lines)
    assert any(l.startswith("↻ T-1: its review had stopped") for l in lines), lines
