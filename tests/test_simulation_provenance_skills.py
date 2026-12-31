import copy
import io
import os
import time
import zipfile

import pytest

from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests import analysis_fixtures as fx
from tests.test_analysis import analyze, wait_for_run
from tests.test_history_models_deliverables import wait_for_job

API = "/api/v1"
REQUIREMENT = {"title": "Upload training certificates",
               "description": "Employees upload external training certificates as PDF files; a supervisor reviews "
                              "each certificate and approves or rejects it with a reason."}


@pytest.fixture()
def project(client):
    p = client.post(f"{API}/projects", json={"name": "Training Portal"}).json()
    client.post(f"{API}/projects/{p['id']}/requirements", json={"title": "Course catalog",
                                                                "description": "Employees browse courses and enroll"})
    client.post(f"{API}/projects/{p['id']}/requirements", json=REQUIREMENT)
    return p


@pytest.fixture()
def simulation(monkeypatch):
    """Simulation mode as configured in .env (no provider override)."""
    from app.llm import catalog

    monkeypatch.setattr(catalog.settings, "llm_default_mode", "simulation")
    set_provider_override(None)
    yield


def skill_ids(client):
    return {s["name"]: s["id"] for s in client.get(f"{API}/skills").json()}


# --- simulation --------------------------------------------------------------------------------

def test_simulated_workflow_end_to_end(client, project, simulation):
    models = {"default": {"provider": "simulation", "model": "claude-sonnet-5-5"},
              "agents": {"ux_designer": {"provider": "simulation", "model": "claude-fable-5-2", "effort": "max"}}}
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze", json={"models": models})
    run = wait_for_run(client, response.json()["id"])
    assert run["status"] == "awaiting_approval", run
    assert all(s["simulated"] and s["provider"] == "simulation" and not s["warnings"] for s in run["steps"])
    assert [s["model"] for s in run["steps"]] == ["claude-sonnet-5-5"] * 2 + ["claude-fable-5-2"] + ["claude-sonnet-5-5"] * 3
    assert run["steps"][2]["effort"] == "max" and run["steps"][0]["effort"] == "high"  # default effort shown

    detail = client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()
    story = detail["backlog"][0]["stories"][0]
    assert "Upload training certificates" in story["title"] and story["as_a"] == "employee"
    assert {c["kind"] for c in story["acceptance_criteria"]} == {"functional", "business", "edge", "ux"}
    concepts = [c["name"] for c in client.get(f"{API}/projects/{project['id']}/concepts").json()]
    assert "Certificate" in concepts and "Employee" in concepts  # singular names

    report = client.get(f"{API}/reports/{run['report_id']}").text
    assert "**Simulated analysis.**" in report
    assert "> Agent: **UX Designer** · model `claude-fable-5-2` · effort max · **simulated**" in report

    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    job = client.post(f"{API}/projects/{project['id']}/requirements/R-2/deliverables").json()
    job = wait_for_job(client, job["job_run_id"])
    assert job["status"] == "completed", [(d["type"], d["error"]) for d in job["deliverables"]]
    assert len(job["deliverables"]) == 7


def test_simulation_is_selectable_and_validated(client, project):
    bad = {"models": {"default": {"provider": "simulation", "model": "made-up"}}}
    assert client.post(f"{API}/projects/{project['id']}/requirements/R-2/analyze", json=bad).status_code == 422


# --- provenance ----------------------------------------------------------------------------------

