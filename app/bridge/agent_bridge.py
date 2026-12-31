"""Agent bridge: runs non-interactive agent CLIs (Claude Code, Gemini CLI, Cursor Agent) on the user's machine.

The CLIs and their sign-ins live on the host, not in the API container, so the platform asks this bridge to run them.
Standard library only. Two ways to use it:

    python3 -m app.bridge.agent_bridge serve                      # HTTP service for the platform (tools/agent-bridge.sh)
    python3 -m app.bridge.agent_bridge run --agent claude ...     # one call from a shell (tools/agent-at.sh)

Safety: commands are built only from the presets below (the platform never sends a command line); each platform call
runs in a fresh empty temporary folder with the agent's tools off where the CLI allows it (Claude Code: --tools ""),
no saved session, a time limit, an output cap, and at most AGENT_BRIDGE_CONCURRENCY calls at once. The HTTP service
needs AGENT_BRIDGE_TOKEN and answers only loopback and private-network clients (the API container).

Reading the project (Claude Code only): a call may name `read_folder`, a project's folder inside
AGENT_BRIDGE_PROJECTS_ROOT (the project files folder). Claude Code then starts in that folder with the read-only
tools Read, Glob and Grep and nothing else (no edits, no shell, no web); .env and secret files stay unreadable. A
folder outside the root, or a link leading out of it, is refused. The folder is never written to or removed.

Working in a folder (Claude Code only), like Claude Code in an IDE: a call may name `work_folder`, a task's working
copy (<project folder>/.task-branches/<task>/ inside AGENT_BRIDGE_PROJECTS_ROOT). Claude Code then starts there with
Read, Glob, Grep, Edit and Write allowed only inside that folder, and Bash allowed for one command only:
tools/task-test.sh of this repository (outside the folder, so the agent cannot change it), which asks the platform to
run the task's tests in its sandbox (no network) and prints the result. `work_env` gives that script the platform's
address and the call's one-time token (TASK_TEST_URL, TASK_TEST_TOKEN). Secret files and .git stay out of reach, the
number of turns is limited (`max_turns`), and the time limit and Stop apply as for every call.
"""
import argparse
import getpass
import hmac
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODEL_NAME = re.compile(r"^[A-Za-z0-9._:/-]{1,80}$")
OUTPUT_LIMIT = 2_000_000
MAX_REQUEST = 8_000_000
FILE_INSTRUCTION = ("Read the file TASK.md in the current folder and do exactly what it says. "
                    "Do not create, change or delete any file.")


class BridgeError(Exception):
    def __init__(self, message: str, execution: dict | None = None):
        super().__init__(message)
        self.execution = execution


REDACTED_FLAGS = {"--system-prompt": "system prompt", "--json-schema": "JSON schema"}


def describe_command(argv: list[str], stdin_text: str, files: dict) -> dict:
    """The command line as it ran, with the long prompt and schema arguments replaced by their size."""
    shown = []
    for i, arg in enumerate(argv):
        label = REDACTED_FLAGS.get(argv[i - 1]) if i else None
        if label or len(arg) > 200:
            shown.append(f"<{label or 'text'}: {len(arg)} characters>")
        else:
            shown.append(arg)
    return {"command": shown, "command_line": shlex.join(shown), "binary": shutil.which(argv[0]) or argv[0],
            "stdin": f"the prompt, {len(stdin_text)} characters" if stdin_text else None,
            "files_written": sorted(files)}


def _json_instruction(schema: dict | None) -> str:
    if not schema:
        return ""
    return ("\n\n# Output\nAnswer with exactly one JSON object that matches this JSON Schema, and nothing else "
            "(no explanation, no Markdown):\n```json\n" + json.dumps(schema, ensure_ascii=False) + "\n```\n")


def extract_json(text: str):
    """The JSON object in an agent's free-text answer: the whole text, a ```json block, or the outermost braces."""
    text = (text or "").strip()
    for candidate in (text, *re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)):
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(text[start:end + 1])
            return value if isinstance(value, dict) else None
        except ValueError:
            return None
    return None


# --- presets ----------------------------------------------------------------------------------------------

