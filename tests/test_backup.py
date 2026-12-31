"""Exporting a project and importing it as a new one; backing up the whole system and restoring it."""
import io
import json
import zipfile

from tests.test_analysis import wait_for_run
from tests.test_design_chain import graphics, wait_until
from tests.test_graphics import simulated  # noqa: F401  (fixture)

API = "/api/v1"


def make_project(client, name):
    project = client.post(f"{API}/projects", json={"name": name, "skip_inception": True,
                                                   "analysis_options": {"graphic_designer": True}}).json()
    pid = project["id"]
    client.post(f"{API}/projects/{pid}/requirements", json={"title": "Brand logo", "description": "Logo on the sign-in screen"})
    run = wait_for_run(client, client.post(f"{API}/projects/{pid}/requirements/R-1/analyze").json()["id"])
    client.post(f"{API}/approvals/{run['approval_id']}/decision", json={"decision": "approve"})
    return project


def keys(client, pid):
    return sorted(t["key"] for f in client.get(f"{API}/projects/{pid}/backlog").json() for s in f["stories"] for t in s["tasks"])


def test_export_a_project_and_import_it_as_a_new_one(client, simulated):  # noqa: F811
    project = make_project(client, "Export me")
    pid = project["id"]
    source, target = keys(client, pid)[:2]
    client.post(f"{API}/projects/{pid}/tasks/{source}/graphics", json={"role": "graphic_designer", "kind": "logo", "variants": 1})
    data = wait_until(lambda: (lambda d: d if d["runs"] and d["runs"][0]["status"] == "completed" else None)(graphics(client, pid, source)))
    logo = data["runs"][0]["assets"][0]
    client.post(f"{API}/design-assets/{logo['id']}/select")
    client.post(f"{API}/projects/{pid}/tasks/{target}/inputs", json={"design_asset_id": logo["id"], "note": "header"})

    res = client.get(f"{API}/projects/{pid}/export")
    assert res.status_code == 200 and res.headers["content-type"] == "application/zip"
    assert "export-me-export-" in res.headers["content-disposition"]
    archive = res.content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        manifest = json.loads(z.read("manifest.json"))
        names = z.namelist()
    assert manifest["kind"] == "project" and manifest["project"]["id"] == pid
    assert manifest["counts"]["tasks"] == len(keys(client, pid)) and manifest["counts"]["design_assets"] == 1
    assert manifest["members"][0]["username"] and "users" not in manifest["counts"]  # shared tables stay out
    assert any(n.startswith(f"files/.design-assets/{pid}/") and n.endswith(".svg") for n in names)

    imported = client.post(f"{API}/projects/import/export-archive",
                           files={"file": ("export.zip", archive, "application/zip")})
    assert imported.status_code == 201, imported.text
    new = imported.json()
    assert new["id"] != pid and new["name"] == "Export me 2" and new["machine_name"] != project["machine_name"]
    nid = new["id"]
    assert keys(client, nid) == keys(client, pid)  # the same backlog, same keys
    copy = graphics(client, nid, source)
    assert copy["selected"] and copy["selected"][0]["name"] == logo["name"] and copy["selected"][0]["id"] != logo["id"]
    picture = client.get(f"{API}/design-assets/{copy['selected'][0]['id']}/file", params={"format": "svg"})
    assert picture.status_code == 200 and picture.text.startswith("<svg")  # its file came along, under the new ids
    linked = client.get(f"{API}/projects/{nid}/tasks/{target}/inputs").json()["linked"]
    assert linked[0]["design_asset_id"] == copy["selected"][0]["id"] and linked[0]["available"]  # links point at the copy
    analysis = client.get(f"{API}/projects/{nid}/requirements/R-1/analysis").json()
    assert analysis["requirement"]["analysis_status"] == "approved" and analysis["latest_run"]["status"] == "approved"
    agent_run = analysis["latest_run"]["steps"][0]["agent_run_id"]
    assert client.get(f"{API}/agent-runs/{agent_run}").json()["attempts"]  # history and agent attempts too
    assert client.get(f"{API}/projects/{pid}/backlog").status_code == 200 and keys(client, pid)  # the original is untouched

    # not a project export
    bad = client.post(f"{API}/projects/import/export-archive", files={"file": ("x.zip", b"not a zip", "application/zip")})
    assert bad.status_code == 422


def test_backup_and_restore_the_whole_system(client):
    first = client.post(f"{API}/projects", json={"name": "Before backup", "skip_inception": True}).json()
    made = client.post(f"{API}/backups", data={"label": "test"})
    assert made.status_code == 201, made.text
    name = made.json()["name"]
    assert name.startswith("backup-") and name.endswith("-test.zip") and made.json()["rows"] > 0
    assert [b["name"] for b in client.get(f"{API}/backups").json()] == [name]
    download = client.get(f"{API}/backups/{name}")
    assert download.status_code == 200 and zipfile.ZipFile(io.BytesIO(download.content)).read("manifest.json")

    later = client.post(f"{API}/projects", json={"name": "After backup", "skip_inception": True}).json()
    assert client.post(f"{API}/backups/{name}/restore", data={"confirm": "no"}).status_code == 422  # must type RESTORE
    restored = client.post(f"{API}/backups/{name}/restore", data={"confirm": "RESTORE"})
    assert restored.status_code == 200, restored.text
    assert restored.json()["safety_backup"].endswith("-before-restore.zip")
    ids = [p["id"] for p in client.get(f"{API}/projects").json()]
    assert first["id"] in ids and later["id"] not in ids  # back to the backup's state
    # the safety backup holds the state before the restore: restoring it brings the later project back
    uploaded = client.post(f"{API}/backups/restore-upload", data={"confirm": "RESTORE"},
                           files={"file": ("b.zip", client.get(f"{API}/backups/{restored.json()['safety_backup']}").content,
                                           "application/zip")})
    assert uploaded.status_code == 200, uploaded.text
    assert later["id"] in [p["id"] for p in client.get(f"{API}/projects").json()]
    # a project export is not a system backup
    assert client.post(f"{API}/backups/restore-upload", data={"confirm": "RESTORE"},
                       files={"file": ("p.zip", client.get(f"{API}/projects/{first['id']}/export").content,
                                       "application/zip")}).status_code == 422
    assert client.delete(f"{API}/backups/{name}").status_code == 204
    assert client.get(f"{API}/backups/../etc").status_code == 404
