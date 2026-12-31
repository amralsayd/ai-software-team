"""A version built into what you ship: for a part whose technology has a build (a Flutter app: an Android APK), the
version's tag is checked out in a worktree (builds/V-n) and built in the sandbox (no network; the image has the
SDKs and dependencies), and the file is kept with the version: releases/<tag>/<project>-<tag>.apk in the project
folder, downloadable from the version.

Kept in ProjectVersion.chosen["build"] = {"status": building | ready | failed | none, "parts": {part: {...}}}. It
starts by itself when a version is made, and again from the version ("Build again").
"""
import logging
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.execution import repo as repos
from app.models.backlog import ProjectVersion
from app.models.project import Project

log = logging.getLogger(__name__)
_running: set[str] = set()
_lock = threading.Lock()


def buildable(project: Project) -> list[str]:
    """The parts whose technology builds into something to ship."""
    from app.services import code_parts, stacks
    return [p["name"] for p in code_parts.parts(project) if (s := stacks.stack_of(project, p["name"])) and s.get("build")]


def view(version: ProjectVersion) -> dict | None:
    return (version.chosen or {}).get("build")


def start(db: Session, version: ProjectVersion, actor: str) -> dict:
    project = db.get(Project, version.project_id)
    if version.status != "ready" or not version.tag:
        raise HTTPException(status_code=409, detail="Only a ready version can be built")
    parts = buildable(project)
    if not parts:
        raise HTTPException(status_code=409, detail="The project's technology has no build (choose one in Code & run)")
    with _lock:
        if str(version.id) in _running:
            raise HTTPException(status_code=409, detail="This version is being built")
        _running.add(str(version.id))
    version.chosen = {**(version.chosen or {}), "build": {
        "status": "building", "by": actor, "started_at": datetime.now(timezone.utc).isoformat(),
        "parts": {p: {"status": "waiting"} for p in parts}}}
    db.commit()
    threading.Thread(target=_build, args=(version.id,), daemon=True, name=f"build-{version.number}").start()
    return view(version)


def start_quietly(version_id: uuid.UUID, actor: str) -> None:
    """After a version is made: build it when its technology has a build."""
    with SessionLocal() as db:
        version = db.get(ProjectVersion, version_id)
        if version is None or not buildable(db.get(Project, version.project_id)):
            return
        try:
            start(db, version, actor)
        except HTTPException as exc:
            log.warning("Version %s was not built: %s", version_id, exc.detail)


def _set(db: Session, version: ProjectVersion, part: str | None, **values) -> None:
    build = dict((version.chosen or {}).get("build") or {})
    if part is None:
        build.update(values)
    else:
        build["parts"] = {**build.get("parts", {}), part: {**build.get("parts", {}).get(part, {}), **values}}
    version.chosen = {**(version.chosen or {}), "build": build}
    db.commit()


def _build(version_id: uuid.UUID) -> None:
    from app.services import code_parts, stacks
    from app.services.versions import _note, project_folder
    from app.execution import sandbox
    try:
        with SessionLocal() as db:
            version = db.get(ProjectVersion, version_id)
            project = db.get(Project, version.project_id)
            failed = False
            for part in buildable(project):
                stack = stacks.stack_of(project, part)
                spec = stack["build"]
                code = code_parts.code(project, part)
                label = f"{part}: " if len(code_parts.parts(project)) > 1 else ""
                _set(db, version, part, status="building")
                _note(db, version, "info", f"🔨 {label}Building {spec['label']}: {' '.join(spec['command'])}")
                work = code.root / "builds" / f"V-{version.number}"
                try:
                    with repos.lock_for(project.id):
                        if work.exists():
                            repos.git(["worktree", "remove", "--force", str(work)], code.repo, check=False)
                            shutil.rmtree(work, ignore_errors=True)
                        repos.git(["worktree", "prune"], code.repo, check=False)
                        work.parent.mkdir(parents=True, exist_ok=True)
                        repos.git(["worktree", "add", "--quiet", "--detach", str(work), f"{version.tag}^{{commit}}"], code.repo)
                    ws = repos.TaskWorkspace(work, f"V-{version.number}", "", code)
                    result = stacks.run(sandbox.current(), ws, spec["command"], project, part, timeout=3000, build=True)
                    _note(db, version, "stdout", result.output[-6000:] or "(no output)")
                    made = next((work / a for a in spec["artifacts"] if (work / a).is_file()), None)
                    if result.exit_code != 0 or made is None:
                        raise RuntimeError(f"the build failed (exit code {result.exit_code})"
                                           + ("" if made or result.exit_code else ": no file was made"))
                    name = f"{project.machine_name}-{version.tag}{('-' + part) if label else ''}.{spec['extension']}"
                    target = project_folder(project) / "releases" / version.tag / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(made, target)
                    target.chmod(0o666)
                    size = target.stat().st_size
                    _set(db, version, part, status="ready", file=name, path=str(target), size=size,
                         seconds=round(result.duration_ms / 1000))
                    _note(db, version, "ok", f"✔ {label}{spec['label']}: {name} ({size / 1_048_576:.1f} MB, "
                                             f"{result.duration_ms / 1000:.0f} s), in releases/{version.tag}/")
                except Exception as exc:  # noqa: BLE001  (each part reports its own failure)
                    failed = True
                    log.warning("Build of %s failed: %s", version.name, exc)
                    _set(db, version, part, status="failed", error=str(exc)[:1000])
                    _note(db, version, "error", f"{label}{spec['label']} was not built: {exc}")
                finally:
                    with repos.lock_for(project.id):
                        repos.git(["worktree", "remove", "--force", str(work)], code.repo, check=False)
                        shutil.rmtree(work, ignore_errors=True)
            _set(db, version, None, status="failed" if failed else "ready",
                 finished_at=datetime.now(timezone.utc).isoformat())
    finally:
        with _lock:
            _running.discard(str(version_id))


def artifact(db: Session, version: ProjectVersion, part: str | None = None) -> tuple[Path, str]:
    build = view(version) or {}
    items = build.get("parts") or {}
    item = items.get(part) if part else next((v for v in items.values() if v.get("status") == "ready"), None)
    if not item or item.get("status") != "ready" or not Path(item.get("path", "")).is_file():
        raise HTTPException(status_code=404, detail="This version has no built app (yet)")
    return Path(item["path"]), item["file"]


def recover_interrupted() -> int:
    """Builds that a server restart ended."""
    count = 0
    with SessionLocal() as db:
        for version in db.query(ProjectVersion).filter(ProjectVersion.status == "ready").all():
            build = (version.chosen or {}).get("build") or {}
            if build.get("status") == "building":
                build = {**build, "status": "failed", "error": "Interrupted by a server restart; build again",
                         "parts": {k: ({**v, "status": "failed"} if v.get("status") in ("waiting", "building") else v)
                                   for k, v in (build.get("parts") or {}).items()}}
                version.chosen = {**version.chosen, "build": build}
                count += 1
        db.commit()
    return count