READ_TOOLS = "Read,Glob,Grep"
READ_SCOPED = "Read(./**),Glob(./**),Grep(./**)"
SECRET_PATTERNS = ["**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/id_rsa*", "**/.git/**"]


WORK_TOOLS = "Read,Glob,Grep,Edit,Write,Bash"
TEST_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "tools", "task-test.sh")
WORK_ENV = {"TASK_TEST_URL": re.compile(r"^https?://[A-Za-z0-9.\-]+(:\d+)?/[A-Za-z0-9/_\-.]*$"),
            "TASK_TEST_TOKEN": re.compile(r"^[A-Za-z0-9_\-]{20,200}$")}
MAX_TURNS = 400
# the project's shared context next to a task's copy (<project>/.task-branches/<task>): readable, never writable
SHARED_DIRS = ("docs", ".agent", "analysis")
SHARED_FILES = ("CLAUDE.md", "AGENTS.md", "README.md")


def shared_context(workdir: str) -> tuple[list[str], list[str]]:
    """The project's shared folders and files a working agent may read: (folders, files) that exist."""
    project = os.path.dirname(os.path.dirname(workdir))
    return ([d for d in (os.path.join(project, n) for n in SHARED_DIRS) if os.path.isdir(d) and not os.path.islink(d)],
            [f for f in (os.path.join(project, n) for n in SHARED_FILES) if os.path.isfile(f) and not os.path.islink(f)])


def _inside_root(wanted: str, what: str) -> str:
    root = os.environ.get("AGENT_BRIDGE_PROJECTS_ROOT", "")
    if not root:
        raise BridgeError(f"{what} is off: set AGENT_BRIDGE_PROJECTS_ROOT (the project files folder)")
    root_real, folder_real = os.path.realpath(root), os.path.realpath(str(wanted))
    if folder_real == root_real or not folder_real.startswith(root_real + os.sep) or not os.path.isdir(folder_real):
        raise BridgeError(f"The folder is not a project folder inside AGENT_BRIDGE_PROJECTS_ROOT ({what})")
    return folder_real


def work_folder(req: dict) -> str | None:
    """The task's working copy a call may change, after checking it is a .task-branches/<task> folder of a project."""
    wanted = req.get("work_folder")
    if not wanted or req.get("agent") != "claude":
        return None
    folder = _inside_root(str(wanted), "Working in project files")
    parts = folder.split(os.sep)
    if len(parts) < 2 or parts[-2] != ".task-branches" or not re.match(r"^[A-Za-z]+-\d+$", parts[-1]):
        raise BridgeError("The folder to work in must be a task's working copy (.task-branches/<task>)")
    return folder


def work_env(req: dict) -> dict:
    """The test script's settings (only the known names, in the expected form)."""
    given = req.get("work_env") or {}
    env = {}
    for name, pattern in WORK_ENV.items():
        value = str(given.get(name) or "")
        if not pattern.match(value):
            raise BridgeError(f"{name} is missing or not valid")
        env[name] = value
    return env


def read_folder(req: dict) -> str | None:
    """The project folder a call may read with read-only tools, after checking it is inside AGENT_BRIDGE_PROJECTS_ROOT."""
    wanted = req.get("read_folder")
    if not wanted or req.get("agent") != "claude":
        return None
    return _inside_root(str(wanted), "Reading project files")


