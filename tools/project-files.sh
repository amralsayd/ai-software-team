#!/usr/bin/env bash
# Create the host folder for project files, writable by the API container (which runs as another user).
set -euo pipefail
cd "$(dirname "$0")/.."
folder="${PROJECT_FILES_HOST_PATH:-$PWD/project-files}"
mkdir -p "$folder"
chmod 0777 "$folder"
echo "Project files folder: $folder"
