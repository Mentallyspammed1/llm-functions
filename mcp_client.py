#!/usr/bin/env python3
"""
MCP Client for Enhanced Local MCP Tool Server (mts.py v4.2)

Supports:
  - HTTP JSON-RPC 2.0 (POST /)
  - SSE transport (GET /sse + POST /messages?client_id=...)
  - Bearer token authentication
  - Interactive mode and one-shot commands

Usage:
  # One-shot tool call via JSON-RPC
  python3 mcp_client.py call ping --args '{}'

  # List tools
  python3 mcp_client.py list

  # Interactive mode
  python3 mcp_client.py interactive

  # SSE mode
  python3 mcp_client.py --transport sse call ping --args '{}'

Environment:
  MCP_CLIENT_URL        Server base URL (default: http://127.0.0.1:8000)
  MCP_CLIENT_TOKEN      Bearer token (default: from .env or empty)
  MCP_CLIENT_TRANSPORT  jsonrpc or sse (default: jsonrpc)
"""

import argparse
import http.client
import json
import os
import sys
import uuid
import urllib.request
import urllib.parse
import urllib.error
import threading
import time
import signal
from typing import Any, Dict, Optional, List


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_env(path: str = ".env") -> Dict[str, str]:
    """Load simple KEY=VALUE env file (no exports)."""
    env: Dict[str, str] = {}
    if not os.path.exists(path):
        return env
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = load_env()

DEFAULT_URL = os.environ.get("MCP_CLIENT_URL", ENV.get("MCP_BIND_HOST", "127.0.0.1") + ":" + ENV.get("MCP_HTTP_PORT", "8000"))
if not DEFAULT_URL.startswith("http"):
    DEFAULT_URL = "http://" + DEFAULT_URL

DEFAULT_TOKEN = os.environ.get("MCP_CLIENT_TOKEN", ENV.get("MCP_API_TOKEN", ""))
DEFAULT_TRANSPORT = os.environ.get("MCP_CLIENT_TRANSPORT", "jsonrpc")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

class MCPError(Exception):
    pass


