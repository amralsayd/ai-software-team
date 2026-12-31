"""A task done by you with Claude Code reports back: its report file moves the card, the platform checks the commit on
develop, reviews and tests it (or trusts it), and the sprint goes on."""
import json
import subprocess
import time
import uuid
from pathlib import Path

from app.execution.repo import dev_root, git
from app.agents.dev_specs import DevOutput
from app.agents.quality_specs import ReviewOutput, TesterOutput
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from tests.test_execution import active, simulated, task  # noqa: F401  (fixtures)
from tests.test_quality import CALC_TEST, FIXED, QA, simulated_review
from tests.test_project_code import run_cards
from tests.test_project_folder import files  # noqa: F401  (fixture)
from tests.test_sprint_run import fast  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"
ME = ["-c", "user.name=You", "-c", "user.email=you@example.com"]


def claude_code_does(repo: Path, key: str, path: str, content: str) -> str:
    """What Claude Code does in the project folder: a branch work/T-n from develop, a commit, a merge into develop."""
    git(["checkout", "-q", "-b", f"work/{key}"], repo)
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(content)
    git(["add", path], repo)
    git([*ME, "commit", "-q", "-m", f"{key}: done in Claude Code"], repo)
    git(["checkout", "-q", "develop"], repo)
    git([*ME, "merge", "-q", "--no-ff", "-m", f"Merge branch 'work/{key}' into develop", f"work/{key}"], repo)
    return git(["rev-parse", "develop"], repo)


def report(base: Path, key: str, **fields) -> None:
    folder = base / ".agent" / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{key}.json").write_text(json.dumps({"task": key, "status": "done", "summary": f"{key} built",
                                                    "test_command": "python -m unittest", "tests_passed": True,
                                                    "knowledge": [{"section": "architecture", "text": f"{key} lives in web/"}],
                                                    **fields}))


