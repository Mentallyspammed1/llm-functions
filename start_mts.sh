#!/data/data/com.termux/files/usr/bin/bash
#
# MCP Tool Server Startup Script
# Loads .env config and starts mts.py in the background
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

ENV_FILE=".env"
PID_FILE="mts.pid"
LOG_FILE="mts.log"

# Load environment variables from .env if it exists
if [ -f "$ENV_FILE" ]; then
    echo "[INFO] Loading config from $ENV_FILE"
    set -a
    . "$ENV_FILE"
    set +a
else
    echo "[WARN] $ENV_FILE not found - using defaults"
fi

# Stop any existing server
if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE")
    if kill -0 "$OLD_PID" 2>/dev/null; then
        echo "[INFO] Stopping existing server (PID: $OLD_PID)"
        kill "$OLD_PID" 2>/dev/null || true
        sleep 2
        kill -9 "$OLD_PID" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
fi

# Start the server
echo "[INFO] Starting MCP Tool Server on ${MCP_BIND_HOST:-0.0.0.0}:${MCP_HTTP_PORT:-8000}"
echo "[INFO] Auth required: ${MCP_REQUIRE_AUTH:-false}"
nohup python3 mts.py --port "${MCP_HTTP_PORT:-8000}" > "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"

NEW_PID=$(cat "$PID_FILE")
echo "[INFO] Server started with PID: $NEW_PID"
echo "[INFO] Logs: $LOG_FILE"
echo "[INFO] Wait 3 seconds for startup..."
sleep 3

# Verify it's running
if kill -0 "$NEW_PID" 2>/dev/null; then
    echo "[SUCCESS] MCP Tool Server is running (PID: $NEW_PID)"
    echo "[INFO] Health: curl http://${MCP_BIND_HOST:-127.0.0.1}:${MCP_HTTP_PORT:-8000}/health"
else
    echo "[ERROR] Server failed to start. Check $LOG_FILE"
    exit 1
fi
