import base64
import json
import struct
import time
import zlib

import pytest

from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider

API = "/api/v1"
BRIEF = {"problem": "Leave requests are handled by email and managers lose track of them.",
         "target_users": "Employees, Line managers, HR officers",
         "goals": ["Employees submit leave requests online", "Managers approve or reject requests with a reason",
                   "HR sees leave balances in real time"],
         "examples": ["Sara requests three days off next week; her manager approves it from his phone"],
         "constraints": "Must integrate with the existing HR system; Arabic and English",
         "success_metrics": ["90% of requests decided within 2 days"]}
LINKS = [{"url": "https://example.com/leave-tool", "title": "Example leave tool", "kind": "competitor", "notes": "Popular"},
         {"url": "https://example.org/hr-benchmark", "title": "HR benchmark", "kind": "benchmark"}]


def png_bytes() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))


@pytest.fixture()
def gate(monkeypatch):
    from app.services import inception
    monkeypatch.setattr(inception.settings, "inception_gate", True)


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider(model="claude-opus-5-5"))
    yield
    set_provider_override(None)


def create(client, name="Leave Portal", **extra):
    response = client.post(f"{API}/projects", json={"name": name, "description": "A portal to request and approve leave",
                                                    "brief": BRIEF, "links": LINKS, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def wait_inception(client, project_id, timeout=15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/projects/{project_id}/inception").json()
        if data["latest_run"] and data["latest_run"]["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def test_project_brief_links_and_validation(client):
    project = create(client)
    assert project["brief"]["goals"] == BRIEF["goals"] and project["links"][0]["kind"] == "competitor"
    assert project["inception_status"] == "not_started"
    bad = client.post(f"{API}/projects", json={"name": "Bad", "links": [{"url": "javascript:alert(1)"}]})
    assert bad.status_code == 422
    updated = client.patch(f"{API}/projects/{project['id']}", json={"brief": {**BRIEF, "notes": "Pilot in Riyadh"}}).json()
    assert updated["brief"]["notes"] == "Pilot in Riyadh"
    assert create(client, "Existing product", skip_inception=True)["inception_status"] == "skipped"


def test_images(client, monkeypatch):
    project = create(client)
    url = f"{API}/projects/{project['id']}/assets"
    response = client.post(url, data={"caption": "Paper form used today"}, files={"file": ("form.png", png_bytes(), "image/png")})
    assert response.status_code == 201 and response.json()["media_type"] == "image/png"
    image = client.get(f"{API}/project-assets/{response.json()['id']}/file")
    assert image.content == png_bytes() and image.headers["content-type"] == "image/png"
    assert client.post(url, files={"file": ("x.svg", b"<svg onload=alert(1)/>", "image/svg+xml")}).status_code == 415
    from app.api.routes import inception as routes
    monkeypatch.setattr(routes.settings, "project_max_images", 1)
    assert client.post(url, files={"file": ("b.png", png_bytes(), "image/png")}).status_code == 409
    assert client.delete(f"{API}/project-assets/{response.json()['id']}").status_code == 204
    assert client.get(url).json() == []


def test_gate_blocks_requirement_analysis_until_idea_passes(client, gate):
    project = create(client)
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Submit leave", "description": "Employees submit leave"})
    blocked = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze")
    assert blocked.status_code == 409 and "idea" in blocked.json()["detail"]
    client.post(f"{API}/projects/{project['id']}/inception/skip", json={"reason": "Already validated with HR"})
    set_provider_override(SimulationProvider())
    try:
        response = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze")
        assert response.status_code == 202
        from tests.test_analysis import wait_for_run
        wait_for_run(client, response.json()["id"])
    finally:
        set_provider_override(None)


def test_idea_analysis_end_to_end(client, gate, simulated):
    # a different, partly similar project on the platform
    client.post(f"{API}/projects", json={"name": "Vacation tracker", "skip_inception": True,
                                         "description": "Employees request vacation days and managers approve leave"})
    project = create(client)
    client.post(f"{API}/projects/{project['id']}/assets", data={"caption": "Current paper form"},
                files={"file": ("form.png", png_bytes(), "image/png")})
    response = client.post(f"{API}/projects/{project['id']}/inception/analyze")
    assert response.status_code == 202
    data = wait_inception(client, project["id"])
    run = data["latest_run"]
    assert run["status"] == "awaiting_approval", run
    assert [s["agent_key"] for s in run["steps"]] == ["idea_analyst", "market_researcher", "product_strategist", "experience_designer"]
    assert all(s["simulated"] and s["model"] == "claude-opus-5-5" for s in run["steps"])
    assert data["internal_matches"][0]["name"] == "Vacation tracker"

    market = data["outputs"]["market_researcher"]
    kinds = {s["kind"] for s in market["similar_ideas"]}
    assert kinds == {"benchmark_provided", "internal_project"}
    assert {r["url"] for r in market["benchmark_reviews"]} == {link["url"] for link in LINKS}
    strategy = data["outputs"]["product_strategist"]
    assert strategy["recommendation"] == "proceed"
    assert [f["title"] for f in strategy["initial_features"]][0] == "Employees submit leave requests online"
    assert data["outputs"]["idea_analyst"]["clarity_score"] == 5
    counts = {c["label"]: c["count"] for c in data["contributions"]["market_researcher"]}
    assert counts["benchmarks reviewed"] == 2

    agent_run = client.get(f"{API}/agent-runs/{run['steps'][0]['agent_run_id']}").json()
    assert "Current paper form" in agent_run["attempts"][0]["user_message"]
    report = client.get(f"{API}/reports/{run['report_id']}").text
    for text in ("**Recommendation: PROCEED**", "## Similar ideas", "Vacation tracker", "https://example.org/hr-benchmark",
                 "## Product direction", "no market search was performed", "> Agent: **Market Researcher**"):
        assert text in report

    [approval] = client.get(f"{API}/projects/{project['id']}/approvals", params={"status": "pending"}).json()
    assert approval["approval_type"] == "PROJECT_INCEPTION" and approval["requested_data"]["recommendation"] == "proceed"
    decision = client.post(f"{API}/approvals/{approval['id']}/decision", json={"decision": "approve"}).json()
    assert decision["created_requirements"] == ["R-1", "R-2", "R-3"]
    requirements = client.get(f"{API}/projects/{project['id']}/requirements").json()
    assert {r["source"] for r in requirements} == {"inception"} and {r["priority"] for r in requirements} == {"high", "medium"}
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "approved"
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze")  # gate open
    assert response.status_code == 202
    from tests.test_analysis import wait_for_run
    wait_for_run(client, response.json()["id"])
    improve = client.post(f"{API}/projects/{project['id']}/inception/analyze")  # an approved idea can be improved
    assert improve.status_code == 202 and improve.json()["improvement"]
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "approved"  # meanwhile
    assert wait_inception(client, project["id"])["latest_run"]["status"] == "awaiting_approval"


def test_request_changes_reject_and_duplicates(client, gate, simulated):
    create(client, "Leave Portal A")
    project = create(client, "Leave Portal B")  # same brief: a duplicate of A
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    data = wait_inception(client, project["id"])
    assert data["outputs"]["market_researcher"]["originality"] == "duplicate"
    assert data["outputs"]["product_strategist"]["recommendation"] == "reconsider"
    approval_id = data["latest_run"]["approval_id"]
    changed = client.post(f"{API}/approvals/{approval_id}/decision",
                          json={"decision": "request_changes", "comment": "Focus on HR officers only"}).json()
    data = wait_inception(client, project["id"])
    assert data["latest_run"]["id"] == changed["new_workflow_run_id"]
    assert data["latest_run"]["feedback"] == "Focus on HR officers only"
    client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision", json={"decision": "reject", "comment": "Duplicate"})
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "rejected"
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Anything", "description": "Should be blocked"})
    assert client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").status_code == 409


def test_thin_brief_is_sent_back_for_refinement(client, gate, simulated):
    project = client.post(f"{API}/projects", json={"name": "Vague idea", "description": "Something for our staff"}).json()
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    data = wait_inception(client, project["id"])
    assert data["outputs"]["idea_analyst"]["clarity_score"] == 1
    assert "Problem statement not provided" in data["outputs"]["idea_analyst"]["clarity_gaps"]
    assert data["outputs"]["product_strategist"]["recommendation"] == "refine"


def test_market_researcher_must_review_every_link():
    from app.agents.inception_specs import MarketResearchOutput, check_market

    out = MarketResearchOutput(similar_ideas=[], benchmark_reviews=[{"url": "https://a.test/", "takeaway": "x"}],
                               market_gaps=[], differentiators=[], originality="novel", originality_rationale="r")
    assert check_market(out, ["https://a.test", "https://b.test"]) == ["The provided link https://b.test has no benchmark review"]


def test_claude_receives_images_and_web_search():
    import anthropic

    from app.agents.inception_specs import IdeaAnalysisOutput
    from app.llm.anthropic_provider import AnthropicProvider
    from tests.test_llm_providers import Recorder, _claude_message

    answer = {"summary": "s", "problem_statement": "p", "value_proposition": "v", "target_segments": [], "clarity_score": 3,
              "clarity_gaps": [], "assumptions": [], "risks": [], "questions": []}
    reply = _claude_message(json.dumps(answer))
    reply["content"] = [{"type": "text", "text": "Searching..."}, {"type": "text", "text": json.dumps(answer)}]
    recorder = Recorder(reply)
    try:
        client = anthropic.Anthropic(api_key="k", base_url=recorder.url, max_retries=0)
        image = {"media_type": "image/png", "data": base64.b64encode(png_bytes()).decode()}
        result = AnthropicProvider(model="claude-opus-5-5", client=client).generate(
            system="s", user="the brief", output_type=IdeaAnalysisOutput, images=[image], web_search=True)
    finally:
        recorder.close()
    body = recorder.requests[0]["body"]
    content = body["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/png"
    assert content[-1] == {"type": "text", "text": "the brief"}
    assert body["tools"] == [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
    assert result.output.clarity_score == 3  # the last text block is the structured answer