class MCPClient:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        token: str = DEFAULT_TOKEN,
        transport: str = DEFAULT_TRANSPORT,
        timeout: int = 30,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.transport = transport
        self.timeout = timeout
        self._sse_client_id: Optional[str] = None
        self._sse_thread: Optional[threading.Thread] = None
        self._sse_stop = threading.Event()
        self._sse_messages: List[str] = []
        self._sse_lock = threading.Lock()
        self._sse_resp = None
        self._sse_conn = None

    # -- auth headers -------------------------------------------------------
    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if extra:
            h.update(extra)
        return h

    # -- JSON-RPC -----------------------------------------------------------
    def jsonrpc_call(self, method: str, params: Optional[Dict[str, Any]] = None, rpc_id: Optional[str] = None) -> Dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": rpc_id or str(uuid.uuid4()),
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/",
            data=data,
            headers=self._headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise MCPError(f"HTTP {e.code}: {body}") from e
        except Exception as e:
            raise MCPError(f"Request failed: {e}") from e

    def jsonrpc_tool(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        # Use the simple tool-call shape the server accepts:
        # {"tool": "<name>", "args": {...}}
        # Also supports full JSON-RPC 2.0 via jsonrpc_call() if needed.
        payload = {
            "tool": tool,
            "args": args,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/",
            data=data,
            headers=self._headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise MCPError(f"HTTP {e.code}: {body}") from e
        except Exception as e:
            raise MCPError(f"Request failed: {e}") from e

    # -- SSE ----------------------------------------------------------------
    def _parse_host(self) -> tuple:
        """Return (host, port, is_ssl) from base_url."""
        url = self.base_url
        is_ssl = url.startswith("https://")
        url = url.replace("https://", "").replace("http://", "")
        if "/" in url:
            url = url.split("/", 1)[0]
        if ":" in url:
            host, port = url.split(":", 1)
            port = int(port)
        else:
            host = url
            port = 443 if is_ssl else 80
        return host, port, is_ssl

    def sse_connect(self) -> str:
        """Open SSE connection via http.client, return client_id."""
        host, port, is_ssl = self._parse_host()
        conn = http.client.HTTPSConnection(host, port, timeout=self.timeout) if is_ssl else http.client.HTTPConnection(host, port, timeout=self.timeout)
        try:
            headers = self._headers({"Accept": "text/event-stream", "Cache-Control": "no-cache"})
            conn.request("GET", "/sse", headers=headers)
            resp = conn.getresponse()
            if resp.status != 200:
                body = resp.read().decode("utf-8", errors="replace")
                raise MCPError(f"SSE connect failed HTTP {resp.status}: {body}")
        except MCPError:
            raise
        except Exception as e:
            raise MCPError(f"SSE connect failed: {e}") from e

        # Read the handshake line(s)
        # Expected: "event: endpoint" then "data: /messages?client_id=<UUID>"
        client_id = None
        while True:
            line = resp.readline().decode("utf-8", errors="replace").strip()
            if not line:
                break
            if line.startswith("data: "):
                data_val = line[6:].strip()
                # Extract client_id from "/messages?client_id=<UUID>"
                if "client_id=" in data_val:
                    client_id = data_val.split("client_id=", 1)[1].split("&")[0].strip()
                else:
                    client_id = data_val
                break

        if not client_id:
            resp.close()
            raise MCPError("SSE handshake did not return a client_id")

        self._sse_client_id = client_id
        self._sse_resp = resp
        self._sse_conn = conn
        self._sse_stop.clear()
        self._sse_thread = threading.Thread(target=self._sse_reader, daemon=True)
        self._sse_thread.start()
        return client_id

    def _sse_reader(self) -> None:
        try:
            while not self._sse_stop.is_set():
                line = self._sse_resp.readline()
                if not line:
                    break
                line = line.decode("utf-8", errors="replace").strip()
                if line.startswith("data: "):
                    with self._sse_lock:
                        self._sse_messages.append(line[6:].strip())
        except Exception:
            pass
        finally:
            try:
                self._sse_resp.close()
            except Exception:
                pass

    def sse_call(self, tool: str, args: Dict[str, Any], wait: float = 5.0) -> Dict[str, Any]:
        if not self._sse_client_id:
            self.sse_connect()

        path = f"/messages?client_id={self._sse_client_id}"
        payload = {"tool": tool, "args": args}
        data = json.dumps(payload).encode("utf-8")
        host, port, is_ssl = self._parse_host()
        conn = http.client.HTTPSConnection(host, port, timeout=self.timeout) if is_ssl else http.client.HTTPConnection(host, port, timeout=self.timeout)
        try:
            headers = self._headers()
            conn.request("POST", path, body=data, headers=headers)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            if resp.status != 202:
                raise MCPError(f"SSE call failed HTTP {resp.status}: {body}")
            try:
                ack = json.loads(body)
            except json.JSONDecodeError:
                ack = {"accepted": True, "raw": body}
        except MCPError:
            raise
        except Exception as e:
            raise MCPError(f"SSE call failed: {e}") from e
        finally:
            try:
                conn.close()
            except Exception:
                pass

        # Wait for result on SSE stream
        deadline = time.time() + wait
        while time.time() < deadline:
            with self._sse_lock:
                if self._sse_messages:
                    msg = self._sse_messages.pop(0)
                    try:
                        return json.loads(msg)
                    except json.JSONDecodeError:
                        return {"raw": msg}
            time.sleep(0.1)

        raise MCPError("SSE result timeout")

    def sse_close(self) -> None:
        self._sse_stop.set()
        if self._sse_thread and self._sse_thread.is_alive():
            self._sse_thread.join(timeout=2)
        try:
            if self._sse_resp:
                self._sse_resp.close()
        except Exception:
            pass
        try:
            if self._sse_conn:
                self._sse_conn.close()
        except Exception:
            pass

    # -- Unified ------------------------------------------------------------
    def list_tools(self) -> List[Dict[str, Any]]:
        if self.transport == "sse":
            # SSE doesn't have a list endpoint; fall back to JSON-RPC GET /tools
            pass
        req = urllib.request.Request(
            self.base_url + "/tools",
            headers=self._headers(),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                tools_raw = data.get("tools", {})
                # Server returns tools as a dict keyed by name; normalize to list
                if isinstance(tools_raw, dict):
                    result = []
                    for name, spec in tools_raw.items():
                        if isinstance(spec, dict):
                            entry = dict(spec)
                            entry["name"] = name
                            result.append(entry)
                        else:
                            result.append({"name": name, "description": str(spec)})
                    return result
                return tools_raw if isinstance(tools_raw, list) else []
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise MCPError(f"List tools failed HTTP {e.code}: {body}") from e
        except Exception as e:
            raise MCPError(f"List tools failed: {e}") from e

    def health(self) -> Dict[str, Any]:
        req = urllib.request.Request(
            self.base_url + "/health",
            headers=self._headers(),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise MCPError(f"Health failed HTTP {e.code}: {body}") from e
        except Exception as e:
            raise MCPError(f"Health failed: {e}") from e

    def call_tool(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if self.transport == "sse":
            return self.sse_call(tool, args)
        return self.jsonrpc_tool(tool, args)


# ---------------------------------------------------------------------------
# Pretty printing
# ---------------------------------------------------------------------------

def print_json(obj: Any, indent: int = 2) -> None:
    print(json.dumps(obj, indent=indent, ensure_ascii=False))


def print_tools(tools: List[Dict[str, Any]]) -> None:
    if not tools:
        print("No tools available.")
        return
    print(f"\n{'Tool':<32} {'Parameters':<40}")
    print("-" * 72)
    for t in tools:
        name = t.get("name", t.get("tool", "?"))
        # Server returns param specs like {"query": "str", "max_results": "int=5"}
        params = {k: v for k, v in t.items() if k != "name"}
        param_str = ", ".join(f"{k}={v}" for k, v in list(params.items())[:3])
        if len(params) > 3:
            param_str += f" ... (+{len(params)-3} more)"
        print(f"{name:<32} {param_str:<40}")
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_health(client: MCPClient, args: argparse.Namespace) -> int:
    try:
        h = client.health()
        print_json(h)
        return 0
    except MCPError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_list(client: MCPClient, args: argparse.Namespace) -> int:
    try:
        tools = client.list_tools()
        print_tools(tools)
        return 0
    except MCPError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_call(client: MCPClient, args: argparse.Namespace) -> int:
    try:
        tool_args: Dict[str, Any] = {}
        if args.args:
            try:
                tool_args = json.loads(args.args)
            except json.JSONDecodeError as e:
                print(f"Invalid --args JSON: {e}", file=sys.stderr)
                return 1
        result = client.call_tool(args.tool, tool_args)
        print_json(result)
        return 0
    except MCPError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_interactive(client: MCPClient, args: argparse.Namespace) -> int:
    print(f"MCP Client connected to {client.base_url} (transport: {client.transport})")
    print("Commands: list, health, call <tool> [args], quit/exit")
    print("Type 'help' for more info.\n")

    while True:
        try:
            line = input("mcp> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            return 0

        if not line:
            continue
        parts = line.split(None, 1)
        cmd = parts[0].lower()
        rest = parts[1] if len(parts) > 1 else ""

        if cmd in ("quit", "exit", "q"):
            print("Goodbye!")
            return 0
        if cmd == "help":
            print("  list                          - list available tools")
            print("  health                        - server health check")
            print("  call <tool> <json args>       - call a tool (e.g. call ping {})")
            print("  quit / exit                   - exit client")
            continue
        if cmd == "list":
            try:
                print_tools(client.list_tools())
            except MCPError as e:
                print(f"Error: {e}")
            continue
        if cmd == "health":
            try:
                print_json(client.health())
            except MCPError as e:
                print(f"Error: {e}")
            continue
        if cmd == "call":
            if not rest:
                print("Usage: call <tool> <json args>")
                continue
            sub = rest.split(None, 1)
            tool = sub[0]
            args_str = sub[1] if len(sub) > 1 else "{}"
            try:
                tool_args = json.loads(args_str)
            except json.JSONDecodeError as e:
                print(f"Invalid JSON args: {e}")
                continue
            try:
                result = client.call_tool(tool, tool_args)
                print_json(result)
            except MCPError as e:
                print(f"Error: {e}")
            continue
        print(f"Unknown command: {cmd}. Type 'help'.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MCP Client for mts.py v4.2")
    p.add_argument("--url", default=DEFAULT_URL, help="Server base URL")
    p.add_argument("--token", default=DEFAULT_TOKEN, help="Bearer auth token")
    p.add_argument("--transport", choices=["jsonrpc", "sse"], default=DEFAULT_TRANSPORT, help="Transport")
    p.add_argument("--timeout", type=int, default=30, help="Request timeout seconds")

    sub = p.add_subparsers(dest="command", help="Command")

    sub.add_parser("health", help="Server health check")
    sub.add_parser("list", help="List available tools")

    call_p = sub.add_parser("call", help="Call a tool")
    call_p.add_argument("tool", help="Tool name")
    call_p.add_argument("--args", default="{}", help="JSON arguments string")

    sub.add_parser("interactive", help="Interactive REPL")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 1

    client = MCPClient(
        base_url=args.url,
        token=args.token,
        transport=args.transport,
        timeout=args.timeout,
    )

    if args.command == "health":
        return cmd_health(client, args)
    if args.command == "list":
        return cmd_list(client, args)
    if args.command == "call":
        return cmd_call(client, args)
    if args.command == "interactive":
        return cmd_interactive(client, args)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
