"""The project folder as a project you open in an IDE: what the platform knows about the project, as files next to
its code.

    <project folder>/
        CLAUDE.md           what the project is and where everything is (Claude Code reads it, also from source/)
        AGENTS.md           the same, for other agent tools (Codex, Cursor, ...); .cursor/rules/project.mdc for Cursor
        docs/architecture.md, database-schema.md, coding-standards.md     the project knowledge (app/services/project_knowledge.py)
        .agent/             decisions.md, pitfalls.md, current-sprint.md, task-handoffs/T-n.md (what each done task left)
        analysis/           the backlog as Markdown, with statuses: BACKLOG.md, requirements/R-n.md,
                            epics/<key>.md, stories/<key>.md, tasks/T-n.md, sprints/SP-n.md;
                            runs/ holds every agent run (inputs, outputs, reports)
        docs/               what was delivered: HOW-TO-RUN.md, releases/vN.md, tasks/T-n.md (done tasks)
        source/             the code: the Git repositories (see project_repo)
        releases/vN/        the files of each version

The database stays the source of truth: these files are rewritten from it (shortly after a change) and editing them
changes nothing in the platform. Changes to source/ do count: it is the code.
"""
import logging
import re
import threading
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal

log = logging.getLogger(__name__)
RUN_FOLDERS = ("idea-analysis", "requirements", "delivery-plans", "tasks")
_timers: dict[str, threading.Timer] = {}
_timers_lock = threading.Lock()
DELAY_SECONDS = 2.0


# --- the layout ---------------------------------------------------------------------------------------------------

def ensure_layout(base: Path) -> None:
    """Folders made before this layout: workspace/ becomes source/ (worktrees follow), run folders go to analysis/runs/."""
    try:
        old, new = base / "workspace", base / "source"
        if old.is_dir() and not new.exists():
            old.rename(new)
            for gitfile in base.glob(".worktrees/*/*/*/.git"):  # worktrees point at the repository by absolute path
                text = gitfile.read_text()
                if f"{old}/" in text:
                    gitfile.write_text(text.replace(f"{old}/", f"{new}/", 1))
        runs = base / "analysis" / "runs"
        for name in RUN_FOLDERS:
            folder = base / name
            if folder.is_dir() and not (runs / name).exists():
                runs.mkdir(parents=True, exist_ok=True)
                folder.rename(runs / name)
    except OSError:
        log.exception("Could not move %s to the new layout", base)


# --- writing --------------------------------------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^\w-]+", "-", text or "", flags=re.UNICODE).strip("-")[:50]


def _status(value: str | None) -> str:
    return (value or "–").replace("_", " ")


