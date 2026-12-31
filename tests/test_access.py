import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.access import POLICY
from app.core.config import settings
from app.main import app

API = "/api/v1"
PASSWORD = "a-strong-test-password"


@pytest.fixture()
def people(client):
    """Admin client + a factory that creates a member and returns a client signed in as them."""
    opened = []

    def make(username, user_type="member", can_create_projects=False):
        created = client.post(f"{API}/users", json={"username": username, "display_name": username.title(),
                                                     "password": PASSWORD, "user_type": user_type,
                                                     "can_create_projects": can_create_projects})
        assert created.status_code == 201, created.text
        other = TestClient(app)
        opened.append(other)
        token = other.post(f"{API}/auth/login", data={"username": username, "password": PASSWORD}).json()["access_token"]
        other.headers["Authorization"] = f"Bearer {token}"
        other.user = created.json()
        return other
    yield make
    for other in opened:
        other.close()


def project(client, name):
    return client.post(f"{API}/projects", json={"name": name, "skip_inception": True}).json()


def join(client, project_id, username, role):
    response = client.post(f"{API}/projects/{project_id}/members", json={"username": username, "role": role})
    assert response.status_code == 201, response.text
    return response.json()


def test_every_route_has_an_access_rule():
    spec = app.openapi()
    operations = {(method.upper(), path.removeprefix(settings.api_v1_prefix))
                  for path, ops in spec["paths"].items() if path.startswith(settings.api_v1_prefix)
                  for method in ops if not path.startswith(f"{settings.api_v1_prefix}/auth/login")
                  and not path.startswith(f"{settings.api_v1_prefix}/agent-work/")}  # (a session token, not a person)
    missing = sorted(op for op in operations if op not in POLICY)
    stale = sorted(op for op in POLICY if op not in operations)
    assert missing == [] and stale == [], (missing, stale)


def test_members_see_only_their_projects(client, people):
    alice = people("alice")
    mine, other = project(client, "Library"), project(client, "Payroll")
    join(client, mine["id"], "alice", "viewer")
    assert [p["name"] for p in alice.get(f"{API}/projects").json()] == ["Library"]
    assert alice.get(f"{API}/projects/{other['id']}").status_code == 404  # existence not revealed
    assert alice.get(f"{API}/projects/{other['id']}/requirements").status_code == 404
    assert [p["name"] for p in alice.get(f"{API}/dashboard").json()["projects"]] == ["Library"]
    client.post(f"{API}/projects/{other['id']}/requirements", json={"title": "Salaries", "description": "Pay salaries"})
    assert all(e["project"] != "Payroll" for e in alice.get(f"{API}/activity").json())
    assert alice.get(f"{API}/usage", params={"project_id": other["id"]}).status_code == 404
    with alice.stream("GET", f"{API}/events/stream", params={"timeout": 2}) as response:
        body = "".join(response.iter_text())
    assert "Payroll" not in body


def test_roles_decide_what_members_can_do(client, people):
    viewer, analyst, developer = people("vera"), people("anna"), people("dev")
    p = project(client, "Library")
    for name, role in (("vera", "viewer"), ("anna", "analyst"), ("dev", "developer")):
        join(client, p["id"], name, role)
    requirement = {"title": "Borrow", "description": "Members borrow books"}
    assert viewer.get(f"{API}/projects/{p['id']}/requirements").status_code == 200
    denied = viewer.post(f"{API}/projects/{p['id']}/requirements", json=requirement)
    assert denied.status_code == 403 and "requirements.edit" in denied.json()["detail"]
    assert developer.post(f"{API}/projects/{p['id']}/requirements", json=requirement).status_code == 403
    assert analyst.post(f"{API}/projects/{p['id']}/requirements", json=requirement).status_code == 201
    assert analyst.post(f"{API}/projects/{p['id']}/sprints/plan").status_code == 403  # sprints.manage
    assert analyst.post(f"{API}/projects/{p['id']}/archive").status_code == 403  # project.edit
    assert developer.post(f"{API}/projects/{p['id']}/tasks/T-1/transition", json={"to": "ready"}).status_code == 404  # allowed, no task
    access = analyst.get(f"{API}/projects/{p['id']}/access").json()
    assert access["role"] == "analyst" and "approvals.decide" in access["permissions"] and not access["is_admin"]


