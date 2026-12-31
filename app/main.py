import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from app.api.router import api_router
from app.core.config import settings
from app.core.logging import configure_logging
from app.core.security import validate_security_settings
from app.services.credentials import validate_encryption_key
from app.deliverables.service import recover_interrupted_jobs
from app.services.skills import auto_import_if_empty
from app.services.analysis import recover_interrupted_analyses
from app.services import project_lifecycle  # noqa: F401  (a stopped project starts no run: its database guard)
from app.services.inception import recover_interrupted as recover_interrupted_inceptions
from app.services.sprints import recover_interrupted as recover_interrupted_plans
from app.services.delivery import recover_interrupted as recover_interrupted_delivery
from app.services.graphics import recover_interrupted as recover_interrupted_graphics
from app.services.execution import recover_interrupted as recover_interrupted_executions
from app.services.quality import recover_interrupted as recover_interrupted_quality
from app.services.releases import recover_interrupted as recover_interrupted_releases
from app.services.ux_review import recover_interrupted as recover_interrupted_ux
from app.services.imports import recover_interrupted_imports
from app.db.session import check_database_connection

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    validate_security_settings()
    validate_encryption_key()
    try:
        interrupted = recover_interrupted_imports()
        if interrupted:
            logger.warning("Marked %d interrupted import(s) as failed", interrupted)
        interrupted = recover_interrupted_analyses()
        if interrupted:
            logger.warning("Marked %d interrupted analysis run(s) as failed; they can be resumed", interrupted)
        recover_interrupted_inceptions()
        recover_interrupted_plans()
        recover_interrupted_delivery()
        recover_interrupted_graphics()
        from app.services.sprint_run import recover_interrupted as recover_interrupted_sprint_runs
        recover_interrupted_sprint_runs()
        from app.services.versions import recover_interrupted as recover_interrupted_versions
        recover_interrupted_versions()
        from app.services.builds import recover_interrupted as recover_interrupted_builds
        recover_interrupted_builds()
        from app.services.first_version import recover_interrupted as recover_interrupted_first_versions
        recover_interrupted_first_versions()
        from app.services import claude_code  # reports written by Claude Code in the project folders
        claude_code.watch_forever()
        recover_interrupted_executions()
        recover_interrupted_quality()
        recover_interrupted_releases()
        recover_interrupted_ux()
        from app.services import project_lifecycle  # projects released after the idle time their owner chose
        project_lifecycle.auto_release_loop()
        from app.services import stack_profiles  # the technology catalog, loaded before the first request
        stack_profiles.catalog()
        import threading
        from app.services import project_repo  # projects developed before their folder had the Git repository
        def _folders():
            from app.services import project_files
            if not project_files.enabled():
                return
            project_files.open_permissions()  # before: Git's files in the project folders were the API user's only
            project_repo.sync_all()
            for project_id in project_repo.project_ids():  # analysis/, docs/ and CLAUDE.md for every project
                from app.services import project_docs
                project_docs.touch(project_id)
        threading.Thread(target=_folders, daemon=True, name="project-repos").start()
        auto_import_if_empty()
        interrupted = recover_interrupted_jobs()
        if interrupted:
            logger.warning("Marked %d interrupted deliverables job(s) as failed", interrupted)
    except Exception:  # database may not be ready yet; /ready reports that separately
        logger.exception("Could not check for interrupted background jobs")
    yield

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Foundation API for a hybrid Multi-Agent Software Development System.",
    lifespan=lifespan,
)
app.include_router(api_router, prefix=settings.api_v1_prefix)
# Web UI to try the workflow (static files; every call goes through the authenticated API).
class UIFiles(StaticFiles):
    """Browsers revalidate the UI on every load, so an update is never hidden behind a cached script."""

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            # an address of a page in the UI (/ui/projects/<id>/backlog?item=T-7): the app opens it from the address
            if exc.status_code != 404 or "." in path.rsplit("/", 1)[-1]:
                raise
            response = await super().get_response("index.html", scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/ui", UIFiles(directory=Path(__file__).parent / "static", html=True), name="ui")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui/")

@app.get("/health", tags=["system"])
def health():
    return {"status": "ok", "service": "ai-software-team-api"}

@app.get("/ready", tags=["system"])
def ready():
    check_database_connection()
    return {"status": "ready", "database": "connected"}
