"""Quality agents: Code Reviewer, Security Reviewer, Tester.

Reviewers read the change (diff and changed files) against the task brief. The Tester works from the ORIGINAL
acceptance criteria and test scenarios, never from the developer's summary or tests, and writes its own tests
under qa/, which developers cannot modify.
"""
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.dev_specs import FileChange
from app.services.testing_level import NO_HANG
from app.agents.specs import AgentSpec
from app.execution import policy

SEVERITIES = ("critical", "high", "medium", "low", "info")
BLOCKING = {"critical", "high"}


class Finding(BaseModel):
    severity: Literal["critical", "high", "medium", "low", "info"]
    file: str = Field(description="Path of the file, or empty for the whole change")
    line: int = Field(description="Line in the new file, 0 when not applicable")
    message: str
    suggestion: str


class ReviewOutput(BaseModel):
    verdict: Literal["approve", "request_changes"] = Field(
        description="request_changes when at least one finding is critical or high")
    summary: str
    findings: list[Finding]
    rule_for_future: str | None = Field(
        default=None, description="Only with request_changes, for a mistake any task of this project could repeat: "
                                  "one sentence for the project knowledge (e.g. 'Database tests use a real SQLite')")


class TestCase(BaseModel):
    name: str = Field(description="Test function name as it appears in the test output")
    scenario: str = Field(description="Title of the test scenario or acceptance criterion it checks")
    severity: Literal["critical", "high", "medium", "low"] = Field(description="Severity if this test fails")
    expected: str = Field(description="Expected behaviour, in user terms")


class TesterWorkOutput(BaseModel):
    """The Tester that worked in the task's folder (its qa/ files are already there): what it tested."""
    __test__ = False
    summary: str
    test_command: list[str] = Field(description="argv that runs your qa/ tests, e.g. [\"flutter\", \"test\", \"qa/\"]")
    cases: list["TestCase"]


class TesterOutput(BaseModel):
    __test__ = False
    summary: str
    files: list[FileChange] = Field(description="Test files, all under qa/")
    test_command: list[str]
    cases: list[TestCase]


QUALITY_RULES = """
Rules:
- Judge the change against the task brief: acceptance criteria, UX specification, API contract, test scenarios.
- Be specific: file, line, what is wrong, how to fix it. Do not report style preferences as high or critical.
- Write text values in the output language stated at the top of the context; code, paths and identifiers stay in English.
""".strip()


@dataclass(frozen=True)
class QualityAgentSpec(AgentSpec):
    @property
    def system_prompt(self) -> str:
        return f"You are the {self.display_name}.\n\n{self.instructions.strip()}\n\n{QUALITY_RULES}"


def _spec(key: str, name: str, output_type, instructions: str) -> AgentSpec:
    return QualityAgentSpec(key=key, display_name=name, output_type=output_type, instructions=instructions)


CODE_REVIEWER = _spec("code_reviewer", "Code Reviewer", ReviewOutput, """
You review a developer agent's change before it is tested.
Check correctness against the acceptance criteria, missing or weak tests, error handling, edge cases from the brief,
readability and consistency with the repository. critical/high = the task is not done or is broken; medium/low =
should be improved; info = remarks. Request changes only for critical or high findings.""")
SECURITY_REVIEWER = _spec("security_reviewer", "Security Reviewer", ReviewOutput, """
You review a developer agent's change for security only (OWASP Top 10): injection, unsafe deserialization or eval,
command execution, broken access control, secrets in code, weak cryptography, disabled TLS verification, unsafe file
paths, XSS in the UI, sensitive data in logs. critical/high = exploitable or a leaked secret. Request changes only for
critical or high findings.""")
TESTER = _spec("tester", "Tester", TesterOutput, """
You test a task independently of its developer. You get the ORIGINAL acceptance criteria and test scenarios and the
code under test, not the developer's explanation or tests.
Write automated tests under qa/ that check the acceptance criteria and scenarios from the user's point of view (as
many as the testing level in the context allows: at the basic level only the main success paths), and a test_command
that runs them (no shell, no network). Map each test to the scenario it checks and the severity if it fails. Do not
change any file outside qa/.
""" + NO_HANG)
TESTER_WORK_RULES = """
How you work: like a tester in an IDE. The current folder is a copy of the task's branch with the change to test.
- Find and read only the code you need (Glob, Grep, Read) to know how the feature is reached: real screens, real
  widget texts and keys, real classes. Never invent a key or a text that is not in the code.
- Write your tests under qa/ with Write and Edit. Do not change any file outside qa/ (other changes are dropped).
- Run them with the test script named at the end of these instructions, giving your qa/ test files. It runs them in
  the platform's sandbox: no network, each test stopped after about a minute. A test that fails because YOUR test is
  wrong (a wrong finder, a hang, a typo) must be fixed and run again. A test that fails because the app does not do
  what a criterion says is a bug: keep it failing, that is your finding.
- Then stop and answer with the JSON: summary, the test_command that runs your qa/ tests, and the cases (each test
  mapped to its scenario and the severity if it fails).
- Write text values in the output language stated at the top of the context; code, paths and identifiers stay in
  English.
""".strip() + "\n" + NO_HANG


