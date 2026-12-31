"""Idea analysis (inception): the gate at the start of every new project.

The three inception agents analyse the project's brief, links and images, look for similar ideas
(known products, the owner's benchmarks, and other projects on this platform), and recommend whether to
proceed. The owner approves (the proposed features become the first requirements), requests changes
(re-analysis with the comment), or rejects. Requirement analysis waits until the idea is approved or
the stage is explicitly skipped.
"""
import base64
import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.inception_specs import (INCEPTION_PIPELINE, IdeaAnalysisOutput, JourneyOutput, MarketResearchOutput,
                                        ProductStrategyOutput, check_idea, check_journey, check_market, check_strategy)
from app.agents.runner import AgentFailed, run_agent
from app.core.config import settings
from app.db.session import SessionLocal
from app.i18n import localize_markdown
from app.llm.catalog import ModelSelection
from app.models.backlog import Report
from app.models.project import Project, ProjectAsset, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import project_files, provenance, questions, stopping
from app.services.audit import record_audit
from app.services.workspace import workspace_root

logger = logging.getLogger(__name__)
WORKFLOW_TYPE = "project_inception"
ACTIVE = ("queued", "running", "awaiting_approval")
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="inception")
# The scope fields of the brief, in the order the agents read them
SCOPE_FIELDS = (("main_requirements", "Main requirements"), ("pages", "Pages"), ("screens", "Screens"),
                ("features", "Features"))
STOPWORDS = set("the a an and or of to for with in on by is are be will can that this from as at it its our their your "
                "users user system platform app application project new".split())
PRIORITY = {"must": "high", "should": "medium", "could": "low"}


# --- assets --------------------------------------------------------------------------------------------

def asset_path(asset: ProjectAsset) -> Path:
    suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}[asset.media_type]
    return workspace_root() / ".project-assets" / str(asset.project_id) / f"{asset.id}{suffix}"


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _images(db: Session, project_id: uuid.UUID) -> tuple[list[ProjectAsset], list[dict]]:
    assets = db.scalars(select(ProjectAsset).where(ProjectAsset.project_id == project_id)
                        .order_by(ProjectAsset.created_at)).all()
    payload = []
    for asset in assets:
        path = asset_path(asset)
        if path.is_file():
            payload.append({"media_type": asset.media_type, "data": base64.b64encode(path.read_bytes()).decode()})
    return list(assets), payload


# --- similar projects on this platform ------------------------------------------------------------------

def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z-]{2,}", text.lower()) if w not in STOPWORDS}


def project_text(project: Project) -> str:
    brief = project.brief or {}
    return " ".join([project.name, project.description or "", brief.get("problem", ""), brief.get("target_users", ""),
                     *brief.get("goals", []), *brief.get("examples", []),
                     *[i for key, _ in SCOPE_FIELDS for i in brief.get(key, [])]])


def similar_projects(db: Session, project: Project, limit: int = 5) -> list[dict]:
    """Other projects whose name and brief share many words with this one (Jaccard similarity)."""
    mine = _words(project_text(project))
    matches = []
    for other in db.scalars(select(Project).where(Project.id != project.id)).all():
        theirs = _words(project_text(other))
        if mine and theirs:
            score = len(mine & theirs) / len(mine | theirs)
            if score >= 0.12:
                matches.append({"project_id": str(other.id), "name": other.name, "score": round(score, 2),
                                "shared_words": sorted(mine & theirs)[:12], "description": (other.description or "")[:300]})
    return sorted(matches, key=lambda m: -m["score"])[:limit]


# --- context -----------------------------------------------------------------------------------------------

