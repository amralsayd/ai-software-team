"""A task is judged on the failures its own change brings: tests that already failed on the sprint's code (earlier
work) are reported, not counted; and the saved output keeps each failing test's error."""
import uuid

from app.agents.dev_specs import DevOutput
from app.db.session import SessionLocal
from app.execution import repo as repos
from app.execution.test_results import failing_tests, summary, truncate
from app.llm.fake import FakeProvider
from app.llm.router import set_provider_override
from app.models.project import Project
from tests.test_execution import active, run  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

FLUTTER = """00:23 +93 -1: /workspace/test/widget_test.dart: dark mode keeps the colours [E]
  Test failed. See exception logs above.
00:29 +122 -3: Some tests failed.

Failing tests:
  /workspace/test/t86_startup_gate_test.dart: ready before SC1 ends
  /workspace/test/t86_startup_eager_test.dart: profile read starts during SC1
  ... and 1 more
"""


def test_failing_test_names_are_read_from_each_runner():
    assert failing_tests(FLUTTER) == {"test/widget_test.dart: dark mode keeps the colours",
                                      "test/t86_startup_gate_test.dart: ready before SC1 ends",
                                      "test/t86_startup_eager_test.dart: profile read starts during SC1"}
    assert failing_tests("FAIL: test_total (tests.test_cart.CartTest)\nERROR: test_x (tests.test_y.Y)\n") == {
        "tests.test_cart.CartTest.test_total", "tests.test_y.Y.test_x"}
    assert failing_tests("FAILED tests/test_a.py::test_b - assert 1 == 2\n") == {"tests/test_a.py::test_b"}
    assert failing_tests("not ok 2 - adds two numbers\n  ---\n") == {"adds two numbers"}
    assert failing_tests("00:05 +12: All tests passed!") == set()
    assert failing_tests("Segmentation fault") is None  # (nothing a runner prints: judged as before)


def test_the_saved_output_keeps_the_error_of_an_early_failing_test():
    error = "══╡ EXCEPTION CAUGHT BY FLUTTER TEST FRAMEWORK ╞══\nExpected: exactly one\nActual: none\n" + "═" * 40 + "\n"
    text = "start\n" + error + ("00:10 +5: a passing test\n" * 3000) + "00:31 +109 -1: Some tests failed.\n"
    kept = truncate(text, 8000)
    assert len(kept) <= 8200 and "Expected: exactly one" in kept and kept.rstrip().endswith("Some tests failed.")


def _commit_to_sprint(project_id: str, path: str, content: str) -> None:
    with SessionLocal() as db:
        project = db.get(Project, uuid.UUID(project_id))
        code = repos.ensure_code(project, None)
        folder = repos.ensure_sprint_branch(code, "SP-1")
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(content)
        repos.git(["add", "-A"], folder)
        repos.git(["commit", "--quiet", "-m", "T-1: earlier work with a broken test"], folder)


BROKEN = "import unittest\n\nclass Old(unittest.TestCase):\n    def test_old(self):\n        self.assertEqual(1, 2)\n"


def _change(test_body: str) -> dict:
    return {"summary": "ok", "commit_message": "T-4: Progress API", "known_issues": [],
            "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
            "files": [{"path": "tests/test_progress.py", "action": "write",
                       "content": f"import unittest\n\nclass P(unittest.TestCase):\n    def test_it(self):\n        {test_body}\n"}]}


def test_earlier_broken_tests_do_not_fail_the_task(client, active):  # noqa: F811
    project, _ = active
    _commit_to_sprint(project["id"], "tests/test_old.py", BROKEN)
    set_provider_override(FakeProvider({DevOutput: [_change("self.assertTrue(True)")]}))
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "succeeded" and result["attempts"] == 1, result
    assert any("Already failing before this change" in i and "test_old" in i for i in result["known_issues"])


def test_a_failure_the_change_brings_still_fails_it(client, active):  # noqa: F811
    project, _ = active
    _commit_to_sprint(project["id"], "tests/test_old.py", BROKEN)
    provider = FakeProvider({DevOutput: [_change("self.assertEqual(3, 4)"), _change("self.assertEqual(3, 4)")]})
    set_provider_override(provider)
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "failed"
    retry = provider.calls[1]["user"]
    assert "These tests already failed before your change" in retry and "Old.test_old" in retry


