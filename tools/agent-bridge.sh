#!/usr/bin/env bash
# Start the agent bridge on this machine so the platform can use your agent CLIs (Claude Code, Gemini CLI, Cursor).
#
#   tools/agent-bridge.sh            # serve on 0.0.0.0:8092 (token-protected, private-network clients only)
#   tools/agent-bridge.sh status     # which agent CLIs are installed
#
# Calls run on your own sign-in and count against your plans' usage limits.
# The token is read from AGENT_BRIDGE_TOKEN in .env; if missing, one is generated and added to .env.
# Restart the API after the first run so it reads the token: docker compose up -d --force-recreate api
set -euo pipefail
cd "$(dirname "$0")/.."
if ! grep -q '^AGENT_BRIDGE_TOKEN=.\{24,\}' .env 2>/dev/null; then
  token=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
  sed -i '/^AGENT_BRIDGE_TOKEN=/d' .env 2>/dev/null || true
  printf 'AGENT_BRIDGE_TOKEN=%s\n' "$token" >> .env
  echo "Generated AGENT_BRIDGE_TOKEN in .env; restart the API: docker compose up -d --force-recreate api" >&2
fi
export AGENT_BRIDGE_TOKEN="$(grep '^AGENT_BRIDGE_TOKEN=' .env | tail -1 | cut -d= -f2-)"
# The only folder Claude Code may read with its read-only tools (Read, Glob, Grep): the project files folder.
# Set AGENT_BRIDGE_READ_PROJECTS=0 in .env to keep every call in an empty folder with no tools.
projects="$(grep '^PROJECT_FILES_HOST_PATH=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)"
if [ "$(grep '^AGENT_BRIDGE_READ_PROJECTS=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)" != "0" ]; then
  export AGENT_BRIDGE_PROJECTS_ROOT="${projects:-$PWD/project-files}"
fi
exec python3 -m app.bridge.agent_bridge "${1:-serve}"