def test_release_approvals_need_releases_approve(client, people):
    from app.db.session import SessionLocal
    from app.models.workflow import Approval
    manager = people("mona")
    p = project(client, "Library")
    join(client, p["id"], "mona", "manager")
    with SessionLocal() as db:
        approval = Approval(project_id=uuid.UUID(p["id"]), approval_type="MERGE", status="pending",
                            requested_by="devops_engineer", requested_data={"release_id": str(uuid.uuid4())})
        db.add(approval)
        db.commit()
        approval_id = approval.id
    response = manager.post(f"{API}/approvals/{approval_id}/decision", json={"decision": "approve"})
    assert response.status_code == 403 and "releases.approve" in response.json()["detail"]


def test_creators_own_their_projects(client, people):
    cannot, can = people("nora"), people("omar", can_create_projects=True)
    assert cannot.post(f"{API}/projects", json={"name": "Mine"}).status_code == 403
    created = can.post(f"{API}/projects", json={"name": "Mine", "skip_inception": True})
    assert created.status_code == 201
    members = can.get(f"{API}/projects/{created.json()['id']}/members").json()
    assert [(m["username"], m["role"]) for m in members] == [("omar", "owner")]
    assert client.get(f"{API}/projects/{created.json()['id']}").status_code == 200  # admins see everything


def test_last_owner_and_no_escalation(client, people):
    owner, keeper = people("olga"), people("kim")
    people("guest")
    p = project(client, "Library")
    join(client, p["id"], "olga", "owner")
    client.delete(f"{API}/projects/{p['id']}/members/{client.get(f'{API}/auth/me').json()['id']}")  # admin creator leaves
    me = owner.user["id"]
    assert owner.patch(f"{API}/projects/{p['id']}/members/{me}", json={"role": "viewer"}).status_code == 409
    assert owner.delete(f"{API}/projects/{p['id']}/members/{me}").status_code == 409
    client.post(f"{API}/roles", json={"key": "gatekeeper", "name": "Gatekeeper",
                                      "permissions": ["project.view", "members.manage"]})
    join(client, p["id"], "kim", "gatekeeper")
    escalate = keeper.post(f"{API}/projects/{p['id']}/members", json={"username": "guest", "role": "owner"})
    assert escalate.status_code == 403 and "permissions you do not have" in escalate.json()["detail"]
    assert keeper.post(f"{API}/projects/{p['id']}/members", json={"username": "guest", "role": "viewer"}).status_code == 201
    assert keeper.delete(f"{API}/projects/{p['id']}/members/{me}").status_code == 403  # cannot remove an owner
    assert keeper.patch(f"{API}/projects/{p['id']}/members/{keeper.user['id']}", json={"role": "owner"}).status_code == 403


def test_admin_only_areas(client, people):
    member = people("mira", can_create_projects=True)
    for method, path in (("GET", "/users"), ("GET", "/settings/effective"), ("POST", "/roles"), ("GET", "/users/directory")):
        response = member.request(method, f"{API}{path}", json={"key": "x", "name": "X", "permissions": ["project.view"]})
        assert response.status_code == (200 if path == "/users/directory" else 403), (path, response.text)
    assert member.post(f"{API}/credentials", json={"name": "t", "host": "github.com", "token": "x" * 20}).status_code == 403
    assert member.post(f"{API}/skills/import").status_code == 403


