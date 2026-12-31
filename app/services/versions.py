"""Versions of a project: the previous version plus the chosen done tasks, as real code in Git.

A version starts from the base branch (the previous version). Each chosen task's change is the merge commit that
brought it into its sprint branch ("Merge T-n into sprint/SP-n"); those changes are applied in dependency order on a
version branch, the base branch moves to it, and it is tagged vN. The next sprint branches from the new base, so it
builds on this version.

The project folder holds the code as files:
    <project folder>/workspace       the project's Git repository (main at the latest version, feature/T-n and
                                     sprint/SP-n branches, vN tags): see project_repo
    <project folder>/releases/vN     the files of each version
(the project folder is the project files folder when it is enabled, else .project-versions/<project> in the
workspace).

Choosing: whole sprints, epics, stories or single tasks; only done tasks not in an earlier version are taken, and a
task's unreleased dependencies are added (its code needs theirs).
"""
import logging
import shutil
import subprocess
import tarfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.execution import repo as repos
from app.models.backlog import Feature, ProjectVersion, Sprint, Task, TaskDependency, UserStory
from app.models.project import Project
from app.services.audit import record_audit
from app.services.workspace import workspace_root

log = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="version")


# --- where the code lives --------------------------------------------------------------------------------------

def project_folder(project: Project) -> Path:
    from app.services import project_files
    if project_files.enabled():
        return project_files.project_dir(project)
    base = workspace_root() / ".project-versions" / str(project.id)
    from app.services import project_docs
    project_docs.ensure_layout(base)
    return base


def folders(project: Project) -> dict:
    from app.services import code_parts, project_files
    base = project_folder(project)
    shown = project_files.host_path(base) if project_files.enabled() else None
    return {"folder": str(base), "host_folder": shown, "workspace": str(base / "source"),
            "releases": str(base / "releases"), "repository": str(code_parts.code(project).repo),
            "mode": code_parts.settings_of(project)["mode"]}


# --- choosing ---------------------------------------------------------------------------------------------------

def released_keys(db: Session, project_id: uuid.UUID) -> set[str]:
    """Tasks in a version, unless a person reopened the task after that version (its new work is not released)."""
    from sqlalchemy import func
    from app.models.backlog import TaskEvent
    reopened = dict(db.execute(select(Task.key, func.max(TaskEvent.created_at)).join(TaskEvent, TaskEvent.task_id == Task.id)
                               .where(Task.project_id == project_id, TaskEvent.from_status == "done")
                               .group_by(Task.key)).all())
    return {k for v in db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project_id,
                                                                 ProjectVersion.status == "ready"))
            for k in v.task_keys if k not in reopened or v.created_at > reopened[k]}


def releasable(db: Session, project_id: uuid.UUID) -> list[Task]:
    """Done tasks that are in no version yet."""
    done = released_keys(db, project_id)
    return [t for t in db.scalars(select(Task).where(Task.project_id == project_id, Task.status == "done"))
            if t.key not in done]


def _order(db: Session, tasks: list[Task]) -> list[Task]:
    ids = {t.id for t in tasks}
    deps = {t.id: {d for d in db.scalars(select(TaskDependency.depends_on_id).where(TaskDependency.task_id == t.id))
                   if d in ids} for t in tasks}
    result, placed, pending = [], set(), sorted(tasks, key=lambda t: int(t.key.split("-")[1]))
    while pending:
        ready = [t for t in pending if deps[t.id] <= placed] or pending[:1]
        result.append(ready[0])
        placed.add(ready[0].id)
        pending.remove(ready[0])
    return result


