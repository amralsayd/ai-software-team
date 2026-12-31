import copy
import time

import pytest

from app.agents import schemas
from app.llm.base import LLMError
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from tests import analysis_fixtures as fx

API = "/api/v1"


@pytest.fixture()
def fake_llm():
    holder = {}

    def install(**overrides):
        provider = FakeProvider(fx.responses(**overrides))
        set_provider_override(provider)
        holder["provider"] = provider
        return provider

    yield install
    set_provider_override(None)


def wait_for_run(client, run_id, timeout=15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = client.get(f"{API}/workflow-runs/{run_id}").json()
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.05)
    raise AssertionError(f"Run did not finish: {run}")


@pytest.fixture()
def project(client):
    p = client.post(f"{API}/projects", json={"name": "E-Learning Platform", "description": "Online courses and exams"}).json()
    client.post(f"{API}/projects/{p['id']}/requirements",
                json={"title": "Online exams", "description": "Learners take timed online exams with multiple-choice questions"})
    client.post(f"{API}/projects/{p['id']}/requirements",
                json={"title": "Resume exam after disconnection",
                      "description": "If a learner loses connection during an exam they continue from the last question",
                      "priority": "high"})
    return p


def analyze(client, project_id, key="R-2"):
    response = client.post(f"{API}/projects/{project_id}/requirements/{key}/analyze")
    assert response.status_code == 202, response.text
    return wait_for_run(client, response.json()["id"])


def test_requirements_get_sequential_keys(client, project):
    keys = [r["key"] for r in client.get(f"{API}/projects/{project['id']}/requirements").json()]
    assert sorted(keys) == ["R-1", "R-2"]


def test_full_analysis_produces_linked_draft_backlog(client, project, fake_llm):
    provider = fake_llm()
    run = analyze(client, project["id"])
    assert run["status"] == "awaiting_approval", run
    assert [s["status"] for s in run["steps"]] == ["succeeded"] * 6
    assert [s["agent_key"] for s in run["steps"]] == [
        "product_owner", "business_analyst", "ux_designer", "solution_architect", "qa_tester", "scrum_master"]

    # Each agent sees the requirement, the glossary/other requirements, and every earlier agent's output.
    calls = {c["output_type"]: c["user"] for c in provider.calls}
    assert "Resume exam after disconnection" in calls[schemas.ProductOwnerOutput]
    assert "R-1: Online exams" in calls[schemas.BusinessAnalystOutput]
    ux_context = calls[schemas.UxDesignerOutput]
    assert "Output of the Product Owner" in ux_context and "Output of the Business Analyst" in ux_context
    assert "Output of the UX Designer" in calls[schemas.SolutionArchitectOutput]
    assert "Output of the QA Engineer" in calls[schemas.ScrumMasterOutput]
    assert "UX Designer" in provider.calls[2]["system"]

    detail = client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()
    assert detail["requirement"]["analysis_status"] == "awaiting_approval"
    [feature] = detail["backlog"]
    assert feature["key"] == "F-1" and feature["status"] == "draft"
    s1, s2 = feature["stories"]
    assert (s1["key"], s2["key"]) == ("S-1", "S-2")
    kinds = {c["kind"] for c in s2["acceptance_criteria"]}
    assert kinds == {"functional", "business", "edge", "ux"}
    assert s2["ux_spec"]["screens"][0]["name"] == "Resume dialog"
    assert len(s2["test_scenarios"]) == 2
    assert [t["key"] for t in s1["tasks"]] == ["T-1", "T-2", "T-3"]
    assert s1["tasks"][2]["depends_on"] == ["T-1", "T-2"]

    # Approved backlog is still empty; the draft waits for a human decision.
    assert client.get(f"{API}/projects/{project['id']}/backlog").json() == []
    [approval] = client.get(f"{API}/projects/{project['id']}/approvals", params={"status": "pending"}).json()
    assert approval["requested_data"] == {"requirement_key": "R-2", "report_id": run["report_id"], "features": 1,
                                          "stories": 2, "tasks": 6, "test_scenarios": 4, "ux_specs": 2}

    report = client.get(f"{API}/reports/{run['report_id']}").text
    for section in ("## Summary", "## Backlog", "**UX specification**", "## Architecture", "## Implementation plan",
                    "## Knowledge links", "## Open questions for the project owner", "## Agent runs"):
        assert section in report
    assert "depends on R-1" in report
    assert "| T-3 Autosave tests | S-1 | testing | 2 | T-1, T-2 |" in report
    assert "Should time spent offline count against the exam time limit?" in report