def test_the_reason_names_the_failing_tests_and_their_error():
    text = ("00:05 +3: progress\n══╡ EXCEPTION CAUGHT BY FLUTTER TEST FRAMEWORK ╞══\nExpected: exactly one matching candidate\n"
            "  Actual: _TextWidgetFinder:<Found 0 widgets>\n" + FLUTTER)
    reason = summary(text)
    assert reason.startswith("3 failing test(s): test/t86_startup_eager_test.dart: profile read starts during SC1")
    assert "Expected: exactly one matching candidate" in reason and "00:05 +3" not in reason


def test_flaky_older_tests_are_run_again_and_ignored(client, active):  # noqa: F811
    """An older test (not touched by the change) that fails with the whole suite but passes when run again on its own
    (like a timing check) is flaky: it does not fail the task."""
    project, _ = active
    flaky = ("import sys, unittest\n\nclass Timing(unittest.TestCase):\n    def test_fast(self):\n"
             "        self.assertFalse([m for m in sys.modules if m.endswith('test_progress')], 'slower than 1500 ms')\n")
    _commit_to_sprint(project["id"], "tests/test_timing.py", flaky)
    set_provider_override(FakeProvider({DevOutput: [_change("self.assertTrue(True)")]}))
    try:
        result = run(client, project, "T-4")
    finally:
        set_provider_override(None)
    assert result["status"] == "succeeded" and result["attempts"] == 1, result
    assert any("Timing.test_fast (flaky: passed when run again)" in i for i in result["known_issues"]), result["known_issues"]


def test_names_point_to_their_files_and_rerun_commands():
    from app.execution.test_results import rerun_command, rerun_commands, test_file
    assert test_file("test/t76_db_test.dart: opens in time") == "test/t76_db_test.dart"
    assert test_file("tests.test_cart.CartTest.test_total") == "tests/test_cart.py"
    assert failing_tests("FAIL: test_it (tests.test_p.P.test_it)\n") == {"tests.test_p.P.test_it"}  # (Python 3.12)
    assert test_file("tests/test_a.py::test_b") == "tests/test_a.py"
    assert rerun_command(["flutter", "test", "--timeout=60s"], ["test/a_test.dart: x", "test/a_test.dart: y"]) == [
        "flutter", "test", "--timeout=60s", "test/a_test.dart"]
    assert rerun_command(["python", "-m", "unittest", "discover"], ["tests.test_a.A.test_x"]) == [
        "python", "-m", "unittest", "tests.test_a.A.test_x"]
    assert rerun_command(["node", "--test"], ["adds"]) is None
    assert rerun_commands(["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
                          ["test_timing.Timing.test_fast"]) == [
        ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_timing.py"]]


def test_conflict_markers_are_never_committed_merged_or_released(tmp_path):
    from app.execution import policy
    import pytest
    repo = tmp_path / "r"
    repo.mkdir()
    repos.git(["init", "-q", "-b", "main"], repo)
    (repo / "a.dart").write_text("class A {}\n")
    repos.git(["add", "-A"], repo)
    repos.git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "start"], repo)
    repos.git(["checkout", "-q", "-b", "task/T-9"], repo)
    (repo / "a.dart").write_text("<<<<<<< HEAD\nclass A {}\n=======\nclass B {}\n>>>>>>> sprint/SP-1\n")
    ws = repos.TaskWorkspace(repo, "T-9", "task/T-9")
    with pytest.raises(policy.PolicyError, match="conflict markers"):
        ws.commit("T-9: accepted")
    (repo / "notes.md").write_text("Title\n=======\n")  # (a markdown heading is not a conflict)
    assert repos.marker_files(repo, ["notes.md", "a.dart"]) == ["a.dart"]
    repos.git(["add", "-A"], repo)
    repos.git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "forced"], repo)
    assert repos.tree_marker_files(repo, "task/T-9") == ["a.dart"]  # (what merges and versions refuse)
