"""Everything about one backlog item (an epic F-n, a story S-n or a task T-n), for its details dialog:

    details       the full description (and criteria, UX spec, test scenarios, estimate, dependencies, ...)
    requirement   the requirement it comes from; parent and children in the backlog
    attachments   chosen designs (and variants waiting), the requirement's deliverables
    history       status changes, decisions, revisions, requirement changes, reviews, tests and bugs, in time order
    agent_outputs the part of each agent's output that produced the item (by the agent, model and run)
    runs          the runs that worked on it (analysis, development, review, tests, design) with their agents; the UI
                  shows each run's console
"""
import uuid

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.agent import AgentRun
from app.models.audit import AuditLog
from app.models.backlog import (Bug, Feature, RequirementChange, Sprint, Task, TaskDependency, TaskEvent, TaskExecution,
                                TaskReview, TestRun, UserStory)
from app.models.deliverable import Deliverable
from app.models.design import DesignAsset
from app.models.project import Project, Requirement
from app.models.workflow import Approval, WorkflowRun
from app.services import provenance

RUN_LABELS = {"requirement_analysis": "Requirement analysis", "task_execution": "Development", "task_review": "Review",
              "task_testing": "Testing", "graphic_design": "Design"}


def _find(db: Session, project: Project, key: str):
    key = key.upper()
    model = {"F": Feature, "S": UserStory, "T": Task}.get(key.split("-")[0])
    item = db.scalar(select(model).where(model.project_id == project.id, model.key == key)) if model else None
    if item is None:
        raise HTTPException(status_code=404, detail=f"{key} is not in this project's backlog")
    return item


def _by_title(items: list, title: str) -> dict | None:
    title = (title or "").strip().lower()
    return next((i for i in items if (i.get("title") or "").strip().lower() == title), None)


def _agent_parts(db: Session, feature: Feature, story: UserStory | None, task: Task | None) -> list[dict]:
    """The pieces of the analysis agents' outputs that produced this item (matched by title, then by story ref)."""
    run = db.get(WorkflowRun, feature.workflow_run_id) if feature.workflow_run_id else None
    if run is None:
        return []
    outputs = run.state_snapshot.get("outputs") or {}
    po = outputs.get("product_owner") or {}
    f_out = _by_title(po.get("features", []), feature.title) or {}
    s_out = _by_title(f_out.get("stories", []) or [s for f in po.get("features", []) for s in f.get("stories", [])],
                      story.title) if story is not None else None
    ref = (s_out or {}).get("ref")
    t_out = _by_title((outputs.get("scrum_master") or {}).get("tasks", []), task.title) if task is not None else None
    if t_out and not ref:
        ref = t_out.get("story_ref")
    parts: dict[str, object] = {}
    if task is not None:
        parts["scrum_master"] = t_out
        ux = (outputs.get("ux_designer") or {}).get("story_specs", [])
        parts["ux_designer"] = next((s for s in ux if s.get("story_ref") == ref), None) if task.type in ("frontend", "ux") else None
    elif story is not None:
        parts["product_owner"] = s_out
        ba = outputs.get("business_analyst") or {}
        parts["business_analyst"] = {"business_rules": [r for r in ba.get("business_rules", []) if ref in (r.get("story_refs") or [])],
                                     "edge_cases": [e for e in ba.get("edge_cases", []) if e.get("story_ref") == ref],
                                     "additional_acceptance_criteria": [c for c in ba.get("additional_acceptance_criteria", [])
                                                                        if c.get("story_ref") == ref]} if ref else None
        parts["ux_designer"] = next((s for s in (outputs.get("ux_designer") or {}).get("story_specs", [])
                                     if s.get("story_ref") == ref), None)
        parts["solution_architect"] = {"api_endpoints": [e for e in (outputs.get("solution_architect") or {}).get("api_endpoints", [])
                                                         if ref in (e.get("story_refs") or [])]} if ref else None
        parts["qa_tester"] = [t for t in (outputs.get("qa_tester") or {}).get("test_scenarios", []) if t.get("story_ref") == ref] or None
        parts["scrum_master"] = [t for t in (outputs.get("scrum_master") or {}).get("tasks", []) if t.get("story_ref") == ref] or None
    else:
        parts["product_owner"] = {k: v for k, v in f_out.items() if k != "stories"} or None
        parts["product_owner_stories"] = [{"ref": s.get("ref"), "title": s.get("title")} for s in f_out.get("stories", [])] or None
    agent_runs = {r.agent_key: r for r in db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id)
                                                    .order_by(AgentRun.created_at)).all()}
    reused = run.state_snapshot.get("reused") or {}
    result = []
    for agent, part in parts.items():
        if not part:
            continue
        key = agent.removesuffix("_stories")
        ar = agent_runs.get(key)
        if ar is None and key in reused:
            ar = db.scalar(select(AgentRun).where(AgentRun.workflow_run_id == uuid.UUID(reused[key]), AgentRun.agent_key == key)
                           .order_by(AgentRun.created_at.desc()))
        result.append({"agent_key": key, "agent": provenance.AGENT_NAMES.get(key, key),
                       "part": "stories" if agent.endswith("_stories") else "item", "output": part,
                       "agent_run_id": ar.id if ar else None, "model": ar.model_name if ar else None,
                       "provider": ar.model_provider if ar else None, "workflow_run_id": run.id,
                       "at": ar.finished_at if ar else run.created_at})
    return result


