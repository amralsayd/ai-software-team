"""Who may do what: one table for every API route, enforced by one dependency.

Rules:
    a permission key  the user needs it on the route's project (found from the path: project, sprint, approval...)
    "any"             any signed-in user
    "list"            any signed-in user; the endpoint shows only the projects the user can see. A project_id
                      query parameter is checked for project.view
    "creator"         an admin, or a member allowed to create projects
    "admin"           admins only
    "approval"        approvals.decide, or releases.approve for RELEASE and MERGE approvals
    "skill_version"   skills.manage on the version's project, or admin for the shared catalogue

A route missing from the table is refused for everyone but admins, and a test checks that every route is listed.
Without project.view on a project the answer is 404, so other projects' existence is not revealed.
"""
import re
import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import ALL
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.user import ProjectMember, Role

V, PE, MM, RE, AR, AD, SM, TM, RM, RA, SK = ("project.view", "project.edit", "members.manage", "requirements.edit",
                                             "agents.run", "approvals.decide", "sprints.manage", "tasks.move",
                                             "releases.manage", "releases.approve", "skills.manage")
POLICY: dict[tuple[str, str], str] = {
    # signing in, the platform
    ("GET", "/auth/me"): "any", ("POST", "/auth/password"): "any", ("GET", "/agents"): "any",
    ("GET", "/llm/models"): "any", ("GET", "/guide"): "any", ("GET", "/execution/settings"): "any",
    ("GET", "/permissions"): "any", ("GET", "/roles"): "any", ("GET", "/users/directory"): "any",
    ("POST", "/roles"): "admin", ("PATCH", "/roles/{role_key}"): "admin", ("DELETE", "/roles/{role_key}"): "admin",
    ("GET", "/users"): "admin", ("POST", "/users"): "admin", ("GET", "/users/{user_id}"): "admin",
    ("PATCH", "/users/{user_id}"): "admin", ("POST", "/users/{user_id}/password"): "admin",
    ("GET", "/settings/effective"): "admin", ("GET", "/models/status"): "admin",
    ("GET", "/simulation/scenarios"): "admin", ("PUT", "/simulation/scenarios"): "admin",
    ("GET", "/credentials"): "any", ("POST", "/credentials"): "admin", ("DELETE", "/credentials/{credential_id}"): "admin",
    # dashboard
    ("GET", "/dashboard"): "list", ("GET", "/approvals"): "list", ("GET", "/activity"): "list",
    ("GET", "/events/stream"): "list", ("GET", "/usage"): "list",
    # projects
    ("GET", "/projects"): "list", ("POST", "/projects"): "creator", ("POST", "/projects/examples/{example}"): "creator",
    ("POST", "/projects/import/archive"): "creator", ("POST", "/projects/import/export-archive"): "creator",
    ("GET", "/projects/{project_id}/export"): PE,
    ("GET", "/backups"): "admin", ("POST", "/backups"): "admin", ("GET", "/backups/{name}"): "admin",
    ("DELETE", "/backups/{name}"): "admin", ("POST", "/backups/{name}/restore"): "admin",
    ("POST", "/backups/restore-upload"): "admin", ("POST", "/projects/import/repository"): "creator",
    ("GET", "/projects/{project_id}"): V, ("PATCH", "/projects/{project_id}"): PE,
    ("POST", "/projects/{project_id}/archive"): PE, ("POST", "/projects/{project_id}/restore"): PE,
    ("GET", "/projects/{project_id}/summary"): V, ("GET", "/projects/{project_id}/context"): V,
    ("GET", "/projects/{project_id}/import-status"): V, ("POST", "/projects/{project_id}/import/retry"): PE,
    ("POST", "/projects/{project_id}/refresh"): PE, ("GET", "/projects/{project_id}/audit-logs"): V,
    ("GET", "/projects/{project_id}/access"): V,
    ("GET", "/projects/{project_id}/members"): V, ("POST", "/projects/{project_id}/members"): MM,
    ("PATCH", "/projects/{project_id}/members/{user_id}"): MM, ("DELETE", "/projects/{project_id}/members/{user_id}"): MM,
    # idea
    ("GET", "/projects/{project_id}/inception"): V, ("POST", "/projects/{project_id}/inception/analyze"): AR,
    ("POST", "/projects/{project_id}/inception/skip"): AD, ("POST", "/inception-runs/{run_id}/resume"): AR,
    ("GET", "/projects/{project_id}/assets"): V, ("POST", "/projects/{project_id}/assets"): PE,
    ("GET", "/project-assets/{asset_id}/file"): V, ("DELETE", "/project-assets/{asset_id}"): PE,
    # requirements and analysis
    ("GET", "/projects/{project_id}/requirements"): V, ("POST", "/projects/{project_id}/requirements"): RE,
    ("PATCH", "/projects/{project_id}/requirements/{requirement_ref}"): RE,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/analysis"): V,
    ("POST", "/projects/{project_id}/requirements/{requirement_ref}/analyze"): AR,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/history"): V,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/impact"): V,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/changes"): V,
    ("GET", "/requirement-changes/{change_id}"): V, ("POST", "/requirement-changes/{change_id}/reanalyze-ux"): AR,
    ("POST", "/requirement-changes/{change_id}/dismiss"): AD,
    ("GET", "/workflow-runs/{run_id}"): V, ("POST", "/workflow-runs/{run_id}/resume"): AR,
    ("GET", "/agent-runs/{agent_run_id}"): V, ("GET", "/projects/{project_id}/agent-runs"): V,
    ("GET", "/projects/{project_id}/approvals"): V, ("POST", "/approvals/{approval_id}/decision"): "approval",
    ("POST", "/approvals/{approval_id}/answers"): "approval",
    ("GET", "/projects/{project_id}/delivery-plan"): V, ("POST", "/projects/{project_id}/delivery-plan/generate"): AR,
    ("POST", "/delivery-runs/{run_id}/resume"): AR, ("POST", "/projects/{project_id}/delivery-phases/{phase_key}/complete"): SM,
    ("POST", "/projects/{project_id}/delivery-phases/{phase_key}/suggestions/{index}/sprint"): SM,
    ("GET", "/workflow-runs/{run_id}/console"): V,
    ("POST", "/projects/{project_id}/requirements/analyze"): AR, ("POST", "/projects/{project_id}/requirements/bulk"): RE, ("POST", "/workflow-runs/{run_id}/stop"): AR,
    ("POST", "/projects/{project_id}/requirements/analysis/stop"): AR,
    ("GET", "/projects/{project_id}/backlog-items/{item_key}"): V,
    ("GET", "/projects/{project_id}/tasks/{task_key}/graphics"): V, ("POST", "/projects/{project_id}/tasks/{task_key}/graphics"): AR,
    ("GET", "/design-assets/{design_asset_id}/file"): V, ("POST", "/design-assets/{design_asset_id}/select"): AD,
    ("POST", "/design-assets/{design_asset_id}/unselect"): AD, ("POST", "/design-assets/{design_asset_id}/improve"): AR,
    ("POST", "/projects/{project_id}/tasks/{task_key}/design/suggested"): AR,
    ("POST", "/projects/{project_id}/tasks/{task_key}/graphics/preview"): AR,
    ("POST", "/design-assets/{design_asset_id}/improve/preview"): AR,
    ("GET", "/projects/{project_id}/tasks/{task_key}/inputs"): V,
    ("POST", "/projects/{project_id}/tasks/{task_key}/inputs"): AR,
    ("DELETE", "/projects/{project_id}/tasks/{task_key}/inputs/{design_asset_id}"): AR,
    ("DELETE", "/design-runs/{run_id}"): AR, ("POST", "/design-runs/{run_id}/retry"): AR, ("DELETE", "/design-assets/{design_asset_id}"): AR, ("POST", "/workflow-runs/{run_id}/rerun-agent"): AR,
    ("GET", "/workflow-runs/{run_id}/override-plan"): V,
    ("POST", "/projects/{project_id}/features"): RE, ("DELETE", "/projects/{project_id}/features/{addition_id}"): RE,
    ("GET", "/projects/{project_id}/storage"): V, ("POST", "/projects/{project_id}/storage/sync"): PE,
    ("GET", "/projects/{project_id}/storage/file"): V,
    ("GET", "/projects/{project_id}/backlog"): V, ("GET", "/projects/{project_id}/concepts"): V,
    ("GET", "/projects/{project_id}/concepts/{concept_id}"): V, ("GET", "/projects/{project_id}/knowledge-graph"): V,
    ("GET", "/projects/{project_id}/traceability"): V, ("GET", "/projects/{project_id}/reports"): V,
    ("GET", "/reports/{report_id}"): V, ("GET", "/projects/{project_id}/tasks/{task_key}/brief"): V,
    # deliverables
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/deliverables/options"): V,
    ("POST", "/projects/{project_id}/requirements/{requirement_ref}/deliverables"): AR,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/deliverables"): V,
    ("GET", "/projects/{project_id}/requirements/{requirement_ref}/deliverables/bundle"): V,
    ("GET", "/deliverable-jobs/{job_id}"): V, ("GET", "/deliverables/{deliverable_id}"): V,
    ("GET", "/deliverables/{deliverable_id}/download"): V, ("GET", "/deliverables/{deliverable_id}/files/{name}"): V,
    # sprints, board, development, quality
    ("GET", "/projects/{project_id}/sprints"): V, ("POST", "/projects/{project_id}/sprints/plan"): SM,
    ("GET", "/sprints/{sprint_id}/run"): V, ("POST", "/sprints/{sprint_id}/run"): AR,
    ("POST", "/sprints/{sprint_id}/run/stop"): AR, ("POST", "/sprints/{sprint_id}/run/resume"): AR,
    ("POST", "/sprints/{sprint_id}/restart"): SM, ("DELETE", "/sprints/{sprint_id}"): SM,
    ("GET", "/projects/{project_id}/versions"): V, ("POST", "/projects/{project_id}/versions"): RM,
    ("GET", "/versions/{version_id}"): V, ("GET", "/versions/{version_id}/download"): V,
    ("GET", "/versions/{version_id}/bundle"): V, ("GET", "/versions/{version_id}/app"): V,
    ("POST", "/versions/{version_id}/build"): RM, ("POST", "/projects/{project_id}/code/start-app"): PE,
    ("GET", "/projects/{project_id}/technology"): V, ("PUT", "/projects/{project_id}/technology"): PE,
    ("GET", "/projects/{project_id}/knowledge"): V, ("POST", "/projects/{project_id}/knowledge"): PE,
    ("PATCH", "/projects/{project_id}/knowledge/{item_id}"): PE, ("DELETE", "/projects/{project_id}/knowledge/{item_id}"): PE,
    ("POST", "/projects/{project_id}/knowledge/seed"): PE,
    ("POST", "/projects/{project_id}/sub-projects/{name}/accept"): PE,
    ("GET", "/projects/{project_id}/stacks"): V, ("GET", "/projects/{project_id}/stacks/{key}"): V,
    ("POST", "/projects/{project_id}/stacks/draft"): PE, ("PATCH", "/projects/{project_id}/stacks/{key}"): PE,
    ("POST", "/projects/{project_id}/stacks/{key}/build"): PE,
    # resources: what the platform and each project use on this machine
    ("GET", "/resources"): "admin", ("POST", "/resources/containers/{target}/{action}"): "admin",
    ("POST", "/resources/images/{target}/remove"): "admin",
    ("GET", "/projects/{project_id}/resources"): V, ("POST", "/projects/{project_id}/resources/{action}"): PE,
    ("PUT", "/projects/{project_id}/resources/settings"): PE, ("POST", "/projects/{project_id}/remove"): MM,
    ("GET", "/project-archives"): "creator", ("POST", "/project-archives/{name}/restore"): "creator",
    ("DELETE", "/project-archives/{name}"): "admin",
    # testing rules: by technology, topic and priority (platform rules, the project's overrides and own rules)
    ("GET", "/projects/{project_id}/testing-rules"): V, ("PUT", "/projects/{project_id}/testing-rules/level"): PE,
    ("POST", "/projects/{project_id}/testing-rules"): PE, ("PATCH", "/projects/{project_id}/testing-rules/{rule_id}"): PE,
    ("DELETE", "/projects/{project_id}/testing-rules/{rule_id}"): PE,
    ("POST", "/projects/{project_id}/sub-projects/{name}/dismiss"): PE,
    ("GET", "/projects/{project_id}/code"): V, ("PUT", "/projects/{project_id}/code"): PE,
    ("GET", "/projects/{project_id}/code/suggest"): V,
    ("GET", "/projects/{project_id}/tasks/{task_key}/claude-prompt"): V, ("GET", "/sprints/{sprint_id}/claude-prompt"): V, ("PUT", "/projects/{project_id}/tasks/{task_key}/part"): AR, ("PUT", "/projects/{project_id}/tasks/{task_key}/agent"): AR,
    ("POST", "/executions/{execution_id}/stop"): AR,
    ("POST", "/projects/{project_id}/sprints/custom"): SM, ("POST", "/projects/{project_id}/delivery-phases/custom"): SM,
    ("GET", "/sprints/{sprint_id}"): V, ("POST", "/sprints/{sprint_id}/replan"): SM,
    ("POST", "/sprints/{sprint_id}/start"): SM, ("POST", "/sprints/{sprint_id}/complete"): SM,
    ("GET", "/projects/{project_id}/board"): V, ("POST", "/projects/{project_id}/tasks/{task_key}/transition"): TM,
    ("POST", "/projects/{project_id}/tasks/{task_key}/decision"): TM,
    ("POST", "/projects/{project_id}/tasks/{task_key}/claude-code/take"): TM,
    ("POST", "/projects/{project_id}/tasks/{task_key}/claude-code/give-back"): TM,
    ("POST", "/projects/{project_id}/tasks/{task_key}/claude-code/review-found"): TM,
    ("POST", "/projects/{project_id}/claude-code/check"): TM,
    ("GET", "/projects/{project_id}/tasks/{task_key}/events"): V,
    ("GET", "/projects/{project_id}/tasks/{task_key}/details"): V,
    ("POST", "/projects/{project_id}/tasks/{task_key}/run-agent"): AR, ("POST", "/sprints/{sprint_id}/run-agents"): AR,
    ("GET", "/projects/{project_id}/tasks/{task_key}/executions"): V, ("GET", "/executions/{execution_id}"): V,
    ("POST", "/projects/{project_id}/tasks/{task_key}/review"): AR, ("POST", "/projects/{project_id}/tasks/{task_key}/test"): AR,
    ("GET", "/projects/{project_id}/tasks/{task_key}/quality"): V, ("GET", "/projects/{project_id}/bugs"): V,
    ("GET", "/ux-reviews/{review_id}/screenshots/{name}"): V,
    # releases
    ("POST", "/sprints/{sprint_id}/release"): RM, ("GET", "/projects/{project_id}/releases"): V,
    ("GET", "/releases/{release_id}"): V, ("POST", "/releases/{release_id}/refresh-checks"): RM,
    # skills: the shared catalogue is the admin's; a project's skills are its members'
    ("GET", "/skills"): "any", ("GET", "/skills/{skill_id}"): "any", ("POST", "/skills/import"): "admin",
    ("POST", "/skills/import/archive"): "admin", ("GET", "/agent-skills"): "any", ("PUT", "/agent-skills/{agent_key}"): "admin",
    ("GET", "/skill-versions/{version_id}"): "any", ("POST", "/skill-versions/{version_id}/decision"): "skill_version",
    ("GET", "/projects/{project_id}/skills"): V, ("POST", "/projects/{project_id}/skills"): SK,
    ("PATCH", "/projects/{project_id}/skills/{skill_id}"): SK, ("POST", "/projects/{project_id}/skills/{skill_id}/fork"): SK,
    ("POST", "/projects/{project_id}/skills/{skill_id}/improve"): SK,
    ("POST", "/projects/{project_id}/skills/{skill_id}/promote"): "admin",
    ("GET", "/projects/{project_id}/skills/{skill_id}/feedback"): V, ("GET", "/projects/{project_id}/skills/export"): V,
    ("PUT", "/projects/{project_id}/agent-skills/{agent_key}"): SK,
}


