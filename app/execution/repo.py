"""The development repository of a project (or of one of its sub-projects) and one Git worktree per task.

The project folder's own repository (<project folder>/workspace, or workspace/<folder> for each sub-project) is the
project's source of truth. Its `develop` branch is the latest development: agents start from it (with the changes
you commit there), work on new branches and commit; the done work comes back to it. How the agents reach it is the
project's work mode (see app/services/code_parts):

isolated (Docker)  the agents work on a copy in the workspace volume, the one the Docker sandbox mounts:
    <workspace root>/.dev/<project>/repo                    the copy (main checked out, no remote)
    <workspace root>/.dev/<project>/parts/<part>/repo       the copy of a sub-project (after the first one)
        sprints/SP-n  integration worktree on sprint/SP-n     tasks/T-n  task worktree on task/T-n
    Before work starts the copy takes the project folder's develop; every commit, merge and version is pushed
    back at once (see app/services/project_repo).
direct             the agents work in the project folder's repository itself; their worktrees are in
    <project folder>/.worktrees/<part>/{sprints,tasks,versions} and task branches are feature/T-n.

Agents get a TaskWorkspace: file tools confined to the task worktree, a diff, and a commit that must carry the
task key and can only land on the task branch. Nothing is pushed anywhere else.
"""
import shutil
import re
import subprocess
import threading
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from app.execution import policy
from app.services.workspace import is_secret_file, workspace_for, workspace_root

GIT_IDENTITY = ["-c", "user.name=AI Software Team agents", "-c", "user.email=agents@ai-software-team.local",
                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
MAX_FILE_BYTES = 1_000_000
MAX_FILES_PER_CHANGE = 60
SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "__pycache__", ".venv", "venv"}
DEVELOP = "develop"
SPRINT_MERGE = "Merge sprint/"  # "Merge sprint/SP-n into develop"
VERSION_MERGE = "Merge version "  # "Merge version vN into develop"
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_lock = threading.Lock()


class RepoError(RuntimeError):
    pass


def git(args: list[str], cwd: Path, check: bool = True, timeout: int = 120) -> str:
    result = subprocess.run(["git", *GIT_IDENTITY, "-c", "safe.directory=*", *args], cwd=cwd, capture_output=True,
                            text=True, timeout=timeout, umask=0,  # the project folder is yours too: files stay writable
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0",
                                 "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(cwd), "LANG": "C.UTF-8"})
    if check and result.returncode != 0:
        raise RepoError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()[:500]}")
    return result.stdout.strip()


# What tools generate and Git must never hold, whatever the project's own .gitignore says (Flutter, Gradle, Node,
# Python). Kept in the repository's info/exclude, shared by all its worktrees.
GENERATED = ["build/", ".dart_tool/", ".flutter-plugins", ".flutter-plugins-dependencies", ".pub-cache/", ".pub/",
             ".gradle/", "android/.gradle/", "android/local.properties", "android/app/.cxx/", "ios/Pods/",
             "node_modules/", "__pycache__/", "*.pyc", ".pytest_cache/", "coverage/", ".idea/"]
LOCK_FILES = ("pubspec.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock")
_EXCLUDE_MARK = "# generated files (AI Software Team)"


def is_generated(path: str) -> bool:
    import fnmatch
    parts = path.split("/")
    for pattern in GENERATED:
        if pattern.endswith("/"):
            name = pattern.rstrip("/")
            if "/" in name:
                if path.startswith(name + "/"):
                    return True
            elif name in parts[:-1]:
                return True
        elif "/" in pattern:
            if path == pattern:
                return True
        elif fnmatch.fnmatch(parts[-1], pattern):
            return True
    return False


def ensure_excludes(repo: Path) -> None:
    """Generated files are ignored in every worktree of the repository."""
    common = Path(git(["rev-parse", "--git-common-dir"], repo))
    common = common if common.is_absolute() else (repo / common)
    exclude = common / "info" / "exclude"
    text = exclude.read_text() if exclude.exists() else ""
    if _EXCLUDE_MARK in text:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(text.rstrip("\n") + ("\n\n" if text.strip() else "") + _EXCLUDE_MARK + "\n"
                       + "\n".join(GENERATED) + "\n")