def _run(db: Session, run: WorkflowRun, label: str | None = None) -> dict:
    agents = db.scalars(select(AgentRun).where(AgentRun.workflow_run_id == run.id).order_by(AgentRun.created_at)).all()
    return {"workflow_run_id": run.id, "type": run.workflow_type, "label": label or RUN_LABELS.get(run.workflow_type, run.workflow_type),
            "status": run.status, "created_at": run.created_at,
            "agents": [{"agent_key": a.agent_key, "agent": provenance.AGENT_NAMES.get(a.agent_key, a.agent_key),
                        "agent_run_id": a.id, "model": a.model_name, "status": a.status, "input_tokens": a.input_tokens,
                        "output_tokens": a.output_tokens,
                        "seconds": round((a.finished_at - a.started_at).total_seconds(), 1) if a.finished_at and a.started_at else None}
                       for a in agents]}


def _design(asset: DesignAsset) -> dict:
    return {"kind": "design", "id": asset.id, "role": asset.role, "name": asset.name, "status": asset.status,
            "formats": sorted(asset.files), "design_kind": asset.kind}


def _dependency_inputs(db: Session, task: Task) -> list[dict]:
    from app.services import task_outputs
    return task_outputs.for_dependents(db, task)


def details(db: Session, project: Project, key: str) -> dict:
    item = _find(db, project, key)
    task = item if isinstance(item, Task) else None
    story = task.story if task else item if isinstance(item, UserStory) else None
    feature = story.feature if story else item
    requirement = db.get(Requirement, feature.requirement_id)
    prov = provenance.lookup(db, [item.source_agent_run_id])
    sprints = dict(db.execute(select(Sprint.id, Sprint.key).where(Sprint.project_id == project.id)).all())
    keys = dict(db.execute(select(Task.id, Task.key).where(Task.project_id == project.id)).all())

    def task_line(t: Task) -> dict:
        return {"key": t.key, "title": t.title, "type": t.type, "status": t.status, "points": t.estimate_points,
                "sprint": sprints.get(t.sprint_id)}

    if task is not None:
        deps = db.scalars(select(TaskDependency).where(or_(TaskDependency.task_id == task.id,
                                                           TaskDependency.depends_on_id == task.id))).all()
        body = {"description": task.description, "type": task.type, "status": task.status, "points": task.estimate_points,
                "acceptance_criteria": task.acceptance_criteria, "sprint": sprints.get(task.sprint_id),
                "assignee": task.assignee, "status_reason": task.status_reason, "needs_graphics": task.needs_graphics,
                "depends_on": [keys[d.depends_on_id] for d in deps if d.task_id == task.id],
                "blocks": [keys[d.task_id] for d in deps if d.depends_on_id == task.id]}
        children, parent = [], {"story": {"key": story.key, "title": story.title}, "epic": {"key": feature.key, "title": feature.title}}
        tasks = [task]
    elif story is not None:
        ux = story.ux_spec
        body = {"as_a": story.as_a, "i_want": story.i_want, "so_that": story.so_that, "priority": story.priority,
                "status": story.status,
                "acceptance_criteria": [{"kind": c.kind, "text": c.text, "by": c.source_agent} for c in story.criteria],
                "ux_spec": None if ux is None else {"user_flow": ux.user_flow, "screens": ux.screens, "states": ux.states,
                                                    "accessibility": ux.accessibility, "microcopy": ux.microcopy,
                                                    "usability_risks": ux.usability_risks, "status": ux.status},
                "test_scenarios": [{"title": t.title, "type": t.type, "steps": t.steps, "expected": t.expected_result}
                                   for t in story.test_scenarios]}
        children = [task_line(t) for t in story.tasks]
        parent = {"epic": {"key": feature.key, "title": feature.title}}
        tasks = list(story.tasks)
    else:
        body = {"description": feature.description, "business_value": feature.business_value, "priority": feature.priority,
                "status": feature.status}
        children = [{"key": s.key, "title": s.title, "priority": s.priority, "status": s.status,
                     "tasks": [task_line(t) for t in s.tasks]} for s in feature.stories]
        parent = {}
        tasks = [t for s in feature.stories for t in s.tasks]
    task_ids = [t.id for t in tasks]

    # attachments
    designs = db.scalars(select(DesignAsset).where(DesignAsset.task_id.in_(task_ids)).order_by(DesignAsset.created_at)).all() if task_ids else []
    attachments = [{**_design(a), "task": keys.get(a.task_id)} for a in designs
                   if a.status == "selected" or (task is not None and a.status == "proposed")]
    attachments += [{"kind": "deliverable", "id": d.id, "type": d.type, "title": d.title, "status": d.status,
                     "files": [f.get("name") if isinstance(f, dict) else f for f in (d.files or [])]}
                    for d in db.scalars(select(Deliverable).where(Deliverable.requirement_id == requirement.id)
                                        .order_by(Deliverable.created_at)).all()]

    # history, in time order
    history: list[dict] = []
    analysis = db.get(WorkflowRun, feature.workflow_run_id) if feature.workflow_run_id else None
    if analysis is not None:
        history.append({"at": analysis.created_at, "kind": "analysis", "text": f"Produced by the analysis of {requirement.key}",
                        "by": analysis.state_snapshot.get("actor")})
        approval = db.scalar(select(Approval).where(Approval.workflow_run_id == analysis.id))
        if approval is not None and approval.decided_at:
            history.append({"at": approval.decided_at, "kind": "decision", "text": f"Analysis {approval.status.replace('_', ' ')}",
                            "by": approval.decided_by, "note": approval.decision})
        if analysis.state_snapshot.get("replaced"):
            history.append({"at": approval.decided_at if approval else analysis.created_at, "kind": "revision",
                            "text": "This analysis replaced an earlier one", "note": analysis.state_snapshot["replaced"]})
    if feature.status == "superseded":
        history.append({"at": None, "kind": "revision", "text": "Superseded by a revised analysis"})
    entity_ids = [str(item.id)] + [str(t) for t in task_ids]
    for log in db.scalars(select(AuditLog).where(AuditLog.project_id == project.id, AuditLog.entity_id.in_(entity_ids))
                          .order_by(AuditLog.created_at)).all():
        history.append({"at": log.created_at, "kind": "audit", "text": log.action.replace(".", " ").replace("_", " "),
                        "by": log.actor, "note": log.after})
    for change in db.scalars(select(RequirementChange).where(RequirementChange.requirement_id == requirement.id)
                             .order_by(RequirementChange.created_at)).all():
        history.append({"at": change.created_at, "kind": "requirement_change", "by": change.created_by,
                        "text": f"Requirement change {change.status.replace('_', ' ')}", "note": change.after})
    if story is not None and story.ux_spec is not None:
        for n, version in enumerate(story.ux_spec.history or [], 1):
            history.append({"at": version.get("replaced_at") if isinstance(version, dict) else None, "kind": "revision",
                            "text": f"UX spec version {n} replaced", "note": version})
    if task_ids:
        for ev in db.scalars(select(TaskEvent).where(TaskEvent.task_id.in_(task_ids)).order_by(TaskEvent.created_at)).all():
            history.append({"at": ev.created_at, "kind": "status", "by": ev.actor, "note": ev.note,
                            "text": f"{keys.get(ev.task_id)}: {ev.from_status.replace('_', ' ')} → {ev.to_status.replace('_', ' ')}"})
        for review in db.scalars(select(TaskReview).where(TaskReview.task_id.in_(task_ids)).order_by(TaskReview.created_at)).all():
            history.append({"at": review.created_at, "kind": "review", "by": review.agent_key,
                            "text": f"{keys.get(review.task_id)}: review {review.status.replace('_', ' ')}", "note": review.summary})
        for test in db.scalars(select(TestRun).where(TestRun.task_id.in_(task_ids)).order_by(TestRun.created_at)).all():
            history.append({"at": test.created_at, "kind": "test", "text": f"{keys.get(test.task_id)}: tests {test.status}"
                            + (" (retest)" if test.retest else "")})
        for bug in db.scalars(select(Bug).where(Bug.task_id.in_(task_ids)).order_by(Bug.created_at)).all():
            history.append({"at": bug.created_at, "kind": "bug", "text": f"{bug.key} ({bug.severity}): {bug.title}",
                            "note": f"{bug.status}; expected {bug.expected}; actual {bug.actual}"})
    history.sort(key=lambda h: (h["at"] is None, str(h["at"] or "")))

    # runs that worked on it
    runs = [_run(db, analysis, f"Analysis of {requirement.key}")] if analysis is not None else []
    if task_ids:
        run_ids: list[tuple[uuid.UUID, str]] = []
        for ex in db.scalars(select(TaskExecution).where(TaskExecution.task_id.in_(task_ids)).order_by(TaskExecution.created_at)):
            if ex.workflow_run_id:
                run_ids.append((ex.workflow_run_id, f"Development of {keys.get(ex.task_id)}"))
        for model, label in ((TaskReview, "Review"), (TestRun, "Testing")):
            for row in db.scalars(select(model).where(model.task_id.in_(task_ids)).order_by(model.created_at)):
                if row.workflow_run_id:
                    run_ids.append((row.workflow_run_id, f"{label} of {keys.get(row.task_id)}"))
        for wr in db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == "graphic_design",
                                                       WorkflowRun.state_snapshot["task_id"].as_string().in_([str(t) for t in task_ids]))
                             .order_by(WorkflowRun.created_at)):
            role = (wr.state_snapshot.get("role") or "graphic_designer").replace("_", " ")
            run_ids.append((wr.id, f"Design ({role}) for {wr.state_snapshot.get('task_key')}"))
        seen = set()
        for run_id, label in run_ids:
            if run_id in seen:
                continue
            seen.add(run_id)
            wr = db.get(WorkflowRun, run_id)
            if wr is not None:
                runs.append(_run(db, wr, label))

    from app.services import task_inputs
    return {"type": {"F": "epic", "S": "story", "T": "task"}[item.key[0]], "key": item.key, "title": item.title,
            "produced_by": prov.get(item.source_agent_run_id), "details": body, "parent": parent, "children": children,
            "requirement": {"key": requirement.key, "title": requirement.title, "description": requirement.description,
                            "priority": requirement.priority, "analysis_status": requirement.analysis_status},
            "attachments": attachments, "history": history,
            "outputs": task.outputs if task is not None else None,
            "inputs_from_dependencies": _dependency_inputs(db, task) if task is not None else [],
            "linked_inputs": task_inputs.linked(db, task) if task is not None else [],
            "agent_outputs": _agent_parts(db, feature, story, task), "runs": runs}