def _compile():
    """(method, regex, template, literal segments) for every rule; the most literal template wins."""
    items = []
    for (method, template) in POLICY:
        pattern = "^" + re.sub(r"\\{[^/]+\\}", "[^/]+", re.escape(template)) + "$"
        literal = sum(1 for part in template.split("/") if part and not part.startswith("{"))
        items.append((method, re.compile(pattern), template, literal))
    return sorted(items, key=lambda x: -x[3])


_COMPILED = None


def rule_for(method: str, path: str) -> tuple[str | None, str | None]:
    """The access rule and route template of a request path (relative to the API prefix)."""
    global _COMPILED
    _COMPILED = _COMPILED or _compile()
    for rule_method, pattern, template, _ in _COMPILED:
        if rule_method == method and pattern.match(path):
            return POLICY[(method, template)], template
    return None, None


def _resolvers():
    from app.models.agent import AgentRun
    from app.models.backlog import ProjectVersion, Release, Report, RequirementChange, Sprint, TaskExecution, TaskReview
    from app.models.deliverable import Deliverable
    from app.models.design import DesignAsset
    from app.models.project import ProjectAsset
    from app.models.workflow import Approval, WorkflowRun
    return {"sprint_id": Sprint, "approval_id": Approval, "release_id": Release, "execution_id": TaskExecution,
            "change_id": RequirementChange, "review_id": TaskReview, "report_id": Report, "run_id": WorkflowRun,
            "job_id": WorkflowRun, "deliverable_id": Deliverable, "asset_id": ProjectAsset, "agent_run_id": AgentRun,
            "design_asset_id": DesignAsset, "version_id": ProjectVersion}


