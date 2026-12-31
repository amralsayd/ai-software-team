"""Answering the agents' questions, applying the refined brief, rerunning from a step, improvement rounds, and the
project files folder with where each agent ran."""
import json
import time
from pathlib import Path

import pytest

from app.core.config import settings
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import wait_for_run
from tests.test_inception import wait_inception

API = "/api/v1"


@pytest.fixture()
def simulated():
    set_provider_override(SimulationProvider())
    yield
    set_provider_override(None)


@pytest.fixture()
def files(tmp_path, monkeypatch):
    from app.services import project_files
    monkeypatch.setattr(settings, "project_files_dir", str(tmp_path))
    yield tmp_path
    project_files.wait_idle()  # no background write may still read the database when the next test cleans it


def thin_project(client, name="Price Check"):
    project = client.post(f"{API}/projects", json={
        "name": name, "description": "Scan a product barcode and compare its price with earlier purchases",
        "brief": {"problem": "Shoppers do not know whether today's price is a good one"}}).json()
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    return project, wait_inception(client, project["id"])


def approval_of(client, project, approval_id):
    return next(a for a in client.get(f"{API}/projects/{project['id']}/approvals").json() if a["id"] == approval_id)


def attempts_of(client, run, agent_key):
    step = next(s for s in run["steps"] if s["agent_key"] == agent_key)
    return client.get(f"{API}/agent-runs/{step['agent_run_id']}").json()


def test_answers_continue_the_idea_analysis(client, simulated):
    project, data = thin_project(client)
    run = data["latest_run"]
    asked = [q["question"] for q in run["questions"]]
    assert asked and all(q["asked_by"] == "idea_analyst" for q in run["questions"])
    first = asked[0]
    url = f"{API}/approvals/{run['approval_id']}/answers"
    saved = client.post(url, json={"answers": [{"question": first, "answer": "Saudi shoppers, weekly buyers"}],
                                   "save_only": True}).json()
    assert saved == {"approval_id": run["approval_id"], "status": "pending", "saved": 1, "new_workflow_run_id": None}
    again = wait_inception(client, project["id"])["latest_run"]
    assert next(q for q in again["questions"] if q["question"] == first)["answer"] == "Saudi shoppers, weekly buyers"
    # questions the run never asked are ignored, unless the owner adds them
    result = client.post(url, json={"answers": [{"question": first, "answer": "Saudi shoppers, weekly buyers"},
                                                {"question": "Invented?", "answer": "ignored"},
                                                {"question": "Offline use?", "answer": "Not in v1", "added": True}],
                                    "comment": "Keep it simple"}).json()
    assert result["status"] == "changes_requested" and result["new_workflow_run_id"]
    new = wait_inception(client, project["id"])
    assert new["latest_run"]["id"] == result["new_workflow_run_id"]
    assert {a["question"] for a in new["latest_run"]["answers"]} == {first, "Offline use?"}
    assert first not in [q["question"] for q in new["latest_run"]["questions"]]  # not asked twice
    context = attempts_of(client, new["latest_run"], "idea_analyst")["attempts"][0]["user_message"]
    assert f"## Q: {first}\nSaudi shoppers, weekly buyers" in context and "Keep it simple" in context
    approval = approval_of(client, project, run["approval_id"])
    assert approval["decision"].startswith(f"Q: {first}\nA: Saudi shoppers")
    assert client.post(url, json={"answers": []}).status_code == 409  # already decided


