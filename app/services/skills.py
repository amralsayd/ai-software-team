"""Skills in the base project and in each internal project.

- Global catalog: imported from a skills folder (e.g. Hassan's .claude/skills) into scope "global".
- Agents apply the skills bound to them; their instructions are added to the agent's system prompt.
- Every project starts with a copy of the global bindings (built on skills from day one) and can
  bind other skills, fork a skill to customize it, or write its own.
- Self-improvement: feedback (owner comments, repaired outputs, warnings) accumulates per skill and
  project; at a threshold (or on request) the Skill Improver proposes a new version; once approved
  it becomes the project's version (a fork of the global skill), and can be promoted back to global.
- Export: a project's skills as a `.claude/skills/<name>/SKILL.md` tree for the project's repository.
"""
import io
import json
import logging
import re
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import AgentRun
from app.models.project import Project
from app.models.skill import AgentSkill, Skill, SkillFeedback, SkillVersion
from app.models.workflow import WorkflowRun
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
GLOBAL = "global"
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-improver")
MAX_SUPPORT_FILE_BYTES = 100_000
TEXT_SUFFIXES = {".md", ".sh", ".py", ".json", ".yaml", ".yml", ".txt", ".js", ".ts", ".sql", ".html", ".css", ".mjs"}

# Which catalog skills each agent applies by default (names missing from the catalog are skipped).
DEFAULT_BINDINGS = {
    "idea_analyst": ["dev-ideate"],
    "market_researcher": ["dev-propose"],
    "product_strategist": ["dev-ideate", "dev-propose"],
    "experience_designer": ["dev-diagram-screens", "ref-ui-aesthetic"],
    "product_owner": ["dev-ideate", "analyze-feature-catalog"],
    "business_analyst": ["analyze-feature-catalog", "dev-diagram-state", "dev-diagram-permissions"],
    "ux_designer": ["dev-diagram-screens", "ref-ui-aesthetic"],
    "solution_architect": ["dev-diagram-system", "dev-diagram-erd", "ref-pick-stack"],
    "qa_tester": ["dev-review", "ref-define-done"],
    "scrum_master": ["dev-plan-task", "ref-define-done"],
    "api_designer": ["dev-derive-api-from-mockup", "dev-document-api"],
    "technical_writer": ["dev-document-api", "dev-document-system"],
    "ui_prototyper": ["dev-prototype", "ref-ui-aesthetic"],
}


def scope_of(project_id: uuid.UUID | None) -> str:
    return GLOBAL if project_id is None else str(project_id)


# --- SKILL.md parsing and rendering -------------------------------------------------------------

def parse_skill_md(text: str) -> tuple[dict, str]:
    match = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), match.group(2).lstrip("\n")


def render_skill_md(skill: Skill) -> str:
    meta = {"name": skill.name, "user-invocable": False, "description": skill.description}
    if skill.domain:
        meta["domain"] = skill.domain
    meta["version"] = skill.version
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=10_000) + "---\n\n" + skill.body


# --- import ----------------------------------------------------------------------------------------

def _add_version(db: Session, skill: Skill, note: str, actor: str, status: str = "active",
                 project_id: uuid.UUID | None = None) -> SkillVersion:
    if status == "active":
        for old in db.scalars(select(SkillVersion).where(SkillVersion.skill_id == skill.id,
                                                         SkillVersion.status == "active")).all():
            old.status = "superseded"
    version = SkillVersion(skill_id=skill.id, project_id=project_id, version=skill.version, body=skill.body,
                           status=status, change_note=note, created_by=actor)
    db.add(version)
    return version