def _claude(req: dict, workdir: str):
    # stream-json: events while it works (thinking, the answer being written), shown in the console; the last event
    # is the same result object as --output-format json
    working = bool(req.get("work_folder"))  # (checked by work_folder(); workdir is that folder then)
    reading = bool(req.get("read_folder")) and not working  # (checked by read_folder(); workdir is that folder then)
    # the tools exist, but permission is given only inside the folder: any other path would need a permission that
    # nobody can grant in a non-interactive call, so it is refused
    if working:  # like Claude Code in an IDE: change files in the folder, run the task's tests through the platform
        folders, files = shared_context(workdir)  # the project's docs, knowledge and backlog: read only
        shared = [*(f"{t}(/{d}/**)" for d in folders for t in ("Read", "Glob", "Grep")), *(f"Read(/{f})" for f in files)]
        tools = ["--tools", WORK_TOOLS,
                 "--allowedTools", ",".join([*(f"{t}(./**)" for t in ("Read", "Glob", "Grep", "Edit", "Write")),
                                             *shared, f"Bash({TEST_SCRIPT})", f"Bash({TEST_SCRIPT}:*)"]),
                 "--disallowedTools", ",".join(f"{t}({p})" for p in SECRET_PATTERNS
                                               for t in ("Read", "Glob", "Grep", "Edit", "Write")),
                 "--max-turns", str(max(1, min(int(req.get("max_turns") or 80), MAX_TURNS))),
                 *(["--add-dir", *folders] if folders else [])]
    elif reading:
        tools = ["--tools", READ_TOOLS, "--allowedTools", READ_SCOPED,
                 "--disallowedTools", ",".join(f"Read({p}),Glob({p}),Grep({p})" for p in SECRET_PATTERNS)]
    else:
        tools = ["--tools", ""]
    system = req.get("system") or "You are a helpful assistant."
    if working:
        system += (f"\n\nThe test script: `{TEST_SCRIPT}` runs the task's tests; `{TEST_SCRIPT} <test files>` runs "
                   f"only those files. It is the only command you can run.")
        if folders or files:
            system += ("\n\nThe project's shared context, read only (you cannot change it): "
                       + ", ".join([*(f"{d}/" for d in folders), *files]) + ".")
    argv = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            *tools, "--no-session-persistence",
            "--strict-mcp-config", "--system-prompt", system]
    if req.get("schema"):
        argv += ["--json-schema", json.dumps(req["schema"], ensure_ascii=False)]
    if req.get("model"):
        argv += ["--model", req["model"]]
    if req.get("effort") in EFFORTS:
        argv += ["--effort", req["effort"]]
    return argv, req.get("prompt", ""), {}


def _result_event(stdout: str) -> dict:
    """The result object: the whole output (--output-format json) or the last "result" event of a stream."""
    try:
        data = json.loads(stdout)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    raise BridgeError("Claude Code ended without a result event (its output was incomplete); try again")


def _last_result_line(stdout: str) -> str | None:
    """The stream's "result" event line (searched from the end; the output before it can be very long)."""
    end = len(stdout)
    while end > 0:
        start = stdout.rfind("\n", 0, end - 1) + 1
        line = stdout[start:end].strip()
        if line.startswith("{") and '"type":"result"' in line.replace(" ", "")[:200]:
            try:
                if json.loads(line).get("type") == "result":
                    return line
            except ValueError:
                pass
        end = start - 1 if start > 0 else 0
    return None


def main_model(model_usage: dict) -> str | None:
    """The model that did the work. Claude Code also uses a small model (Haiku) for its own background steps, and it
    may be listed first; the one that wrote the most is the one that answered."""
    if not model_usage:
        return None
    return max(model_usage, key=lambda m: ((model_usage[m] or {}).get("outputTokens") or 0,
                                           (model_usage[m] or {}).get("inputTokens") or 0))


def _claude_parse(stdout: str) -> dict:
    data = _result_event(stdout)
    # Claude Code gives up when its own structured-output retries run out; its text answer is still worth returning:
    # the platform validates it, and its runner asks the agent to repair a wrong answer.
    gave_up = data.get("subtype") == "error_max_structured_output_retries"
    if not gave_up and (data.get("is_error") or data.get("subtype") not in (None, "success")):
        raise BridgeError(f"Claude Code reported an error: {str(data.get('result') or data.get('subtype'))[:500]}")
    usage = data.get("usage") or {}
    model_usage = data.get("modelUsage") or {}
    structured = data.get("structured_output")
    if structured is None and gave_up:
        structured = extract_json(data.get("result") or "")
    return {"structured": structured, "text": data.get("result") or "", "note": "structured-output retries ran out" if gave_up else None,
            "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
            + (usage.get("cache_read_input_tokens") or 0),
            "output_tokens": usage.get("output_tokens"), "cost_usd": data.get("total_cost_usd"),
            "duration_ms": data.get("duration_ms"), "model": main_model(model_usage),
            "models": {m: {"input_tokens": (u or {}).get("inputTokens"), "output_tokens": (u or {}).get("outputTokens")}
                       for m, u in model_usage.items()},
            "session_id": data.get("session_id")}


