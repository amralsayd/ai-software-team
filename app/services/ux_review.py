"""UX across the development cycle (phase 3).

1. Review of built screens: the UX Reviewer gets the story's UX specification, its UX criteria, the changed UI files,
   an automated accessibility and spec check, and screenshots when the Docker sandbox has a browser image.
2. A change to an analysed requirement: what it touches (its stories and their UX specs, stories in other
   requirements linked by relations or shared concepts, the tasks to revisit), then a UX re-analysis of the affected
   stories by the UX Designer, approved by a person (UX_UPDATE) before the specs change.
"""
import base64
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.agents.runner import AgentFailed, run_agent
from app.agents.schemas import StoryUxSpec
from app.agents.specs import AgentSpec
from app.db.session import SessionLocal
from app.execution import policy, repo as repos
from app.i18n import language_line
from app.llm.catalog import ModelSelection
from app.models.backlog import (AcceptanceCriterion, Concept, Feature, RequirementChange, Task, TaskExecution,
                                TraceLink, UserStory, UxSpec)
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import knowledge
from app.services.audit import record_audit
from app.ux import checker, screenshots

UI_FILES = (".html", ".htm", ".css", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ux")


def spec_dict(spec: UxSpec | None) -> dict | None:
    if spec is None:
        return None
    return {"user_flow": spec.user_flow, "screens": spec.screens, "states": spec.states, "accessibility": spec.accessibility,
            "microcopy": spec.microcopy, "usability_risks": spec.usability_risks}


# --- 1. review of built screens --------------------------------------------------------------------

def prepare(db: Session, task: Task, change: TaskExecution, ws: repos.TaskWorkspace, review_id: uuid.UUID):
    """Context, images and evidence for the UX Reviewer."""
    project = db.get(Project, task.project_id)
    story = task.story
    ux = db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))
    spec = spec_dict(ux)
    criteria = db.scalars(select(AcceptanceCriterion).where(AcceptanceCriterion.story_id == story.id,
                                                            AcceptanceCriterion.kind == "ux")).all()
    ui_files = [p for p in change.changed_files if p.lower().endswith(UI_FILES) and not p.startswith(("tests/", "qa/"))]
    contents = {}
    for path in ui_files:
        try:
            contents[path] = ws.read_file(path, 200_000)
        except (policy.PolicyError, OSError):
            continue
    report = checker.check_files(contents, spec, project.language)
    shots = screenshots.take(ws, report["checked"], review_id)
    images = []
    for shot in shots["taken"][:4]:
        data = (screenshots.storage_dir(review_id) / shot["name"]).read_bytes()
        images.append({"media_type": "image/png", "data": base64.b64encode(data).decode()})
    notice = (" This UX specification is being revised after a requirement change; review against it and note the risk."
              if ux and ux.status == "needs_review" else "")
    context = ("# Review focus: ux\n\n"
               + f"# UX specification of story {story.key}{notice}\n```json\n"
               + json.dumps(spec or {}, ensure_ascii=False, separators=(",", ":")) + "\n```\n\n"
               + "# UX acceptance criteria\n" + ("\n".join(f"- {c.text}" for c in criteria) or "- (none)") + "\n\n"
               + "# Automated accessibility and spec check\n```json\n" + json.dumps(report, ensure_ascii=False) + "\n```\n\n"
               + "# Screenshots\n" + (f"{len(images)} attached: " + ", ".join(f"{s['page']} ({s['viewport']})"
                                                                               for s in shots["taken"][:4])
                                      if images else (shots["note"] or "None")) + "\n")
    evidence = {"report": report, "screenshots": shots["taken"], "screenshot_note": shots["note"], "ui_files": ui_files}
    return context, images, evidence


# --- 2. requirement changes and their UX impact --------------------------------------------------------

def _requirement_stories(db: Session, requirement: Requirement) -> list[UserStory]:
    return list(db.scalars(select(UserStory).join(Feature, Feature.id == UserStory.feature_id)
                           .where(Feature.requirement_id == requirement.id, Feature.status.in_(("approved", "done")))
                           .order_by(UserStory.key)))


def _story_view(db: Session, story: UserStory, why: str) -> dict:
    ux = db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))
    return {"key": story.key, "title": story.title, "why": why, "ux_status": ux.status if ux else None,
            "requirement": db.get(Requirement, story.feature.requirement_id).key}


