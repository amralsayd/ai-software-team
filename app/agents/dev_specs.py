"""Developer agents: implement one task in its own worktree.

The agent answers with a change set (whole files), the test command that proves it, and a commit message.
The platform applies the files through the workspace tools, runs the tests in the sandbox, and gives the
output back to the agent when they fail. The agent never touches Git, the network or the task status.
"""
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec
from app.services.project_knowledge import INSTRUCTIONS as KNOWLEDGE_RULE
from app.services.testing_level import NO_HANG
from app.execution import policy


class FileChange(BaseModel):
    path: str = Field(description="Path relative to the repository root, forward slashes")
    action: str = Field(description="write (create or replace the whole file) or delete")
    content: str = Field(default="", description="The complete new file content for write; empty for delete")


class KnowledgeNote(BaseModel):
    section: Literal["architecture", "database", "standards", "decisions", "pitfalls"]
    text: str = Field(description="One short sentence a later developer of this project must know")


class DevOutput(BaseModel):
    summary: str = Field(description="What you changed and why, for the code reviewer")
    files: list[FileChange]
    test_command: list[str] = Field(description="argv of the command that runs the tests for this task, "
                                                "e.g. [\"python\", \"-m\", \"pytest\", \"-q\", \"tests/test_x.py\"]")
    commit_message: str = Field(description="Starts with the task key, e.g. \"T-7: Add exam autosave endpoint\"")
    known_issues: list[str]
    knowledge: list[KnowledgeNote] = Field(
        default_factory=list, max_length=5,
        description="Notes for the project knowledge (added when the task is done); empty if nothing is new")


class WorkOutput(BaseModel):
    """A developer that worked in the task's folder (its files are already there): what it did."""
    summary: str = Field(description="What you changed and why, for the code reviewer")
    test_command: list[str] = Field(description="argv of the command that runs the tests for this task, "
                                                "e.g. [\"flutter\", \"test\", \"test/x_test.dart\"]")
    commit_message: str = Field(description="Starts with the task key, e.g. \"T-7: Add exam autosave endpoint\"")
    known_issues: list[str]
    knowledge: list[KnowledgeNote] = Field(
        default_factory=list, max_length=5,
        description="Notes for the project knowledge (added when the task is done); empty if nothing is new")


DEV_RULES = """
Rules:
- Implement only this task, following its brief: acceptance criteria, UX specification, API contract, test
  scenarios. Keep the existing structure, style and libraries of the repository.
- Return complete file contents for every file you write. Never write secrets, .env files or anything under .git.
- Include automated tests for the task and a test_command that runs them (no shell syntax: one program and its
  arguments). Tests run without network access, so nothing can be installed: a python command runs in a Python
  3.12 image (standard library unittest; pytest only if the repository already has it), a node/npm/npx command in a
  Node.js image (use the built-in node:test and node:assert unless node_modules is in the repository).
- If tests failed in the previous attempt, the output is given: fix the cause, not the test.
- Follow the "Testing level" section when there is one: write no more tests than it asks for.
- qa/ holds the Tester's independent tests: read them to understand a reported bug, never change them.
- Write the summary and known issues in the output language stated at the top of the context; code, paths
  and identifiers stay in English.
- Follow the "Project knowledge" section when there is one (structure, conventions, decisions, pitfalls).
""".strip() + "\n" + NO_HANG + "\n" + KNOWLEDGE_RULE


