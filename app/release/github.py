"""Where a release goes: GitHub (REST API + git push with a stored token), or a local simulated remote.

Both expose the same operations. Pushes go only to the release branch (ai-team/sp-n), never to the base branch;
merging happens only through the pull-request merge API, after a person approves it and the checks are green.
"""
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.execution import repo as repos

API_URL = "https://api.github.com"
PROTECTED = {"main", "master", "develop", "production", "release"}
_override = None  # tests: a callable (release, token) -> remote


class GitHubError(RuntimeError):
    pass


def parse_repository(url: str) -> str:
    """https://github.com/owner/name(.git) -> owner/name"""
    parsed = urlparse((url or "").strip())
    parts = [p for p in parsed.path.strip("/").removesuffix(".git").split("/") if p]
    if parsed.scheme != "https" or parsed.hostname != "github.com" or len(parts) != 2:
        raise GitHubError("Use an HTTPS GitHub repository URL: https://github.com/<owner>/<repository>")
    return "/".join(parts)


def check_head_branch(head: str, base: str) -> None:
    if head == base or head in PROTECTED or not head.startswith("ai-team/"):
        raise GitHubError(f"Refusing to push to {head}: releases go to an ai-team/ branch, never to {base}")


def set_override(factory) -> None:
    global _override
    _override = factory


class GitHubRemote:
    mode = "github"

    def __init__(self, repository: str, token: str, transport: httpx.BaseTransport | None = None,
                 git_url: str | None = None):
        self.repository = repository
        self._token = token
        self.git_url = git_url or f"https://github.com/{repository}.git"
        self._client = httpx.Client(base_url=API_URL, transport=transport, timeout=30, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ai-software-team"})

    def _call(self, method: str, path: str, **kwargs) -> dict | list:
        response = self._client.request(method, path, **kwargs)
        if response.status_code >= 400:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = response.text[:200]
            raise GitHubError(f"GitHub {method} {path} failed ({response.status_code}): {message}")
        return response.json() if response.content else {}

    def default_branch(self) -> str:
        return self._call("GET", f"/repos/{self.repository}")["default_branch"]

    def push(self, repo_path: Path, local_branch: str, head: str, base: str) -> str:
        check_head_branch(head, base)
        from app.services.credentials import git_auth_env
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(repo_path), "GIT_TERMINAL_PROMPT": "0",
               "GIT_CONFIG_NOSYSTEM": "1"}
        if self.git_url.startswith("https://github.com/"):
            env.update(git_auth_env("github.com", self._token))  # the token never appears in argv or the URL
        result = subprocess.run(["git", "push", self.git_url, f"refs/heads/{local_branch}:refs/heads/{head}"],
                                cwd=repo_path, capture_output=True, text=True, timeout=300, env=env)
        if result.returncode != 0:
            raise GitHubError("git push failed: " + (result.stderr or result.stdout).strip().replace(self._token, "***")[-500:])
        return repos.git(["rev-parse", f"refs/heads/{local_branch}"], repo_path)

    def open_pull(self, head: str, base: str, title: str, body: str) -> dict:
        existing = self._call("GET", f"/repos/{self.repository}/pulls",
                              params={"head": f"{self.repository.split('/')[0]}:{head}", "state": "open"})
        if existing:
            pull = self._call("PATCH", f"/repos/{self.repository}/pulls/{existing[0]['number']}", json={"body": body})
        else:
            pull = self._call("POST", f"/repos/{self.repository}/pulls",
                              json={"title": title, "head": head, "base": base, "body": body, "draft": False})
        return {"number": pull["number"], "url": pull["html_url"]}

    def create_issue(self, title: str, body: str) -> dict:
        issue = self._call("POST", f"/repos/{self.repository}/issues", json={"title": title, "body": body})
        return {"number": issue["number"], "url": issue["html_url"]}

    def checks(self, sha: str) -> list[dict]:
        runs = self._call("GET", f"/repos/{self.repository}/commits/{sha}/check-runs")
        items = [{"name": r["name"], "status": r["status"], "conclusion": r.get("conclusion"), "url": r.get("html_url")}
                 for r in runs.get("check_runs", [])]
        status = self._call("GET", f"/repos/{self.repository}/commits/{sha}/status")
        for s in status.get("statuses", []):
            done = s["state"] != "pending"
            items.append({"name": s["context"], "status": "completed" if done else "in_progress",
                          "conclusion": {"success": "success", "failure": "failure", "error": "failure"}.get(s["state"]),
                          "url": s.get("target_url")})
        return items

    def merge(self, number: int, sha: str, title: str) -> str:
        result = self._call("PUT", f"/repos/{self.repository}/pulls/{number}/merge",
                            json={"sha": sha, "merge_method": "merge", "commit_title": title})
        if not result.get("merged"):
            raise GitHubError(result.get("message") or "GitHub did not merge the pull request")
        return result["sha"]


class LocalRemote:
    """Simulation: the development repository plays GitHub. Nothing leaves the machine."""
    mode = "simulation"

    def __init__(self, repo_path: Path, base: str, ci_passed: bool):
        self.repo_path = repo_path
        self.base = base
        self.ci_passed = ci_passed
        self.repository = "local/simulated"

    def default_branch(self) -> str:
        return self.base

    def push(self, repo_path: Path, local_branch: str, head: str, base: str) -> str:
        check_head_branch(head, base)
        repos.git(["branch", "-f", head, local_branch], repo_path)
        return repos.git(["rev-parse", head], repo_path)

    def open_pull(self, head: str, base: str, title: str, body: str) -> dict:
        return {"number": 1, "url": f"local://{head}"}

    def create_issue(self, title: str, body: str) -> dict:
        return {"number": 0, "url": ""}

    def checks(self, sha: str) -> list[dict]:
        return [{"name": "ci (simulated: the release's local checks)", "status": "completed",
                 "conclusion": "success" if self.ci_passed else "failure", "url": None}]

    def merge(self, number: int, sha: str, title: str) -> str:
        head = repos.git(["branch", "--points-at", sha, "--format=%(refname:short)"], self.repo_path).splitlines()
        target = next((h for h in head if h.startswith("ai-team/")), sha)
        repos.git(["merge", "--no-ff", "--quiet", "-m", title, target], self.repo_path)  # the repo has base checked out
        return repos.git(["rev-parse", "HEAD"], self.repo_path)
