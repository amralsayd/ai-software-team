"""The project's shared knowledge: what every agent that plans, writes, reviews or tests code must know, beyond the task
in front of it, kept by the platform (not by any agent's memory) and updated as the work goes on.

    architecture  folders, layers, main classes and where things go
    database      tables, columns, indexes, migrations
    standards     naming, error handling, tests, the technology's conventions
    decisions     what was chosen and why
    pitfalls      what went wrong before and how to avoid it
    contracts     (two or more sub-projects) what one sub-project offers the others: an API, events, a shared format

Levels: a line belongs to the whole project (part None) or to one sub-project (part = its name). While the project
has one sub-project everything is project-wide; when it gets a second (app/services/layout.py), the lines about the
first one's code move to it (on_expand). An agent receives the project's lines, its own sub-project's lines and every
contract, never another sub-project's internals.

Who writes it, and when:
  - a developer returns notes with its change (DevOutput.knowledge); they wait on its execution and are added only
    when the task is **done**, so rejected or unfinished work never becomes project knowledge;
  - a reviewer that requests changes may give a rule for future tasks (ReviewOutput.rule_for_future); it is added as a
    pitfall when the same task is sent back for review a second time (a repeated mistake, not a one-off);
  - the owner adds, edits and deletes any line; existing projects are seeded once from their code (seed()).
The platform adds them one at a time (no conflicts) and writes them to the project folder (AGENTS.md, CLAUDE.md,
.cursor/rules, docs/, .agent/: app/services/project_docs.py).

Who reads what (context()): developers and the Tester get architecture, standards, decisions and pitfalls, plus the
database when the task touches data; reviewers get standards, decisions and pitfalls; analysis and planning agents get
architecture and decisions. Kept short: the newest lines first, within a size limit.
"""
import re
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.backlog import ProjectKnowledge, Task, TaskExecution

SECTIONS = {
    "architecture": "Architecture & structure",
    "database": "Database",
    "standards": "Coding standards",
    "decisions": "Decisions",
    "pitfalls": "Known pitfalls",
    "contracts": "Contracts between sub-projects",
}
ROLES = {
    "developer": ("architecture", "standards", "decisions", "pitfalls", "contracts"),
    "tester": ("architecture", "standards", "pitfalls", "contracts"),
    "reviewer": ("standards", "decisions", "pitfalls", "contracts"),
    "planner": ("architecture", "decisions", "contracts"),
}
MAX_CHARS = 9000  # in an agent's context
MAX_TEXT = 600  # one line
MAX_PER_SECTION = 40
DATA_WORDS = re.compile(r"sqlite|sqflite|database|schema|table|migration|repository|قاعدة|جدول|جداول|مخطط|ترحيل|مستودع",
                        re.I)


def _clean(text: str) -> str:
    return " ".join((text or "").split())[:MAX_TEXT]


def entries(db: Session, project_id) -> list[ProjectKnowledge]:
    return list(db.scalars(select(ProjectKnowledge).where(ProjectKnowledge.project_id == project_id)
                           .order_by(ProjectKnowledge.section, ProjectKnowledge.created_at)))


def _parts(project) -> list[dict]:
    from app.services import code_parts
    return code_parts.parts(project)


def multi(project) -> bool:
    return len(_parts(project)) > 1


def part_of_task(project, task: Task | None) -> str | None:
    """The sub-project a task's knowledge belongs to (None while the project has one)."""
    if task is None or not multi(project):
        return None
    from app.services import code_parts
    return code_parts.part_named(project, task.part)["name"]


def _item(e: ProjectKnowledge) -> dict:
    return {"id": str(e.id), "text": e.text, "source": e.source, "task": e.task_key, "by": e.created_by,
            "part": e.part, "created_at": e.created_at, "updated_at": e.updated_at}


def view(db: Session, project_id) -> dict:
    """{"levels": [the whole project, then each sub-project (when there are two or more)], "sections": the project's}"""
    from app.models.project import Project
    project = db.get(Project, project_id)
    items = entries(db, project_id)
    levels = [{"part": None, "label": "Whole project", "folder": "", "sections": [
        {"key": k, "label": v, "items": [_item(e) for e in items if e.section == k and e.part is None]}
        for k, v in SECTIONS.items() if k != "contracts" or multi(project)]}]
    if multi(project):
        for p in _parts(project):
            levels.append({"part": p["name"], "label": p["name"], "folder": p["folder"], "sections": [
                {"key": k, "label": v, "items": [_item(e) for e in items if e.section == k and e.part == p["name"]]}
                for k, v in SECTIONS.items() if k != "contracts"]})
    return {"multi": multi(project), "levels": levels, "sections": levels[0]["sections"],
            "parts": [p["name"] for p in _parts(project)]}