def build_context(db: Session, project: Project, state: dict, assets: list[ProjectAsset],
                  agent_key: str | None = None) -> str:
    brief = project.brief or {}
    from app.services import stacks
    lines = [f"# Project: {project.name}", "", "# Idea", project.description or "(no description)", "",
             *([stacks.project_context(project), ""] if stacks.project_context(project) else []),
             "# Technologies the platform has (others are built on demand)",
             *[f"- {k}: {v['label']}" for k, v in stacks.catalog().items() if v["status"] == "ready"], "", "# Brief"]
    for label, key in (("Problem", "problem"), ("Target users", "target_users"), ("Constraints", "constraints"),
                       ("Notes", "notes")):
        lines.append(f"{label}: {brief.get(key) or '(not provided)'}")
    for label, key in (("Goals", "goals"), ("Examples", "examples"), ("Success metrics", "success_metrics"),
                       *[(label, key) for key, label in SCOPE_FIELDS]):
        items = brief.get(key) or []
        lines.append(f"{label}:" + ("".join(f"\n- {i}" for i in items) if items else " (not provided)"))
    lines += ["", "# Links provided by the owner"]
    lines += [f"- [{link['kind']}] {link['url']} — {link.get('title') or ''}: {link.get('notes') or ''}"
              for link in project.links or []] or ["(none)"]
    lines += ["", "# Images attached"]
    lines += [f"- {a.filename}: {a.caption or '(no caption)'}" for a in assets] or ["(none)"]
    lines += ["", "# Possibly similar projects on this platform"]
    lines += [f"- {m['name']} (similarity {m['score']}; shared: {', '.join(m['shared_words'])}): {m['description']}"
              for m in state.get("internal_matches", [])] or ["(none)"]
    if project.additions:
        lines += ["", "# Features and requirements the owner added (include each one as a proposed requirement)"]
        lines += [f"- [{a['priority']}] {a['title']}: {a['description']}" for a in project.additions]
    lines += questions.context_section(state.get("answers") or [])
    if state.get("feedback"):
        lines += ["", "# Feedback from the project owner on the previous analysis (address all of it)", state["feedback"]]
    from app.agents import context
    keys = [s.key for s in INCEPTION_PIPELINE]
    before = keys[:keys.index(agent_key)] if agent_key in keys else keys
    earlier = [(s.display_name, state["outputs"][s.key]) for s in INCEPTION_PIPELINE
               if s.key in before and s.key in state["outputs"]]
    room = context.budget() - sum(len(x) for x in lines) - 2000
    for section in context.json_sections(earlier, max(room, 1000)):
        lines += ["", section]
    from app.i18n import language_line
    return language_line(project.language) + "\n".join(lines) + "\n\nProduce your output now."


# --- workflow -------------------------------------------------------------------------------------------------

def latest_run(db: Session, project_id: uuid.UUID) -> WorkflowRun | None:
    return db.scalar(select(WorkflowRun).where(WorkflowRun.project_id == project_id,
                                               WorkflowRun.workflow_type == WORKFLOW_TYPE)
                     .order_by(WorkflowRun.created_at.desc()))


STEP_KEYS = [spec.key for spec in INCEPTION_PIPELINE]
PASSED = ("approved", "skipped")


def start(db: Session, project: Project, actor: str, models: ModelSelection | None = None, feedback: str | None = None,
          previous: WorkflowRun | None = None, from_step: str | None = None) -> WorkflowRun:
    """Start an idea analysis. `from_step` reruns from that agent, reusing the earlier agents' outputs from the latest
    run. On an approved idea this is an improvement round: the idea stays approved while it runs, and approving it
    updates the brief and adds only the requirements that do not exist yet."""
    current = latest_run(db, project.id)
    if current is not None and current.status in ("queued", "running"):
        raise HTTPException(status_code=409, detail="The idea analysis is already running")
    if from_step is not None and from_step not in STEP_KEYS:
        raise HTTPException(status_code=422, detail=f"Unknown step {from_step!r}; one of {', '.join(STEP_KEYS)}")
    source = previous or current
    reused: dict = {}
    outputs: dict = {}
    if from_step and from_step != STEP_KEYS[0]:
        if source is None:
            raise HTTPException(status_code=409, detail="Run the full idea analysis first")
        for key in STEP_KEYS[:STEP_KEYS.index(from_step)]:
            if key not in source.state_snapshot.get("outputs", {}):
                raise HTTPException(status_code=409, detail=f"The latest run has no {key} output to reuse; rerun from an earlier step")
            outputs[key] = source.state_snapshot["outputs"][key]
            reused[key] = source.state_snapshot.get("reused", {}).get(key) or str(source.id)
    if current is not None and current.status == "awaiting_approval" and current is not previous:
        _supersede(db, current, actor)
    if models is None and source is not None:
        models = ModelSelection.model_validate(source.state_snapshot.get("models") or {})
    improvement = project.inception_status == "approved" or bool(source and source.state_snapshot.get("improvement")
                                                                 and project.inception_status in PASSED)
    state = {"project_id": str(project.id), "actor": actor, "feedback": feedback, "outputs": outputs, "warnings": {},
             "models": (models or ModelSelection()).model_dump(mode="json"), "reused": reused, "from_step": from_step,
             "improvement": improvement, "status_before": project.inception_status,
             "previous_run_id": str(source.id) if source else None, "answers": questions.carried(source),
             "internal_matches": similar_projects(db, project)}
    run = WorkflowRun(project_id=project.id, workflow_type=WORKFLOW_TYPE, status="queued", current_step="queued",
                      state_snapshot=state)
    db.add(run)
    if not improvement:
        project.inception_status = "analyzing"
    db.flush()
    record_audit(db, actor=actor, action="inception.started", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"workflow_run_id": str(run.id), "feedback": feedback,
                                               "from_step": from_step, "improvement": improvement})
    db.commit()
    _executor.submit(run_pipeline, run.id)
    return run


