"""Quality and the rework loop: review, independent testing, bugs, and the limit on failed rounds.

    code_review --(Code + Security Reviewer approve)--> ready_for_testing --> testing
        |                                                                       |
        +-- critical/high finding --> in_progress (developer agent again)       +-- Tester's tests pass --> done
                                                                                +-- fail --> bug_reported (B-n)
                                                                                     --> in_progress (developer again)
    After QA_MAX_FAILED_ROUNDS failed rounds the task goes to human_review instead of back to the developer.

Every move goes through task_flow, so the Definition of Done still applies: a passed review and passing tests.
"""
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.quality_specs import (BLOCKING, SEVERITIES, TESTER, UX_REVIEWER, check_review, check_tester,
                                      check_ux_review, reviewers_for)
from app.agents.runner import AgentFailed, run_agent
from app.core.config import settings
from app.db.session import SessionLocal
from app.execution import policy, repo as repos, sandbox
from app.i18n import language_line
from app.models.backlog import (AcceptanceCriterion, Bug, Sprint, Task, TaskEvent, TaskExecution, TaskReview, TestRun,
                                TestScenario)
from app.models.project import Project
from app.models.workflow import WorkflowRun
from app.services import task_flow
from app.services.project_knowledge import context as knowledge_context
from app.services.audit import record_audit
from app.services.reports import build_task_brief

log = logging.getLogger(__name__)
QUALITY_KEYS = {"code_reviewer", "security_reviewer", "tester"}
_pool = ThreadPoolExecutor(max_workers=settings.execution_max_concurrent, thread_name_prefix="quality")


def failed_rounds(db: Session, task: Task) -> int:
    """Rounds in which a reviewer or the Tester sent the task back, since a person last sent it back from human
    review (their decision starts the count again)."""
    since = db.scalar(select(func.max(TaskEvent.created_at)).where(
        TaskEvent.task_id == task.id, TaskEvent.from_status.in_(("human_review", "done")), TaskEvent.to_status == "in_progress"))
    cycle = task_flow.cycle_start(db, task)  # (rounds of an earlier sprint do not count either)
    since = max(d for d in (since, cycle) if d is not None) if (since or cycle) else None
    query = select(func.count(TaskEvent.id)).where(
        TaskEvent.task_id == task.id, TaskEvent.actor.in_(QUALITY_KEYS), TaskEvent.to_status == "in_progress",
        TaskEvent.from_status.in_(("code_review", "bug_reported")))
    if since is not None:
        query = query.where(TaskEvent.created_at > since)
    return db.scalar(query) or 0


def _latest_change(db: Session, task: Task) -> TaskExecution | None:
    return db.scalar(task_flow.this_cycle(
        select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.status == "succeeded",
                                    TaskExecution.commit_sha.is_not(None)), TaskExecution.created_at, db, task)
        .order_by(TaskExecution.created_at.desc()))


def _workspace(db: Session, task: Task) -> repos.TaskWorkspace:
    from app.services import code_parts
    return code_parts.code_for_task(db, task).workspace(task.key)


def _move(db: Session, task: Task, to: str, actor: str, note: str = "", evidence: dict | None = None) -> str | None:
    db.refresh(task)
    try:
        task_flow.transition(db, task, task_flow.Move(to, note=note[:4000], evidence=evidence), actor)
        return None
    except HTTPException as exc:
        db.rollback()
        return str(exc.detail)


def _send_back(db: Session, task: Task, actor: str, reason: str) -> None:
    """The reviewer or Tester returns the task: to its developer agent, or to a human after too many rounds. A task done
    in Claude Code goes back to you (still with Claude Code): the next prompt carries the feedback."""
    if _move(db, task, "in_progress", actor, reason):
        return
    if task.assignee == "claude-code":
        from app.services import claude_code
        db.refresh(task)
        claude_code._save_state(task, status="working", problem=f"Changes requested ({actor}): {reason}"[:1500],
                                report_hash=None, found=None)
        db.commit()
        return
    rounds = failed_rounds(db, task)
    if rounds >= settings.qa_max_failed_rounds:
        _move(db, task, "human_review", actor,
              f"{rounds} failed review/test rounds (limit {settings.qa_max_failed_rounds}); a person decides next. "
              f"Last: {reason}")
        return
    from app.services import execution
    try:
        execution.start(db, task, actor)
    except HTTPException as exc:
        db.rollback()
        _move(db, task, "human_review", actor, f"The developer agent could not take the task back: {exc.detail}")


