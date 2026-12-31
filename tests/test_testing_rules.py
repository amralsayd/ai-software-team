"""Testing rules: by technology, topic and priority; the project's level decides which apply; platform rules can be
overridden per project, and the project can add its own; the platform can propose rules it learned."""
import uuid

from app.db.session import SessionLocal
from app.models.project import Project
from app.services import testing_rules

API = "/api/v1"


def flutter_project(client, name="Rules"):
    p = client.post(f"{API}/projects", json={"name": name, "description": "x"}).json()
    client.put(f"{API}/projects/{p['id']}/technology", json={"preset": "flutter", "make_first": False})
    return p


def test_the_level_decides_which_rules_apply(client):
    pid = flutter_project(client)["id"]
    v = client.get(f"{API}/projects/{pid}/testing-rules").json()
    assert v["level"] == "basic" and v["technologies"] == ["general", "flutter"]
    applied = {r["key"] for r in v["rules"] if r["applied"]}
    assert {"general.main-path", "flutter.fake-clock", "flutter.pump-and-settle"} <= applied
    assert "flutter.sqlite" not in applied and all(r["tier"] == "basic" for r in v["rules"] if r["applied"])
    more = client.put(f"{API}/projects/{pid}/testing-rules/level", json={"level": "important"}).json()
    assert more["counts"]["applied"] > v["counts"]["applied"] and any(
        r["key"] == "flutter.sqlite" and r["applied"] for r in more["rules"])
    assert client.put(f"{API}/projects/{pid}/testing-rules/level", json={"level": "extreme"}).status_code == 422


def test_overrides_are_per_project_and_own_rules_can_be_added(client):
    a, b = flutter_project(client, "Rules A")["id"], flutter_project(client, "Rules B")["id"]
    rule = next(r for r in client.get(f"{API}/projects/{a}/testing-rules").json()["rules"] if r["key"] == "flutter.finders")
    off = client.patch(f"{API}/projects/{a}/testing-rules/{rule['id']}", json={"status": "disabled", "tier": "advanced"}).json()
    mine = next(r for r in off["rules"] if r["key"] == "flutter.finders")
    assert mine["status"] == "disabled" and mine["tier"] == "advanced" and mine["overridden"] and not mine["applied"]
    other = next(r for r in client.get(f"{API}/projects/{b}/testing-rules").json()["rules"] if r["key"] == "flutter.finders")
    assert other["status"] == "active" and other["tier"] == "basic"  # (the other project keeps the platform's rule)
    back = client.delete(f"{API}/projects/{a}/testing-rules/{rule['id']}").json()
    assert next(r for r in back["rules"] if r["key"] == "flutter.finders")["status"] == "active"
    added = client.post(f"{API}/projects/{a}/testing-rules", json={"technology": "flutter", "tier": "basic",
                                                                    "category": "Database", "text": "Open the DB once"}).json()
    own = next(r for r in added["rules"] if r["text"] == "Open the DB once")
    assert own["source"] == "owner" and own["applied"]
    assert client.delete(f"{API}/projects/{a}/testing-rules/{own['id']}").status_code == 200


def test_agents_get_the_rules_of_their_role_and_level(client):
    pid = flutter_project(client)["id"]
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        developer = testing_rules.section(db, project, "developer")
        tester = testing_rules.section(db, project, "tester")
        assert "tester.runAsync" in developer and "level basic" in developer and "in-memory SQLite" not in developer
        assert "never invent a Key" in tester and "never invent a Key" not in developer  # (a Tester-only rule)


def test_the_platform_can_propose_a_rule_the_owner_accepts(client):
    pid = flutter_project(client)["id"]
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(pid))
        testing_rules.propose(db, project, "flutter", "Widget tests", "basic", "Stop spinners in tests",
                              {"tasks": ["T-88"]})
        testing_rules.propose(db, project, "flutter", "Widget tests", "basic", "Stop spinners in tests", {})  # (once)
    v = client.get(f"{API}/projects/{pid}/testing-rules").json()
    proposed = [r for r in v["rules"] if r["status"] == "proposed"]
    assert len(proposed) == 1 and proposed[0]["source"] == "learned" and not proposed[0]["applied"]
    accepted = client.patch(f"{API}/projects/{pid}/testing-rules/{proposed[0]['id']}", json={"status": "active"}).json()
    assert next(r for r in accepted["rules"] if r["text"] == "Stop spinners in tests")["applied"]
