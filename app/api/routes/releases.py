"""Releases: a sprint's done work to the base branch through a pull request, with two human approvals."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.projects import ensure_writable, get_project_or_404
from app.api.routes.sprints import _sprint
from app.core.security import CurrentUser, get_current_user
from app.db.session import get_db
from app.models.backlog import Release
from app.services import releases

router = APIRouter()


class ReleaseRequest(BaseModel):
    target: Literal["simulation", "github"] = "simulation"
    repository_url: str | None = Field(default=None, max_length=300)
    credential_id: uuid.UUID | None = None
    base_branch: str | None = Field(default=None, max_length=200, pattern=r"^[\w./-]+$")
    create_issues: bool = False


def _release(db: Session, release_id: uuid.UUID) -> Release:
    release = db.get(Release, release_id)
    if release is None:
        raise HTTPException(status_code=404, detail="Release not found")
    return release


@router.post("/sprints/{sprint_id}/release", status_code=status.HTTP_202_ACCEPTED)
def prepare_release(sprint_id: uuid.UUID, payload: ReleaseRequest | None = None, db: Session = Depends(get_db),
                    user: CurrentUser = Depends(get_current_user)):
    """DevOps Engineer, tests on the sprint branch, secret scan and notes; then a release approval."""
    sprint = _sprint(db, sprint_id)
    ensure_writable(get_project_or_404(sprint.project_id, db))
    payload = payload or ReleaseRequest()
    release = releases.prepare(db, sprint, user.username, target=payload.target, repository_url=payload.repository_url,
                               credential_id=payload.credential_id, base_branch=payload.base_branch,
                               create_issues=payload.create_issues)
    return releases.summary(db, release)


@router.get("/projects/{project_id}/releases")
def list_releases(project_id: uuid.UUID, db: Session = Depends(get_db)):
    get_project_or_404(project_id, db)
    items = db.scalars(select(Release).where(Release.project_id == project_id).order_by(Release.created_at.desc())).all()
    return [releases.summary(db, r) for r in items]


@router.get("/releases/{release_id}")
def get_release(release_id: uuid.UUID, db: Session = Depends(get_db)):
    return releases.summary(db, _release(db, release_id))


@router.post("/releases/{release_id}/refresh-checks")
def refresh_checks(release_id: uuid.UUID, db: Session = Depends(get_db)):
    """Read the pull request's CI checks now; when all are green a merge approval is requested."""
    return releases.summary(db, releases.refresh_checks(db, _release(db, release_id)))


# --- versions of the project ------------------------------------------------------------------------------------

class VersionRequest(BaseModel):
    name: str = Field(default="", max_length=80, description="Defaults to vN")
    notes: str = Field(default="", max_length=8000)
    sprint_keys: list[str] = Field(default_factory=list, max_length=50)
    epic_keys: list[str] = Field(default_factory=list, max_length=200)
    story_keys: list[str] = Field(default_factory=list, max_length=500)
    task_keys: list[str] = Field(default_factory=list, max_length=1000)


