"""Non-interactive agents: the bridge with fake CLIs, and the platform provider with a mocked bridge (no subscription used)."""
import json
import os
import stat
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import httpx
import pytest

from app.bridge import agent_bridge
from app.core.config import settings
from app.llm import agent_cli_provider, catalog
from app.llm.simulation import BUILDERS
from tests.test_analysis import wait_for_run

API = "/api/v1"
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "w") as log:
    json.dump({"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(), "files": os.listdir(".")}, log)
if os.environ.get("FAKE_MODE") == "error":
    print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "boom"}))
    sys.exit(1)
if os.environ.get("FAKE_MODE") == "gave_up":
    print(json.dumps({"type": "result", "subtype": "error_max_structured_output_retries", "is_error": True,
                      "result": "Sure: {\"priority\": \"low\", \"reason\": \"text\"}", "usage": {}}))
    sys.exit(1)
if os.environ.get("FAKE_MODE") == "sleep":
    import time; time.sleep(5)
def event(e):
    print(json.dumps({"type": "stream_event", "event": e}), flush=True)
print(json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5"}))
event({"type": "content_block_start", "content_block": {"type": "thinking", "thinking": ""}})
event({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "The bug blocks every user\nso it is high."}})
event({"type": "content_block_stop"})
event({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "StructuredOutput", "input": {}}})
event({"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{\"priority\": \"high\", "}})
event({"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "\"ref\": \"S-12\", " + "\"x\": 1, " * 600}})
event({"type": "content_block_stop"})
if os.environ.get("FAKE_MODE") == "long":  # a long answer: far more than 2 MB of stream before the result
    event({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "StructuredOutput", "input": {}}})
    for i in range(12000):
        event({"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "<div class=\\\"card\\\">" + "x" * 200}})
    event({"type": "content_block_stop"})
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "{}",
                  "structured_output": {"priority": "high", "reason": "fake"}, "session_id": "s-1",
                  "usage": {"input_tokens": 3, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 0,
                            "output_tokens": 40}, "total_cost_usd": 0.01, "duration_ms": 1234,
                  # Claude Code lists its small background model too, sometimes first
                  "modelUsage": {"claude-haiku-4-5": {"inputTokens": 500, "outputTokens": 20},
                                 "claude-opus-5": {"inputTokens": 103, "outputTokens": 40}}}))
'''
FAKE_GEMINI = r'''#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "w") as log:
    json.dump({"argv": sys.argv[1:], "stdin": stdin}, log)
print(json.dumps({"response": "Here you go:\n```json\n{\"priority\": \"low\", \"reason\": \"g\"}\n```",
                  "stats": {"models": {"gemini": {"tokens": {"prompt": 50, "candidates": 7}}}}}))
'''
FAKE_CURSOR = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LOG"], "w") as log:
    json.dump({"argv": sys.argv[1:], "task": open("TASK.md").read()}, log)
print(json.dumps({"type": "result", "result": "{\"priority\": \"medium\", \"reason\": \"c\"}", "duration_ms": 9}))
'''
SCHEMA = {"type": "object", "properties": {"priority": {"type": "string"}, "reason": {"type": "string"}},
          "required": ["priority", "reason"], "additionalProperties": False}


@pytest.fixture()
def fake_clis(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("claude", FAKE_CLAUDE), ("gemini", FAKE_GEMINI), ("cursor-agent", FAKE_CURSOR)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.json"))
    agent_bridge._versions.clear()
    return tmp_path


def log(tmp):
    return json.loads((tmp / "log.json").read_text())


def test_claude_preset_is_safe_and_structured(fake_clis):
    result = agent_bridge.run({"agent": "claude", "model": "sonnet", "system": "You classify bugs.",
                               "prompt": "Login is down", "schema": SCHEMA})
    assert result["structured"] == {"priority": "high", "reason": "fake"} and result["label"] == "Claude Code"
    assert result["input_tokens"] == 103 and result["output_tokens"] == 40 and result["cost_usd"] == 0.01
    assert result["model"] == "claude-opus-5" and result["duration_ms"] == 1234
    call = log(fake_clis)
    argv = call["argv"]
    assert argv[:9] == ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages", "--tools", "",
                        "--no-session-persistence", "--strict-mcp-config"]
    assert argv[argv.index("--system-prompt") + 1] == "You classify bugs."
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA and argv[-2:] == ["--model", "sonnet"]
    assert call["stdin"] == "Login is down"  # the context never goes on the command line
    assert call["files"] == [] and "agent-bridge-" in call["cwd"] and not os.path.exists(call["cwd"])  # empty, removed
    assert "--dangerously-skip-permissions" not in argv