def settle(client, project, key, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        card = task(client, project, key)
        q = card["quality"]
        busy = "running" in q["review"].values() or (q["test"] and q["test"]["status"] in ("queued", "running"))
        if card["status"] in ("done", "human_review") and not busy:
            return card
        time.sleep(0.2)
    raise AssertionError(card)


def test_a_task_done_in_claude_code_reports_back_and_the_sprint_goes_on(client, active, simulated, fast, files):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    base = files / project["machine_name"]
    repo = base / "source"
    prompt = client.get(f"{API}/projects/{pid}/tasks/T-2/claude-prompt").json()["prompt"]
    assert "Report back to AI Software Team (T-2)" in prompt and ".agent/reports/T-2.json" in prompt

    taken = client.post(f"{API}/projects/{pid}/tasks/T-2/claude-code/take", json={"trust": False})
    assert taken.status_code == 200, taken.text
    card = taken.json()
    assert card["status"] == "in_progress" and card["assignee"] == "claude-code" and card["claude_code"]["status"] == "working"

    commit = claude_code_does(repo, "T-2", "src/calc.py", "def add(a, b):\n    return a + b\n")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_calc.py").write_text(CALC_TEST)
    git(["add", "tests/test_calc.py"], repo)
    git([*ME, "commit", "-q", "-m", "T-2: tests"], repo)
    commit = git(["rev-parse", "develop"], repo)
    report(base, "T-2", commit=commit, files=["src/calc.py", "tests/test_calc.py"])
    set_provider_override(FakeProvider({DevOutput: FIXED, ReviewOutput: simulated_review, TesterOutput: QA}))
    try:
        checked = client.post(f"{API}/projects/{pid}/claude-code/check").json()["processed"]
        assert checked == [{"task": "T-2", "result": "in code review"}]
        card = settle(client, project, "T-2")
    finally:
        set_provider_override(None)
    assert card["status"] == "done", card["reason"]
    assert card["execution"]["agent_key"] == "claude_code" and card["execution"]["commit"] == commit
    sprint_files = git(["ls-tree", "-r", "--name-only", "sprint/SP-1"], dev_root(uuid.UUID(pid)) / "repo").split()
    assert "src/calc.py" in sprint_files  # the sprint took develop in: tasks depending on T-2 build on it
    events = [e["to"] for e in client.get(f"{API}/projects/{pid}/tasks/T-2/events").json()]
    assert events[-4:] == ["code_review", "ready_for_testing", "testing", "done"]
    knowledge = {s["key"]: [i["text"] for i in s["items"]] for s in client.get(f"{API}/projects/{pid}/knowledge").json()["sections"]}
    assert "T-2 lives in web/" in knowledge["architecture"]  # its notes joined the project knowledge
    assert client.post(f"{API}/projects/{pid}/claude-code/check").json()["processed"] == []  # (read once)


def test_trust_found_work_and_blocked(client, active, simulated, fast, files):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    base = files / project["machine_name"]
    repo = base / "source"
    assert client.post(f"{API}/projects/{pid}/tasks/T-4/claude-code/take", json={"trust": True}).status_code == 200
    commit = claude_code_does(repo, "T-4", "src/progress.py", "PROGRESS = 1\n")
    client.post(f"{API}/projects/{pid}/claude-code/check")  # no report yet: the commit is noticed
    found = task(client, project, "T-4")["claude_code"]["found"]
    assert found["commit"] == commit
    report(base, "T-4")  # (no commit given: the latest "T-4" commit on develop is used)
    assert client.post(f"{API}/projects/{pid}/claude-code/check").json()["processed"] == [
        {"task": "T-4", "result": "done (trusted)"}]
    card = task(client, project, "T-4")
    assert card["status"] == "done" and card["claude_code"]["status"] == "trusted"

    assert client.post(f"{API}/projects/{pid}/tasks/T-5/claude-code/take", json={}).status_code == 200
    report(base, "T-5", status="blocked", blocked_reason="The exam service API key is missing")
    client.post(f"{API}/projects/{pid}/claude-code/check")
    card = task(client, project, "T-5")
    assert card["status"] == "human_review" and "API key is missing" in card["reason"]

    # a report without its commit on develop waits, and says why
    assert client.post(f"{API}/projects/{pid}/tasks/T-2/claude-code/take", json={}).status_code == 200
    report(base, "T-2")
    client.post(f"{API}/projects/{pid}/claude-code/check")
    card = task(client, project, "T-2")
    assert card["status"] == "in_progress" and "no commit for T-2" in card["claude_code"]["problem"]


def test_changes_requested_go_back_to_you_not_to_an_agent(client, active, simulated, fast, files):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    base = files / project["machine_name"]
    client.post(f"{API}/projects/{pid}/tasks/T-4/claude-code/take", json={})
    claude_code_does(base / "source", "T-4", "src/progress.py", "PROGRESS = 1\n")
    report(base, "T-4")

    def strict(system, user):
        if "Security Reviewer" in system:
            return {"verdict": "approve", "summary": "fine", "findings": []}
        return {"verdict": "request_changes", "summary": "no tests",
                "findings": [{"severity": "high", "file": "src/progress.py", "line": 1, "message": "No tests",
                              "suggestion": "Add tests"}]}
    set_provider_override(FakeProvider({ReviewOutput: strict}))
    try:
        client.post(f"{API}/projects/{pid}/claude-code/check")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and task(client, project, "T-4")["status"] != "in_progress":
            time.sleep(0.2)
        time.sleep(1)
    finally:
        set_provider_override(None)
    card = task(client, project, "T-4")
    assert card["status"] == "in_progress" and card["assignee"] == "claude-code"
    assert card["execution"]["agent_key"] == "claude_code"  # no developer agent took it
    assert card["claude_code"]["status"] == "working" and "No tests" in card["claude_code"]["problem"]
    prompt = client.get(f"{API}/projects/{pid}/tasks/T-4/claude-prompt").json()["prompt"]
    assert "Feedback from review and testing" in prompt and "No tests" in prompt
