"""The platform's ability to work with any technology: stack profiles, made on demand.

A stack profile describes one technology completely enough for the platform to build its environment and work in
it: what the product is and what is delivered (an app, a website, a service, a script...), the rules every agent
follows, a Dockerfile for the sandbox, the commands to install dependencies (the only step with network), test, start
the app (the first version, with hello-world files) and build each version, how to run it, and its limits.

Nothing is predefined or downloaded in advance. When a project needs a technology:
  1. you choose one from the catalog, or describe one ("Laravel 11 with MySQL", "a SwiftUI iOS app") and the
     Environment Engineer agent drafts its profile (or you write it); you review and edit it;
  2. you approve the build: only then is the Dockerfile built (its base image and tools are downloaded at that moment);
  3. the platform proves the environment: it starts the hello-world app in it and runs its tests; on failure the
     profile stays "failed" with the log, to fix and build again;
  4. a ready profile is used by every phase (app/services/stacks.py), and by later projects with the same technology.

The technologies the platform already worked with before this (Flutter, website, Python) are the first entries, with
the environments already on this machine.
"""
import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.stack import StackProfile

log = logging.getLogger(__name__)
KEY = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}$")
DELIVERABLES = ("app", "website", "service", "script", "library", "other")
FIELDS = ("label", "product", "summary", "rules", "deliverable", "dockerfile", "writable", "memory_mb",
          "install_command", "test_command", "create_commands", "hello_files", "started_marker", "build", "run", "limits")
_cache: dict = {"at": 0.0, "items": None, "generation": 0}
_lock = threading.Lock()
_refresh = threading.Lock()


# --- the catalog --------------------------------------------------------------------------------------------------

def _as_dict(p: StackProfile) -> dict:
    return {"key": p.key, "label": p.label, "product": p.product, "summary": p.summary, "rules": list(p.rules or []),
            "deliverable": p.deliverable, "dockerfile": p.dockerfile, "image": p.image, "writable": p.writable,
            "memory_mb": p.memory_mb, "install_command": list(p.install_command or []),
            "test_command": list(p.test_command or []), "create_commands": list(p.create_commands or []),
            "hello_files": dict(p.hello_files or {}), "started_marker": p.started_marker, "build": p.build,
            "run": dict(p.run or {}), "limits": p.limits, "status": p.status, "source": p.source, "request": p.request,
            "template": bool(p.create_commands or p.hello_files or p.source == "builtin"),
            "log": list(p.log or [])[-40:], "created_by": p.created_by, "updated_at": p.updated_at}


def ensure_builtins(db: Session) -> None:
    """The technologies the platform already had environments for become catalog entries (no download)."""
    from app.services.stacks import BUILTINS
    existing = {p.key: p for p in db.scalars(select(StackProfile))}
    for key, b in BUILTINS.items():
        row = existing.get(key)
        if row is None:
            db.add(StackProfile(key=key, source="builtin", status="ready", created_by="platform",
                                **{f: b[f] for f in FIELDS if f in b}, image=b["image"]))
        elif row.source == "builtin":  # (built-in entries follow the code: improved rules reach the agents)
            for f in FIELDS:
                if f in b and getattr(row, f) != b[f]:
                    setattr(row, f, b[f])
            if row.image != b["image"]:
                row.image = b["image"]
    db.commit()


def invalidate(*, drop: bool = False) -> None:
    """After a change: the next read loads the catalog again (the copy stays for the threads that cannot wait)."""
    with _lock:
        _cache.update(at=0.0, generation=_cache["generation"] + 1)
        if drop:
            _cache["items"] = None


def catalog() -> dict[str, dict]:
    """Every profile by key (refreshed every few seconds and after each change).

    Callers usually hold a database connection of their own, so only one thread at a time reads the catalog with a
    second one, and the others keep the copy they have: many requests at once must not each wait for a second
    connection from the pool (they would hold all of it and wait for each other)."""
    with _lock:
        items = _cache["items"]
        if items is not None and time.monotonic() - _cache["at"] < 10:
            return items
    if not _refresh.acquire(blocking=items is None):
        return items
    try:
        with _lock:
            if _cache["items"] is not None and time.monotonic() - _cache["at"] < 10:
                return _cache["items"]
            generation = _cache["generation"]
        with SessionLocal() as db:
            ensure_builtins(db)
            items = {p.key: _as_dict(p) for p in db.scalars(select(StackProfile).order_by(StackProfile.created_at))}
        with _lock:  # (a change made while it was read: read again next time)
            _cache.update(items=items, at=time.monotonic() if generation == _cache["generation"] else 0.0)
        return items
    finally:
        _refresh.release()


def get(db: Session, key: str) -> StackProfile:
    ensure_builtins(db)
    profile = db.scalar(select(StackProfile).where(StackProfile.key == key))
    if profile is None:
        raise HTTPException(status_code=404, detail=f"No technology {key}")
    return profile


def view(p: StackProfile) -> dict:
    return _as_dict(p)