WORK_RULES = """
How you work: like a developer in an IDE. The current folder is a copy of your task's branch (the repository as it
is now: develop, the sprint's work so far and this task's earlier changes).
- Find and read only the files you need (Glob, Grep, Read). Make the change with Edit and Write in this folder.
- Implement only this task, following its brief: acceptance criteria, UX specification, API contract, test
  scenarios. Keep the existing structure, style and libraries of the repository.
- Write the task's automated tests, then run them with the test script named at the end of these instructions
  (all the task's tests, or only the test files you give it). It runs them in the platform's sandbox: no network,
  nothing can be installed, each test is stopped after about a minute. Read the result, fix the cause (not the
  test) and run again until they pass. It is the only command you can run.
- Follow the "Testing level" section when there is one: write no more tests than it asks for.
- Never change qa/ (the Tester's independent tests: read them to understand a reported bug), .git, .env or secrets.
- Run your own tests (test/) with the script. Run a qa/ test only to check a reported bug; if it hangs or times out,
  or fails because the test itself is wrong, do not run it again: write it in known_issues (the Tester fixes it).
- When the tests pass, stop and answer with the JSON: the summary, the test_command that runs the task's tests (one
  program and its arguments, no shell syntax), a commit message starting with the task key, known issues.
- Write the summary and known issues in the output language stated at the top of the context; code, paths
  and identifiers stay in English.
- Follow the "Project knowledge" section when there is one (structure, conventions, decisions, pitfalls).
""".strip() + "\n" + NO_HANG + "\n" + KNOWLEDGE_RULE


@dataclass(frozen=True)
class WorkDevSpec(AgentSpec):
    """A developer agent working in the task's folder (app/services/agent_work.py)."""
    @property
    def system_prompt(self) -> str:
        return f"You are the {self.display_name}.\n\n{self.instructions.strip()}\n\n{WORK_RULES}"


def check_work_output(out: "WorkOutput", task_key: str) -> list[str]:
    problems = []
    try:
        policy.check_command(out.test_command)
    except policy.PolicyError as exc:
        problems.append(f"test_command: {exc}")
    if task_key not in out.commit_message:
        problems.append(f"The commit message must contain {task_key}")
    return problems


@dataclass(frozen=True)
class DevAgentSpec(AgentSpec):
    @property
    def system_prompt(self) -> str:
        return f"You are the {self.display_name}.\n\n{self.instructions.strip()}\n\n{DEV_RULES}"


BACKEND_DEVELOPER = DevAgentSpec(
    key="backend_developer", display_name="Backend Developer", output_type=DevOutput,
    instructions="You implement server-side tasks: endpoints, services, data access and migrations, with unit and "
                 "API tests. Validate input, return the documented status codes and error bodies, and keep business "
                 "rules in one place.")
FRONTEND_DEVELOPER = DevAgentSpec(
    key="frontend_developer", display_name="Frontend Developer", output_type=DevOutput,
    instructions="You implement user-interface tasks from the UX specification: every screen, every state (empty, "
                 "loading, error, success), the exact microcopy and the accessibility requirements (labels, focus, "
                 "keyboard, live regions). Call the API as the contract describes; a mock server is under mock/ "
                 "when the contract exists.")
DEV_AGENTS = {"backend": BACKEND_DEVELOPER, "frontend": FRONTEND_DEVELOPER, "ux": FRONTEND_DEVELOPER}
DEV_AGENT_SPECS = [BACKEND_DEVELOPER, FRONTEND_DEVELOPER]


def check_dev_output(out: DevOutput, task_key: str) -> list[str]:
    problems = []
    if not out.files:
        problems.append("No files changed")
    if len(out.files) > 60:
        problems.append("Too many files in one change (60 at most)")
    for change in out.files:
        if change.action not in ("write", "delete"):
            problems.append(f"{change.path}: action must be write or delete")
        try:
            if policy.check_relative_path(change.path).startswith("qa/"):
                problems.append(f"{change.path}: qa/ holds the Tester's independent tests; developers do not change it")
        except policy.PolicyError as exc:
            problems.append(str(exc))
    try:
        policy.check_command(out.test_command)
    except policy.PolicyError as exc:
        problems.append(f"test_command: {exc}")
    if task_key not in out.commit_message:
        problems.append(f"The commit message must contain {task_key}")
    from app.agents.test_checks import flutter_test_problems
    problems += flutter_test_problems(out.files)
    return problems