def test_every_item_says_which_agent_and_model_produced_it(client, project):
    set_provider_override(SimulationProvider(model="claude-opus-5-5"))
    try:
        run = analyze(client, project["id"])
    finally:
        set_provider_override(None)
    backlog = client.get(f"{API}/projects/{project['id']}/requirements/R-2/analysis").json()["backlog"]
    feature = backlog[0]
    story = feature["stories"][0]
    by = lambda item: item["produced_by"]["agent_key"]  # noqa: E731
    assert by(feature) == "product_owner" and by(story) == "product_owner"
    assert {(c["kind"], by(c)) for c in story["acceptance_criteria"]} == {
        ("functional", "product_owner"), ("functional", "business_analyst"), ("business", "business_analyst"),
        ("edge", "business_analyst"), ("ux", "ux_designer")}
    assert by(story["ux_spec"]) == "ux_designer"
    assert {by(t) for t in story["test_scenarios"]} == {"qa_tester"}
    assert {by(t) for t in story["tasks"]} == {"scrum_master"}
    info = story["tasks"][0]["produced_by"]
    assert info["model"] == "claude-opus-5-5" and info["simulated"] is True
    assert info["skills"] == ["dev-plan-task v4", "ref-define-done v1"]
    # the badge leads to the exact run
    agent_run = client.get(f"{API}/agent-runs/{info['agent_run_id']}").json()
    assert agent_run["agent_key"] == "scrum_master"

    brief = client.get(f"{API}/projects/{project['id']}/tasks/{story['tasks'][0]['key']}/brief").text
    assert "## Analysed by" in brief
    assert "| UX specification | UX Designer | `claude-opus-5-5` (simulated) | dev-diagram-screens v2 |" in brief
    assert run["steps"][5]["skills"] == ["dev-plan-task v4", "ref-define-done v1"]


# --- skills catalog and agents ---------------------------------------------------------------------

def test_catalog_is_imported_with_default_bindings(client):
    catalog = {s["name"]: s for s in client.get(f"{API}/skills").json()}
    assert set(catalog) == {"dev-plan-task", "dev-diagram-screens", "ref-define-done"}
    assert catalog["dev-plan-task"]["version"] == 4 and catalog["dev-plan-task"]["domain"] == "workflow"
    detail = client.get(f"{API}/skills/{catalog['dev-plan-task']['id']}").json()
    assert detail["files"] == ["scripts/helper.sh"] and detail["skill_md"].startswith("---\nname: dev-plan-task")
    bindings = {k: [s["name"] for s in v] for k, v in client.get(f"{API}/agent-skills").json().items()}
    assert bindings["scrum_master"] == ["dev-plan-task", "ref-define-done"]
    assert bindings["ux_designer"] == ["dev-diagram-screens"] and bindings["product_owner"] == []
    again = client.post(f"{API}/skills/import").json()
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 3)


def test_agents_receive_their_skills_in_the_system_prompt(client, project):
    provider = FakeProvider(fx.all_responses())
    set_provider_override(provider)
    try:
        analyze(client, project["id"])
    finally:
        set_provider_override(None)
    system = {c["output_type"].__name__: c["system"] for c in provider.calls}
    assert "## Skill: dev-plan-task (v4)" in system["ScrumMasterOutput"]
    assert "Break work into small steps" in system["ScrumMasterOutput"]
    assert "## Skill: dev-diagram-screens (v2)" in system["UxDesignerOutput"]
    assert "# Skills to apply" not in system["ProductOwnerOutput"]  # no skills bound to the Product Owner


def test_projects_start_with_a_copy_of_the_catalog_bindings(client, project):
    ids = skill_ids(client)
    client.put(f"{API}/agent-skills/scrum_master", json={"skill_ids": [ids["ref-define-done"]]})
    later = client.post(f"{API}/projects", json={"name": "Later project"}).json()
    existing = client.get(f"{API}/projects/{project['id']}/skills").json()["agents"]["scrum_master"]
    new = client.get(f"{API}/projects/{later['id']}/skills").json()["agents"]["scrum_master"]
    assert [s["name"] for s in existing] == ["dev-plan-task", "ref-define-done"]  # unchanged
    assert [s["name"] for s in new] == ["ref-define-done"]