def _supersede(db: Session, run: WorkflowRun, actor: str) -> None:
    """A newer analysis replaces one that was still waiting for a decision."""
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == run.id, Approval.status == "pending"))
    if approval is not None:
        approval.status, approval.decided_by = "superseded", actor
        approval.decided_at = datetime.now(timezone.utc)
        approval.decision = "Replaced by a newer analysis"
    run.status, run.current_step = "superseded", "done"


def _restore_status(project: Project, run: WorkflowRun) -> None:
    before = run.state_snapshot.get("status_before")
    project.inception_status = before if run.state_snapshot.get("improvement") and before in PASSED else "not_started"


def resume(db: Session, run: WorkflowRun, actor: str, agent_key: str | None = None, choice=None) -> WorkflowRun:
    """Continue from the first agent without an output; `choice` switches that agent's model (retry another model)."""
    if run.status != "failed":
        raise HTTPException(status_code=409, detail="Only a failed or stopped idea analysis can be resumed")
    run.status = "queued"
    run.state_snapshot = with_model(run.state_snapshot, agent_key, choice) | {"error": None, "stopped": None}
    if not run.state_snapshot.get("improvement"):
        db.get(Project, run.project_id).inception_status = "analyzing"
    db.commit()
    _executor.submit(run_pipeline, run.id)
    return run


def with_model(state: dict, agent_key: str | None, choice) -> dict:
    if not (agent_key and choice):
        return dict(state)
    models = dict(state.get("models") or {})
    models["agents"] = {**(models.get("agents") or {}), agent_key: choice.model_dump(mode="json")}
    return {**state, "models": models}


def run_pipeline(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        project = db.get(Project, run.project_id)
        actor = run.state_snapshot.get("actor", "system")
        try:
            run.status = "running"
            db.commit()
            assets, images = _images(db, project.id)
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            urls = [link["url"] for link in project.links or []]
            validators = {"idea_analyst": check_idea, "market_researcher": lambda out: check_market(out, urls),
                          "product_strategist": check_strategy, "experience_designer": check_journey}
            for spec in INCEPTION_PIPELINE:
                state = run.state_snapshot
                if spec.key in state["outputs"]:
                    continue
                stopping.check(run.id, spec.key)
                run.current_step = spec.key
                db.commit()
                output, warnings = run_agent(db, spec, project_id=project.id, workflow_run_id=run.id,
                                             user_message=build_context(db, project, state, assets, spec.key),
                                             validate=validators[spec.key], choice=models.choice_for(spec.key),
                                             images=images)
                stopping.check(run.id, spec.key)  # stopped while it ran: its answer is not used
                run.state_snapshot = {**state, "outputs": {**state["outputs"], spec.key: output.model_dump(mode="json")},
                                      "warnings": {**state["warnings"], spec.key: warnings}}
                db.commit()
            strategy = run.state_snapshot["outputs"]["product_strategist"]
            market = run.state_snapshot["outputs"]["market_researcher"]
            report = Report(project_id=project.id, workflow_run_id=run.id, kind="project_inception", subject_type="project",
                            subject_id=project.id, title=f"Idea analysis — {project.name}",
                            content_markdown=localize_markdown(build_report(db, run, project, assets), project.language))
            db.add(report)
            db.flush()
            db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="PROJECT_INCEPTION",
                            requested_by="inception_workflow", status="pending",
                            requested_data={"project": project.name, "report_id": str(report.id),
                                            "recommendation": strategy["recommendation"],
                                            "originality": market["originality"],
                                            "proposed_requirements": len(strategy["initial_features"])}))
            run.status, run.current_step = "awaiting_approval", "human_approval"
            if not run.state_snapshot.get("improvement"):
                project.inception_status = "awaiting_approval"
            record_audit(db, actor=actor, action="inception.completed", entity_type="project", entity_id=project.id,
                         project_id=project.id, after={"recommendation": strategy["recommendation"],
                                                       "originality": market["originality"]})
            db.commit()
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the run
            db.rollback()
            if isinstance(exc, stopping.Stopped):
                message = "Stopped"
            elif isinstance(exc, AgentFailed):
                message = f"{exc.agent_key} failed: {exc.message}"
            else:
                logger.exception("Idea analysis %s failed", run_id)
                message = "Unexpected error in the idea analysis; see server logs"
            run = db.get(WorkflowRun, run_id)
            message = stopping.stopped_message(db, run, exc, message) or message
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": message}
            _restore_status(db.get(Project, run.project_id), run)
            db.commit()
        project_files.sync_quietly(run.project_id)