def _table(header: list[str], rows: list[list[str]]) -> str:
    def cell(value) -> str:
        return str(value if value not in (None, "") else "–").replace("|", "\\|").replace("\n", " ")
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header),
                      *["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]])


def write(db: Session, project, base: Path, write_file) -> None:
    """analysis/, docs/ and CLAUDE.md of the project. write_file(path, text) writes only what changed."""
    from app.services import code_parts, layout
    layout.migrate_older_layout(base, [p["folder"] for p in code_parts.parts(project) if p["folder"]])
    from app.models.backlog import (AcceptanceCriterion, Bug, Feature, ProjectVersion, Sprint, Task, TaskDependency,
                                    TaskExecution, TaskReview, TestScenario, UserStory)
    from app.models.project import Requirement
    from app.services import code_parts
    pid = project.id
    requirements = db.scalars(select(Requirement).where(Requirement.project_id == pid).order_by(Requirement.created_at)).all()
    epics = db.scalars(select(Feature).where(Feature.project_id == pid).order_by(Feature.key)).all()
    stories = db.scalars(select(UserStory).where(UserStory.project_id == pid)).all()
    tasks = db.scalars(select(Task).where(Task.project_id == pid)).all()
    sprints = db.scalars(select(Sprint).where(Sprint.project_id == pid).order_by(Sprint.created_at)).all()
    versions = db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == pid).order_by(ProjectVersion.number)).all()
    num = lambda key: int(re.sub(r"\D", "", key) or 0)  # noqa: E731
    tasks.sort(key=lambda t: num(t.key))
    stories.sort(key=lambda s: num(s.key))
    sprint_key = {s.id: s.key for s in sprints}
    req_key = {r.id: r.key for r in requirements}
    task_key = {t.id: t.key for t in tasks}
    deps: dict = {}
    for d in db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_([t.id for t in tasks] or [None]))):
        deps.setdefault(d.task_id, []).append(task_key.get(d.depends_on_id, "?"))
    released = {k: v.name for v in versions if v.status == "ready" for k in v.task_keys}
    several = len(code_parts.parts(project)) > 1
    a, d = base / "analysis", base / "docs"

    # requirements
    for r in requirements:
        mine = [e for e in epics if e.requirement_id == r.id]
        write_file(a / "requirements" / f"{r.key}.md", "\n".join([
            f"# {r.key}: {r.title}", "", f"- Status: **{_status(r.status)}** · analysis: {_status(r.analysis_status)}",
            f"- Priority: {r.priority}", "", "## Description", "", r.description or "", "",
            "## Epics", "", *([f"- [{e.key}](../epics/{e.key}.md) {e.title} ({_status(e.status)})" for e in mine] or ["None yet."]), ""]))
    # epics
    for e in epics:
        mine = sorted([s for s in stories if s.feature_id == e.id], key=lambda s: num(s.key))
        write_file(a / "epics" / f"{e.key}.md", "\n".join([
            f"# {e.key}: {e.title}", "", f"- Status: **{_status(e.status)}** · priority: {e.priority}",
            f"- Requirement: [{req_key.get(e.requirement_id, '–')}](../requirements/{req_key.get(e.requirement_id, '')}.md)", "",
            e.description or "", "", *(["## Business value", "", e.business_value, ""] if e.business_value else []),
            "## Stories", "", _table(["Story", "Title", "Status", "Tasks"], [
                [f"[{s.key}](../stories/{s.key}.md)", s.title, _status(s.status), ", ".join(t.key for t in tasks if t.story_id == s.id)]
                for s in mine]), ""]))
    # stories
    for s in stories:
        criteria = db.scalars(select(AcceptanceCriterion).where(AcceptanceCriterion.story_id == s.id)
                              .order_by(AcceptanceCriterion.position)).all()
        scenarios = db.scalars(select(TestScenario).where(TestScenario.story_id == s.id).order_by(TestScenario.position)).all()
        mine = [t for t in tasks if t.story_id == s.id]
        epic = next((e for e in epics if e.id == s.feature_id), None)
        write_file(a / "stories" / f"{s.key}.md", "\n".join([
            f"# {s.key}: {s.title}", "", f"- Status: **{_status(s.status)}** · priority: {s.priority}",
            f"- Epic: [{epic.key}](../epics/{epic.key}.md) {epic.title}" if epic else "- Epic: –", "",
            f"As **{s.as_a}**, I want **{s.i_want}**, so that **{s.so_that}**.", "",
            "## Acceptance criteria", "", *([f"- [{c.kind}] {c.text}" for c in criteria] or ["None."]), "",
            "## Test scenarios", "", *([f"- **{c.title}** ({c.type}): {' → '.join(c.steps)}. Expected: {c.expected_result}"
                                        for c in scenarios] or ["None."]), "",
            "## Tasks", "", _table(["Task", "Title", "Type", "Status", "Sprint"], [
                [f"[{t.key}](../tasks/{t.key}.md)", t.title, t.type, _status(t.status), sprint_key.get(t.sprint_id)] for t in mine]), ""]))
    # tasks
    for t in tasks:
        story = next((s for s in stories if s.id == t.story_id), None)
        part = code_parts.part_named(project, t.part)
        execution = db.scalar(select(TaskExecution).where(TaskExecution.task_id == t.id, TaskExecution.commit_sha.is_not(None))
                              .order_by(TaskExecution.created_at.desc()))
        reviews = db.scalars(select(TaskReview).where(TaskReview.task_id == t.id).order_by(TaskReview.created_at.desc())).all()
        bugs = db.scalars(select(Bug).where(Bug.task_id == t.id)).all()
        lines = [f"# {t.key}: {t.title}", "",
                 f"- Status: **{_status(t.status)}** · type: {t.type} · {t.estimate_points} points",
                 f"- Story: [{story.key}](../stories/{story.key}.md) {story.title}" if story else "- Story: –",
                 f"- Sprint: {sprint_key.get(t.sprint_id) or '–'} · version: {released.get(t.key) or 'none yet'}",
                 f"- Depends on: {', '.join(f'[{k}]({k}.md)' for k in deps.get(t.id, [])) or 'nothing'}",
                 f"- Code: `{part['folder'] + '/source/' if part['folder'] else 'source/'}` · branch `feature/{t.key}`"
                 + (f" · sub-project {part['name']}" if several else ""), "",
                 "## Description", "", t.description or "", "",
                 "## Acceptance criteria", "", *([f"- {x}" for x in t.acceptance_criteria] or ["See the story."]), ""]
        if t.status_reason:
            lines += ["## Latest note", "", t.status_reason, ""]
        if execution:
            lines += ["## Development", "", f"- Commit `{(execution.commit_sha or '')[:12]}` by {execution.agent_key}, "
                      f"tests {'passed' if execution.tests_passed else 'failed'}",
                      f"- Changed: {', '.join(f'`{p}`' for p in execution.changed_files) or '–'}", "", execution.summary or "", ""]
        if reviews:
            lines += ["## Reviews", "", *[f"- {r.agent_key}: {_status(r.status)}. {r.summary}" for r in reviews[:4]], ""]
        if bugs:
            lines += ["## Bugs", "", *[f"- {b.key} ({b.severity}, {_status(b.status)}): {b.title}" for b in bugs], ""]
        write_file(a / "tasks" / f"{t.key}.md", "\n".join(lines))
        if t.status == "done":  # what was delivered
            write_file(d / "tasks" / f"{t.key}.md", "\n".join([
                f"# {t.key}: {t.title} (delivered)", "",
                f"- Story: {story.key} {story.title}" if story else "", f"- Sprint: {sprint_key.get(t.sprint_id) or '–'} · "
                f"version: {released.get(t.key) or 'not released yet'}",
                f"- Commit: `{execution.commit_sha}` on `feature/{t.key}`" if execution else "- Done without a code change", "",
                "## What was done", "", (execution.summary if execution else t.status_reason) or "", "",
                "## Files", "", *([f"- `{p}`" for p in execution.changed_files] if execution else ["–"]), "",
                *(["## Known issues", "", *[f"- {k}" for k in execution.known_issues], ""] if execution and execution.known_issues else []),
                f"See also [the task](../../analysis/tasks/{t.key}.md).", ""]))
    # sprints
    for sp in sprints:
        mine = [t for t in tasks if t.sprint_id == sp.id]
        write_file(a / "sprints" / f"{sp.key}.md", "\n".join([
            f"# {sp.key}: {sp.name}", "", f"- Status: **{_status(sp.status)}** · capacity {sp.capacity_points} points · "
            f"{sum(t.estimate_points for t in mine)} planned · {sum(1 for t in mine if t.status == 'done')}/{len(mine)} done",
            f"- Branch: `sprint/{sp.key}`", "", "## Goal", "", sp.goal or "", "",
            "## Tasks", "", _table(["Task", "Title", "Type", "Status", "Points"], [
                [f"[{t.key}](../tasks/{t.key}.md)", t.title, t.type, _status(t.status), t.estimate_points] for t in mine]), ""]))
    # the backlog overview
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    overview = [f"# {project.name}: backlog", "", "Written by AI Software Team from its database; editing it changes nothing "
                "there. Statuses as of the last change.", "",
                "**Tasks:** " + (" · ".join(f"{_status(k)} {v}" for k, v in sorted(counts.items())) or "none yet"), ""]
    for e in epics:
        overview += [f"## [{e.key}](epics/{e.key}.md) {e.title} — {_status(e.status)}", ""]
        for s in sorted([s for s in stories if s.feature_id == e.id], key=lambda s: num(s.key)):
            overview.append(f"- [{s.key}](stories/{s.key}.md) {s.title} — {_status(s.status)}")
            overview += [f"  - [{t.key}](tasks/{t.key}.md) {t.title} — **{_status(t.status)}**"
                         + (f" ({sprint_key[t.sprint_id]})" if t.sprint_id in sprint_key else "")
                         for t in tasks if t.story_id == s.id]
        overview.append("")
    if requirements:
        overview += ["## Requirements", "", *[f"- [{r.key}](requirements/{r.key}.md) {r.title} — {_status(r.status)}"
                                              for r in requirements], ""]
    if sprints:
        overview += ["## Sprints", "", *[f"- [{s.key}](sprints/{s.key}.md) {s.name} — {_status(s.status)}" for s in sprints], ""]
    write_file(a / "BACKLOG.md", "\n".join(overview))
    # docs: how to run, releases
    guides = [code_parts.run_markdown(project, p["name"]) for p in code_parts.parts(project)]
    guides = [g for g in guides if g]
    write_file(d / "HOW-TO-RUN.md", "\n\n".join(guides) if guides else
               f"# How to run {project.name}\n\nNot written yet: fill it in the Code & run tab of AI Software Team.\n")
    for v in versions:
        if v.status != "ready":
            continue
        write_file(d / "releases" / f"{v.tag or v.name}.md", "\n".join([
            f"# {project.name} {v.name}", "", f"- Made {v.created_at:%Y-%m-%d %H:%M} by {v.created_by}"
            + (f" · commit `{v.commit_sha[:12]}` · tag `{v.tag}`" if v.commit_sha else ""),
            f"- Files: `releases/{v.tag or v.name}/`", "", *(["## Notes", "", v.notes, ""] if v.notes else []),
            "## Tasks in this version", "", *[f"- [{k}](../tasks/{k}.md) {next((t.title for t in tasks if t.key == k), '')}"
                                              for k in v.task_keys], ""]))
    guide = claude_md(project, base, epics, tasks, db)
    write_file(base / "CLAUDE.md", guide)
    write_file(base / "AGENTS.md", guide)
    write_file(base / ".cursor" / "rules" / "project.mdc",
               f"---\ndescription: {project.name}: the project's context, kept by AI Software Team\nalwaysApply: true\n---\n\n"
               + guide)
    _knowledge_files(db, project, base, write_file, tasks, sprints)


