import time

import pytest

from app.agents.dev_specs import DevOutput, check_dev_output
from app.agents.quality_specs import ReviewOutput, TesterOutput, check_review, check_tester
from app.core.config import settings
from app.execution.repo import git
from app.llm import simulation
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.llm.simulation import SimulationProvider
from tests.test_execution import active, repo_path, task  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
FINAL = ("done", "human_review")


@pytest.fixture(autouse=True)
def auto_quality(monkeypatch):
    monkeypatch.setattr(settings, "auto_quality", True)


def run_until_settled(client, project, key, timeout=30):
    response = client.post(f"{API}/projects/{project['id']}/tasks/{key}/run-agent")
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        card = task(client, project, key)
        q = card["quality"]
        busy = (card["execution"] and card["execution"]["status"] in ("queued", "running")) or \
            "running" in q["review"].values() or (q["test"] and q["test"]["status"] in ("queued", "running"))
        if card["status"] in FINAL and not busy:
            return card
        time.sleep(0.1)
    raise AssertionError(card)


def quality(client, project, key):
    return client.get(f"{API}/projects/{project['id']}/tasks/{key}/quality").json()


def dev(files, summary="Implemented", key="T-4"):
    return {"summary": summary, "commit_message": f"{key}: change", "known_issues": [],
            "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_calc.py"],
            "files": [{"path": p, "action": "write", "content": c} for p, c in files.items()]}


CALC_TEST = ("import sys, unittest\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
             "import calc\n\nclass T(unittest.TestCase):\n    def test_zero(self):\n        self.assertEqual(calc.add(0, 0), 0)\n")