def untrack_generated(worktree: Path) -> list[str]:
    """Generated files committed earlier leave the repository (the files themselves stay on disk)."""
    tracked = [p for p in git(["ls-files"], worktree).splitlines() if is_generated(p)]
    for start in range(0, len(tracked), 200):
        git(["rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", *tracked[start:start + 200]], worktree)
    return tracked


def resolve_simple_conflicts(worktree: Path) -> list[str]:
    """In a merge with conflicts, settle the ones that need no judgement: generated files are dropped, .gitignore
    keeps the lines of both sides, a lock file takes the current side (the next package install brings it up to
    date). Returns the conflicts that are left (code: a developer or a person decides)."""
    left = []
    for path in [p for p in git(["diff", "--name-only", "--diff-filter=U"], worktree, check=False).splitlines() if p]:
        name = path.split("/")[-1]
        if is_generated(path):
            git(["rm", "-q", "-f", "--", path], worktree, check=False)
        elif name == ".gitignore":
            lines: list[str] = []
            for stage in ("2", "3"):
                for line in git(["show", f":{stage}:{path}"], worktree, check=False).splitlines():
                    if line not in lines or not line.strip():
                        lines.append(line)
            (worktree / path).write_text("\n".join(lines).strip("\n") + "\n")
            git(["add", "--", path], worktree)
        elif name in LOCK_FILES:
            git(["checkout", "--ours", "--", path], worktree, check=False)
            git(["add", "--", path], worktree)
        else:
            left.append(path)
    return left


_MARKER_START = re.compile(r"^<<<<<<< ", re.M)
_MARKER_END = re.compile(r"^>>>>>>> ", re.M)


def marker_files(root: Path, paths: list[str]) -> list[str]:
    """Files that still hold unresolved conflict markers (<<<<<<< ... >>>>>>>): never committed, merged or released."""
    found = []
    for rel in paths:
        path = root / rel
        try:
            if not path.is_file() or path.stat().st_size > 2_000_000:
                continue
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        if _MARKER_START.search(text) and _MARKER_END.search(text):
            found.append(rel)
    return found


def tree_marker_files(repo: Path, ref: str) -> list[str]:
    """The same check on a commit's files (a task branch before it is merged, a version before it is tagged)."""
    def grep(pattern: str) -> set[str]:
        out = git(["grep", "-l", "-I", "-e", pattern, ref, "--"], repo, check=False)
        return {line.split(":", 1)[1] for line in out.splitlines() if ":" in line}
    return sorted(grep("^<<<<<<< ") & grep("^>>>>>>> "))


def abort_merge(root: Path) -> None:
    """Leave a half-done merge (a developer that could not finish resolving it): the branch is as it was."""
    if git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], root, check=False):
        git(["merge", "--abort"], root, check=False)


def refresh_task(ws: "TaskWorkspace", sprint_branch: str) -> list[str]:
    """Before a developer works on a task again, its branch takes the sprint's latest work (tasks merged since it was
    made), so its change fits what is there now. A failed attempt left in the worktree is dropped first. Returns
    the files still in conflict: left with conflict markers for the developer to resolve (its commit ends the merge)."""
    root = ws.root
    ensure_excludes(root)
    if git(["status", "--porcelain"], root):
        git(["reset", "--hard", "--quiet"], root)
        git(["clean", "-fd", "--quiet"], root)
    if not branch_exists(ws.code.repo if ws.code else root, sprint_branch.removeprefix("refs/heads/")) \
            or is_ancestor(root, sprint_branch, "HEAD"):
        return []
    result = subprocess.run(["git", *GIT_IDENTITY, "-c", "safe.directory=*", "merge", "--no-ff", "--quiet", "-m",
                             f"Merge {sprint_branch} into {ws.branch}", sprint_branch], cwd=root, capture_output=True,
                            text=True, timeout=120, umask=0,
                            env={"PATH": "/usr/bin:/bin", "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"})
    if result.returncode == 0:
        return []
    left = resolve_simple_conflicts(root)
    if not left:
        git(["commit", "--quiet", "--no-edit"], root)
    return left


