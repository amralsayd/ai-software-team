import time

import pytest

from app.agents.dev_specs import DevOutput
from app.agents.quality_specs import ReviewOutput, TesterOutput, check_ux_review
from app.core.config import settings
from app.execution import executor, policy
from app.llm import simulation
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from app.ux import checker, screenshots
from tests import analysis_fixtures as fx
from tests.test_analysis import analyze
from tests.test_execution import active, task  # noqa: F401  (fixture)
from tests.test_quality import quality, run_until_settled
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
GOOD_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Save status</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head><body><main><h1>Save status indicator</h1>
<label for="answer">Answer</label><input id="answer"><button>Save</button>
<p role="status" aria-live="polite">Saved</p></main></body></html>"""


# --- automated checks ---------------------------------------------------------------------------------

def test_checker_finds_wcag_violations_with_lines():
    page = ('<html>\n<head></head>\n<body>\n<h1>Exam</h1>\n<h3>Part</h3>\n<img src="a.png">\n<input name="q">\n'
            '<button></button>\n<a href="/x"></a>\n<p style="color:#777777;background-color:#888888">low</p>\n'
            '<div id="a"></div><div id="a" tabindex="3"></div>\n</body>\n</html>')
    found = {(v["rule"], v["line"]): v for v in checker.check_html(page, "web/p.html")}
    assert {"html-lang", "document-title", "viewport", "heading-order", "image-alt", "label", "button-name", "link-name",
            "color-contrast", "duplicate-id", "tabindex-positive"} == {rule for rule, _ in found}
    assert found[("label", 7)]["severity"] == "high" and found[("label", 7)]["wcag"] == "1.3.1, 4.1.2"
    assert found[("heading-order", 5)]["message"] == "Heading jumps from h1 to h3"
    assert "contrast 1.26:1" in found[("color-contrast", 10)]["message"]


def test_checker_compares_with_the_ux_spec():
    spec = {"states": [{"state": "error", "behavior": "x"}], "microcopy": [{"element": "Save button", "text": "Save answers"}]}
    report = checker.check_files({"web/a.html": GOOD_PAGE.replace('role="status" aria-live="polite"', ""),
                                  "web/a.css": "body{}"}, spec)
    rules = [v["rule"] for v in report["violations"]]
    assert rules == ["status-messages", "ux-microcopy"] and report["blocking"] == 0
    assert report["checked"] == ["web/a.html"] and report["not_checked"] == ["web/a.css"]
    assert checker.check_html(GOOD_PAGE, "a.html", {"microcopy": [{"element": "b", "text": "Save"}]}) == []
    arabic = checker.check_html(GOOD_PAGE.replace('lang="en"', 'lang="ar"'), "a.html")
    assert [v["rule"] for v in arabic] == ["html-dir"]
    assert round(checker.contrast((255, 255, 255), (0, 0, 0)), 1) == 21.0


def test_ux_review_cannot_approve_blocking_violations():
    out = ReviewOutput(verdict="approve", summary="fine", findings=[])
    assert "found 2 high violation(s)" in check_ux_review({"blocking": 2})(out)[0]
    assert check_ux_review({"blocking": 0})(out) == []


def test_screenshots_need_docker_and_an_allowed_browser_image(monkeypatch):
    assert "Docker sandbox" in screenshots.available()
    monkeypatch.setattr(settings, "execution_backend", "docker")
    assert "UX_SCREENSHOT_IMAGE" in screenshots.available()
    monkeypatch.setenv("SANDBOX_EXTRA_IMAGES", "mcr.microsoft.com/playwright/python:v1")
    with pytest.raises(policy.PolicyError, match="is not allowed"):
        executor.run_in_container(".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-1", ["python", "-V"], 10,
                                  image="attacker/image")


# --- UX review in the pipeline --------------------------------------------------------------------------

@pytest.fixture()
def t1_done(client, active, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "auto_quality", True)
    project, sprint = active
    set_provider_override(SimulationProvider())
    try:
        assert run_until_settled(client, project, "T-1")["status"] == "done"
    finally:
        set_provider_override(None)
    return project, sprint


def test_frontend_task_gets_a_ux_review(client, t1_done):
    project, _ = t1_done
    set_provider_override(SimulationProvider())
    try:
        card = run_until_settled(client, project, "T-2")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    reviews = {r["agent_key"]: r for r in quality(client, project, "T-2")["reviews"]}
    assert set(reviews) == {"code_reviewer", "security_reviewer", "ux_reviewer"}
    ux = reviews["ux_reviewer"]
    assert ux["status"] == "approved" and ux["produced_by"]["agent"] == "UX Reviewer"
    assert ux["evidence"]["report"]["checked"] == ["web/t2.html"] and ux["evidence"]["screenshots"] == []
    assert "Docker sandbox" in ux["evidence"]["screenshot_note"]
    assert any(f["message"].startswith("Microcopy for") for f in ux["findings"])  # spec deviation, not blocking
    assert set(card["quality"]["review"]) == {"code_reviewer", "security_reviewer", "ux_reviewer"}


def test_accessibility_violation_sends_the_screen_back(client, t1_done):
    project, _ = t1_done
    unlabeled = {"summary": "Indicator", "commit_message": "T-2: indicator", "known_issues": [],
                 "test_command": ["python", "-c", "print('ok')"],
                 "files": [{"path": "web/t2.html", "action": "write", "content": GOOD_PAGE.replace('<label for="answer">Answer</label>', "")},
                           {"path": "tests/test_t2.py", "action": "write", "content": "def test_ok():\n    pass\n"}]}
    fixed = {**unlabeled, "files": [{"path": "web/t2.html", "action": "write", "content": GOOD_PAGE}, unlabeled["files"][1]]}
    provider = FakeProvider({DevOutput: [unlabeled, fixed], ReviewOutput: lambda s, u: simulation._reviewer(u),
                             TesterOutput: lambda s, u: simulation._tester(u)})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-2")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    first = [r for r in quality(client, project, "T-2")["reviews"] if r["agent_key"] == "ux_reviewer"][-1]
    assert first["status"] == "changes_requested"
    assert first["findings"][0]["message"] == '[WCAG 1.3.1, 4.1.2] <input name=""> has no label'
    dev_calls = [c for c in provider.calls if c["output_type"] is DevOutput]
    assert "has no label" in dev_calls[1]["user"]


# --- requirement changes and their UX impact ---------------------------------------------------------------

@pytest.fixture()
def two_analysed(client, backlog):  # noqa: F811
    """R-2 approved (S-1, S-2) and R-1 analysed from the same fixtures (S-3, S-4): they share concepts."""
    set_provider_override(FakeProvider(fx.all_responses()))
    try:
        run_ = analyze(client, backlog["id"], key="R-1")
    finally:
        set_provider_override(None)
    client.post(f"{API}/approvals/{run_['approval_id']}/decision", json={"decision": "approve"})
    return backlog


def edit(client, project, key="R-2", **fields):
    response = client.patch(f"{API}/projects/{project['id']}/requirements/{key}", json=fields)
    assert response.status_code == 200, response.text
    return response.json()


def wait_change(client, change_id, until, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"{API}/requirement-changes/{change_id}").json()
        if data["status"] in until:
            return data
        time.sleep(0.05)
    raise AssertionError(data)


def test_edit_shows_ux_impact_through_the_knowledge_graph(client, two_analysed):
    project = two_analysed
    result = edit(client, project, description="Learners resume after disconnection, also on a second device")
    change = result["change"]
    assert change["status"] == "open" and change["before"]["description"] == "Learners resume after disconnection"
    impact = change["impact"]
    assert [s["key"] for s in impact["direct"]] == ["S-1", "S-2"] and {s["ux_status"] for s in impact["direct"]} == {"needs_review"}
    related = {s["key"]: s for s in impact["related"]}
    assert {"S-3", "S-4"} <= set(related) and related["S-3"]["requirement"] == "R-1"
    assert "shares the concept" in related["S-3"]["why"] and "Exam attempt" in impact["concepts"]
    tasks = {t["key"]: t for t in impact["tasks"]}
    assert tasks["T-2"]["action"] == "re-check after the UX update" and "T-1" not in tasks  # backend tasks unaffected
    assert edit(client, project, priority="critical")["change"] is None  # priority alone does not touch the UX
    assert edit(client, project, key="R-1", title="Online exams v2")["change"]["status"] == "open"


def test_ux_reanalysis_is_approved_before_specs_change(client, backlog):  # noqa: F811
    project = backlog
    change = edit(client, project, description="Learners resume after disconnection, also on a second device")["change"]
    set_provider_override(SimulationProvider())
    try:
        assert client.post(f"{API}/requirement-changes/{change['id']}/reanalyze-ux").status_code == 202
        change = wait_change(client, change["id"], {"proposed", "failed"})
    finally:
        set_provider_override(None)
    assert change["status"] == "proposed" and change["produced_by"]["agent"] == "UX Designer"
    revised = {s["story_ref"]: s for s in change["proposal"]["story_specs"]}
    assert set(revised) == {"S-1", "S-2"} and any("second device" in step for step in revised["S-2"]["user_flow"])
    backlog_before = client.get(f"{API}/projects/{project['id']}/backlog").json()
    story = backlog_before[0]["stories"][1]
    assert not any("second device" in s for s in story["ux_spec"]["user_flow"])  # nothing changed before approval

    client.post(f"{API}/approvals/{change['approval_id']}/decision", json={"decision": "approve"})
    change = client.get(f"{API}/requirement-changes/{change['id']}").json()
    assert change["status"] == "applied"
    story = client.get(f"{API}/projects/{project['id']}/backlog").json()[0]["stories"][1]
    assert any("second device" in s for s in story["ux_spec"]["user_flow"])
    ux_criteria = [c["text"] for c in story["acceptance_criteria"] if c["kind"] == "ux"]
    assert any(c.startswith("The screen reflects the changed requirement") for c in ux_criteria)
    from app.db.session import SessionLocal
    from app.models.backlog import UxSpec
    with SessionLocal() as db:
        specs = db.query(UxSpec).all()
        assert {s.status for s in specs} == {"current"} and all(len(s.history) == 1 for s in specs)


def test_request_changes_reject_and_dismiss(client, backlog):  # noqa: F811
    project = backlog
    change = edit(client, project, description="Learners resume on any device")["change"]
    set_provider_override(SimulationProvider())
    try:
        client.post(f"{API}/requirement-changes/{change['id']}/reanalyze-ux")
        change = wait_change(client, change["id"], {"proposed"})
        client.post(f"{API}/approvals/{change['approval_id']}/decision",
                    json={"decision": "request_changes", "comment": "Keep the resume dialog short"})
        change = wait_change(client, change["id"], {"proposed"})
    finally:
        set_provider_override(None)
    client.post(f"{API}/approvals/{change['approval_id']}/decision", json={"decision": "reject"})
    assert client.get(f"{API}/requirement-changes/{change['id']}").json()["status"] == "dismissed"
    second = edit(client, project, description="Learners resume on any device they own")["change"]
    assert client.post(f"{API}/requirement-changes/{second['id']}/dismiss").json()["status"] == "dismissed"
    from app.db.session import SessionLocal
    from app.models.backlog import UxSpec
    with SessionLocal() as db:
        assert {s.status for s in db.query(UxSpec).all()} == {"current"}
        assert all(s.history == [] for s in db.query(UxSpec).all())  # rejected: specs unchanged


def test_unanalysed_requirement_edit_has_no_ux_impact(client, backlog):  # noqa: F811
    result = edit(client, backlog, key="R-1", description="Learners take timed exams")
    assert result["change"] is None and result["requirement"]["description"] == "Learners take timed exams"