KNOWN_SECTIONS = ["architecture", "database", "standards", "decisions", "pitfalls"]
NOTE = "_Kept by AI Software Team: edit it in the platform (Code & run → Project knowledge); changes here are replaced._\n\n"


def _cursor_rule(name: str, guide: str) -> str:
    return f"---\ndescription: {name}: the context, kept by AI Software Team\nalwaysApply: true\n---\n\n" + guide


def _requirements_md(db: Session, project, tasks, part: str | None = None) -> str:
    """The requirements with their status (and, for a sub-project, only the stories and tasks that are its own)."""
    from app.models.backlog import Feature
    from app.models.project import Requirement
    from app.services import code_parts
    reqs = db.scalars(select(Requirement).where(Requirement.project_id == project.id).order_by(Requirement.created_at)).all()
    features = {f.id: f for f in db.scalars(select(Feature).where(Feature.project_id == project.id))}
    mine = [t for t in tasks if t.status != "cancelled"
            and (part is None or code_parts.part_named(project, t.part)["name"] == part)]
    by_req: dict = {}
    for t in mine:
        f = features.get(t.story.feature_id) if t.story else None
        if f is not None:
            by_req.setdefault(f.requirement_id, []).append(t)
    title = f"{project.name} · {part}: requirements" if part else f"{project.name}: requirements"
    lines = [f"# {title}", "", NOTE.strip(), ""]
    for r in reqs:
        ts = by_req.get(r.id, [])
        if part and not ts:
            continue
        lines += [f"## {r.key}: {r.title}", "", f"Priority {r.priority} · analysis: {_status(r.analysis_status)}"
                  + (f" · {sum(t.status == 'done' for t in ts)}/{len(ts)} tasks done" if ts else ""), ""]
        lines += [f"- {t.key} ({_status(t.status)}): {t.title}" for t in sorted(ts, key=lambda t: int(t.key.split('-')[1]))]
        lines.append("")
    return "\n".join(lines)


