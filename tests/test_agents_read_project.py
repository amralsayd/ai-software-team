"""Code agents on Claude Code read the project folder with read-only tools: the bridge accepts only a folder inside the
project files folder and gives Read, Glob and Grep and nothing else; other calls keep an empty folder and no tools."""
import json

import httpx
import pytest

from app.bridge import agent_bridge as bridge


def test_the_bridge_reads_only_inside_the_project_files_folder(tmp_path, monkeypatch):
    root = tmp_path / "project-files"
    (root / "shop" / "source").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (root / "escape").symlink_to(tmp_path / "elsewhere")
    monkeypatch.setenv("AGENT_BRIDGE_PROJECTS_ROOT", str(root))
    assert bridge.read_folder({"agent": "claude", "read_folder": str(root / "shop")}) == str((root / "shop").resolve())
    assert bridge.read_folder({"agent": "gemini", "read_folder": str(root / "shop")}) is None  # Claude Code only
    assert bridge.read_folder({"agent": "claude"}) is None
    for bad in (str(root), str(tmp_path / "elsewhere"), str(root / "escape"), str(root / "shop" / ".." / ".."),
                str(root / "missing")):
        with pytest.raises(bridge.BridgeError):
            bridge.read_folder({"agent": "claude", "read_folder": bad})
    monkeypatch.delenv("AGENT_BRIDGE_PROJECTS_ROOT")
    with pytest.raises(bridge.BridgeError):
        bridge.read_folder({"agent": "claude", "read_folder": str(root / "shop")})


def test_read_only_tools_only_when_reading():
    reading, _, _ = bridge._claude({"agent": "claude", "read_folder": "/x", "system": "s", "prompt": "p"}, "/x")
    tools = reading[reading.index("--tools") + 1]
    assert tools == "Read,Glob,Grep" and reading[reading.index("--allowedTools") + 1] == "Read(./**),Glob(./**),Grep(./**)"
    denied = reading[reading.index("--disallowedTools") + 1]
    assert "Read(**/.env)" in denied and "Grep(**/.git/**)" in denied
    assert not any(t in tools for t in ("Edit", "Write", "Bash", "WebFetch"))
    plain, _, _ = bridge._claude({"agent": "claude", "system": "s", "prompt": "p"}, "/tmp/empty")
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain


def test_the_platform_sends_the_folder_only_to_claude_code(monkeypatch):
    from pydantic import BaseModel
    from app.core.config import settings
    from app.llm import agent_cli_provider, reading
    seen = []

    class Out(BaseModel):
        answer: str

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body.get("read_folder"))
        return httpx.Response(200, json={"structured_output": {"answer": "ok"}, "text": "", "usage": {},
                                         "execution": {}, "duration_ms": 1})
    monkeypatch.setattr(settings, "agent_bridge_token", "t" * 30)
    agent_cli_provider.set_transport(httpx.MockTransport(handler))
    try:
        with reading.project_folder("/host/project-files/shop"):
            for choice in ("claude:haiku", "gemini"):
                try:
                    agent_cli_provider.AgentCliProvider(choice).generate(system="s", user="u", output_type=Out)
                except Exception:  # noqa: BLE001  (only the request body matters here)
                    pass
        try:  # outside the block: no folder
            agent_cli_provider.AgentCliProvider("claude").generate(system="s", user="u", output_type=Out)
        except Exception:  # noqa: BLE001
            pass
    finally:
        agent_cli_provider.set_transport(None)
    assert seen[0] == "/host/project-files/shop" and seen[1] is None and seen[-1] is None
