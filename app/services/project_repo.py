"""The project's own Git repositories, in its project folder: <project folder>/workspace (or workspace/<folder> for
each sub-project). They are the source of truth for the project's code, like any project in development:

    develop       the latest development (checked out): the done sprints, and your own commits
    main          the released code (the latest version)
    feature/T-n   each task's branch: the developer agent's commits (and its fixes after review or testing)
    sprint/SP-n   each sprint's integration branch: the done tasks merged in ("Merge T-n into sprint/SP-n")
    vN            a tag for each version (release) of the project, on main

In the isolated (Docker) work mode the agents work on a copy (app/execution/repo). `pull` brings the commits made
on develop in the project folder into the copy before work starts; `sync` pushes every change of the copy back at
once. In the direct mode the agents work in these repositories themselves, and there is nothing to copy.

Branches with other names (your own) are never touched. Files changed by hand and not committed are never
overwritten: develop and main are then not moved until the folder is clean again (the other branches and tags
still are).
"""
import logging
import shutil
import threading
import uuid
from collections import defaultdict
from datetime import datetime

from app.execution import repo as repos

log = logging.getLogger(__name__)
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
REFSPECS_PRUNED = ["+refs/heads/task/*:refs/heads/feature/*", "+refs/heads/sprint/*:refs/heads/sprint/*"]
PULLED = "refs/project/develop"
PULL_MESSAGE = "Merge the project folder's develop (changes made there)"
LAYOUT = "2"  # develop checked out


def folder(project):
    from app.services import versions
    return versions.project_folder(project) / "source"


def _project(project_id):
    from app.db.session import SessionLocal
    from app.models.project import Project
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is not None:
            db.expunge(project)
        return project


def sync(project_id: uuid.UUID | str) -> str | None:
    """Copy the development copies' branches and tags into the project folder's repositories (isolated mode). Never
    raises (the agents' work must not fail on it); returns a problem, if any."""
    from app.services import code_parts
    try:
        project_id = uuid.UUID(str(project_id))
        project = _project(project_id)
        if project is None:
            return None
        problems = []
        for code in code_parts.all_codes(project):
            if code.direct or not repos.has_commits(code.repo):
                continue
            with _locks[str(project_id)]:
                problem = _sync(code)
            if problem:
                problems.append(f"{code.part}: {problem}" if not code.first or code.folder else problem)
        return "; ".join(problems) or None
    except ValueError:  # not a project's id
        return None
    except Exception as exc:  # noqa: BLE001
        log.exception("Could not update the project repository of %s", project_id)
        return str(exc)


def pull(code: repos.Code) -> str | None:
    """The commits made on develop in the project folder join the copy's develop (isolated mode). Returns a problem
    (a conflict), if any; never raises."""
    if code.direct or not repos.has_commits(code.target) or not repos.has_commits(code.repo):
        return None
    with _locks[str(code.project_id)]:
        if not repos.branch_exists(code.target, repos.DEVELOP):
            return None
        if not repos.branch_exists(code.repo, repos.DEVELOP):
            repos.git(["branch", repos.DEVELOP, "main"], code.repo, check=False)
        problems: list[str] = []
        _pull_locked(code, problems)
    if problems:
        log.warning("%s: %s", code.target, problems[0])
    return problems[0] if problems else None


