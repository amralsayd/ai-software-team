import copy
import io
import json
import time
import zipfile

import pytest
from openpyxl import load_workbook

from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from tests import analysis_fixtures as fx
from tests.test_analysis import analyze, wait_for_run

API = "/api/v1"


@pytest.fixture()
def project(client):
    p = client.post(f"{API}/projects", json={"name": "E-Learning Platform"}).json()
    client.post(f"{API}/projects/{p['id']}/requirements",
                json={"title": "Online exams", "description": "Learners take timed online exams"})
    client.post(f"{API}/projects/{p['id']}/requirements",
                json={"title": "Resume exam after disconnection",
                      "description": "If a learner loses connection during an exam they continue from the last question"})
    return p


@pytest.fixture()
def llm():
    def install(**overrides):
        provider = FakeProvider(fx.all_responses(**overrides))
        set_provider_override(provider)
        return provider

    yield install
    set_provider_override(None)


def wait_for_job(client, job_id, timeout=15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"{API}/deliverable-jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"Job did not finish: {job}")


# --- history -----------------------------------------------------------------------------------

def test_every_attempt_is_kept_with_inputs_and_outputs(client, project, llm):
    broken = copy.deepcopy(fx.PRODUCT_OWNER)
    broken["features"][0]["stories"][0]["acceptance_criteria"] = []
    llm(ProductOwnerOutput=[broken, copy.deepcopy(fx.PRODUCT_OWNER)])
    run = analyze(client, project["id"])

    runs = client.get(f"{API}/projects/{project['id']}/agent-runs", params={"workflow_run_id": run["id"]}).json()
    assert len(runs) == 6
    po = next(r for r in runs if r["agent_key"] == "product_owner")
    detail = client.get(f"{API}/agent-runs/{po['id']}").json()
    first, second = detail["attempts"]
    assert first["system_prompt"].startswith("You are the Product Owner.")
    assert "Resume exam after disconnection" in first["user_message"]
    assert json.loads(first["raw_output"])["summary"] == fx.PRODUCT_OWNER["summary"]
    assert first["problems"] == ["Story S1 has no acceptance criteria"]
    assert "Your previous answer had problems" in second["user_message"] and second["problems"] == []
    assert detail["output"]["features"][0]["ref"] == "F1"
    assert (first["input_tokens"], first["output_tokens"]) == (100, 50)
    assert client.get(f"{API}/projects/{project['id']}/agent-runs", params={"agent_key": "ux_designer"}).json()[0][
        "agent_key"] == "ux_designer"


def test_requirement_history_spans_analyses_decisions_and_deliverables(client, project, llm):
    llm()
    first = analyze(client, project["id"])
    decision = client.post(f"{API}/approvals/{first['approval_id']}/decision",
                           json={"decision": "request_changes", "comment": "Add timer behaviour"}).json()
    second = wait_for_run(client, decision["new_workflow_run_id"])
    client.post(f"{API}/approvals/{second['approval_id']}/decision", json={"decision": "approve"})
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables",
                      json={"types": ["excel_workbook"]}).json()
    wait_for_job(client, job["job_run_id"])

    history = client.get(f"{API}/projects/{project['id']}/requirements/R-2/history").json()
    timeline = history["timeline"]
    assert [(t["type"], t["status"]) for t in timeline] == [
        ("requirement_analysis", "changes_requested"), ("requirement_analysis", "approved"), ("deliverables", "completed")]
    assert timeline[0]["decision"]["comment"] == "Add timer behaviour"
    assert timeline[1]["feedback"] == "Add timer behaviour" and timeline[1]["decision"]["status"] == "approved"
    assert len(timeline[0]["agent_runs"]) == 6 and timeline[0]["input_tokens"] == 600
    assert timeline[2]["deliverable_types"] == ["excel_workbook"]


# --- model choice ----------------------------------------------------------------------------

