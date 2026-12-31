"""Export and import of one project, and backup and restore of the whole system.

An archive is a ZIP file:
    manifest.json        kind ("project" or "system"), format, database version (Alembic revision), who and when, counts
    data/<table>.json    the rows of each table (UUIDs and times as text)
    files/<path>         files under the workspace, at their path relative to it

Project export: every row that belongs to the project (tables with project_id, and the rows that hang off them:
console lines, agent attempts, task dependencies, the project's agent skills) and its files (imported codebase,
the git repository, design files, uploaded assets, deliverables). Shared tables (users, roles, settings, credentials,
agent definitions) are not exported; members are recorded by username.

Project import: a new project. Every id gets a new value (in every column, inside JSON and in file paths), so a copy
can live next to the original or on another installation. Members are linked to users with the same username;
credentials are not carried; runs that were working are marked interrupted.

System backup: every table and every file of the workspace, saved in the workspace's .backups folder. Restore
replaces the database and the files with a backup's, after taking a backup of the current state; it is refused
while agents are working, and the database version must match.
"""
import base64
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath

from fastapi import HTTPException
from sqlalchemy import insert, or_, select, text, update
from sqlalchemy.orm import Session

import app.models  # noqa: F401  (every table is registered)
from app.db.base import Base
from app.services.workspace import workspace_root

log = logging.getLogger(__name__)
FORMAT = 1
SHARED_TABLES = {"agent_definitions", "app_settings", "repository_credentials", "roles", "users"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BACKUPS = ".backups"
RELEASES = ".project-releases"  # in a project archive: the releases from the project folder
NOT_BACKED_UP = {BACKUPS, ".uploads"}  # backups themselves, temporary uploads
BACKUP_NAME = re.compile(r"^backup-[0-9A-Za-z_.-]+\.zip$")
ACTIVE = ("queued", "running")


# --- rows <-> JSON -------------------------------------------------------------------------------------------------

def _tables():
    return list(Base.metadata.sorted_tables)  # parents before children


def _encode(value):
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, memoryview)):
        return {"__b64__": base64.b64encode(bytes(value)).decode()}
    return value


def _decode(column, value):
    if value is None:
        return None
    try:
        kind = column.type.python_type
    except NotImplementedError:
        return value
    if kind is uuid.UUID and isinstance(value, str):
        return uuid.UUID(value)
    if kind is datetime and isinstance(value, str):
        return datetime.fromisoformat(value)
    if kind is date and isinstance(value, str):
        return date.fromisoformat(value)
    if kind is Decimal and isinstance(value, str):
        return Decimal(value)
    if kind is bytes and isinstance(value, dict):
        return base64.b64decode(value["__b64__"])
    return value


def _revision(db: Session) -> str | None:
    try:
        return db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except Exception:  # noqa: BLE001 - a database made without Alembic (tests)
        db.rollback()
        return None


# --- writing and reading archives ----------------------------------------------------------------------------------

def _write_archive(path: Path, manifest: dict, rows: dict[str, list[dict]], files: list[tuple[Path, str]]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for name, items in rows.items():
            z.writestr(f"data/{name}.json", json.dumps(items, ensure_ascii=False, default=_encode, separators=(",", ":")))
        count = 0
        for source, arc in files:
            if source.is_file() and not source.is_symlink():
                z.write(source, arc)
                count += 1
            elif source.is_dir():
                z.writestr(arc.rstrip("/") + "/", "")
                for p in sorted(source.rglob("*")):
                    if p.is_symlink():
                        continue
                    target = f"{arc}/{p.relative_to(source).as_posix()}"
                    if p.is_dir():
                        z.writestr(target + "/", "")  # empty folders matter (git)
                    elif p.is_file():
                        z.write(p, target)
                        count += 1
        manifest["files"] = count
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))