def test_gemini_and_cursor_answers_are_extracted(fake_clis):
    gemini = agent_bridge.run({"agent": "gemini", "system": "S", "prompt": "P", "schema": SCHEMA})
    assert gemini["structured"] == {"priority": "low", "reason": "g"} and gemini["input_tokens"] == 50
    call = log(fake_clis)
    assert call["stdin"].startswith("S\n\nP") and '"priority"' in call["stdin"] and "-o" in call["argv"]
    cursor = agent_bridge.run({"agent": "cursor", "system": "S", "prompt": "P", "schema": SCHEMA})
    assert cursor["structured"] == {"priority": "medium", "reason": "c"}
    call = log(fake_clis)
    assert "JSON Schema" in call["task"] and call["argv"][-1] == agent_bridge.FILE_INSTRUCTION


def test_bridge_refuses_unknown_agents_bad_models_errors_and_slow_calls(fake_clis, monkeypatch):
    for req, message in (({"agent": "bash"}, "Unknown agent"), ({"agent": "claude", "model": "x; rm -rf /"}, "Invalid model")):
        with pytest.raises(agent_bridge.BridgeError, match=message):
            agent_bridge.run(req)
    monkeypatch.setenv("FAKE_MODE", "error")
    with pytest.raises(agent_bridge.BridgeError, match="Claude Code reported an error: boom"):
        agent_bridge.run({"agent": "claude", "prompt": "x"})
    monkeypatch.setenv("FAKE_MODE", "gave_up")  # its own retries ran out: the text answer still comes back
    result = agent_bridge.run({"agent": "claude", "prompt": "x"})
    monkeypatch.setenv("FAKE_MODE", "long")
    seen = []
    long_answer = agent_bridge.run({"agent": "claude", "prompt": "x"}, on_event=lambda s, t: seen.append(t))
    assert long_answer["structured"] == {"priority": "high", "reason": "fake"}  # the result after > 2 MB of stream
    assert any(t.startswith("answer written: ") for t in seen)
    assert result["structured"] == {"priority": "low", "reason": "text"} and result["note"]
    monkeypatch.setenv("FAKE_MODE", "sleep")
    with pytest.raises(agent_bridge.BridgeError, match="longer than 1 s"):
        agent_bridge.run({"agent": "claude", "prompt": "x", "timeout": 1})
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    agent_bridge._versions.clear()
    with pytest.raises(agent_bridge.BridgeError, match="not installed"):
        agent_bridge.run({"agent": "claude", "prompt": "x"})
    assert agent_bridge.extract_json("no json here") is None