def role_permissions(db: Session, role_key: str) -> set[str]:
    role = db.get(Role, role_key)
    return set(role.permissions) if role else set()


def permissions_for(db: Session, user: CurrentUser, project_id: uuid.UUID) -> tuple[str | None, set[str]]:
    """(role key, permissions) of the user on the project; admins have every permission."""
    member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id))
    if user.is_admin:
        return (member.role_key if member else "admin"), set(ALL)
    if member is None:
        return None, set()
    return member.role_key, role_permissions(db, member.role_key)


def accessible_project_ids(db: Session, user: CurrentUser) -> set[uuid.UUID] | None:
    """None: every project (admins)."""
    if user.is_admin:
        return None
    return set(db.scalars(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)))


def require(db: Session, user: CurrentUser, project_id: uuid.UUID | None, permission: str) -> None:
    if user.is_admin:
        return
    if project_id is None:
        raise HTTPException(status_code=403, detail="Only an admin can do this")
    _, granted = permissions_for(db, user, project_id)
    if "project.view" not in granted:
        raise HTTPException(status_code=404, detail="Project not found")
    if permission not in granted:
        raise HTTPException(status_code=403, detail=f"Your role on this project does not allow this ({permission})")


def _project_of(db: Session, params: dict) -> uuid.UUID | None:
    if "project_id" in params:
        return uuid.UUID(params["project_id"])
    for name, model in _resolvers().items():
        if name in params:
            item = db.get(model, uuid.UUID(params[name]))
            if item is None:
                raise HTTPException(status_code=404, detail="Not found")
            return getattr(item, "project_id", None)
    return None