def compute_impact(db: Session, requirement: Requirement, new_text: str) -> dict:
    project_id = requirement.project_id
    direct = _requirement_stories(db, requirement)
    direct_ids = {s.id for s in direct}
    # concepts: linked to the requirement already, or mentioned by the new text
    concept_ids = set(db.scalars(select(TraceLink.source_id).where(  # concept -> item "mentions" links
        TraceLink.source_type == "concept", TraceLink.target_type == "requirement", TraceLink.target_id == requirement.id)))
    for concept in db.scalars(select(Concept).where(Concept.project_id == project_id)):
        if knowledge.mention_pattern(concept).search(new_text):
            concept_ids.add(concept.id)
    concepts = {c.id: c.name for c in db.scalars(select(Concept).where(Concept.id.in_(concept_ids)))} if concept_ids else {}
    related: dict[uuid.UUID, str] = {}
    if concept_ids:
        for link in db.scalars(select(TraceLink).where(TraceLink.project_id == project_id, TraceLink.source_type == "concept",
                                                      TraceLink.target_type == "story",
                                                      TraceLink.source_id.in_(concept_ids))):
            if link.target_id not in direct_ids:
                related.setdefault(link.target_id, f"shares the concept “{concepts[link.source_id]}”")
    relations = db.scalars(select(TraceLink).where(TraceLink.project_id == project_id, TraceLink.source_type == "requirement",
                                                   TraceLink.target_type == "requirement",
                                                   or_(TraceLink.source_id == requirement.id,
                                                       TraceLink.target_id == requirement.id))).all()
    for link in relations:
        other = db.get(Requirement, link.target_id if link.source_id == requirement.id else link.source_id)
        for story in _requirement_stories(db, other):
            if story.id not in direct_ids:
                related.setdefault(story.id, f"{other.key} {link.relation.replace('_', ' ')} {requirement.key}")
    related_stories = [db.get(UserStory, sid) for sid in related]
    tasks = []
    for story in [*direct, *related_stories]:
        for task in story.tasks:
            if task.type in ("frontend", "ux") and task.status not in ("cancelled",):
                tasks.append({"key": task.key, "title": task.title, "status": task.status, "story": story.key,
                              "action": ("re-check after the UX update" if task.status in ("backlog", "ready")
                                         else "already built: revisit after the UX update")})
    return {"direct": [_story_view(db, s, "its own story") for s in direct],
            "related": [_story_view(db, s, related[s.id]) for s in related_stories],
            "concepts": sorted(concepts.values()), "tasks": tasks}


def record_change(db: Session, requirement: Requirement, before: dict, actor: str) -> RequirementChange | None:
    """After an edit of an analysed requirement: the impact, and its stories' UX specs marked for review."""
    if requirement.analysis_status != "approved":
        return None
    after = {"title": requirement.title, "description": requirement.description, "priority": requirement.priority}
    if before["title"] == after["title"] and before["description"] == after["description"]:
        return None
    for open_change in db.scalars(select(RequirementChange).where(RequirementChange.requirement_id == requirement.id,
                                                                  RequirementChange.status.in_(("open", "failed")))):
        open_change.status = "dismissed"  # superseded by the newer edit
    for story in _requirement_stories(db, requirement):
        ux = db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))
        if ux:
            ux.status = "needs_review"
    db.flush()
    impact = compute_impact(db, requirement, f"{after['title']} {after['description']}")
    change = RequirementChange(project_id=requirement.project_id, requirement_id=requirement.id, status="open",
                               before=before, after=after, impact=impact, proposal={}, applied={}, created_by=actor)
    db.add(change)
    db.flush()
    record_audit(db, actor=actor, action="requirement.changed", entity_type="requirement", entity_id=requirement.id,
                 project_id=requirement.project_id, before=before, after={**after, "change_id": str(change.id)})
    return change


class UxRevisionOutput(BaseModel):
    changes_summary: str = Field(description="What changed in the UX and why, for the project owner")
    story_specs: list[StoryUxSpec] = Field(description="The full revised spec of every affected story; story_ref is "
                                                       "the story key (S-n)")


UX_REVISER = AgentSpec(key="ux_designer", display_name="UX Designer", output_type=UxRevisionOutput, instructions="""
A requirement that was already analysed has changed. Revise the UX specification of each affected story so it matches
the new requirement: user flow, screens and key elements, states, accessibility (WCAG 2.2 AA), microcopy, UX
acceptance criteria and usability risks. Keep what is still right; change only what the requirement change implies.
Return the full revised spec for every affected story given in the context, with story_ref set to its key.""")