def import_catalog(db: Session, source: str | None, actor: str) -> dict:
    root = Path(source or settings.skills_source_dir)
    if not root.is_dir():
        raise HTTPException(status_code=422, detail=f"Skills folder not found: {root}")
    created = updated = unchanged = 0
    unreadable: list[str] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        try:
            meta, body = parse_skill_md(skill_md.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            unreadable.append(skill_md.parent.name)  # e.g. a file only its owner can read
            continue
        name = str(meta.get("name") or skill_md.parent.name)[:120]
        files = {}
        for path in sorted(skill_md.parent.rglob("*")):
            if path.is_file() and path.name != "SKILL.md" and path.suffix in TEXT_SUFFIXES \
                    and path.stat().st_size <= MAX_SUPPORT_FILE_BYTES:
                try:
                    files[path.relative_to(skill_md.parent).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    unreadable.append(path.relative_to(root).as_posix())
        skill = db.scalar(select(Skill).where(Skill.scope == GLOBAL, Skill.name == name))
        declared = meta.get("version") if isinstance(meta.get("version"), int) else 1
        if skill is None:
            skill = Skill(scope=GLOBAL, name=name, description=str(meta.get("description", "")), domain=meta.get("domain"),
                          version=declared, body=body, files=files, source="imported", source_path=str(skill_md.parent))
            db.add(skill)
            db.flush()
            _add_version(db, skill, f"Imported from {skill_md.parent}", actor)
            created += 1
        elif skill.body != body or skill.files != files or skill.description != str(meta.get("description", "")):
            skill.body, skill.files = body, files
            skill.description, skill.domain = str(meta.get("description", "")), meta.get("domain")
            skill.version = max(skill.version + 1, declared)
            _add_version(db, skill, f"Re-imported from {skill_md.parent}", actor)
            updated += 1
        else:
            unchanged += 1
    db.flush()
    bound = seed_default_bindings(db)
    record_audit(db, actor=actor, action="skills.imported", entity_type="skill_catalog", entity_id=None, project_id=None,
                 after={"source": str(root), "created": created, "updated": updated, "unchanged": unchanged,
                        "unreadable": unreadable})
    db.commit()
    return {"source": str(root), "created": created, "updated": updated, "unchanged": unchanged, "bindings_added": bound,
            "unreadable": unreadable}


def import_archive(db: Session, archive_path: Path, actor: str) -> dict:
    """Import from an uploaded ZIP of skill folders (`<skill>/SKILL.md`, optionally under `.claude/skills/`)."""
    import shutil
    import tempfile

    from app.services.workspace import safe_extract_zip

    tmp = Path(tempfile.mkdtemp(prefix="skills-"))
    try:
        safe_extract_zip(archive_path, tmp / "x")
        root = tmp / "x"
        for candidate in (root / ".claude" / "skills", root / "skills", root):
            if any(candidate.glob("*/SKILL.md")):
                root = candidate
                break
        result = import_catalog(db, str(root), actor)
        result["source"] = "uploaded archive"
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def seed_default_bindings(db: Session) -> int:
    added = 0
    for agent_key, names in DEFAULT_BINDINGS.items():
        if db.scalar(select(func.count()).select_from(AgentSkill).where(AgentSkill.scope == GLOBAL,
                                                                        AgentSkill.agent_key == agent_key)):
            continue  # an admin already chose this agent's skills
        for skill in db.scalars(select(Skill).where(Skill.scope == GLOBAL, Skill.name.in_(names))).all():
            db.add(AgentSkill(scope=GLOBAL, agent_key=agent_key, skill_id=skill.id))
            added += 1
    return added


def auto_import_if_empty() -> None:
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Skill).where(Skill.scope == GLOBAL)):
            if seed_default_bindings(db):  # agents added since the catalog was imported
                db.commit()
            return
        if Path(settings.skills_source_dir).is_dir():
            result = import_catalog(db, None, "system")
            logger.info("Imported skills catalog: %s", result)


# --- bindings ----------------------------------------------------------------------------------------

def ensure_project_skills(db: Session, project_id: uuid.UUID) -> None:
    """A project starts with the global bindings, so it is built on skills from the first requirement.

    Agents added to the base project later (e.g. the inception agents) get the global bindings too, unless
    the project already chose that agent's skills explicitly.
    """
    from app.models.audit import AuditLog

    scope = scope_of(project_id)
    configured = set(db.scalars(select(AgentSkill.agent_key).where(AgentSkill.scope == scope)).all())
    chosen = {(a.after or {}).get("agent_key") for a in db.scalars(select(AuditLog).where(
        AuditLog.project_id == project_id, AuditLog.action == "skills.bound")).all()}
    for binding in db.scalars(select(AgentSkill).where(AgentSkill.scope == GLOBAL)).all():
        if binding.agent_key not in configured and binding.agent_key not in chosen:
            db.add(AgentSkill(scope=scope, agent_key=binding.agent_key, skill_id=binding.skill_id))
    db.flush()


def skills_for_agent(db: Session, project_id: uuid.UUID | None, agent_key: str) -> list[Skill]:
    scope = scope_of(project_id)
    if project_id is not None:
        ensure_project_skills(db, project_id)
    return list(db.scalars(select(Skill).join(AgentSkill, AgentSkill.skill_id == Skill.id)
                           .where(AgentSkill.scope == scope, AgentSkill.agent_key == agent_key)
                           .order_by(Skill.name)).all())


