"""Skills: the base project's catalog, each project's skill set, customization, export, self-improvement."""
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.agents.deliverable_specs import DELIVERABLE_AGENTS
from app.agents.dev_specs import DEV_AGENT_SPECS
from app.agents.quality_specs import QUALITY_AGENT_SPECS
from app.agents.release_specs import DEVOPS_ENGINEER
from app.agents.inception_specs import INCEPTION_PIPELINE
from app.agents.specs import PIPELINE
from app.api.routes.projects import ensure_writable, get_project_or_404
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.skill import AgentSkill, Skill, SkillFeedback, SkillVersion
from app.services import skills as svc

router = APIRouter()
from app.agents.plan_specs import PLAN_PIPELINE  # noqa: E402
from app.agents.design_specs import GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER  # noqa: E402
AGENT_KEYS = [spec.key for spec in [*INCEPTION_PIPELINE, *PIPELINE, *PLAN_PIPELINE, GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER, *DELIVERABLE_AGENTS, *DEV_AGENT_SPECS, *QUALITY_AGENT_SPECS, DEVOPS_ENGINEER]]
SKILL_NAME = r"^[a-z0-9][a-z0-9-]{1,118}$"


class SkillSummary(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    domain: str | None
    version: int
    scope: Literal["global", "project"]
    source: str
    parent_skill_id: uuid.UUID | None


def _summary(skill: Skill) -> SkillSummary:
    return SkillSummary(id=skill.id, name=skill.name, description=skill.description, domain=skill.domain,
                        version=skill.version, scope="global" if skill.scope == svc.GLOBAL else "project",
                        source=skill.source, parent_skill_id=skill.parent_skill_id)


class ImportRequest(BaseModel):
    path: str | None = Field(default=None, description="Folder inside the API container; default SKILLS_SOURCE_DIR")


class BindingRequest(BaseModel):
    skill_ids: list[uuid.UUID]


class SkillCreate(BaseModel):
    name: str = Field(pattern=SKILL_NAME)
    description: str = Field(min_length=10, max_length=2000)
    domain: str | None = Field(default=None, max_length=60)
    body: str = Field(min_length=20, max_length=200_000)


class SkillEdit(BaseModel):
    body: str | None = Field(default=None, min_length=20, max_length=200_000)
    description: str | None = Field(default=None, max_length=2000)
    change_note: str = Field(min_length=3, max_length=2000)


class ProposalDecision(BaseModel):
    decision: Literal["approve", "reject"]


def _check_agent(agent_key: str) -> None:
    if agent_key not in AGENT_KEYS:
        raise HTTPException(status_code=404, detail=f"Unknown agent. Valid: {AGENT_KEYS}")


def _bindings(db: Session, scope: str) -> dict[str, list[SkillSummary]]:
    rows = db.execute(select(AgentSkill.agent_key, Skill).join(Skill, Skill.id == AgentSkill.skill_id)
                      .where(AgentSkill.scope == scope).order_by(Skill.name)).all()
    result: dict[str, list[SkillSummary]] = {key: [] for key in AGENT_KEYS}
    for agent_key, skill in rows:
        result.setdefault(agent_key, []).append(_summary(skill))
    return result


# --- global catalog ------------------------------------------------------------------------------------

@router.get("/skills", response_model=list[SkillSummary])
def list_catalog(q: str | None = None, domain: str | None = None, db: Session = Depends(get_db)):
    """The base project's skills catalog."""
    statement = select(Skill).where(Skill.scope == svc.GLOBAL)
    if q:
        statement = statement.where(or_(Skill.name.ilike(f"%{q}%"), Skill.description.ilike(f"%{q}%")))
    if domain:
        statement = statement.where(Skill.domain == domain)
    return [_summary(s) for s in db.scalars(statement.order_by(Skill.name)).all()]


@router.post("/skills/import")
def import_skills(payload: ImportRequest | None = None, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Import or refresh the catalog from a folder of `<skill>/SKILL.md`; changed skills get a new version."""
    return svc.import_catalog(db, payload.path if payload else None, user.username)


@router.post("/skills/import/archive")
def import_skills_archive(file: UploadFile = File(...), db: Session = Depends(get_db),
                          user: CurrentUser = Depends(get_current_user)):
    """Import or refresh the catalog from an uploaded ZIP of `<skill>/SKILL.md` folders."""
    from app.api.routes.projects import _save_upload

    archive = _save_upload(file)
    try:
        return svc.import_archive(db, archive, user.username)
    finally:
        archive.unlink(missing_ok=True)


@router.get("/agent-skills")
def global_bindings(db: Session = Depends(get_db)):
    """Skills each agent applies by default (new projects start with these)."""
    return _bindings(db, svc.GLOBAL)


@router.put("/agent-skills/{agent_key}")
def set_global_bindings(agent_key: str, payload: BindingRequest, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    _check_agent(agent_key)
    svc.set_bindings(db, None, agent_key, payload.skill_ids, user.username)
    return _bindings(db, svc.GLOBAL)[agent_key]


@router.get("/skills/{skill_id}")
def skill_detail(skill_id: uuid.UUID, db: Session = Depends(get_db)):
    skill = db.get(Skill, skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    versions = db.scalars(select(SkillVersion).where(SkillVersion.skill_id == skill.id)
                          .order_by(SkillVersion.created_at.desc())).all()
    return {**_summary(skill).model_dump(), "body": skill.body, "files": sorted(skill.files),
            "source_path": skill.source_path, "skill_md": svc.render_skill_md(skill),
            "versions": [{"id": v.id, "version": v.version, "status": v.status, "change_note": v.change_note,
                          "changes": v.changes, "created_by": v.created_by, "decided_by": v.decided_by,
                          "created_at": v.created_at} for v in versions]}


# --- a project's skills -----------------------------------------------------------------------------------

@router.get("/projects/{project_id}/skills")
def project_skills(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The skills each agent applies in this project, the project's own skills, proposals and feedback counts."""
    get_project_or_404(project_id, db)
    svc.ensure_project_skills(db, project_id)
    db.commit()
    scope = svc.scope_of(project_id)
    pending = dict(db.execute(select(SkillFeedback.skill_id, func.count()).where(
        SkillFeedback.project_id == project_id, SkillFeedback.used_in_version_id.is_(None))
        .group_by(SkillFeedback.skill_id)).all())
    proposals = db.scalars(select(SkillVersion).where(SkillVersion.project_id == project_id,
                                                      SkillVersion.status == "proposed")).all()
    names = {s.id: s.name for s in db.scalars(select(Skill).where(Skill.id.in_({p.skill_id for p in proposals}))).all()} \
        if proposals else {}
    return {"agents": _bindings(db, scope),
            "project_skills": [_summary(s) for s in db.scalars(select(Skill).where(Skill.scope == scope)
                                                                .order_by(Skill.name)).all()],
            "pending_feedback": {str(k): v for k, v in pending.items()},
            "proposals": [{"id": p.id, "skill_id": p.skill_id, "skill": names.get(p.skill_id), "version": p.version,
                           "summary": p.change_note, "changes": p.changes, "created_by": p.created_by,
                           "created_at": p.created_at} for p in proposals]}


@router.put("/projects/{project_id}/agent-skills/{agent_key}")
def set_project_bindings(project_id: uuid.UUID, agent_key: str, payload: BindingRequest,
                         db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    ensure_writable(get_project_or_404(project_id, db))
    _check_agent(agent_key)
    svc.set_bindings(db, project_id, agent_key, payload.skill_ids, user.username)
    return _bindings(db, svc.scope_of(project_id))[agent_key]


@router.post("/projects/{project_id}/skills", response_model=SkillSummary, status_code=status.HTTP_201_CREATED)
def create_project_skill(project_id: uuid.UUID, payload: SkillCreate, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):
    """Write a skill for this project only; bind it to agents with PUT .../agent-skills/{agent}."""
    ensure_writable(get_project_or_404(project_id, db))
    return _summary(svc.create_custom(db, project_id, payload.name, payload.description, payload.domain, payload.body,
                                      user.username))


@router.post("/projects/{project_id}/skills/{skill_id}/fork", response_model=SkillSummary)
def fork_skill(project_id: uuid.UUID, skill_id: uuid.UUID, db: Session = Depends(get_db),
               user: CurrentUser = Depends(get_current_user)):
    """Give this project its own copy of a catalog skill to customize; its agents switch to the copy."""
    ensure_writable(get_project_or_404(project_id, db))
    skill = svc.fork(db, project_id, svc._project_skill(db, project_id, skill_id), user.username)
    db.commit()
    return _summary(skill)


@router.patch("/projects/{project_id}/skills/{skill_id}", response_model=SkillSummary)
def edit_skill(project_id: uuid.UUID, skill_id: uuid.UUID, payload: SkillEdit, db: Session = Depends(get_db),
               user: CurrentUser = Depends(get_current_user)):
    """Edit a skill for this project (a catalog skill is forked first, so the catalog is unchanged)."""
    ensure_writable(get_project_or_404(project_id, db))
    skill = svc._project_skill(db, project_id, skill_id)
    return _summary(svc.edit(db, project_id, skill, payload.body, payload.description, payload.change_note, user.username))


@router.get("/projects/{project_id}/skills/{skill_id}/feedback")
def skill_feedback(project_id: uuid.UUID, skill_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    items = db.scalars(select(SkillFeedback).where(SkillFeedback.project_id == project_id,
                                                   SkillFeedback.skill_id == skill_id)
                       .order_by(SkillFeedback.created_at.desc())).all()
    return [{"id": f.id, "kind": f.kind, "agent_key": f.agent_key, "text": f.text, "workflow_run_id": f.workflow_run_id,
             "used_in_version_id": f.used_in_version_id, "created_at": f.created_at} for f in items]


@router.post("/projects/{project_id}/skills/{skill_id}/improve", status_code=status.HTTP_202_ACCEPTED)
def improve_skill(project_id: uuid.UUID, skill_id: uuid.UUID, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Ask the Skill Improver to propose a new version from this project's feedback (also runs automatically
    once SKILL_AUTO_IMPROVE_THRESHOLD feedback items accumulate)."""
    ensure_writable(get_project_or_404(project_id, db))
    svc.request_improvement(db, project_id, svc._project_skill(db, project_id, skill_id), user.username)
    return {"status": "queued"}


@router.post("/skill-versions/{version_id}/decision", response_model=SkillSummary)
def decide_skill_version(version_id: uuid.UUID, payload: ProposalDecision, db: Session = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):
    """approve: the proposal becomes the project's version of the skill (forking a catalog skill); reject: discarded."""
    proposal = db.get(SkillVersion, version_id)
    if proposal is None or proposal.project_id is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    ensure_writable(get_project_or_404(proposal.project_id, db))
    return _summary(svc.decide_proposal(db, proposal, payload.decision, user.username))


@router.get("/skill-versions/{version_id}")
def skill_version(version_id: uuid.UUID, db: Session = Depends(get_db)):
    version = db.get(SkillVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return {"id": version.id, "skill_id": version.skill_id, "project_id": version.project_id, "version": version.version,
            "status": version.status, "change_note": version.change_note, "changes": version.changes,
            "body": version.body, "agent_run_id": version.agent_run_id, "created_by": version.created_by,
            "decided_by": version.decided_by, "created_at": version.created_at}


@router.post("/projects/{project_id}/skills/{skill_id}/promote", response_model=SkillSummary)
def promote_skill(project_id: uuid.UUID, skill_id: uuid.UUID, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    """Copy the project's improved skill back to the base project's catalog as a new version."""
    get_project_or_404(project_id, db)
    skill = svc._project_skill(db, project_id, skill_id)
    return _summary(svc.promote(db, project_id, skill, user.username))


@router.get("/projects/{project_id}/skills/export")
def export_skills(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """ZIP with `.claude/skills/<name>/SKILL.md` for every skill the project's agents apply, plus a manifest."""
    project = get_project_or_404(project_id, db)
    data = svc.export_project(db, project)
    db.commit()
    filename = f"{project.name.lower().replace(' ', '-')}-skills.zip"
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{filename}"'})