def _note(db: Session, p: StackProfile, stream: str, text: str) -> None:
    p.log = [*(p.log or []), {"at": datetime.now(timezone.utc).isoformat(), "stream": stream, "text": text[-4000:]}][-80:]
    db.commit()


# --- drafting -----------------------------------------------------------------------------------------------------

def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:38]
    return slug if slug and slug[0].isalnum() else "stack"


def _clean(data: dict) -> dict:
    out = {}
    for f in FIELDS:
        if f in data and data[f] is not None:
            out[f] = data[f]
    if "deliverable" in out and out["deliverable"] not in DELIVERABLES:
        out["deliverable"] = "other"
    for f in ("install_command", "test_command"):
        if f in out and (not isinstance(out[f], list) or not all(isinstance(a, str) for a in out[f])):
            raise HTTPException(status_code=422, detail=f"{f}: a list of words (one program and its arguments)")
    if "create_commands" in out and not (isinstance(out["create_commands"], list) and all(
            isinstance(c, list) and all(isinstance(a, str) for a in c) for c in out["create_commands"])):
        raise HTTPException(status_code=422, detail="create_commands: a list of commands, each a list of words")
    if "build" in out and out["build"] is not None:
        b = out["build"]
        if not (isinstance(b, dict) and isinstance(b.get("command"), list) and isinstance(b.get("artifacts"), list)):
            raise HTTPException(status_code=422, detail="build: {label, command: [...], artifacts: [...], extension}")
    if "memory_mb" in out:
        out["memory_mb"] = max(512, min(int(out["memory_mb"] or 2048), 8192))
    return out


def draft(db: Session, project, request: str, actor: str) -> StackProfile:
    """The Environment Engineer drafts a profile for the technology asked for; it waits for your review."""
    from app.agents.environment_specs import ENVIRONMENT_ENGINEER, check_profile
    from app.agents.runner import run_agent
    from app.models.workflow import WorkflowRun
    request = (request or "").strip()
    if len(request) < 3:
        raise HTTPException(status_code=422, detail="Describe the technology, e.g. 'Laravel 11 web app with MySQL'")
    ensure_builtins(db)
    run = WorkflowRun(project_id=project.id, workflow_type="stack_profile", status="running",
                      current_step=ENVIRONMENT_ENGINEER.key, state_snapshot={"request": request, "actor": actor})
    db.add(run)
    db.commit()
    known = ", ".join(f"{p.key} ({p.label})" for p in db.scalars(select(StackProfile)))
    context = (f"# Technology asked for\n{request}\n\n# The project\n{project.name}: {project.description or ''}\n\n"
               f"# Technologies the platform already has\n{known}\n")
    try:
        output, _ = run_agent(db, ENVIRONMENT_ENGINEER, project_id=project.id, workflow_run_id=run.id,
                              user_message=context, validate=check_profile)
    except Exception as exc:
        run.status = "failed"
        db.commit()
        raise HTTPException(status_code=502, detail=f"The Environment Engineer could not draft it: {exc}") from exc
    data = output.model_dump()
    key = _slug(data.pop("key", "") or request)
    taken = set(db.scalars(select(StackProfile.key)))
    base, n = key, 2
    while key in taken:
        key, n = f"{base[:35]}-{n}", n + 1
    hello = {f["path"]: f["content"] for f in data.pop("hello_files", []) or [] if f.get("path")}
    profile = StackProfile(key=key, source="agent", status="draft", request=request, created_by=actor,
                           **_clean({**data, "hello_files": hello}))
    db.add(profile)
    run.status, run.current_step = "succeeded", "done"
    db.commit()
    invalidate()
    return profile


def update(db: Session, key: str, data: dict, actor: str) -> StackProfile:
    """You edit a profile; a changed environment must be built again before projects use it."""
    p = get(db, key)
    if p.source == "builtin":
        raise HTTPException(status_code=409, detail="This technology came with the platform; describe a new one to change it")
    if p.status == "building":
        raise HTTPException(status_code=409, detail="It is being built")
    changes = _clean(data)
    rebuild = any(f in changes and changes[f] != getattr(p, f) for f in ("dockerfile", "install_command", "test_command",
                                                                         "create_commands", "hello_files"))
    for f, v in changes.items():
        setattr(p, f, v)
    if rebuild and p.status == "ready":
        p.status = "draft"
    _note(db, p, "info", f"Edited by {actor}" + (" (build it again)" if rebuild else ""))
    invalidate()
    return p


# --- building -----------------------------------------------------------------------------------------------------

def image_tag(p: StackProfile) -> str:
    import hashlib
    digest = hashlib.sha256(p.dockerfile.encode()).hexdigest()[:12]
    return f"ai-team-stack-{p.key}:{digest}"


def build(db: Session, key: str, actor: str) -> StackProfile:
    """Approved: build the environment (in the background), then prove it with the hello-world app."""
    from app.core.config import settings
    p = get(db, key)
    if p.status == "building":
        raise HTTPException(status_code=409, detail="It is being built")
    if p.source == "builtin":
        raise HTTPException(status_code=409, detail="This technology's environment came with the platform")
    if settings.execution_backend == "docker" and not p.dockerfile.strip():
        raise HTTPException(status_code=422, detail="The profile has no Dockerfile")
    p.status = "building"
    _note(db, p, "info", f"Build approved by {actor}")
    invalidate()
    threading.Thread(target=_build, args=(p.id,), daemon=True, name=f"stack-{p.key}").start()
    return p


