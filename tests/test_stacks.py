"""The project's technology (a Flutter mobile app, a website...): the agents follow it, the app is started from its
template, each version is built into what is shipped (the APK), and a done task can be reopened to be done again."""
import uuid

import pytest

from app.execution import policy
from app.execution.repo import dev_root, git
from app.execution.sandbox import CommandResult
from tests.test_execution import active, simulated  # noqa: F401  (fixtures)
from tests.test_project_code import run_cards, wait_version
from tests.test_sprint_run import fast  # noqa: F401  (fixture)
from tests.test_sprints import backlog  # noqa: F401  (fixture)

API = "/api/v1"


class FakeFlutter:
    """Stands in for the sandbox's Flutter image: flutter create makes the app, flutter build makes an APK."""
    def __init__(self):
        self.calls = []

    def run(self, ws, argv, timeout=None, build=False):
        self.calls.append((argv, build))
        if argv[:2] == ["flutter", "create"]:
            (ws.root / "lib").mkdir(exist_ok=True)
            (ws.root / "lib" / "main.dart").write_text("void main() {}\n")
            (ws.root / "pubspec.yaml").write_text(f"name: {argv[argv.index('--project-name') + 1]}\n")
        if argv[:2] == ["flutter", "build"]:
            apk = ws.root / "build/app/outputs/flutter-apk/app-release.apk"
            apk.parent.mkdir(parents=True, exist_ok=True)
            apk.write_bytes(b"PK\x03\x04 an apk")
        return CommandResult(argv, 0, "ok", 10)


@pytest.fixture()
def flutter(monkeypatch):
    from app.execution import sandbox
    fake = FakeFlutter()
    monkeypatch.setattr(sandbox, "current", lambda: fake)
    return fake


def set_stack(client, pid, preset="flutter", notes=""):
    response = client.put(f"{API}/projects/{pid}/code", json={"stack": {"app": {"preset": preset, "notes": notes}}})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_technology_goes_to_every_agent(client, active):  # noqa: F811
    project, _ = active
    pid = project["id"]
    assert client.put(f"{API}/projects/{pid}/code", json={"stack": {"app": {"preset": "cobol"}}}).status_code == 422
    data = set_stack(client, pid, notes="minSdk 26")
    assert data["parts"][0]["stack"] == {"preset": "flutter", "notes": "minSdk 26"}
    assert {p["key"] for p in data["presets"]} >= {"flutter", "web", "python"}
    from app.db.session import SessionLocal
    from app.models.backlog import Task
    from app.models.project import Project, Requirement
    from app.services import analysis, quality, stacks
    with SessionLocal() as db:
        p = db.get(Project, uuid.UUID(pid))
        task = db.query(Task).filter(Task.project_id == p.id, Task.key == "T-1").one()
        for text in (quality.code_context(db, task), quality._stack_for_review(db, task)):
            assert "Flutter" in text and "Dart" in text and "minSdk 26" in text and "Room" in text
        requirement = db.query(Requirement).filter(Requirement.project_id == p.id).first()
        assert "# Technology" in analysis.build_context(db, requirement, {"outputs": {}}) and "Flutter" in stacks.project_context(p)
    set_stack(client, pid, preset="")  # none chosen: nothing is added
    with SessionLocal() as db:
        assert stacks.context(db.get(Project, uuid.UUID(pid))) == ""


