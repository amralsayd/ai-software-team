"""Integration test setup: runs against a real PostgreSQL test database.

The test database name is the application database name with a `_test` suffix,
unless TEST_DATABASE_URL is set. It is created if missing and migrated with Alembic.
"""
import os
import tempfile

from sqlalchemy.engine import make_url

_base_url = os.environ.get("DATABASE_URL")
if not _base_url:
    from app.core.config import Settings

    _base_url = Settings().database_url
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or make_url(_base_url).set(
    database=f"{make_url(_base_url).database}_test"
).render_as_string(hide_password=False)

# Must happen before the app (and its engine) is imported.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["WORKSPACE_ROOT"] = tempfile.mkdtemp(prefix="ai-team-workspaces-")
os.environ["EXECUTION_BACKEND"] = "process"  # the Docker sandbox is tested on its own (tests/test_execution.py)
os.environ["EXECUTOR_URL"] = ""
os.environ["REQUIRE_TECHNOLOGY"] = "false"  # tests/test_first_version.py turns it on
os.environ["PROJECT_FILES_DIR"] = ""  # off; tests/test_rounds_and_files.py turns it on in a temporary folder
os.environ["PROJECT_FILES_HOST_PATH"] = "/host/project-files"
TEST_ADMIN_USERNAME = "test-admin"
TEST_ADMIN_PASSWORD = "test-password-123456"
os.environ["ADMIN_USERNAME"] = TEST_ADMIN_USERNAME
os.environ["ADMIN_PASSWORD"] = TEST_ADMIN_PASSWORD
os.environ["JWT_SECRET"] = "test-jwt-secret-" + "x" * 32
os.environ["LLM_DEFAULT_MODE"] = "cloud"
os.environ["LLM_CLOUD_MODEL"] = "claude-opus-5-5"  # tests were written against Opus; the shipped default is Haiku
os.environ["SIMULATION_DELAY_SECONDS"] = "0"
os.environ["AGENT_BRIDGE_TOKEN"] = ""  # tests never reach a real agent bridge
os.environ["AUTO_QUALITY"] = "false"  # enabled explicitly in the quality tests
os.environ["RELEASE_POLL_SECONDS"] = "0"  # tests read GitHub checks on request
os.environ["INCEPTION_GATE"] = "false"  # enabled explicitly in the inception tests
os.environ["SKILLS_SOURCE_DIR"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "skills")
from cryptography.fernet import Fernet  # noqa: E402

os.environ["CREDENTIALS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ensure_database(url: str) -> None:
    target = make_url(url)
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": target.database})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    admin.dispose()


def alembic_config() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    _ensure_database(TEST_DATABASE_URL)
    cfg = alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture()
def anon_client():
    """Client without credentials."""
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def client(anon_client):
    """Client logged in as the configured admin."""
    response = anon_client.post("/api/v1/auth/login",
                                data={"username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD})
    assert response.status_code == 200, response.text
    anon_client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    yield anon_client


@pytest.fixture(autouse=True)
def clean_tables(migrated_database):
    yield
    from app.db.session import engine

    with engine.begin() as conn:
        conn.execute(text("TRUNCATE design_assets, delivery_phases, delivery_plans, console_lines, app_settings, project_members, users, audit_logs, requirement_changes, releases, bugs, test_runs, task_reviews, task_executions, task_events, sprints, project_assets, skill_feedback, skill_versions, agent_skills, skills, deliverables, agent_run_attempts, reports, trace_links, concepts, task_dependencies, tasks, test_scenarios, ux_specs, acceptance_criteria, user_stories, features, projects, repository_credentials, requirements, workflow_runs, agent_runs, approvals, stack_profiles RESTART IDENTITY CASCADE"))
        conn.execute(text("DELETE FROM roles WHERE NOT builtin"))
    from app.services import stack_profiles
    stack_profiles.invalidate(drop=True)  # (the catalog is cached: the next test starts from the first entries again)


def wait_for_import(client, project_id: str, timeout: float = 15.0) -> dict:
    """Poll the import-status endpoint until the background job finishes."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/api/v1/projects/{project_id}/import-status").json()
        if status["import_status"] in ("ready", "failed"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"Import of {project_id} did not finish within {timeout}s: {status}")


@pytest.fixture()
def local_git_repo(tmp_path):
    """A small committed repository, including a secret file, to stand in for a remote."""
    import subprocess

    repo = tmp_path / "origin"
    repo.mkdir()
    (repo / "README.md").write_text("# Origin")
    (repo / "app.py").write_text("print('hi')")
    (repo / ".env").write_text("SECRET=1")
    ident = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *ident, "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


@pytest.fixture()
def fake_clone(monkeypatch, local_git_repo):
    """Replace network clones with a clone of `local_git_repo`; record what git would receive."""
    import subprocess

    from app.services import workspace as ws

    calls = []

    def clone(url, branch, destination, extra_env):
        calls.append({"url": url, "branch": branch, "env": extra_env})
        subprocess.run(["git", "clone", "-q", str(local_git_repo), str(destination)], check=True)

    monkeypatch.setattr(ws, "clone_repository", clone)
    return calls
