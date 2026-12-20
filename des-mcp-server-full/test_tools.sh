#!/usr/bin/env bash
# Run offline unit and authenticated-server integration tests. Does not kill or
# signal any host process and never calls arbitrary MCP tools against a live PID.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
exec npm test