def _sync(code: repos.Code) -> str | None:
    source, target = code.repo, code.target
    repos.ensure_branches(source)  # (a copy made before develop existed)
    fresh = not (target / ".git").exists()
    if fresh:
        if target.exists() and any(target.iterdir()):  # files without Git: kept aside, never deleted
            target.rename(target.with_name(f"{target.name}.before-git-{datetime.now():%Y%m%d-%H%M%S}"))
        target.mkdir(parents=True, exist_ok=True)
        repos.git(["init", "--quiet", "-b", repos.DEVELOP], target)
    # pushes into the checked-out branch update its files (only when they are clean); no hooks run here
    repos.git(["config", "receive.denyCurrentBranch", "updateInstead"], target)
    repos.git(["config", "core.hooksPath", "/dev/null"], target)
    if "origin" in repos.git(["remote"], target, check=False).split():  # an older copy made by `git clone`
        repos.git(["remote", "remove", "origin"], target)
    problems = []
    if not fresh and repos.branch_exists(target, repos.DEVELOP):
        _pull_locked(code, problems)
    current = repos.git(["symbolic-ref", "--quiet", "--short", "HEAD"], target, check=False)
    # (Git refuses a push whose patterns match nothing: a project whose only code is its started app has no task or
    # sprint branch yet, and no tag)
    if repos.git(["for-each-ref", "--count=1", "refs/heads/task/", "refs/heads/sprint/"], source, check=False):
        repos.git(["push", "--quiet", "--prune", str(target), *REFSPECS_PRUNED], source)
    if repos.git(["for-each-ref", "--count=1", "refs/tags/"], source, check=False):
        repos.git(["push", "--quiet", "--force", str(target), "+refs/tags/*:refs/tags/*"], source)
    layout = repos.git(["config", "--get", "aiteam.layout"], target, check=False)
    if fresh or not repos.has_commits(target) or current == "current":
        repos.git(["push", "--quiet", "--force", str(target), "+refs/heads/main:refs/heads/main",
                   f"+refs/heads/{repos.DEVELOP}:refs/heads/{repos.DEVELOP}"], source)
        repos.git(["checkout", "--quiet", "--force", repos.DEVELOP], target)
        if current == "current":
            repos.git(["branch", "-D", "current"], target, check=False)
    else:
        for branch in ("main", repos.DEVELOP):
            repos.git(["push", "--quiet", str(target), f"refs/heads/{branch}:refs/heads/{branch}"], source, check=False)
            if repos.git(["rev-parse", "--verify", "--quiet", branch], target, check=False) != repos.git(["rev-parse", branch], source):
                problems.append(f"{branch} was not updated: the project folder has uncommitted changes, or its "
                                f"{branch} has other commits")
        if layout != LAYOUT and current == "main" and repos.is_clean(target):  # once: develop is the working branch
            repos.git(["checkout", "--quiet", repos.DEVELOP], target, check=False)
    repos.git(["config", "aiteam.layout", LAYOUT], target)
    problem = "; ".join(problems) or None
    if problem:
        log.warning("%s: %s", target, problem)
    return problem


def _pull_locked(code: repos.Code, problems: list) -> None:
    try:
        repos.git(["fetch", "--quiet", "--no-tags", str(code.target), f"+refs/heads/{repos.DEVELOP}:{PULLED}"], code.repo)
        if repos.is_ancestor(code.repo, PULLED, repos.DEVELOP):
            return
        if repos.is_ancestor(code.repo, repos.DEVELOP, PULLED):
            repos.move_branch(code.repo, repos.DEVELOP, repos.git(["rev-parse", PULLED], code.repo))
        else:
            repos.merge_into(code.repo, repos.DEVELOP, PULLED, PULL_MESSAGE)
    except repos.RepoError as exc:
        problems.append(f"the project folder's develop could not be taken: {exc}")


def switch_mode(project, before: str, after: str) -> str | None:
    """Move the development between the Docker copy and the project folder. The project folder's repositories keep
    everything; the copy (or the agents' worktrees in the folder) is removed and made again when needed."""
    from app.services import code_parts
    if before == after:
        return None
    if before == "isolated":
        problem = sync(project.id)
        if problem:
            return f"The project folder's repository is not up to date ({problem}); commit or undo the changes there first"
        for code in code_parts.all_codes(project):
            with repos.lock_for(project.id):
                for name in ("repo", "sprints", "tasks", "versions"):
                    shutil.rmtree(code.root / name, ignore_errors=True)
        return None
    for code in code_parts.all_codes(project):  # direct → isolated: the agents' worktrees leave the folder
        if not repos.has_commits(code.repo):
            continue
        with repos.lock_for(project.id):
            for line in repos.git(["worktree", "list", "--porcelain"], code.repo).splitlines():
                if line.startswith("worktree ") and code.root in repos.Path(line[9:]).parents:
                    repos.git(["worktree", "remove", "--force", line[9:]], code.repo, check=False)
            repos.git(["worktree", "prune"], code.repo, check=False)
            shutil.rmtree(code.root, ignore_errors=True)
    return None


def project_ids() -> list:
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.models.project import Project
    with SessionLocal() as db:
        return list(db.scalars(select(Project.id)))


def sync_all() -> int:
    """Every project developed in the isolated mode (at startup: projects developed before this existed)."""
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.models.project import Project
    from app.services import project_files
    if not project_files.enabled():
        return 0
    with SessionLocal() as db:
        ids = list(db.scalars(select(Project.id)))
    count = 0
    for project_id in ids:
        if (repos.dev_root(project_id) / "repo" / ".git").exists() and sync(project_id) is None:
            count += 1
    return count
