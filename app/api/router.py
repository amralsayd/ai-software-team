from fastapi import APIRouter, Depends
from app.api.routes import agent_work, resources, testing_rules, analysis, auth, backups, credentials, deliverables, delivery, graphics, inception, projects, skills, sprints, agents, execution, releases, ux, dashboard, users, platform
from app.core.access import authorize

api_router = APIRouter()
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
# an agent's test script: its session's one-time token instead of a person's sign-in (app/services/agent_work.py)
api_router.include_router(agent_work.router, tags=["agents working in a folder"])
# every other route: signed in, and allowed by the access table (app/core/access.py)
protected = [Depends(authorize)]
api_router.include_router(projects.router, prefix="/projects", tags=["projects"], dependencies=protected)
api_router.include_router(credentials.router, prefix="/credentials", tags=["credentials"], dependencies=protected)
api_router.include_router(analysis.router, tags=["analysis"], dependencies=protected)
api_router.include_router(deliverables.router, tags=["deliverables"], dependencies=protected)
api_router.include_router(inception.router, tags=["idea analysis"], dependencies=protected)
api_router.include_router(delivery.router, tags=["delivery plans"], dependencies=protected)
api_router.include_router(graphics.router, tags=["graphic design"], dependencies=protected)
api_router.include_router(sprints.router, tags=["sprints"], dependencies=protected)
api_router.include_router(execution.router, tags=["development"], dependencies=protected)
api_router.include_router(releases.router, tags=["releases"], dependencies=protected)
api_router.include_router(resources.router, tags=["resources"], dependencies=protected)
api_router.include_router(testing_rules.router, tags=["testing rules"], dependencies=protected)
api_router.include_router(ux.router, tags=["ux"], dependencies=protected)
api_router.include_router(dashboard.router, tags=["dashboard"], dependencies=protected)
api_router.include_router(skills.router, tags=["skills"], dependencies=protected)
api_router.include_router(agents.router, prefix="/agents", tags=["agents"], dependencies=protected)
api_router.include_router(users.router, tags=["users and access"], dependencies=protected)
api_router.include_router(platform.router, tags=["platform"], dependencies=protected)
api_router.include_router(backups.router, tags=["export, import and backups"], dependencies=protected)