def _context_md(project, part: dict | None = None) -> str:
    """What the project (or one sub-project) is: idea, brief, technology, the map of sub-projects."""
    from app.services import code_parts, stacks
    b = project.brief or {}
    if part:
        stack = stacks.context(project, part["name"])
        lines = [f"# {project.name} · sub-project {part['name']}", "", part["description"] or "", "",
                 f"Code: `{part['folder']}/source/` (its own Git repository). The whole project: `../CLAUDE.md`.", "",
                 stack.strip() if stack else "Technology: not chosen.", ""]
        return "\n".join(lines)
    lines = [f"# {project.name}: project context", "", (project.description or "").strip(), ""]
    for label, key in (("Problem", "problem"), ("Target users", "target_users"), ("Constraints", "constraints")):
        if b.get(key):
            lines += [f"**{label}:** {b[key]}", ""]
    if b.get("goals"):
        lines += ["**Goals**", "", *[f"- {g}" for g in b["goals"]], ""]
    parts = code_parts.parts(project)
    if len(parts) > 1:
        lines += ["## Sub-projects", "", *[f"- **{p['name']}** (`{p['folder']}/`): {p['description'] or '–'}" for p in parts], ""]
    tech = stacks.project_context(project)
    if tech:
        lines += [tech.replace("# Technology", "## Technology", 1).replace("\n## ", "\n### "), ""]
    return "\n".join(lines)