def select_tasks(db: Session, project_id: uuid.UUID, sprint_keys: list[str], epic_keys: list[str],
                 story_keys: list[str], task_keys: list[str]) -> tuple[list[Task], list[str]]:
    """The chosen done tasks not released yet, with their unreleased dependencies, in dependency order; and the
    dependencies that were added."""
    pool = {t.key: t for t in releasable(db, project_id)}
    chosen: dict[str, Task] = {}
    for key in sprint_keys:
        sprint = db.scalar(select(Sprint).where(Sprint.project_id == project_id, Sprint.key == key.upper()))
        if sprint is None:
            raise HTTPException(status_code=404, detail=f"{key} is not a sprint of this project")
        chosen.update({t.key: t for t in pool.values() if t.sprint_id == sprint.id})
    for key in epic_keys:
        epic = db.scalar(select(Feature).where(Feature.project_id == project_id, Feature.key == key.upper()))
        if epic is None:
            raise HTTPException(status_code=404, detail=f"{key} is not an epic of this project")
        chosen.update({t.key: pool[t.key] for s in epic.stories for t in s.tasks if t.key in pool})
    for key in story_keys:
        story = db.scalar(select(UserStory).where(UserStory.project_id == project_id, UserStory.key == key.upper()))
        if story is None:
            raise HTTPException(status_code=404, detail=f"{key} is not a story of this project")
        chosen.update({t.key: pool[t.key] for t in story.tasks if t.key in pool})
    for key in task_keys:
        key = key.upper()
        if key not in pool:
            task = db.scalar(select(Task).where(Task.project_id == project_id, Task.key == key))
            if task is None:
                raise HTTPException(status_code=404, detail=f"{key} is not a task of this project")
            raise HTTPException(status_code=409, detail=f"{key} is {'already in a version' if task.status == 'done' else task.status.replace('_', ' ') + ', not done'}")
        chosen[key] = pool[key]
    added: list[str] = []
    queue = list(chosen.values())
    while queue:  # unreleased dependencies come along
        task = queue.pop()
        for dep in db.scalars(select(Task).join(TaskDependency, TaskDependency.depends_on_id == Task.id)
                              .where(TaskDependency.task_id == task.id)):
            if dep.key in chosen or dep.key not in pool:
                if dep.key not in chosen and dep.status != "done":
                    raise HTTPException(status_code=409, detail=f"{task.key} depends on {dep.key}, which is not done")
                continue
            chosen[dep.key] = dep
            added.append(dep.key)
            queue.append(dep)
    return _order(db, list(chosen.values())), sorted(added, key=lambda k: int(k.split("-")[1]))


# --- making a version -------------------------------------------------------------------------------------------

def create(db: Session, project_id: uuid.UUID, actor: str, *, sprint_keys: list[str] | None = None,
           epic_keys: list[str] | None = None, story_keys: list[str] | None = None, task_keys: list[str] | None = None,
           name: str | None = None, notes: str = "", wait: bool = False, first: bool = False) -> dict:
    if db.scalar(select(ProjectVersion.id).where(ProjectVersion.project_id == project_id,
                                                 ProjectVersion.status == "building").limit(1)):
        raise HTTPException(status_code=409, detail="A version is being made; wait for it")
    tasks, added = ([], []) if first else select_tasks(db, project_id, sprint_keys or [], epic_keys or [],
                                                       story_keys or [], task_keys or [])
    if not tasks and not first:  # (the first version, from the Technology step: the started app, no task yet)
        raise HTTPException(status_code=409, detail="Nothing to release: no chosen task is done and outside the earlier versions")
    db.get(Project, project_id, with_for_update=True)
    number = (db.scalar(select(func.max(ProjectVersion.number)).where(ProjectVersion.project_id == project_id)) or 0) + 1
    base = db.scalar(select(ProjectVersion).where(ProjectVersion.project_id == project_id, ProjectVersion.status == "ready")
                     .order_by(ProjectVersion.number.desc()))
    version = ProjectVersion(project_id=project_id, number=number, name=(name or "").strip()[:80] or f"v{number}",
                             status="building", base_version_id=base.id if base else None,
                             task_keys=[t.key for t in tasks], notes=notes or "", log=[], created_by=actor,
                             chosen={"sprints": sprint_keys or [], "epics": epic_keys or [], "stories": story_keys or [],
                                     "tasks": task_keys or [], "added_dependencies": added})
    db.add(version)
    db.flush()
    record_audit(db, actor=actor, action="version.requested", entity_type="project", entity_id=project_id,
                 project_id=project_id, after={"version": version.name, "tasks": version.task_keys, "added": added})
    db.commit()
    if wait:
        build(version.id)
    else:
        _executor.submit(build, version.id)
    db.expire_all()
    return summary(db, db.get(ProjectVersion, version.id))