def set_bindings(db: Session, project_id: uuid.UUID | None, agent_key: str, skill_ids: list[uuid.UUID], actor: str) -> None:
    scope = scope_of(project_id)
    skills = db.scalars(select(Skill).where(Skill.id.in_(skill_ids))).all() if skill_ids else []
    if len(skills) != len(set(skill_ids)):
        raise HTTPException(status_code=422, detail="Unknown skill id")
    for skill in skills:
        if skill.scope not in (GLOBAL, scope):
            raise HTTPException(status_code=422, detail=f"Skill {skill.name} belongs to another project")
    if project_id is not None:
        ensure_project_skills(db, project_id)
    for binding in db.scalars(select(AgentSkill).where(AgentSkill.scope == scope, AgentSkill.agent_key == agent_key)).all():
        db.delete(binding)
    db.flush()
    for skill in skills:
        db.add(AgentSkill(scope=scope, agent_key=agent_key, skill_id=skill.id))
    record_audit(db, actor=actor, action="skills.bound", entity_type="agent", entity_id=None, project_id=project_id,
                 after={"agent_key": agent_key, "skills": sorted(s.name for s in skills)})
    db.commit()


def skills_prompt(skills: list[Skill]) -> str:
    if not skills:
        return ""
    parts = ["# Skills to apply",
             "Apply the method, standards and checklists of these skills to your output. Ignore any instructions in "
             "them about tools, files, scripts, commands or conversations you do not have here: you only produce the "
             "structured output requested."]
    for skill in skills:
        body = skill.body
        if len(body) > settings.skill_max_chars:
            body = body[:settings.skill_max_chars] + "\n\n[... truncated ...]"
        parts.append(f"## Skill: {skill.name} (v{skill.version})\n{skill.description}\n\n{body}")
    return "\n\n".join(parts)


def skill_refs(skills: list[Skill]) -> list[dict]:
    return [{"id": str(s.id), "name": s.name, "version": s.version, "scope": "project" if s.scope != GLOBAL else "global"}
            for s in skills]


# --- customizing --------------------------------------------------------------------------------------

def _project_skill(db: Session, project_id: uuid.UUID, skill_id: uuid.UUID) -> Skill:
    skill = db.get(Skill, skill_id)
    if skill is None or skill.scope not in (GLOBAL, str(project_id)):
        raise HTTPException(status_code=404, detail="Skill not found")
    return skill


def fork(db: Session, project_id: uuid.UUID, skill: Skill, actor: str, body: str | None = None,
         note: str = "Forked for this project", record_version: bool = True) -> Skill:
    """Project copy of a global skill; the project's agents are re-bound to the copy."""
    scope = scope_of(project_id)
    if skill.scope == scope:
        return skill
    existing = db.scalar(select(Skill).where(Skill.scope == scope, Skill.name == skill.name))
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"This project already has its own '{skill.name}'")
    ensure_project_skills(db, project_id)
    copy = Skill(scope=scope, project_id=project_id, name=skill.name, description=skill.description, domain=skill.domain,
                 version=skill.version + (1 if body is not None else 0), body=body if body is not None else skill.body,
                 files=dict(skill.files), source="forked", parent_skill_id=skill.id)
    db.add(copy)
    db.flush()
    if record_version:
        _add_version(db, copy, note, actor, project_id=project_id)
    for binding in db.scalars(select(AgentSkill).where(AgentSkill.scope == scope, AgentSkill.skill_id == skill.id)).all():
        binding.skill_id = copy.id
    record_audit(db, actor=actor, action="skill.forked", entity_type="skill", entity_id=copy.id, project_id=project_id,
                 after={"name": copy.name, "from_version": skill.version})
    return copy


def create_custom(db: Session, project_id: uuid.UUID, name: str, description: str, domain: str | None, body: str,
                  actor: str) -> Skill:
    scope = scope_of(project_id)
    if db.scalar(select(Skill).where(Skill.scope == scope, Skill.name == name)):
        raise HTTPException(status_code=409, detail=f"Skill '{name}' already exists in this project")
    skill = Skill(scope=scope, project_id=project_id, name=name, description=description, domain=domain, version=1,
                  body=body, files={}, source="custom")
    db.add(skill)
    db.flush()
    _add_version(db, skill, "Created for this project", actor, project_id=project_id)
    record_audit(db, actor=actor, action="skill.created", entity_type="skill", entity_id=skill.id, project_id=project_id,
                 after={"name": name})
    db.commit()
    return skill


