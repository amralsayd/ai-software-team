import io
import zipfile

from tests.conftest import TEST_ADMIN_USERNAME, wait_for_import

API = "/api/v1/projects"


def _create(client, name="Audit Project"):
    return client.post(API, json={"name": name}).json()


def _actions(client, project_id):
    return [row["action"] for row in client.get(f"{API}/{project_id}/audit-logs").json()]


def test_every_change_is_audited(client):
    project = _create(client)
    client.patch(f"{API}/{project['id']}", json={"description": "changed"})
    client.post(f"{API}/{project['id']}/requirements", json={"title": "Login", "description": "Users log in"})
    client.post(f"{API}/{project['id']}/archive")
    client.post(f"{API}/{project['id']}/restore")
    logs = client.get(f"{API}/{project['id']}/audit-logs").json()
    assert [row["action"] for row in logs] == [
        "project.restored", "project.archived", "requirement.created", "project.updated", "project.created"]
    assert all(row["actor"] == TEST_ADMIN_USERNAME for row in logs)
    update = next(row for row in logs if row["action"] == "project.updated")
    assert update["before"]["description"] is None and update["after"]["description"] == "changed"


def test_no_op_archive_is_not_audited(client):
    project = _create(client)
    client.post(f"{API}/{project['id']}/archive")
    client.post(f"{API}/{project['id']}/archive")
    assert _actions(client, project["id"]).count("project.archived") == 1


def test_archived_project_rejects_writes(client):
    project = _create(client)
    client.post(f"{API}/{project['id']}/archive")
    assert client.post(f"{API}/{project['id']}/requirements",
                       json={"title": "Blocked", "description": "must be rejected"}).status_code == 409
    assert client.patch(f"{API}/{project['id']}", json={"name": "Renamed"}).status_code == 409
    assert client.post(f"{API}/{project['id']}/refresh").status_code == 409
    # reads still work, and restore re-enables writes
    assert client.get(f"{API}/{project['id']}/requirements").status_code == 200
    client.post(f"{API}/{project['id']}/restore")
    assert client.post(f"{API}/{project['id']}/requirements",
                       json={"title": "Allowed", "description": "after restore"}).status_code == 201


def test_archive_import_excludes_secret_files(client):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in ["README.md", "app/main.py", ".env.example", ".env", "config/.env.production",
                     "certs/server.key", "certs/server.pem", "deploy/id_rsa", ".npmrc"]:
            zf.writestr(name, "content")
    response = client.post(f"{API}/import/archive", data={"name": "With Secrets"},
                           files={"file": ("p.zip", buffer.getvalue(), "application/zip")})
    assert response.status_code == 202, response.text
    body = response.json()
    result = wait_for_import(client, body["id"])
    assert result["file_count"] == 3  # README.md, app/main.py, .env.example
    assert sorted(result["excluded_secret_files"]) == sorted([
        ".env", "config/.env.production", "certs/server.key", "certs/server.pem", "deploy/id_rsa", ".npmrc"])
    files = client.get(f"{API}/{body['id']}/context").json()["files"]
    assert files == [".env.example", "README.md", "app/main.py"]
    assert _actions(client, body["id"]) == ["project.imported", "project.import_queued"]


def test_git_workspace_secret_removal_keeps_status_clean(tmp_path):
    import subprocess

    from app.services.workspace import remove_secret_files_from_git_workspace, run_git

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("print(1)")
    (repo / ".env").write_text("SECRET=1")
    (repo / "keys").mkdir()
    (repo / "keys" / "deploy.pem").write_text("-----BEGIN-----")
    env = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *env, "commit", "-qm", "init"], cwd=repo, check=True)

    removed = remove_secret_files_from_git_workspace(repo)
    assert removed == [".env", "keys/deploy.pem"]
    assert not (repo / ".env").exists()
    assert run_git(["git", "status", "--porcelain"], cwd=repo) == ""