def test_customize_edit_and_custom_skills(client, project):
    ids = skill_ids(client)
    url = f"{API}/projects/{project['id']}/skills"
    edited = client.patch(f"{url}/{ids['dev-plan-task']}", json={"body": "# Planner\n\nAlways list rollback steps for each change.",
                                                                  "change_note": "Our team needs rollback steps"}).json()
    assert edited["scope"] == "project" and edited["source"] == "forked" and edited["version"] == 5
    assert edited["parent_skill_id"] == ids["dev-plan-task"]
    assert client.get(f"{API}/skills/{ids['dev-plan-task']}").json()["version"] == 4  # catalog untouched
    agents = client.get(url).json()["agents"]
    assert [s["id"] for s in agents["scrum_master"] if s["name"] == "dev-plan-task"] == [edited["id"]]

    custom = client.post(url, json={"name": "acme-security-rules", "description": "Security rules every Acme feature follows.",
                                    "body": "Every endpoint requires authentication and audit logging."})
    assert custom.status_code == 201
    assert client.post(url, json={"name": "acme-security-rules", "description": "duplicate name here",
                                  "body": "x" * 30}).status_code == 409
    bound = client.put(f"{API}/projects/{project['id']}/agent-skills/solution_architect",
                       json={"skill_ids": [custom.json()["id"]]}).json()
    assert [s["name"] for s in bound] == ["acme-security-rules"]
    other = client.post(f"{API}/projects", json={"name": "Other"}).json()
    assert client.put(f"{API}/projects/{other['id']}/agent-skills/solution_architect",
                      json={"skill_ids": [custom.json()["id"]]}).status_code == 422  # belongs to another project


def test_feedback_improves_skills_after_approval(client, project, monkeypatch):
    from app.services import skills as svc

    monkeypatch.setattr(svc.settings, "skill_auto_improve_threshold", 2)
    set_provider_override(SimulationProvider())
    try:
        run = analyze(client, project["id"])
        decision = client.post(f"{API}/approvals/{run['approval_id']}/decision",
                               json={"decision": "request_changes", "comment": "Screens must show the file size limit."}).json()
        run = wait_for_run(client, decision["new_workflow_run_id"])
        decision = client.post(f"{API}/approvals/{run['approval_id']}/decision",
                               json={"decision": "request_changes", "comment": "Also show who reviewed each certificate."}).json()
        wait_for_run(client, decision["new_workflow_run_id"])
        # every skill the agents applied now has 2 owner comments -> one automatic proposal each
        deadline = time.monotonic() + 10
        while len(proposals := client.get(f"{API}/projects/{project['id']}/skills").json()["proposals"]) < 3:
            assert time.monotonic() < deadline, proposals
            time.sleep(0.1)
    finally:
        set_provider_override(None)
    proposal = next(p for p in proposals if p["skill"] == "dev-diagram-screens")
    assert proposal["version"] == 3 and proposal["created_by"] == "system:auto"
    body = client.get(f"{API}/skill-versions/{proposal['id']}").json()["body"]
    assert "## Lessons learned (v3)" in body and "file size limit" in body and "who reviewed" in body
    feedback = client.get(f"{API}/projects/{project['id']}/skills/{proposal['skill_id']}/feedback").json()
    assert {f["kind"] for f in feedback} == {"owner_feedback"} and all(f["used_in_version_id"] for f in feedback)

    improved = client.post(f"{API}/skill-versions/{proposal['id']}/decision", json={"decision": "approve"}).json()
    assert improved["scope"] == "project" and improved["version"] == 3
    ux = client.get(f"{API}/projects/{project['id']}/skills").json()["agents"]["ux_designer"]
    assert [(s["name"], s["version"], s["scope"]) for s in ux] == [("dev-diagram-screens", 3, "project")]
    assert client.post(f"{API}/skill-versions/{proposal['id']}/decision", json={"decision": "approve"}).status_code == 409

    promoted = client.post(f"{API}/projects/{project['id']}/skills/{improved['id']}/promote").json()
    assert promoted["scope"] == "global" and promoted["version"] == 4
    assert "file size limit" in client.get(f"{API}/skills/{promoted['id']}").json()["body"]


