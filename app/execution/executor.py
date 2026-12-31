"""The executor service: runs an agent's command in a throwaway Docker container.

It is the only component that talks to the Docker socket, and it only ever starts one kind of container:
the task's worktree mounted at /workspace (and nothing else of the workspace volume), no network, no
capabilities, a read-only root filesystem, CPU, memory, process and time limits, an unprivileged user.

Run with:  python -m app.execution.executor   (standard library only; see docker-compose.executor.yml)
Environment: EXECUTOR_TOKEN (required), SANDBOX_IMAGE, SANDBOX_NODE_IMAGE (node, npm, npx, pnpm, yarn),
SANDBOX_FLUTTER_IMAGE (flutter, dart; docker/flutter-sandbox), SANDBOX_BUILD_MEMORY_MB, SANDBOX_BUILD_CPUS, SANDBOX_EXTRA_IMAGES (e.g. a Playwright image for UX
screenshots), SANDBOX_WORKSPACE_VOLUME, SANDBOX_CPUS,
SANDBOX_MEMORY_MB, SANDBOX_PIDS, SANDBOX_TIMEOUT_SECONDS, DOCKER_SOCKET, EXECUTOR_PORT.
"""
import hmac
import http.client
import json
import os
import re
import socket
import struct
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.execution import policy