def _handoff(db: Session, t) -> str:
    from app.models.backlog import TaskExecution
    dev = (t.outputs or {}).get("development") or {}
    execution = db.scalar(select(TaskExecution).where(TaskExecution.task_id == t.id, TaskExecution.status == "succeeded")
                          .order_by(TaskExecution.created_at.desc()))
    lines = [f"# Hand-off from {t.key}: {t.title}", "", dev.get("summary") or (execution.summary if execution else "") or "–", ""]
    changed = dev.get("changed_files") or (execution.changed_files if execution else [])
    if changed:
        lines += ["## Files", "", *[f"- `{f}`" for f in changed[:60]], ""]
    issues = dev.get("known_issues") or (execution.known_issues if execution else [])
    if issues:
        lines += ["## Known issues", "", *[f"- {i}" for i in issues], ""]
    if execution and execution.knowledge:
        lines += ["## Notes for later tasks", "", *[f"- [{n.get('section')}] {n.get('text')}" for n in execution.knowledge], ""]
    return "\n".join(lines)


def _sprint_md(active, tasks, title_suffix: str = "") -> str:
    return "\n".join([f"# Current sprint {active.key}: {active.name}{title_suffix}", "", f"Goal: {active.goal or '–'}", "",
                      "| Task | Title | Status |", "|---|---|---|",
                      *[f"| {t.key} | {t.title} | {t.status.replace('_', ' ')} |"
                        for t in sorted(tasks, key=lambda t: int(t.key.split('-')[1]))], ""])


