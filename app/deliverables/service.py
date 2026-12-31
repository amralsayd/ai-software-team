"""Deliverables job: generates the requested files for an analysed requirement.

One job = one workflow run of type "deliverables". Each requested type becomes a Deliverable row that
succeeds or fails on its own. Agent-produced files go through the same runner as the analysis
(history, repair attempt, model choice), with validators specific to each file type.
"""
import io
import json
import logging
import mimetypes
import re
import shutil
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml
from fastapi import HTTPException
from openapi_spec_validator import validate as validate_openapi
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.deliverable_specs import API_DESIGNER, TECHNICAL_WRITER, UI_PROTOTYPER, OpenApiOutput, PrototypeOutput
from app.agents.runner import AgentFailed, run_agent
from app.core.config import settings
from app.db.session import SessionLocal
from app.deliverables import generators
from app.deliverables.registry import ORDER, TYPES
from app.llm.catalog import ModelSelection
from app.models.backlog import Report
from app.models.deliverable import Deliverable
from app.models.project import Requirement
from app.models.workflow import WorkflowRun
from app.services.audit import record_audit
from app.services.workspace import workspace_root

logger = logging.getLogger(__name__)
JOB_TYPE = "deliverables"
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="deliverables")
PROTOTYPE_FILE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}\.(html|css|js)")
PROTOTYPE_FORBIDDEN = [(re.compile(r"https?://", re.I), "external URL"), (re.compile(r"\bfetch\s*\("), "fetch()"),
                       (re.compile(r"XMLHttpRequest"), "XMLHttpRequest"), (re.compile(r"WebSocket"), "WebSocket"),
                       (re.compile(r"\beval\s*\("), "eval()"), (re.compile(r"new\s+Function\s*\("), "new Function()")]
MAX_PROTOTYPE_BYTES = 600_000


def storage_dir(deliverable_id: uuid.UUID) -> Path:
    return workspace_root() / ".deliverables" / str(deliverable_id)


def file_path(deliverable: Deliverable, name: str) -> Path:
    if name not in {f["name"] for f in deliverable.files}:
        raise HTTPException(status_code=404, detail="File not found")
    return storage_dir(deliverable.id) / name


def latest_analysis(db: Session, requirement: Requirement) -> WorkflowRun:
    run = db.scalar(select(WorkflowRun).where(
        WorkflowRun.workflow_type == "requirement_analysis",
        WorkflowRun.status.in_(("awaiting_approval", "approved")),
        WorkflowRun.state_snapshot["requirement_id"].as_string() == str(requirement.id))
        .order_by(WorkflowRun.created_at.desc()))
    if run is None:
        raise HTTPException(status_code=409, detail=f"{requirement.key} has no completed analysis yet; analyse it first")
    return run


# --- starting a job ----------------------------------------------------------------------------

def start_job(db: Session, requirement: Requirement, types: list[str], models: ModelSelection | None,
              actor: str) -> tuple[WorkflowRun, list[Deliverable]]:
    analysis_run = latest_analysis(db, requirement)
    unknown = sorted(set(types) - set(TYPES))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown deliverable type(s) {unknown}. Valid: {ORDER}")
    wanted = set(types)
    if "postman_collection" in wanted and "openapi" not in wanted and _ready(db, analysis_run, "openapi") is None:
        wanted.add("openapi")  # the collection is generated from the spec
    ordered = [t for t in ORDER if t in wanted]
    job = WorkflowRun(project_id=requirement.project_id, workflow_type=JOB_TYPE, status="queued", current_step="queued",
                      state_snapshot={"requirement_id": str(requirement.id), "analysis_run_id": str(analysis_run.id),
                                      "types": ordered, "actor": actor,
                                      "models": (models or ModelSelection()).model_dump(mode="json")})
    db.add(job)
    db.flush()
    deliverables = [Deliverable(project_id=requirement.project_id, requirement_id=requirement.id,
                                analysis_run_id=analysis_run.id, job_run_id=job.id, type=t,
                                title=f"{TYPES[t].title} — {requirement.key}", created_by=actor) for t in ordered]
    db.add_all(deliverables)
    record_audit(db, actor=actor, action="deliverables.requested", entity_type="requirement", entity_id=requirement.id,
                 project_id=requirement.project_id, after={"job_run_id": str(job.id), "types": ordered})
    db.commit()
    _executor.submit(run_job, job.id)
    return job, deliverables


def _ready(db: Session, analysis_run: WorkflowRun, type_: str) -> Deliverable | None:
    return db.scalar(select(Deliverable).where(Deliverable.analysis_run_id == analysis_run.id,
                                               Deliverable.type == type_, Deliverable.status == "ready")
                     .order_by(Deliverable.created_at.desc()))


# --- running a job -------------------------------------------------------------------------------