BUGGY = dev({"src/calc.py": "def add(a, b):\n    return a - b\n", "tests/test_calc.py": CALC_TEST}, "Adds progress")
FIXED = dev({"src/calc.py": "def add(a, b):\n    return a + b\n", "tests/test_calc.py": CALC_TEST}, "Fixed addition")
QA = {"summary": "QA", "test_command": ["python", "-m", "unittest", "discover", "-s", "qa", "-p", "test_qa_calc.py"],
      "cases": [{"name": "test_adds_answers", "scenario": "Resume after reconnect", "severity": "high",
                 "expected": "Progress counts every saved answer"}],
      "files": [{"path": "qa/test_qa_calc.py", "action": "write", "content":
                 "import sys, unittest\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                 "import calc\n\nclass QA(unittest.TestCase):\n    def test_adds_answers(self):\n        self.assertEqual(calc.add(2, 3), 5)\n"}]}


def simulated_review(system, user):
    return simulation._reviewer(user)


def test_simulated_pipeline_reviews_tests_and_merges(client, active):  # noqa: F811
    project, _ = active
    set_provider_override(SimulationProvider())
    try:
        card = run_until_settled(client, project, "T-1")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    q = quality(client, project, "T-1")
    assert {r["agent_key"]: r["status"] for r in q["reviews"]} == {"code_reviewer": "approved", "security_reviewer": "approved"}
    assert q["reviews"][0]["produced_by"]["simulated"]
    run = q["test_runs"][0]
    assert run["status"] == "passed" and run["files"] == ["qa/test_qa_t1.py"] and not run["retest"]
    assert run["produced_by"]["agent"] == "Tester" and "Ran " in run["output"]
    events = client.get(f"{API}/projects/{project['id']}/tasks/T-1/events").json()
    assert [(e["to"], e["actor"]) for e in events][-4:] == [
        ("code_review", "backend_developer"), ("ready_for_testing", "code_reviewer"), ("testing", "tester"), ("done", "tester")]
    assert events[-1]["evidence"]["tests_passed"] and events[-1]["evidence"]["test_run_id"] == str(run["id"])
    files = git(["ls-tree", "-r", "--name-only", "sprint/SP-1"], repo_path(project))
    assert "qa/test_qa_t1.py" in files and "src/t1.py" in files


def test_seeded_bug_is_found_fixed_and_retested(client, active):  # noqa: F811
    project, _ = active
    provider = FakeProvider({DevOutput: [BUGGY, FIXED], ReviewOutput: simulated_review, TesterOutput: QA})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    q = quality(client, project, "T-4")
    assert [t["status"] for t in q["test_runs"]] == ["passed", "failed"] and q["test_runs"][0]["retest"]
    bug = q["bugs"][0]
    assert bug["key"] == "B-1" and bug["status"] == "closed" and bug["severity"] == "high"
    assert bug["expected"] == "Progress counts every saved answer" and "AssertionError: -1 != 5" in bug["actual"]
    assert bug["steps"] == ["Answer 3 questions", "Close the browser", "Reopen the exam",
                            "Failing tests: test_adds_answers"]  # the scenario's steps
    assert q["failed_rounds"] == 1
    calls = [c for c in provider.calls if c["output_type"] is DevOutput]
    assert len(calls) == 2 and "B-1" in calls[1]["user"] and "-1 != 5" in calls[1]["user"]
    tester_calls = [c for c in provider.calls if c["output_type"] is TesterOutput]
    assert len(tester_calls) == 1  # the retest re-ran the same independent tests
    assert "Adds progress" not in tester_calls[0]["user"] and "test_zero" not in tester_calls[0]["user"]
    assert "def add(a, b)" in tester_calls[0]["user"]  # it sees the code under test
    events = [e["to"] for e in client.get(f"{API}/projects/{project['id']}/tasks/T-4/events").json()]
    assert events.count("bug_reported") == 1 and events[-1] == "done"
    assert client.get(f"{API}/projects/{project['id']}/bugs", params={"status": "closed"}).json()[0]["key"] == "B-1"


def test_failed_rounds_limit_sends_task_to_human_review(client, active):  # noqa: F811
    project, _ = active
    provider = FakeProvider({DevOutput: BUGGY, ReviewOutput: simulated_review, TesterOutput: QA})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "human_review" and "2 failed review/test rounds (limit 2)" in card["reason"]
    q = quality(client, project, "T-4")
    assert q["failed_rounds"] == 2 and len(q["bugs"]) == 1 and q["bugs"][0]["status"] == "open"  # no duplicates
    assert len([c for c in provider.calls if c["output_type"] is DevOutput]) == 2


def test_security_finding_sends_the_change_back(client, active):  # noqa: F811
    project, _ = active
    unsafe = dev({"src/calc.py": "def add(a, b):\n    return eval(f'{a} + {b}')\n", "tests/test_calc.py": CALC_TEST})
    provider = FakeProvider({DevOutput: [unsafe, FIXED], ReviewOutput: simulated_review,
                             TesterOutput: lambda system, user: simulation._tester(user)})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    q = quality(client, project, "T-4")
    first = [r for r in q["reviews"] if r["agent_key"] == "security_reviewer"][-1]
    assert first["status"] == "changes_requested"
    assert first["findings"][0] == {"severity": "critical", "file": "src/calc.py", "line": 2,
                                    "message": "Dynamic code execution (eval/exec) on data",
                                    "suggestion": "Parse the data explicitly; never evaluate it"}
    dev_calls = [c for c in provider.calls if c["output_type"] is DevOutput]
    assert "Changes requested by review: [critical] src/calc.py:2 Dynamic code execution" in dev_calls[1]["user"]


def test_code_reviewer_requires_tests(client, active):  # noqa: F811
    project, _ = active
    no_tests = dev({"src/calc.py": "def add(a, b):\n    return a + b\n"})
    no_tests["test_command"] = ["python", "-c", "import sys; sys.path.insert(0, 'src'); import calc"]
    set_provider_override(FakeProvider({DevOutput: no_tests, ReviewOutput: simulated_review, TesterOutput: QA}))
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "human_review"
    review = [r for r in quality(client, project, "T-4")["reviews"] if r["agent_key"] == "code_reviewer"][0]
    assert review["findings"][0]["message"] == "The change has no automated tests"


def test_manual_triggers_and_guards(client, active, monkeypatch):  # noqa: F811
    project, _ = active
    monkeypatch.setattr(settings, "auto_quality", False)
    assert client.post(f"{API}/projects/{project['id']}/tasks/T-1/review").status_code == 409  # not in code review
    set_provider_override(SimulationProvider())
    try:
        execution = client.post(f"{API}/projects/{project['id']}/tasks/T-1/run-agent").json()
        for _ in range(100):
            if client.get(f"{API}/executions/{execution['id']}").json()["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert task(client, project, "T-1")["status"] == "code_review"  # nothing chained
        assert client.post(f"{API}/projects/{project['id']}/tasks/T-1/test").status_code == 409
        assert client.post(f"{API}/projects/{project['id']}/tasks/T-1/review").status_code == 202
        for _ in range(100):
            if task(client, project, "T-1")["status"] == "ready_for_testing":
                break
            time.sleep(0.05)
        assert client.post(f"{API}/projects/{project['id']}/tasks/T-1/test").status_code == 202
        for _ in range(100):
            if task(client, project, "T-1")["status"] == "done":
                break
            time.sleep(0.05)
    finally:
        set_provider_override(None)
    assert task(client, project, "T-1")["status"] == "done"


def test_role_boundaries():
    out = DevOutput.model_validate(dev({"qa/test_qa_calc.py": "x"}))
    assert any("qa/ holds the Tester's independent tests" in p for p in check_dev_output(out, "T-4"))
    tester = TesterOutput.model_validate({**QA, "files": [{"path": "src/calc.py", "action": "write", "content": ""}]})
    assert "src/calc.py: the Tester only writes files under qa/" in check_tester(tester)
    review = ReviewOutput(verdict="approve", summary="s", findings=[
        {"severity": "high", "file": "a.py", "line": 1, "message": "m", "suggestion": "s"}])
    assert check_review(review) == ["The verdict must be request_changes when a finding is critical or high"]


def test_simulated_reviews_in_arabic():
    ctx = ("# Output language: Arabic (العربية).\n\n# Diff\n```diff\n+++ b/src/a.py\n@@ -0,0 +1,2 @@\n+token = \"abcd1234\"\n"
           "+x = 1\n```\n# Review focus: security\n")
    out = simulation._reviewer(ctx)
    assert out["verdict"] == "request_changes" and out["findings"][0]["message"] == "سر مكتوب داخل الكود"
    assert out["summary"].startswith("[مراجعة محاكاة]")


def test_a_binary_file_in_the_change_does_not_stop_the_review(client, active):  # noqa: F811
    """An image in the change (its bytes include NUL, which the database cannot store as text) is named in the review
    context but not pasted into it, and the review and tests go on (they once stopped with the review left running)."""
    project, _ = active
    png = "\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    change = dev({"src/calc.py": FIXED["files"][0]["content"], "tests/test_calc.py": CALC_TEST, "assets/logo.png": png})
    provider = FakeProvider({DevOutput: change, ReviewOutput: simulated_review, TesterOutput: QA})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card
    review_prompt = next(c["user"] for c in provider.calls if "Review focus" in c["user"])
    assert "## assets/logo.png\n(assets/logo.png is a binary file" in review_prompt and "\x00" not in review_prompt


def test_an_unexpected_error_fails_the_agent_call_instead_of_leaving_it_running(client, active):  # noqa: F811
    project, _ = active

    def broken_review(system, user):
        raise ValueError("something unexpected")
    set_provider_override(FakeProvider({DevOutput: FIXED, ReviewOutput: broken_review, TesterOutput: QA}))
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "human_review", card
    reviews = quality(client, project, "T-4")["reviews"]
    assert reviews and all(r["status"] == "failed" and "something unexpected" in r["error"] for r in reviews), reviews
    events = client.get(f"{API}/projects/{project['id']}/tasks/T-4/events").json()
    assert "something unexpected" in events[-1]["note"]


def test_a_new_sprint_starts_the_task_afresh(client, active):  # noqa: F811
    """Retries, the agents' labels, bugs and the developer's last run of an earlier sprint do not follow the task into
    the next sprint."""
    from tests.test_sprints import plan
    project, sprint = active
    provider = FakeProvider({DevOutput: BUGGY, ReviewOutput: simulated_review, TesterOutput: QA})
    set_provider_override(provider)
    try:
        card = run_until_settled(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert card["status"] == "human_review" and card["quality"]["failed_rounds"] == 2
    assert card["quality"]["review"] and card["quality"]["test"] and card["quality"]["bugs"] and card["execution"]
    assert client.delete(f"{API}/sprints/{sprint['id']}", params={"force": True}).status_code == 200
    again = plan(client, project, capacity=20)
    client.post(f"{API}/approvals/{again['plan']['approval_id']}/decision", json={"decision": "approve"})
    fresh = task(client, project, "T-4")
    assert fresh["status"] == "ready" and fresh["sprint_id"] == again["id"]
    assert fresh["quality"]["failed_rounds"] == 0 and fresh["quality"]["review"] == {}
    assert fresh["quality"]["test"] is None and fresh["quality"]["bugs"] == [] and fresh["execution"] is None
    full = quality(client, project, "T-4")
    assert full["reviews"] == [] and full["test_runs"] == [] and full["failed_rounds"] == 0
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.services.execution import _review_notes
    with SessionLocal() as db:  # the developer is not told about the earlier sprint's review and bug
        t = db.query(Task).filter(Task.key == "T-4", Task.project_id == project["id"]).one()
        assert _review_notes(db, t) == ""