def _knowledge_files(db: Session, project, base: Path, write_file, tasks, sprints) -> None:
    """The project knowledge, context, requirements, sprint and hand-offs as files, for people and any agent tool:
    at the root for the whole project, and (two or more sub-projects) in each sub-project's folder for that one."""
    import shutil
    from app.services import code_parts, stacks
    from app.services import project_knowledge as knowledge
    items = knowledge.entries(db, project.id)
    parts = code_parts.parts(project)
    several = len(parts) > 1
    active = next((s for s in reversed(sprints) if s.status in ("active", "approved")), None)

    def level_files(folder: Path, level_items, title: str, technology: str, with_contracts: bool) -> None:
        files = {folder / "docs" / "architecture.md": ("Architecture", ["architecture"]),
                 folder / "docs" / "database-schema.md": ("Database", ["database"]),
                 folder / "docs" / "coding-standards.md": ("Coding standards", ["standards"]),
                 folder / ".agent" / "decisions.md": ("Decisions", ["decisions"]),
                 folder / ".agent" / "pitfalls.md": ("Known pitfalls", ["pitfalls"])}
        if with_contracts:
            files[folder / "docs" / "contracts.md"] = ("Contracts between sub-projects", ["contracts"])
        for path, (name, sections) in files.items():
            body = knowledge.markdown(level_items, sections, "##") or "_Nothing yet: the agents add to it as tasks are done._"
            if sections == ["standards"] and technology:
                body += "\n\n" + technology.replace("# Technology", "## Technology", 1).replace("\n## ", "\n### ")
            write_file(path, f"# {title}: {name}\n\n{NOTE}{body}\n")

    # the whole project (the root)
    root_items = [e for e in items if e.part is None] if several else items
    level_files(base, root_items, project.name, "" if several else stacks.project_context(project), several)
    write_file(base / "docs" / "requirements.md", _requirements_md(db, project, tasks))
    write_file(base / ".agent" / "project-context.md", _context_md(project))
    if active:
        write_file(base / ".agent" / "current-sprint.md", _sprint_md(active, [t for t in tasks if t.sprint_id == active.id]))
    done = [t for t in tasks if t.status == "done"]
    if not several:
        for t in done:
            write_file(base / ".agent" / "task-handoffs" / f"{t.key}.md", _handoff(db, t))
        return
    shutil.rmtree(base / ".agent" / "task-handoffs", ignore_errors=True)  # (each sub-project has its own now)
    # each sub-project, in its own folder
    for p in parts:
        folder = base / p["folder"]
        mine = [t for t in tasks if code_parts.part_named(project, t.part)["name"] == p["name"]]
        part_items = [e for e in items if e.part == p["name"]]
        title = f"{project.name} · {p['name']}"
        level_files(folder, part_items, title, stacks.context(project, p["name"]), False)
        write_file(folder / "docs" / "requirements.md", _requirements_md(db, project, tasks, p["name"]))
        write_file(folder / ".agent" / "project-context.md", _context_md(project, p))
        if active:
            write_file(folder / ".agent" / "current-sprint.md",
                       _sprint_md(active, [t for t in mine if t.sprint_id == active.id], f" · {p['name']}"))
        for t in mine:
            if t.status == "done":
                write_file(folder / ".agent" / "task-handoffs" / f"{t.key}.md", _handoff(db, t))
        guide = part_md(project, p, part_items, [e for e in items if e.section == "contracts"], mine)
        write_file(folder / "CLAUDE.md", guide)
        write_file(folder / "AGENTS.md", guide)
        write_file(folder / ".cursor" / "rules" / "project.mdc", _cursor_rule(title, guide))


def part_md(project, part: dict, part_items, contracts, tasks) -> str:
    """CLAUDE.md / AGENTS.md of one sub-project (expanded layout); the tools also read the project's, one folder up."""
    from app.services import code_parts, stacks
    from app.services import project_knowledge as knowledge
    open_tasks = [t for t in tasks if t.status not in ("done", "cancelled", "draft", "backlog")]
    lines = [f"# {project.name} · {part['name']}", "", part["description"] or "", "",
             f"This is one sub-project of **{project.name}** (the whole project's context: `../CLAUDE.md`, `../docs/`,",
             "`../.agent/`). Managed by AI Software Team: the files here are rewritten from its database; the code in",
             "`source/` is the real sub-project, its own Git repository.", "",
             "## Where things are", "",
             "- `source/`: the code (Git: `develop` latest, `main` released, tags per version).",
             "- `docs/requirements.md`: its stories and tasks; `docs/architecture.md`, `docs/database-schema.md`,",
             "  `docs/coding-standards.md`; `.agent/decisions.md`, `.agent/pitfalls.md`, `.agent/current-sprint.md`,",
             "  `.agent/task-handoffs/T-n.md`.", "- `../docs/contracts.md`: what the sub-projects offer each other.", ""]
    stack = stacks.context(project, part["name"])
    if stack:
        lines += [stack.strip().replace("# Technology", "## Technology", 1), ""]
    known = knowledge.markdown(part_items, KNOWN_SECTIONS, "###")
    if known:
        lines += ["## Knowledge of this sub-project (follow it)", "", known, ""]
    if contracts:
        lines += ["## Contracts between sub-projects", "", knowledge.markdown(contracts, ["contracts"], "###", True), ""]
    if open_tasks:
        lines += ["## Tasks in progress or ready", "", *[f"- {t.key} ({t.status.replace('_', ' ')}): {t.title}"
                                                        for t in open_tasks[:40]], ""]
    run = code_parts.run_markdown(project, part["name"])
    if run:
        lines += ["## How to run", "", run.split("\n", 2)[-1], ""]
    return "\n".join(lines)