def _header(db: Session, task: Task) -> str:
    project = db.get(Project, task.project_id)
    return (language_line(project.language) + f"# Task {task.key} ({task.type}): {task.title}\n\n"
            + "# Acceptance criteria of the task\n" + "\n".join(f"- {c}" for c in task.acceptance_criteria) + "\n")


# --- review ----------------------------------------------------------------------------------------

def _choice(db: Session, task: Task, agent_key: str):
    """The task's own model (its card) or its sprint's for this agent; None for the default."""
    from app.services import execution
    return execution.choice_for(db, task, agent_key)


def start_review(db: Session, task: Task, actor: str) -> list[TaskReview]:
    if task.status != "code_review":
        raise HTTPException(status_code=409, detail=f"{task.key} is {task.status}; reviews run on tasks in code review")
    if db.scalar(select(TaskReview.id).where(TaskReview.task_id == task.id, TaskReview.status == "running")):
        raise HTTPException(status_code=409, detail=f"{task.key} is already being reviewed")
    change = _latest_change(db, task)
    if change is None:
        raise HTTPException(status_code=409, detail=f"{task.key} has no committed change from a developer agent to review")
    run = WorkflowRun(project_id=task.project_id, workflow_type="task_review", status="queued", current_step="code_reviewer",
                      state_snapshot={"task": task.key, "actor": actor, "execution_id": str(change.id)})
    db.add(run)
    db.flush()
    reviews = [TaskReview(project_id=task.project_id, task_id=task.id, execution_id=change.id, workflow_run_id=run.id,
                          agent_key=spec.key, status="running", summary="", findings=[], evidence={})
               for spec in reviewers_for(task.type)]
    db.add_all(reviews)
    record_audit(db, actor=actor, action="task.review_started", entity_type="task", entity_id=task.id,
                 project_id=task.project_id, after={"execution_id": str(change.id)})
    db.commit()
    _pool.submit(run_review, run.id)
    return reviews


def _review_context(db: Session, task: Task, change: TaskExecution, ws: repos.TaskWorkspace,
                    with_files: bool = True) -> str:
    """with_files=False for reviewers that read the branch themselves: the diff, not the whole changed files."""
    files = []
    for path in (change.changed_files[:30] if with_files else []):
        try:
            files.append(f"## {path}\n```\n{ws.read_file(path, 20_000)}\n```")
        except (policy.PolicyError, OSError) as exc:
            files.append(f"## {path}\n({exc})" if "binary" in str(exc) else f"## {path}\n(deleted)")
    return (_header(db, task) + "\n# Task brief\n" + build_task_brief(db, task).replace("\n# ", "\n## ") + "\n"
            + f"\n# Change\nBranch {change.branch}, commit {change.commit_sha}, by {change.agent_key}. Files changed: "
            + ", ".join(change.changed_files) + "\n\n# Diff\n```diff\n" + policy.tail(change.diff, 120_000) + "\n```\n\n"
            + ("# Changed files\n" + "\n".join(files) + "\n" if with_files else
               "Read the whole changed files in the folder when the diff is not enough.\n")
            + _stack_for_review(db, task))


def _stack_for_review(db: Session, task: Task) -> str:
    from app.services import stacks
    from app.services import project_knowledge as knowledge
    text = stacks.context(db.get(Project, task.project_id), task.part)
    text = (text + "Request changes when the change is written in another language or framework than this "
                   "technology.\n") if text else ""
    return text + knowledge.context(db, task.project_id, "reviewer", task)