def _note(db: Session, version: ProjectVersion, stream: str, text: str) -> None:
    version.log = [*(version.log or []), {"at": datetime.now(timezone.utc).isoformat(), "stream": stream, "text": text}]
    db.commit()


def _merge_commit(repo: Path, sprint_key: str, task_key: str) -> str | None:
    """The commit that merged the task into its sprint branch (its change, relative to the sprint before it)."""
    out = repos.git(["log", f"sprint/{sprint_key}", "--merges", "--format=%H",
                     f"--grep=^Merge {task_key} into sprint/", "-n", "1"], repo, check=False)
    return out.splitlines()[0] if out else None


def _first_parent(repo: Path, sprint_key: str) -> dict[str, int]:
    """The commits of a sprint branch along its own line, oldest first: {sha: position}."""
    out = repos.git(["rev-list", "--first-parent", "--reverse", f"sprint/{sprint_key}"], repo, check=False)
    return {sha: i for i, sha in enumerate(out.split())}


def _merge_order(repo: Path, picks: list[tuple]) -> list[tuple]:
    """The tasks in the order their changes were made: sprint by sprint (oldest first), and in a sprint the order they
    were merged into it. A task merged after another may build on it (its conflicts were resolved on top of it), so it
    only applies after it; that order also keeps every dependency first. Tasks with no merged code come first."""
    lines: dict[str, dict[str, int]] = {}

    def rank(item):
        key, task, sprint, sha = item
        if sha is None or sprint is None:
            return (0, 0, 0, key)
        if sprint.key not in lines:
            lines[sprint.key] = _first_parent(repo, sprint.key)
        return (1, sprint.created_at.timestamp() if sprint.created_at else 0, lines[sprint.key].get(sha, 0), key)
    return sorted(picks, key=rank)


def _released_keys(db: Session, project_id: uuid.UUID) -> set[str]:
    return {k for v in db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project_id,
                                                                ProjectVersion.status == "ready")) for k in v.task_keys}


def _merged_before(repo: Path, sprint_key: str, sha: str, included: set[str]) -> list[str]:
    """The tasks merged into the sprint before this one that the version leaves out (what it may build on)."""
    line = _first_parent(repo, sprint_key)
    position = line.get(sha)
    if position is None:
        return []
    keys = []
    for commit, i in line.items():
        if i >= position:
            continue
        subject = repos.git(["log", "-1", "--format=%s", commit], repo, check=False)
        if subject.startswith("Merge T-") and " into sprint/" in subject:
            key = subject.split()[1]
            if key not in included:
                keys.append(key)
    return keys


def _released_hand_changes(db: Session, project_id: uuid.UUID, part: str) -> set[str]:
    return {sha for v in db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project_id,
                                                                  ProjectVersion.status == "ready"))
            for sha in ((v.chosen or {}).get("hand_changes") or {}).get(part, [])}


def hand_changes(code: repos.Code, released: set[str]) -> list[str]:
    """The commits made on develop by hand (yours in the project folder, or brought in from it), oldest first: every
    commit on develop's own line that is not the agents' (a finished sprint, a version) and is in no version yet."""
    out = repos.git(["rev-list", "--first-parent", "--reverse", "--format=%H %s", f"main..{repos.DEVELOP}"], code.repo,
                    check=False)
    shas = []
    for line in out.splitlines():
        if line.startswith("commit "):
            continue
        sha, _, subject = line.partition(" ")
        if subject.startswith((repos.SPRINT_MERGE, repos.VERSION_MERGE, "Merge develop into ")) or sha in released:
            continue
        shas.append(sha)
    return shas