def dev_root(project_id: uuid.UUID) -> Path:
    return workspace_root() / ".dev" / str(project_id)


_sprint_locks: dict[tuple, threading.Lock] = {}


def lock_for_sprint(project_id: uuid.UUID, sprint_key: str) -> threading.Lock:
    """One command at a time in a sprint's integration worktree (e.g. its tests run as a baseline)."""
    with _locks_lock:
        return _sprint_locks.setdefault((str(project_id), sprint_key), threading.Lock())


def lock_for(project_id: uuid.UUID) -> threading.Lock:
    return _locks[str(project_id)]


@dataclass(frozen=True)
class Code:
    """Where one (sub-)project's code is developed."""
    project_id: uuid.UUID
    part: str  # the sub-project's name
    folder: str  # its folder in the project folder's workspace ("" = the workspace itself)
    mode: str  # isolated | direct
    root: Path  # holds sprints/, tasks/, versions/
    repo: Path  # the repository the agents' branches are in
    target: Path  # the project folder's repository (= repo in direct mode)
    first: bool = True  # the project's first sub-project (its tasks need no choice)

    @property
    def direct(self) -> bool:
        return self.mode == "direct"

    def task_branch(self, key: str) -> str:
        return f"{'feature' if self.direct else 'task'}/{key}"

    def task_path(self, key: str) -> Path:
        return self.root / "tasks" / key

    def sprint_path(self, key: str) -> Path:
        return self.root / "sprints" / key

    def version_path(self, name: str) -> Path:
        return self.root / "versions" / name

    def workspace(self, key: str) -> "TaskWorkspace":
        path = self.task_path(key)
        if not path.exists():
            raise RepoError(f"{key} has no worktree: a developer agent has not worked on it")
        return TaskWorkspace(path, key, self.task_branch(key), self)


def publish(code: "Code | None") -> None:
    """Copy the change to the project folder's own Git repository (isolated mode; in direct mode it is already
    there)."""
    if code is not None and not code.direct:
        from app.services import project_repo
        project_repo.sync(code.project_id)


def _initial_commit(repo: Path, name: str) -> None:
    (repo / "README.md").write_text(f"# {name}\n\nDeveloped with AI Software Team.\n")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\nnode_modules/\n.env\n")
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "Project repository created"], repo)


def has_commits(repo: Path) -> bool:
    return (repo / ".git").exists() and git(["rev-parse", "--verify", "--quiet", "HEAD"], repo, check=False) != ""


def ensure_branches(repo: Path) -> None:
    """main (the released code) and develop (the latest development) both exist."""
    head = git(["symbolic-ref", "--quiet", "--short", "HEAD"], repo, check=False) or "main"
    if not branch_exists(repo, "main"):
        git(["branch", "main", head if branch_exists(repo, head) else "HEAD"], repo)
    if not branch_exists(repo, DEVELOP):
        git(["branch", DEVELOP, "main"], repo)


def ensure_repository(project, part: str | None = None) -> tuple[Path, str]:
    """Create the development repository once (with main and develop); return (path, baseline branch)."""
    code = ensure_code(project, part)
    return code.repo, "main"


def ensure_code(project, part: str | None = None) -> Code:
    from app.services import code_parts
    code = code_parts.code(project, part)
    with lock_for(project.id):
        if code.direct:
            _ensure_direct(project, code)
        else:
            _ensure_isolated(project, code)
        ensure_branches(code.repo)
        ensure_excludes(code.repo)
    return code