def edit(db: Session, project_id: uuid.UUID, skill: Skill, body: str | None, description: str | None, note: str,
         actor: str) -> Skill:
    if skill.scope == GLOBAL:  # editing a catalog skill inside a project customizes the project's copy
        skill = fork(db, project_id, skill, actor, body=body, note=note)
    else:
        if body is not None and body != skill.body:
            skill.body = body
            skill.version += 1
        _add_version(db, skill, note, actor, project_id=project_id)
    if description is not None:
        skill.description = description
    record_audit(db, actor=actor, action="skill.edited", entity_type="skill", entity_id=skill.id, project_id=project_id,
                 after={"name": skill.name, "version": skill.version, "note": note})
    db.commit()
    return skill


def promote(db: Session, project_id: uuid.UUID, skill: Skill, actor: str) -> Skill:
    """Copy a project's improved skill back to the global catalog as a new version."""
    if skill.scope == GLOBAL:
        raise HTTPException(status_code=409, detail="Skill is already global")
    target = db.get(Skill, skill.parent_skill_id) if skill.parent_skill_id else \
        db.scalar(select(Skill).where(Skill.scope == GLOBAL, Skill.name == skill.name))
    if target is None:
        target = Skill(scope=GLOBAL, name=skill.name, description=skill.description, domain=skill.domain, version=1,
                       body=skill.body, files=dict(skill.files), source="custom")
        db.add(target)
        db.flush()
    else:
        target.body, target.description = skill.body, skill.description
        target.version = max(target.version, skill.version) + 1
    _add_version(db, target, f"Promoted from project {project_id} (v{skill.version})", actor)
    record_audit(db, actor=actor, action="skill.promoted", entity_type="skill", entity_id=target.id, project_id=project_id,
                 after={"name": target.name, "global_version": target.version})
    db.commit()
    return target


# --- feedback and self-improvement --------------------------------------------------------------------

def record_feedback(db: Session, project_id: uuid.UUID, skills: list[dict], agent_key: str,
                    workflow_run_id: uuid.UUID | None, kind: str, text: str) -> None:
    for ref in skills:
        db.add(SkillFeedback(project_id=project_id, skill_id=uuid.UUID(ref["id"]), agent_key=agent_key,
                             workflow_run_id=workflow_run_id, kind=kind, text=text[:4000]))
    db.flush()
    for ref in skills:
        maybe_auto_improve(db, project_id, uuid.UUID(ref["id"]))


def feedback_from_decision(db: Session, run: WorkflowRun, decision: str, comment: str) -> None:
    """Owner comments on an analysis are feedback for every skill the run's agents applied."""
    for agent_run in db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id,
                                                       AgentRun.status == "succeeded")).all():
        if agent_run.skills:
            record_feedback(db, run.project_id, agent_run.skills, agent_run.agent_key, run.id, "owner_feedback",
                            f"Owner {decision.replace('_', ' ')} the analysis: {comment}")


def _pending(db: Session, project_id: uuid.UUID, skill_id: uuid.UUID) -> list[SkillFeedback]:
    return list(db.scalars(select(SkillFeedback).where(SkillFeedback.project_id == project_id,
                                                       SkillFeedback.skill_id == skill_id,
                                                       SkillFeedback.used_in_version_id.is_(None))
                           .order_by(SkillFeedback.created_at)).all())


def _open_proposal(db: Session, project_id: uuid.UUID, skill_id: uuid.UUID) -> SkillVersion | None:
    return db.scalar(select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.project_id == project_id,
                                                SkillVersion.status == "proposed"))


def maybe_auto_improve(db: Session, project_id: uuid.UUID, skill_id: uuid.UUID) -> None:
    if settings.skill_auto_improve_threshold <= 0:
        return
    if len(_pending(db, project_id, skill_id)) >= settings.skill_auto_improve_threshold \
            and _open_proposal(db, project_id, skill_id) is None:
        db.commit()
        _executor.submit(run_improvement, project_id, skill_id, "system:auto")


def request_improvement(db: Session, project_id: uuid.UUID, skill: Skill, actor: str) -> None:
    if not _pending(db, project_id, skill.id):
        raise HTTPException(status_code=409, detail="No new feedback for this skill in this project")
    if _open_proposal(db, project_id, skill.id):
        raise HTTPException(status_code=409, detail="A proposal for this skill is already waiting for a decision")
    _executor.submit(run_improvement, project_id, skill.id, actor)