def check_revision(out: UxRevisionOutput, expected: set[str]) -> list[str]:
    got = {s.story_ref for s in out.story_specs}
    problems = [f"Unknown story {ref}" for ref in sorted(got - expected)]
    if expected - got:
        problems.append("Revise every affected story: missing " + ", ".join(sorted(expected - got)))
    for spec in out.story_specs:
        if not spec.ux_acceptance_criteria:
            problems.append(f"{spec.story_ref} needs UX acceptance criteria")
    return problems


def start_reanalysis(db: Session, change: RequirementChange, actor: str, models: ModelSelection | None = None,
                     feedback: str | None = None) -> RequirementChange:
    if change.status not in ("open", "failed", "proposed"):
        raise HTTPException(status_code=409, detail=f"This change is {change.status}")
    if not change.impact.get("direct"):
        raise HTTPException(status_code=409, detail="The requirement has no stories with a UX specification to revise")
    run = WorkflowRun(project_id=change.project_id, workflow_type="ux_revision", status="queued", current_step="ux_designer",
                      state_snapshot={"change_id": str(change.id), "actor": actor, "feedback": feedback,
                                      "models": (models or ModelSelection()).model_dump(mode="json")})
    db.add(run)
    db.flush()
    change.workflow_run_id, change.status, change.error = run.id, "reanalyzing", None
    db.commit()
    _pool.submit(run_reanalysis, change.id)
    return change


def run_reanalysis(change_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        change = db.get(RequirementChange, change_id)
        run = db.get(WorkflowRun, change.workflow_run_id)
        requirement = db.get(Requirement, change.requirement_id)
        project = db.get(Project, change.project_id)
        run.status = "running"
        db.commit()
        stories = [db.scalar(select(UserStory).where(UserStory.project_id == project.id, UserStory.key == s["key"]))
                   for s in change.impact["direct"]]
        current = []
        for story in stories:
            spec = spec_dict(db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))) or {}
            criteria = [c.text for c in db.scalars(select(AcceptanceCriterion).where(
                AcceptanceCriterion.story_id == story.id, AcceptanceCriterion.kind == "ux"))]
            current.append({"story_ref": story.key, "title": story.title,
                            "story": f"As {story.as_a}, I want {story.i_want}, so that {story.so_that}",
                            **spec, "ux_acceptance_criteria": criteria})
        related = "\n".join(f"- {s['key']} {s['title']} ({s['requirement']}): {s['why']}" for s in change.impact["related"])
        feedback = run.state_snapshot.get("feedback")
        context = (language_line(project.language)
                   + f"# Requirement {requirement.key} before the change\n{change.before['title']}\n\n{change.before['description']}\n\n"
                   + f"# Requirement {requirement.key} after the change\n{change.after['title']}\n\n{change.after['description']}\n\n"
                   + "# Current UX specifications\n```json\n" + json.dumps(current, ensure_ascii=False, separators=(",", ":")) + "\n```\n\n"
                   + (f"# Related stories in other requirements (keep consistent)\n{related}\n\n" if related else "")
                   + (f"# Feedback from the project owner\n{feedback}\n" if feedback else ""))
        try:
            models = ModelSelection.model_validate(run.state_snapshot.get("models") or {})
            expected = {s.key for s in stories}
            output, _ = run_agent(db, UX_REVISER, project_id=project.id, workflow_run_id=run.id, user_message=context,
                                  validate=lambda out: check_revision(out, expected), choice=models.choice_for("ux_designer"))
            problems = check_revision(output, expected)
            if problems:
                raise AgentFailed("ux_designer", "; ".join(problems))
            change.proposal = {"summary": output.changes_summary, "current": current,
                               "story_specs": [s.model_dump() for s in output.story_specs]}
            change.status, run.status, run.current_step = "proposed", "awaiting_approval", "approval"
            db.add(Approval(project_id=project.id, workflow_run_id=run.id, approval_type="UX_UPDATE", status="pending",
                            requested_by="ux_designer", requested_data={"change_id": str(change.id),
                                                                        "stories": sorted(expected)}))
            db.commit()
        except AgentFailed as exc:
            db.rollback()
            change = db.get(RequirementChange, change_id)
            change.status, change.error = "failed", str(exc)
            db.get(WorkflowRun, change.workflow_run_id).status = "failed"
            db.commit()