def _pick(work: Path, sha: str, merge: bool) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *repos.GIT_IDENTITY, "-c", "safe.directory=*", "cherry-pick", *(["-m", "1"] if merge else []),
                           "-x", "--allow-empty", "--keep-redundant-commits", sha], cwd=work, capture_output=True,
                          text=True, timeout=120, umask=0, env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(work),
                                                       "GIT_CONFIG_NOSYSTEM": "1"})


def git_name(db: Session, version: ProjectVersion) -> str:
    """The version's name in Git (tag, branch, releases/ folder). The name you gave is kept for display; Git does not
    allow spaces and a few characters, so "أول نسخة" is tagged أول-نسخة (and v<number> when nothing usable is
    left). Another version of the project with the same Git name gets -v<number> added."""
    import re
    name = re.sub(r"\s+", "-", version.name.strip())
    name = re.sub(r"[\x00-\x1f\x7f~^:?*\[\\]|@\{", "", name).replace("..", ".")
    name = re.sub(r"/+", "-", name).strip("-.")
    while name.endswith(".lock"):
        name = name[:-5].rstrip("-.")
    if not name or name == "@" or subprocess.run(["git", "check-ref-format", f"refs/tags/{name}"],
                                                 capture_output=True).returncode != 0:
        name = f"v{version.number}"
    taken = db.scalar(select(ProjectVersion.id).where(ProjectVersion.project_id == version.project_id,
                                                      ProjectVersion.id != version.id, ProjectVersion.status == "ready",
                                                      ProjectVersion.tag == name).limit(1))
    return f"{name}-v{version.number}" if taken and name != f"v{version.number}" else name


def _is_merge(repo: Path, sha: str) -> bool:
    return len(repos.git(["rev-list", "--parents", "-n", "1", sha], repo).split()) > 2


