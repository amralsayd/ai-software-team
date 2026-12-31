"""Simulation failure scenarios: each fails once on purpose, and the platform recovers."""
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from app.main import app
from tests.test_analysis import wait_for_run
from tests.test_execution import active, run, task  # noqa: F401  (fixture)
from tests.test_quality import quality, run_until_settled
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


def scenarios(client, **values):
    response = client.put(f"{API}/simulation/scenarios", json=values)
    assert response.status_code == 200, response.text
    return {s["key"]: s["percent"] for s in response.json()}


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def analyse(client):
    project = client.post(f"{API}/projects", json={"name": "Scenarios", "skip_inception": True}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Online exams", "description": "Learners take exams"})
    return wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])


def test_scenarios_are_admin_settings(client):
    assert client.put(f"{API}/simulation/scenarios", json={"tester_bug": 150}).status_code == 422
    assert scenarios(client, refusal=30) == {"invalid_output": 0, "refusal": 30, "dev_test_failure": 0,
                                             "review_finding": 0, "tester_bug": 0}
    current = {s["key"]: s for s in client.get(f"{API}/simulation/scenarios").json()}
    assert current["refusal"]["percent"] == 30 and current["tester_bug"]["label"] == "Bug found by the Tester"
    assert client.put(f"{API}/simulation/scenarios", json={"refusal": 101}).status_code == 422
    client.post(f"{API}/users", json={"username": "mia", "display_name": "Mia", "password": "a-strong-test-password"})
    with TestClient(app) as member:
        token = member.post(f"{API}/auth/login", data={"username": "mia", "password": "a-strong-test-password"}).json()["access_token"]
        member.headers["Authorization"] = f"Bearer {token}"
        assert member.get(f"{API}/simulation/scenarios").status_code == 403
        assert member.get(f"{API}/models/status").status_code == 403


def test_invalid_output_is_repaired(client, simulated):
    scenarios(client, invalid_output=100)
    result = analyse(client)
    assert result["status"] == "awaiting_approval", result
    assert all(s["attempts"] == 2 for s in result["steps"])  # each first answer was invalid, each repair worked


def test_refusal_fails_the_step_and_resume_recovers(client, simulated):
    scenarios(client, refusal=100)
    result = analyse(client)
    assert result["status"] == "failed" and "declined this request" in result["error"]
    scenarios(client)  # back to 0%
    resumed = client.post(f"{API}/workflow-runs/{result['id']}/resume")
    assert resumed.status_code == 202
    assert wait_for_run(client, result["id"])["status"] == "awaiting_approval"


def test_developer_test_failure_is_fixed_on_retry(client, active, simulated):  # noqa: F811
    project, _ = active
    scenarios(client, dev_test_failure=100)
    result = run(client, project, "T-1")
    detail = client.get(f"{API}/executions/{result['id']}").json()
    assert result["status"] == "succeeded" and [c["exit_code"] for c in detail["command_log"]] == [1, 0]


def test_security_finding_goes_back_to_the_developer(client, active, simulated, monkeypatch):  # noqa: F811
    project, _ = active
    monkeypatch.setattr(settings, "auto_quality", True)
    scenarios(client, review_finding=100)
    card = run_until_settled(client, project, "T-1")
    assert card["status"] == "done", card
    security = [r for r in quality(client, project, "T-1")["reviews"] if r["agent_key"] == "security_reviewer"]
    assert [r["status"] for r in security] == ["approved", "changes_requested"]
    assert "Dynamic code execution" in security[-1]["findings"][0]["message"]


def test_tester_finds_the_missed_criterion(client, active, simulated, monkeypatch):  # noqa: F811
    project, _ = active
    monkeypatch.setattr(settings, "auto_quality", True)
    scenarios(client, tester_bug=100)
    card = run_until_settled(client, project, "T-1")
    assert card["status"] == "done", card
    q = quality(client, project, "T-1")
    assert [t["status"] for t in q["test_runs"]] == ["passed", "failed"] and q["bugs"][0]["status"] == "closed"
    assert q["failed_rounds"] == 1


def test_models_status_lists_every_type(client):
    data = client.get(f"{API}/models/status").json()
    types = {t["type"]: t for t in data["types"]}
    assert set(types) == {"simulation", "agent_cli", "ollama", "anthropic"} and types["simulation"]["ready"]
    assert not types["anthropic"]["ready"] and "LLM_CLOUD_API_KEY" in types["anthropic"]["detail"]
    assert not types["ollama"]["ready"] and not types["agent_cli"]["ready"]
    assert [i["label"] for i in types["agent_cli"]["items"]] == ["Claude Code", "Gemini CLI", "Cursor Agent"]