@dataclass(frozen=True)
class TesterWorkSpec(AgentSpec):
    @property
    def system_prompt(self) -> str:
        return f"You are the {self.display_name}.\n\n{self.instructions.strip()}\n\n{TESTER_WORK_RULES}"


def check_tester_work(out: TesterWorkOutput) -> list[str]:
    problems = []
    try:
        policy.check_command(out.test_command)
    except policy.PolicyError as exc:
        problems.append(f"test_command: {exc}")
    if not out.cases:
        problems.append("Map every test to a scenario in cases")
    return problems


UX_REVIEWER = _spec("ux_reviewer", "UX Reviewer", ReviewOutput, """
You review the BUILT screens of a frontend or UX task against the story's UX specification: user flow, screens and
key elements, every state (empty, loading, error, success, offline...), microcopy, and the accessibility requirements
(WCAG 2.2 AA). You get the changed UI files, an automated accessibility and spec check, and screenshots (desktop and
mobile) when available. critical/high = a user cannot complete the flow, a WCAG A/AA failure, a missing state, or a
violation the automated check marks high; medium = spec deviations and unclear microcopy; low/info = polish.
Every high violation of the automated check must appear in your findings unless you explain in it why it does not
apply.""")
REVIEWERS = [CODE_REVIEWER, SECURITY_REVIEWER]
UI_TASK_TYPES = ("frontend", "ux")
QUALITY_AGENT_SPECS = [CODE_REVIEWER, SECURITY_REVIEWER, UX_REVIEWER, TESTER]


def reviewers_for(task_type: str) -> list[AgentSpec]:
    return [*REVIEWERS, UX_REVIEWER] if task_type in UI_TASK_TYPES else list(REVIEWERS)


def check_ux_review(report: dict):
    def check(out: ReviewOutput) -> list[str]:
        problems = check_review(out)
        if report.get("blocking") and out.verdict == "approve":
            problems.append(f"The automated check found {report['blocking']} high violation(s): request changes, or "
                            "report each as a finding explaining why it does not apply")
        return problems
    return check


def check_review(out: ReviewOutput) -> list[str]:
    blocking = [f for f in out.findings if f.severity in BLOCKING]
    if out.verdict == "approve" and blocking:
        return ["The verdict must be request_changes when a finding is critical or high"]
    if out.verdict == "request_changes" and not blocking:
        return ["Request changes only with at least one critical or high finding"]
    return []


def check_tester(out: TesterOutput) -> list[str]:
    problems = []
    if not out.files:
        problems.append("No test files")
    for change in out.files:
        try:
            path = policy.check_relative_path(change.path)
        except policy.PolicyError as exc:
            problems.append(str(exc))
            continue
        if not path.startswith("qa/") or change.action != "write":
            problems.append(f"{change.path}: the Tester only writes files under qa/")
    try:
        policy.check_command(out.test_command)
    except policy.PolicyError as exc:
        problems.append(f"test_command: {exc}")
    if not out.cases:
        problems.append("Map every test to a scenario in cases")
    from app.agents.test_checks import flutter_test_problems
    problems += flutter_test_problems(out.files)
    return problems