def _build_part(db: Session, version: ProjectVersion, project: Project, code: repos.Code, label: str,
                tag: str) -> tuple[str, list[str], list[str]]:
    """The version in one part's repository: from main, the hand changes and the part's tasks, tagged; returns
    (commit, tasks applied, hand changes applied)."""
    from app.services import code_parts
    repo = code.repo
    work = code.version_path(tag)
    branch = f"version/{tag}"
    with repos.lock_for(project.id):
        if work.exists():
            repos.git(["worktree", "remove", "--force", str(work)], repo, check=False)
            shutil.rmtree(work, ignore_errors=True)
        repos.git(["worktree", "prune"], repo, check=False)
        repos.git(["branch", "-D", branch], repo, check=False)
        work.parent.mkdir(parents=True, exist_ok=True)
        repos.git(["worktree", "add", "--quiet", "-b", branch, str(work), "main"], repo)
    try:
        _note(db, version, "info", f"{label}From main ({repos.git(['rev-parse', '--short', 'main'], repo)})"
                                   + (", the previous version" if version.base_version_id else ", the first version"))
        picked_hand = []
        for sha in hand_changes(code, _released_hand_changes(db, project.id, code.part)):
            subject = repos.git(["log", "-1", "--format=%s", sha], repo)
            result = _pick(work, sha, _is_merge(repo, sha))
            if result.returncode != 0:
                repos.git(["cherry-pick", "--abort"], work, check=False)
                raise repos.RepoError(f"{label}the change made by hand \"{subject}\" ({sha[:8]}) does not apply on the "
                                      "previous version: it builds on work that is in no version yet")
            picked_hand.append(sha)
            _note(db, version, "ok", f"✔ {label}{subject} ({sha[:8]}, made by hand on develop)")
        applied = []
        picks = []
        for key in version.task_keys:
            task = db.scalar(select(Task).where(Task.project_id == project.id, Task.key == key))
            if code_parts.part_named(project, task.part)["name"] != code.part:
                continue
            sprint = db.get(Sprint, task.sprint_id) if task.sprint_id else None
            picks.append((key, task, sprint, _merge_commit(repo, sprint.key, key) if sprint else None))
        for key, task, sprint, sha in _merge_order(repo, picks):
            if sha is None:
                _note(db, version, "stderr", f"{label}{key}: no code merged for it (done without a development branch); "
                                             "it is listed in the version")
                continue
            result = _pick(work, sha, True)
            if result.returncode != 0:
                conflicts = repos.git(["diff", "--name-only", "--diff-filter=U"], work, check=False)
                repos.git(["cherry-pick", "--abort"], work, check=False)
                missing = _merged_before(repo, sprint.key, sha, set(version.task_keys) | _released_keys(db, project.id))
                raise repos.RepoError(f"{label}{key} does not apply on the previous version"
                                      + (f" (conflicts in {conflicts.replace(chr(10), ', ')})" if conflicts else
                                         f": {(result.stderr or result.stdout).strip()[:300]}")
                                      + (f". It was merged into sprint/{sprint.key} on top of {', '.join(missing)}, "
                                         f"which are not in this version: add them" if missing else ""))
            applied.append(key)
            _note(db, version, "ok", f"✔ {label}{key} {task.title} (from sprint/{sprint.key}, {sha[:8]})")
        guide = code_parts.run_markdown(project, code.part)
        if guide:
            (work / "HOW-TO-RUN.md").write_text(guide)
            repos.git(["add", "HOW-TO-RUN.md"], work)
        message = f"{version.name}: " + (", ".join(applied) or "no task changes")
        repos.git(["commit", "--quiet", "--allow-empty", "-m", message], work)
        sha = repos.git(["rev-parse", "HEAD"], work)
        broken = repos.tree_marker_files(repo, sha)
        if broken:  # (never released: main, develop and the tag stay as they were)
            raise repos.RepoError(f"{label}unresolved conflict markers in {', '.join(broken)}: fix them (send the task "
                                  f"back, or Claude Code), then make the version again")
        with repos.lock_for(project.id):
            repos.move_branch(repo, "main", sha)  # main is the new version
            repos.git(["tag", "-f", "-a", tag, "-m", f"{version.name}\n\n{version.notes}".strip(), sha], repo)
        try:  # the version's own commits (HOW-TO-RUN.md) join develop too
            with repos.lock_for(project.id):
                repos.merge_into(repo, repos.DEVELOP, "main", f"{repos.VERSION_MERGE}{version.name} into {repos.DEVELOP}")
        except repos.RepoError as exc:
            _note(db, version, "stderr", f"{label}main could not join develop: {exc}")
        _note(db, version, "ok", f"{label}main is now {version.name} ({sha[:8]}), tagged {tag}")
        return sha, applied, picked_hand
    finally:
        with repos.lock_for(project.id):
            repos.git(["worktree", "remove", "--force", str(work)], repo, check=False)
            repos.git(["branch", "-D", branch], repo, check=False)


