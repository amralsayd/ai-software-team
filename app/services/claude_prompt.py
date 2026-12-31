"""A prompt for Claude Code: do a task (or a sprint's tasks) yourself, in the real project, with `claude`.

The prompt is saved in the project folder (analysis/prompts/T-n.md or SP-n.md) and comes with the command that opens
the project: `cd <project folder> && claude "Read analysis/prompts/T-n.md and do what it says"`. Claude Code then
works like any project open in an IDE: it reads CLAUDE.md, the analysis and the code itself. Its work is committed
on a branch work/T-n from develop and merged into develop, where the platform's agents and versions pick it up.
"""
import json
import shlex

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.backlog import AcceptanceCriterion, Sprint, Task, TestScenario
from app.models.project import Project
from app.services import code_parts, stacks
from app.services import project_knowledge as knowledge


def _task_section(db: Session, project: Project, task: Task, heading: str = "#") -> list[str]:
    from app.services import task_outputs
    from app.services.reports import build_task_brief
    story = task.story
    part = code_parts.part_named(project, task.part)
    where = f"{part['folder']}/source" if part["folder"] else "source"
    criteria = db.scalars(select(AcceptanceCriterion).where(AcceptanceCriterion.story_id == story.id)
                          .order_by(AcceptanceCriterion.position)).all()
    scenarios = db.scalars(select(TestScenario).where(TestScenario.story_id == story.id).order_by(TestScenario.position)).all()
    deps = task_outputs.for_dependents(db, task)
    run = code_parts.settings_of(project)["run"][part["name"]]
    lines = [f"{heading} {task.key}: {task.title}", "",
             f"- Type: {task.type} · {task.estimate_points} points · status now: {task.status.replace('_', ' ')}",
             f"- Story {story.key}: as {story.as_a}, I want {story.i_want}, so that {story.so_that}.",
             f"- Details: `analysis/tasks/{task.key}.md`, `analysis/stories/{story.key}.md`",
             f"- Code: `{where}/` (its own Git repository)" + (f", the {part['name']} sub-project" if len(code_parts.parts(project)) > 1 else ""),
             "", *([stacks.context(project, task.part).strip(), ""] if stacks.context(project, task.part) else []),
             *([k.strip(), ""] if (k := knowledge.context(db, project.id, "developer", task)) else []),
             f"{heading}# What to do", "", task.description or task.title, "",
             f"{heading}# Acceptance criteria", "", *([f"- {c}" for c in task.acceptance_criteria] or ["- (see the story)"]),
             *[f"- [{c.kind}] {c.text}" for c in criteria], ""]
    if scenarios:
        lines += [f"{heading}# Test scenarios", "",
                  *[f"- {s.title} ({s.type}): {' → '.join(s.steps)}. Expected: {s.expected_result}" for s in scenarios], ""]
    if deps:
        lines += [f"{heading}# What the tasks it depends on produced (build on it)", "",
                  *[line.replace("## ", "- ", 1) if line.startswith("## ") else line
                    for line in task_outputs.context_lines(deps)], ""]
    from app.services.execution import _review_notes
    if notes := _review_notes(db, task):  # sent back by the platform's reviewers or Tester: what to fix
        lines += [f"{heading}# Feedback from review and testing (fix this first)", "", notes, ""]
    brief = build_task_brief(db, task)
    lines += [f"{heading}# Task brief (from the analysis)", "", brief.replace("\n# ", f"\n{heading}## "), ""]
    lines += [f"{heading}# Git", "", "```bash", f"cd {where}", "git switch develop",
              f"git switch -c work/{task.key}      # your branch for this task", "# … implement and test …",
              f'git commit -am "{task.key}: <what you did>"   # (git add new files first)',
              "git switch develop", f"git merge --no-ff work/{task.key}", "```", ""]
    if run.get("test"):
        lines += ["Run the tests with:", "", "```bash", run["test"], "```", ""]
    lines += _report_section(task, run, heading + "#")
    return lines


def _rules(project: Project) -> list[str]:
    return ["# How to work", "",
            "1. Read `CLAUDE.md`, then the task files named below, `docs/HOW-TO-RUN.md`, and the code you need in `source/`.",
            "2. Implement only what is asked, following the acceptance criteria, keeping the project's structure, style "
            "and libraries.",
            "3. Add or update automated tests and run them until they pass.",
            "4. Commit on your branch `work/T-n` from `develop` (each commit message starts with the task key), then "
            "merge it into `develop` with `--no-ff`.",
            "5. Do not commit on `main`, `feature/*` or `sprint/*` (they belong to the platform and are replaced), and "
            "never commit secrets or `.env` files. Do not edit `analysis/` or `docs/`: they are rewritten.",
            "6. At the end, report back to AI Software Team (section \"Report back\" below): it moves the card and the "
            "sprint goes on. Write the report only after your merge into `develop`; if you cannot finish, report "
            "\"blocked\" with the reason.",
            f"Write explanations in {'Arabic' if project.language == 'ar' else 'English'}; code and identifiers in English.", ""]


