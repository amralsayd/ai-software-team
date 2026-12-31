"""What the platform uses on this machine, read and controlled by the executor (the only service with the Docker
socket; standard library only).

    report()   containers (the platform's instances and the agents' sandboxes) with their state, CPU, memory and size;
               images and volumes with their sizes and who uses them; Docker's disk totals
    act()      stop | start | restart | pause | unpause | remove a container, remove an image

Only the platform's own things can be acted on: an instance's containers (ai-team[-<name>]-api|db|executor|ollama, in
a Compose project) other than the instance this executor belongs to (it runs the website that asks), the agents'
sandboxes, and a technology's environment image (ai-team-stack-*) that no container uses. Only the platform's images and
the instances' volumes are reported; volumes (databases, workspaces) are never deleted from here.
"""
import json
import os
import re
import socket
import threading

INSTANCE_CONTAINER = re.compile(r"^ai-team(-[a-z0-9][a-z0-9-]{0,30})?-(api|db|executor|ollama)$")
SANDBOX_LABEL = "ai-software-team.sandbox"
PROJECT_LABEL = "ai-software-team.project"
INSTANCE_LABEL = "ai-software-team.instance"
COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_SERVICE = "com.docker.compose.service"
CONTAINER_ACTIONS = {"stop": ("POST", "/stop?t=20"), "start": ("POST", "/start"), "restart": ("POST", "/restart?t=20"),
                     "pause": ("POST", "/pause"), "unpause": ("POST", "/unpause"), "remove": ("DELETE", "?force=1")}
_own: dict = {}


class Refused(Exception):
    pass


def _docker(method: str, path: str, timeout: float = 30):
    from app.execution.executor import _docker as call
    return call(method, path, timeout=timeout)


def own_instance() -> str:
    """The Compose project this executor runs in (its own container's label)."""
    if "name" not in _own:
        status, body = _docker("GET", f"/containers/{socket.gethostname()}/json")
        labels = (json.loads(body).get("Config") or {}).get("Labels") or {} if status == 200 else {}
        _own["name"] = labels.get(COMPOSE_PROJECT) or os.environ.get("COMPOSE_PROJECT_NAME", "")
    return _own["name"]


def _stats(cid: str) -> dict:
    status, body = _docker("GET", f"/containers/{cid}/stats?stream=false", timeout=15)
    if status != 200:
        return {}
    s = json.loads(body)
    cpu, pre = s.get("cpu_stats") or {}, s.get("precpu_stats") or {}
    delta = (cpu.get("cpu_usage") or {}).get("total_usage", 0) - (pre.get("cpu_usage") or {}).get("total_usage", 0)
    system = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
    cpus = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
    mem = s.get("memory_stats") or {}
    used = mem.get("usage", 0) - ((mem.get("stats") or {}).get("inactive_file") or (mem.get("stats") or {}).get("cache") or 0)
    return {"cpu_percent": round(delta / system * cpus * 100, 1) if system > 0 and delta >= 0 else 0.0,
            "memory_bytes": max(used, 0), "memory_limit_bytes": mem.get("limit", 0)}


def _kind(c: dict) -> str:
    labels = c.get("Labels") or {}
    name = (c.get("Names") or ["/"])[0].lstrip("/")
    if labels.get(SANDBOX_LABEL):
        return "sandbox"
    if INSTANCE_CONTAINER.match(name) and labels.get(COMPOSE_PROJECT):
        return "instance"
    return "other"


def report() -> dict:
    status, body = _docker("GET", "/system/df", timeout=120)
    if status != 200:
        raise RuntimeError(f"Docker did not report its disk use ({status})")
    df = json.loads(body)
    status, body = _docker("GET", "/containers/json?all=1")
    listed = {c["Id"]: c for c in json.loads(body)} if status == 200 else {}
    sizes = {c["Id"]: c for c in df.get("Containers") or []}
    containers = []
    for cid, c in listed.items():
        kind = _kind(c)
        if kind == "other":
            continue
        labels = c.get("Labels") or {}
        containers.append({
            "id": cid[:12], "name": (c.get("Names") or ["/"])[0].lstrip("/"), "kind": kind, "image": c.get("Image"),
            "state": c.get("State"), "status": c.get("Status"), "created": c.get("Created"),
            "instance": labels.get(COMPOSE_PROJECT) or labels.get(INSTANCE_LABEL) or "",
            "service": labels.get(COMPOSE_SERVICE) or "", "project": labels.get(PROJECT_LABEL) or "",
            "size_bytes": (sizes.get(cid) or {}).get("SizeRw") or 0})
    running = [c for c in containers if c["state"] == "running"]
    results: dict = {}
    threads = [threading.Thread(target=lambda c=c: results.__setitem__(c["id"], _stats(c["id"])), daemon=True)
               for c in running[:40]]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    for c in containers:
        c.update(results.get(c["id"]) or {})
    used_by: dict[str, list[str]] = {}
    for c in listed.values():
        used_by.setdefault(c.get("ImageID", ""), []).append((c.get("Names") or ["/"])[0].lstrip("/"))
    instances = {c["instance"] for c in containers if c["kind"] == "instance"}
    platform_ids = {c.get("ImageID") for c in listed.values() if _kind(c) != "other"}
    images = [{"id": i["Id"].split(":")[-1][:12], "tags": i.get("RepoTags") or [], "size_bytes": i.get("Size", 0),
               "shared_bytes": i.get("SharedSize", 0), "created": i.get("Created"), "containers": i.get("Containers", 0),
               "used_by": used_by.get(i["Id"], []), "removable": _image_removable(i, used_by.get(i["Id"], []))}
              for i in df.get("Images") or []
              if i["Id"] in platform_ids or _platform_image(i.get("RepoTags") or [], instances)]
    volumes = [{"name": v["Name"], "size_bytes": (v.get("UsageData") or {}).get("Size", 0),
                "in_use": (v.get("UsageData") or {}).get("RefCount", 0),
                "instance": (v.get("Labels") or {}).get(COMPOSE_PROJECT, "")} for v in df.get("Volumes") or []
               if (v.get("Labels") or {}).get(COMPOSE_PROJECT, "") in instances]
    cache = sum(b.get("Size", 0) for b in df.get("BuildCache") or [])
    return {"own_instance": own_instance(), "containers": containers, "images": images, "volumes": volumes,
            "totals": {"images_bytes": df.get("LayersSize", 0),
                       "containers_bytes": sum(c.get("SizeRw") or 0 for c in df.get("Containers") or []),
                       "volumes_bytes": sum(v["size_bytes"] for v in volumes if v["size_bytes"] > 0),
                       "build_cache_bytes": cache}}