def build(version_id: uuid.UUID) -> None:
    from app.services import code_parts
    with SessionLocal() as db:
        version = db.get(ProjectVersion, version_id)
        project = db.get(Project, version.project_id)
        try:
            codes = [code_parts.code(project, p["name"]) for p in code_parts.parts(project)]
            several = len(codes) > 1
            keys_by_part = {}
            for key in version.task_keys:
                task = db.scalar(select(Task).where(Task.project_id == project.id, Task.key == key))
                keys_by_part.setdefault(code_parts.part_named(project, task.part)["name"], []).append(key)
            shas, applied, hands = {}, [], {}
            tag = git_name(db, version)
            for code in codes:
                if not repos.has_commits(code.repo) and not keys_by_part.get(code.part) and several:
                    continue  # a part nobody has worked on yet
                code = repos.ensure_code(project, code.part)
                sha, done, hand = _build_part(db, version, project, code, f"{code.part}: " if several else "", tag)
                shas[code.part], hands[code.part] = sha, hand
                applied += done
            first = next(iter(shas))
            version.commit_sha, version.tag = shas[first], tag
            version.chosen = {**(version.chosen or {}), "hand_changes": hands, "commits": shas}
            snapshot = _publish(project, tag)
            version.snapshot_path = str(snapshot)
            version.status, version.finished_at = "ready", datetime.now(timezone.utc)
            _note(db, version, "ok", f"Files: {snapshot}; the project folder's repositories updated to {version.name}")
            from app.services import project_docs
            project_docs.touch(project.id)
            record_audit(db, actor=version.created_by, action="version.made", entity_type="project", entity_id=project.id,
                         project_id=project.id, after={"version": version.name, "commits": shas, "tasks": applied,
                                                       "hand_changes": hands})
            db.commit()
            from app.services import builds  # a mobile app: the APK, built in the background
            builds.start_quietly(version.id, version.created_by)
        except (repos.RepoError, OSError, subprocess.SubprocessError, StopIteration) as exc:
            db.rollback()
            version = db.get(ProjectVersion, version_id)
            version.status, version.error, version.finished_at = "failed", str(exc) or "Nothing to put in it", datetime.now(timezone.utc)
            _note(db, version, "error", version.error)
            db.commit()