def _report_section(task: Task, run: dict, heading: str = "##") -> list[str]:
    """What Claude Code writes at the end, so the platform moves the card (app/services/claude_code.py)."""
    example = {"task": task.key, "status": "done", "summary": "<what you changed and why, 2-5 sentences>",
               "files": ["<path>", "..."], "test_command": run.get("test") or "<the command that runs the tests>",
               "tests_passed": True, "commit": "<the merge commit on develop: git rev-parse develop>",
               "known_issues": [], "knowledge": [{"section": "architecture|database|standards|decisions|pitfalls",
                                                  "text": "<one sentence a later developer must know>"}],
               "blocked_reason": ""}
    return [f"{heading} Report back to AI Software Team ({task.key})", "",
            f"After merging `work/{task.key}` into `develop`, write this file in the project folder (the folder "
            f"Claude Code was opened in): `.agent/reports/{task.key}.json`. AI Software Team reads it within seconds, "
            "checks the commit on develop, and moves the card (to code review, or done if the owner chose to trust "
            "your result).", "",
            "```json", json.dumps(example, ensure_ascii=False, indent=2), "```", "",
            "- `status`: `done`, or `blocked` with `blocked_reason` (then the card goes to human review).",
            "- `tests_passed`: true only if you ran the tests and they passed.",
            "- `knowledge`: at most 5 notes, only what a later developer must know (or an empty list).",
            "- Write only this file outside `source/`; do not edit `analysis/`, `docs/` or the other `.agent/` files.", ""]


def _command(project: Project, name: str) -> dict:
    from app.services import project_files
    from app.services.versions import project_folder
    folder = project_folder(project)
    host = project_files.host_path(folder) if project_files.enabled() else None
    shown = host or str(folder)
    ask = f"Read analysis/prompts/{name}.md and do what it says"
    repos = [f"{shown}/{p['folder']}/source" if p["folder"] else f"{shown}/source" for p in code_parts.parts(project)]
    return {"folder": shown, "file": f"analysis/prompts/{name}.md",
            "command": f"cd {shlex.quote(shown)} && claude {shlex.quote(ask)}",
            "trust": " && ".join(f"git config --global --add safe.directory {shlex.quote(r)}" for r in repos)}


def _save(project: Project, name: str, text: str) -> bool:
    from app.services import project_files
    from app.services.versions import project_folder
    try:
        project_files._write(project_folder(project) / "analysis" / "prompts" / f"{name}.md", text)
        return True
    except OSError:
        return False


def for_task(db: Session, task: Task) -> dict:
    project = db.get(Project, task.project_id)
    text = "\n".join([f"# Task {task.key} of {project.name}", "",
                      f"You are working in the project folder of **{project.name}** (open in Claude Code). "
                      "Do this task as a developer of the project would.", "", *_rules(project),
                      *_task_section(db, project, task, "##")])
    name = task.key
    return {"key": task.key, "prompt": text, "saved": _save(project, name, text), **_command(project, name)}


def for_sprint(db: Session, sprint: Sprint) -> dict:
    from app.services.sprint_run import order
    project = db.get(Project, sprint.project_id)
    tasks = [t for t in order(db, list(db.scalars(select(Task).where(Task.sprint_id == sprint.id))))
             if t.status not in ("done", "cancelled")]
    sections = []
    for task in tasks:
        sections += _task_section(db, project, task, "##")
    text = "\n".join([f"# Sprint {sprint.key} of {project.name}: {sprint.name}", "",
                      f"Goal: {sprint.goal or '–'}", "",
                      f"Do these {len(tasks)} tasks one at a time, in this order (each builds on the ones before): "
                      f"{', '.join(t.key for t in tasks) or 'none left'}. Each task gets its own branch work/T-n from "
                      "develop and is merged into develop before the next starts.", "", *_rules(project), *sections])
    return {"key": sprint.key, "tasks": [t.key for t in tasks], "prompt": text, "saved": _save(project, sprint.key, text),
            **_command(project, sprint.key)}
