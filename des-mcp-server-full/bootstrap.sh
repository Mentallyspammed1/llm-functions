#!/usr/bin/env bash
# Install the standalone MCP server dependencies without rewriting project files.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

command -v node >/dev/null 2>&1 || { echo "Node.js 18 or newer is required." >&2; exit 1; }
command -v npm >/dev/null 2>&1 || { echo "npm is required." >&2; exit 1; }

node_version="$(node -p 'Number(process.versions.node.split(".")[0])')"
if (( node_version < 18 )); then
  echo "Node.js 18 or newer is required (found $(node --version))." >&2
  exit 1
fi

npm ci --ignore-scripts
printf '\nDependencies are installed. Configure .env, then run: npm start\n'
