# Phase 1 Runbook

1. Install Docker Engine and Compose plugin.
2. Copy `.env.example` to `.env`.
3. Set a strong local PostgreSQL password.
4. Run `docker compose up --build -d`.
5. Verify `docker compose ps`.
6. Open `/docs`, `/health`, and `/ready`.
7. Create a project through `POST /api/v1/projects`.
8. Add a requirement through `POST /api/v1/projects/{id}/requirements`.
9. Verify the data through the list endpoints.
10. Push the repository to GitHub and verify the CI workflow.

Completion criteria:
- API starts and PostgreSQL health check passes.
- Alembic migration is applied at startup.
- Health/readiness endpoints work.
- Project and requirement CRUD reads/writes work.
- Agent role registry is returned.
- CI test job passes.

Not included: live LLM calls, LangGraph, sprint/task execution, GitHub App automation, code runners, authentication, production deployment.


## Existing project import

The project API supports importing a public HTTPS Git repository or a ZIP archive into a persistent workspace. The source is inventoried (README excerpt, file count, language detection, and file paths) and exposed through `GET /projects/{id}/context`. Git workspaces can be updated through `POST /projects/{id}/refresh`, which only allows fast-forward pulls and rejects dirty worktrees. Source files are not executed. See the README for curl examples and import limits.