def authorize(request: Request, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    if user.is_admin:
        return
    method = "GET" if request.method == "HEAD" else request.method
    rule, _ = rule_for(method, request.url.path.removeprefix(settings.api_v1_prefix))
    if rule is None:
        raise HTTPException(status_code=403, detail="Only an admin can do this")
    if rule == "any":
        return
    if rule == "admin":
        raise HTTPException(status_code=403, detail="Only an admin can do this")
    if rule == "creator":
        if not user.can_create_projects:
            raise HTTPException(status_code=403, detail="Your account cannot create projects; ask an admin")
        return
    if rule == "list":
        if request.query_params.get("project_id"):
            try:
                require(db, user, uuid.UUID(request.query_params["project_id"]), "project.view")
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid project_id")
        return
    try:
        if rule == "approval":
            from app.models.workflow import Approval
            approval = db.get(Approval, uuid.UUID(request.path_params["approval_id"]))
            if approval is None:
                raise HTTPException(status_code=404, detail="Approval not found")
            needed = "releases.approve" if approval.approval_type in ("RELEASE", "MERGE") else "approvals.decide"
            return require(db, user, approval.project_id, needed)
        if rule == "skill_version":
            from app.models.skill import SkillVersion
            version = db.get(SkillVersion, uuid.UUID(request.path_params["version_id"]))
            if version is None:
                raise HTTPException(status_code=404, detail="Skill version not found")
            return require(db, user, version.project_id, "skills.manage")
        require(db, user, _project_of(db, request.path_params), rule)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