def run_review(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        reviews = db.scalars(select(TaskReview).where(TaskReview.workflow_run_id == run_id)).all()
        task = db.get(Task, reviews[0].task_id)
        change = db.get(TaskExecution, reviews[0].execution_id)
        run.status = "running"
        db.commit()
        try:
            ws = _workspace(db, task)
            from app.llm import reading
            read_path, read_where = reading.folder_for(db, task, ws)  # the project and its branch, read-only
            note = reading.note(read_where) if read_path else ""
            full = _review_context(db, task, change, ws) + note
            short = _review_context(db, task, change, ws, with_files=False) + note if read_path else full
            specs = {s.key: s for s in reviewers_for(task.type)}
            from app.services import agent_work
            project = db.get(Project, task.project_id)
            for review in reviews:
                spec = specs[review.agent_key]
                # a reviewer on Claude Code reads the branch itself: the diff is enough to start from
                base = short if agent_work.uses_folder(project, spec.key, _choice(db, task, spec.key)) else full
                run.current_step = spec.key
                if spec is UX_REVIEWER:
                    from app.services import ux_review
                    context, images, review.evidence = ux_review.prepare(db, task, change, ws, review.id)
                    db.commit()
                    with reading.project_folder(read_path):
                        output, _ = run_agent(db, spec, project_id=task.project_id, workflow_run_id=run.id,
                                              user_message=f"{base}\n{context}", images=images or None,
                                              validate=check_ux_review(review.evidence["report"]),
                                              choice=_choice(db, task, spec.key))
                else:
                    focus = "security" if spec.key == "security_reviewer" else "code"
                    with reading.project_folder(read_path):
                        output, _ = run_agent(db, spec, project_id=task.project_id, workflow_run_id=run.id,
                                              user_message=f"{base}\n# Review focus: {focus}\n", validate=check_review,
                                              choice=_choice(db, task, spec.key))
                blocking = [f for f in output.findings if f.severity in BLOCKING]
                review.status = "changes_requested" if blocking else "approved"
                review.summary, review.findings = output.summary, [f.model_dump() for f in output.findings]
                rule = getattr(output, "rule_for_future", None) if blocking else None
                if rule:
                    review.evidence = {**(review.evidence or {}), "rule_for_future": rule}
                    db.flush()
                    from app.services import project_knowledge as knowledge  # (a repeated mistake becomes a pitfall for every task)
                    knowledge.on_review(db, task, spec.key, rule)
                db.commit()
        except Exception as exc:  # noqa: BLE001 — any error ends the review (never left "running" with no one at work)
            if not isinstance(exc, (AgentFailed, repos.RepoError, policy.PolicyError, OSError)):
                log.exception("The review of %s failed", task.key)
            db.rollback()
            for review in db.scalars(select(TaskReview).where(TaskReview.workflow_run_id == run_id,
                                                              TaskReview.status == "running")):
                review.status, review.error = "failed", str(exc)
            run = db.get(WorkflowRun, run_id)
            run.status, run.current_step = "failed", "done"
            db.commit()
            _move(db, db.get(Task, task.id), "human_review", "code_reviewer", f"The review could not run: {exc}")
            return
        run.status, run.current_step = "succeeded", "done"
        db.commit()
        blocking = [(r.agent_key, f) for r in reviews for f in r.findings if f["severity"] in BLOCKING]
        if blocking:
            reason = "Changes requested by review: " + "; ".join(
                f"[{f['severity']}] {f['file'] + (':' + str(f['line']) if f['line'] else '') + ' ' if f['file'] else ''}"
                f"{f['message']} → {f['suggestion']}" for _, f in blocking)
            _send_back(db, task, blocking[0][0], reason)
            return
        note = " ".join(r.summary for r in reviews)
        if _move(db, task, "ready_for_testing", "code_reviewer", note) is None and settings.auto_quality:
            try:
                start_test(db, db.get(Task, task.id), "code_reviewer")
            except HTTPException as exc:
                log.warning("Testing %s did not start: %s", task.key, exc.detail)


# --- testing ---------------------------------------------------------------------------------------

def start_test(db: Session, task: Task, actor: str) -> TestRun:
    if task.status not in ("ready_for_testing", "testing"):
        raise HTTPException(status_code=409, detail=f"{task.key} is {task.status}; testing starts from ready for testing")
    if db.scalar(select(TestRun.id).where(TestRun.task_id == task.id, TestRun.status.in_(("queued", "running")))):
        raise HTTPException(status_code=409, detail=f"{task.key} is already being tested")
    if task.status == "ready_for_testing":
        task_flow.transition(db, task, task_flow.Move("testing", note="Taken by the Tester", assignee=task.assignee), "tester")
    change = _latest_change(db, task)
    run = WorkflowRun(project_id=task.project_id, workflow_type="task_test", status="queued", current_step="tester",
                      state_snapshot={"task": task.key, "actor": actor})
    db.add(run)
    db.flush()
    test_run = TestRun(project_id=task.project_id, task_id=task.id, execution_id=change.id if change else None,
                       workflow_run_id=run.id, status="queued", retest=False, test_files=[], test_command=[], cases=[],
                       output="")
    db.add(test_run)
    db.commit()
    _pool.submit(run_test, test_run.id)
    return test_run


def _tester_context(db: Session, task: Task, change: TaskExecution | None, ws: repos.TaskWorkspace,
                    with_files: bool = True) -> str:
    story = task.story
    criteria = db.scalars(select(AcceptanceCriterion).where(AcceptanceCriterion.story_id == story.id)
                          .order_by(AcceptanceCriterion.position)).all()
    scenarios = db.scalars(select(TestScenario).where(TestScenario.story_id == story.id)
                           .order_by(TestScenario.position)).all()
    sources = [p for p in (change.changed_files if change else [])
               if not p.startswith(("tests/", "test/", "qa/")) and not p.split("/")[-1].startswith("test_")]
    shown = []
    for path in (sources[:20] if with_files else []):
        try:
            shown.append(f"## {path}\n```\n{ws.read_file(path, 20_000)}\n```")
        except (policy.PolicyError, OSError):
            continue
    listing = ("\n\n# Code under test\nRepository files:\n```\n" + "\n".join(ws.list_files()) + "\n```\n"
               if with_files else
               "\n\n# Code under test\nThe change touched: " + (", ".join(sources[:30]) or "(no source files)") + "\n")
    return (_header(db, task)
            + f"\n# Story {story.key}: {story.title}\nAs {story.as_a}, I want {story.i_want}, so that {story.so_that}.\n"
            + "\n# Acceptance criteria of the story\n" + "\n".join(f"- [{c.kind}] {c.text}" for c in criteria) + "\n"
            + "\n# Test scenarios\n" + "\n".join(
                f"- {s.title} ({s.type}). Steps: {' / '.join(s.steps)}. Expected: {s.expected_result}" for s in scenarios)
            + listing + "\n".join(shown) + "\n" + code_context(db, task)
            + knowledge_context(db, task.project_id, "tester", task) + _testing_level(db, task))


def _testing_level(db: Session, task: Task) -> str:
    from app.models.project import Project
    from app.services import testing_level
    return testing_level.tester_section(db.get(Project, task.project_id), db)


def code_context(db: Session, task: Task) -> str:
    """Which sub-project the task works in, and how the project is run (from its settings)."""
    from app.models.project import Project
    from app.services import code_parts
    project = db.get(Project, task.project_id)
    all_parts = code_parts.parts(project)
    part = code_parts.part_named(project, task.part)
    text = ""
    if len(all_parts) > 1:
        others = ", ".join(f"{p['name']} ({p['folder']}/)" for p in all_parts if p["name"] != part["name"])
        text += (f"\n# Sub-project\nThis task works in the {part['name']} sub-project (folder {part['folder']}/ of the "
                 f"project, its own Git repository; paths here are relative to it)."
                 + (f" {part['description']}" if part["description"] else "") + f" The other sub-projects: {others}.\n")
    from app.services import stacks
    return text + stacks.context(project, part["name"]) + code_parts.run_context(project, part["name"])


FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): (\w+)|^FAILED \S*::(\w+)|^\s*✕ (.+)$", re.M)