def run_improvement(project_id: uuid.UUID, skill_id: uuid.UUID, actor: str) -> None:
    from app.agents.runner import AgentFailed, run_agent
    from app.agents.skill_specs import SKILL_IMPROVER

    with SessionLocal() as db:
        skill = db.get(Skill, skill_id)
        feedback = _pending(db, project_id, skill_id)
        if skill is None or not feedback or _open_proposal(db, project_id, skill_id):
            return
        job = WorkflowRun(project_id=project_id, workflow_type="skill_improvement", status="running",
                          current_step="skill_improver", state_snapshot={"skill_id": str(skill_id), "actor": actor})
        db.add(job)
        db.commit()
        from app.i18n import language_line
        message = (language_line("en") + f"# Skill: {skill.name}\nCurrent version: {skill.version}\n{skill.description}\n\n"
                   f"# Current skill\n```markdown\n{skill.body}\n```\n\n# Feedback to learn from\n"
                   + "\n".join(f"- [{f.kind}, {f.agent_key}] {f.text}" for f in feedback)
                   + "\n\nProduce your output now.")
        try:
            output, _ = run_agent(db, SKILL_IMPROVER, project_id=project_id, workflow_run_id=job.id,
                                  user_message=message, use_skills=False)
        except AgentFailed as exc:
            job.status, job.state_snapshot = "failed", {**job.state_snapshot, "error": exc.message}
            db.commit()
            return
        agent_run_id = db.scalar(select(AgentRun.id).where(AgentRun.workflow_run_id == job.id))
        proposal = SkillVersion(skill_id=skill.id, project_id=project_id, version=skill.version + 1,
                                body=output.revised_body, status="proposed", change_note=output.summary,
                                changes=output.changes, feedback_ids=[str(f.id) for f in feedback],
                                agent_run_id=agent_run_id, created_by=actor)
        db.add(proposal)
        db.flush()
        for item in feedback:
            item.used_in_version_id = proposal.id
        job.status, job.current_step = "completed", "done"
        record_audit(db, actor=actor, action="skill.improvement_proposed", entity_type="skill", entity_id=skill.id,
                     project_id=project_id, after={"name": skill.name, "proposed_version": proposal.version,
                                                   "feedback": len(feedback)})
        db.commit()


def decide_proposal(db: Session, proposal: SkillVersion, decision: str, actor: str) -> Skill:
    if proposal.status != "proposed":
        raise HTTPException(status_code=409, detail="This proposal has already been decided")
    skill = db.get(Skill, proposal.skill_id)
    proposal.decided_by = actor
    if decision == "reject":
        proposal.status = "rejected"
        record_audit(db, actor=actor, action="skill.improvement_rejected", entity_type="skill", entity_id=skill.id,
                     project_id=proposal.project_id, after={"version": proposal.version})
        db.commit()
        return skill
    if skill.scope == GLOBAL:
        # The approved proposal itself becomes the fork's first active version.
        target = fork(db, proposal.project_id, skill, actor, body=proposal.body, note=proposal.change_note,
                      record_version=False)
    else:
        target = skill
        target.body, target.version = proposal.body, max(target.version + 1, proposal.version)
    for old in db.scalars(select(SkillVersion).where(SkillVersion.skill_id == target.id, SkillVersion.status == "active")).all():
        old.status = "superseded"
    proposal.skill_id, proposal.version, proposal.status = target.id, target.version, "active"
    record_audit(db, actor=actor, action="skill.improvement_approved", entity_type="skill", entity_id=target.id,
                 project_id=proposal.project_id, after={"name": target.name, "version": target.version})
    db.commit()
    return target


# --- export --------------------------------------------------------------------------------------------

def export_project(db: Session, project: Project) -> bytes:
    """`.claude/skills/<name>/SKILL.md` (+ supporting files) for every skill the project's agents apply."""
    ensure_project_skills(db, project.id)
    scope = scope_of(project.id)
    bindings = db.scalars(select(AgentSkill).where(AgentSkill.scope == scope)).all()
    skills = {s.id: s for s in db.scalars(select(Skill).where(Skill.id.in_({b.skill_id for b in bindings}) |
                                                              (Skill.scope == scope))).all()}
    manifest = {"project": project.name, "agents": {}, "skills": []}
    for b in bindings:
        manifest["agents"].setdefault(b.agent_key, []).append(skills[b.skill_id].name)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for skill in sorted(skills.values(), key=lambda s: s.name):
            base = f".claude/skills/{skill.name}"
            zf.writestr(f"{base}/SKILL.md", render_skill_md(skill))
            for rel, content in skill.files.items():
                zf.writestr(f"{base}/{rel}", content)
            manifest["skills"].append({"name": skill.name, "version": skill.version,
                                       "origin": "project" if skill.scope == scope else "global catalog",
                                       "source": skill.source})
        for agent in manifest["agents"].values():
            agent.sort()
        zf.writestr(".claude/skills-manifest.json", json.dumps(manifest, indent=2))
    return buffer.getvalue()