def read_manifest(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise HTTPException(status_code=422, detail="Not an archive of this system (no manifest)") from None


def _check(manifest: dict, kind: str, db: Session) -> None:
    if manifest.get("kind") != kind:
        raise HTTPException(status_code=422, detail=f"This archive is a {manifest.get('kind') or 'unknown'} archive, "
                                                    f"not a {kind} archive")
    if manifest.get("format") != FORMAT:
        raise HTTPException(status_code=422, detail="This archive was made by an incompatible version")
    current = _revision(db)
    if manifest.get("database_version") and current and manifest["database_version"] != current:
        raise HTTPException(status_code=409, detail=f"The archive's database version ({manifest['database_version']}) "
                                                    f"differs from this system's ({current}); update the system that "
                                                    "is older, then try again")


def _safe_target(root: Path, relative: str) -> Path | None:
    parts = PurePosixPath(relative).parts
    if not parts or any(p in ("..", "") for p in parts) or PurePosixPath(relative).is_absolute():
        return None
    target = (root / Path(*parts)).resolve()
    return target if target == root or root in target.parents else None


def _extract_files(z: zipfile.ZipFile, root: Path, rename=lambda p: p) -> int:
    count = 0
    for info in z.infolist():
        if not info.filename.startswith("files/"):
            continue
        relative = rename(info.filename[len("files/"):]).rstrip("/")
        if not relative:
            continue
        target = _safe_target(root, relative)
        if target is None:
            continue
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with z.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
        count += 1
    return count


# --- project export ------------------------------------------------------------------------------------------------

def _project_rows(db: Session, project_id: uuid.UUID) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {}
    ids: dict[str, set] = {}
    for table in _tables():
        if table.name in SHARED_TABLES:
            continue
        c = table.c
        if table.name == "projects":
            stmt = select(table).where(c.id == project_id)
        elif table.name == "skills":
            stmt = select(table).where(or_(c.project_id == project_id, c.scope == str(project_id)))
        elif "project_id" in c:
            stmt = select(table).where(c.project_id == project_id)
        elif table.name == "agent_skills":  # the project's own skill choices
            stmt = select(table).where(or_(c.scope == str(project_id), c.skill_id.in_(ids.get("skills", set()))))
        else:  # rows that hang off exported rows (console lines, attempts, task dependencies)
            links = [fk.parent.in_(ids[fk.column.table.name]) for fk in table.foreign_keys
                     if fk.column.table.name in ids and fk.column.table.name not in SHARED_TABLES]
            if not links:
                continue
            stmt = select(table).where(or_(*links))
        found = [dict(r._mapping) for r in db.execute(stmt)]
        rows[table.name] = found
        if "id" in c:
            ids[table.name] = {r["id"] for r in found}
    return rows


def _project_files(project_id: uuid.UUID, rows: dict) -> list[tuple[Path, str]]:
    root, pid = workspace_root(), str(project_id)
    files = [(root / pid, f"files/{pid}"), (root / ".dev" / pid / "repo", f"files/.dev/{pid}/repo"),
             (root / ".design-assets" / pid, f"files/.design-assets/{pid}"),
             (root / ".project-assets" / pid, f"files/.project-assets/{pid}"),
             (root / ".project-versions" / pid, f"files/.project-versions/{pid}")]
    files += [(root / ".deliverables" / str(d["id"]), f"files/.deliverables/{d['id']}") for d in rows.get("deliverables", [])]
    return [(source, arc) for source, arc in files if source.exists()]


def export_project(db: Session, project, actor: str, with_releases: bool = False) -> Path:
    """The project as an archive in a temporary file (the caller removes it). with_releases: also the built
    releases kept in the project folder (APKs, ZIPs), for a backup taken before the project is removed."""
    rows = _project_rows(db, project.id)
    from app.models.user import ProjectMember, User
    members = db.execute(select(ProjectMember.user_id, User.username, ProjectMember.role_key)
                         .join(User, User.id == ProjectMember.user_id)
                         .where(ProjectMember.project_id == project.id)).all()
    manifest = {"kind": "project", "format": FORMAT, "database_version": _revision(db),
                "created_at": datetime.now(timezone.utc).isoformat(), "created_by": actor,
                "project": {"id": str(project.id), "name": project.name, "machine_name": project.machine_name},
                "members": [{"user_id": str(m.user_id), "username": m.username, "role_key": m.role_key} for m in members],
                "counts": {name: len(items) for name, items in rows.items() if items}}
    handle, name = tempfile.mkstemp(suffix=".zip", prefix="project-export-")
    path = Path(name)
    os.close(handle)
    files = _project_files(project.id, rows)
    if with_releases:
        from app.services import project_files
        if project_files.enabled():
            releases = project_files.project_dir(project) / "releases"
            if releases.is_dir():
                files.append((releases, f"files/{RELEASES}/{project.id}"))
    _write_archive(path, manifest, rows, files)
    return path


def project_archives_dir() -> Path:
    """Backups of removed projects (app/services/project_lifecycle.py), restored as projects again."""
    path = backups_dir() / "projects"
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_project_archives() -> list[dict]:
    items = []
    for path in sorted(project_archives_dir().glob("*.zip"), reverse=True):
        try:
            manifest = read_manifest(path)
        except Exception:  # noqa: BLE001  (an unreadable file is listed without details)
            manifest = {}
        items.append({**describe(path), "project": manifest.get("project"), "created_by": manifest.get("created_by"),
                      "created_at": manifest.get("created_at")})
    return items


def project_archive_path(name: str) -> Path:
    path = project_archives_dir() / name
    if "/" in name or name.startswith(".") or not name.endswith(".zip") or not path.is_file():
        raise HTTPException(status_code=404, detail="Backup not found")
    return path


# --- project import ------------------------------------------------------------------------------------------------

def _remapper(id_map: dict[str, str]):
    def remap(value):
        if isinstance(value, str):
            return UUID_RE.sub(lambda m: id_map.get(m.group(0), m.group(0)), value) if "-" in value else value
        if isinstance(value, list):
            return [remap(v) for v in value]
        if isinstance(value, dict):
            return {remap(k) if isinstance(k, str) else k: remap(v) for k, v in value.items()}
        return value
    return remap


def _unique(db: Session, column, value: str, suffix: str) -> str:
    candidate, n = value, 1
    while db.scalar(select(column).where(column == candidate)) is not None:
        n += 1
        candidate = f"{value}{suffix}{n}"
    return candidate


def import_project(db: Session, archive: Path, user) -> uuid.UUID:
    from app.models.project import Project
    from app.models.user import Role, User
    from app.services import members as member_service
    manifest = read_manifest(archive)
    _check(manifest, "project", db)
    with zipfile.ZipFile(archive) as z:
        data = {Path(n).stem: json.loads(z.read(n)) for n in z.namelist() if n.startswith("data/") and n.endswith(".json")}
        if len(data.get("projects", [])) != 1:
            raise HTTPException(status_code=422, detail="The archive has no project")
        id_map: dict[str, str] = {}
        for table in _tables():
            if "id" in table.c and str(table.c.id.type) == "UUID":
                for row in data.get(table.name, []):
                    id_map[row["id"]] = str(uuid.uuid4())
        remap = _remapper(id_map)
        new_project_id = uuid.UUID(id_map[data["projects"][0]["id"]])
        users = {u.username: u.id for u in db.scalars(select(User))}
        member_users = {m["user_id"]: users.get(m["username"]) for m in manifest.get("members", [])}
        roles = set(db.scalars(select(Role.key)))
        later: list[tuple] = []
        inserted = {}
        for table in _tables():
            items = data.get(table.name)
            if table.name in SHARED_TABLES or not items:
                continue
            self_fks = [fk.parent.name for fk in table.foreign_keys if fk.column.table is table]
            shared_fks = [(fk.parent, fk.column.table.name) for fk in table.foreign_keys
                          if fk.column.table.name in SHARED_TABLES]
            batch = []
            for raw in items:
                row = {k: remap(v) for k, v in raw.items() if k in table.c}
                if table.name == "console_lines":
                    row.pop("id", None)  # numbered by the database
                if table.name == "project_members":
                    target = member_users.get(raw["user_id"])
                    if target is None or row.get("role_key") not in roles:
                        continue  # no user with that username here
                    row["user_id"] = str(target)
                skip = False
                for column, shared in shared_fks:
                    if table.name == "project_members":
                        break
                    if row.get(column.name) is not None:
                        if shared == "repository_credentials":
                            row[column.name] = None  # credentials are not carried
                        elif column.nullable:
                            row[column.name] = None
                        else:
                            skip = True
                if skip:
                    continue
                if table.name == "projects":
                    row["name"] = _unique(db, Project.name, row["name"], " ")
                    row["machine_name"] = _unique(db, Project.machine_name, row["machine_name"], "-")
                if table.name == "workflow_runs" and row.get("status") in ACTIVE:
                    row["status"] = "failed"
                    row["state_snapshot"] = {**(row.get("state_snapshot") or {}),
                                             "error": "Interrupted: the project was exported while this was working"}
                for name in self_fks:
                    if row.get(name):
                        later.append((table, row["id"], name, row[name]))
                        row[name] = None
                batch.append({k: _decode(table.c[k], v) for k, v in row.items()})
            for start in range(0, len(batch), 500):
                db.execute(insert(table), batch[start:start + 500])
            inserted[table.name] = len(batch)
        for table, row_id, name, value in later:
            db.execute(update(table).where(table.c.id == uuid.UUID(row_id)).values({name: uuid.UUID(value)}))
        project = db.get(Project, new_project_id)
        if project.workspace_path:
            project.workspace_path = str(workspace_root() / str(new_project_id))
        if not any(m for m in member_users.values() if m == user.id):
            member_service.add_owner(db, project.id, user)
        from app.services.audit import record_audit
        record_audit(db, actor=user.username, action="project.imported", entity_type="project", entity_id=project.id,
                     project_id=project.id, after={"from": manifest.get("project"), "exported_at": manifest.get("created_at"),
                                                   "exported_by": manifest.get("created_by"), "rows": inserted})
        db.commit()
        root = workspace_root()
        _extract_files(z, root, rename=lambda p: _remapper(id_map)(p))
    releases = root / RELEASES / str(new_project_id)
    if releases.is_dir():  # (a removed project's releases: back into its folder)
        from app.models.project import Project as _Project
        from app.services import project_files
        if project_files.enabled():
            target = project_files.project_dir(db.get(_Project, new_project_id)) / "releases"
            target.mkdir(parents=True, exist_ok=True)
            for item in releases.iterdir():
                shutil.move(str(item), target / item.name)
        shutil.rmtree(releases, ignore_errors=True)
    repo = root / ".dev" / str(new_project_id) / "repo"
    if (repo / ".git").exists():
        import subprocess
        subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True, check=False)
    from app.services import project_files
    project_files.sync_quietly(new_project_id)
    return new_project_id


