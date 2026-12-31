"""Resources: what the platform and each project use, and the actions to free it (the executor reads Docker; only the
platform's own containers and unused images can be acted on, never the instance that runs the website)."""
import json
import uuid

import pytest

from app.execution import executor
from app.execution import repo as repos
from app.execution import resources as docker_resources

API = "/api/v1"


class FakeDocker:
    def __init__(self, own="ai-software-team"):
        self.calls = []
        self.containers = {
            "aaa": {"Id": "aaa", "Names": ["/ai-team-api"], "Image": "ai-software-team-api", "ImageID": "sha256:i1",
                    "State": "running", "Labels": {"com.docker.compose.project": own, "com.docker.compose.service": "api"}},
            "bbb": {"Id": "bbb", "Names": ["/ai-team-bf-db"], "Image": "postgres:16", "ImageID": "sha256:i2",
                    "State": "exited", "Labels": {"com.docker.compose.project": "ai-software-team-build-first"}},
            "ccc": {"Id": "ccc", "Names": ["/sandbox-1"], "Image": "python:3.12-slim", "ImageID": "sha256:i3",
                    "State": "running", "Labels": {"ai-software-team.sandbox": "1", "ai-software-team.project": "p1"}},
            "ddd": {"Id": "ddd", "Names": ["/someone-else"], "Image": "nginx", "ImageID": "sha256:i4", "State": "running",
                    "Labels": {}},
        }
        self.images = {"i5": {"Id": "sha256:i5", "RepoTags": ["ai-team-stack-laravel:0123456789ab"], "Size": 900},
                       "i4": {"Id": "sha256:i4", "RepoTags": ["nginx:latest"], "Size": 100},
                       "i3": {"Id": "sha256:i3", "RepoTags": ["python:3.12-slim"], "Size": 50},
                       "i6": {"Id": "sha256:i6", "RepoTags": ["someone/else:1"], "Size": 70}}

    def __call__(self, method, path, timeout=30):
        self.calls.append((method, path))
        if path.startswith("/containers/") and path.endswith("/json"):
            cid = path.split("/")[2]
            if cid not in self.containers:
                return 404, b"{}"
            c = self.containers[cid]
            return 200, json.dumps({"Id": c["Id"], "Name": c["Names"][0], "Config": {"Labels": c["Labels"]}}).encode()
        if path == "/system/df":
            return 200, json.dumps({"LayersSize": 1000, "Containers": [{"Id": "ccc", "SizeRw": 5}],
                                    "Images": [{"Id": i["Id"], "RepoTags": i["RepoTags"], "Size": i["Size"], "Containers": 0}
                                               for i in self.images.values()],
                                    "Volumes": [{"Name": "ai-software-team_postgres_data", "UsageData": {"Size": 50, "RefCount": 1},
                                                 "Labels": {"com.docker.compose.project": "ai-software-team"}},
                                                {"Name": "other_db", "UsageData": {"Size": 9, "RefCount": 1},
                                                 "Labels": {"com.docker.compose.project": "other"}}]}).encode()
        if path.startswith("/containers/json"):
            return 200, json.dumps(list(self.containers.values())).encode()
        if "/stats" in path:
            return 200, json.dumps({"cpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 1000, "online_cpus": 2},
                                    "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 500},
                                    "memory_stats": {"usage": 3000, "stats": {"inactive_file": 1000}, "limit": 9000}}).encode()
        if path.startswith("/images/") and path.endswith("/json"):
            iid = path.split("/")[2]
            return (200, json.dumps(self.images[iid]).encode()) if iid in self.images else (404, b"{}")
        if method in ("POST", "DELETE"):
            return 204 if method == "POST" else 200, b""
        return 404, b"{}"


