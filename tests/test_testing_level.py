"""The project's testing level (basic by default): how much testing every agent plans and writes, and the rule that
tests must finish on their own."""
import uuid

from sqlalchemy import select

from app.agents.dev_specs import DEV_RULES, DevOutput
from app.agents.quality_specs import TESTER
from app.db.session import SessionLocal
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.models.project import Project, Requirement
from app.models.stack import StackProfile
from app.services import analysis, stack_profiles, testing_level
from tests.test_execution import active, run  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def test_basic_is_the_default_and_the_owner_can_change_it(client):
    p = client.post(f"{API}/projects", json={"name": "Levels", "description": "x"}).json()
    assert p["analysis_options"]["testing"] == "basic"
    changed = client.patch(f"{API}/projects/{p['id']}", json={"analysis_options": {"testing": "thorough"}})
    assert changed.json()["analysis_options"]["testing"] == "thorough"
    assert client.patch(f"{API}/projects/{p['id']}", json={"analysis_options": {"testing": "heavy"}}).status_code == 422
    with SessionLocal() as db:
        old = Project(name="Old", machine_name=f"old-{uuid.uuid4().hex[:6]}", analysis_options={"quality": "full"})
        assert testing_level.level_of(old) == "basic"  # (projects made before the option: basic too)


def test_the_qa_engineer_plans_basic_scenarios(client):
    p = client.post(f"{API}/projects", json={"name": "QA Level", "description": "x"}).json()
    client.post(f"{API}/projects/{p['id']}/requirements", json={"title": "Login", "description": "Users sign in"})
    with SessionLocal() as db:
        requirement = db.scalar(select(Requirement).where(Requirement.project_id == uuid.UUID(p["id"])))
        text = analysis.build_context(db, requirement, {"outputs": {}}, agent_key="qa_tester")
        assert "Quality level chosen by the owner: functional" in text and "main success path" in text
        db.get(Project, uuid.UUID(p["id"])).analysis_options = {"testing": "thorough"}
        db.commit()
        assert "Quality level chosen by the owner" not in analysis.build_context(db, requirement, {"outputs": {}},
                                                                                agent_key="qa_tester")


def test_the_developer_is_told_the_level_and_every_test_writer_must_not_hang(client, active):  # noqa: F811
    project, _ = active
    out = {"summary": "ok", "commit_message": "T-4: Progress API", "known_issues": [],
           "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_progress.py"],
           "files": [{"path": "tests/test_progress.py", "action": "write",
                      "content": "import unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"}]}
    provider = FakeProvider({DevOutput: [out]})
    set_provider_override(provider)
    try:
        assert run(client, project, "T-4")["status"] == "succeeded"
    finally:
        set_provider_override(None)
    assert "# Testing level chosen by the owner: basic" in provider.calls[0]["user"]
    assert testing_level.NO_HANG in DEV_RULES and testing_level.NO_HANG in TESTER.system_prompt
    assert "at most 3 short independent tests" in testing_level.TESTER["basic"]


def test_built_in_technologies_follow_the_code(client):
    stack_profiles.catalog()
    with SessionLocal() as db:
        flutter = db.scalar(select(StackProfile).where(StackProfile.key == "flutter"))
        flutter.rules = ["an old rule"]
        db.commit()
        stack_profiles.ensure_builtins(db)
        db.refresh(flutter)
        assert flutter.rules != ["an old rule"] and any("Dart" in r for r in flutter.rules)  # back to the code's rules