def test_approval_applies_the_refined_brief(client, simulated):
    project, data = thin_project(client)
    run = data["latest_run"]
    client.post(f"{API}/approvals/{run['approval_id']}/answers", json={"answers": [
        {"question": run["questions"][0]["question"], "answer": "Only Saudi Arabia and Egypt in v1"}]})
    data = wait_inception(client, project["id"])
    proposed = data["proposed_brief"]
    assert proposed["target_users"]["current"] == "" and proposed["target_users"]["proposed"]
    assert "Only Saudi Arabia and Egypt in v1" in proposed["notes"]["proposed"]
    assert "problem" not in proposed  # the owner's own problem statement is kept as it is
    decision = client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision",
                           json={"decision": "approve"}).json()
    assert decision["status"] == "approved"
    brief = client.get(f"{API}/projects/{project['id']}").json()["brief"]
    assert brief["target_users"] == proposed["target_users"]["proposed"] and brief["goals"]
    assert brief["problem"] == "Shoppers do not know whether today's price is a good one"
    audit = client.get(f"{API}/projects/{project['id']}/audit-logs").json()
    refined = next(a for a in audit if a["action"] == "project.brief_refined")
    assert refined["before"]["brief"]["target_users"] == ""


def test_approval_can_keep_the_brief(client, simulated):
    project, data = thin_project(client)
    client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision",
                json={"decision": "approve", "apply_brief": False, "create_requirements": False})
    after = client.get(f"{API}/projects/{project['id']}").json()
    assert after["brief"]["target_users"] == "" and after["inception_status"] == "approved"
    assert client.get(f"{API}/projects/{project['id']}/requirements").json() == []


def test_rerun_from_a_step_reuses_the_earlier_outputs(client, simulated):
    project, data = thin_project(client)
    old = data["latest_run"]
    assert client.post(f"{API}/projects/{project['id']}/inception/analyze",
                       json={"from_step": "nope"}).status_code == 422
    response = client.post(f"{API}/projects/{project['id']}/inception/analyze", json={"from_step": "product_strategist"})
    assert response.status_code == 202 and response.json()["from_step"] == "product_strategist"
    new = wait_inception(client, project["id"])["latest_run"]
    assert [s["status"] for s in new["steps"]] == ["reused", "reused", "succeeded", "succeeded"]
    assert new["reused"] == {"idea_analyst": old["id"], "market_researcher": old["id"]}
    assert new["steps"][0]["agent_run_id"] == old["steps"][0]["agent_run_id"]  # the reused run is shown
    assert approval_of(client, project, old["approval_id"])["status"] == "superseded"
    pending = client.get(f"{API}/projects/{project['id']}/approvals", params={"status": "pending"}).json()
    assert [a["workflow_run_id"] for a in pending] == [new["id"]]


def test_improvement_round_keeps_the_idea_approved_and_adds_only_new_requirements(client, simulated):
    project, data = thin_project(client)
    first = client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision", json={"decision": "approve"}).json()
    assert first["created_requirements"]
    improve = client.post(f"{API}/projects/{project['id']}/inception/analyze", json={"from_step": "market_researcher"})
    assert improve.json()["improvement"]
    run = wait_inception(client, project["id"])["latest_run"]
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "approved"
    rejected = client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "reject"}).json()
    assert rejected["status"] == "rejected"
    assert client.get(f"{API}/projects/{project['id']}").json()["inception_status"] == "approved"  # still approved
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    run = wait_inception(client, project["id"])["latest_run"]
    again = client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"}).json()
    assert again["created_requirements"] == []  # the same features already exist
    assert len(client.get(f"{API}/projects/{project['id']}/requirements").json()) == len(first["created_requirements"])


def test_requirement_analysis_questions_can_be_answered(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Clinic", "skip_inception": True}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Book visits", "description": "Patients book"})
    run = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
    assert run["questions"] and {q["asked_by"] for q in run["questions"]} <= {"product_owner", "business_analyst"}
    question = run["questions"][0]["question"]
    result = client.post(f"{API}/approvals/{run['approval_id']}/answers",
                         json={"answers": [{"question": question, "answer": "Online payment is out of scope"}]}).json()
    new = wait_for_run(client, result["new_workflow_run_id"])
    assert new["answers"][0]["answer"] == "Online payment is out of scope"
    assert question not in [q["question"] for q in new["questions"]]
    context = attempts_of(client, new, "product_owner")["attempts"][0]["user_message"]
    assert f"## Q: {question}\nOnline payment is out of scope" in context