def test_http_service_needs_the_token(fake_clis, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_TOKEN", "t" * 32)
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent_bridge.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, token=None, body=None):
        request = urllib.request.Request(base + path, data=json.dumps(body).encode() if body else None,
                                         headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    try:
        assert call("/health")[0] == 401 and call("/health", "wrong")[0] == 401
        code, data = call("/health", "t" * 32)
        assert code == 200 and data["agents"]["claude"]["installed"] and data["agents"]["claude"]["tools_off"]
        assert call("/run", "t" * 32, {"agent": "nope"}) == (422, {"error": "Unknown agent 'nope'; known: claude, gemini, cursor"})
        code, data = call("/run", "t" * 32, {"agent": "claude", "prompt": "x", "schema": SCHEMA})
        assert code == 200 and data["structured"]["priority"] == "high"
        ran = data["execution"]  # where and how it ran, with the long arguments shortened
        assert ran["command"][:2] == ["claude", "-p"] and ran["exit_code"] == 0 and ran["cwd"].startswith("/tmp")
        assert any(a.startswith("<JSON schema: ") for a in ran["command"]) and ran["stdin"] == "the prompt, 1 characters"
        assert not os.path.exists(ran["cwd"])  # the temporary folder is removed after the call
        # the streaming endpoint: the command line, the agent's terminal output, heartbeats, then the result
        request = urllib.request.Request(base + "/run-stream", data=json.dumps(
            {"agent": "claude", "prompt": "x", "schema": SCHEMA}).encode(), headers={"Authorization": "Bearer " + "t" * 32})
        with urllib.request.urlopen(request) as response:
            events = [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
        lines = [e for e in events if e["event"] == "line"]
        assert lines[1] == {"event": "line", "stream": "command", "text": ran["command_line"]}
        shown = [(e["stream"], e["text"]) for e in lines]
        assert ("info", "Claude Code started · model claude-opus-5") in shown  # readable lines, not raw events
        assert ("agent", "💭 The bug blocks every user") in shown and ("agent", "💭 so it is high.") in shown
        assert any(s == "agent" and t.startswith("… writing the answer: ") and "now at S-12" in t for s, t in shown)
        assert any(t.startswith("answer written: ") for _, t in shown)
        assert any(t.startswith("finished: success · 40 tokens written · model claude-opus-5") for _, t in shown)
        assert not any('"type": "stream_event"' in t for _, t in shown)
        assert lines[-1]["text"].startswith("exit code 0 after")
        assert events[-1]["event"] == "result" and events[-1]["structured"]["priority"] == "high"
    finally:
        server.shutdown()


# --- the platform side, with a mocked bridge ------------------------------------------------------------------

class FakeBridge:
    """Answers /run like the bridge would, using the simulator for the agent's output type."""

    def __init__(self, installed=("claude", "gemini")):
        self.installed, self.calls, self.broken = set(installed), [], 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer " + "b" * 32
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "agents": {k: {"installed": k in self.installed}
                                                                         for k in ("claude", "gemini", "cursor")}})
        body = json.loads(request.content)
        self.calls.append(body)
        if self.broken:
            self.broken -= 1
            data = {"structured": {"unexpected": True}, "text": "{}", "label": "Claude Code"}
        else:
            data = {"structured": BUILDERS[body["output_name"]](body["prompt"]), "input_tokens": 1200,
                    "output_tokens": 300, "label": "Claude Code", "model": "claude-sonnet-5"}
        if request.url.path == "/run-stream":  # what the agent printed, then the result
            events = [{"event": "line", "stream": "command", "text": f"claude -p --model {body['model']}"},
                      {"event": "line", "stream": "stderr", "text": "fake progress on stderr"},
                      {"event": "result", **data}]
            return httpx.Response(200, content="\n".join(json.dumps(e) for e in events).encode() + b"\n")
        return httpx.Response(200, json=data)


@pytest.fixture()
def bridge(monkeypatch):
    fake = FakeBridge()
    monkeypatch.setattr(settings, "agent_bridge_token", "b" * 32)
    agent_cli_provider.set_transport(httpx.MockTransport(fake.handler))
    catalog._bridge_cache.clear()
    yield fake
    agent_cli_provider.set_transport(None)
    catalog._bridge_cache.clear()


def analyse_with(client, models):
    project = client.post(f"{API}/projects", json={"name": "Agents", "skip_inception": True}).json()
    client.post(f"{API}/projects/{project['id']}/requirements", json={"title": "Online exams",
                                                                       "description": "Learners take timed exams"})
    response = client.post(f"{API}/projects/{project['id']}/requirements/R-1/analyze", json={"models": models})
    return project, response


def test_models_list_groups_the_agent_types(client, bridge):
    data = client.get(f"{API}/llm/models").json()
    agents = {a["key"]: a for a in data["agent_cli"]["agents"]}
    assert data["agent_cli"]["reachable"] and agents["claude"]["installed"] and not agents["cursor"]["installed"]
    assert [m["model"] for m in agents["claude"]["models"]] == ["claude:haiku", "claude:sonnet", "claude:opus", "claude"]
    assert data["cloud_configured"] is False