def test_deactivation_and_password_change_end_sessions(client, people):
    user = people("sami")
    old = user.headers["Authorization"]
    changed = user.post(f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": "another-strong-pass"})
    assert changed.status_code == 200
    assert user.get(f"{API}/auth/me").status_code == 401  # the old token is dead
    user.headers["Authorization"] = f"Bearer {changed.json()['access_token']}"
    assert user.get(f"{API}/auth/me").status_code == 200
    assert user.post(f"{API}/auth/password", json={"current_password": "wrong", "new_password": "x" * 12}).status_code == 403
    client.patch(f"{API}/users/{user.user['id']}", json={"is_active": False})
    assert user.get(f"{API}/auth/me").status_code == 401
    assert user.post(f"{API}/auth/login", data={"username": "sami", "password": "another-strong-pass"}).status_code == 401
    assert old != user.headers["Authorization"]


def test_admin_safeguards_and_password_rules(client):
    me = client.get(f"{API}/auth/me").json()
    assert client.patch(f"{API}/users/{me['id']}", json={"is_active": False}).status_code == 409
    weak = client.post(f"{API}/users", json={"username": "bob", "display_name": "Bob", "password": "short"})
    assert weak.status_code == 422
    same = client.post(f"{API}/users", json={"username": "bob", "display_name": "Bob", "password": "bob-is-my-password"})
    assert "must not contain the username" in same.text
    assert client.post(f"{API}/users", json={"username": "1bad", "display_name": "B", "password": PASSWORD}).status_code == 422


def test_custom_roles(client, people):
    people("tess")
    roles = {r["key"]: r for r in client.get(f"{API}/roles").json()}
    assert set(roles) >= {"owner", "manager", "analyst", "developer", "viewer"} and roles["owner"]["builtin"]
    assert client.patch(f"{API}/roles/owner", json={"name": "Boss", "permissions": ["project.view"]}).status_code == 409
    assert client.post(f"{API}/roles", json={"key": "qa_lead", "name": "QA lead",
                                             "permissions": ["tasks.move"]}).status_code == 422  # needs project.view
    created = client.post(f"{API}/roles", json={"key": "qa_lead", "name": "QA lead",
                                                "permissions": ["project.view", "tasks.move", "agents.run"]})
    assert created.status_code == 201 and created.json()["permissions"] == ["project.view", "agents.run", "tasks.move"]
    p = project(client, "Library")
    join(client, p["id"], "tess", "qa_lead")
    assert client.delete(f"{API}/roles/qa_lead").status_code == 409  # in use
    assert client.get(f"{API}/permissions").json()[0]["key"] == "project.view"


def test_most_specific_route_template_wins():
    from app.core.access import rule_for
    assert rule_for("GET", "/users/directory") == ("any", "/users/directory")
    assert rule_for("GET", f"/users/{uuid.uuid4()}")[0] == "admin"
    assert rule_for("POST", "/projects/import/archive") == ("creator", "/projects/import/archive")
    assert rule_for("GET", "/projects/x/skills/export")[1] == "/projects/{project_id}/skills/export"
    assert rule_for("DELETE", "/projects/x") == (None, None)  # not in the table: refused


def test_inbox_says_who_can_decide(client, people):
    from tests.test_sprints import plan  # noqa: F401
    viewer, manager = people("val"), people("max")
    p = project(client, "Library")
    join(client, p["id"], "val", "viewer")
    join(client, p["id"], "max", "manager")
    from app.db.session import SessionLocal
    from app.models.workflow import Approval
    with SessionLocal() as db:
        db.add(Approval(project_id=uuid.UUID(p["id"]), approval_type="SPRINT_PLAN", status="pending", requested_by="scrum_master",
                        requested_data={"sprint": "SP-1"}))
        db.commit()
    assert viewer.get(f"{API}/approvals").json()[0]["can_decide"] is False
    assert manager.get(f"{API}/approvals").json()[0]["can_decide"] is True


def test_roles_are_listed_owner_first(client):
    keys = [r["key"] for r in client.get(f"{API}/roles").json()]
    assert keys[:5] == ["owner", "manager", "analyst", "developer", "viewer"]