def _gemini(req: dict, workdir: str):
    text = (req.get("system") or "") + "\n\n" + (req.get("prompt") or "") + _json_instruction(req.get("schema"))
    argv = ["gemini", "-p", "Follow the instructions and use the context given above.", "-o", "json"]
    if req.get("model"):
        argv += ["-m", req["model"]]
    return argv, text, {}


def _cursor(req: dict, workdir: str):
    text = (req.get("system") or "") + "\n\n" + (req.get("prompt") or "") + _json_instruction(req.get("schema"))
    argv = ["cursor-agent", "-p", "--output-format", "json", "--workspace", workdir]
    if req.get("model"):
        argv += ["--model", req["model"]]
    return argv + [FILE_INSTRUCTION], "", {"TASK.md": text}


def _text_parse(stdout: str) -> dict:
    """Gemini and Cursor: a JSON envelope with the answer as text (`response` or `result`), or plain text."""
    try:
        data = json.loads(stdout)
    except ValueError:
        data = {"result": stdout}
    if isinstance(data, dict) and (data.get("is_error") or data.get("error")):
        raise BridgeError(f"The agent reported an error: {str(data.get('error') or data.get('result'))[:500]}")
    text = (data.get("response") or data.get("result") or "") if isinstance(data, dict) else str(data)
    stats = data.get("stats", {}) if isinstance(data, dict) else {}
    tokens_in = tokens_out = None
    for model_stats in (stats.get("models") or {}).values():
        tokens = model_stats.get("tokens") or {}
        tokens_in = (tokens_in or 0) + (tokens.get("prompt") or tokens.get("input") or 0)
        tokens_out = (tokens_out or 0) + (tokens.get("candidates") or tokens.get("output") or 0)
    return {"structured": extract_json(text), "text": text, "input_tokens": tokens_in, "output_tokens": tokens_out,
            "cost_usd": None, "duration_ms": data.get("duration_ms") if isinstance(data, dict) else None,
            "model": None, "session_id": data.get("session_id") if isinstance(data, dict) else None}


PRESETS = {
    "claude": {"label": "Claude Code", "binary": "claude", "build": _claude, "parse": _claude_parse,
               "structured": True, "tools_off": True, "events": True},
    "gemini": {"label": "Gemini CLI", "binary": "gemini", "build": _gemini, "parse": _text_parse,
               "structured": False, "tools_off": False},
    "cursor": {"label": "Cursor Agent", "binary": "cursor-agent", "build": _cursor, "parse": _text_parse,
               "structured": False, "tools_off": False},
}

_versions: dict = {}


def status() -> dict:
    """Which agent CLIs are installed, with their versions (cached for a minute)."""
    if _versions.get("at", 0) > time.monotonic() - 60:
        return _versions["data"]
    agents = {}
    for name, preset in PRESETS.items():
        path = shutil.which(preset["binary"])
        version = None
        if path:
            try:
                done = subprocess.run([preset["binary"], "--version"], capture_output=True, text=True, timeout=15)
                version = (done.stdout or done.stderr).strip().splitlines()[0][:80] if (done.stdout or done.stderr) else None
            except (OSError, subprocess.TimeoutExpired):
                version = None
        agents[name] = {"label": preset["label"], "installed": bool(path), "version": version,
                        "structured_output": preset["structured"], "tools_off": preset["tools_off"]}
    _versions.update(at=time.monotonic(), data={"agents": agents})
    return _versions["data"]


_running: dict[str, subprocess.Popen] = {}
_cancelled: set[str] = set()


def cancel(call_id: str) -> bool:
    """Stop a running call (the platform's Stop button)."""
    proc = _running.get(call_id)
    if proc is None:
        return False
    _cancelled.add(call_id)
    _kill(proc)
    return True


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, 9)
    except (ProcessLookupError, PermissionError):
        proc.kill()


HEARTBEAT_SECONDS = 10
SHOWN_LINE = 400
REF = re.compile(r'"(?:ref|story_ref|requirement_key|key|name|title)"\s*:\s*"([^"]{1,60})"')


