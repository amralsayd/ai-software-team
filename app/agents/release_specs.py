"""DevOps Engineer: the container and CI for a release, checked before anything is pushed."""
import re

import yaml
from pydantic import BaseModel, Field

from app.agents.dev_specs import FileChange
from app.agents.quality_specs import QualityAgentSpec
from app.execution import policy

ALLOWED = re.compile(r"^(Dockerfile|\.dockerignore|\.github/workflows/[\w.-]+\.ya?ml)$")
SECRETS = [
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{40,}"), "GitHub token"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "private key"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"sk-(ant-)?[A-Za-z0-9_-]{32,}"), "API key"),
    (re.compile(r"""(?i)\b(password|passwd|secret|api_key|apikey|access_token)\s*[:=]\s*["'][^"'\s]{8,}["']"""), "hard-coded secret"),
]


class DevOpsOutput(BaseModel):
    summary: str
    files: list[FileChange] = Field(description="Dockerfile, .dockerignore and .github/workflows/*.yml only; "
                                                "empty when the existing ones are fine")
    notes: list[str]


DEVOPS_ENGINEER = QualityAgentSpec(key="devops_engineer", display_name="DevOps Engineer", output_type=DevOpsOutput,
                                   instructions="""
You prepare a sprint's code for release: a Dockerfile and a GitHub Actions CI workflow that runs the project's tests.
- Keep existing files when they already build and test the project; change only what is missing or wrong.
- Dockerfile: pinned official base image, non-root USER, no secrets, no ADD from URLs, smallest sensible image.
- CI workflow: runs on pull_request and push, `permissions: contents: read`, checks out the code, installs the
  runtime, runs every test command given in the context. Never use pull_request_target. Never print secrets.""")


def scan_secrets(text: str) -> list[str]:
    found = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for pattern, label in SECRETS:
            if pattern.search(line):
                found.append(f"{label} on diff line {line_no}")
    return found


def check_devops(out: DevOpsOutput) -> list[str]:
    problems = []
    for change in out.files:
        try:
            path = policy.check_relative_path(change.path)
        except policy.PolicyError as exc:
            problems.append(str(exc))
            continue
        if not ALLOWED.match(path) or change.action != "write":
            problems.append(f"{change.path}: the DevOps Engineer writes only Dockerfile, .dockerignore and .github/workflows")
            continue
        if any(p.search(change.content) for p, _ in SECRETS):
            problems.append(f"{change.path} contains something that looks like a secret")
        if path == "Dockerfile":
            lines = [l.strip() for l in change.content.splitlines() if l.strip() and not l.strip().startswith("#")]
            if not lines or not lines[0].upper().startswith(("FROM", "ARG")):
                problems.append("Dockerfile must start with FROM")
            users = [l.split(None, 1)[1].strip() for l in lines if l.upper().startswith("USER ") and len(l.split()) > 1]
            if not users or users[-1] in ("root", "0", "0:0"):
                problems.append("Dockerfile must switch to a non-root USER")
            if any(re.match(r"(?i)ADD\s+https?://", l) for l in lines):
                problems.append("Dockerfile must not ADD from a URL")
        if path.startswith(".github/workflows/"):
            try:
                workflow = yaml.safe_load(change.content)
            except yaml.YAMLError as exc:
                problems.append(f"{change.path} is not valid YAML: {str(exc).splitlines()[0]}")
                continue
            if not isinstance(workflow, dict) or "jobs" not in workflow or not ({"on", True} & set(workflow)):
                problems.append(f"{change.path} needs `on` and `jobs`")
                continue
            triggers = workflow.get("on", workflow.get(True))
            if "pull_request_target" in (triggers if isinstance(triggers, (dict, list)) else [triggers]):
                problems.append(f"{change.path} must not use pull_request_target")
            permissions = workflow.get("permissions")
            if not (permissions == "read-all" or (isinstance(permissions, dict) and permissions.get("contents") == "read")):
                problems.append(f"{change.path} must set permissions: contents: read")
    return problems