def recover_interrupted() -> int:
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("queued", "running")))).all()
        for run in runs:
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": "Interrupted by a server restart; resume it"}
            _restore_status(db.get(Project, run.project_id), run)
        db.commit()
        return len(runs)


# --- decision --------------------------------------------------------------------------------------------------

def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str,
           create_requirements: bool = True, apply_brief: bool = True) -> tuple[WorkflowRun | None, list[str]]:
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval has already been decided")
    if decision == "request_changes" and not (comment or "").strip():
        raise HTTPException(status_code=422, detail="Describe the changes you want in 'comment'")
    run = db.get(WorkflowRun, approval.workflow_run_id)
    project = db.get(Project, run.project_id)
    improvement = bool(run.state_snapshot.get("improvement"))
    if decision != "approve" and (comment or "").strip():
        from app.services.skills import feedback_from_decision
        feedback_from_decision(db, run, decision, comment)
    approval.status = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested"}[decision]
    approval.decision, approval.decided_by, approval.decided_at = comment, actor, datetime.now(timezone.utc)
    questions.promote(run, actor)  # saved answers are kept whatever the decision
    run.status, run.current_step = {"approve": "approved", "reject": "rejected",
                                    "request_changes": "changes_requested"}[decision], "done"
    created: list[str] = []
    brief_change = None
    if decision == "approve":
        project.inception_status = "approved"
        if apply_brief:
            brief_change = apply_refined_brief(db, project, run, actor)
        if create_requirements:
            created = _create_requirements(db, project, run)
        suggestion = (run.state_snapshot.get("outputs", {}).get("product_strategist") or {}).get("technology")
        if suggestion and (suggestion.get("preset") or suggestion.get("description")):  # the owner confirms it
            project.code_settings = {**(project.code_settings or {}),
                                     "suggested_stack": {**suggestion, "by": "product_strategist"}}
    elif decision == "reject":
        _restore_status(project, run) if improvement else setattr(project, "inception_status", "rejected")
    record_audit(db, actor=actor, action=f"inception.{approval.status}", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"comment": comment, "requirements_created": created,
                                               "brief_updated": bool(brief_change), "improvement": improvement})
    db.commit()
    new_run = start(db, project, actor, feedback=comment, previous=run) if decision == "request_changes" else None
    project_files.sync_quietly(project.id)
    return new_run, created


BRIEF_FIELDS = ("problem", "target_users", "goals", "constraints", "success_metrics", "notes")


def proposed_brief(project: Project, run: WorkflowRun) -> dict | None:
    """The brief the Product Strategist proposes, as {field: {"current": ..., "proposed": ...}} for changed fields."""
    refined = (run.state_snapshot.get("outputs", {}).get("product_strategist") or {}).get("refined_brief")
    if not refined:
        return None
    brief = project.brief or {}
    changes = {}
    if (refined.get("description") or "").strip() and refined["description"].strip() != (project.description or "").strip():
        changes["description"] = {"current": project.description or "", "proposed": refined["description"].strip()}
    for field in BRIEF_FIELDS:
        value = refined.get(field)
        value = [v.strip() for v in value if v and v.strip()] if isinstance(value, list) else (value or "").strip()
        if value and value != brief.get(field, [] if isinstance(value, list) else ""):
            changes[field] = {"current": brief.get(field, [] if isinstance(value, list) else ""), "proposed": value}
    return changes


