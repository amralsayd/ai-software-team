import base64

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from tests.conftest import wait_for_import

API = "/api/v1/projects"
CREDS = "/api/v1/credentials"
TOKEN = "ghp_exampleToken1234567890abcd"


def _create_credential(client, name="GitHub CI", host="github.com", token=TOKEN):
    response = client.post(CREDS, json={"name": name, "host": host, "token": token})
    assert response.status_code == 201, response.text
    return response.json()


# --- credentials -----------------------------------------------------------

def test_credential_token_is_encrypted_and_never_returned(client):
    created = _create_credential(client)
    assert "token" not in created and created["token_hint"] == "…abcd"
    listed = client.get(CREDS).json()
    assert TOKEN not in str(listed) and listed[0]["id"] == created["id"]

    from app.db.session import SessionLocal
    from app.models.audit import AuditLog
    from app.models.credential import RepositoryCredential
    from app.services.credentials import decrypt_token

    with SessionLocal() as db:
        stored = db.get(RepositoryCredential, created["id"])
        assert stored.token_encrypted != TOKEN and TOKEN not in stored.token_encrypted
        assert decrypt_token(stored.token_encrypted) == TOKEN
        audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "credential")).all()
        assert [a.action for a in audit] == ["credential.created"] and TOKEN not in str(audit[0].after)


def test_credential_validation_and_delete(client):
    _create_credential(client)
    assert client.post(CREDS, json={"name": "GitHub CI", "host": "github.com", "token": TOKEN}).status_code == 409
    assert client.post(CREDS, json={"name": "Other", "host": "evil.com", "token": TOKEN}).status_code == 422
    assert client.post(CREDS, json={"name": "Short", "host": "github.com", "token": "abc"}).status_code == 422
    credential_id = client.get(CREDS).json()[0]["id"]
    assert client.delete(f"{CREDS}/{credential_id}").status_code == 204
    assert client.get(CREDS).json() == []
    assert client.delete(f"{CREDS}/{credential_id}").status_code == 404


def test_credentials_disabled_without_encryption_key(client, monkeypatch):
    from app.services import credentials

    monkeypatch.setattr(credentials.settings, "credentials_encryption_key", None)
    response = client.post(CREDS, json={"name": "GitHub", "host": "github.com", "token": TOKEN})
    assert response.status_code == 503


def test_invalid_encryption_key_blocks_startup(monkeypatch):
    from app.services import credentials

    monkeypatch.setattr(credentials.settings, "credentials_encryption_key", "not-a-fernet-key")
    with pytest.raises(RuntimeError, match="CREDENTIALS_ENCRYPTION_KEY"):
        credentials.validate_encryption_key()


def test_git_auth_env_keeps_token_out_of_arguments():
    from app.services.credentials import git_auth_env

    env = git_auth_env("github.com", TOKEN)
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    encoded = env["GIT_CONFIG_VALUE_0"].removeprefix("Authorization: Basic ")
    assert base64.b64decode(encoded).decode() == f"x-access-token:{TOKEN}"


# --- background git import -------------------------------------------------

def test_public_git_import_runs_in_background(client, fake_clone):
    response = client.post(f"{API}/import/repository",
                           json={"repository_url": "https://github.com/acme/shop-api", "branch": "main"})
    assert response.status_code == 202
    project = response.json()
    assert project["import_status"] == "queued" and project["name"] == "Shop Api"
    result = wait_for_import(client, project["id"])
    assert result["import_status"] == "ready" and result["import_stage"] == "done"
    assert result["excluded_secret_files"] == [".env"]
    assert fake_clone == [{"url": "https://github.com/acme/shop-api", "branch": "main", "env": None}]
    files = client.get(f"{API}/{project['id']}/context").json()["files"]
    assert files == ["README.md", "app.py"]


def test_private_git_import_uses_stored_credential(client, fake_clone):
    credential = _create_credential(client)
    response = client.post(f"{API}/import/repository", json={
        "repository_url": "https://github.com/acme/private-repo", "credential_id": credential["id"]})
    assert response.status_code == 202
    assert response.json()["credential_id"] == credential["id"]
    assert wait_for_import(client, response.json()["id"])["import_status"] == "ready"
    env = fake_clone[0]["env"]
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert TOKEN not in fake_clone[0]["url"]
    assert client.get(CREDS).json()[0]["last_used_at"] is not None


def test_credential_must_match_repository_host(client):
    credential = _create_credential(client, host="gitlab.com")
    response = client.post(f"{API}/import/repository", json={
        "repository_url": "https://github.com/acme/repo", "credential_id": credential["id"]})
    assert response.status_code == 422 and "gitlab.com" in response.json()["detail"]
    response = client.post(f"{API}/import/repository", json={
        "repository_url": "https://github.com/acme/repo", "credential_id": "00000000-0000-0000-0000-000000000000"})
    assert response.status_code == 422