def test_concepts_connect_items_and_requirements(client, project, fake_llm):
    fake_llm()
    analyze(client, project["id"])
    concepts = {c["name"]: c for c in client.get(f"{API}/projects/{project['id']}/concepts").json()}
    assert set(concepts) == {"Exam attempt", "Learner", "Exam timer"}
    detail = client.get(f"{API}/projects/{project['id']}/concepts/{concepts['Exam attempt']['id']}").json()
    assert {i["key"] for i in detail["linked"]["requirement"]} == {"R-2"}
    assert {i["key"] for i in detail["linked"]["story"]} == {"S-2"}     # "...continue my exam attempt..."
    assert {i["key"] for i in detail["linked"]["task"]} == {"T-4"}      # "...for an exam attempt"
    assert "Learner" in [c["name"] for c in detail["related_concepts"]]

    graph = client.get(f"{API}/projects/{project['id']}/knowledge-graph").json()
    relations = {e["relation"] for e in graph["edges"]}
    assert {"contains", "depends_on", "mentions"} <= relations
    requirement_ids = {n["key"]: n["id"] for n in graph["nodes"] if n["type"] == "requirement"}
    assert any(e["relation"] == "depends_on" and e["source"] == requirement_ids["R-2"]
               and e["target"] == requirement_ids["R-1"] for e in graph["edges"])


def test_approval_publishes_backlog_and_task_brief(client, project, fake_llm):
    fake_llm()
    run = analyze(client, project["id"])
    decision = client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    assert decision.json()["status"] == "approved"
    [feature] = client.get(f"{API}/projects/{project['id']}/backlog").json()
    assert feature["status"] == "approved"
    assert {t["status"] for s in feature["stories"] for t in s["tasks"]} == {"backlog"}
    requirement = client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()["requirement"]
    assert requirement["analysis_status"] == "approved"
    assert client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"}).status_code == 409
    # an approved requirement can be re-analysed (a revision): see tests/test_reanalysis.py

    brief = client.get(f"{API}/projects/{project['id']}/tasks/T-5/brief")
    assert brief.headers["content-type"].startswith("text/markdown")
    text = brief.text
    assert "# Task brief — T-5: Resume dialog" in text
    assert "Requirement **R-2**" in text and "Story **S-2**" in text
    assert "## UX specification" in text and "Continue exam" in text          # frontend task carries UX
    assert "`GET /attempts/{id}/progress`" in text                             # architecture for its story
    assert "T-4 Progress API (backlog)" in text                                 # blocked by
    assert "T-6 Resume tests" in text                                           # unblocks
    assert "**Exam attempt**" in text
    assert "Commits and pull request reference T-5" in text

    trace = client.get(f"{API}/projects/{project['id']}/traceability").json()
    assert [r["story"] for r in trace["rows"]] == ["S-1", "S-2"]
    assert trace["rows"][1]["ux_criteria"] == 1 and trace["rows"][1]["has_ux_spec"]
    assert trace["gaps"] == [{"item": "R-1", "problem": "Not analysed yet (not_analyzed)"}]


def test_request_changes_reanalyses_with_feedback(client, project, fake_llm):
    provider = fake_llm()
    run = analyze(client, project["id"])
    assert client.post(f"{API}/approvals/{run['approval_id']}/decision",
                       json={"decision": "request_changes"}).status_code == 422  # comment required
    result = client.post(f"{API}/approvals/{run['approval_id']}/decision",
                         json={"decision": "request_changes", "comment": "Timer keeps running while offline."}).json()
    assert result["status"] == "changes_requested" and result["new_workflow_run_id"]
    new_run = wait_for_run(client, result["new_workflow_run_id"])
    assert new_run["status"] == "awaiting_approval" and new_run["feedback"] == "Timer keeps running while offline."
    assert "Timer keeps running while offline." in provider.calls[-1]["user"]
    detail = client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()
    assert detail["latest_run"]["id"] == new_run["id"] and detail["previous_run_ids"] == [run["id"]]
    # old drafts were discarded; new keys continue the sequence
    assert [f["key"] for f in detail["backlog"]] == ["F-2"]
    assert [s["key"] for s in detail["backlog"][0]["stories"]] == ["S-3", "S-4"]
    assert len(client.get(f"{API}/projects/{project['id']}/reports").json()) == 2