def claude_md(project, base: Path, epics, tasks, db: Session | None = None) -> str:
    from app.services import code_parts
    parts = code_parts.parts(project)
    open_tasks = [t for t in tasks if t.status not in ("done", "cancelled", "draft", "backlog")]
    lines = [f"# {project.name}", "",
             (project.description or "").strip(), "",
             "This folder is managed by AI Software Team. The analysis and docs below are written from its database",
             "(do not edit them: they are rewritten); the code in source/ is the real project.", "",
             "## Where things are", "",
             "- `analysis/BACKLOG.md`: epics → stories → tasks with their status; details in `analysis/epics/`,",
             "  `analysis/stories/` (acceptance criteria, test scenarios) and `analysis/tasks/T-n.md`.",
             "- `analysis/requirements/`, `analysis/sprints/`; `analysis/runs/`: every agent run (inputs, outputs, reports).",
             "- `docs/HOW-TO-RUN.md`: how to install, run and test; `docs/releases/`, `docs/tasks/`: what was delivered.",
             "- `docs/requirements.md`, `docs/architecture.md`, `docs/database-schema.md`, `docs/coding-standards.md`,",
             "  `.agent/project-context.md`, `.agent/decisions.md`, `.agent/pitfalls.md`: the project knowledge;",
             "  `.agent/current-sprint.md`" + ("; `docs/contracts.md`: what the sub-projects offer each other." if len(parts) > 1
                                              else "; `.agent/task-handoffs/T-n.md`."),
             "- `source/`: the code, a Git repository." if len(parts) == 1 else
             "- One folder per sub-project, each with its code in `source/` (its own Git repository) and its own"
             " CLAUDE.md, docs/ and .agent/:"]
    if len(parts) > 1:
        lines += [f"  - `{p['folder']}/`: {p['name']}" + (f" — {p['description']}" if p["description"] else "") for p in parts]
    from app.services import stacks
    technology = stacks.project_context(project)
    if technology:
        lines += ["", technology.replace("# Technology", "## Technology", 1).replace("\n## ", "\n### ")]
    lines += ["", "## Git workflow", "",
              "- `develop` is the latest development; `main` is the released code; a tag `vN` marks each version.",
              "- Work on a task in its own branch from `develop`; start every commit message with the task key, e.g.",
              "  `T-12: Add the price history endpoint`. When the tests pass, merge it into `develop` (`--no-ff`).",
              "- Branches `feature/T-n` and `sprint/SP-n` belong to the platform's agents: do not commit on them.",
              "- Never commit secrets or `.env` files.", ""]
    if db is not None:
        from app.services import project_knowledge as knowledge
        items = knowledge.entries(db, project.id)
        if len(parts) > 1:  # (each sub-project's own lines are in its folder's CLAUDE.md)
            items = [e for e in items if e.part is None]
        known = knowledge.markdown(items, [*KNOWN_SECTIONS, "contracts"], "###")
        if known:
            lines += ["## Project knowledge (follow it)", "", known, ""]
    if open_tasks:
        lines += ["## Tasks in progress or ready", "",
                  *[f"- {t.key} ({t.status.replace('_', ' ')}): {t.title} — `analysis/tasks/{t.key}.md`" for t in open_tasks[:40]], ""]
    run = [code_parts.run_markdown(project, p["name"]) for p in parts]
    if any(run):
        lines += ["## How to run", "", "See `docs/HOW-TO-RUN.md`.", ""]
    return "\n".join(lines)


# --- when to write ------------------------------------------------------------------------------------------------

def touch(project_id) -> None:
    """Rewrite the project's folder shortly (changes close together are written once)."""
    from app.services import project_files
    if not project_files.enabled():
        return
    key = str(project_id)
    with _timers_lock:
        old = _timers.get(key)
        if old is not None:
            old.cancel()
        timer = threading.Timer(DELAY_SECONDS, _write_now, args=(project_id,))
        timer.daemon = True
        _timers[key] = timer
        timer.start()


def cancel_pending() -> None:
    with _timers_lock:
        for timer in _timers.values():
            timer.cancel()
        _timers.clear()


def _write_now(project_id) -> None:
    from app.models.project import Project
    from app.services import project_files
    with _timers_lock:
        _timers.pop(str(project_id), None)
    try:
        with SessionLocal() as db:
            project = db.get(Project, project_id)
            if project is not None:
                base = project_files.project_dir(project)
                write(db, project, base, project_files._write)
    except Exception:  # noqa: BLE001
        log.exception("Could not write the analysis and docs of %s", project_id)