# --- system backup and restore -------------------------------------------------------------------------------------

def backups_dir() -> Path:
    path = workspace_root() / BACKUPS
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_backup(db: Session, actor: str, label: str = "") -> dict:
    rows = {t.name: [dict(r._mapping) for r in db.execute(select(t))] for t in _tables()}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"backup-{stamp}{('-' + re.sub(r'[^0-9A-Za-z_.-]+', '-', label).strip('-')) if label else ''}.zip"
    manifest = {"kind": "system", "format": FORMAT, "database_version": _revision(db),
                "created_at": datetime.now(timezone.utc).isoformat(), "created_by": actor, "label": label,
                "counts": {n: len(items) for n, items in rows.items() if items},
                "projects": [{"id": str(r["id"]), "name": r["name"]} for r in rows.get("projects", [])]}
    root = workspace_root()
    files = [(p, f"files/{p.name}") for p in sorted(root.iterdir()) if p.name not in NOT_BACKED_UP] if root.exists() else []
    target = backups_dir() / name
    partial = target.with_suffix(".partial")
    _write_archive(partial, manifest, rows, files)
    partial.rename(target)
    return describe(target)


def describe(path: Path) -> dict:
    manifest = read_manifest(path)
    return {"name": path.name, "size": path.stat().st_size, "created_at": manifest.get("created_at"),
            "created_by": manifest.get("created_by"), "label": manifest.get("label") or "",
            "database_version": manifest.get("database_version"), "files": manifest.get("files"),
            "projects": manifest.get("projects", []), "rows": sum((manifest.get("counts") or {}).values())}


