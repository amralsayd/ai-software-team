"""Run an agent's command against its task worktree.

ProcessSandbox runs inside the API container (resource limits, no shell, a clean environment). It is meant
for simulated agents on platform-created repositories only: the service refuses it for real models and for
imported code. DockerSandbox sends the command to the executor service, which runs it in an isolated
container without network (see app/execution/executor.py).
"""
import json
import resource
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from app.core.config import settings
from app.execution import policy
from app.execution.repo import TaskWorkspace


@dataclass
class CommandResult:
    argv: list[str]
    exit_code: int
    output: str
    duration_ms: int
    timed_out: bool = False

    def as_log(self) -> dict:
        return {"argv": self.argv, "exit_code": self.exit_code, "duration_ms": self.duration_ms,
                "timed_out": self.timed_out, "output": policy.tail(self.output, 4000)}


def _limits(timeout: int):
    def apply():
        resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout))
        resource.setrlimit(resource.RLIMIT_AS, (1024 ** 3, 1024 ** 3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 ** 2, 50 * 1024 ** 2))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


class ProcessSandbox:
    name = "process"

    def run(self, ws: TaskWorkspace, argv: list[str], timeout: int | None = None, build: bool = False,
            image: str | None = None, network: bool = False, writable: bool | None = None,
            memory_mb: int | None = None) -> CommandResult:
        policy.check_command(argv)
        argv = policy.with_test_timeout(policy.fit_test_command(argv, ws.root), settings.test_timeout_seconds)
        limit = timeout or settings.sandbox_timeout_seconds
        started = time.monotonic()
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(ws.root), "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", "CI": "1"}
        try:
            done = subprocess.run(argv, cwd=ws.root, env=env, capture_output=True, text=True, timeout=limit,
                                  preexec_fn=_limits(limit), start_new_session=True, stdin=subprocess.DEVNULL)
            return CommandResult(argv, done.returncode, policy.tail(done.stdout + done.stderr),
                                 int((time.monotonic() - started) * 1000))
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return CommandResult(argv, -1, output + f"\n[stopped: the command ran longer than {limit} s]",
                                 int((time.monotonic() - started) * 1000), timed_out=True)
        except FileNotFoundError:
            return CommandResult(argv, 127, f"{argv[0]}: not installed in the sandbox", 0)


class DockerSandbox:
    name = "docker"

    def run(self, ws: TaskWorkspace, argv: list[str], timeout: int | None = None, image: str | None = None,
            build: bool = False, network: bool = False, writable: bool | None = None,
            memory_mb: int | None = None) -> CommandResult:
        policy.check_command(argv)
        argv = policy.with_test_timeout(policy.fit_test_command(argv, ws.root), settings.test_timeout_seconds)
        if not settings.executor_token:
            raise RuntimeError("EXECUTION_BACKEND=docker needs EXECUTOR_TOKEN and the executor service")
        if argv[0] in policy.FLUTTER_PROGRAMS and not timeout:  # Flutter's first start in a container is slow
            timeout = max(settings.sandbox_timeout_seconds, 900)
        body = json.dumps({**ws.mount(), "argv": argv, "timeout": timeout or settings.sandbox_timeout_seconds,
                           "image": image, "build": build, "network": network, "writable": writable,
                           "memory_mb": memory_mb})
        request = urllib.request.Request(settings.executor_url.rstrip("/") + "/run", data=body.encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {settings.executor_token}"})
        try:
            # (Flutter and Dart resolve their packages first: two commands)
            with urllib.request.urlopen(request, timeout=2 * (timeout or settings.sandbox_timeout_seconds) + 60) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise RuntimeError(f"The executor refused the command ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"The executor service is not reachable at {settings.executor_url}") from exc
        return CommandResult(argv, data["exit_code"], data["output"], data["duration_ms"], data.get("timed_out", False))


def current():
    return DockerSandbox() if settings.execution_backend == "docker" else ProcessSandbox()