class ClaudeEvents:
    """Claude Code's stream-json events as readable console lines: the session, its thinking, the text it writes,
    the answer as it is written (size so far and the item it is on), schema checks, rate limits, and the result."""

    PROGRESS_EVERY = 4000  # characters of the answer between two progress lines

    def __init__(self):
        self.buffers = {"thinking": "", "text": ""}
        self.block = None
        self.tool = ""
        self.answer = 0
        self.reported = 0
        self.tail = ""
        self.where = None
        self.state = "starting"

    def status(self) -> str:
        if self.state == "answer":
            return f"writing the answer: {self.answer:,} characters" + (f", now at {self.where}" if self.where else "")
        return {"thinking": "thinking", "text": "writing", "starting": "starting"}.get(self.state, self.state)

    def _lines(self, kind: str, text: str, final: bool = False) -> list[tuple[str, str]]:
        self.buffers[kind] += text
        out, buf = [], self.buffers[kind]
        mark = "💭" if kind == "thinking" else "✍"
        while True:
            cut = buf.find("\n")
            if cut < 0 and len(buf) >= 180:
                cut = buf.rfind(" ", 0, 180)
                cut = cut if cut > 40 else 180
            if cut < 0:
                break
            piece, buf = buf[:cut].strip(), buf[cut + 1:] if buf[cut:cut + 1] in ("\n", " ") else buf[cut:]
            if piece:
                out.append(("agent", f"{mark} {piece}"))
        if final and buf.strip():
            out.append(("agent", f"{mark} {buf.strip()}"))
            buf = ""
        self.buffers[kind] = buf
        return out

    def _flush(self) -> list[tuple[str, str]]:
        return self._lines("thinking", "", True) + self._lines("text", "", True)

    def _progress(self) -> tuple[str, str]:
        snippet = re.sub(r"\s+", " ", self.tail[-90:]).strip()
        self.reported = self.answer
        return ("agent", f"… {self.status()} · {snippet}")

    def feed(self, line: str) -> list[tuple[str, str]]:
        try:
            event = json.loads(line)
        except ValueError:
            return [("stdout", line[:SHOWN_LINE])] if line.strip() else []
        if not isinstance(event, dict):
            return []
        kind, out = event.get("type"), []
        if kind == "system" and event.get("subtype") == "init":
            out.append(("info", f"Claude Code started · model {event.get('model')}"))
        elif kind == "stream_event":
            e = event.get("event") or {}
            name = e.get("type")
            if name == "content_block_start":
                block = e.get("content_block") or {}
                self.block = block.get("type")
                if self.block == "tool_use":
                    self.tool = block.get("name") or ""
                    if self.tool in ("StructuredOutput", ""):  # (the answer itself)
                        self.state, self.answer, self.reported, self.tail = "answer", 0, 0, ""
                        out.append(("info", "writing the answer (structured output)…"))
                    else:  # working in a folder: a file read, an edit, the test script
                        self.block = "work_tool"
                        out.append(("info", f"🔧 {self.tool}"))
                elif self.block in ("thinking", "text"):
                    self.state = self.block
            elif name == "content_block_delta":
                delta = e.get("delta") or {}
                if delta.get("type") == "thinking_delta":
                    out += self._lines("thinking", delta.get("thinking") or "")
                elif delta.get("type") == "text_delta":
                    out += self._lines("text", delta.get("text") or "")
                elif delta.get("type") == "input_json_delta" and self.block == "tool_use":
                    piece = delta.get("partial_json") or ""
                    self.answer += len(piece)
                    combined = self.tail[-200:] + piece  # a little of the earlier text, for a name split in two
                    refs = REF.findall(combined)
                    if refs:
                        self.where = refs[-1]
                    self.tail = (self.tail + piece)[-3000:]
                    if self.answer - self.reported >= self.PROGRESS_EVERY:
                        out.append(self._progress())
            elif name == "content_block_stop":
                out += self._flush()
                if self.block == "tool_use":
                    out.append(("info", f"answer written: {self.answer:,} characters"))
                    self.state = "checking"
        elif kind == "user":  # a tool's result: a refused command, or the answer that did not match the schema
            for part in ((event.get("message") or {}).get("content") or []):
                if isinstance(part, dict) and part.get("type") == "tool_result" and part.get("is_error"):
                    text = str(part.get("content"))[:300]
                    if getattr(self, "tool", "") in ("StructuredOutput", ""):
                        out.append(("stderr", "the answer did not match the schema; Claude Code asks for a fix: " + text))
                    else:
                        out.append(("warn", f"⛔ {self.tool} not done: {text}"))
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("status") not in (None, "allowed"):
                out.append(("stderr", f"rate limit: {info.get('status')}"
                                      + (f", resets {info.get('resetsAt')}" if info.get("resetsAt") else "")))
        elif kind == "result":
            usage = event.get("usage") or {}
            out.append(("info", f"finished: {event.get('subtype')} · {usage.get('output_tokens') or 0:,} tokens written · "
                                f"model {main_model(event.get('modelUsage') or {}) or '?'}"))
            self.state = "done"
        return out


