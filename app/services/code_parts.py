"""How a project's code is kept and run (Project.code_settings).

    mode    isolated: the agents work on a copy in the Docker workspace volume, and every change is pushed to the
                      project folder's repository with Git (for code that needs the Docker sandbox, e.g. mobile apps);
            direct:   the agents work in the project folder's repository itself (worktrees in .worktrees/).
    parts   the sub-projects: each its own folder in <project folder>/source with its own Git repository
            (e.g. backend, mobile, web). One part with folder "" is source/ itself (the usual case).
    run     for each part, how to run it: prerequisites, setup, run, test, build, deploy, environment, notes.
            It goes into each version (HOW-TO-RUN.md) and into the agents' context.
    stack   for each part, the technology it is built with (app/services/stacks.py): a Flutter mobile app, a website...

A task works in one part (Task.part; none = the first part).
"""
import json
import re
import uuid
from pathlib import Path

from fastapi import HTTPException

from app.execution import repo as repos

MODES = ("isolated", "direct")
RUN_FIELDS = ("prerequisites", "setup", "run", "test", "build", "deploy", "environment", "notes")
RUN_LABELS = {"prerequisites": "Prerequisites", "setup": "Set up", "run": "Run", "test": "Test", "build": "Build",
              "deploy": "Deploy", "environment": "Environment variables", "notes": "Notes"}
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DEFAULT_PART = {"name": "app", "folder": "", "description": ""}


def settings_of(project) -> dict:
    raw = project.code_settings or {}
    parts = [{"name": p.get("name"), "folder": p.get("folder", ""), "description": p.get("description", "")}
             for p in raw.get("parts") or [] if p.get("name")] or [dict(DEFAULT_PART)]
    return {"mode": raw.get("mode") if raw.get("mode") in MODES else "isolated", "parts": parts,
            "run": {p["name"]: {k: (raw.get("run") or {}).get(p["name"], {}).get(k, "") for k in RUN_FIELDS}
                    for p in parts}}


def parts(project) -> list[dict]:
    return settings_of(project)["parts"]


def part_named(project, name: str | None) -> dict:
    all_parts = parts(project)
    if not name:
        return all_parts[0]
    for part in all_parts:
        if part["name"] == name:
            return part
    return all_parts[0]  # a part that was removed: its tasks belong to the first one


def code(project, part: str | None = None) -> repos.Code:
    from app.services.versions import project_folder
    settings = settings_of(project)
    chosen = part_named(project, part)
    first = chosen["name"] == settings["parts"][0]["name"]
    folder = project_folder(project)
    from app.services import layout
    target = layout.source_path(folder, chosen["folder"])
    if settings["mode"] == "direct":
        return repos.Code(project.id, chosen["name"], chosen["folder"], "direct", folder / ".worktrees" / chosen["name"],
                          target, target, first)
    root = repos.dev_root(project.id) if first else repos.dev_root(project.id) / "parts" / chosen["name"]
    return repos.Code(project.id, chosen["name"], chosen["folder"], "isolated", root, root / "repo", target, first)


def all_codes(project) -> list[repos.Code]:
    return [code(project, p["name"]) for p in parts(project)]


def code_for_task(db, task) -> repos.Code:
    from app.models.project import Project
    return code(db.get(Project, task.project_id), task.part)


def guess_part(project, *texts: str) -> str | None:
    """The part a new task most likely belongs to: the one whose name or folder its text mentions (None: the first)."""
    all_parts = parts(project)
    if len(all_parts) < 2:
        return None
    text = " ".join(t or "" for t in texts).lower()
    for part in all_parts:
        if re.search(rf"\b{re.escape(part['name'])}\b", text) or (part["folder"] and part["folder"].lower() in text):
            return part["name"]
    kind = (texts[-1] or "").lower() if texts else ""
    likely = {"backend": ("backend", "api", "server"), "frontend": ("web", "frontend", "mobile", "app", "client"),
              "ux": ("web", "frontend", "mobile", "app", "client")}.get(kind, ())
    for word in likely:
        for part in all_parts:
            if word in part["name"] or word in part["folder"].lower():
                return part["name"] if part["name"] != all_parts[0]["name"] else None
    return None


# --- changing the settings --------------------------------------------------------------------------------------

def _has_code(project) -> bool:
    return any(repos.has_commits(c.repo) for c in all_codes(project))