def test_model_catalog(client):
    catalog = client.get(f"{API}/llm/models").json()
    assert [m["model"] for m in catalog["cloud"]] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5",
                                                      "claude-fable-5-2"]
    assert catalog["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert catalog["local"]["reachable"] is False
    assert catalog["defaults"]["ux_designer"]["provider"] == "anthropic"
    assert set(catalog["defaults"]) >= {"product_owner", "api_designer", "ui_prototyper"}


@pytest.mark.parametrize("models,message", [
    ({"default": {"provider": "anthropic", "model": "gpt-5"}}, "unknown Claude model"),
    ({"agents": {"designer": {"provider": "anthropic", "model": "claude-opus-5-5"}}}, "Unknown agent"),
    ({"agents": {"qa_tester": {"provider": "ollama", "model": "qwen3:14b"}}}, "Ollama is not reachable"),
    ({"default": {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "extreme"}}, None),
])
def test_invalid_model_choices_are_rejected(client, project, models, message):
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze", json={"models": models})
    assert response.status_code == 422
    if message:
        assert message in response.json()["detail"]


def test_chosen_models_reach_each_agent_and_survive_reanalysis(client, project, monkeypatch):
    from app.agents import runner

    used = []
    provider = FakeProvider(fx.all_responses())

    def fake_provider_for(agent_key, choice=None):
        used.append((agent_key, choice.model if choice else None, choice.effort if choice else None))
        return provider

    monkeypatch.setattr(runner, "provider_for", fake_provider_for)
    models = {"default": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
              "agents": {"solution_architect": {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "xhigh"},
                         "qa_tester": {"provider": "anthropic", "model": "claude-haiku-5-5", "effort": "low"}}}
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze", json={"models": models})
    assert response.status_code == 202
    run = wait_for_run(client, response.json()["id"])
    assert run["models"]["agents"]["solution_architect"]["effort"] == "xhigh"
    assert used == [("product_owner", "claude-sonnet-5-5", None), ("business_analyst", "claude-sonnet-5-5", None),
                    ("ux_designer", "claude-sonnet-5-5", None), ("solution_architect", "claude-opus-5-5", "xhigh"),
                    ("qa_tester", "claude-haiku-5-5", "low"), ("scrum_master", "claude-sonnet-5-5", None)]
    po_run = client.get(f"{API}/projects/{project['id']}/agent-runs", params={"agent_key": "product_owner"}).json()[0]
    assert client.get(f"{API}/agent-runs/{po_run['id']}").json()["model_choice"]["model"] == "claude-sonnet-5-5"

    used.clear()
    decision = client.post(f"{API}/approvals/{run['approval_id']}/decision",
                           json={"decision": "request_changes", "comment": "More edge cases"}).json()
    wait_for_run(client, decision["new_workflow_run_id"])
    assert used[3] == ("solution_architect", "claude-opus-5-5", "xhigh")  # same choices on re-analysis


def test_anthropic_provider_uses_chosen_model_and_effort():
    import anthropic

    from app.agents.schemas import ConceptDraft
    from app.llm.anthropic_provider import AnthropicProvider
    from tests.test_llm_providers import Recorder, _claude_message

    recorder = Recorder(_claude_message(json.dumps({"name": "x", "definition": "y"})))
    try:
        client = anthropic.Anthropic(api_key="k", base_url=recorder.url, max_retries=0)
        AnthropicProvider(model="claude-haiku-5-5", effort="low", client=client).generate(
            system="s", user="u", output_type=ConceptDraft)
        AnthropicProvider(model="claude-sonnet-5-5", effort="medium", client=client).generate(
            system="s", user="u", output_type=ConceptDraft)
    finally:
        recorder.close()
    haiku, sonnet = (r["body"] for r in recorder.requests)
    assert haiku["model"] == "claude-haiku-5-5" and haiku["output_config"]["effort"] == "low"
    assert "fallbacks" not in haiku  # Haiku has no server-side refusal fallback
    assert sonnet["output_config"]["effort"] == "medium" and sonnet["fallbacks"] == "default"


# --- deliverables ------------------------------------------------------------------------------

def test_options_depend_on_the_analysis(client, project, llm):
    assert client.get(f"{API}/projects/{project['id']}/requirements/R-2/deliverables/options").status_code == 409
    no_api = copy.deepcopy(fx.SOLUTION_ARCHITECT)
    no_api["api_endpoints"] = []
    llm(SolutionArchitectOutput=no_api)
    analyze(client, project["id"])
    options = {o["type"]: o for o in client.get(
        f"{API}/projects/{project['id']}/requirements/R-2/deliverables/options").json()["options"]}
    assert not options["openapi"]["recommended"] and options["openapi"]["reason"] == "No API endpoints in the design"
    assert options["html_prototype"]["recommended"] and options["html_prototype"]["reason"] == "2 screen(s) in the UX specification"
    assert options["excel_workbook"]["recommended"]
    assert options["figma"]["available"] is False and "HTML prototype" in options["figma"]["reason"]


def test_recommended_deliverables_are_generated(client, project, llm):
    llm()
    run = analyze(client, project["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables").json()
    assert [d["type"] for d in job["deliverables"]] == ["openapi", "postman_collection", "integration_guide",
                                                        "html_prototype", "screen_flows", "diagrams", "excel_workbook"]
    job = wait_for_job(client, job["job_run_id"])
    assert job["status"] == "completed", [(d["type"], d["error"]) for d in job["deliverables"]]
    by_type = {d["type"]: d for d in job["deliverables"]}

    def fetch(kind, name):
        response = client.get(f"{API}/deliverables/{by_type[kind]['id']}/files/{name}")
        assert response.status_code == 200
        assert response.headers["content-disposition"].startswith("attachment")
        return response

    spec = fetch("openapi", "openapi.json").json()
    assert set(spec["paths"]) == {"/attempts/{id}/answers/{questionId}", "/attempts/{id}/progress"}
    assert "SwaggerUIBundle" in fetch("openapi", "swagger.html").text

    collection = fetch("postman_collection", "R-2.postman_collection.json").json()
    [folder] = collection["item"]
    save = next(i for i in folder["item"] if i["name"] == "Save one answer")
    assert save["request"]["method"] == "PUT"
    assert save["request"]["url"]["raw"] == "{{baseUrl}}/attempts/:id/answers/:questionId"
    assert json.loads(save["request"]["body"]["raw"]) == {"optionIds": ["opt-b"]}
    assert "Stories: S-1" in save["request"]["description"]
    assert collection["auth"]["type"] == "bearer"
    assert {"key": "baseUrl", "value": "https://api.example.test"} in collection["variable"]

    assert "## Authentication" in fetch("integration_guide", "R-2-integration-guide.md").text
    assert "Resume dialog" in fetch("html_prototype", "index.html").text
    flows = fetch("screen_flows", "screen-flows.md").text
    assert "## S-2 · Resume from last question" in flows and "```mermaid" in flows and "| Continue button | Continue exam |" in flows
    diagrams = fetch("diagrams", "diagrams.md").text
    assert diagrams.count("```mermaid") == 5 and "T_1 --> T_2" in diagrams and "erDiagram" in diagrams

    workbook = load_workbook(io.BytesIO(fetch("excel_workbook", "R-2-analysis.xlsx").content))
    assert workbook.sheetnames == ["Overview", "Stories", "Acceptance criteria", "UX specs", "Test scenarios", "Tasks",
                                   "API endpoints", "Traceability", "Concepts", "Open questions"]
    tasks = list(workbook["Tasks"].iter_rows(values_only=True))
    assert tasks[0][:3] == ("Task", "Story", "Title") and tasks[3][0] == "T-3" and tasks[3][5] == "T-1, T-2"
    assert len(list(workbook["Acceptance criteria"].iter_rows())) == 1 + 7

    bundle = client.get(f"{API}/projects/{project['id']}/requirements/R-2/deliverables/bundle")
    names = zipfile.ZipFile(io.BytesIO(bundle.content)).namelist()
    assert "openapi/openapi.yaml" in names and "excel_workbook/R-2-analysis.xlsx" in names
    assert "html_prototype/app.js" in names


def test_postman_alone_adds_the_openapi_spec(client, project, llm):
    llm()
    analyze(client, project["id"])  # drafts are enough to export
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables",
                      json={"types": ["postman_collection"]}).json()
    assert [d["type"] for d in job["deliverables"]] == ["openapi", "postman_collection"]
    assert wait_for_job(client, job["job_run_id"])["status"] == "completed"


def test_invalid_openapi_fails_only_its_dependents(client, project, llm):
    llm(OpenApiOutput={"openapi_yaml": "openapi: 3.1.0\ninfo: {title: x}\npaths: {}", "assumptions": []})
    analyze(client, project["id"])
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables",
                      json={"types": ["openapi", "postman_collection", "excel_workbook"]}).json()
    job = wait_for_job(client, job["job_run_id"])
    by_type = {d["type"]: d for d in job["deliverables"]}
    assert job["status"] == "completed_with_errors"
    assert by_type["openapi"]["status"] == "failed" and "Not a valid OpenAPI document" in by_type["openapi"]["error"]
    assert by_type["postman_collection"]["error"] == "Needs an OpenAPI specification, and generating it failed"
    assert by_type["excel_workbook"]["status"] == "ready"