def test_start_the_app_and_build_each_version_into_an_apk(client, active, simulated, fast, flutter):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    from pathlib import Path
    from tests.test_project_code import commit_by_hand
    run_cards(client, sprint, only=["T-1"])
    folder = Path(client.get(f"{API}/projects/{pid}/code").json()["parts"][0]["path"])
    commit_by_hand(folder, "old/app.py", "print('written before the technology was chosen')\n", "Old Python app")
    assert client.post(f"{API}/projects/{pid}/code/start-app", json={"remove": []}).status_code == 409  # none chosen
    set_stack(client, pid)
    top = client.get(f"{API}/projects/{pid}/code").json()["parts"][0]["repository"]["top"]
    assert "old" in top and "README.md" in top
    assert client.post(f"{API}/projects/{pid}/code/start-app", json={"remove": ["nope"]}).status_code == 422
    started = client.post(f"{API}/projects/{pid}/code/start-app", json={"remove": ["old"]})
    assert started.status_code == 200, started.text
    assert started.json()["removed"] == ["old"] and started.json()["added"] >= 2
    assert [c[0][:2] for c in flutter.calls if c[0][0] == "flutter"] == [["flutter", "create"], ["flutter", "test"]]
    repo = dev_root(uuid.UUID(pid)) / "repo"
    files = git(["ls-tree", "-r", "--name-only", "develop"], repo).split()
    assert "pubspec.yaml" in files and "lib/main.dart" in files and not any(f.startswith("old/") for f in files)
    assert (folder / "pubspec.yaml").is_file() and not (folder / "old").exists()  # the project folder has it too
    assert "Start the app" in git(["log", "-3", "--format=%s", "develop"], repo)
    assert client.post(f"{API}/projects/{pid}/code/start-app", json={}).status_code == 409  # once

    made = client.post(f"{API}/projects/{pid}/versions", json={"task_keys": ["T-1"]})
    assert made.status_code == 202, made.text
    version = wait_version(client, pid, "v1")
    assert version["status"] == "ready" and version["can_build"]
    import time
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        version = client.get(f"{API}/versions/{version['id']}").json()
        if version["build"] and version["build"]["status"] != "building":
            break
        time.sleep(0.1)
    build = version["build"]
    assert build["status"] == "ready", version["log"][-4:]
    part = build["parts"]["app"]
    assert part["file"] == f"{project['machine_name']}-v1.apk" and part["size"] > 0
    assert (["flutter", "build", "apk", "--release"], True) in flutter.calls
    apk = client.get(f"{API}/versions/{version['id']}/app")
    assert apk.status_code == 200 and apk.content.startswith(b"PK") and "android" in apk.headers["content-type"]
    assert client.post(f"{API}/versions/{version['id']}/build").status_code == 202  # build again


def test_a_done_task_reopened_is_done_again_and_released_again(client, active, simulated, fast):  # noqa: F811
    project, sprint = active
    pid = project["id"]
    run_cards(client, sprint, only=["T-1"])
    assert wait_version(client, pid, "v1") if client.post(f"{API}/projects/{pid}/versions",
                                                          json={"task_keys": ["T-1"]}).status_code == 202 else False
    plain = client.post(f"{API}/projects/{pid}/tasks/T-1/transition", json={"to": "in_progress", "note": "x"})
    assert plain.status_code == 422  # only through Reopen
    assert client.post(f"{API}/projects/{pid}/tasks/T-1/decision", json={"action": "reopen"}).status_code == 422
    reopened = client.post(f"{API}/projects/{pid}/tasks/T-1/decision",
                           json={"action": "reopen", "note": "Rewrite it in Flutter"})
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "in_progress" and reopened.json()["quality"]["failed_rounds"] == 0
    run_cards(client, sprint, only=["T-1"])
    again = client.post(f"{API}/projects/{pid}/versions", json={"task_keys": ["T-1"]})
    assert again.status_code == 202, again.text  # its new work is in no version yet
    assert wait_version(client, pid, "v2")["status"] == "ready"


def test_flutter_commands_resolve_packages_offline_in_the_flutter_image():
    assert policy.with_offline_packages(["flutter", "test"]) == ([["flutter", "pub", "get", "--offline"]],
                                                                  ["flutter", "test", "--no-pub"])
    assert policy.with_offline_packages(["flutter", "build", "apk", "--release"])[1][-1] == "--no-pub"
    assert policy.with_offline_packages(["python", "-m", "unittest"]) == ([], ["python", "-m", "unittest"])
    assert policy.sandbox_image(["flutter", "test"], "py", "node", "flutter-img") == "flutter-img"
    assert policy.sandbox_image(["dart", "test"], "py", "node", "flutter-img") == "flutter-img"
    pid = "0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b"
    for ok in (f".dev/{pid}/builds/V-3", f".dev/{pid}/setup/app", f".dev/{pid}/parts/mobile/builds/V-1"):
        assert policy.check_task_subpath(ok)
    with pytest.raises(policy.PolicyError):
        policy.check_task_subpath(f".dev/{pid}/builds/../tasks")
    from app.execution import executor
    spec = executor.container_spec(f".dev/{pid}/builds/V-1", ["flutter", "test"], image="f", volume="v", cpus=1,
                                   memory_mb=3072, pids=4096, writable=True)
    assert spec["HostConfig"]["NetworkMode"] == "none" and spec["HostConfig"]["CapDrop"] == ["ALL"]
    assert not spec["HostConfig"]["ReadonlyRootfs"] and not any(e.startswith("HOME=") for e in spec["Env"])