def _ensure_isolated(project, code: Code) -> None:
    repo = code.repo
    if has_commits(repo):
        return
    code.root.mkdir(parents=True, exist_ok=True)
    if has_commits(code.target):  # the project folder already has the code: it is the source of truth
        shutil.rmtree(repo, ignore_errors=True)
        git(["clone", "--quiet", "--no-hardlinks", "--no-checkout", str(code.target), str(repo)], code.root)
        for ref in git(["for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin"], repo).splitlines():
            if ref == "HEAD":
                continue
            local = ref.replace("feature/", "task/", 1) if ref.startswith("feature/") else ref
            git(["branch", "-f", local, f"refs/remotes/origin/{ref}"], repo, check=False)
        git(["remote", "remove", "origin"], repo)  # agents never push anywhere
        git(["checkout", "--quiet", "main" if branch_exists(repo, "main") else DEVELOP if branch_exists(repo, DEVELOP)
             else git(["for-each-ref", "--count=1", "--format=%(refname:short)", "refs/heads"], repo)], repo)
        return
    imported = Path(project.workspace_path) if project.workspace_path and code.first else None
    if imported and imported.exists() and imported.resolve() == workspace_for(project.id):
        if (imported / ".git").exists():
            git(["clone", "--quiet", "--no-hardlinks", str(imported), str(repo)], code.root)
            git(["remote", "remove", "origin"], repo)  # agents never push anywhere
            return
        shutil.copytree(imported, repo, symlinks=True,
                        ignore=lambda d, names: [n for n in names if n in SKIP_DIRS or is_secret_file(n)])
        git(["init", "--quiet", "-b", "main"], repo)
        git(["add", "-A"], repo)
        git(["commit", "--quiet", "--allow-empty", "-m", "Imported baseline"], repo)
        return
    repo.mkdir(parents=True, exist_ok=True)
    git(["init", "--quiet", "-b", "main"], repo)
    _initial_commit(repo, project.name if code.first and not code.folder else f"{project.name} · {code.part}")


def _ensure_direct(project, code: Code) -> None:
    repo = code.repo
    if not has_commits(repo):
        if repo.exists() and any(p.name != ".git" for p in repo.iterdir()) and not (repo / ".git").exists():
            git(["init", "--quiet", "-b", "main"], repo)  # files put there by hand become the first commit
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "--allow-empty", "-m", "Imported baseline"], repo)
        else:
            repo.mkdir(parents=True, exist_ok=True)
            if not (repo / ".git").exists():
                git(["init", "--quiet", "-b", "main"], repo)
            _initial_commit(repo, project.name if not code.folder else f"{project.name} · {code.part}")
        ensure_branches(repo)
        git(["checkout", "--quiet", DEVELOP], repo, check=False)
    # the agents' worktrees live next to the repository; Git ignores them
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    if "/.worktrees/" not in text:
        exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + "/.worktrees/\n")


def branch_exists(repo: Path, branch: str) -> bool:
    return git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo, check=False) != ""


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-c", "safe.directory=*", "merge-base", "--is-ancestor", older, newer], cwd=repo,
                          capture_output=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(repo),
                                                    "GIT_CONFIG_NOSYSTEM": "1"}).returncode == 0


def checked_out_at(repo: Path, branch: str) -> Path | None:
    """The worktree that has the branch checked out (the main one included), if any."""
    path = None
    for line in git(["worktree", "list", "--porcelain"], repo).splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:])
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def is_clean(path: Path) -> bool:
    return git(["status", "--porcelain", "--untracked-files=no"], path, check=False) == ""