def test_missing_endpoint_is_repaired(client, project, llm):
    partial = fx.OPENAPI_YAML.replace("/attempts/{id}/progress:", "/attempts/{id}/status:")
    provider = llm(OpenApiOutput=[{"openapi_yaml": partial, "assumptions": []}, copy.deepcopy(fx.API_DESIGNER)])
    analyze(client, project["id"])
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables", json={"types": ["openapi"]}).json()
    assert wait_for_job(client, job["job_run_id"])["status"] == "completed"
    assert "Missing operation GET /attempts/{id}/progress from the architecture" in provider.calls[-1]["user"]


def test_prototype_must_be_offline(client, project, llm):
    online = copy.deepcopy(fx.UI_PROTOTYPER)
    online["files"][2]["content"] = "fetch('https://cdn.example.com/data.json')"
    llm(PrototypeOutput=online)  # same unsafe answer on the repair attempt
    analyze(client, project["id"])
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables",
                      json={"types": ["html_prototype"]}).json()
    [prototype] = wait_for_job(client, job["job_run_id"])["deliverables"]
    assert prototype["status"] == "failed"
    assert "app.js uses external URL" in prototype["error"] and "fetch()" in prototype["error"]


def test_unknown_type_and_deliverable_model_choice(client, project, llm):
    llm()
    analyze(client, project["id"])
    url = f"{API}/projects/{project['id']}/requirements/R-2/deliverables"
    assert client.post(url, json={"types": ["figma"]}).status_code == 422
    bad = {"types": ["openapi"], "models": {"agents": {"product_owner": {"provider": "anthropic", "model": "claude-opus-5-5"}}}}
    assert "Unknown agent" in client.post(url, json=bad).json()["detail"]
    ok = {"types": ["openapi"], "models": {"agents": {"api_designer": {"provider": "anthropic", "model": "claude-fable-5-2"}}}}
    response = client.post(url, json=ok)
    assert response.status_code == 202
    assert wait_for_job(client, response.json()["job_run_id"])["status"] == "completed"
