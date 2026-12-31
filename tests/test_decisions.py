"""A person's decision on a task in human review: accept it as it is, or send it back, and the sprint goes on."""
from app.agents.dev_specs import DevOutput
from app.agents.quality_specs import ReviewOutput, TesterOutput
from app.execution.repo import git
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from tests.test_execution import active, repo_path, simulated, task  # noqa: F401  (fixtures)
from tests.test_quality import BUGGY, QA, quality, run_until_settled, simulated_review
from tests.test_sprint_run import console, fast, wait_run  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
BROKEN = {"summary": "Try", "commit_message": "T-4: progress", "known_issues": [],
          "test_command": ["python", "-c", "import sys; sys.exit(3)"],
          "files": [{"path": "src/progress.py", "action": "write", "content": "PROGRESS = 1\n"}]}


def decide(client, project, key, **body):
    return client.post(f"{API}/projects/{project['id']}/tasks/{key}/decision", json=body)


def test_accepting_the_latest_attempt_finishes_the_task_and_the_waiting_run_goes_on(client, active, fast):  # noqa: F811
    project, sprint = active
    set_provider_override(FakeProvider({DevOutput: BROKEN}))
    try:
        assert client.post(f"{API}/sprints/{sprint['id']}/run", json={"only": ["T-4"]}).status_code in (200, 202)
        waiting = wait_run(client, sprint, ("waiting", "succeeded", "failed"))
    finally:
        set_provider_override(None)
    assert waiting["run"]["status"] == "waiting" and "T-4 is in human review" in waiting["run"]["message"]
    card = task(client, project, "T-4")
    d = card["decision"]
    assert card["status"] == "human_review" and "still fail" in d["reason"] and d["run_waiting"]
    assert d["committed"] is None and d["pending_files"] == ["src/progress.py"] and d["can_accept"]
    assert "done" in card["allowed"]

    # accepting needs a reason, and only the decision box accepts (not a plain move to done)
    assert decide(client, project, "T-4", action="accept").status_code == 422
    plain = client.post(f"{API}/projects/{project['id']}/tasks/T-4/transition", json={"to": "done", "note": "ok"})
    assert plain.status_code == 422 and "decision box" in plain.text
    # without the latest attempt there is nothing to merge
    nothing = decide(client, project, "T-4", action="accept", note="Good enough")
    assert nothing.status_code == 422 and "not produced any code" in nothing.text

    accepted = decide(client, project, "T-4", action="accept", note="The progress value is right", include_latest=True)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done" and accepted.json()["resumed"] and accepted.json()["decision"] is None
    assert "src/progress.py" in git(["ls-tree", "-r", "--name-only", "sprint/SP-1"], repo_path(project))
    last = client.get(f"{API}/projects/{project['id']}/tasks/T-4/events").json()[-1]
    assert last["from"] == "human_review" and last["to"] == "done" and last["evidence"]["accepted_by_person"]
    finished = wait_run(client, sprint, ("succeeded", "waiting", "failed"))
    assert finished["run"]["status"] == "succeeded", finished["run"]["message"]


def test_sending_back_starts_the_count_of_failed_rounds_again(client, active):  # noqa: F811
    from app.core.config import settings
    settings_auto = settings.auto_quality
    settings.auto_quality = True
    project, _ = active
    set_provider_override(FakeProvider({DevOutput: BUGGY, ReviewOutput: simulated_review, TesterOutput: QA}))
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
        settings.auto_quality = settings_auto
    assert card["status"] == "human_review" and card["decision"]["failed_rounds"] == 2
    assert decide(client, project, "T-4", action="send_back").status_code == 422  # say what to do
    back = decide(client, project, "T-4", action="send_back", note="Count every saved answer, also after a reload")
    assert back.status_code == 200 and back.json()["status"] == "in_progress" and not back.json()["resumed"]
    assert quality(client, project, "T-4")["failed_rounds"] == 0
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services.execution import _review_notes
    with SessionLocal() as db:
        t = db.query(Task).filter(Task.key == "T-4", Task.project_id == project["id"]).one()
        assert "Count every saved answer" in _review_notes(db, t)  # the developer agent's instructions


def test_a_task_without_code_cannot_be_accepted_but_can_be_cancelled(client, active):  # noqa: F811
    project, _ = active
    move = client.post(f"{API}/projects/{project['id']}/tasks/T-1/transition",
                       json={"to": "in_progress", "assignee": "backend_developer"})
    assert move.status_code == 200, move.text
    assert client.post(f"{API}/projects/{project['id']}/tasks/T-1/transition",
                       json={"to": "human_review", "note": "The sandbox has no Node.js"}).status_code == 200
    d = task(client, project, "T-1")["decision"]
    assert not d["can_accept"] and d["committed"] is None
    assert decide(client, project, "T-1", action="accept", note="x", include_latest=True).status_code == 422
    assert decide(client, project, "T-1", action="cancel", note="Done by hand").json()["status"] == "cancelled"