def test_failed_git_import_is_recorded_and_can_be_retried(client, monkeypatch, fake_clone):
    from app.services import workspace as ws

    working_clone = ws.clone_repository

    def failing_clone(url, branch, destination, extra_env):
        raise HTTPException(status_code=422, detail="fatal: Authentication failed for 'https://github.com/acme/x'")

    monkeypatch.setattr(ws, "clone_repository", failing_clone)
    project = client.post(f"{API}/import/repository",
                          json={"repository_url": "https://github.com/acme/x"}).json()
    result = wait_for_import(client, project["id"])
    assert result["import_status"] == "failed" and "Authentication failed" in result["import_error"]
    assert client.post(f"{API}/{project['id']}/refresh").status_code == 409

    monkeypatch.setattr(ws, "clone_repository", working_clone)
    retry = client.post(f"{API}/{project['id']}/import/retry")
    assert retry.status_code == 202
    assert wait_for_import(client, project["id"])["import_status"] == "ready"
    actions = [row["action"] for row in client.get(f"{API}/{project['id']}/audit-logs").json()]
    assert actions == ["project.imported", "project.import_retried", "project.import_failed", "project.import_queued"]
    # a successful import cannot be "retried"
    assert client.post(f"{API}/{project['id']}/import/retry").status_code == 409


def test_unexpected_errors_do_not_leak_details(client, monkeypatch):
    from app.services import workspace as ws

    def broken_clone(url, branch, destination, extra_env):
        raise RuntimeError("internal detail /secret/path")

    monkeypatch.setattr(ws, "clone_repository", broken_clone)
    project = client.post(f"{API}/import/repository", json={"repository_url": "https://github.com/acme/y"}).json()
    result = wait_for_import(client, project["id"])
    assert result["import_status"] == "failed"
    assert "secret" not in result["import_error"] and "server logs" in result["import_error"]


def test_refresh_pulls_with_credential(client, fake_clone, local_git_repo):
    import subprocess

    project = client.post(f"{API}/import/repository",
                          json={"repository_url": "https://github.com/acme/live"}).json()
    wait_for_import(client, project["id"])
    (local_git_repo / "new.py").write_text("x = 1")
    (local_git_repo / "id_rsa").write_text("PRIVATE")
    subprocess.run(["git", "add", "-A"], cwd=local_git_repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-qm", "more"],
                   cwd=local_git_repo, check=True)
    response = client.post(f"{API}/{project['id']}/refresh")
    assert response.status_code == 200, response.text
    assert response.json()["file_count"] == 3
    assert sorted(response.json()["source_metadata"]["excluded_secret_files"]) == [".env", "id_rsa"]


def test_interrupted_imports_are_marked_failed_on_startup(client):
    from app.db.session import SessionLocal
    from app.models.project import Project
    from app.services.imports import INTERRUPTED_MESSAGE, recover_interrupted_imports

    with SessionLocal() as db:
        stuck = Project(name="Stuck", source_type="git", repository_url="https://github.com/a/b",
                        import_status="importing", import_stage="cloning", import_progress=10)
        db.add(stuck)
        db.commit()
        stuck_id = stuck.id
    assert recover_interrupted_imports() == 1
    status = client.get(f"{API}/{stuck_id}/import-status").json()
    assert status["import_status"] == "failed" and status["import_error"] == INTERRUPTED_MESSAGE


def test_archive_upload_size_limit(client, monkeypatch):
    from app.api.routes import projects

    monkeypatch.setattr(projects.settings, "import_max_archive_mb", 0)
    response = client.post(f"{API}/import/archive", data={"name": "Too Big"},
                           files={"file": ("big.zip", b"PK\x03\x04" + b"0" * 100, "application/zip")})
    assert response.status_code == 413
    from app.services.workspace import uploads_dir
    assert list(uploads_dir().iterdir()) == []  # rejected uploads are not left on disk


@pytest.mark.parametrize("stderr,expected", [
    ("Cloning into '/workspace/x'...\nfatal: could not read Username for 'https://github.com': terminal prompts disabled",
     "Repository access denied"),
    ("remote: Repository not found.\nfatal: repository 'https://github.com/a/b/' not found", "Repository access denied"),
    ("fatal: Remote branch nope not found in upstream origin", "Branch not found"),
    ("fatal: unable to access 'https://github.com/a/b/': Could not resolve host: github.com", "Could not reach"),
    ("Cloning into '/workspace/x'...\nfatal: something else", "fatal: something else"),
])
def test_git_errors_are_explained_without_internal_paths(stderr, expected):
    from app.services.workspace import describe_git_error

    message = describe_git_error(stderr)
    assert expected in message and "/workspace" not in message


def test_retry_can_attach_a_credential(client, monkeypatch, fake_clone):
    from app.services import workspace as ws

    working_clone = ws.clone_repository
    monkeypatch.setattr(ws, "clone_repository",
                        lambda *a: (_ for _ in ()).throw(HTTPException(status_code=422, detail="denied")))
    project = client.post(f"{API}/import/repository", json={"repository_url": "https://github.com/acme/p"}).json()
    assert wait_for_import(client, project["id"])["import_status"] == "failed"

    monkeypatch.setattr(ws, "clone_repository", working_clone)
    gitlab = _create_credential(client, name="GitLab", host="gitlab.com")
    assert client.post(f"{API}/{project['id']}/import/retry",
                       json={"credential_id": gitlab["id"]}).status_code == 422  # wrong host
    github = _create_credential(client, name="GitHub")
    retry = client.post(f"{API}/{project['id']}/import/retry", json={"credential_id": github["id"]})
    assert retry.status_code == 202 and retry.json()["credential_id"] == github["id"]
    assert wait_for_import(client, project["id"])["import_status"] == "ready"
    assert fake_clone[-1]["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