def test_requirement_analysis_runs_on_a_non_interactive_agent(client, bridge):
    project, response = analyse_with(client, {"default": {"provider": "agent_cli", "model": "claude:sonnet"}})
    assert response.status_code == 202, response.text
    run = wait_for_run(client, response.json()["id"])
    assert run["status"] == "awaiting_approval", run
    assert [s["model"] for s in run["steps"]] == ["claude-code:sonnet (claude-sonnet-5)"] * 6
    assert not any(s["simulated"] for s in run["steps"])
    assert len(bridge.calls) == 6 and all(c["agent"] == "claude" and c["model"] == "sonnet" for c in bridge.calls)
    assert bridge.calls[0]["schema"]["additionalProperties"] is False  # strict schema sent for structured output
    runs = client.get(f"{API}/projects/{project['id']}/agent-runs").json()
    assert {r["provider"] for r in runs} == {"agent_cli"} and runs[0]["input_tokens"] == 1200
    console = client.get(f"{API}/workflow-runs/{run['id']}/console").json()["lines"]
    po = [(l["stream"], l["text"]) for l in console if l["agent_key"] == "product_owner"]
    assert po[1:3] == [("command", "claude -p --model sonnet"), ("stderr", "fake progress on stderr")]  # streamed
    assert po[-1][0] == "ok" and "answered in" in po[-1][1]


def test_mixed_per_agent_and_repair(client, bridge):
    bridge.broken = 1  # the first answer does not match the schema: the runner asks for a repair
    _, response = analyse_with(client, {"default": {"provider": "simulation", "model": "claude-opus-5-5"},
                                        "agents": {"product_owner": {"provider": "agent_cli", "model": "gemini"}}})
    run = wait_for_run(client, response.json()["id"])
    steps = {s["agent_key"]: s for s in run["steps"]}
    assert run["status"] == "awaiting_approval", run
    assert steps["product_owner"]["model"].startswith("gemini-cli") and steps["product_owner"]["attempts"] == 2
    assert steps["business_analyst"]["simulated"] and len(bridge.calls) == 2


def test_unavailable_agents_are_refused_with_the_reason(client, bridge, monkeypatch):
    _, response = analyse_with(client, {"default": {"provider": "agent_cli", "model": "cursor"}})
    assert response.status_code == 422 and "Cursor Agent is not installed" in response.text
    _, response = analyse_with(client, {"default": {"provider": "agent_cli", "model": "claude:gpt"}})
    assert response.status_code == 422 and "unknown non-interactive agent" in response.text
    monkeypatch.setattr(settings, "agent_bridge_token", None)
    catalog._bridge_cache.clear()
    _, response = analyse_with(client, {"default": {"provider": "agent_cli", "model": "claude"}})
    assert response.status_code == 422 and "AGENT_BRIDGE_TOKEN is not set" in response.text


def test_default_mode_and_per_agent_setting(monkeypatch):
    monkeypatch.setattr(settings, "llm_default_mode", "simulation")
    monkeypatch.setattr(settings, "agent_cli_agents", "product_owner, ux_designer")
    assert catalog.default_choice("product_owner").provider == "agent_cli"
    assert catalog.default_choice("qa_tester").provider == "simulation"
    monkeypatch.setattr(settings, "llm_default_mode", "agent")
    monkeypatch.setattr(settings, "agent_cli_default", "gemini")
    assert catalog.default_choice("qa_tester").model_dump()["model"] == "gemini"


def test_claude_code_gets_the_effort_and_can_be_cancelled(fake_clis, tmp_path):
    agent_bridge.run({"agent": "claude", "model": "haiku", "effort": "low", "prompt": "x", "schema": SCHEMA})
    argv = log(fake_clis)["argv"]
    assert argv[argv.index("--effort") + 1] == "low" and argv[argv.index("--model") + 1] == "haiku"
    agent_bridge.run({"agent": "claude", "effort": "turbo", "prompt": "x"})  # unknown effort: not passed on
    assert "--effort" not in log(fake_clis)["argv"]
    slow = fake_clis / "bin" / "claude"
    slow.write_text("#!/bin/sh\nsleep 30\n")
    outcome = {}

    def call():
        try:
            agent_bridge.run({"agent": "claude", "prompt": "x", "call_id": "run-1"})
        except agent_bridge.BridgeError as exc:
            outcome["error"], outcome["execution"] = str(exc), exc.execution
    worker = threading.Thread(target=call)
    worker.start()
    for _ in range(100):
        if "run-1" in agent_bridge._running:
            break
        threading.Event().wait(0.05)
    assert agent_bridge.cancel("run-1") and not agent_bridge.cancel("unknown")
    worker.join(10)
    assert outcome["error"] == "Claude Code was stopped on request" and outcome["execution"]["cancelled"]
