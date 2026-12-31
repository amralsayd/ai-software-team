from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_analysis import analyze

API = "/api/v1"


def test_guide_is_built_from_the_running_system(client):
    guide = client.get(f"{API}/guide").json()
    assert [s["title"] for s in guide["getting_started"]][:4] == [
        "Create a project with its brief", "Analyse the idea", "Confirm the technology", "Add a requirement (task)"]
    # the visual part: who acts at each phase of the life cycle, a card's journey, what is new
    assert [p["key"] for p in guide["lifecycle"]] == ["idea", "technology", "analysis", "plan", "build", "decide", "version"]
    assert {p["actor"] for p in guide["lifecycle"]} == {"you", "agents", "platform"}
    assert [s["key"] for s in guide["task_flow"]][0] == "ready" and guide["whats_new"] and guide["layouts"]["expanded"]
    assert guide["stages"][0]["key"] == "inception" and guide["agents"][0]["key"] == "idea_analyst"
    stages = {s["key"]: s["status"] for s in guide["stages"]}
    assert stages["analysis"] == "available" and stages["review_test"] == "available" and stages["release"] == "available"
    agents = {a["key"]: a for a in guide["agents"]}
    assert [a["key"] for a in guide["agents"]][4:10] == ["product_owner", "business_analyst", "ux_designer",
                                                       "solution_architect", "qa_tester", "scrum_master"]
    assert agents["ux_designer"]["stage"] == "analysis" and "experience" in agents["ux_designer"]["impact"]
    assert "story_specs" in agents["ux_designer"]["output_fields"]
    assert agents["scrum_master"]["default_skills"] == ["dev-plan-task v4", "ref-define-done v1"]
    assert agents["api_designer"]["stage"] == "deliverables"
    assert {d["type"] for d in guide["deliverables"]} >= {"openapi", "postman_collection", "figma"}


def test_impact_counts_what_each_agent_added(client):
    project = client.post(f"{API}/projects", json={"name": "Impact"}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Online exams", "description": "Learners take exams"})
    client.post(f"{API}/projects/{project['id']}/requirements",
                json={"title": "Upload certificates", "description": "Employees upload certificates for review"})
    assert client.get(f"{API}/projects/{project['id']}/requirements/R-2/impact").status_code == 409
    set_provider_override(SimulationProvider(model="claude-haiku-5-5"))
    try:
        analyze(client, project["id"])
    finally:
        set_provider_override(None)
    impact = client.get(f"{API}/projects/{project['id']}/requirements/R-2/impact").json()
    agents = {a["agent_key"]: a for a in impact["agents"]}
    counts = lambda key: {c["label"]: c["count"] for c in agents[key]["contributions"]}  # noqa: E731
    assert counts("product_owner")["user stories"] == 2 and counts("product_owner")["features"] == 1
    assert counts("ux_designer")["UX specifications"] == 2 and counts("ux_designer")["UX criteria"] == 4
    assert counts("scrum_master")["tasks"] == 6 and counts("scrum_master")["testing tasks"] == 2
    assert agents["qa_tester"]["model"] == "claude-haiku-5-5" and agents["qa_tester"]["simulated"]
    assert agents["scrum_master"]["skills"] == ["dev-plan-task v4", "ref-define-done v1"]
    assert all(a["done"] and a["agent_run_id"] for a in impact["agents"])