DOCKER_SOCKET = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _docker(method: str, path: str, body: dict | None = None, timeout: float = 30) -> tuple[int, bytes]:
    conn = _UnixConnection(DOCKER_SOCKET, timeout)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=payload, headers={"Content-Type": "application/json"} if payload else {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _demux(raw: bytes) -> str:
    """Docker log stream without a TTY: 8-byte frame headers (stream, 0, 0, 0, size)."""
    out, i = [], 0
    while i + 8 <= len(raw):
        size = struct.unpack(">I", raw[i + 4:i + 8])[0]
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode("utf-8", "replace")


def container_spec(subpath: str, argv: list[str], *, image: str, volume: str, cpus: float, memory_mb: int,
                   pids: int, host_path: str | None = None, writable: bool = False, network: bool = False) -> dict:
    """writable: an image whose tools write caches and lock files in their own folders (Flutter, Gradle): its root
    filesystem is writable and its own HOME is kept. Still no network and no capabilities, and the container is
    thrown away after the command."""
    mount = ({"Type": "bind", "Source": host_path, "Target": "/workspace", "ReadOnly": False} if host_path else
             {"Type": "volume", "Source": volume, "Target": "/workspace", "ReadOnly": False,
              "VolumeOptions": {"Subpath": subpath, "NoCopy": True}})  # (never copy the image's files in, nor its owner)
    return {
        "Image": image, "Cmd": argv, "WorkingDir": "/workspace", "User": "10001:10001",
        "Env": [*([] if writable else ["HOME=/tmp"]), "LANG=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1", "CI=1"],
        "NetworkDisabled": not network, "AttachStdout": False, "AttachStderr": False, "Tty": False,
        "Labels": _labels(subpath, host_path),
        "HostConfig": {
            "NetworkMode": "bridge" if network else "none", "NanoCpus": int(cpus * 1e9), "Memory": memory_mb * 1024 * 1024,
            "MemorySwap": memory_mb * 1024 * 1024, "PidsLimit": pids, "ReadonlyRootfs": not writable,
            "Tmpfs": {"/tmp": "rw,size=1g" if writable else "rw,size=256m"}, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"],
            "Privileged": False,
            "Mounts": [mount],
        },
    }


PROJECT_ID = re.compile(r"\.dev/([0-9a-f-]{36})/")


def _labels(subpath: str, host_path: str | None) -> dict:
    """Which project and instance a sandbox works for (the resources page counts it with them)."""
    from app.execution import resources
    labels = {"ai-software-team.sandbox": "1"}
    match = PROJECT_ID.match(subpath or "")
    if match:
        labels[resources.PROJECT_LABEL] = match.group(1)
    elif host_path:  # the direct mode: <project files>/<project folder>/.worktrees/...
        labels[resources.PROJECT_LABEL] = "folder:" + host_path.rstrip("/").split("/.worktrees/")[0].rsplit("/", 1)[-1]
    try:
        labels[resources.INSTANCE_LABEL] = resources.own_instance()
    except Exception:  # noqa: BLE001  (a label only)
        pass
    return labels


STACK_IMAGE = re.compile(r"^ai-team-stack-[a-z0-9-]{2,40}:[a-f0-9]{12}$")


def _allowed_image(image: str) -> bool:
    known = {os.environ.get("SANDBOX_IMAGE", "python:3.12-slim"), os.environ.get("SANDBOX_NODE_IMAGE", "node:26-slim"),
             os.environ.get("SANDBOX_FLUTTER_IMAGE", "ai-team-flutter-sandbox:2")}
    extra = {i.strip() for i in os.environ.get("SANDBOX_EXTRA_IMAGES", "").split(",") if i.strip()}
    return image in known or image in extra or bool(STACK_IMAGE.match(image))


def run_in_container(subpath: str, argv: list[str], timeout: int | None = None, image: str | None = None,
                     host_path: str | None = None, build: bool = False, network: bool = False,
                     writable: bool | None = None, memory_mb: int | None = None) -> dict:
    """One command; for Flutter and Dart, the project's packages are resolved from the image's offline cache first.
    build: a version being built into an app (more memory, processes and time)."""
    if host_path:  # the direct work mode: the task's worktree in the project files folder
        policy.check_host_worktree(host_path, os.environ.get("SANDBOX_PROJECT_FILES_HOST_PATH", ""))
    else:
        policy.check_task_subpath(subpath)
    policy.check_command(argv)
    if image and not _allowed_image(image):
        raise policy.PolicyError(f"Image {image} is not allowed (a stack's own image, or SANDBOX_EXTRA_IMAGES)")
    if network and not policy.is_install_command(argv):
        raise policy.PolicyError(f"{' '.join(argv[:3])}: only commands that install dependencies may use the network")
    if network or (image and STACK_IMAGE.match(image)):  # (a stack's own commands: as given, no Flutter special case)
        return _run_one(subpath, argv, timeout, image, host_path, build, network, writable, memory_mb)
    before, argv = policy.with_offline_packages(argv)
    outputs, started = [], time.monotonic()
    for first in before:
        done = _run_one(subpath, first, timeout, image, host_path, build)
        outputs.append(f"$ {' '.join(first)}\n{done['output']}")
        if done["exit_code"] != 0:
            return {**done, "output": policy.tail("\n".join(outputs)),
                    "duration_ms": int((time.monotonic() - started) * 1000)}
    done = _run_one(subpath, argv, timeout, image, host_path, build)
    if not before:
        return done
    return {**done, "output": policy.tail("\n".join([*outputs, f"$ {' '.join(argv)}", done["output"]])),
            "duration_ms": int((time.monotonic() - started) * 1000)}


def _run_one(subpath: str, argv: list[str], timeout: int | None, image: str | None, host_path: str | None,
             build: bool, network: bool = False, writable: bool | None = None, memory_mb: int | None = None) -> dict:
    flutter_image = os.environ.get("SANDBOX_FLUTTER_IMAGE", "ai-team-flutter-sandbox:2")
    image = image or policy.sandbox_image(argv, os.environ.get("SANDBOX_IMAGE", "python:3.12-slim"),
                                          os.environ.get("SANDBOX_NODE_IMAGE", "node:26-slim"), flutter_image)
    ceiling = 3600 if build else 1800
    limit = min(int(timeout or 0) or int(os.environ.get("SANDBOX_TIMEOUT_SECONDS", "300")), ceiling)
    memory = int(os.environ.get("SANDBOX_BUILD_MEMORY_MB", "4096")) if build else int(os.environ.get("SANDBOX_MEMORY_MB", "1024"))
    if image == flutter_image:  # Flutter and Gradle start many processes and need memory even to test
        memory = max(memory, int(os.environ.get("SANDBOX_FLUTTER_MEMORY_MB", "3072")))
    stack_image = bool(STACK_IMAGE.match(image or ""))
    if stack_image and memory_mb:
        memory = max(memory, min(int(memory_mb), 8192))
    spec = container_spec(subpath, argv, image=image,
                          volume=os.environ.get("SANDBOX_WORKSPACE_VOLUME", "ai-software-team_project_workspaces"),
                          cpus=float(os.environ.get("SANDBOX_BUILD_CPUS" if build else "SANDBOX_CPUS", "2" if build else "1")),
                          memory_mb=memory,
                          pids=int(os.environ.get("SANDBOX_PIDS", "256")) if image != flutter_image and not stack_image else 4096,
                          host_path=host_path, writable=image == flutter_image or (stack_image and writable is not False),
                          network=network)
    status, body = _docker("POST", "/containers/create", spec)
    if status != 201:
        detail = body.decode(errors="replace")[:300]
        if status == 404 and "image" in detail.lower():
            raise RuntimeError(f"The sandbox image {image} is not on this machine: build or pull it first "
                               f"(Flutter: docker build -t {image} docker/flutter-sandbox). {detail}")
        raise RuntimeError(f"Docker could not create the sandbox: {detail}")
    cid = json.loads(body)["Id"]
    started = time.monotonic()
    timed_out = False
    try:
        status, body = _docker("POST", f"/containers/{cid}/start")
        if status not in (204, 304):
            raise RuntimeError(f"Docker could not start the sandbox: {body.decode(errors='replace')[:300]}")
        try:
            _, body = _docker("POST", f"/containers/{cid}/wait", timeout=limit)
            exit_code = json.loads(body).get("StatusCode", -1)
        except (TimeoutError, socket.timeout):
            timed_out = True
            _docker("POST", f"/containers/{cid}/kill")
            exit_code = -1
        _, logs = _docker("GET", f"/containers/{cid}/logs?" + urllib.parse.urlencode({"stdout": 1, "stderr": 1}))
        output = _demux(logs)
    finally:
        _docker("DELETE", f"/containers/{cid}?force=1")
    if timed_out:
        output += f"\n[stopped: the command ran longer than {limit} s]"
    return {"exit_code": exit_code, "output": policy.tail(output), "duration_ms": int((time.monotonic() - started) * 1000),
            "timed_out": timed_out}


def build_image(dockerfile: str, tag: str) -> dict:
    """Build a stack profile's sandbox image (approved by the owner). Only tags ai-team-stack-<key>:<12 hex>."""
    import io
    import tarfile
    if not STACK_IMAGE.match(tag):
        raise policy.PolicyError("The image tag must be ai-team-stack-<key>:<12 hex digits>")
    if not dockerfile.strip() or len(dockerfile) > 100_000:
        raise policy.PolicyError("A Dockerfile of at most 100 KB is needed")
    data = dockerfile.encode()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        info = tarfile.TarInfo("Dockerfile")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    conn = _UnixConnection(DOCKER_SOCKET, 3600)
    out, error = [], None
    try:
        conn.request("POST", "/build?" + urllib.parse.urlencode({"t": tag, "rm": 1, "forcerm": 1, "pull": 1}),
                     body=archive.getvalue(), headers={"Content-Type": "application/x-tar"})
        response = conn.getresponse()
        for raw in response.read().decode("utf-8", "replace").splitlines():
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if item.get("stream"):
                out.append(item["stream"])
            if item.get("error"):
                error = item["error"]
    finally:
        conn.close()
    text = "".join(out)
    return {"ok": error is None, "error": error, "output": policy.tail(text, 20_000)}


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status: int, data: dict) -> None:
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        self._reply(200 if self.path == "/health" else 404, {"status": "ok"} if self.path == "/health" else {})

    def do_POST(self):  # noqa: N802
        token = os.environ.get("EXECUTOR_TOKEN", "")
        given = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not token or not hmac.compare_digest(given.encode(), token.encode()):
            return self._reply(401, {"error": "unauthorized"})
        if self.path not in ("/run", "/build", "/resources", "/resources/action"):
            return self._reply(404, {"error": "not found"})
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 100_000)
            request = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/resources":
                from app.execution import resources
                return self._reply(200, resources.report())
            if self.path == "/resources/action":
                from app.execution import resources
                try:
                    return self._reply(200, resources.act(str(request.get("kind", "")), str(request.get("target", "")),
                                                          str(request.get("action", ""))))
                except resources.Refused as exc:
                    return self._reply(422, {"error": str(exc)})
            if self.path == "/build":
                return self._reply(200, build_image(str(request.get("dockerfile") or ""), str(request.get("tag") or "")))
            result = run_in_container(request.get("subpath", ""), request.get("argv"), request.get("timeout"),
                                      request.get("image"), request.get("host_path"), bool(request.get("build")),
                                      bool(request.get("network")), request.get("writable"), request.get("memory_mb"))
            self._reply(200, result)
        except policy.PolicyError as exc:
            self._reply(422, {"error": str(exc)})
        except Exception as exc:  # report, never crash the server
            self._reply(500, {"error": str(exc)[:500]})

    def log_message(self, fmt, *args):  # one line per request, no bodies
        print(f"executor {self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    if len(os.environ.get("EXECUTOR_TOKEN", "")) < 24:
        raise SystemExit("Set EXECUTOR_TOKEN (at least 24 characters) for the executor service")
    port = int(os.environ.get("EXECUTOR_PORT", "8090"))
    print(f"executor listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