def apply_refined_brief(db: Session, project: Project, run: WorkflowRun, actor: str) -> dict | None:
    changes = proposed_brief(project, run)
    if not changes:
        return None
    before = {"description": project.description, "brief": dict(project.brief or {})}
    brief = dict(project.brief or {})
    for field, change in changes.items():
        if field == "description":
            project.description = change["proposed"][:20000]
        else:
            brief[field] = change["proposed"][:30] if isinstance(change["proposed"], list) else change["proposed"][:10000]
    project.brief = brief
    record_audit(db, actor=actor, action="project.brief_refined", entity_type="project", entity_id=project.id,
                 project_id=project.id, before=before,
                 after={"description": project.description, "brief": brief, "workflow_run_id": str(run.id)})
    return changes


def _normal(title: str) -> str:
    return re.sub(r"\W+", " ", title.lower()).strip()


def _create_requirements(db: Session, project: Project, run: WorkflowRun) -> list[str]:
    """One requirement per proposed feature, skipping titles the project already has (re-analysis rounds). Every
    feature the owner added becomes a requirement card too, even if the strategist left it out."""
    db.get(Project, project.id, with_for_update=True)
    existing = db.scalars(select(Requirement).where(Requirement.project_id == project.id)).all()
    numbers = [int(r.key.split("-")[1]) for r in existing if r.key.split("-")[-1].isdigit()]
    by_title = {_normal(r.title): r.key for r in existing}
    next_number = max(numbers, default=0) + 1
    keys = []

    def create(title: str, description: str, priority: str, source: str) -> None:
        nonlocal next_number
        requirement = Requirement(project_id=project.id, key=f"R-{next_number}", title=title[:250],
                                  description=description, source=source, priority=priority)
        db.add(requirement)
        keys.append(requirement.key)
        by_title[_normal(title)] = requirement.key
        next_number += 1

    for feature in run.state_snapshot["outputs"]["product_strategist"]["initial_features"]:
        if _normal(feature["title"]) not in by_title:
            create(feature["title"], f"{feature['description']}\n\nWhy: {feature['rationale']}", PRIORITY[feature["priority"]],
                   "inception")
    additions = [dict(a) for a in project.additions]
    for addition in additions:
        if not addition.get("requirement"):
            if _normal(addition["title"]) not in by_title:
                create(addition["title"], addition["description"], addition["priority"], "owner_addition")
            addition["requirement"] = by_title[_normal(addition["title"])]
    project.additions = additions
    return keys


def add_feature(db: Session, project: Project, actor: str, items: list[dict], target: str,
                from_step: str | None = None, analyse: bool = False, models: ModelSelection | None = None) -> dict:
    """Features or requirements the owner adds from the Idea page (one or several at once).
    target "idea": kept with the project and the idea analysis runs again once (from `from_step`) so the agents fold
    them into the product direction and the journey; each becomes a requirement card on approval.
    target "requirement": the requirement cards are created now, and analysed by the requirement agents if `analyse`."""
    known = {_normal(a["title"]) for a in project.additions}
    seen = set()
    for item in items:
        key = _normal(item["title"])
        if key in known or key in seen:
            raise HTTPException(status_code=409, detail=f"'{item['title']}' is already added")
        seen.add(key)
    stamp = datetime.now(timezone.utc).isoformat()
    additions = [{"id": str(uuid.uuid4()), "title": i["title"].strip(), "description": i["description"].strip(),
                  "priority": i.get("priority", "medium"), "target": target, "requirement": None, "added_by": actor,
                  "added_at": stamp} for i in items]
    result: dict = {"additions": additions, "workflow_run_id": None, "requirements": [], "started": [], "skipped": []}
    if target == "requirement":
        from app.services import analysis
        if analyse:
            require_passed(project)
        existing = {_normal(r.title): r for r in db.scalars(select(Requirement).where(Requirement.project_id == project.id))}
        new_items = [i for i in additions if _normal(i["title"]) not in existing]
        created = analysis.create_requirements(db, project, new_items, actor, source="owner_addition")
        by_title = {**existing, **{_normal(r.title): r for r in created}}
        for addition in additions:
            addition["requirement"] = by_title[_normal(addition["title"])].key
        result["requirements"] = [a["requirement"] for a in additions]
        project.additions = [*project.additions, *additions]
        record_audit(db, actor=actor, action="project.features_added", entity_type="project", entity_id=project.id,
                     project_id=project.id, after={"additions": additions})
        db.commit()
        if analyse:
            result.update(analysis.start_many(db, [by_title[_normal(a["title"])] for a in additions], actor, models))
        return result
    current = latest_run(db, project.id)
    if current is not None and current.status in ("queued", "running"):
        raise HTTPException(status_code=409, detail="The idea analysis is running; add the features when it finishes")
    project.additions = [*project.additions, *additions]
    record_audit(db, actor=actor, action="project.features_added", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"additions": additions})
    db.commit()
    listed = "; ".join(f"{a['title']}: {a['description']}" for a in additions)
    run = start(db, project, actor, models, feedback=f"The owner added features to include: {listed}",
                from_step=from_step if current is not None else None)
    result["workflow_run_id"] = run.id
    return result