def add(db: Session, project_id, section: str, text: str, source: str, actor: str, task_key: str | None = None,
        commit: bool = True, part: str | None = None) -> ProjectKnowledge | None:
    if section not in SECTIONS:
        raise HTTPException(status_code=422, detail=f"The section is one of {', '.join(SECTIONS)}")
    text = _clean(text)
    if len(text) < 3:
        return None
    existing = entries(db, project_id)
    if any(e.section == section and e.part == part and e.text.casefold() == text.casefold() for e in existing):
        return None  # already known
    same = [e for e in existing if e.section == section and e.part == part]
    if len(same) >= MAX_PER_SECTION:  # the oldest line written by an agent makes room (the owner's lines stay)
        oldest = next((e for e in same if e.source != "owner"), None)
        if oldest is None:
            raise HTTPException(status_code=409, detail=f"{SECTIONS[section]} is full; remove a line first")
        db.delete(oldest)
    item = ProjectKnowledge(project_id=project_id, section=section, text=text, source=source, task_key=task_key,
                            created_by=actor, part=part)
    db.add(item)
    if commit:
        db.commit()
        _touch(project_id)
    return item


def update(db: Session, item_id: uuid.UUID, project_id, text: str | None, section: str | None, actor: str,
           part: str | None = "unchanged") -> dict:
    item = db.get(ProjectKnowledge, item_id)
    if item is None or item.project_id != project_id:
        raise HTTPException(status_code=404, detail="Not found")
    if section is not None:
        if section not in SECTIONS:
            raise HTTPException(status_code=422, detail=f"The section is one of {', '.join(SECTIONS)}")
        item.section = section
    if text is not None:
        item.text = _clean(text)
    if part != "unchanged":  # moved to another level ("" or None: the whole project)
        from app.models.project import Project
        names = [p["name"] for p in _parts(db.get(Project, project_id))]
        if part and part not in names:
            raise HTTPException(status_code=422, detail=f"No sub-project {part}")
        item.part = part or None
    item.source, item.created_by = "owner", actor  # (edited by the owner: it is theirs now)
    db.commit()
    _touch(project_id)
    return view(db, project_id)


def remove(db: Session, item_id: uuid.UUID, project_id) -> dict:
    item = db.get(ProjectKnowledge, item_id)
    if item is None or item.project_id != project_id:
        raise HTTPException(status_code=404, detail="Not found")
    db.delete(item)
    db.commit()
    _touch(project_id)
    return view(db, project_id)


def _touch(project_id) -> None:
    from app.services import project_docs
    project_docs.touch(project_id)


# --- written by the agents --------------------------------------------------------------------------------------

def on_done(db: Session, task: Task) -> int:
    """The developer's notes of the task's latest successful change join the knowledge (called when it is done)."""
    from app.services import task_flow
    execution = db.scalar(task_flow.this_cycle(
        select(TaskExecution).where(TaskExecution.task_id == task.id, TaskExecution.commit_sha.is_not(None)),
        TaskExecution.created_at, db, task).order_by(TaskExecution.created_at.desc()))
    from app.models.project import Project
    part = part_of_task(db.get(Project, task.project_id), task)
    added = 0
    for note in (execution.knowledge if execution else None) or []:
        section = note.get("section", "")
        if section not in SECTIONS:
            continue
        if add(db, task.project_id, section, note.get("text", ""), execution.agent_key, execution.agent_key,
               task.key, commit=False, part=None if section == "contracts" else part) is not None:
            added += 1
    if added:
        _touch(task.project_id)
    return added


def on_review(db: Session, task: Task, agent_key: str, rule: str | None) -> bool:
    """A reviewer's rule for future tasks becomes a pitfall when it sends the same task back a second time."""
    from app.models.backlog import TaskReview
    from app.services import task_flow
    if not (rule or "").strip():
        return False
    rejected = db.scalars(task_flow.this_cycle(
        select(TaskReview).where(TaskReview.task_id == task.id, TaskReview.agent_key == agent_key,
                                 TaskReview.status == "changes_requested"), TaskReview.created_at, db, task)).all()
    if len(rejected) < 2:
        return False
    from app.models.project import Project
    return add(db, task.project_id, "pitfalls", rule, agent_key, agent_key, task.key, commit=False,
               part=part_of_task(db.get(Project, task.project_id), task)) is not None


def on_expand(db: Session, project, first: str) -> int:
    """The project gets a second sub-project: lines about the first one's code (from its tasks, read from its code,
    its architecture, database and standards) move to it; product-wide decisions and your own lines stay."""
    moved = 0
    for e in entries(db, project.id):
        if e.part is None and e.section != "contracts" and (
                e.task_key or e.source == "seed" or e.section in ("architecture", "database", "standards")):
            e.part = first
            moved += 1
    db.flush()
    _touch(project.id)
    return moved