@router.get("/projects/{project_id}/versions")
def project_versions(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The project's versions (newest first), where its code is, and the done tasks not in a version yet."""
    from app.services import versions
    return versions.overview(db, get_project_or_404(project_id, db))


@router.post("/projects/{project_id}/versions", status_code=status.HTTP_202_ACCEPTED)
def make_version(project_id: uuid.UUID, payload: VersionRequest, db: Session = Depends(get_db),
                 user: CurrentUser = Depends(get_current_user)):
    """A new version: the previous version plus the chosen done tasks (sprints, epics, stories or tasks), applied in
    dependency order, tagged in Git and copied to the project folder."""
    from app.services import versions
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return versions.create(db, project.id, user.username, sprint_keys=payload.sprint_keys, epic_keys=payload.epic_keys,
                           story_keys=payload.story_keys, task_keys=payload.task_keys, name=payload.name,
                           notes=payload.notes)


@router.get("/versions/{version_id}")
def get_version(version_id: uuid.UUID, db: Session = Depends(get_db)):
    from app.models.backlog import ProjectVersion
    from app.services import versions
    version = db.get(ProjectVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return versions.summary(db, version)


@router.post("/versions/{version_id}/build", status_code=status.HTTP_202_ACCEPTED)
def build_version(version_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Build the version into what is shipped (a Flutter app: the APK), in the sandbox, in the background."""
    from app.models.backlog import ProjectVersion
    from app.services import builds
    version = db.get(ProjectVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    ensure_writable(get_project_or_404(version.project_id, db))
    return builds.start(db, version, user.username)


@router.get("/versions/{version_id}/app")
def version_app(version_id: uuid.UUID, part: str | None = None, db: Session = Depends(get_db)):
    """The built app (e.g. the APK) of the version."""
    from fastapi.responses import FileResponse
    from app.models.backlog import ProjectVersion
    from app.services import builds
    version = db.get(ProjectVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    get_project_or_404(version.project_id, db)
    path, name = builds.artifact(db, version, part)
    media = "application/vnd.android.package-archive" if name.endswith(".apk") else "application/octet-stream"
    return FileResponse(path, media_type=media, headers={"Content-Disposition": attachment(name)})


def attachment(filename: str) -> str:
    """A download's file name: any language in filename* (RFC 6266), an ASCII stand-in for older clients."""
    import re
    from urllib.parse import quote
    plain = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-") or "download"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename)}"


@router.get("/versions/{version_id}/download")
def download_version(version_id: uuid.UUID, db: Session = Depends(get_db)):
    """The version's files as a ZIP."""
    from fastapi.responses import Response
    from app.models.backlog import ProjectVersion
    from app.services import versions
    version = db.get(ProjectVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    project = get_project_or_404(version.project_id, db)
    return Response(versions.download(db, version), media_type="application/zip",
                    headers={"Content-Disposition": attachment(f"{project.machine_name}-{version.name}.zip")})


@router.get("/versions/{version_id}/bundle")
def bundle_version(version_id: uuid.UUID, db: Session = Depends(get_db)):
    """The version with its Git history, as a Git bundle (`git clone <file>.bundle`)."""
    from fastapi.responses import Response
    from app.models.backlog import ProjectVersion
    from app.services import versions
    version = db.get(ProjectVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Version not found")
    get_project_or_404(version.project_id, db)
    data, name = versions.bundle(db, version)
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": attachment(name)})


# --- how the code is kept and run ---------------------------------------------------------------------------------

class CodePart(BaseModel):
    name: str = Field(max_length=40)
    folder: str = Field(default="", max_length=60)
    description: str = Field(default="", max_length=500)


class CodeSettings(BaseModel):
    mode: Literal["isolated", "direct"] | None = None
    parts: list[CodePart] | None = Field(default=None, max_length=12)
    run: dict[str, dict[str, str]] | None = None
    stack: dict[str, dict[str, str]] | None = None


class TechnologyChoice(BaseModel):
    preset: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=4000)
    make_first: bool = True


@router.get("/projects/{project_id}/technology")
def project_technology(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The Technology step: the technology chosen and the one suggested, and the project's first version."""
    from app.services import first_version
    return first_version.view(db, get_project_or_404(project_id, db))


@router.put("/projects/{project_id}/technology")
def choose_technology(project_id: uuid.UUID, payload: TechnologyChoice, db: Session = Depends(get_db),
                      user: CurrentUser = Depends(get_current_user)):
    """Confirm the technology and (make_first) make the project's first version from it: a hello world built the
    right way, in the background."""
    from app.services import first_version
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return first_version.confirm(db, project, payload.preset, payload.notes, payload.make_first, user.username)


class KnowledgeLine(BaseModel):
    section: str = Field(max_length=30)
    text: str = Field(min_length=3, max_length=600)
    part: str | None = Field(default=None, max_length=40, description="A sub-project's name; empty: the whole project")


class KnowledgeEdit(BaseModel):
    section: str | None = Field(default=None, max_length=30)
    text: str | None = Field(default=None, min_length=3, max_length=600)
    part: str | None = Field(default="unchanged", max_length=40, description="Move it: a sub-project, or empty")


@router.get("/projects/{project_id}/knowledge")
def project_knowledge(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The project's shared knowledge: architecture, database, standards, decisions, pitfalls (what agents follow)."""
    from app.services import project_knowledge as knowledge
    return knowledge.view(db, get_project_or_404(project_id, db).id)


@router.post("/projects/{project_id}/knowledge")
def add_knowledge(project_id: uuid.UUID, payload: KnowledgeLine, db: Session = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    from app.services import project_knowledge as knowledge
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    from app.services import code_parts
    if payload.part and payload.part not in [p["name"] for p in code_parts.parts(project)]:
        raise HTTPException(status_code=422, detail=f"No sub-project {payload.part}")
    knowledge.add(db, project.id, payload.section, payload.text, "owner", user.username, part=payload.part or None)
    return knowledge.view(db, project.id)


@router.patch("/projects/{project_id}/knowledge/{item_id}")
def edit_knowledge(project_id: uuid.UUID, item_id: uuid.UUID, payload: KnowledgeEdit, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    from app.services import project_knowledge as knowledge
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return knowledge.update(db, item_id, project.id, payload.text, payload.section, user.username, payload.part)


@router.delete("/projects/{project_id}/knowledge/{item_id}")
def delete_knowledge(project_id: uuid.UUID, item_id: uuid.UUID, db: Session = Depends(get_db)):
    from app.services import project_knowledge as knowledge
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return knowledge.remove(db, item_id, project.id)


@router.post("/projects/{project_id}/knowledge/seed")
def seed_knowledge(project_id: uuid.UUID, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """First lines read from the code on develop: its folders and the tables it creates."""
    from app.services import project_knowledge as knowledge
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    added = knowledge.seed(db, project, user.username)
    return {**knowledge.view(db, project.id), "added": added}


@router.post("/projects/{project_id}/sub-projects/{name}/accept")
def accept_sub_project(project_id: uuid.UUID, name: str, db: Session = Depends(get_db),
                       user: CurrentUser = Depends(get_current_user)):
    """Add a sub-project the analysis proposed (its own folder and repository; the layout expands if needed)."""
    from app.services import sub_projects
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return sub_projects.accept(db, project, name, user.username)


@router.post("/projects/{project_id}/sub-projects/{name}/dismiss")
def dismiss_sub_project(project_id: uuid.UUID, name: str, db: Session = Depends(get_db)):
    from app.services import sub_projects
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return sub_projects.dismiss(db, project, name)


class StackRequest(BaseModel):
    request: str = Field(min_length=3, max_length=2000, description="The technology in words, e.g. 'Laravel 11 web app'")


@router.get("/projects/{project_id}/stacks")
def project_stacks(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """The platform's technologies: ready ones can be chosen; drafts wait for review and a build."""
    from app.services import stack_profiles
    get_project_or_404(project_id, db)
    return {"stacks": stack_profiles.catalog_view()}


@router.get("/projects/{project_id}/stacks/{key}")
def project_stack(project_id: uuid.UUID, key: str, db: Session = Depends(get_db)):
    from app.services import stack_profiles
    get_project_or_404(project_id, db)
    return stack_profiles.view(stack_profiles.get(db, key))


@router.post("/projects/{project_id}/stacks/draft")
def draft_stack(project_id: uuid.UUID, payload: StackRequest, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """The Environment Engineer drafts a stack profile for the technology asked for (nothing is built yet)."""
    from app.services import stack_profiles
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return stack_profiles.view(stack_profiles.draft(db, project, payload.request, user.username))


@router.patch("/projects/{project_id}/stacks/{key}")
def edit_stack(project_id: uuid.UUID, key: str, payload: dict, db: Session = Depends(get_db),
               user: CurrentUser = Depends(get_current_user)):
    from app.services import stack_profiles
    ensure_writable(get_project_or_404(project_id, db))
    return stack_profiles.view(stack_profiles.update(db, key, payload, user.username))


@router.post("/projects/{project_id}/stacks/{key}/build")
def build_stack(project_id: uuid.UUID, key: str, db: Session = Depends(get_db),
                user: CurrentUser = Depends(get_current_user)):
    """Approved: build the technology's environment (its base image and tools are downloaded now), then prove it."""
    from app.services import stack_profiles
    ensure_writable(get_project_or_404(project_id, db))
    return stack_profiles.view(stack_profiles.build(db, key, user.username))


class StartApp(BaseModel):
    part: str | None = Field(default=None, max_length=40)
    remove: list[str] = Field(default_factory=list, max_length=200)


@router.post("/projects/{project_id}/code/start-app")
def start_app(project_id: uuid.UUID, payload: StartApp, db: Session = Depends(get_db),
              user: CurrentUser = Depends(get_current_user)):
    """Start the app from its technology's template (Flutter: flutter create) on develop, removing the chosen files
    written earlier for another technology."""
    from app.services import app_template
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    return app_template.start(db, project, payload.part, payload.remove, user.username)


@router.get("/projects/{project_id}/code")
def project_code(project_id: uuid.UUID, db: Session = Depends(get_db)):
    """How the project's code is kept (work mode, sub-projects and their Git repositories) and how to run it."""
    from app.services import code_parts
    return code_parts.overview(get_project_or_404(project_id, db))


@router.put("/projects/{project_id}/code")
def update_project_code(project_id: uuid.UUID, payload: CodeSettings, db: Session = Depends(get_db),
                        user: CurrentUser = Depends(get_current_user)):
    from app.services import code_parts
    project = get_project_or_404(project_id, db)
    ensure_writable(project)
    body = payload.model_dump(exclude_none=True)
    return code_parts.update(db, project, body, user.username)


@router.get("/projects/{project_id}/code/suggest")
def suggest_run(project_id: uuid.UUID, part: str | None = None, db: Session = Depends(get_db)):
    """A draft of how to run the part, read from its code (package.json, requirements, pubspec.yaml, Dockerfile, …)."""
    from app.services import code_parts
    return code_parts.suggest(get_project_or_404(project_id, db), part)