def merge_into(repo: Path, branch: str, source: str, message: str) -> str:
    """Merge source into branch (a merge commit, or nothing when it is already in). A branch checked out somewhere is
    merged there (it must have no uncommitted changes); otherwise without touching any files. On a conflict nothing
    changes and RepoError names the files."""
    if is_ancestor(repo, source, branch):
        return git(["rev-parse", branch], repo)
    where = checked_out_at(repo, branch)
    if where is not None:
        if not is_clean(where):
            raise RepoError(f"{branch} has uncommitted changes in {where}; commit them first")
        result = subprocess.run(["git", *GIT_IDENTITY, "-c", "safe.directory=*", "merge", "--no-ff", "--quiet", "-m",
                                 message, source], cwd=where, capture_output=True, text=True, timeout=120, umask=0,
                                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(where), "GIT_CONFIG_NOSYSTEM": "1"})
        if result.returncode != 0:
            conflicts = git(["diff", "--name-only", "--diff-filter=U"], where, check=False)
            git(["merge", "--abort"], where, check=False)
            raise RepoError(f"{source} conflicts with {branch}" + (f": {conflicts.replace(chr(10), ', ')}" if conflicts
                                                                   else f": {(result.stderr or result.stdout).strip()[:300]}"))
        return git(["rev-parse", "HEAD"], where)
    result = subprocess.run(["git", "-c", "safe.directory=*", "merge-tree", "--write-tree", "--name-only",
                             "--no-messages", branch, source], cwd=repo, capture_output=True, text=True, timeout=120,
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"})
    lines = result.stdout.strip().splitlines()
    if result.returncode != 0 or not lines:
        raise RepoError(f"{source} conflicts with {branch}" + (f": {', '.join(lines[1:])}" if len(lines) > 1 else ""))
    old = git(["rev-parse", branch], repo)
    sha = git(["commit-tree", lines[0], "-p", old, "-p", git(["rev-parse", source], repo), "-m", message], repo)
    git(["update-ref", f"refs/heads/{branch}", sha, old], repo)
    return sha


def move_branch(repo: Path, branch: str, sha: str) -> None:
    """Fast-forward a branch to sha, wherever it is checked out."""
    where = checked_out_at(repo, branch)
    if where is not None:
        if not is_clean(where):
            raise RepoError(f"{branch} has uncommitted changes in {where}; commit them first")
        git(["merge", "--quiet", "--ff-only", sha], where)
    else:
        git(["update-ref", f"refs/heads/{branch}", sha, git(["rev-parse", branch], repo)], repo)


def ensure_sprint_branch(code: Code, sprint_key: str) -> Path:
    """The sprint's integration worktree, started from develop; develop's newer commits (your own changes in the project
    folder, sprints finished meanwhile) are merged into it, so the next task starts from the latest code."""
    if not code.direct:
        from app.services import project_repo
        project_repo.pull(code)
    path = code.sprint_path(sprint_key)
    branch = f"sprint/{sprint_key}"
    created = False
    with lock_for(code.project_id):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            args = ["worktree", "add", "--quiet", str(path)]
            git(["worktree", "prune"], code.repo, check=False)
            git(args + ([branch] if branch_exists(code.repo, branch) else ["-b", branch, DEVELOP]), code.repo)
            created = True
        if branch_exists(code.repo, DEVELOP) and not is_ancestor(code.repo, DEVELOP, branch):
            try:
                merge_into(code.repo, branch, DEVELOP, f"Merge develop into {branch}")
                created = True
            except RepoError:  # the sprint goes on from its own code; the conflict shows when it is finished
                pass
    if created:
        publish(code)
    return path


def task_worktree(code: Code, task_key: str, sprint_branch: str) -> "TaskWorkspace":
    path = code.task_path(task_key)
    branch = code.task_branch(task_key)
    with lock_for(code.project_id):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            git(["worktree", "prune"], code.repo, check=False)
            git(["worktree", "add", "--quiet", str(path)] + ([branch] if branch_exists(code.repo, branch)
                                                              else ["-b", branch, sprint_branch]), code.repo)
    return TaskWorkspace(path, task_key, branch, code)


def merge_task(code: Code, sprint_key: str, task_key: str) -> str:
    """Merge the task branch into sprint/SP-n. On conflict nothing changes and RepoError names the files."""
    path = code.sprint_path(sprint_key)
    broken = tree_marker_files(code.repo, code.task_branch(task_key))
    if broken:
        raise RepoError(f"{task_key} still has unresolved conflict markers in {', '.join(broken)}: send it back to the "
                        f"developer (or fix them with Claude Code) before it joins sprint/{sprint_key}")
    with lock_for(code.project_id):
        result = subprocess.run(["git", *GIT_IDENTITY, "-c", "safe.directory=*", "merge", "--no-ff", "--quiet", "-m",
                                 f"Merge {task_key} into sprint/{sprint_key}", code.task_branch(task_key)],
                                cwd=path, capture_output=True, text=True, timeout=120, umask=0,
                                env={"PATH": "/usr/bin:/bin", "HOME": str(path), "GIT_CONFIG_NOSYSTEM": "1"})
        if result.returncode != 0:
            left = resolve_simple_conflicts(path)  # .gitignore, lock files, generated files
            if left:
                git(["merge", "--abort"], path, check=False)
                raise RepoError(f"{task_key} conflicts with sprint/{sprint_key}"
                                + (f": {', '.join(left)}" if left else ""))
            git(["commit", "--quiet", "--no-edit"], path)
        sha = git(["rev-parse", "HEAD"], path)
    publish(code)
    return sha


def finish_sprint(code: Code, sprint_key: str) -> str | None:
    """The finished sprint's code joins develop ("Merge sprint/SP-n into develop"); the next sprints start from it."""
    branch = f"sprint/{sprint_key}"
    if not branch_exists(code.repo, branch):
        return None
    if not code.direct:
        from app.services import project_repo
        project_repo.pull(code)
    with lock_for(code.project_id):
        sha = merge_into(code.repo, DEVELOP, branch, f"Merge {branch} into {DEVELOP}")
    publish(code)
    return sha


def reset_sprint(code: Code, sprint_key: str, task_keys: list[str], base: str = DEVELOP) -> None:
    """Start a sprint's code again from develop: its task worktrees and branches are removed and sprint/SP-n is reset
    to develop."""
    repo = code.repo
    with lock_for(code.project_id):
        for key in task_keys:
            path = code.task_path(key)
            if path.exists():
                git(["worktree", "remove", "--force", str(path)], repo, check=False)
                shutil.rmtree(path, ignore_errors=True)
            git(["branch", "-D", code.task_branch(key)], repo, check=False)
        git(["worktree", "prune"], repo, check=False)
        sprint_path = code.sprint_path(sprint_key)
        if sprint_path.exists():
            git(["reset", "--quiet", "--hard", base], sprint_path)
            git(["clean", "-fdq"], sprint_path, check=False)
        elif branch_exists(repo, f"sprint/{sprint_key}"):
            git(["branch", "-f", f"sprint/{sprint_key}", base], repo)
    publish(code)


def remove_sprint(code: Code, sprint_key: str) -> None:
    with lock_for(code.project_id):
        path = code.sprint_path(sprint_key)
        if path.exists():
            git(["worktree", "remove", "--force", str(path)], code.repo, check=False)
        git(["worktree", "prune"], code.repo, check=False)
        git(["branch", "-D", f"sprint/{sprint_key}"], code.repo, check=False)
    publish(code)


class TaskWorkspace:
    def __init__(self, root: Path, task_key: str, branch: str, code: Code | None = None):
        self.root = root.resolve()
        self.task_key = task_key
        self.branch = branch
        self.code = code
        self.conflicts: list[str] = []  # files left in conflict when the sprint's latest work was merged in

    @property
    def subpath(self) -> str:
        return str(self.root.relative_to(workspace_root()))

    def mount(self) -> dict:
        """What the Docker sandbox mounts at /workspace: a subpath of the workspace volume (isolated mode), or the
        worktree in the project folder on the host (direct mode)."""
        root = workspace_root()
        if self.root == root or root in self.root.parents:
            return {"subpath": self.subpath}
        from app.services import project_files
        host = project_files.host_path(self.root) if project_files.enabled() else None
        if not host:
            raise RuntimeError("The task works in the project folder: PROJECT_FILES_HOST_PATH is needed for the sandbox")
        return {"host_path": host}

    def _safe(self, path: str) -> Path:
        relative = policy.check_relative_path(path)
        target = (self.root / relative).resolve()  # follows symlinks: a link pointing outside is caught here
        if target != self.root and self.root not in target.parents:
            raise policy.PolicyError(f"{path} is outside the task workspace")
        return target

    def read_file(self, path: str, limit: int = 40_000) -> str:
        """A text file. A binary file (an image, an archive) is refused: its bytes are no use to an agent as text, and
        the NUL bytes in them cannot be stored in the database."""
        target = self._safe(path)
        if not target.is_file() or is_secret_file(target.name):
            raise policy.PolicyError(f"{path} cannot be read")
        if self.is_binary(path):
            raise policy.PolicyError(f"{path} is a binary file ({target.stat().st_size:,} bytes)")
        return target.read_text(errors="replace")[:limit].replace("\x00", "")

    def is_binary(self, path: str) -> bool:
        with open(self._safe(path), "rb") as handle:
            return b"\x00" in handle.read(8192)

    def write_file(self, path: str, content: str) -> None:
        target = self._safe(path)
        if (self.root / policy.check_relative_path(path)).is_symlink():
            raise policy.PolicyError(f"{path} is a symbolic link")
        if is_secret_file(target.name):
            raise policy.PolicyError(f"{path}: agents do not write secret files")
        if len(content.encode()) > MAX_FILE_BYTES:
            raise policy.PolicyError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def write_bytes(self, path: str, data: bytes) -> None:
        """A binary file (the owner's selected graphics), with the same safety checks as write_file."""
        target = self._safe(path)
        if (self.root / policy.check_relative_path(path)).is_symlink():
            raise policy.PolicyError(f"{path} is a symbolic link")
        if is_secret_file(target.name):
            raise policy.PolicyError(f"{path}: agents do not write secret files")
        if len(data) > MAX_FILE_BYTES:
            raise policy.PolicyError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def delete_file(self, path: str) -> None:
        target = self._safe(path)
        if target.is_file():
            target.unlink()

    def list_files(self, limit: int = 400) -> list[str]:
        files = []
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root)
            if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file() or is_secret_file(path.name):
                continue
            files.append(str(rel))
            if len(files) >= limit:
                break
        return files

    def diff(self, base: str) -> tuple[list[str], str]:
        ensure_excludes(self.root)
        untrack_generated(self.root)
        git(["add", "-A"], self.root)
        changed = [line for line in git(["diff", "--cached", "--name-only", base], self.root).splitlines() if line]
        return changed, policy.tail(git(["diff", "--cached", base], self.root), 200_000)

    def commit(self, message: str) -> str | None:
        if self.task_key not in message:
            raise policy.PolicyError(f"The commit message must contain the task key {self.task_key}")
        current = git(["symbolic-ref", "--short", "HEAD"], self.root)
        if current != self.branch:
            raise policy.PolicyError(f"Commits go to {self.branch} only, not {current}")
        ensure_excludes(self.root)
        untrack_generated(self.root)  # (build output committed before the exclude existed leaves the branch)
        git(["add", "-A"], self.root)
        if not git(["status", "--porcelain"], self.root):
            return None
        changed = git(["diff", "--cached", "--name-only", "HEAD"], self.root, check=False).splitlines()
        broken = marker_files(self.root, [p for p in changed if p])
        if broken:  # (a merge left for the developer to resolve, never finished)
            raise policy.PolicyError(f"Unresolved conflict markers (<<<<<<< ... >>>>>>>) in {', '.join(broken)}: "
                                     f"resolve them before this is committed")
        git(["commit", "--quiet", "-m", message], self.root)
        sha = git(["rev-parse", "HEAD"], self.root)
        publish(self.code)
        return sha

    def head(self) -> str:
        return git(["rev-parse", "HEAD"], self.root)