def run_job(job_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        job = db.get(WorkflowRun, job_id)
        state = job.state_snapshot
        requirement = db.get(Requirement, uuid.UUID(state["requirement_id"]))
        analysis_run = db.get(WorkflowRun, uuid.UUID(state["analysis_run_id"]))
        models = ModelSelection.model_validate(state.get("models") or {})
        job.status = "running"
        db.commit()
        data = generators.load(db, requirement, analysis_run)
        report = db.scalar(select(Report).where(Report.workflow_run_id == analysis_run.id,
                                                Report.kind == "requirement_analysis"))
        context = {"report": report.content_markdown if report else "", "openapi": None}
        for deliverable in db.scalars(select(Deliverable).where(Deliverable.job_run_id == job.id)).all():
            job.current_step = deliverable.type
            deliverable.status = "generating"
            db.commit()
            out = storage_dir(deliverable.id)
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir(parents=True)
            try:
                names, notes = _generate(db, deliverable, data, context, job, models, out)
                deliverable.files = [{"name": n, "size": (out / n).stat().st_size,
                                      "media_type": mimetypes.guess_type(n)[0] or "application/octet-stream"}
                                     for n in names]
                deliverable.notes = notes
                deliverable.status = "ready"
            except Exception as exc:  # noqa: BLE001 - each deliverable fails on its own
                db.rollback()
                deliverable = db.get(Deliverable, deliverable.id)
                if isinstance(exc, (AgentFailed, DeliverableError)):
                    deliverable.error = str(exc)
                else:
                    logger.exception("Deliverable %s failed", deliverable.id)
                    deliverable.error = "Unexpected error; see server logs"
                deliverable.status = "failed"
                shutil.rmtree(out, ignore_errors=True)
            deliverable.finished_at = datetime.now(timezone.utc)
            db.commit()
        statuses = {d.status for d in db.scalars(select(Deliverable).where(Deliverable.job_run_id == job.id)).all()}
        job.status = "completed" if statuses == {"ready"} else ("failed" if statuses == {"failed"} else "completed_with_errors")
        job.current_step = "done"
        record_audit(db, actor=state["actor"], action="deliverables.generated", entity_type="requirement",
                     entity_id=requirement.id, project_id=requirement.project_id,
                     after={"job_run_id": str(job.id), "status": job.status})
        db.commit()


class DeliverableError(Exception):
    pass


def _generate(db, deliverable, data, context, job, models: ModelSelection, out: Path) -> tuple[list[str], list[str]]:
    kind = deliverable.type
    if kind in ("excel_workbook", "diagrams", "screen_flows"):
        return getattr(generators, kind)(data, out, db), []
    if kind == "openapi":
        return _openapi(db, data, context, job, models, out)
    if kind == "postman_collection":
        spec = context["openapi"]
        if spec is None:
            ready = _ready(db, data.run, "openapi")
            if ready is None:
                raise DeliverableError("Needs an OpenAPI specification, and generating it failed")
            spec = json.loads((storage_dir(ready.id) / "openapi.json").read_text())
        name = f"{data.requirement.key}.postman_collection.json"
        title = f"{data.requirement.key} {data.requirement.title}"
        (out / name).write_text(json.dumps(generators.postman_collection(spec, title), indent=2))
        return [name], ["Set the `baseUrl` and `token` collection variables before sending requests."]
    if kind == "integration_guide":
        return _integration_guide(db, data, context, job, models, out)
    if kind == "html_prototype":
        return _prototype(db, data, context, job, models, out)
    raise DeliverableError(f"No generator for {kind}")


def _agent_context(data, context: dict, extra: str = "") -> str:
    from app.i18n import language_line
    return (language_line(data.requirement.project.language) + f"# Analysis report\n\n{context['report']}\n\n{extra}\n\n"
            f"Use the permanent keys (R-n, F-n, S-n, T-n) from the report. Produce your output now.")


def _openapi(db, data, context, job, models, out):
    endpoints = data.outputs["solution_architect"]["api_endpoints"]

    def check(result: OpenApiOutput) -> list[str]:
        try:
            spec = yaml.safe_load(result.openapi_yaml)
        except yaml.YAMLError as exc:
            return [f"openapi_yaml is not valid YAML: {str(exc).splitlines()[0]}"]
        if not isinstance(spec, dict):
            return ["openapi_yaml must be a YAML mapping (an OpenAPI document)"]
        try:
            validate_openapi(spec)
        except Exception as exc:  # the validator raises several exception types
            return [f"Not a valid OpenAPI document: {str(exc).splitlines()[0][:300]}"]
        defined = {(m.lower(), _normalize_path(p)) for p, ops in spec.get("paths", {}).items() for m in ops}
        return [f"Missing operation {e['method']} {e['path']} from the architecture" for e in endpoints
                if (e["method"].lower(), _normalize_path(e["path"])) not in defined]

    result, warnings = run_agent(db, API_DESIGNER, project_id=data.run.project_id, workflow_run_id=job.id,
                                 user_message=_agent_context(data, context), validate=check,
                                 choice=models.choice_for(API_DESIGNER.key))
    if warnings and any(w.startswith(("openapi_yaml", "Not a valid")) for w in warnings):
        raise DeliverableError("; ".join(warnings))
    spec = yaml.safe_load(result.openapi_yaml)
    context["openapi"] = spec
    (out / "openapi.yaml").write_text(result.openapi_yaml)
    (out / "openapi.json").write_text(json.dumps(spec, indent=2))
    (out / "swagger.html").write_text(generators.swagger_html(spec, f"{data.requirement.key} API"))
    notes = [*(f"Assumption: {a}" for a in result.assumptions), *(f"Warning: {w}" for w in warnings),
             "swagger.html loads Swagger UI from unpkg.com; open it with an internet connection."]
    return ["openapi.yaml", "openapi.json", "swagger.html"], notes


def _normalize_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path.rstrip("/") or "/")


