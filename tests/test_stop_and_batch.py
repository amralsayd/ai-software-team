"""Stopping a running agent and retrying it with another model; analysing several requirements at once; models."""
import threading

import pytest

from app.llm.catalog import CLOUD_MODELS, ModelChoice, default_choice
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run

API = "/api/v1"
SIM = {"provider": "simulation", "model": "claude-haiku-5-5", "effort": "low"}


class SlowAtUxDesigner(SimulationProvider):
    """Simulated answers, but the UX Designer waits until the test lets it go (so it can be stopped meanwhile)."""

    def __init__(self):
        super().__init__()
        self.reached, self.release = threading.Event(), threading.Event()

    def generate(self, *, system, user, output_type, images=None, web_search=False):
        if output_type.__name__ == "UxDesignerOutput":
            self.reached.set()
            self.release.wait(10)
        return super().generate(system=system, user=user, output_type=output_type, images=images, web_search=web_search)


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


def project_with(client, *titles):
    project = client.post(f"{API}/projects", json={"name": "Batch", "skip_inception": True}).json()
    created = client.post(f"{API}/projects/{project['id']}/requirements/bulk", json={"items": [
        {"title": t, "description": f"{t} for patients", "priority": "high"} for t in titles]}).json()
    return project, created


def test_stop_keeps_the_finished_agents_and_retry_switches_the_model(client):
    slow = SlowAtUxDesigner()
    set_provider_override(slow)
    try:
        project, _ = project_with(client, "Book visits")
        run = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze", json={"models": {"default": {
            "provider": "simulation", "model": "claude-opus-5-5"}}}).json()
        assert slow.reached.wait(10)
        stopped = client.post(f"{API}/workflow-runs/{run['id']}/stop")
        assert stopped.status_code == 202 and stopped.json()["stop_requested"]
        slow.release.set()
        result = wait_for_run(client, run["id"])
    finally:
        set_provider_override(None)
    assert result["status"] == "failed" and result["error"].startswith("Stopped by test-admin during the UX Designer")
    steps = {s["agent_key"]: s["status"] for s in result["steps"]}
    assert steps["product_owner"] == steps["business_analyst"] == "succeeded" and steps["ux_designer"] == "stopped"
    assert client.post(f"{API}/workflow-runs/{run['id']}/stop").status_code == 409  # not running any more
    bad = client.post(f"{API}/workflow-runs/{run['id']}/resume", json={"agent_key": "nobody", "choice": SIM})
    assert bad.status_code == 422
    set_provider_override(None)  # the retry really uses the chosen model: the simulator, Haiku, low effort
    retried = client.post(f"{API}/workflow-runs/{run['id']}/resume", json={"agent_key": "ux_designer", "choice": SIM})
    assert retried.status_code == 202
    done = wait_for_run(client, run["id"])
    assert done["status"] == "awaiting_approval" and done["models"]["agents"]["ux_designer"] == SIM
    ux = next(s for s in done["steps"] if s["agent_key"] == "ux_designer")
    assert ux["model"] == "claude-haiku-5-5" and ux["effort"] == "low"
    runs = client.get(f"{API}/projects/{project['id']}/agent-runs", params={"workflow_run_id": run["id"]}).json()
    assert sum(r["agent_key"] == "product_owner" for r in runs) == 1  # its output was kept, not redone


def test_bulk_add_and_analyse_all_new_requirements(client, simulated):
    project, created = project_with(client, "Book visits", "Cancel visits", "Remind patients")
    assert created == {"created": ["R-1", "R-2", "R-3"], "started": [], "skipped": []}
    started = client.post(f"{API}/projects/{project['id']}/requirements/analyze",
                          json={"keys": ["R-1", "r-3"], "models": {"default": SIM}}).json()
    assert [s["key"] for s in started["started"]] == ["R-1", "R-3"]
    for s in started["started"]:
        assert wait_for_run(client, s["workflow_run_id"])["models"]["default"] == SIM
    rest = client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={}).json()  # not analysed yet
    assert [s["key"] for s in rest["started"]] == ["R-2"]
    wait_for_run(client, rest["started"][0]["workflow_run_id"])
    again = client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={"keys": ["R-1"]}).json()
    assert again["skipped"] == [{"key": "R-1", "reason": "Requirement R-1 already has an analysis in progress"}]
    assert client.post(f"{API}/projects/{project['id']}/requirements/analyze", json={"keys": ["R-9"]}).status_code == 404


def test_bulk_add_can_start_the_analysis_right_away(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Batch now", "skip_inception": True}).json()
    result = client.post(f"{API}/projects/{project['id']}/requirements/bulk", json={
        "items": [{"title": "Book visits", "description": "Patients book visits"},
                  {"title": "Pay online", "description": "Patients pay for a visit"}],
        "analyse": True, "models": {"default": SIM}}).json()
    assert result["created"] == ["R-1", "R-2"] and [s["key"] for s in result["started"]] == ["R-1", "R-2"]
    for s in result["started"]:
        assert wait_for_run(client, s["workflow_run_id"])["status"] == "awaiting_approval"


def test_models_cheapest_first_with_haiku_default(client, monkeypatch):
    from app.core.config import settings
    assert [m["model"] for m in CLOUD_MODELS] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5",
                                                  "claude-fable-5-2"]
    monkeypatch.setattr(settings, "llm_cloud_model", None)
    monkeypatch.setattr(settings, "llm_default_mode", "simulation")
    assert default_choice("product_owner").model == "claude-haiku-5-5"
    monkeypatch.setattr(settings, "llm_default_mode", "agent")
    assert default_choice("product_owner") == ModelChoice(provider="agent_cli", model="claude:haiku")
    listed = client.get(f"{API}/llm/models").json()
    assert [m["tier"] for m in listed["cloud"]] == ["haiku", "sonnet", "opus", "fable"]
    claude = next(a for a in listed["agent_cli"]["agents"] if a["key"] == "claude")
    assert claude["effort"] and [m["tier"] for m in claude["models"]] == ["haiku", "sonnet", "opus", None]