def _busy(db, project) -> list[str]:
    from sqlalchemy import select
    from app.models.backlog import Task
    return [t.key for t in db.scalars(select(Task).where(Task.project_id == project.id,
                                                         Task.status.in_(("in_progress", "code_review", "testing",
                                                                          "bug_reported", "qa"))))]


def update(db, project, payload: dict, actor: str) -> dict:
    from app.services.audit import record_audit
    before = settings_of(project)
    after = {"mode": payload.get("mode", before["mode"]), "parts": payload.get("parts", before["parts"]),
             "run": {**before["run"], **(payload.get("run") or {})}}
    if after["mode"] not in MODES:
        raise HTTPException(status_code=422, detail=f"The work mode is one of {', '.join(MODES)}")
    seen, folders = set(), set()
    clean = []
    for part in after["parts"]:
        name = (part.get("name") or "").strip().lower()
        folder = (part.get("folder") or "").strip().strip("/")
        if not NAME.match(name):
            raise HTTPException(status_code=422, detail=f"{name or 'A part'}: a name is lowercase letters, digits, - and _")
        if folder and (not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$", folder) or folder.startswith(".")):
            raise HTTPException(status_code=422, detail=f"{folder}: a folder is one name (letters, digits, . - _)")
        if name in seen or (folder and folder in folders):
            raise HTTPException(status_code=422, detail=f"{name}: two parts cannot share a name or a folder")
        seen.add(name)
        folders.add(folder)
        clean.append({"name": name, "folder": folder, "description": (part.get("description") or "").strip()[:500]})
    if not clean:
        raise HTTPException(status_code=422, detail="A project has at least one part")
    expanding = len(before["parts"]) == 1 and not before["parts"][0]["folder"] and len(clean) > 1
    if expanding and clean[0]["name"] == before["parts"][0]["name"] and not clean[0]["folder"]:
        clean[0]["folder"] = clean[0]["name"]  # the first sub-project gets its own folder (the layout expands)
        folders.add(clean[0]["folder"])
    if len(clean) > 1 and any(not p["folder"] for p in clean):
        raise HTTPException(status_code=422, detail="With more than one part, each part needs its own folder")
    if len(clean) > 1 and len({p["folder"] for p in clean}) != len(clean):
        raise HTTPException(status_code=422, detail="Two parts cannot share a folder")
    if len(clean) > 12:
        raise HTTPException(status_code=422, detail="At most 12 parts")
    run = {}
    for part in clean:
        given = after["run"].get(part["name"]) or {}
        run[part["name"]] = {k: str(given.get(k) or "")[:8000] for k in RUN_FIELDS}
    layout_changed = [(p["name"], p["folder"]) for p in clean] != [(p["name"], p["folder"]) for p in before["parts"]]
    kept = {(p["name"], p["folder"]) for p in before["parts"]}
    if (layout_changed or after["mode"] != before["mode"]) and _has_code(project):
        busy = _busy(db, project)
        if busy:
            raise HTTPException(status_code=409, detail=f"Agents are working on {', '.join(busy)}: change how the "
                                                        "code is kept when no task is in progress, review or testing")
        removed = [p for p in before["parts"] if (p["name"], p["folder"]) not in {(c["name"], c["folder"]) for c in clean}
                   and not (expanding and p["name"] == clean[0]["name"])]  # (the first one moving to its folder)
        if removed and any(repos.has_commits(code(project, p["name"]).repo) for p in removed):
            raise HTTPException(status_code=409, detail="A part that already has code cannot be removed or moved: "
                                                        f"{', '.join(p['name'] for p in removed)}")
    if after["mode"] != before["mode"] and _has_code(project):
        from app.services import project_repo
        problem = project_repo.switch_mode(project, before["mode"], after["mode"])
        if problem:
            raise HTTPException(status_code=409, detail=problem)
    from app.services import stacks
    before_stack = stacks.settings(project)
    try:
        stack = stacks.clean({**before_stack, **(payload.get("stack") or {})}, [p["name"] for p in clean])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if expanding:  # the first sub-project's code moves to its own folder, with all its history
        from app.services import layout
        from app.services.versions import project_folder
        layout.expand(project_folder(project), clean[0]["folder"])
    project.code_settings = {**(project.code_settings or {}), "mode": after["mode"], "parts": clean, "run": run,
                             "stack": stack}
    if expanding:
        from app.services import project_knowledge  # what was about the first sub-project moves with it
        project_knowledge.on_expand(db, project, clean[0]["name"])
    record_audit(db, actor=actor, action="project.code_settings", entity_type="project", entity_id=project.id,
                 project_id=project.id, before={**before, "stack": before_stack}, after=project.code_settings)
    db.commit()
    from app.services import project_docs
    project_docs.touch(project.id)
    return overview(project)


# --- what the page shows ----------------------------------------------------------------------------------------

def _branches(c: repos.Code) -> dict:
    repo = c.target
    if not repos.has_commits(repo):
        return {"exists": False}
    refs = repos.git(["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/tags"], repo, check=False).split()
    head = repos.git(["symbolic-ref", "--quiet", "--short", "HEAD"], repo, check=False)
    last = repos.git(["log", "-1", "--format=%h %s (%cr)", "develop" if "develop" in refs else "HEAD"], repo, check=False)
    tags = repos.git(["tag", "--list"], repo, check=False).split()
    top = repos.git(["ls-tree", "--name-only", "develop" if "develop" in refs else "HEAD"], repo, check=False).split("\n")
    return {"exists": True, "checked_out": head, "last_commit": last, "top": [t for t in top if t],
            "branches": [r for r in refs if r not in tags], "tags": sorted(tags, key=lambda t: (len(t), t))}


def overview(project) -> dict:
    from app.services import project_files, stacks
    settings = settings_of(project)
    stack_settings = stacks.settings(project)
    shown = []
    for p in settings["parts"]:
        c = code(project, p["name"])
        host = project_files.host_path(c.target) if project_files.enabled() else None
        shown.append({**p, "path": str(c.target), "host_path": host, "work_path": str(c.root),
                      "repository": _branches(c), "run": settings["run"][p["name"]],
                      "stack": stack_settings[p["name"]]})
    from app.services import sub_projects
    return {"mode": settings["mode"], "parts": shown, "fields": [{"key": k, "label": RUN_LABELS[k]} for k in RUN_FIELDS],
            "presets": stacks.presets_view(), "proposals": sub_projects.proposals(project),
            "layout": "expanded" if len(settings["parts"]) > 1 else "simple"}


# --- how to run ---------------------------------------------------------------------------------------------------

def run_markdown(project, part: str | None = None) -> str:
    settings = settings_of(project)
    chosen = part_named(project, part)
    run = settings["run"][chosen["name"]]
    if not any(run.values()):
        return ""
    title = project.name if len(settings["parts"]) == 1 else f"{project.name} · {chosen['name']}"
    lines = [f"# How to run {title}", ""]
    for key in RUN_FIELDS:
        if run[key].strip():
            lines += [f"## {RUN_LABELS[key]}", "", run[key].strip(), ""]
    return "\n".join(lines)


def run_context(project, part: str | None = None) -> str:
    text = run_markdown(project, part)
    return f"# How this project is run (from the project's settings)\n{text.split(chr(10), 2)[-1]}\n" if text else ""


def _read(repo: Path, ref: str, path: str) -> str | None:
    out = repos.git(["show", f"{ref}:{path}"], repo, check=False)
    return out or None


def suggest(project, part: str | None = None) -> dict:
    """How to run the part, read from its code (package.json, requirements, pubspec.yaml, Dockerfile, …): a draft
    the owner checks and edits."""
    c = code(project, part)
    repo = c.target if repos.has_commits(c.target) else c.repo
    if not repos.has_commits(repo):
        return {k: "" for k in RUN_FIELDS} | {"found": []}
    ref = "develop" if repos.branch_exists(repo, "develop") else "HEAD"
    files = set(repos.git(["ls-tree", "-r", "--name-only", ref], repo, check=False).splitlines())
    pre, setup, run, test, build, deploy, env, found = [], [], [], [], [], [], [], []
    if "package.json" in files:
        found.append("package.json")
        try:
            scripts = json.loads(_read(repo, ref, "package.json") or "{}").get("scripts", {})
        except ValueError:
            scripts = {}
        manager = "pnpm" if "pnpm-lock.yaml" in files else "yarn" if "yarn.lock" in files else "npm"
        pre.append("Node.js (LTS) and " + manager)
        setup.append(f"{manager} install")
        for name in ("dev", "start", "serve"):
            if name in scripts:
                run.append(f"{manager} run {name}" if manager != "npm" or name != "start" else "npm start")
                break
        if "test" in scripts:
            test.append(f"{manager} test")
        if "build" in scripts:
            build.append(f"{manager} run build")
    if "pubspec.yaml" in files:
        found.append("pubspec.yaml")
        pre.append("Flutter SDK (and Android Studio or Xcode for a device or emulator)")
        setup.append("flutter pub get")
        run.append("flutter run")
        test.append("flutter test")
        build += ["flutter build apk --release", "flutter build ios --release (on macOS)"]
    python = [f for f in ("requirements.txt", "pyproject.toml", "Pipfile") if f in files]
    if python:
        found += python
        pre.append("Python 3.11+")
        setup += ["python -m venv .venv", "source .venv/bin/activate",
                  "pip install -r requirements.txt" if "requirements.txt" in python else "pip install -e ."]
        text = " ".join(_read(repo, ref, f) or "" for f in python).lower()
        main = next((f for f in ("app/main.py", "main.py", "app.py", "manage.py") if f in files), None)
        if "fastapi" in text and main:
            run.append(f"uvicorn {main[:-3].replace('/', '.')}:app --reload")
        elif "django" in text and "manage.py" in files:
            run.append("python manage.py runserver")
        elif "flask" in text:
            run.append("flask run")
        elif main:
            run.append(f"python {main}")
        if "pytest" in text or any(f.startswith("tests/") for f in files):
            test.append("pytest")
    if "go.mod" in files:
        found.append("go.mod")
        pre.append("Go")
        run.append("go run .")
        test.append("go test ./...")
        build.append("go build ./...")
    if "pom.xml" in files or "build.gradle" in files or "build.gradle.kts" in files:
        gradle = "pom.xml" not in files
        found.append("build.gradle" if gradle else "pom.xml")
        pre.append("Java (JDK 17+)")
        test.append("./gradlew test" if gradle else "mvn test")
        build.append("./gradlew build" if gradle else "mvn package")
    if "composer.json" in files:
        found.append("composer.json")
        pre.append("PHP and Composer")
        setup.append("composer install")
    compose = next((f for f in ("docker-compose.yml", "compose.yml", "docker-compose.yaml", "compose.yaml") if f in files), None)
    if compose:
        found.append(compose)
        pre.append("Docker with Compose")
        run.insert(0, "docker compose up --build")
    elif "Dockerfile" in files:
        found.append("Dockerfile")
        pre.append("Docker")
        build.append(f"docker build -t {project.machine_name} .")
        deploy.append(f"docker run -p 8000:8000 {project.machine_name}")
    if "index.html" in files and not run:
        found.append("index.html")
        run.append("python -m http.server 8000   # then open http://localhost:8000")
    for example in (".env.example", ".env.sample", ".env.template"):
        if example in files:
            found.append(example)
            setup.append(f"cp {example} .env   # then fill in the values")
            names = re.findall(r"^([A-Z][A-Z0-9_]+)=", _read(repo, ref, example) or "", re.M)
            env += [f"{n}" for n in names[:30]]
            break
    if c.folder:
        setup.insert(0, f"cd {c.folder}")
    join = lambda items: "\n".join(dict.fromkeys(items))  # noqa: E731
    return {"prerequisites": join(pre), "setup": join(setup), "run": join(run), "test": join(test),
            "build": join(build), "deploy": join(deploy), "environment": join(env), "notes": "", "found": found}


def finish_sprint(project, sprint_key: str) -> list[str]:
    """The finished sprint joins develop in every part that has its branch; what happened, one line per part."""
    lines = []
    for c in all_codes(project):
        if not repos.has_commits(c.repo):
            continue
        label = "" if len(parts(project)) == 1 else f"{c.part}: "
        try:
            sha = repos.finish_sprint(c, sprint_key)
            if sha:
                lines.append(f"ok:{label}sprint/{sprint_key} merged into develop ({sha[:8]})")
        except repos.RepoError as exc:
            lines.append(f"error:{label}sprint/{sprint_key} could not join develop: {exc}")
    return lines


def task_part_view(project, task) -> dict | None:
    all_parts = parts(project)
    if len(all_parts) < 2:
        return None
    return {"current": part_named(project, task.part)["name"], "choices": [p["name"] for p in all_parts]}