def _archive(repo: Path, tag: str, fmt: str = "tar", prefix: str = "") -> bytes:
    result = subprocess.run(["git", "-c", "safe.directory=*", "archive", f"--format={fmt}", *([f"--prefix={prefix}"] if prefix else []), tag],
                            cwd=repo, capture_output=True, timeout=300,
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"})
    if result.returncode != 0:
        raise repos.RepoError(f"git archive failed: {result.stderr.decode(errors='replace')[:300]}")
    return result.stdout


def _tagged(project: Project, tag: str) -> list[repos.Code]:
    from app.services import code_parts
    return [c for c in code_parts.all_codes(project)
            if repos.has_commits(c.repo) and repos.git(["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], c.repo, check=False)]


def _publish(project: Project, tag: str) -> Path:
    """The version's files in releases/<tag> (each part in its folder), and the project folder's repositories."""
    import io
    target = project_folder(project) / "releases" / tag
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for code in _tagged(project, tag):
        place = target / code.folder if code.folder else target
        place.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(_archive(code.repo, tag))) as tar:
            tar.extractall(place, filter="data")
    from app.services import project_repo  # the project folder's repositories: main at the new version, its tag
    problem = project_repo.sync(project.id)
    if problem:
        raise repos.RepoError(f"The project folder's repository: {problem}")
    return target


def summary(db: Session, version: ProjectVersion) -> dict:
    tasks = {t.key: t for t in db.scalars(select(Task).where(Task.project_id == version.project_id,
                                                             Task.key.in_(version.task_keys or [""])))}
    epics: dict[str, dict] = {}
    for key in version.task_keys:
        task = tasks.get(key)
        if task is None:
            continue
        story, feature = task.story, task.story.feature
        epic = epics.setdefault(feature.key, {"key": feature.key, "title": feature.title, "stories": {}})
        epic["stories"].setdefault(story.key, {"key": story.key, "title": story.title, "tasks": []})["tasks"].append(
            {"key": key, "title": task.title, "type": task.type})
    base = db.get(ProjectVersion, version.base_version_id) if version.base_version_id else None
    return {"id": version.id, "number": version.number, "name": version.name, "status": version.status,
            "base": base.name if base else None, "task_keys": version.task_keys, "chosen": version.chosen,
            "contents": [{**e, "stories": list(e["stories"].values())} for e in epics.values()],
            "notes": version.notes, "log": version.log, "commit": version.commit_sha, "tag": version.tag,
            "snapshot_path": version.snapshot_path, "error": version.error, "created_by": version.created_by,
            "created_at": version.created_at, "finished_at": version.finished_at,
            "build": (version.chosen or {}).get("build"), "can_build": bool(_buildable(db, version))}


def _buildable(db: Session, version: ProjectVersion) -> list[str]:
    from app.services import builds
    return builds.buildable(db.get(Project, version.project_id)) if version.status == "ready" else []


def overview(db: Session, project: Project) -> dict:
    versions = db.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project.id)
                          .order_by(ProjectVersion.number.desc())).all()
    current = next((v for v in versions if v.status == "ready"), None)
    waiting = releasable(db, project.id)
    sprints = {s.id: s.key for s in db.scalars(select(Sprint).where(Sprint.project_id == project.id))}
    return {"folders": folders(project), "current": current.name if current else None,
            "versions": [summary(db, v) for v in versions],
            "releasable": [{"key": t.key, "title": t.title, "type": t.type, "sprint": sprints.get(t.sprint_id),
                            "story": t.story.key, "epic": t.story.feature.key} for t in
                           sorted(waiting, key=lambda t: int(t.key.split("-")[1]))]}


def download(db: Session, version: ProjectVersion) -> bytes:
    """The version's files as a ZIP (from its tag; each part in its folder), with HOW-TO-RUN.md: everything needed to
    share or deploy it on its own."""
    import io
    import zipfile
    if version.status != "ready" or not version.tag:
        raise HTTPException(status_code=409, detail="This version is not ready")
    project = db.get(Project, version.project_id)
    codes = _tagged(project, version.tag)
    if not codes:
        raise HTTPException(status_code=409, detail="The version's files could not be read")
    if len(codes) == 1 and not codes[0].folder:
        return _archive(codes[0].repo, version.tag, "zip", f"{version.name}/")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for code in codes:
            with tarfile.open(fileobj=io.BytesIO(_archive(code.repo, version.tag))) as tar:
                for member in tar.getmembers():
                    if member.isfile():
                        archive.writestr(f"{version.name}/{code.folder}/{member.name}", tar.extractfile(member).read())
    return out.getvalue()


def bundle(db: Session, version: ProjectVersion) -> tuple[bytes, str]:
    """The version with its Git history (a Git bundle: `git clone <file>.bundle`); a ZIP of bundles for several parts."""
    import io
    import tempfile
    import zipfile
    if version.status != "ready" or not version.tag:
        raise HTTPException(status_code=409, detail="This version is not ready")
    project = db.get(Project, version.project_id)
    codes = _tagged(project, version.tag)
    if not codes:
        raise HTTPException(status_code=409, detail="The version's history could not be read")
    made = {}
    with tempfile.TemporaryDirectory() as tmp:
        for code in codes:  # a small repository of its own: main at the version (checked out by `git clone`), its tag
            bare = Path(tmp) / f"{code.part}.git"
            repos.git(["init", "--quiet", "--bare", "-b", "main", str(bare)], Path(tmp))
            repos.git(["push", "--quiet", str(bare), f"{version.tag}^{{commit}}:refs/heads/main",
                       f"refs/tags/{version.tag}:refs/tags/{version.tag}"], code.repo, timeout=300)
            path = Path(tmp) / f"{code.part}.bundle"
            repos.git(["bundle", "create", "--quiet", str(path), "HEAD", "main", version.tag], bare, timeout=300)
            made[code] = path.read_bytes()
    name = f"{project.machine_name}-{version.name}"
    if len(made) == 1 and not codes[0].folder:
        return next(iter(made.values())), f"{name}.bundle"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for code, data in made.items():
            archive.writestr(f"{name}/{code.folder}.bundle", data)
    return out.getvalue(), f"{name}-bundles.zip"


def recover_interrupted() -> int:
    with SessionLocal() as db:
        stuck = db.scalars(select(ProjectVersion).where(ProjectVersion.status == "building")).all()
        for v in stuck:
            v.status, v.error = "failed", "Interrupted by a server restart; make it again"
        db.commit()
        return len(stuck)