def _integration_guide(db, data, context, job, models, out):
    spec = context["openapi"]
    if spec is None and (ready := _ready(db, data.run, "openapi")) is not None:
        spec = json.loads((storage_dir(ready.id) / "openapi.json").read_text())
    extra = f"# OpenAPI specification\n```yaml\n{yaml.safe_dump(spec, sort_keys=False)}\n```" if spec else \
        "# OpenAPI specification\n(not generated; use the endpoints in the report)"
    paths = list(spec.get("paths", {})) if spec else [e["path"] for e in data.outputs["solution_architect"]["api_endpoints"]]

    def check(result) -> list[str]:
        problems = [f"Endpoint {p} is not documented" for p in paths if p not in result.markdown]
        if result.markdown.count("\n## ") < 4:
            problems.append("The guide needs its sections as level-2 headings (## Overview, ## Authentication, ...)")
        return problems

    result, warnings = run_agent(db, TECHNICAL_WRITER, project_id=data.run.project_id, workflow_run_id=job.id,
                                 user_message=_agent_context(data, context, extra), validate=check,
                                 choice=models.choice_for(TECHNICAL_WRITER.key))
    name = f"{data.requirement.key}-integration-guide.md"
    (out / name).write_text(result.markdown)
    return [name], [f"Warning: {w}" for w in warnings]


def _prototype(db, data, context, job, models, out):
    screens = sorted({s["name"] for st in data.outputs["ux_designer"]["story_specs"] for s in st["screens"]})

    def check(result: PrototypeOutput) -> list[str]:
        problems, names = [], [f.path for f in result.files]
        if "index.html" not in names:
            problems.append("index.html is missing")
        problems += [f"Invalid file name '{n}' (use names like app.js, no folders)" for n in names
                     if not PROTOTYPE_FILE.fullmatch(n)]
        if len(set(names)) != len(names):
            problems.append("Duplicate file names")
        if sum(len(f.content.encode()) for f in result.files) > MAX_PROTOTYPE_BYTES:
            problems.append(f"Prototype is larger than {MAX_PROTOTYPE_BYTES // 1000} KB")
        for f in result.files:
            problems += [f"{f.path} uses {label}; the prototype must be offline and self-contained"
                         for pattern, label in PROTOTYPE_FORBIDDEN if pattern.search(f.content)]
        everything = " ".join(f.content for f in result.files).lower()
        problems += [f"Screen '{s}' from the UX spec is not in the prototype" for s in screens if s.lower() not in everything]
        return problems

    result, warnings = run_agent(db, UI_PROTOTYPER, project_id=data.run.project_id, workflow_run_id=job.id,
                                 user_message=_agent_context(data, context), validate=check,
                                 choice=models.choice_for(UI_PROTOTYPER.key))
    unsafe = [w for w in warnings if "offline" in w or "Invalid file name" in w or "index.html" in w or "Duplicate" in w]
    if unsafe:
        raise DeliverableError("; ".join(unsafe))
    for f in result.files:
        (out / f.path).write_text(f.content)
    return [f.path for f in result.files], [*result.notes, *(f"Warning: {w}" for w in warnings),
                                            "Open index.html in a browser; it works offline."]


# --- packaging -------------------------------------------------------------------------------------

def zip_files(entries: list[tuple[str, Path]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, path in entries:
            zf.write(path, arcname)
    return buffer.getvalue()


def recover_interrupted_jobs() -> int:
    with SessionLocal() as db:
        jobs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == JOB_TYPE,
                                                    WorkflowRun.status.in_(("queued", "running")))).all()
        for job in jobs:
            job.status = "failed"
            for d in db.scalars(select(Deliverable).where(Deliverable.job_run_id == job.id,
                                                          Deliverable.status.in_(("queued", "generating")))).all():
                d.status, d.error = "failed", "Interrupted by a server restart; request it again"
        db.commit()
        return len(jobs)
