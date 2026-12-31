"""Tasks that would change the same files do not run at the same time.

Two cards developed in parallel on the same file conflict when the second one is merged into sprint/SP-n (the
developer then has to redo it on top of the first). So, when a sprint runs cards in parallel, a card waits while a
card an agent is working on (development, review or testing) changes, or will change, one of the same source files;
it starts when that card is done, from the sprint branch that already has its code.

A card's files:
    changed    what its branch changed since it left the sprint branch (a card already worked on)
    expected   the files its title and description point to: a screen code ("SC1" -> sc1_*.dart) or a class name
               ("AppBootstrapper" -> app_bootstrapper.dart) that names a file of the sprint's code
Test files do not count (each card writes its own).
"""
import re
from pathlib import Path

from app.execution import repo as repos

_SCREEN = re.compile(r"(?<![A-Za-z0-9])(SC\d+)(?![0-9])", re.I)
_CLASS = re.compile(r"\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+)\b")
_TEST = re.compile(r"(^|/)(test|tests|qa|integration_test|__tests__|spec)/|_test\.\w+$|\.test\.\w+$|\.spec\.\w+$|"
                   r"(^|/)test_[^/]+\.py$")


def is_test(path: str) -> bool:
    return bool(_TEST.search(path))


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def expected(text: str, files: list[str]) -> set[str]:
    """The source files a card's text points to."""
    found: set[str] = set()
    screens = {s.lower() for s in _SCREEN.findall(text or "")}
    stems = {_snake(c) for c in _CLASS.findall(text or "")}
    for path in files:
        if is_test(path):
            continue
        name = path.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0].lower()
        if stem in stems or any(stem == s or stem.startswith(f"{s}_") for s in screens):
            found.add(path)
    return found


def changed(repo: Path, branch: str, sprint_branch: str) -> set[str]:
    """The source files a card's branch changed since it left the sprint branch."""
    if not repos.branch_exists(repo, branch) or not repos.branch_exists(repo, sprint_branch):
        return set()
    base = repos.git(["merge-base", sprint_branch, branch], repo, check=False).strip()
    if not base:
        return set()
    out = repos.git(["diff", "--name-only", base, branch], repo, check=False)
    return {p for p in out.splitlines() if p.strip() and not is_test(p)}


def tracked(repo: Path, sprint_branch: str) -> list[str]:
    ref = sprint_branch if repos.branch_exists(repo, sprint_branch) else repos.DEVELOP
    if not repos.branch_exists(repo, ref):
        return []
    return [p for p in repos.git(["ls-tree", "-r", "--name-only", ref], repo, check=False).splitlines() if p]


def footprint(task, repo: Path, branch: str, sprint_branch: str, files: list[str]) -> set[str]:
    return changed(repo, branch, sprint_branch) | expected(f"{task.title}\n{task.description}", files)


def holder(db, task, working: list) -> tuple[str, list[str]] | None:
    """The card an agent is working on that changes one of the files this card would change, with those files."""
    from app.models.backlog import Sprint
    from app.services import code_parts
    same_part = [w for w in working if w.id != task.id and (w.part or None) == (task.part or None)]
    if not same_part or task.sprint_id is None:
        return None
    sprint = db.get(Sprint, task.sprint_id)
    code = code_parts.code_for_task(db, task)
    sprint_branch = f"sprint/{sprint.key}"
    files = tracked(code.repo, sprint_branch)
    mine = footprint(task, code.repo, code.task_branch(task.key), sprint_branch, files)
    if not mine:
        return None
    for other in same_part:
        both = mine & footprint(other, code.repo, code.task_branch(other.key), sprint_branch, files)
        if both:
            return other.key, sorted(both)
    return None
