#!/usr/bin/env python3
"""
MCP stdio proxy for mts.py (Enhanced Local MCP Tool Server v4.2).
Implements standard MCP over stdin/stdout and proxies to mts.py HTTP endpoints.
"""
import json
import sys
import os
import urllib.request
import urllib.error
from typing import Any, Dict, Optional

MTS_BASE = os.environ.get("MTS_BASE", "http://127.0.0.1:8000")
MTS_TOKEN = os.environ.get("MCP_API_TOKEN", "819bcf56c1ec764ae3b7c739b01bbbfc")


def mts_request(method: str, path: str, body: Optional[dict] = None, timeout: int = 30) -> dict:
    """Make an authenticated request to mts.py."""
    url = f"{MTS_BASE}{path}"
    data = None
    headers = {
        "Authorization": f"Bearer {MTS_TOKEN}",
        "Accept": "application/json",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"error": f"HTTP {e.code}", "detail": raw}
    except Exception as e:
        return {"error": str(e)}


def handle_initialize(params: dict) -> dict:
    """MCP initialize handshake."""
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {
            "tools": {},
        },
        "serverInfo": {
            "name": "mts-local-tools",
            "version": "4.2.0",
        },
    }


def handle_tools_list() -> dict:
    """Fetch tool catalog from mts.py /tools and convert to MCP format."""
    resp = mts_request("GET", "/tools")
    if "error" in resp:
        return {"tools": []}

    # mts.py /tools returns a list of strings or dicts; normalize to MCP Tool objects
    raw_tools = resp if isinstance(resp, list) else resp.get("tools", [])
    mcp_tools = []
    for t in raw_tools:
        if isinstance(t, dict):
            name = t.get("name") or t.get("tool") or str(t)
            description = t.get("description", "")
            input_schema = t.get("inputSchema", t.get("args_schema", {"type": "object", "properties": {}}))
        else:
            name = str(t)
            description = ""
            input_schema = {"type": "object", "properties": {}}
        mcp_tools.append({
            "name": name,
            "description": description,
            "inputSchema": input_schema,
        })
    return {"tools": mcp_tools}


def handle_tools_call(params: dict) -> dict:
    """Proxy an MCP tools/call to mts.py POST /."""
    name = params.get("name", "")
    arguments = params.get("arguments", {}) or {}

    resp = mts_request("POST", "/", {"tool": name, "args": arguments})
    if "error" in resp:
        return {
            "isError": True,
            "content": [{"type": "text", "text": json.dumps(resp, indent=2)}],
        }

    return {
        "content": [{"type": "text", "text": json.dumps(resp, indent=2)}],
    }


def send(obj: dict):
    """Write a JSON-RPC response to stdout."""
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def read_line() -> Optional[str]:
    """Read one line from stdin."""
    line = sys.stdin.readline()
    if not line:
        return None
    return line.strip()


def main():
    # MCP stdio loop: read JSON-RPC from stdin, write responses to stdout
    while True:
        line = read_line()
        if line is None:
            break

        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method", "")
        params = msg.get("params", {}) or {}
        msg_id = msg.get("id")

        # Notifications have no id; we still acknowledge where needed
        if method == "initialize":
            result = handle_initialize(params)
            send({"jsonrpc": "2.0", "id": msg_id, "result": result})

        elif method == "initialized":
            # Notification: no response required
            pass

        elif method == "tools/list":
            result = handle_tools_list()
            send({"jsonrpc": "2.0", "id": msg_id, "result": result})

        elif method == "tools/call":
            result = handle_tools_call(params)
            send({"jsonrpc": "2.0", "id": msg_id, "result": result})

        else:
            if msg_id is not None:
                send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })


if __name__ == "__main__":
    main()