def _communicate(proc, stdin_text: str, timeout: int, emit, translate=None) -> tuple[str, str]:
    """Like Popen.communicate, but passes every output line to `emit(stream, text)` as it arrives (the terminal
    output; `translate` turns a structured event stream into readable lines), and, when nothing was shown for
    HEARTBEAT_SECONDS, a heartbeat saying what the agent is doing."""
    out_parts: list[str] = []
    err_parts: list[str] = []
    last = {"at": time.monotonic()}

    def show(stream, text):
        last["at"] = time.monotonic()
        emit(stream, text)

    def pump(pipe, parts, stream):
        for line in iter(pipe.readline, ""):
            parts.append(line)
            text = line.rstrip("\n")
            if translate is not None and stream == "stdout":
                for shown_stream, shown in translate.feed(text):
                    show(shown_stream, shown)
                continue
            if len(text) > SHOWN_LINE:
                text = f"{text[:SHOWN_LINE]} … ({len(text):,} characters)"
            show(stream, text)
        pipe.close()

    def feed():
        try:
            if stdin_text:
                proc.stdin.write(stdin_text)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    threads = [threading.Thread(target=pump, args=(proc.stdout, out_parts, "stdout"), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, err_parts, "stderr"), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for thread in threads:
        thread.start()
    started = time.monotonic()
    while True:
        try:
            proc.wait(timeout=HEARTBEAT_SECONDS)
            break
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                raise subprocess.TimeoutExpired(proc.args, timeout) from None
            if time.monotonic() - last["at"] >= HEARTBEAT_SECONDS:  # only when nothing else was shown
                doing = translate.status() if translate is not None else "still working"
                show("info", f"… {doing} ({int(elapsed)} s)")
    for thread in threads:
        thread.join(timeout=5)
    return "".join(out_parts), "".join(err_parts)


def run(req: dict, workdir: str | None = None, on_event=None) -> dict:
    """Run one agent call. `workdir` None: a fresh empty temporary folder, removed afterwards.
    `on_event(stream, text)` receives the command line and the process's output as it runs."""
    emit = on_event or (lambda stream, text: None)
    name = req.get("agent")
    preset = PRESETS.get(name)
    if preset is None:
        raise BridgeError(f"Unknown agent {name!r}; known: {', '.join(PRESETS)}")
    if req.get("model") and not MODEL_NAME.match(str(req["model"])):
        raise BridgeError("Invalid model name")
    if shutil.which(preset["binary"]) is None:
        raise BridgeError(f"{preset['label']} is not installed on this machine ({preset['binary']} not found)")
    timeout = max(1, min(int(req.get("timeout") or 600), 3600))
    extra_env = {}
    if workdir is None and (working := work_folder(req)):
        workdir = working  # Claude Code starts in the task's working copy, where it may change files
        extra_env = work_env(req)
    elif workdir is None and (readable := read_folder(req)):
        workdir = readable  # Claude Code starts in the project folder with read-only tools (never written to)
        req = {**req, "work_folder": None}
    else:
        req = {**req, "read_folder": None, "work_folder": None} if workdir is None else req
    own = workdir is None
    folder = workdir or tempfile.mkdtemp(prefix="agent-bridge-")
    started = time.monotonic()
    execution = {"kind": "agent_cli", "where": f"{preset['label']} on the host, started by the agent bridge",
                 "host": socket.gethostname(), "user": getpass.getuser(), "cwd": folder,
                 "workdir": "kept (given by the caller)" if not own else "temporary, empty, removed after the call"}
    try:
        argv, stdin_text, files = preset["build"](req, folder)
        execution.update(describe_command(argv, stdin_text, files))
        emit("info", f"{preset['label']} on {execution['host']} (user {execution['user']}), folder {folder}")
        emit("command", execution["command_line"])
        if execution.get("stdin"):
            emit("info", f"standard input: {execution['stdin']}")
        for filename, content in files.items():
            with open(os.path.join(folder, filename), "w", encoding="utf-8") as handle:
                handle.write(content)
        call_id = str(req.get("call_id") or "")
        proc = subprocess.Popen(argv, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env={**os.environ, "NO_COLOR": "1", "CI": "1", **extra_env},
                                start_new_session=True)  # its own process group, so Stop ends its children too
        if call_id:
            _running[call_id] = proc
        try:
            if on_event is None:
                out, err = proc.communicate(input=stdin_text, timeout=timeout)
            else:
                out, err = _communicate(proc, stdin_text, timeout, emit,
                                        ClaudeEvents() if preset.get("events") else None)
        except subprocess.TimeoutExpired as exc:
            _kill(proc)
            proc.wait()
            raise BridgeError(f"{preset['label']} took longer than {timeout} s and was stopped", execution) from exc
        finally:
            _running.pop(call_id, None)
        if call_id in _cancelled:
            _cancelled.discard(call_id)
            execution.update(exit_code=proc.returncode, cancelled=True)
            raise BridgeError(f"{preset['label']} was stopped on request", execution)
        done = subprocess.CompletedProcess(argv, proc.returncode, out, err)
        execution.update(exit_code=done.returncode, wall_ms=int((time.monotonic() - started) * 1000))
        emit("info", f"exit code {done.returncode} after {execution['wall_ms'] / 1000:.1f} s; the folder is removed"
                     if own else f"exit code {done.returncode} after {execution['wall_ms'] / 1000:.1f} s")
        if preset.get("events"):
            # a stream: one line per piece written, so a long answer is many MB; the result is the last line, so it
            # is found in the whole output before anything is cut
            stdout = _last_result_line(done.stdout) or done.stdout[-OUTPUT_LIMIT:]
        else:
            stdout = done.stdout[:OUTPUT_LIMIT]
        if done.returncode != 0 and not stdout.strip():
            raise BridgeError(f"{preset['label']} exited with code {done.returncode}: {done.stderr.strip()[-600:]}",
                              execution)
        try:
            result = preset["parse"](stdout)
        except ValueError as exc:
            raise BridgeError(f"{preset['label']} did not return JSON: {stdout[:300]}", execution) from exc
        except BridgeError as exc:
            exc.execution = execution
            raise
        result.update(agent=name, label=preset["label"], exit_code=done.returncode,
                      wall_ms=execution["wall_ms"], execution=execution)
        if result.get("duration_ms") is None:
            result["duration_ms"] = result["wall_ms"]
        return result
    finally:
        if own:
            shutil.rmtree(folder, ignore_errors=True)


# --- HTTP service --------------------------------------------------------------------------------------------

_slots = threading.BoundedSemaphore(int(os.environ.get("AGENT_BRIDGE_CONCURRENCY", "2")))


def _client_allowed(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


class Handler(BaseHTTPRequestHandler):
    server_version = "agent-bridge/1"

    def _reply(self, code: int, data: dict) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _authorized(self) -> bool:
        token = os.environ.get("AGENT_BRIDGE_TOKEN", "")
        given = self.headers.get("Authorization", "").removeprefix("Bearer ")
        return bool(token) and _client_allowed(self.client_address[0]) and hmac.compare_digest(given.encode(), token.encode())

    def do_GET(self):  # noqa: N802
        if not self._authorized():
            return self._reply(401, {"error": "unauthorized"})
        if self.path != "/health":
            return self._reply(404, {"error": "not found"})
        self._reply(200, {"status": "ok", **status()})

    def do_POST(self):  # noqa: N802
        if not self._authorized():
            return self._reply(401, {"error": "unauthorized"})
        if self.path not in ("/run", "/run-stream", "/cancel"):
            return self._reply(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_REQUEST:
            return self._reply(413, {"error": "request too large"})
        try:
            req = json.loads(self.rfile.read(length))
        except ValueError:
            return self._reply(400, {"error": "invalid JSON"})
        if self.path == "/cancel":
            return self._reply(200, {"cancelled": cancel(str(req.get("call_id") or ""))})
        if not _slots.acquire(timeout=1800):
            return self._reply(503, {"error": "busy"})
        if self.path == "/run-stream":
            try:
                self._stream(req)
            finally:
                _slots.release()
            return
        try:
            self._reply(200, run(req))
        except BridgeError as exc:
            self._reply(422, {"error": str(exc), **({"execution": exc.execution} if exc.execution else {})})
        except Exception as exc:  # report, never crash the service
            self._reply(500, {"error": str(exc)[:500]})
        finally:
            _slots.release()

    def _stream(self, req: dict) -> None:
        """NDJSON, one event per line: {"event": "line", "stream", "text"} while the agent runs, then
        {"event": "result", ...} or {"event": "error", "error", "execution"}. The connection closes at the end."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        lock = threading.Lock()

        def send(event: dict) -> None:
            with lock:
                try:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
                    self.wfile.flush()
                except OSError:
                    pass  # the platform went away; the run still finishes and cleans up

        try:
            send({"event": "result", **run(req, on_event=lambda stream, text: send(
                {"event": "line", "stream": stream, "text": text}))})
        except BridgeError as exc:
            send({"event": "error", "error": str(exc), "execution": exc.execution})
        except Exception as exc:  # report, never crash the service
            send({"event": "error", "error": str(exc)[:500]})

    def log_message(self, fmt, *args):  # one line per request, no bodies
        print(f"agent-bridge {self.address_string()} {fmt % args}", flush=True)


def serve() -> None:
    if len(os.environ.get("AGENT_BRIDGE_TOKEN", "")) < 24:
        raise SystemExit("Set AGENT_BRIDGE_TOKEN (at least 24 characters); tools/agent-bridge.sh does it for you")
    bind = os.environ.get("AGENT_BRIDGE_BIND", "0.0.0.0")
    port = int(os.environ.get("AGENT_BRIDGE_PORT", "8092"))
    found = {k: v["installed"] for k, v in status()["agents"].items()}
    print(f"agent bridge on {bind}:{port}; agents: {found}", flush=True)
    ThreadingHTTPServer((bind, port), Handler).serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_bridge", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="HTTP service for the platform")
    sub.add_parser("status", help="which agent CLIs are installed")
    one = sub.add_parser("run", help="one call; instructions and context on stdin, JSON result on stdout")
    one.add_argument("--agent", required=True, choices=sorted(PRESETS))
    one.add_argument("--project", help="folder to run in (default: a fresh empty temporary folder)")
    one.add_argument("--model")
    one.add_argument("--system", help="file with the system prompt (the agent's instructions)")
    one.add_argument("--schema", help="file with the JSON Schema the answer must match")
    one.add_argument("--timeout", type=int, default=600)
    one.add_argument("prompt", nargs="*", help="prompt text, added before the stdin context")
    args = parser.parse_args(argv)
    if args.command == "serve":
        serve()
        return 0
    if args.command == "status":
        print(json.dumps(status(), indent=2))
        return 0
    if args.project and not os.path.isdir(args.project):
        print(f"No such folder: {args.project}", file=sys.stderr)
        return 2
    context = "" if sys.stdin.isatty() else sys.stdin.read()
    req = {"agent": args.agent, "model": args.model, "timeout": args.timeout,
           "prompt": "\n\n".join(p for p in (" ".join(args.prompt), context) if p),
           "system": open(args.system, encoding="utf-8").read() if args.system else None,
           "schema": json.load(open(args.schema, encoding="utf-8")) if args.schema else None}
    try:
        print(json.dumps(run(req, workdir=os.path.abspath(args.project) if args.project else None), ensure_ascii=False))
        return 0
    except BridgeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
