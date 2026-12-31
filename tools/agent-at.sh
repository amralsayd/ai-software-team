#!/usr/bin/env bash
# Run a non-interactive agent (Claude Code, Gemini CLI, Cursor Agent) once and print its JSON result.
#
#   tools/agent-at.sh --agent claude [--project <folder>] [--model opus] [--system file] [--schema file] "<prompt>"
#   cat requirements.md | tools/agent-at.sh --agent claude "Analyse these requirements"
#
# Without --project the agent runs in a fresh empty folder. Claude Code always runs with its tools off and no saved
# session; nothing is ever run with --dangerously-skip-permissions. Same code as the platform's agent bridge.
set -euo pipefail
cd "$(dirname "$0")/.." && exec python3 -m app.bridge.agent_bridge run "$@"