def remove_feature(db: Session, project: Project, addition_id: str, actor: str) -> None:
    addition = next((a for a in project.additions if a["id"] == addition_id), None)
    if addition is None:
        raise HTTPException(status_code=404, detail="Added feature not found")
    if addition.get("requirement"):
        raise HTTPException(status_code=409, detail=f"It is already requirement {addition['requirement']}; manage it there")
    project.additions = [a for a in project.additions if a["id"] != addition_id]
    record_audit(db, actor=actor, action="project.feature_removed", entity_type="project", entity_id=project.id,
                 project_id=project.id, before=addition)
    db.commit()


def skip(db: Session, project: Project, reason: str, actor: str) -> Project:
    current = latest_run(db, project.id)
    if project.inception_status in ("analyzing", "awaiting_approval") or (current and current.status in ACTIVE):
        raise HTTPException(status_code=409, detail="Decide on the running idea analysis first")
    project.inception_status = "skipped"
    record_audit(db, actor=actor, action="inception.skipped", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"reason": reason})
    db.commit()
    return project


def require_passed(project: Project) -> None:
    if settings.inception_gate and project.inception_status not in ("approved", "skipped"):
        raise HTTPException(status_code=409, detail="Analyse and approve the project idea first (or skip the idea analysis)")


# --- report ------------------------------------------------------------------------------------------------------

def _bullets(items) -> str:
    lines = [f"- {i}" for i in items if i]
    return "\n".join(lines) or "_None._"


def journey_markdown(j: JourneyOutput, by_line: str = "") -> list[str]:
    names = {s.ref: s.name for s in j.screens}
    lines = ["## User journey: entry points, screens and flows", by_line, "", "**Entry points**",
             _bullets(f"{e.name} ({e.who}) → {e.lands_on} {names.get(e.lands_on, '')}" for e in j.entry_points), "",
             "| Screen | Purpose | Key elements | First run |", "|---|---|---|---|",
             *[f"| {s.ref} {s.name} | {s.purpose} | {'; '.join(s.key_elements)} | {'yes' if s.first_run else ''} |"
               for s in j.screens], ""]
    for flow in j.flows:
        lines += [f"**Flow: {flow.name}** ({flow.persona}, goal: {flow.goal})",
                  *[f"{i}. {st.screen_ref} {names.get(st.screen_ref, '')}: {st.action} → {st.result}"
                    for i, st in enumerate(flow.steps, 1)], ""]
    lines += ["**First-run experience**", _bullets(j.first_run_experience), "", f"**Navigation:** {j.navigation}", "",
              "**UX questions**", _bullets(j.open_ux_questions), ""]
    return lines