def test_manual_improve_and_reject(client, project):
    ids = skill_ids(client)
    url = f"{API}/projects/{project['id']}/skills/{ids['dev-plan-task']}/improve"
    assert client.post(url).status_code == 409  # no feedback yet
    broken = copy.deepcopy(fx.SCRUM_MASTER)
    broken["tasks"][0]["depends_on"] = ["T3"]  # cycle -> repaired -> validation feedback
    provider = FakeProvider(fx.all_responses(ScrumMasterOutput=[broken, copy.deepcopy(fx.SCRUM_MASTER)]))
    set_provider_override(provider)
    try:
        analyze(client, project["id"])
        feedback = client.get(f"{API}/projects/{project['id']}/skills/{ids['dev-plan-task']}/feedback").json()
        assert feedback[0]["kind"] == "validation_repair" and "Dependency cycle" in feedback[0]["text"]
        set_provider_override(SimulationProvider())
        assert client.post(url).status_code == 202
        deadline = time.monotonic() + 10
        while not (proposals := client.get(f"{API}/projects/{project['id']}/skills").json()["proposals"]):
            assert time.monotonic() < deadline
            time.sleep(0.1)
    finally:
        set_provider_override(None)
    rejected = client.post(f"{API}/skill-versions/{proposals[0]['id']}/decision", json={"decision": "reject"}).json()
    assert rejected["scope"] == "global" and rejected["version"] == 4


def test_export_project_skills(client, project):
    ids = skill_ids(client)
    client.post(f"{API}/projects/{project['id']}/skills/{ids['dev-diagram-screens']}/fork")
    response = client.get(f"{API}/projects/{project['id']}/skills/export")
    assert response.headers["content-disposition"] == 'attachment; filename="training-portal-skills.zip"'
    zf = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(zf.namelist())
    assert {".claude/skills/dev-plan-task/SKILL.md", ".claude/skills/dev-plan-task/scripts/helper.sh",
            ".claude/skills/dev-diagram-screens/SKILL.md", ".claude/skills-manifest.json"} <= names
    skill_md = zf.read(".claude/skills/dev-plan-task/SKILL.md").decode()
    assert skill_md.startswith("---\nname: dev-plan-task\nuser-invocable: false\n") and "version: 4" in skill_md
    import json
    manifest = json.loads(zf.read(".claude/skills-manifest.json"))
    assert manifest["agents"]["scrum_master"] == ["dev-plan-task", "ref-define-done"]
    assert {"name": "dev-diagram-screens", "version": 2, "origin": "project", "source": "forked"} in manifest["skills"]


def test_import_reports_unreadable_files_and_accepts_archives(client, tmp_path):
    folder = tmp_path / "skills" / "team-rule"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: team-rule\ndescription: A team rule for testing imports.\nversion: 2\n---\n\nBody")
    hidden = tmp_path / "skills" / "private-rule"
    hidden.mkdir()
    (hidden / "SKILL.md").write_text("secret")
    os.chmod(hidden / "SKILL.md", 0)
    result = client.post(f"{API}/skills/import", json={"path": str(tmp_path / "skills")}).json()
    assert result["created"] == 1 and result["unreadable"] == ["private-rule"]

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(".claude/skills/zip-rule/SKILL.md", "---\nname: zip-rule\ndescription: Imported from a ZIP upload.\n---\n\nBody")
    response = client.post(f"{API}/skills/import/archive", files={"file": ("skills.zip", buffer.getvalue(), "application/zip")})
    assert response.json()["created"] == 1 and "zip-rule" in skill_ids(client)


# --- web UI ------------------------------------------------------------------------------------------

def test_web_ui_is_served(anon_client):
    assert anon_client.get("/", follow_redirects=False).headers["location"] == "/ui/"
    page = anon_client.get("/ui/")
    assert page.status_code == 200 and "AI Software Team" in page.text
    assert anon_client.get("/ui/app.js").status_code == 200


def test_ui_files_are_revalidated(anon_client):
    assert anon_client.get("/ui/i18n.js").headers["cache-control"] == "no-cache"
