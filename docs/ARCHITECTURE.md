# Architecture Decisions

- Phase 1 is a modular monolith: one FastAPI app and one PostgreSQL database.
- PostgreSQL is the source of truth for project and workflow business data.
- Alembic owns schema migrations; do not use create_all for production schema changes.
- LangGraph is planned for Phase 2, after persistence and API foundations are validated.
- Hybrid LLM routing will be provider-agnostic and policy-based.
- Human approvals are durable records and workflow gates.
- Agent-generated code must never execute inside the API container. Future code workers require isolated containers, resource limits, restricted mounts, and deny-by-default networking.
