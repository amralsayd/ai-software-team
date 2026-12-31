"""Any technology, on demand: the Environment Engineer drafts a stack profile, the owner reviews it and approves the
build, the platform proves the environment with the hello-world app, and then every phase uses it."""
import time

import pytest

from app.execution import executor, policy
from tests.test_analysis import project  # noqa: F401  (fixture)
from tests.test_execution import simulated  # noqa: F401  (fixture)

API = "/api/v1"


def stacks(client, pid):
    return {s["key"]: s for s in client.get(f"{API}/projects/{pid}/stacks").json()["stacks"]}


def wait_stack(client, pid, key, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = client.get(f"{API}/projects/{pid}/stacks/{key}").json()
        if s["status"] in ("ready", "failed"):
            return s
        time.sleep(0.2)
    raise AssertionError(s)


def test_the_catalog_starts_with_what_this_machine_already_had(client, project):  # noqa: F811
    known = stacks(client, project["id"])
    assert {"flutter", "web", "python"} <= set(known)
    assert all(known[k]["status"] == "ready" and known[k]["source"] == "builtin" for k in ("flutter", "web", "python"))
    edit = client.patch(f"{API}/projects/{project['id']}/stacks/flutter", json={"label": "x"})
    assert edit.status_code == 409


def test_a_new_technology_is_drafted_reviewed_built_and_then_used(client, project, simulated):  # noqa: F811
    pid = project["id"]
    drafted = client.post(f"{API}/projects/{pid}/stacks/draft", json={"request": "Elixir Phoenix web app"})
    assert drafted.status_code == 200, drafted.text
    s = drafted.json()
    assert s["status"] == "draft" and s["key"].startswith("elixir-phoenix") and s["hello_files"] and s["test_command"]
    chosen = client.put(f"{API}/projects/{pid}/technology", json={"preset": s["key"], "make_first": False})
    assert chosen.status_code == 422 and "not built" in chosen.text  # nothing is used before it is built
    edited = client.patch(f"{API}/projects/{pid}/stacks/{s['key']}", json={"limits": "No GPU"})
    assert edited.json()["limits"] == "No GPU"
    assert client.post(f"{API}/projects/{pid}/stacks/{s['key']}/build").status_code == 200
    built = wait_stack(client, pid, s["key"])
    assert built["status"] == "ready", built["log"][-3:]
    assert any("The environment works" in line["text"] for line in built["log"])
    assert client.put(f"{API}/projects/{pid}/technology", json={"preset": s["key"]}).status_code == 200
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        first = client.get(f"{API}/projects/{pid}/technology").json()["first"]
        if first.get("status") in ("ready", "failed"):
            break
        time.sleep(0.2)
    assert first["status"] == "ready", first  # the first version, from the profile's hello-world files
    # a changed environment must be built again
    again = client.patch(f"{API}/projects/{pid}/stacks/{s['key']}", json={"dockerfile": "FROM python:3.13-slim\n"})
    assert again.json()["status"] == "draft"


def test_only_installs_get_the_network_and_only_stack_images_run():
    for argv in (["composer", "install"], ["npm", "ci"], ["pip", "install", "-r", "x"], ["python", "-m", "pip", "install", "x"],
                 ["flutter", "pub", "get"], ["go", "mod", "download"], ["bundle", "install"], ["npx", "create-vite"]):
        assert policy.is_install_command(argv), argv
    for argv in (["php", "artisan", "test"], ["npm", "test"], ["python", "-m", "unittest"], ["flutter", "test"],
                 ["go", "test", "./..."], ["npx", "jest"]):
        assert not policy.is_install_command(argv), argv
    sub = ".dev/0b1e5f9c-6a7d-4c43-9a3f-0d3c8d6f1a2b/tasks/T-1"
    with pytest.raises(policy.PolicyError, match="only commands that install"):
        executor.run_in_container(sub, ["php", "artisan", "test"], network=True, image="ai-team-stack-laravel:0123456789ab")
    with pytest.raises(policy.PolicyError, match="not allowed"):
        executor.run_in_container(sub, ["php", "-v"], image="evil/image:latest")
    with pytest.raises(policy.PolicyError, match="tag must be"):
        executor.build_image("FROM php:8.3-cli\n", "something:latest")
    spec = executor.container_spec(sub, ["composer", "install"], image="ai-team-stack-laravel:0123456789ab", volume="v",
                                   cpus=1, memory_mb=2048, pids=4096, writable=True, network=True)
    assert spec["HostConfig"]["NetworkMode"] == "bridge" and spec["HostConfig"]["CapDrop"] == ["ALL"]