def decide(db: Session, approval: Approval, decision: str, comment: str | None, actor: str) -> RequirementChange:
    change = db.get(RequirementChange, uuid.UUID(approval.requested_data["change_id"]))
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This approval was already decided")
    approval.status = {"approve": "approved", "reject": "rejected", "request_changes": "changes_requested"}[decision]
    approval.decision, approval.decided_by, approval.decided_at = comment, actor, datetime.now(timezone.utc)
    run = db.get(WorkflowRun, change.workflow_run_id)
    if decision == "request_changes":
        if not (comment or "").strip():
            raise HTTPException(status_code=422, detail="Say what to change")
        db.commit()
        return start_reanalysis(db, change, actor, ModelSelection.model_validate(run.state_snapshot.get("models") or {}),
                                feedback=comment)
    stories = {s["key"]: db.scalar(select(UserStory).where(UserStory.project_id == change.project_id,
                                                          UserStory.key == s["key"])) for s in change.impact["direct"]}
    if decision == "reject":
        change.status = "dismissed"
        for story in stories.values():
            ux = db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))
            if ux:
                ux.status = "current"
    else:
        from app.models.agent import AgentRun
        agent_run = db.scalar(select(AgentRun.id).where(AgentRun.workflow_run_id == run.id).order_by(AgentRun.created_at.desc()))
        for revised in change.proposal["story_specs"]:
            story = stories[revised["story_ref"]]
            ux = db.scalar(select(UxSpec).where(UxSpec.story_id == story.id))
            if ux is None:
                ux = UxSpec(project_id=story.project_id, story_id=story.id, history=[])
                db.add(ux)
            else:
                ux.history = [*ux.history, {**spec_dict(ux), "replaced_at": datetime.now(timezone.utc).isoformat(),
                                            "change_id": str(change.id)}]
            ux.user_flow, ux.screens, ux.states = revised["user_flow"], revised["screens"], revised["states"]
            ux.accessibility, ux.microcopy, ux.usability_risks = (revised["accessibility"], revised["microcopy"],
                                                                  revised["usability_risks"])
            ux.status, ux.source_agent_run_id = "current", agent_run
            for old in db.scalars(select(AcceptanceCriterion).where(AcceptanceCriterion.story_id == story.id,
                                                                    AcceptanceCriterion.kind == "ux")):
                db.delete(old)
            start = (max((c.position for c in story.criteria), default=0) or 0) + 1
            for i, text in enumerate(revised["ux_acceptance_criteria"]):
                db.add(AcceptanceCriterion(project_id=story.project_id, story_id=story.id, kind="ux", text=text,
                                           source_agent="ux_designer", position=start + i, source_agent_run_id=agent_run))
        change.status = "applied"
        change.applied = {"stories": sorted(stories), "tasks_to_revisit": [t for t in change.impact["tasks"]
                                                                          if t["action"].startswith("already built")]}
        run.status = "succeeded"
    record_audit(db, actor=actor, action=f"requirement_change.{change.status}", entity_type="requirement",
                 entity_id=change.requirement_id, project_id=change.project_id, after={"comment": comment})
    db.commit()
    return change


def change_view(db: Session, change: RequirementChange) -> dict:
    from app.models.agent import AgentRun
    from app.services import provenance
    approval = db.scalar(select(Approval).where(Approval.workflow_run_id == change.workflow_run_id,
                                                Approval.status == "pending")) if change.workflow_run_id else None
    agent_run = db.scalar(select(AgentRun.id).where(AgentRun.workflow_run_id == change.workflow_run_id)
                          .order_by(AgentRun.created_at.desc())) if change.workflow_run_id else None
    return {"id": change.id, "requirement": db.get(Requirement, change.requirement_id).key, "status": change.status,
            "before": change.before, "after": change.after, "impact": change.impact, "proposal": change.proposal,
            "applied": change.applied, "error": change.error, "created_by": change.created_by,
            "created_at": change.created_at, "approval_id": approval.id if approval else None,
            "produced_by": provenance.lookup(db, [agent_run]).get(agent_run) if agent_run else None}


def recover_interrupted() -> int:
    with SessionLocal() as db:
        items = db.scalars(select(RequirementChange).where(RequirementChange.status == "reanalyzing")).all()
        for change in items:
            change.status, change.error = "failed", "Interrupted by a server restart; re-analyse again"
        db.commit()
        return len(items)