def build_report(db: Session, run: WorkflowRun, project: Project, assets: list[ProjectAsset]) -> str:
    out = run.state_snapshot["outputs"]
    idea, market, strategy = (IdeaAnalysisOutput.model_validate(out["idea_analyst"]),
                              MarketResearchOutput.model_validate(out["market_researcher"]),
                              ProductStrategyOutput.model_validate(out["product_strategist"]))
    who = provenance.for_workflow(db, run.id)
    by = lambda key: provenance.label(who.get(key))  # noqa: E731
    lines = [f"# Idea analysis — {project.name}", ""]
    if any(i["simulated"] for i in who.values()):
        lines += ["> **Simulated analysis.** The agents' answers were generated by the simulator; no language model "
                  "was called and no market search was performed.", ""]
    lines += [f"**Recommendation: {strategy.recommendation.upper()}** — {strategy.recommendation_rationale}", "",
              f"**Originality: {market.originality}** — {market.originality_rationale}", ""]
    if run.state_snapshot.get("answers"):
        lines += ["## Your answers used in this analysis", *[f"- **{a['question']}** {a['answer']}"
                                                             for a in run.state_snapshot["answers"]], ""]
    if run.state_snapshot.get("feedback"):
        lines += ["## Owner feedback addressed", run.state_snapshot["feedback"], ""]
    if run.state_snapshot.get("reused"):
        lines += ["## Reused from the previous run", _bullets(f"{key} (run {rid[:8]})" for key, rid in run.state_snapshot["reused"].items()), ""]
    lines += ["## The idea", by("idea_analyst"), "", idea.summary, "", f"**Problem:** {idea.problem_statement}", "",
              f"**Value proposition:** {idea.value_proposition}", "", "**Target segments**", _bullets(idea.target_segments), "",
              f"**Brief clarity: {idea.clarity_score}/5**", _bullets(idea.clarity_gaps), "",
              "| Assumption | Risk | How to validate |", "|---|---|---|",
              *[f"| {a.assumption} | {a.risk} | {a.how_to_validate} |" for a in idea.assumptions], "",
              "**Risks**", _bullets(f"{r.risk} ({r.likelihood}) → {r.mitigation}" for r in idea.risks), "",
              "## Similar ideas", by("market_researcher"), ""]
    if market.similar_ideas:
        lines += ["| Name | Kind | Similar | Different | Lessons |", "|---|---|---|---|---|"]
        lines += [f"| {s.name}{f' ({s.url})' if s.url else ''} | {s.kind.replace('_', ' ')} | {'; '.join(s.similarities)} | "
                  f"{'; '.join(s.differences)} | {'; '.join(s.lessons)} |" for s in market.similar_ideas]
    else:
        lines.append("_No similar ideas found._")
    lines += ["", "**Your benchmark links**", _bullets(f"{b.url}: {b.takeaway}" for b in market.benchmark_reviews), "",
              "**Market gaps**", _bullets(market.market_gaps), "", "**Differentiators**", _bullets(market.differentiators), "",
              "## Product direction", by("product_strategist"), "", f"**Vision:** {strategy.vision}", "",
              "**Personas**", _bullets(f"{p.name}: {', '.join(p.needs)}" for p in strategy.personas), "",
              "**MVP in scope**", _bullets(strategy.mvp_in_scope), "", "**Out of scope**", _bullets(strategy.mvp_out_of_scope), "",
              "**Proposed first requirements** (created when you approve)", "| Title | Priority | Why |", "|---|---|---|",
              *[f"| {f.title} | {f.priority} | {f.rationale} |" for f in strategy.initial_features], "",
              "**Success metrics**", _bullets(strategy.success_metrics), "", "**Next steps**", _bullets(strategy.next_steps), "",
              "## Questions for you", _bullets(q.question + (f" ({' / '.join(q.suggested_answers)})" if q.suggested_answers else "")
                                               for q in idea.questions), ""]
    if out.get("experience_designer"):
        lines += journey_markdown(JourneyOutput.model_validate(out["experience_designer"]), by("experience_designer"))
    if strategy.technology:
        from app.services.stacks import catalog
        known = catalog().get(strategy.technology.preset or "")
        label = known["label"] if known else strategy.technology.description
        lines += ["## Suggested technology (you confirm it after approving)", f"**{label}** — {strategy.technology.reason}"
                  + ("" if known else " _(its environment is built on demand when you confirm it)_"), ""]
    if strategy.refined_brief:
        rb = strategy.refined_brief
        lines += ["## Proposed brief (applied when you approve)", f"**Idea:** {rb.description}", "",
                  f"**Problem:** {rb.problem}", "", f"**Target users:** {rb.target_users}", "", "**Goals**",
                  _bullets(rb.goals), "", f"**Constraints:** {rb.constraints}", "", "**Success metrics**",
                  _bullets(rb.success_metrics), "", f"**Notes:** {rb.notes}", ""]
    if assets:
        lines += ["## Images considered", _bullets(f"{a.filename}: {a.caption}" for a in assets), ""]
    return "\n".join(lines)
