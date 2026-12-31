#!/usr/bin/env bash
# Run the task's tests: the only command an agent working in a task's folder may run (app/bridge/agent_bridge.py).
#
#   tools/task-test.sh                        # the task's test command
#   tools/task-test.sh test/a_test.dart ...   # only these test files
#
# The platform copies the folder's changes into the task's branch and runs the tests in its sandbox (no network, each
# test stopped after about a minute), then this prints the output and exits with the tests' exit code.
# TASK_TEST_URL and TASK_TEST_TOKEN are set by the agent bridge for one call.
set -euo pipefail
exec python3 -I - "$@" <<'PY'
import json, os, sys, urllib.error, urllib.request

url, token = os.environ.get("TASK_TEST_URL"), os.environ.get("TASK_TEST_TOKEN")
if not url or not token:
    print("task-test: TASK_TEST_URL and TASK_TEST_TOKEN are not set (run only by the agent bridge)", file=sys.stderr)
    sys.exit(2)
body = json.dumps({"files": sys.argv[1:]}).encode()
request = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
try:
    with urllib.request.urlopen(request, timeout=2400) as response:
        data = json.loads(response.read().decode())
except urllib.error.HTTPError as exc:
    detail = exc.read().decode(errors="replace")
    try:
        detail = json.loads(detail).get("detail", detail)
    except ValueError:
        pass
    print(f"task-test: the platform refused ({exc.code}): {detail}", file=sys.stderr)
    sys.exit(2)
except (urllib.error.URLError, OSError) as exc:
    print(f"task-test: the platform is not reachable at {url}: {exc}", file=sys.stderr)
    sys.exit(2)
print("$ " + " ".join(data.get("command") or []))
print(data.get("output") or "(no output)")
print(f"exit code {data.get('exit_code')}" + (" (timed out)" if data.get("timed_out") else ""))
sys.exit(int(data.get("exit_code") or 0) if data.get("exit_code") is not None else 1)
PY
