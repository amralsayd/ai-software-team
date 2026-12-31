"""Filesystem and Git helpers for imported project workspaces."""
import os
import shutil
import subprocess
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from fastapi import HTTPException

from app.core.config import settings

ALLOWED_REPOSITORY_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}
LANGUAGE_EXTENSIONS = {
    ".py": "Python", ".php": "PHP", ".js": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".go": "Go",
    ".rs": "Rust", ".rb": "Ruby", ".cs": "C#", ".cpp": "C++", ".c": "C",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".vue": "Vue",
    ".dart": "Dart", ".swift": "Swift", ".kt": "Kotlin", ".sql": "SQL",
}
MAX_ARCHIVE_FILES = 20000
MAX_EXTRACTED_BYTES = 1_000_000_000
GIT_TIMEOUT_SECONDS = 300

# Files that commonly hold credentials. They are never extracted into, or kept in,
# an imported workspace, so agents cannot read them later.
SECRET_FILE_NAMES = {".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".htpasswd",
                     "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
SECRET_FILE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}
SAFE_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template", ".env.dist"}


def is_secret_file(filename: str) -> bool:
    name = filename.lower()
    if name in SAFE_ENV_TEMPLATES:
        return False
    if name in SECRET_FILE_NAMES or name.startswith(".env."):
        return True
    return PurePosixPath(name).suffix in SECRET_FILE_SUFFIXES


def workspace_root() -> Path:
    return Path(settings.workspace_root).resolve()


def workspace_for(project_id: uuid.UUID) -> Path:
    root = workspace_root()
    target = (root / str(project_id)).resolve()
    if root not in target.parents:
        raise HTTPException(status_code=400, detail="Invalid workspace path")
    return target


def uploads_dir() -> Path:
    path = workspace_root() / ".uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def validate_repository_url(repository_url: str) -> str:
    parsed = urlparse(repository_url.strip())
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_REPOSITORY_HOSTS:
        raise HTTPException(status_code=422, detail="Repository URL must be HTTPS on GitHub, GitLab, or Bitbucket")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(status_code=422, detail="Repository URL must not contain credentials, query parameters, or fragments")
    if not parsed.path.strip("/"):
        raise HTTPException(status_code=422, detail="Repository URL must include an owner and repository name")
    return repository_url.strip().removesuffix("/")


def run_git(args: list[str], cwd: Path | None = None, extra_env: dict[str, str] | None = None) -> str:
    """Run git non-interactively. `extra_env` carries auth config so tokens never appear in argv."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", **(extra_env or {})}
    try:
        result = subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True,
                                timeout=GIT_TIMEOUT_SECONDS, env=env)
        return result.stdout.strip()
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=408, detail="Git operation timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise HTTPException(status_code=422, detail=describe_git_error(exc.stderr or "")) from exc


AUTH_FAILURE_MARKERS = ("could not read username", "authentication failed", "repository not found",
                        "the requested url returned error: 401", "the requested url returned error: 403",
                        "invalid username or password")


def describe_git_error(stderr: str) -> str:
    """Turn git stderr into a message safe and useful to show in the API."""
    lowered = stderr.lower()
    if any(marker in lowered for marker in AUTH_FAILURE_MARKERS):
        return ("Repository access denied: the repository does not exist, is private, or the credential "
                "is invalid or lacks read access. Check the URL, or attach a credential with read access.")
    if "remote branch" in lowered and "not found" in lowered:
        return "Branch not found in the repository"
    if "could not resolve host" in lowered:
        return "Could not reach the repository host (network or DNS problem)"
    # Drop progress lines that expose internal workspace paths.
    lines = [line for line in stderr.strip().splitlines() if not line.startswith("Cloning into")]
    return ("\n".join(lines) or "Git operation failed")[-2000:]


def clone_repository(url: str, branch: str | None, destination: Path, extra_env: dict[str, str] | None) -> None:
    args = ["git", "-c", "protocol.file.allow=never", "clone", "--depth", "1"]
    if branch:
        args.extend(["--branch", branch])
    args.extend([url, str(destination)])
    run_git(args, extra_env=extra_env)


def remove_secret_files_from_git_workspace(workspace: Path) -> list[str]:
    """Delete credential files from a cloned workspace and hide the deletion from git status."""
    removed: list[str] = []
    for current, dirs, filenames in os.walk(workspace):
        dirs[:] = [d for d in dirs if d != ".git"]
        for filename in filenames:
            if is_secret_file(filename):
                full = Path(current) / filename
                removed.append(full.relative_to(workspace).as_posix())
                full.unlink()
    if removed:
        tracked = run_git(["git", "ls-files", "--", *removed], cwd=workspace).splitlines()
        if tracked:
            run_git(["git", "update-index", "--skip-worktree", "--", *tracked], cwd=workspace)
    return sorted(removed)


def safe_extract_zip(archive_path: Path, destination: Path,
                     on_progress: Callable[[int, int], None] | None = None) -> list[str]:
    """Extract regular files only; reject unsafe paths and links; skip credential files.

    Returns the archive paths of skipped secret files. `on_progress(done, total)` is
    called as files are extracted.
    """
    destination.mkdir(parents=True, exist_ok=False)
    skipped_secrets: list[str] = []
    try:
        with zipfile.ZipFile(archive_path) as zipped:
            members = [info for info in zipped.infolist() if not info.is_dir()]
            if len(members) > MAX_ARCHIVE_FILES or sum(i.file_size for i in members) > MAX_EXTRACTED_BYTES:
                raise HTTPException(status_code=413, detail="Archive exceeds file-count or extracted-size limits")
            for info in members:
                member = PurePosixPath(info.filename)
                if member.is_absolute() or ".." in member.parts or not member.parts:
                    raise HTTPException(status_code=400, detail="Archive contains an unsafe file path")
                mode = (info.external_attr >> 16) & 0o170000
                if mode not in (0, 0o100000):
                    raise HTTPException(status_code=400, detail="Archive contains a link or special file")
            for index, info in enumerate(members, start=1):
                member = PurePosixPath(info.filename)
                if is_secret_file(member.name):
                    skipped_secrets.append(member.as_posix())
                else:
                    target = (destination / Path(*member.parts)).resolve()
                    if destination.resolve() not in target.parents:
                        raise HTTPException(status_code=400, detail="Archive contains an unsafe file path")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zipped.open(info) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output)
                if on_progress:
                    on_progress(index, len(members))
        return sorted(skipped_secrets)
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid ZIP archive") from exc


def inspect_workspace(root: Path) -> dict:
    ignored = {".git", "node_modules", "vendor", ".venv", "venv", "dist", "build", "__pycache__"}
    files: list[str] = []
    language_counts: dict[str, int] = {}
    readme_excerpt = None
    for current, dirs, filenames in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ignored]
        for filename in filenames:
            if is_secret_file(filename):
                continue
            full = Path(current) / filename
            files.append(full.relative_to(root).as_posix())
            language = LANGUAGE_EXTENSIONS.get(full.suffix.lower())
            if language:
                language_counts[language] = language_counts.get(language, 0) + 1
            if readme_excerpt is None and filename.lower() in {"readme.md", "readme.rst", "readme.txt"}:
                try:
                    readme_excerpt = full.read_text(encoding="utf-8", errors="replace")[:12000]
                except OSError:
                    pass
    languages = [name for name, _ in sorted(language_counts.items(), key=lambda item: (-item[1], item[0]))[:10]]
    return {"file_count": len(files), "detected_languages": languages,
            "readme_excerpt": readme_excerpt, "files": sorted(files)[:500]}