def test_reject_discards_drafts_and_links(client, project, fake_llm):
    fake_llm()
    run = analyze(client, project["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "reject", "comment": "Out of scope"})
    assert client.get(f"{API}/projects/{project['id']}/backlog", params={"include_drafts": True}).json() == []
    graph = client.get(f"{API}/projects/{project['id']}/knowledge-graph").json()
    assert [e for e in graph["edges"] if e["relation"] != "contains"] == []
    assert client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()[
        "requirement"]["analysis_status"] == "rejected"


def test_invalid_output_is_repaired_once(client, project, fake_llm):
    broken = copy.deepcopy(fx.PRODUCT_OWNER)
    broken["features"][0]["stories"][1]["acceptance_criteria"] = []
    provider = fake_llm(ProductOwnerOutput=[broken, copy.deepcopy(fx.PRODUCT_OWNER)])
    run = analyze(client, project["id"])
    assert run["status"] == "awaiting_approval"
    po_step = run["steps"][0]
    assert po_step["attempts"] == 2 and po_step["warnings"] == []
    assert "Story S2 has no acceptance criteria" in provider.calls[1]["user"]


def test_ux_spec_must_cover_every_story(client, project, fake_llm):
    partial = copy.deepcopy(fx.UX_DESIGNER)
    partial["story_specs"] = partial["story_specs"][:1]
    fake_llm(UxDesignerOutput=partial)  # same incomplete answer twice
    run = analyze(client, project["id"])
    ux_step = run["steps"][2]
    assert ux_step["attempts"] == 2 and ux_step["warnings"] == ["Story S2 has no UX spec"]
    trace = client.get(f"{API}/projects/{project['id']}/traceability").json()
    assert {"item": "S-2", "problem": "No UX specification or UX acceptance criteria"} in trace["gaps"]


def test_failed_agent_stops_run_and_resume_continues(client, project, fake_llm):
    provider = fake_llm(SolutionArchitectOutput=LLMError("Anthropic rate limit reached; retry later"))
    run = analyze(client, project["id"])
    assert run["status"] == "failed"
    assert run["error"] == "solution_architect failed: Anthropic rate limit reached; retry later"
    assert [s["status"] for s in run["steps"]] == ["succeeded"] * 3 + ["failed", "pending", "pending"]
    calls_before = len(provider.calls)

    provider.responses[schemas.SolutionArchitectOutput] = copy.deepcopy(fx.SOLUTION_ARCHITECT)
    resumed = client.post(f"{API}/workflow-runs/{run['id']}/resume")
    assert resumed.status_code == 202
    finished = wait_for_run(client, run["id"])
    assert finished["status"] == "awaiting_approval"
    assert [c["output_type"] for c in provider.calls[calls_before:]] == [
        schemas.SolutionArchitectOutput, schemas.QaOutput, schemas.ScrumMasterOutput]


def test_second_requirement_links_to_existing_concepts(client, project, fake_llm):
    fake_llm()
    run = analyze(client, project["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    client.post(f"{API}/projects/{project['id']}/requirements",
                json={"title": "Exam analytics", "description": "Teachers see how long each exam attempt took"})

    second = copy.deepcopy(fx.PRODUCT_OWNER)
    second["concepts"] = []  # agent names no concepts: the link must come from the glossary scan
    provider = fake_llm(ProductOwnerOutput=second)
    analyze(client, project["id"], key="R-3")
    assert "Exam attempt: One learner's sitting" in provider.calls[0]["user"]   # glossary is in the context
    concepts = {c["name"]: c["id"] for c in client.get(f"{API}/projects/{project['id']}/concepts").json()}
    detail = client.get(f"{API}/projects/{project['id']}/concepts/{concepts['Exam attempt']}").json()
    assert {i["key"] for i in detail["linked"]["requirement"]} == {"R-2", "R-3"}


def test_only_one_active_analysis_per_requirement(client, project, fake_llm):
    import threading

    gate = threading.Event()

    def slow(system, user):
        gate.wait(5)
        return copy.deepcopy(fx.PRODUCT_OWNER)

    fake_llm(ProductOwnerOutput=slow)
    first = client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze")
    assert first.status_code == 202
    second = client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze")
    assert second.status_code == 409
    gate.set()
    wait_for_run(client, first.json()["id"])


def test_interrupted_analysis_is_resumable(client, project, fake_llm):
    from app.db.session import SessionLocal
    from app.models.workflow import WorkflowRun
    from app.services.analysis import recover_interrupted_analyses

    requirement = client.get(f"{API}/projects/{project['id']}/requirements").json()[0]
    with SessionLocal() as db:
        run = WorkflowRun(project_id=project["id"], workflow_type="requirement_analysis", status="running",
                          current_step="ux_designer",
                          state_snapshot={"requirement_id": requirement["id"], "actor": "test-admin",
                                          "outputs": {"product_owner": fx.PRODUCT_OWNER,
                                                      "business_analyst": fx.BUSINESS_ANALYST}, "warnings": {}})
        db.add(run)
        db.commit()
        run_id = str(run.id)
    assert recover_interrupted_analyses() == 1
    assert client.get(f"{API}/workflow-runs/{run_id}").json()["status"] == "failed"
    provider = fake_llm()
    client.post(f"{API}/workflow-runs/{run_id}/resume")
    assert wait_for_run(client, run_id)["status"] == "awaiting_approval"
    assert provider.calls[0]["output_type"] is schemas.UxDesignerOutput


def test_scrum_master_dependency_cycle_is_rejected():
    from app.agents.validation import check_scrum_master

    out = schemas.ScrumMasterOutput.model_validate(copy.deepcopy(fx.SCRUM_MASTER))
    out.tasks[0].depends_on = ["T3"]
    problems = check_scrum_master(out, {"S1", "S2"})
    assert any(p.startswith("Dependency cycle: T1 -> T3 -> T1") for p in problems)


def test_business_analyst_unknown_refs_are_reported():
    from app.agents.validation import check_business_analyst

    out = schemas.BusinessAnalystOutput.model_validate(copy.deepcopy(fx.BUSINESS_ANALYST))
    problems = check_business_analyst(out, {"S1"}, {"R-9"})
    assert "Unknown story ref 'S2'. Valid refs: S1" in problems
    assert "Requirement key 'R-1' does not exist in this project" in problems
