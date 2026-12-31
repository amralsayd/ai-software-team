import io
import stat
import zipfile

import pytest

from tests.conftest import wait_for_import

API = "/api/v1/projects"


def _zip(entries: dict[str, str], symlinks: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return buffer.getvalue()


def _create(client, name="Demo Project"):
    response = client.post(API, json={"name": name, "description": "demo"})
    assert response.status_code == 201, response.text
    return response.json()


def test_ready_checks_database(client):
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["database"] == "connected"


def test_create_list_search_and_filter(client):
    a = _create(client, "Customer Portal")
    _create(client, "Mobile App")
    assert len(client.get(API).json()) == 2
    found = client.get(API, params={"search": "portal"}).json()
    assert [p["id"] for p in found] == [a["id"]]
    client.post(f"{API}/{a['id']}/archive")
    assert [p["name"] for p in client.get(API, params={"status": "active"}).json()] == ["Mobile App"]
    assert client.get(API, params={"status": "bogus"}).status_code == 422


def test_update_archive_restore(client):
    project = _create(client)
    response = client.patch(f"{API}/{project['id']}", json={"description": "updated"})
    assert response.status_code == 200 and response.json()["description"] == "updated"
    assert client.patch(f"{API}/{project['id']}", json={"name": None}).status_code == 422
    assert client.post(f"{API}/{project['id']}/archive").json()["status"] == "archived"
    assert client.post(f"{API}/{project['id']}/restore").json()["status"] == "active"


def test_unknown_project_returns_404(client):
    assert client.get(f"{API}/00000000-0000-0000-0000-000000000000").status_code == 404


def test_requirements_create_list_and_summary(client):
    # Regression: RequirementRead used to require project-only fields -> HTTP 500.
    project = _create(client)
    created = client.post(f"{API}/{project['id']}/requirements",
                          json={"title": "Login", "description": "Users can log in"})
    assert created.status_code == 201, created.text
    assert created.json()["project_id"] == project["id"]
    listed = client.get(f"{API}/{project['id']}/requirements")
    assert listed.status_code == 200 and len(listed.json()) == 1
    assert client.get(f"{API}/{project['id']}/summary").json()["requirements_count"] == 1


def test_requirements_are_isolated_per_project(client):
    a, b = _create(client, "Project A"), _create(client, "Project B")
    client.post(f"{API}/{a['id']}/requirements", json={"title": "Only A", "description": "belongs to A"})
    assert client.get(f"{API}/{b['id']}/requirements").json() == []
    assert client.get(f"{API}/{b['id']}/summary").json()["requirements_count"] == 0


def test_import_archive_and_context(client):
    data = _zip({"README.md": "# Hello", "src/main.py": "print(1)", "web/app.ts": "export {}"})
    response = client.post(f"{API}/import/archive", data={"name": "Zip Project"},
                           files={"file": ("project.zip", data, "application/zip")})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["import_status"] == "queued"
    result = wait_for_import(client, body["id"])
    assert result["import_status"] == "ready" and result["import_progress"] == 100
    assert result["file_count"] == 3
    assert set(result["detected_languages"]) == {"Python", "TypeScript"}
    context = client.get(f"{API}/{body['id']}/context").json()
    assert "src/main.py" in context["files"]
    assert client.post(f"{API}/{body['id']}/refresh").status_code == 409  # not a git project


@pytest.mark.parametrize("entries,symlinks,expected", [
    ({"ok.txt": "x", "../../evil.txt": "x"}, None, 400),
    ({"/etc/evil.txt": "x"}, None, 400),
    ({"ok.txt": "x"}, {"link": "/etc/passwd"}, 400),
])
def test_import_archive_rejects_unsafe_entries(client, entries, symlinks, expected):
    response = client.post(f"{API}/import/archive", data={"name": "Bad Zip"},
                           files={"file": ("bad.zip", _zip(entries, symlinks), "application/zip")})
    assert response.status_code == 202
    result = wait_for_import(client, response.json()["id"])
    assert result["import_status"] == "failed"
    assert "unsafe file path" in result["import_error"] or "link or special file" in result["import_error"]
    # nothing was extracted, not even the safe entries
    assert client.get(f"{API}/{response.json()['id']}/context").status_code == 409


def test_import_archive_rejects_non_zip(client):
    response = client.post(f"{API}/import/archive", data={"name": "Not Zip"},
                           files={"file": ("notes.txt", b"hello", "text/plain")})
    assert response.status_code == 415
    response = client.post(f"{API}/import/archive", data={"name": "Fake Zip"},
                           files={"file": ("fake.zip", b"not a zip", "application/zip")})
    assert response.status_code == 400


@pytest.mark.parametrize("url", [
    "http://github.com/owner/repo",
    "https://evil.example.com/owner/repo",
    "https://user:token@github.com/owner/repo",
    "https://github.com/",
    "ssh://git@github.com/owner/repo",
])
def test_import_repository_rejects_bad_urls(client, url):
    response = client.post(f"{API}/import/repository", json={"repository_url": url})
    assert response.status_code == 422


def test_import_repository_rejects_bad_branch(client):
    response = client.post(f"{API}/import/repository",
                           json={"repository_url": "https://github.com/owner/repo", "branch": "--upload-pack=x"})
    assert response.status_code == 422