def list_backups() -> list[dict]:
    items = []
    for path in sorted(backups_dir().glob("backup-*.zip"), reverse=True):
        try:
            items.append(describe(path))
        except HTTPException:
            continue
    return items


def backup_path(name: str) -> Path:
    if not BACKUP_NAME.match(name):
        raise HTTPException(status_code=404, detail="Backup not found")
    path = backups_dir() / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Backup not found")
    return path


def restore(db: Session, archive: Path, actor: str) -> dict:
    """Replace the database and the workspace files with the archive's. A backup of the current state is taken first."""
    from app.models.workflow import WorkflowRun
    manifest = read_manifest(archive)
    _check(manifest, "system", db)
    working = db.scalar(select(WorkflowRun.id).where(WorkflowRun.status.in_(ACTIVE)).limit(1))
    if working is not None:
        raise HTTPException(status_code=409, detail="Agents are working; stop them or wait until they finish, then restore")
    safety = create_backup(db, actor, label="before-restore")
    tables = _tables()
    with zipfile.ZipFile(archive) as z:
        data = {Path(n).stem: json.loads(z.read(n)) for n in z.namelist() if n.startswith("data/") and n.endswith(".json")}
        try:
            names = ", ".join(f'"{t.name}"' for t in tables)
            db.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
            later = []
            for table in tables:
                self_fks = [fk.parent.name for fk in table.foreign_keys if fk.column.table is table]
                batch = []
                for raw in data.get(table.name, []):
                    row = {k: v for k, v in raw.items() if k in table.c}
                    for name in self_fks:
                        if row.get(name):
                            later.append((table, row["id"], name, row[name]))
                            row[name] = None
                    batch.append({k: _decode(table.c[k], v) for k, v in row.items()})
                for start in range(0, len(batch), 500):
                    db.execute(insert(table), batch[start:start + 500])
            for table, row_id, name, value in later:
                db.execute(update(table).where(table.c.id == _decode(table.c.id, row_id))
                           .values({name: _decode(table.c[name], value)}))
            for table in tables:  # numbered ids continue after the restored ones
                for column in table.primary_key.columns:
                    if column.autoincrement is True or (column.autoincrement == "auto" and str(column.type) in ("BIGINT", "INTEGER")):
                        db.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', '{column.name}'), "
                                        f"COALESCE((SELECT MAX({column.name}) FROM {table.name}), 0) + 1, false)"))
            db.commit()
        except Exception:
            db.rollback()
            raise
        root = workspace_root()
        for child in list(root.iterdir()):
            if child.name in NOT_BACKED_UP:
                continue
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
        files = _extract_files(z, root)
    from app.models.project import Project
    from app.services import project_files
    from app.services.audit import record_audit
    record_audit(db, actor=actor, action="system.restored", entity_type="system", entity_id=None, project_id=None,
                 after={"backup": archive.name, "made_at": manifest.get("created_at"), "safety_backup": safety["name"]})
    db.commit()
    for project_id in db.scalars(select(Project.id)):
        project_files.sync_quietly(project_id)
    return {"restored": archive.name, "safety_backup": safety["name"], "files": files,
            "rows": sum(len(v) for v in data.values())}