def wait_for_file(path: Path, text: str, timeout=10.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and text in path.read_text(encoding="utf-8"):
            return path.read_text(encoding="utf-8")
        time.sleep(0.05)
    raise AssertionError(f"{path} never contained {text!r}")


def test_project_files_and_where_agents_ran(client, simulated, files):
    project, data = thin_project(client, name="سعر المنتج")
    folder = files / f"project-{project['id'][:8]}"  # no English name: project-<id8>
    wait_for_file(folder / "README.md", folder.name)  # written last by the pipeline after it finished
    run_dir = next((folder / "analysis" / "runs" / "idea-analysis").glob("01_*"))
    assert "awaiting_approval" in (run_dir / "run.json").read_text()
    for name in ("1_idea_analyst/input.md", "1_idea_analyst/output.json", "2_market_researcher/execution.json",
                 "3_product_strategist/output.json", "report.md"):
        assert (run_dir / name).is_file(), name
    ran = json.loads((run_dir / "1_idea_analyst/execution.json").read_text())["attempts"][0]["ran_at"]
    assert ran["kind"] == "in_process" and "API container" in ran["where"]
    assert "## Context (user message, attempt 1)" in (run_dir / "1_idea_analyst/input.md").read_text()
    assert json.loads((folder / "project.json").read_text())["name"] == "سعر المنتج"

    storage = client.get(f"{API}/projects/{project['id']}/storage").json()
    assert storage["project_files"]["enabled"]
    assert storage["project_files"]["host_path"] == f"/host/project-files/{folder.name}"
    assert "README.md" in [f["path"] for f in storage["project_files"]["tree"]]
    assert storage["runs"][0]["execution"]["kind"] == "in_process" and storage["runs"][0]["subject"] == "idea"
    images = next(i for i in storage["inputs"] if i["what"].startswith("Images"))
    assert images["container_path"].endswith(f".project-assets/{project['id']}") and images["volume"]
    readme = client.get(f"{API}/projects/{project['id']}/storage/file", params={"path": "README.md"})
    assert readme.status_code == 200 and folder.name in readme.text
    for bad in ("../x", "/etc/passwd", "idea-analysis"):
        assert client.get(f"{API}/projects/{project['id']}/storage/file", params={"path": bad}).status_code == 404

    # a decision rewrites the folder; renaming the project renames it
    client.post(f"{API}/approvals/{data['latest_run']['approval_id']}/decision", json={"decision": "approve"})
    assert json.loads((run_dir / "run.json").read_text())["decision"]["status"] == "approved"
    renamed = client.patch(f"{API}/projects/{project['id']}", json={"name_en": "Product Price"}).json()
    assert renamed["machine_name"] == "product-price"
    synced = client.post(f"{API}/projects/{project['id']}/storage/sync").json()
    assert synced["container_path"].endswith("/product-price") and not folder.exists()


def test_project_files_off(client):
    project = client.post(f"{API}/projects", json={"name": "No files", "skip_inception": True}).json()
    storage = client.get(f"{API}/projects/{project['id']}/storage").json()
    assert not storage["project_files"]["enabled"] and "PROJECT_FILES_DIR" in storage["project_files"]["note"]
    assert client.post(f"{API}/projects/{project['id']}/storage/sync").status_code == 409


def test_questions_offer_suggested_answers(client, simulated):
    project, data = thin_project(client)
    run = data["latest_run"]
    single = next(q for q in run["questions"] if not q["multiple"] and q["options"])
    multi = next(q for q in run["questions"] if q["multiple"])  # "Who decides ...?" allows several
    url = f"{API}/approvals/{run['approval_id']}/answers"
    client.post(url, json={"save_only": True, "answers": [
        {"question": single["question"], "selected": [single["options"][0], single["options"][1]]},  # one kept
        {"question": multi["question"], "selected": [multi["options"][0], multi["options"][1], "Not offered"],
         "answer": "and the board"}]})
    saved = {q["question"]: q for q in wait_inception(client, project["id"])["latest_run"]["questions"]}
    assert saved[single["question"]]["selected"] == [single["options"][0]]
    assert saved[single["question"]]["answer"] == single["options"][0]
    assert saved[multi["question"]]["selected"] == multi["options"][:2]
    assert saved[multi["question"]]["answer"] == f"{multi['options'][0]}; {multi['options'][1]} — and the board"


def test_saved_answers_survive_the_decision_and_reach_the_next_round(client, simulated):
    project, data = thin_project(client)
    run = data["latest_run"]
    question = run["questions"][0]["question"]
    client.post(f"{API}/approvals/{run['approval_id']}/answers",
                json={"save_only": True, "answers": [{"question": question, "answer": "Weekly shoppers"}]})
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    decided = wait_inception(client, project["id"])["latest_run"]
    assert decided["answers"][0]["question"] == question and decided["answers"][0]["answer"] == "Weekly shoppers"
    assert next(q for q in decided["questions"] if q["question"] == question)["answer"] == "Weekly shoppers"
    client.post(f"{API}/projects/{project['id']}/inception/analyze")  # improvement round
    new = wait_inception(client, project["id"])["latest_run"]
    assert new["answers"][0]["answer"] == "Weekly shoppers"
    assert f"## Q: {question}\nWeekly shoppers" in attempts_of(client, new, "idea_analyst")["attempts"][0]["user_message"]


def test_feature_added_to_the_idea_becomes_a_requirement_card(client, simulated):
    project, data = thin_project(client)
    added = client.post(f"{API}/projects/{project['id']}/features", json={
        "title": "Price history chart", "description": "Show how the price changed over time", "priority": "high",
        "target": "idea", "from_step": "product_strategist"}).json()
    assert added["workflow_run_id"] and added["additions"][0]["requirement"] is None
    assert client.post(f"{API}/projects/{project['id']}/features", json={
        "title": "price history chart", "description": "duplicate title"}).status_code == 409
    new = wait_inception(client, project["id"])
    assert new["latest_run"]["id"] == added["workflow_run_id"] and new["additions"][0]["title"] == "Price history chart"
    titles = [f["title"] for f in new["outputs"]["product_strategist"]["initial_features"]]
    assert "Price history chart" in titles
    assert "Price history chart" in attempts_of(client, new["latest_run"], "product_strategist")["attempts"][0]["user_message"]
    decision = client.post(f"{API}/approvals/{new['latest_run']['approval_id']}/decision", json={"decision": "approve"}).json()
    requirements = {r["title"]: r for r in client.get(f"{API}/projects/{project['id']}/requirements").json()}
    assert requirements["Price history chart"]["key"] in decision["created_requirements"]
    after = wait_inception(client, project["id"])
    assert after["additions"][0]["requirement"] == requirements["Price history chart"]["key"]
    assert client.delete(f"{API}/projects/{project['id']}/features/{after['additions'][0]['id']}").status_code == 409


def test_feature_added_as_a_requirement_is_analysed_by_the_requirement_agents(client, simulated):
    project = client.post(f"{API}/projects", json={"name": "Clinic", "skip_inception": True}).json()
    added = client.post(f"{API}/projects/{project['id']}/features", json={
        "title": "Cancel a booking", "description": "Patients cancel a visit up to a day before", "target": "requirement",
        "analyse": True}).json()
    assert added["requirements"] == ["R-1"] and added["started"][0]["key"] == "R-1"
    run = wait_for_run(client, added["started"][0]["workflow_run_id"])
    assert run["status"] == "awaiting_approval"
    requirement = client.get(f"{API}/projects/{project['id']}/requirements").json()[0]
    assert requirement["source"] == "owner_addition" and requirement["title"] == "Cancel a booking"


def test_experience_designer_maps_the_journey_and_feeds_requirement_analysis(client, simulated):
    project, data = thin_project(client)
    run = data["latest_run"]
    journey = data["outputs"]["experience_designer"]
    refs = {s["ref"] for s in journey["screens"]}
    assert journey["entry_points"] and all(e["lands_on"] in refs for e in journey["entry_points"])
    assert journey["flows"] and any(s["first_run"] for s in journey["screens"])
    report = client.get(f"{API}/reports/{run['report_id']}").text
    assert "User journey: entry points, screens and flows" in report
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    req = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
    context = attempts_of(client, req, "ux_designer")["attempts"][0]["user_message"]
    assert "# Project journey from the idea analysis" in context and "SC1" in context


def test_scope_fields_reach_the_agents_and_editing_the_brief_reanalyses(client, simulated):
    scope = {"main_requirements": ["Compare today's price with earlier purchases"],
             "pages": ["Price history page: lowest, highest, last purchase"],
             "screens": ["Scan screen: camera view, barcode frame, manual entry"],
             "features": ["Offline list of scanned products"]}
    project = client.post(f"{API}/projects", json={"name": "Price Scan", "description": "Compare a product's price",
                                                   "brief": scope}).json()
    assert all(project["brief"][k] == v for k, v in scope.items())
    client.post(f"{API}/projects/{project['id']}/inception/analyze")
    data = wait_inception(client, project["id"])
    context = attempts_of(client, data["latest_run"], "idea_analyst")["attempts"][0]["user_message"]
    for label, key in (("Main requirements", "main_requirements"), ("Pages", "pages"), ("Screens", "screens"),
                       ("Features", "features")):
        assert f"{label}:\n- {scope[key][0]}" in context  # each field is its own section, like the other fields
    titles = [f["title"] for f in data["outputs"]["product_strategist"]["initial_features"]]
    assert {"Compare today's price with earlier purchases", "Offline list of scanned products", "Price history page",
            "Scan screen"} <= set(titles)  # every item became a proposed requirement
    assert {"Scan screen", "Price history page"} <= {s["name"] for s in data["outputs"]["experience_designer"]["screens"]}

    # edit the brief (add to a field), then re-analyse: the new text reaches the agents
    brief = {**project["brief"], "screens": [*scope["screens"], "Shopping list screen"], "problem": "Prices change every week"}
    edited = client.patch(f"{API}/projects/{project['id']}", json={"brief": brief}).json()
    assert edited["brief"]["screens"][-1] == "Shopping list screen" and edited["brief"]["problem"]
    response = client.post(f"{API}/projects/{project['id']}/inception/analyze")
    assert response.status_code == 202  # replaces the analysis waiting for a decision
    new = wait_inception(client, project["id"])
    context = attempts_of(client, new["latest_run"], "idea_analyst")["attempts"][0]["user_message"]
    assert "- Shopping list screen" in context and "Problem: Prices change every week" in context
    assert "Shopping list screen" in [f["title"] for f in new["outputs"]["product_strategist"]["initial_features"]]

    # requirement analysis sees the fields too
    client.post(f"{API}/approvals/{new['latest_run']['approval_id']}/decision", json={"decision": "approve"})
    run = wait_for_run(client, client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze").json()["id"])
    po = attempts_of(client, run, "product_owner")["attempts"][0]["user_message"]
    assert "Screens (from the owner's brief):\n- Scan screen" in po and "Pages (from the owner's brief):" in po


def test_console_lines_follow_a_run(client, simulated):
    project, data = thin_project(client)
    run_id = data["latest_run"]["id"]
    console = client.get(f"{API}/workflow-runs/{run_id}/console").json()
    assert console["running"] is False and console["status"] == "awaiting_approval"
    texts = [(l["agent_key"], l["stream"], l["text"]) for l in console["lines"]]
    assert texts[0][0] == "idea_analyst" and texts[0][2].startswith("▶ Idea Analyst · attempt 1 · simulation")
    assert any(a == "product_strategist" and s == "ok" and "answered in" in t for a, s, t in texts)
    assert any("API container" in t for _, _, t in texts)  # where the simulated call ran
    last = console["lines"][2]["id"]
    later = client.get(f"{API}/workflow-runs/{run_id}/console", params={"after": last}).json()["lines"]
    assert later and all(l["id"] > last for l in later) and len(later) == len(console["lines"]) - 3