@pytest.fixture()
def docker(monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(docker_resources, "_docker", fake)
    monkeypatch.setitem(docker_resources._own, "name", "ai-software-team")
    return fake


def test_the_report_has_only_the_platforms_containers_with_their_use(docker):
    r = docker_resources.report()
    names = {c["name"]: c for c in r["containers"]}
    assert set(names) == {"ai-team-api", "ai-team-bf-db", "sandbox-1"}  # not someone else's container
    assert names["sandbox-1"]["kind"] == "sandbox" and names["sandbox-1"]["project"] == "p1"
    assert names["ai-team-api"]["cpu_percent"] == 40.0 and names["ai-team-api"]["memory_bytes"] == 2000
    removable = {i["tags"][0]: i["removable"] for i in r["images"]}
    # only the platform's images (the environment, the sandbox image); not someone else's
    assert set(removable) == {"ai-team-stack-laravel:0123456789ab", "python:3.12-slim"}
    assert removable["ai-team-stack-laravel:0123456789ab"] and not removable["python:3.12-slim"]  # sandboxes stay
    assert [v["name"] for v in r["volumes"]] == ["ai-software-team_postgres_data"]  # not other projects' volumes
    assert r["own_instance"] == "ai-software-team" and r["totals"]["volumes_bytes"] == 50


def test_actions_are_limited_to_the_platforms_own_things(docker):
    with pytest.raises(docker_resources.Refused, match="runs this website"):
        docker_resources.act("container", "aaa", "stop")  # this instance
    with pytest.raises(docker_resources.Refused, match="not one of the platform"):
        docker_resources.act("container", "ddd", "remove")  # someone else's
    assert docker_resources.act("container", "bbb", "start")["ok"]  # another instance
    assert docker_resources.act("container", "ccc", "remove")["ok"]  # a sandbox
    assert ("DELETE", "/containers/ccc?force=1") in docker.calls
    for other in ("i4", "i3"):  # someone else's image; a sandbox image
        with pytest.raises(docker_resources.Refused, match="technology's environment"):
            docker_resources.act("image", other, "remove")
    assert docker_resources.act("image", "i5", "remove")["ok"]
    with pytest.raises(docker_resources.Refused):
        docker_resources.act("volume", "x", "remove")  # volumes are never deleted from here


def test_sandboxes_are_labelled_with_their_project():
    pid = "0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b"
    spec = executor.container_spec(f".dev/{pid}/tasks/T-1", ["python", "-V"], image="python:3.12-slim", volume="v",
                                   cpus=1, memory_mb=256, pids=64)
    assert spec["Labels"]["ai-software-team.sandbox"] == "1" and spec["Labels"]["ai-software-team.project"] == pid
    direct = executor.container_spec("", ["python", "-V"], image="python:3.12-slim", volume="v", cpus=1, memory_mb=256,
                                     pids=64, host_path="/home/u/project-files/clinic-booking/.worktrees/app/tasks/T-2")
    assert direct["Labels"]["ai-software-team.project"] == "folder:clinic-booking"


def test_project_usage_and_cleaning_its_working_copies(client):
    p = client.post(f"{API}/projects", json={"name": "Usage Demo", "description": "x"}).json()
    root = repos.dev_root(uuid.UUID(p["id"]))
    (root / "tasks" / "T-9").mkdir(parents=True)  # a working copy whose task is gone: finished
    (root / "tasks" / "T-9" / "big.bin").write_bytes(b"x" * 5000)
    (root / "builds" / "V-1").mkdir(parents=True)
    (root / "builds" / "V-1" / "app.apk").write_bytes(b"y" * 3000)
    usage = client.get(f"{API}/projects/{p['id']}/resources").json()
    assert usage["docker"]["enabled"] is False  # (tests use the process sandbox)
    assert {w["path"] for w in usage["worktrees"]} == {"tasks/T-9", "builds/V-1"}
    assert usage["cleanable_bytes"] == 8000 and usage["working"]["bytes"] >= 8000
    assert usage["database"]["requirements"] == 0 and usage["ai"]["calls"] == 0
    cleaned = client.post(f"{API}/projects/{p['id']}/resources/clean").json()
    assert sorted(cleaned["removed"]) == ["builds/V-1", "tasks/T-9"] and cleaned["freed_bytes"] == 8000
    assert not (root / "tasks" / "T-9").exists()
    assert client.get(f"{API}/projects/{p['id']}/resources").json()["worktrees"] == []
    assert client.post(f"{API}/projects/{p['id']}/resources/explode").status_code == 422


def test_the_system_view_lists_every_project(client):
    client.post(f"{API}/projects", json={"name": "One", "description": "x"})
    data = client.get(f"{API}/resources").json()
    assert [r["name"] for r in data["projects"]] == ["One"]
    assert data["docker"]["enabled"] is False and data["disk"]
    refused = client.post(f"{API}/resources/containers/abc/stop")
    assert refused.status_code == 409  # no Docker in this installation
