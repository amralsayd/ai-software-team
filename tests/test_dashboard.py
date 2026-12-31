import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from tests.test_sprints import backlog, plan  # noqa: F401  (fixture)

API = "/api/v1"


def test_overview_and_approvals_inbox(client, backlog):  # noqa: F811
    sprint = plan(client, backlog, capacity=20)
    data = client.get(f"{API}/dashboard").json()
    project = next(p for p in data["projects"] if p["id"] == backlog["id"])
    assert project["requirements"] == {"approved": 1, "not_analyzed": 1} and project["pending_approvals"] == 1
    assert project["tasks"] == {"backlog": 6} and project["open_tasks"] == 0 and project["active_sprint"] is None
    assert data["pending_approvals"] == 1 and data["last_7_days"]["agent_runs"] >= 7
    inbox = client.get(f"{API}/approvals").json()
    assert inbox[0]["type"] == "SPRINT_PLAN" and inbox[0]["project"] == "Exams" and inbox[0]["place"] == "sprints"
    assert inbox[0]["summary"] == "SP-1 · 18/20 points"
    client.post(f"{API}/approvals/{sprint['plan']['approval_id']}/decision", json={"decision": "approve"})
    client.post(f"{API}/sprints/{sprint['id']}/start")
    assert client.get(f"{API}/approvals").json() == []
    decided = client.get(f"{API}/approvals", params={"status": "approved"}).json()
    assert {a["type"] for a in decided} == {"SPRINT_PLAN", "REQUIREMENT_ANALYSIS"}
    analysis = next(a for a in decided if a["type"] == "REQUIREMENT_ANALYSIS")
    assert analysis["summary"] == "R-2 · Resume exam"
    project = next(p for p in client.get(f"{API}/dashboard").json()["projects"] if p["id"] == backlog["id"])
    assert project["active_sprint"]["planned_points"] == 18 and project["open_tasks"] == 6


def test_activity_and_live_stream(client, backlog):  # noqa: F811
    events = client.get(f"{API}/activity", params={"project_id": backlog["id"]}).json()
    actions = [e["action"] for e in events]
    assert "requirement.created" in actions and "agent.succeeded" in actions
    agent = next(e for e in events if e["action"] == "agent.succeeded")
    assert agent["actor"] in ("Product Owner", "Scrum Master", "QA Engineer", "UX Designer", "Business Analyst",
                              "Solution Architect") and agent["detail"]["tokens"] == 150
    client.post(f"{API}/projects/{backlog['id']}/requirements", json={"title": "Timer", "description": "Exam countdown"})
    with client.stream("GET", f"{API}/events/stream", params={"project_id": backlog["id"], "timeout": 2}) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    payloads = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: {\"")]
    assert any(p["action"] == "requirement.created" and p["project"] == "Exams" for p in payloads)
    assert body.rstrip().endswith("event: end\ndata: {}")


def test_stream_requires_authentication(client):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as anonymous:
        assert anonymous.get(f"{API}/events/stream", params={"timeout": 1}).status_code == 401


def test_usage_report_with_prices(client, backlog, monkeypatch):  # noqa: F811
    from app.db.session import SessionLocal
    from app.models.agent import AgentRun
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(AgentRun(agent_key="backend_developer", project_id=uuid.UUID(backlog["id"]), status="succeeded",
                        model_provider="anthropic", model_name="claude-opus-5-5", input_tokens=1_000_000,
                        output_tokens=100_000, started_at=now - timedelta(seconds=30), finished_at=now,
                        prompt_version="x", input_payload={}))
        db.commit()
    monkeypatch.setattr(settings, "model_prices", json.dumps({"claude-opus-5-5": [5, 25]}))
    report = client.get(f"{API}/usage", params={"project_id": backlog["id"]}).json()
    assert report["prices_configured"] and report["total"]["cost"] == 7.5  # 1M x $5 + 0.1M x $25, per million
    assert report["total"]["runs"] == 7 and report["total"]["simulated"] == 6  # the fake analysis runs cost nothing
    by_agent = {r["name"]: r for r in report["by_agent"]}
    assert by_agent["Backend Developer"]["cost"] == 7.5 and by_agent["Backend Developer"]["avg_duration_ms"] == 30000
    assert {r["name"] for r in report["by_work"]} == {"requirement_analysis", "–"}
    assert report["by_project"][0]["name"] == "Exams"
    monkeypatch.setattr(settings, "model_prices", "")
    assert client.get(f"{API}/usage").json()["total"]["cost"] == 0


def test_task_details_and_effective_settings(client, backlog):  # noqa: F811
    details = client.get(f"{API}/projects/{backlog['id']}/tasks/T-2/details").json()
    assert details["card"]["key"] == "T-2" and details["story"]["key"] == "S-1" and details["requirement"] == "R-2"
    assert details["depends_on"] == [{"key": "T-1", "title": "Answer autosave API", "status": "backlog"}]
    assert [t["key"] for t in details["dependents"]] == ["T-3"]
    assert details["executions"] == [] and details["quality"]["bugs"] == []
    effective = client.get(f"{API}/settings/effective")
    assert effective.json()["development"]["execution_backend"] == "process"
    for secret in (os.environ["JWT_SECRET"], os.environ["ADMIN_PASSWORD"], os.environ["CREDENTIALS_ENCRYPTION_KEY"]):
        assert secret not in effective.text