def _sandbox_images() -> set[str]:
    return {os.environ.get("SANDBOX_IMAGE", "python:3.12-slim"), os.environ.get("SANDBOX_NODE_IMAGE", "node:26-slim"),
            os.environ.get("SANDBOX_FLUTTER_IMAGE", "ai-team-flutter-sandbox:2"),
            *[i.strip() for i in os.environ.get("SANDBOX_EXTRA_IMAGES", "").split(",") if i.strip()]}


def _platform_image(tags: list[str], instances: set[str] = frozenset()) -> bool:
    """A technology's environment, a sandbox image, or an instance's own image (<instance>-api, -executor)."""
    return any(t.startswith("ai-team-stack-") or t in _sandbox_images()
               or any(t.startswith(f"{i}-") for i in instances) for t in tags)


def _image_removable(image: dict, users: list[str]) -> bool:
    """Only a technology's environment that no container uses: the sandbox images run the agents' commands, and an
    instance's images run the instance (the API also refuses an environment a project uses)."""
    tags = [t for t in image.get("RepoTags") or [] if t != "<none>:<none>"]
    return not users and bool(tags) and all(t.startswith("ai-team-stack-") for t in tags)


def act(kind: str, target: str, action: str) -> dict:
    if kind == "container":
        return _container(target, action)
    if kind == "image" and action == "remove":
        return _image(target)
    raise Refused(f"Unknown action {kind}/{action}")


def _container(target: str, action: str) -> dict:
    if action not in CONTAINER_ACTIONS:
        raise Refused(f"Unknown container action {action}")
    status, body = _docker("GET", f"/containers/{target}/json")
    if status != 200:
        raise Refused("No such container")
    info = json.loads(body)
    labels = (info.get("Config") or {}).get("Labels") or {}
    name = info.get("Name", "").lstrip("/")
    sandbox = bool(labels.get(SANDBOX_LABEL))
    instance = labels.get(COMPOSE_PROJECT, "")
    if not sandbox:
        if not (INSTANCE_CONTAINER.match(name) and instance):
            raise Refused(f"{name} is not one of the platform's containers")
        if instance == own_instance():
            raise Refused(f"{name} belongs to this instance, which runs this website: control it on the machine "
                          f"(docker compose, or tools/instances.sh)")
    method, suffix = CONTAINER_ACTIONS[action]
    status, body = _docker(method, f"/containers/{info['Id']}{suffix}", timeout=60)
    if status not in (200, 204, 304):
        raise RuntimeError(f"Docker refused to {action} {name}: {body.decode(errors='replace')[:300]}")
    return {"ok": True, "container": name, "action": action}


def _image(target: str) -> dict:
    status, body = _docker("GET", f"/images/{target}/json")
    if status != 200:
        raise Refused("No such image")
    info = json.loads(body)
    tags = [t for t in info.get("RepoTags") or [] if t != "<none>:<none>"]
    if not tags or not all(t.startswith("ai-team-stack-") for t in tags):
        raise Refused(f"{', '.join(tags) or 'This image'} is not a technology's environment: only those are removed here")
    status, body = _docker("DELETE", f"/images/{info['Id']}", timeout=120)
    if status == 409:
        raise Refused("A container uses this image: remove the container first")
    if status != 200:
        raise RuntimeError(f"Docker refused to remove the image: {body.decode(errors='replace')[:300]}")
    return {"ok": True, "image": tags or [info["Id"][:19]], "action": "remove"}