# --- read by the agents -----------------------------------------------------------------------------------------

def _touches_data(task: Task | None) -> bool:
    if task is None:
        return True
    text = " ".join([task.title or "", task.description or "", *(task.acceptance_criteria or [])])
    return task.type == "backend" or bool(DATA_WORDS.search(text))


def markdown(items: list[ProjectKnowledge], sections, heading: str = "##", label_parts: bool = False) -> str:
    blocks = []
    for key in sections:
        lines = [e for e in items if e.section == key]
        if lines:
            blocks.append(f"{heading} {SECTIONS[key]}\n" + "\n".join(
                f"- {f'[{e.part}] ' if label_parts and e.part else ''}{e.text}" + (f" ({e.task_key})" if e.task_key else "")
                for e in lines))
    return "\n\n".join(blocks)


def context(db: Session, project_id, role: str, task: Task | None = None) -> str:
    """What the agent of this role must know: the whole project's lines, its own sub-project's lines and every
    contract (planners: every sub-project's, labelled), newest lines first within the size limit."""
    from app.models.project import Project
    project = db.get(Project, project_id)
    sections = list(ROLES.get(role, ROLES["developer"]))
    if role in ("developer", "tester") and _touches_data(task):
        sections.insert(1, "database")
    mine = part_of_task(project, task)

    def visible(e: ProjectKnowledge) -> bool:
        return e.part is None or e.section == "contracts" or role == "planner" or e.part == mine
    items = sorted([e for e in entries(db, project_id) if e.section in sections and visible(e)],
                   key=lambda e: e.created_at, reverse=True)
    kept, size = [], 0
    for e in items:
        size += len(e.text) + 8
        if size > MAX_CHARS:
            break
        kept.append(e)
    if not kept:
        return ""
    kept.sort(key=lambda e: e.created_at)
    where = f" (this task is in the {mine} sub-project; [name] marks another sub-project's line)" if mine else ""
    return ("\n# Project knowledge (kept by the platform from earlier tasks and the owner: follow it; it overrides "
            f"habits from other projects){where}\n" + markdown(kept, sections, label_parts=multi(project)) + "\n")


INSTRUCTIONS = ("- knowledge: at most 5 short notes that a later developer of this project must know, only for what "
                "you changed: new folders or main classes and where things go (architecture), tables, columns or "
                "migrations (database), conventions you followed (standards), choices with their reason "
                "(decisions), a trap you hit and how you got past it (pitfalls), and, when the project has several "
                "sub-projects, what yours now offers the others: an endpoint, an event, a shared format (contracts). "
                "Leave it empty if nothing is new.")


# --- seeding an existing project from its code ------------------------------------------------------------------

def seed(db: Session, project, actor: str) -> int:
    """First lines from the code on develop: the folders under lib/ (or src/, app/) and the tables its SQL creates."""
    from app.services import code_parts
    added = 0
    for p in code_parts.parts(project):
        added += _seed_part(db, project, code_parts.code(project, p["name"]), actor, p["name"] if multi(project) else None)
    db.commit()
    _touch(project.id)
    return added


def _seed_part(db: Session, project, code, actor: str, part: str | None) -> int:
    from app.execution import repo as repos
    if not repos.has_commits(code.target):
        return 0
    files = repos.git(["ls-tree", "-r", "--name-only", repos.DEVELOP], code.target, check=False).splitlines()
    added = 0
    roots = [r for r in ("lib", "src", "app", "web") if any(f.startswith(r + "/") for f in files)]
    for root in roots:
        folders = sorted({"/".join(f.split("/")[:-1][:3]) for f in files  # (folders only, at most 3 levels deep)
                          if f.startswith(root + "/") and f.count("/") >= 2 and not repos.is_generated(f)})
        if folders:
            text = f"Code under {root}/ is organised in: " + ", ".join(f + "/" for f in folders[:25])
            added += add(db, project.id, "architecture", text, "seed", actor, commit=False, part=part) is not None
    tables = set()
    for f in files:
        if f.endswith((".dart", ".py", ".sql", ".js", ".ts")) and not repos.is_generated(f):
            body = repos.git(["show", f"{repos.DEVELOP}:{f}"], code.target, check=False)
            tables |= set(re.findall(r"CREATE TABLE(?: IF NOT EXISTS)?\s+[`\"']?(\w+)", body, re.I))
    if tables:
        added += add(db, project.id, "database", "Tables created by the code: " + ", ".join(sorted(tables)), "seed",
                     actor, commit=False, part=part) is not None
    return added