def _failing(output: str, cases: list[dict]) -> list[dict]:
    names = {a or b or c for a, b, c in FAILED_TEST.findall(output)}
    found = [c for c in cases if c["name"] in names]
    return found or [{"name": "test run", "scenario": "", "severity": "high", "expected": "All tests pass"}]


def _next_bug_key(db: Session, project_id: uuid.UUID) -> str:
    keys = db.scalars(select(Bug.key).where(Bug.project_id == project_id)).all()
    return f"B-{max((int(k.split('-')[1]) for k in keys), default=0) + 1}"


def _open_bug(db: Session, task: Task, test_run: TestRun) -> Bug:
    failing = _failing(test_run.output, test_run.cases)
    severity = min((c["severity"] for c in failing), key=SEVERITIES.index)
    scenario = db.scalar(select(TestScenario).where(TestScenario.story_id == task.story_id,
                                                    TestScenario.title == failing[0]["scenario"]))
    steps = scenario.steps if scenario else [f"Run {' '.join(test_run.test_command)}"]
    first = failing[0]
    actual = _failure_excerpt(test_run.output, first["name"])
    title = f"{task.key}: {first['expected']}"[:300] if first["expected"] else f"{task.key}: tests fail"
    same = db.scalar(select(Bug).where(Bug.task_id == task.id, Bug.status == "open", Bug.title == title))
    if same:  # the same failure again: update the open bug instead of filing a duplicate
        same.actual, same.test_run_id, same.severity = actual, test_run.id, severity
        return same
    bug = Bug(project_id=task.project_id, task_id=task.id, test_run_id=test_run.id, key=_next_bug_key(db, task.project_id),
              title=title,
              severity=severity, steps=steps + [f"Failing tests: {', '.join(c['name'] for c in failing)}"],
              expected="; ".join(c["expected"] for c in failing), actual=actual, status="open")
    db.add(bug)
    db.flush()
    return bug


