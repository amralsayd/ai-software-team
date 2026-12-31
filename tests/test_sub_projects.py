"""A project starts simple (one sub-project, its code in source/) and expands when it gets a second sub-project: the
first one's code moves to its own folder with its history, knowledge and files follow the levels, and the analysis can
propose a new sub-project that the owner adds or dismisses."""
import uuid
from pathlib import Path

from app.execution.repo import git
from tests.test_execution import active, simulated  # noqa: F401  (fixtures)
from tests.test_project_code import run_cards
from tests.test_project_folder import files  # noqa: F401  (fixture)
from tests.test_sprint_run import fast  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def code(client, pid):
    return client.get(f"{API}/projects/{pid}/code").json()


def wait_files():
    from app.services import project_files
    project_files.wait_idle()


def test_a_simple_project_expands_when_it_gets_a_second_sub_project(client, active, simulated, fast, files):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    base = files / project["machine_name"]
    data = code(client, pid)
    assert data["layout"] == "simple" and Path(data["parts"][0]["path"]) == base / "source"
    history = git(["log", "--oneline", "develop"], base / "source")
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "decisions", "text": "Prices are integers in cents"})
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "architecture", "text": "Services live in src/"})

    expanded = client.put(f"{API}/projects/{pid}/code", json={"parts": [
        {"name": "app", "folder": ""}, {"name": "admin", "folder": "admin", "description": "Admin portal"}]})
    assert expanded.status_code == 200, expanded.text
    data = expanded.json()
    assert data["layout"] == "expanded"
    parts = {p["name"]: p for p in data["parts"]}
    assert parts["app"]["folder"] == "app" and Path(parts["app"]["path"]) == base / "app" / "source"
    assert Path(parts["admin"]["path"]) == base / "admin" / "source"
    assert not (base / "source").exists()
    assert git(["log", "--oneline", "develop"], base / "app" / "source") == history  # all its history moved with it

    levels = {lv["part"]: {s["key"]: [i["text"] for i in s["items"]] for s in lv["sections"]}
              for lv in client.get(f"{API}/projects/{pid}/knowledge").json()["levels"]}
    assert levels[None]["decisions"] == ["Prices are integers in cents"]  # product-wide: stays
    assert levels["app"]["architecture"] == ["Services live in src/"]  # about the first one's code: moves with it
    assert "contracts" in levels[None] and "admin" in levels

    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "standards", "text": "Admin pages use plain HTML",
                                                        "part": "admin"})
    client.post(f"{API}/projects/{pid}/knowledge", json={"section": "contracts", "text": "app exposes PriceService.list()"})
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services import project_knowledge
    with SessionLocal() as db:
        t2 = db.query(Task).filter(Task.project_id == uuid.UUID(pid), Task.key == "T-2").one()
        seen = project_knowledge.context(db, uuid.UUID(pid), "developer", t2)
        assert "Services live in src/" in seen and "PriceService.list()" in seen and "integers in cents" in seen
        assert "plain HTML" not in seen  # another sub-project's internals stay out

    run_cards(client, sprint, only=["T-2"])  # the agents go on in the moved repository
    assert "feature/T-2" in git(["branch"], base / "app" / "source")

    assert client.post(f"{API}/projects/{pid}/storage/sync").status_code == 200
    wait_files()
    from app.services import project_docs
    project_docs._write_now(uuid.UUID(pid))
    root = (base / "CLAUDE.md").read_text()
    assert "`app/`" in root and "`admin/`" in root and "integers in cents" in root and "Services live in src/" not in root
    for path in ("app/CLAUDE.md", "app/AGENTS.md", "app/docs/architecture.md", "app/docs/requirements.md",
                 "app/.agent/decisions.md", "app/.agent/current-sprint.md", "admin/CLAUDE.md", "admin/.cursor/rules/project.mdc",
                 "docs/contracts.md", "docs/requirements.md", ".agent/project-context.md"):
        assert (base / path).is_file(), path
    assert "Services live in src/" in (base / "app" / "docs" / "architecture.md").read_text()
    assert "plain HTML" in (base / "admin" / "docs" / "coding-standards.md").read_text()
    assert "PriceService.list()" in (base / "docs" / "contracts.md").read_text()
    assert (base / "app" / ".agent" / "task-handoffs" / "T-1.md").is_file()
    assert not (base / ".agent" / "task-handoffs").exists()


def test_the_analysis_proposes_a_sub_project_that_the_owner_adds_or_dismisses(client, backlog):  # noqa: F811
    pid = backlog["id"]
    from app.db.session import SessionLocal
    from app.models.project import Requirement
    from app.services import sub_projects
    with SessionLocal() as db:
        req = db.query(Requirement).filter(Requirement.project_id == uuid.UUID(pid), Requirement.key == "R-2").one()
        added = sub_projects.record_proposals(db, req, {"sub_projects": [
            {"name": "Admin Portal", "description": "Where staff manage exams", "technology": "a website",
             "reason": "Staff need their own app"},
            {"name": "app", "description": "dup of the existing one", "reason": "x"},
            {"name": "worker", "description": "Sends reminders", "reason": "Runs on a schedule"}]})
        db.commit()
    assert added == 2
    data = code(client, pid)
    assert [p["name"] for p in data["proposals"]] == ["admin-portal", "worker"]
    assert client.post(f"{API}/projects/{pid}/sub-projects/worker/dismiss").status_code == 200
    accepted = client.post(f"{API}/projects/{pid}/sub-projects/admin-portal/accept")
    assert accepted.status_code == 200, accepted.text
    data = code(client, pid)
    assert data["proposals"] == [] and data["layout"] == "expanded"
    assert [p["name"] for p in data["parts"]] == ["app", "admin-portal"]
    assert data["parts"][1]["stack"]["notes"] == "a website"
    assert client.post(f"{API}/projects/{pid}/sub-projects/worker/accept").status_code == 404
