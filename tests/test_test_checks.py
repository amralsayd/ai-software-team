"""Tests that would hang are sent back to the agent before they run."""
from app.agents.dev_specs import DevOutput, check_dev_output
from app.agents.quality_specs import TesterOutput, check_tester
from app.agents.test_checks import flutter_test_problems


class F:
    def __init__(self, path, content, action="write"):
        self.path, self.content, self.action = path, content, action


def test_pump_and_settle_needs_a_timeout():
    bad = F("qa/qa_t88_test.dart", "await tester.tap(x);\nawait tester.pumpAndSettle();\nawait t.pumpAndSettle(d);\n")
    problems = flutter_test_problems([bad])
    assert len(problems) == 1 and "line 2, 3" in problems[0] and "pump(const Duration" in problems[0]
    ok = F("test/a_test.dart", "await tester.pumpAndSettle(const Duration(milliseconds: 100), "
                                "EnginePhase.sendSemanticsUpdate, const Duration(seconds: 5));\nawait tester.pump();\n")
    assert flutter_test_problems([ok]) == []
    assert flutter_test_problems([F("lib/a.dart", "pumpAndSettle()")]) == []  # (only tests)


def test_developer_and_tester_outputs_are_checked():
    dev = DevOutput(summary="s", known_issues=[], commit_message="T-1: x", test_command=["flutter", "test"],
                    files=[{"path": "test/x_test.dart", "action": "write", "content": "await tester.pumpAndSettle();"}])
    assert any("pumpAndSettle" in p for p in check_dev_output(dev, "T-1"))
    tester = TesterOutput(summary="s", test_command=["flutter", "test", "qa/q_test.dart"],
                          files=[{"path": "qa/q_test.dart", "action": "write", "content": "await tester.pumpAndSettle();"}],
                          cases=[{"name": "a", "scenario": "s", "expected": "e", "severity": "high"}])
    assert any("pumpAndSettle" in p for p in check_tester(tester))
