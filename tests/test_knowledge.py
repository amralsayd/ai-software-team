"""The project knowledge: agents add to it when a task is done (never from rejected work), reviewers add a rule when
they reject the same mistake twice, the owner edits it, every agent receives its part, and it is written to the files
any agent tool reads."""
import uuid

from app.agents.dev_specs import DevOutput
from app.agents.quality_specs import ReviewOutput, TesterOutput
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from tests.test_execution import active, task  # noqa: F401  (fixtures)
from tests.test_quality import BUGGY, FIXED, QA, auto_quality, run_until_settled, simulated_review  # noqa: F401
from tests.test_project_folder import files  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
NOTES = [{"section": "architecture", "text": "Calculation code lives in src/calc.py"},
         {"section": "standards", "text": "Tests use unittest discovery under tests/"}]


def knowledge(client, pid):
    return {s["key"]: s["items"] for s in client.get(f"{API}/projects/{pid}/knowledge").json()["sections"]}


def test_the_owner_edits_the_knowledge(client, backlog):  # noqa: F811
    pid = backlog["id"]
    assert client.post(f"{API}/projects/{pid}/knowledge", json={"section": "nope", "text": "x y z"}).status_code == 422
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "decisions", "text": "Prices are stored as integers in cents"})
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "decisions", "text": "prices are stored as integers in cents"})
    items = knowledge(client, pid)["decisions"]
    assert len(items) == 1 and items[0]["source"] == "owner"  # (the same line twice is kept once)
    edited = client.patch(f"{API}/projects/{pid}/knowledge/{items[0]['id']}", json={"text": "Prices are integers in cents"})
    assert edited.status_code == 200 and knowledge(client, pid)["decisions"][0]["text"] == "Prices are integers in cents"
    assert client.delete(f"{API}/projects/{pid}/knowledge/{items[0]['id']}").status_code == 200
    assert knowledge(client, pid)["decisions"] == []


def test_a_done_task_adds_its_notes_and_rejected_work_adds_none(client, active):  # noqa: F811
    project, _ = active
    pid = project["id"]
    rejected = {**BUGGY, "knowledge": [{"section": "decisions", "text": "Subtraction is how we add"}]}
    set_provider_override(FakeProvider({DevOutput: [rejected, rejected, rejected, rejected],
                                        ReviewOutput: simulated_review, TesterOutput: QA}))
    try:
        assert run_until_settled(client, project, "T-4")["status"] == "human_review"
    finally:
        set_provider_override(None)
    assert not any(knowledge(client, pid).values())  # nothing from work that never passed
    good = {**FIXED, "key": "T-1", "commit_message": "T-1: change", "knowledge": NOTES}
    set_provider_override(FakeProvider({DevOutput: good, ReviewOutput: simulated_review, TesterOutput: QA}))
    try:
        card = run_until_settled(client, project, "T-1")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card["reason"]
    k = knowledge(client, pid)
    assert [i["text"] for i in k["architecture"]] == ["Calculation code lives in src/calc.py"]
    assert k["architecture"][0]["task"] == "T-1" and k["architecture"][0]["source"] == "backend_developer"

    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services import project_knowledge as service
    with SessionLocal() as db:
        t = db.query(Task).filter(Task.project_id == uuid.UUID(pid), Task.key == "T-2").one()
        dev = service.context(db, uuid.UUID(pid), "developer", t)
        review = service.context(db, uuid.UUID(pid), "reviewer", t)
        assert "src/calc.py" in dev and "unittest discovery" in dev
        assert "src/calc.py" not in review and "unittest discovery" in review  # reviewers: standards, not structure


def test_a_reviewer_rule_becomes_a_pitfall_when_the_mistake_repeats(client, active):  # noqa: F811
    project, _ = active
    pid = project["id"]
    calls = {"n": 0}

    def strict(system, user):
        calls["n"] += 1
        if "Security Reviewer" in system:
            return {"verdict": "approve", "summary": "fine", "findings": []}
        return {"verdict": "request_changes", "summary": "no", "rule_for_future": "Every function has a docstring",
                "findings": [{"severity": "high", "file": "src/calc.py", "line": 1, "message": "No docstring",
                              "suggestion": "Add a docstring"}]}
    set_provider_override(FakeProvider({DevOutput: FIXED, ReviewOutput: strict, TesterOutput: QA}))
    try:
        run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    pitfalls = knowledge(client, pid)["pitfalls"]
    assert [p["text"] for p in pitfalls] == ["Every function has a docstring"] and pitfalls[0]["source"] == "code_reviewer"


def test_the_knowledge_is_written_for_any_agent_tool(client, active, files):  # noqa: F811
    project, _ = active
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "architecture", "text": "Screens live in lib/screens/"})
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "pitfalls", "text": "Never commit build/"})
    assert client.post(f"{API}/projects/{pid}/storage/sync").status_code == 200
    from app.services import project_files
    project_files.wait_idle()
    from app.services import project_docs
    from app.db.session import SessionLocal
    project_docs._write_now(uuid.UUID(pid)) if hasattr(project_docs, "_write_now") else None
    base = files / project["machine_name"]
    for path in ("AGENTS.md", "CLAUDE.md", ".cursor/rules/project.mdc", "docs/architecture.md",
                 "docs/database-schema.md", "docs/coding-standards.md", ".agent/decisions.md", ".agent/pitfalls.md"):
        assert (base / path).is_file(), path
    assert "Screens live in lib/screens/" in (base / "AGENTS.md").read_text()
    assert (base / "AGENTS.md").read_text() == (base / "CLAUDE.md").read_text()
    assert "alwaysApply: true" in (base / ".cursor/rules/project.mdc").read_text()
    assert "Never commit build/" in (base / ".agent/pitfalls.md").read_text()
    assert (base / ".agent/current-sprint.md").is_file()