def _build(profile_id: uuid.UUID) -> None:
    from app.core.config import settings
    with SessionLocal() as db:
        p = db.get(StackProfile, profile_id)
        try:
            if settings.execution_backend == "docker":
                tag = image_tag(p)
                _note(db, p, "info", f"Building {tag} (its base image and tools are downloaded now)")
                result = _executor_build(p.dockerfile, tag)
                _note(db, p, "stdout", result.get("output", ""))
                if not result.get("ok"):
                    raise RuntimeError(result.get("error") or "the image was not built")
                p.image = tag
            else:  # (process backend: commands run on this machine; nothing to build)
                p.image = ""
                _note(db, p, "info", "No Docker sandbox here (EXECUTION_BACKEND=process): the commands run as they are")
            db.commit()
            smoke = prove(db, p)
            _note(db, p, "ok", smoke)
            p.status = "ready"
        except Exception as exc:  # noqa: BLE001  (kept on the profile, to fix and build again)
            log.warning("Stack %s was not built: %s", p.key, exc)
            p.status = "failed"
            _note(db, p, "error", str(exc))
        db.commit()
        invalidate()


def _executor_build(dockerfile: str, tag: str) -> dict:
    import json
    import urllib.request
    from app.core.config import settings
    body = json.dumps({"dockerfile": dockerfile, "tag": tag}).encode()
    request = urllib.request.Request(settings.executor_url.rstrip("/") + "/build", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {settings.executor_token}"})
    try:
        with urllib.request.urlopen(request, timeout=3700) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": exc.read().decode(errors="replace")[:1000]}


def _render(text: str, values: dict) -> str:
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def prove(db: Session, p: StackProfile) -> str:
    """Start the hello-world app in the environment and run its tests, in a throwaway folder."""
    from app.execution import repo as repos
    from app.execution import sandbox
    from app.services.workspace import workspace_root
    folder = workspace_root() / ".dev" / "00000000-0000-0000-0000-000000000000" / "setup" / "app"
    shutil.rmtree(folder.parent.parent, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        subprocess_git = ["git", "init", "-q", "-b", "develop", str(folder)]
        import subprocess
        subprocess.run(subprocess_git, check=True, capture_output=True)
        ws = repos.TaskWorkspace(folder, "setup", "develop")
        profile = _as_dict(p)
        out = []
        for argv in run_steps(profile, "create"):
            result = sandbox.current().run(ws, argv["argv"], timeout=1800, image=profile["image"] or None,
                                           network=argv["network"], writable=profile["writable"],
                                           memory_mb=profile["memory_mb"])
            out.append(f"$ {' '.join(argv['argv'])} → {result.exit_code}")
            if result.exit_code != 0:
                raise RuntimeError(f"{' '.join(argv['argv'])} failed: {result.output[-1500:]}")
        values = {"name": "Hello", "idea": "The first version", "package": "hello_app"}
        for path, content in profile["hello_files"].items():
            ws.write_file(path, _render(content, values))
        for argv in run_steps(profile, "test"):
            result = sandbox.current().run(ws, argv["argv"], timeout=1800, image=profile["image"] or None,
                                           network=argv["network"], writable=profile["writable"],
                                           memory_mb=profile["memory_mb"])
            out.append(f"$ {' '.join(argv['argv'])} → {result.exit_code}")
            if result.exit_code != 0:
                raise RuntimeError(f"{' '.join(argv['argv'])} failed: {result.output[-1500:]}")
        return "The environment works: " + "; ".join(out)
    finally:
        shutil.rmtree(folder.parent.parent, ignore_errors=True)


def run_steps(profile: dict, what: str) -> list[dict]:
    """The commands of a phase, in order: install (with network) first where the profile has one."""
    install = [{"argv": profile["install_command"], "network": True}] if profile.get("install_command") else []
    if what == "create":
        return [{"argv": c, "network": _creates_from_registry(c)} for c in profile.get("create_commands") or []]
    if what == "test":
        return [*install, {"argv": profile["test_command"], "network": False}] if profile.get("test_command") else install
    if what == "build":
        build = profile.get("build") or {}
        return [*install, {"argv": build["command"], "network": False}] if build.get("command") else []
    return []


def _creates_from_registry(argv: list[str]) -> bool:
    """`composer create-project`, `npm create`, `npx create-*`... need the package registry: the network is allowed only
    for commands the executor recognises as installing packages."""
    from app.execution import policy
    return policy.is_install_command(argv)


# --- what the UI and the agents use -------------------------------------------------------------------------------

def catalog_view(include_drafts: bool = True) -> list[dict]:
    return [{k: v for k, v in p.items() if k != "log"} for p in catalog().values()
            if include_drafts or p["status"] == "ready"]