def _failure_excerpt(output: str, name: str) -> str:
    match = re.search(rf"^(?:FAIL|ERROR): {re.escape(name)}.*?(?=^(?:FAIL|ERROR): |^-{{20,}}\nRan |\Z)", output, re.S | re.M)
    return policy.tail((match.group(0) if match else output).strip(), 3000)


def run_test(test_run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        test_run = db.get(TestRun, test_run_id)
        run = db.get(WorkflowRun, test_run.workflow_run_id)
        task = db.get(Task, test_run.task_id)
        test_run.status, run.status = "running", "running"
        db.commit()
        try:
            ws = _workspace(db, task)
            previous = db.scalar(select(TestRun).where(TestRun.task_id == task.id, TestRun.id != test_run.id,
                                                       TestRun.status.in_(("passed", "failed")))
                                 .order_by(TestRun.created_at.desc()))
            if previous and previous.test_files:  # retest with the same independent tests
                test_run.retest = True
                test_run.test_files, test_run.test_command, test_run.cases = (previous.test_files, previous.test_command,
                                                                              previous.cases)
                for item in previous.test_files:
                    ws.write_file(item["path"], item["content"])
            else:
                change = db.get(TaskExecution, test_run.execution_id) if test_run.execution_id else None
                from app.llm import reading
                from app.services import agent_work
                output = None
                choice = _choice(db, task, TESTER.key)
                if agent_work.uses_folder(db.get(Project, task.project_id), TESTER.key, choice):
                    # one working session: it writes its qa/ tests and runs them itself
                    output = agent_work.write_tests(db, task, ws, run, _tester_context(db, task, change, ws, False),
                                                    choice)
                if output is None:
                    read_path, read_where = reading.folder_for(db, task, ws)  # the project and its branch, read-only
                    with reading.project_folder(read_path):
                        output, _ = run_agent(db, TESTER, project_id=task.project_id, workflow_run_id=run.id,
                                              user_message=_tester_context(db, task, change, ws)
                                              + (reading.note(read_where) if read_path else ""),
                                              validate=check_tester, choice=choice)
                problems = check_tester(output)
                if problems:
                    raise AgentFailed("tester", "; ".join(problems))
                for change_ in output.files:
                    ws.write_file(change_.path, change_.content)
                test_run.test_files = [{"path": f.path, "content": f.content} for f in output.files]
                test_run.test_command, test_run.cases = output.test_command, [c.model_dump() for c in output.cases]
            test_run.commit_sha = ws.commit(f"{task.key}: QA tests by the Tester") or ws.head()
            db.commit()
            from app.services import stacks
            result = stacks.run(sandbox.current(), ws, test_run.test_command, db.get(Project, task.project_id), task.part)
            test_run.output, test_run.exit_code = result.output, result.exit_code
            test_run.status = "passed" if result.exit_code == 0 else "failed"
        except Exception as exc:  # noqa: BLE001 — any error ends the test run (never left "running")
            if not isinstance(exc, (AgentFailed, repos.RepoError, policy.PolicyError, RuntimeError, OSError)):
                log.exception("Testing %s failed", task.key)
            db.rollback()
            test_run = db.get(TestRun, test_run_id)
            test_run.status, test_run.error = "error", str(exc)
        test_run.finished_at = datetime.now(timezone.utc)
        run = db.get(WorkflowRun, test_run.workflow_run_id)
        run.status, run.current_step = ("succeeded" if test_run.status == "passed" else "failed"), "done"
        db.commit()
        task = db.get(Task, test_run.task_id)
        if test_run.status == "error":
            _move(db, task, "human_review", "tester", f"Testing could not run: {test_run.error}")
        elif test_run.status == "passed":
            for bug in db.scalars(select(Bug).where(Bug.task_id == task.id, Bug.status != "closed")):
                bug.status, bug.verified_by_test_run_id = "closed", test_run.id
            db.commit()
            problem = _move(db, task, "done", "tester", f"{len(test_run.cases)} independent tests passed",
                            evidence={"tests_passed": True, "test_run_id": str(test_run.id),
                                      "report": policy.tail(test_run.output, 1500)})
            if problem:
                _move(db, db.get(Task, task.id), "human_review", "tester", problem)
        else:
            bug = _open_bug(db, task, test_run)
            record_audit(db, actor="tester", action="bug.opened", entity_type="bug", entity_id=bug.id,
                         project_id=task.project_id, after={"key": bug.key, "task": task.key, "severity": bug.severity})
            db.commit()
            note = (f"{bug.key} [{bug.severity}] {bug.title}\nSteps: {' / '.join(bug.steps)}\nExpected: {bug.expected}\n"
                    f"Actual:\n{bug.actual}")
            if _move(db, task, "bug_reported", "tester", note) is None:
                _send_back(db, db.get(Task, task.id), "tester", f"Fix {bug.key}: {bug.title}")


# --- views -------------------------------------------------------------------------------------------

def bug_dict(bug: Bug, task_key: str) -> dict:
    return {"id": bug.id, "key": bug.key, "task": task_key, "title": bug.title, "severity": bug.severity,
            "status": bug.status, "steps": bug.steps, "expected": bug.expected, "actual": bug.actual,
            "test_run_id": bug.test_run_id, "created_at": bug.created_at}


def task_quality(db: Session, task: Task, full: bool = True) -> dict:
    from app.models.agent import AgentRun
    from app.services import provenance
    # (this sprint's round of work only: an earlier sprint's reviews, tests and bugs belong to code that is gone)
    reviews = db.scalars(task_flow.this_cycle(select(TaskReview).where(TaskReview.task_id == task.id),
                                              TaskReview.created_at, db, task).order_by(TaskReview.created_at.desc())).all()
    runs = db.scalars(task_flow.this_cycle(select(TestRun).where(TestRun.task_id == task.id),
                                           TestRun.created_at, db, task).order_by(TestRun.created_at.desc())).all()
    bugs = db.scalars(task_flow.this_cycle(select(Bug).where(Bug.task_id == task.id),
                                           Bug.created_at, db, task).order_by(Bug.created_at.desc())).all()
    by_run = {}
    for wf in {r.workflow_run_id for r in [*reviews, *runs] if r.workflow_run_id}:
        ids = db.scalars(select(AgentRun.id).where(AgentRun.workflow_run_id == wf).order_by(AgentRun.created_at)).all()
        info = provenance.lookup(db, list(ids))
        by_run[wf] = [info[i] for i in ids if i in info]

    def review_view(r):
        who = next((a for a in by_run.get(r.workflow_run_id, []) if a["agent_key"] == r.agent_key), None)
        data = {"id": r.id, "agent_key": r.agent_key, "status": r.status, "summary": r.summary, "findings": r.findings,
                "error": r.error, "created_at": r.created_at, "produced_by": who}
        if full:
            data["evidence"] = r.evidence
        return data

    def run_view(t):
        data = {"id": t.id, "status": t.status, "retest": t.retest, "cases": t.cases, "test_command": t.test_command,
                "exit_code": t.exit_code, "commit": t.commit_sha, "error": t.error, "created_at": t.created_at,
                "files": [f["path"] for f in t.test_files],
                "produced_by": (by_run.get(t.workflow_run_id) or [None])[-1]}
        if full:
            data["output"] = t.output
        return data
    return {"task": task.key, "failed_rounds": failed_rounds(db, task), "max_failed_rounds": settings.qa_max_failed_rounds,
            "reviews": [review_view(r) for r in (reviews if full else
                                                 [x for x in reviews if reviews and x.workflow_run_id == reviews[0].workflow_run_id])],
            "test_runs": [run_view(t) for t in (runs if full else runs[:1])],
            "bugs": [bug_dict(b, task.key) for b in bugs], "open_bugs": sum(b.status == "open" for b in bugs)}


def recover_interrupted() -> int:
    with SessionLocal() as db:
        reviews = db.scalars(select(TaskReview).where(TaskReview.status == "running")).all()
        for review in reviews:
            review.status, review.error = "failed", "Interrupted by a server restart; run the review again"
        tests = db.scalars(select(TestRun).where(TestRun.status.in_(("queued", "running")))).all()
        for test in tests:
            test.status, test.error = "error", "Interrupted by a server restart; run the tests again"
        db.commit()
        return len(reviews) + len(tests)
