#!/usr/bin/env python3
# ==============================================================================
# web_interact.py — Pyrmethus Web Page Interactor v2.0.0
# argc/aichat compatible · Termux · Secure web page fetching, clicking, forms & multi-step flows
#
# @describe Fetch web pages, click links, fill forms, extract elements, and run multi-step navigation flows.
#
# @meta require-tools aichat
#
# @option --url! <STRING>                Target URL to fetch (required for single actions)
# @option --method <STRING>              HTTP method: GET, POST, HEAD, OPTIONS (default: GET)
# @option --timeout <DURATION>           Request timeout (e.g. 10s, 30s, 1m) (default: 30s)
# @option --user-agent <STRING>          Custom User-Agent header string
# @option --header <KEY:VALUE>           Custom HTTP header (repeatable)
# @option --data <STRING>                Request body payload for POST/PUT/PATCH
# @option --extract <JSONPATH>           JSONPath dotted expression to extract data
# @option --output-format <FORMAT>       Output format: text, json, csv (default: text)
# @option --max-bytes <INT>              Maximum response bytes to capture (default: 10485760)
# @option --working-dir <PATH>           Working directory (default: current dir)
# @option --click <STRING>               Click a link matching text, URL substring, or index (e.g. "0", "Login")
# @option --fill <KEY=VALUE>             Form field to fill (repeatable, used with --click or --submit)
# @option --submit <STRING>              Submit a form matching action URL, button text, or index
# @option --selector <CSS>               CSS selector to extract element content (regex-based fallback)
# @option --wait <DURATION>              Wait/sleep duration before next action (e.g. 2s)
# @option --steps <FILE>                 JSON file defining a multi-step workflow
# @option --steps-json <JSON>            Inline JSON multi-step workflow
# @option --history                      Show navigation history for current session
# @option --back                         Go back one page in session history
# @option --forward                      Go forward one page in session history
# @option --session-id <STRING>          Session identifier for state persistence (default: default)
# @option --screenshot <PATH>            Save page screenshot placeholder (requires external tool)
# @option --proxy <URL>                  Proxy server URL (http://host:port or socks5://...)
# @option --auth <USER:PASS>             Basic authentication credentials
# @option --rate-limit <FLOAT>           Minimum seconds between requests (default: 0)
# @option --referer <URL>                Referer header to send with requests
# @option --output-file <PATH>           Write output to file instead of stdout
# @option --list-links                   List detected links on the page and exit
# @option --list-forms                   List detected forms on the page and exit
# @flag   --title                        Extract <title> and meta tags into output
# @flag   --meta                         Extract <meta> tags into output
# @option --connect-timeout <DURATION>   Connection timeout (e.g. 5s, 10s)
# @option --max-time <DURATION>          Maximum total transfer time (e.g. 30s, 2m)
# @option --max-redirects <INT>          Maximum number of HTTP redirects to follow
# @option --cookie-file <PATH>           Load cookies from Netscape-style cookie file
# @option --cookie-jar <PATH>            Save cookies to Netscape-style cookie file
# @option --dump-header <PATH>           Write raw response headers to this file
# @flag   --compressed                   Request compressed response (gzip/deflate)
# @flag   --include                       Include response headers in body output
# @option --auth-type <TYPE>             Auth type: basic or bearer (default: basic)
# @option --limit-rate <STRING>          Limit transfer rate (e.g. 100k, 1M)
# @flag   --no-keepalive                 Disable TCP keepalive
# @option --interface <STRING>           Bind to specific network interface
# @option --stdin <STRING>               Stdin content to pipe to request body
# @flag   --follow-redirects             Follow HTTP redirects (default: true)
# @flag   --no-verify-ssl                 Disable SSL certificate verification
# @flag   --use-cache                     Enable result caching for identical requests
# @flag   --no-color                      Disable ANSI colour output
# @flag   --strip-ansi                    Strip ANSI codes from output before returning
# @flag   --verbose                       Show extra debug info
# @flag   --dry-run                       Show what would be executed without running
# @flag   --clear-session                 Clear session state before starting
#
# @env LLM_OUTPUT=/dev/stdout            Output path for LLM integration
# @env LLM_TOOL_CACHE_TTL=1h             Optional cache TTL override when --use-cache is enabled
# @env WEB_INTERACT_MAX_BYTES            Maximum response bytes to capture (default: 10MB)
# @env WEB_INTERACT_UI_LINES=20          Maximum lines shown in the interactive stderr preview
# @env WEB_INTERACT_SESSION_DIR          Directory for session state files (default: ~/.cache/web_interact)
# ==============================================================================

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Optional, Union
from urllib.parse import urlparse, urljoin, parse_qs, urlencode

__version__ = "2.0.0"
__all__ = [
    "ToolCache",
    "ToolError",
    "__version__",
    "execute_tool",
    "run",
    "run_command_full",
    "sanitize_path",
]

# ==============================================================================
# SECTION 1: Exit Codes & Exception Models
# ==============================================================================

EXIT_SUCCESS = 0
EXIT_ERROR = 1
EXIT_FILE_NOT_FOUND = 2
EXIT_TIMEOUT = 124
EXIT_PERMISSION_DENIED = 126
EXIT_INVALID_INPUT = 127
EXIT_INTERRUPTED = 130

_DEFAULT_MAX_BYTES = 10 * 1024 * 1024


def _positive_int_env(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.environ.get(name, default))
        return max(minimum, value)
    except (TypeError, ValueError):
        return default


MAX_BYTES = _positive_int_env("WEB_INTERACT_MAX_BYTES", _DEFAULT_MAX_BYTES)


class ToolError(Exception):
    def __init__(
        self,
        message: str,
        exit_code: int = EXIT_ERROR,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": False,
            "error": self.message,
            "exit_code": self.exit_code,
            **self.details,
        }


class ToolJSONEncoder(json.JSONEncoder):
    def default(self, obj: Any) -> Any:
        if isinstance(obj, Path):
            return str(obj)
        if isinstance(obj, Enum):
            return obj.value
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()
        if isinstance(obj, timedelta):
            return obj.total_seconds()
        if isinstance(obj, bytes):
            return obj.decode("utf-8", errors="replace")
        if isinstance(obj, (set, frozenset)):
            return sorted(obj, key=str)
        if hasattr(obj, "to_dict") and callable(obj.to_dict):
            return obj.to_dict()
        try:
            return super().default(obj)
        except TypeError:
            return str(obj)


# ==============================================================================
# SECTION 2: Terminal Color Palette & UI Helpers
# ==============================================================================

NEON_PINK = "\033[38;5;198m"
NEON_CYAN = "\033[38;5;51m"
NEON_GREEN = "\033[38;5;46m"
NEON_ORANGE = "\033[38;5;202m"
NEON_PURPLE = "\033[38;5;129m"
NEON_YELLOW = "\033[38;5;226m"
NEON_RED = "\033[38;5;196m"
NEON_BLUE = "\033[38;5;33m"
NEON_MAGENTA = "\033[38;5;201m"
NEON_LIME = "\033[38;5;82m"
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"

GLOW_CYAN = NEON_CYAN + BOLD
GLOW_GREEN = NEON_GREEN + BOLD
GLOW_RED = NEON_RED + BOLD
GLOW_YELLOW = NEON_YELLOW + BOLD
GLOW_PINK = NEON_PINK + BOLD

BOX_TL = "╭"
BOX_TR = "╮"
BOX_BL = "╰"
BOX_BR = "╯"
BOX_V = "│"
BOX_H = "─"
BOX_LT = "├"
BOX_RT = "┤"

_COLOR_OVERRIDE: Optional[bool] = None

_ANSI_RE = re.compile(
    r"(?:"
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|"
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|"
    r"\x1b[@-Z]"
    r"|"
    r"\x1b\\"
    r")"
)


def _strip_ansi(text: str) -> str:
    if not text or "\x1b" not in text:
        return text
    return _ANSI_RE.sub("", text)


def _is_tty() -> bool:
    try:
        return sys.stderr.isatty() and os.environ.get("TERM", "").lower() not in (
            "dumb",
            "",
        )
    except (AttributeError, ValueError):
        return False


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "y",
        "on",
    }


def _color_enabled() -> bool:
    if _COLOR_OVERRIDE is not None:
        return _COLOR_OVERRIDE
    if "NO_COLOR" in os.environ:
        return False
    if _env_truthy("FORCE_COLOR"):
        return True
    return _is_tty()


def _cprint(text: str, end: str = "\n", file: Any = None) -> None:
    target = file or sys.stderr
    if not _color_enabled():
        text = _strip_ansi(text)
    try:
        print(text, end=end, flush=True, file=target)
    except (BrokenPipeError, OSError):
        pass


def get_width() -> int:
    try:
        cols = os.get_terminal_size(sys.stderr.fileno()).columns
        return max(40, min(cols, 120))
    except (OSError, AttributeError, ValueError):
        return 80


@contextmanager
def _color_context(no_color: bool) -> Iterator[None]:
    global _COLOR_OVERRIDE
    previous = _COLOR_OVERRIDE
    _COLOR_OVERRIDE = False if no_color else None
    try:
        yield
    finally:
        _COLOR_OVERRIDE = previous


# ==============================================================================
# SECTION 3: Agent & Environment Helpers
# ==============================================================================


def get_agent_var(name: str, default: str = "") -> str:
    env_name = f"LLM_AGENT_VAR_{name.upper()}"
    return os.environ.get(env_name, default)


def get_builtin_var(name: str) -> Optional[str]:
    env_name = f"LLM_AGENT_VAR_{name}"
    return os.environ.get(env_name)


def get_execution_context() -> dict[str, Any]:
    termux_prefix = os.environ.get("PREFIX", "")
    return {
        "tool_name": os.environ.get("LLM_TOOL_NAME"),
        "cache_dir": os.environ.get("LLM_TOOL_CACHE_DIR"),
        "root_dir": os.environ.get("LLM_ROOT_DIR"),
        "output_path": os.environ.get("LLM_OUTPUT"),
        "cwd": get_builtin_var("__cwd__") or os.getcwd(),
        "termux_prefix": termux_prefix,
        "is_termux": "com.termux" in termux_prefix
        or Path("/data/data/com.termux").exists(),
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "os_name": os.name,
        "pid": os.getpid(),
    }


_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_env_vars(
    env_vars: Optional[list[str]], warnings: Optional[list[str]] = None
) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not env_vars:
        return parsed
    for item in env_vars:
        if not item or "=" not in item:
            if warnings is not None:
                warnings.append(
                    f"Ignoring invalid --env value: {item!r} (expected KEY=VALUE)."
                )
            continue
        key, val = item.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            if warnings is not None:
                warnings.append(f"Ignoring invalid environment variable name: {key!r}.")
            continue
        parsed[key] = val
    return parsed


def sanitize_path() -> None:
    raw = os.environ.get("PATH", "")
    parts = []
    seen = set()
    for p in raw.split(os.pathsep):
        if not p:
            continue
        norm = os.path.normpath(p)
        if norm in seen:
            continue
        if (
            norm.endswith(os.path.join("llm-functions", "bin"))
            or os.path.basename(norm) == "llm-functions-bin"
        ):
            continue
        seen.add(norm)
        parts.append(p)
    os.environ["PATH"] = os.pathsep.join(parts)


# ==============================================================================
# SECTION 4: Native Caching & Signal Handlers
# ==============================================================================


class ToolCache:
    SCHEMA_VERSION = 2

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        if cache_dir:
            self.cache_dir = Path(cache_dir)
        elif "LLM_TOOL_CACHE_DIR" in os.environ:
            self.cache_dir = Path(os.environ["LLM_TOOL_CACHE_DIR"])
        else:
            self.cache_dir = Path.home() / ".cache" / "aichat_tools"

        self._disabled = False
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._disabled = True

    def _make_key(self, key_data: str) -> str:
        return hashlib.sha256(key_data.encode("utf-8")).hexdigest()

    def _cache_path(self, key_data: str) -> Path:
        return self.cache_dir / f"{self._make_key(key_data)}.json"

    def get(self, key_data: str, ttl_seconds: float = 3600.0) -> Optional[Any]:
        if self._disabled:
            return None
        cache_file = self._cache_path(key_data)
        try:
            st = cache_file.stat()
        except OSError:
            return None
        if time.time() - st.st_mtime > ttl_seconds:
            try:
                cache_file.unlink()
            except OSError:
                pass
            return None
        try:
            with open(cache_file, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            if not isinstance(payload, dict):
                return None
            if payload.get("schema") != self.SCHEMA_VERSION:
                return None
            return payload.get("value")
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    def set(self, key_data: str, value: Any) -> None:
        if self._disabled:
            return
        cache_file = self._cache_path(key_data)
        tmp_file = cache_file.with_name(
            f"{cache_file.name}.tmp.{os.getpid()}.{time.time_ns()}"
        )
        try:
            payload = {
                "schema": self.SCHEMA_VERSION,
                "created": time.time(),
                "value": value,
            }
            with open(tmp_file, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False, cls=ToolJSONEncoder)
            tmp_file.replace(cache_file)
        except (OSError, TypeError, ValueError):
            try:
                tmp_file.unlink()
            except OSError:
                pass

    def clear(self) -> int:
        if self._disabled:
            return 0
        count = 0
        try:
            for f in self.cache_dir.glob("*.json"):
                try:
                    f.unlink()
                    count += 1
                except OSError:
                    pass
        except OSError:
            pass
        return count


# ==============================================================================
# SECTION 5: Session Management (click / back / forward / state)
# ==============================================================================


class WebSession:
    """Lightweight in-memory + disk session with proper back/forward stacks."""

    def __init__(self, session_id: str, session_dir: Optional[Path] = None) -> None:
        self.session_id = session_id
        if session_dir:
            self.session_dir = Path(session_dir)
        else:
            env_dir = os.environ.get("WEB_INTERACT_SESSION_DIR")
            self.session_dir = (
                Path(env_dir) if env_dir else Path.home() / ".cache" / "web_interact"
            )
        try:
            self.session_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.session_dir = Path(tempfile.gettempdir()) / "web_interact_sessions"
            try:
                self.session_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        self.state_file = self.session_dir / f"{session_id}.json"
        self.back_stack: list[dict[str, Any]] = []
        self.forward_stack: list[dict[str, Any]] = []
        self.current: Optional[dict[str, Any]] = None
        self.visited: set[str] = set()
        self.cookies: dict[str, str] = {}
        self._load()

    def _path(self) -> Path:
        return self.state_file

    def _load(self) -> None:
        try:
            with open(self._path(), "r", encoding="utf-8") as fp:
                data = json.load(fp)
            self.back_stack = data.get("back_stack", [])
            self.forward_stack = data.get("forward_stack", [])
            self.current = data.get("current")
            self.visited = set(data.get("visited", []))
            self.cookies = data.get("cookies", {})
        except (OSError, json.JSONDecodeError, ValueError):
            self.back_stack = []
            self.forward_stack = []
            self.current = None
            self.visited = set()
            self.cookies = {}

    @property
    def history(self) -> list[dict[str, Any]]:
        """Backward-compatible: full history = back_stack + [current] + forward_stack."""
        return self.back_stack + ([self.current] if self.current else []) + self.forward_stack

    def save(self) -> None:
        try:
            data = {
                "session_id": self.session_id,
                "back_stack": self.back_stack,
                "forward_stack": self.forward_stack,
                "current": self.current,
                "visited": sorted(self.visited),
                "cookies": self.cookies,
                "updated": datetime.now().astimezone().isoformat(),
            }
            tmp = self._path().with_name(
                f"{self._path().name}.tmp.{os.getpid()}.{time.time_ns()}"
            )
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(data, fp, indent=2, ensure_ascii=False)
            tmp.replace(self._path())
        except OSError:
            pass

    def push(self, entry: dict[str, Any]) -> None:
        url = entry.get("url", "")
        if url:
            self.visited.add(url)
        # Navigating to a new page clears the forward stack
        if self.current is not None:
            self.back_stack.append(self.current)
        # Cap back stack length
        if len(self.back_stack) > 200:
            self.back_stack = self.back_stack[-200:]
        self.forward_stack = []
        self.current = entry
        self.save()

    def back(self) -> Optional[dict[str, Any]]:
        if not self.back_stack:
            return None
        # Move current to forward stack, pop back stack as new current
        if self.current is not None:
            self.forward_stack.append(self.current)
        self.current = self.back_stack.pop()
        self.save()
        return self.current

    def forward(self) -> Optional[dict[str, Any]]:
        if not self.forward_stack:
            return self.current
        # Move current to back stack, pop forward stack as new current
        if self.current is not None:
            self.back_stack.append(self.current)
        self.current = self.forward_stack.pop()
        self.save()
        return self.current

    def clear(self) -> None:
        self.back_stack = []
        self.forward_stack = []
        self.current = None
        self.visited = set()
        self.cookies = {}
        try:
            self._path().unlink()
        except OSError:
            pass


def get_session_dir() -> Path:
    env_dir = os.environ.get("WEB_INTERACT_SESSION_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".cache" / "web_interact"


# ==============================================================================
# SECTION 6: Duration Helpers & Parsing
# ==============================================================================

_DURATION_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)$")
_UNIT_MULTIPLIERS: dict[str, float] = {
    "": 1.0, "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
    "ms": 0.001, "msec": 0.001, "msecs": 0.001, "millisecond": 0.001, "milliseconds": 0.001,
    "us": 1e-6, "usec": 1e-6, "microsecond": 1e-6, "microseconds": 1e-6,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
    "d": 86400.0, "day": 86400.0, "days": 86400.0,
    "w": 604800.0, "week": 604800.0, "weeks": 604800.0,
}


def parse_duration(raw: Any, default: Optional[float] = None) -> Optional[float]:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"Invalid duration: {raw!r}")
    if isinstance(raw, (int, float)):
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError(f"Invalid duration: {raw!r}")
        return value
    text = str(raw).strip()
    if not text:
        return default
    m = _DURATION_RE.match(text)
    if not m:
        try:
            value = float(text)
        except ValueError as exc:
            raise ValueError(f"Invalid duration: {raw!r}") from exc
        if not math.isfinite(value):
            raise ValueError(f"Invalid duration: {raw!r}")
        return value
    unit = m.group(2).lower()
    if unit not in _UNIT_MULTIPLIERS:
        raise ValueError(f"Unknown duration unit in: {raw!r}")
    value = float(m.group(1)) * _UNIT_MULTIPLIERS[unit]
    if not math.isfinite(value):
        raise ValueError(f"Invalid duration: {raw!r}")
    return value


def duration_to_seconds(raw: Union[str, int, float, None]) -> float:
    try:
        parsed = parse_duration(raw, default=0.0)
        return float(parsed if parsed is not None else 0.0)
    except (ValueError, TypeError):
        return 0.0


def seconds_to_human(sec: float) -> str:
    if sec < 0.001:
        return f"{sec * 1_000_000:.0f}µs"
    if sec < 1.0:
        return f"{sec * 1000:.0f}ms"
    if sec < 60:
        return f"{sec:.1f}s"
    if sec < 3600:
        return f"{sec / 60:.1f}m"
    if sec < 86400:
        return f"{sec / 3600:.2f}h"
    return f"{sec / 86400:.2f}d"


# ==============================================================================
# SECTION 7: HTML Parsing Helpers (dependency-free)
# ==============================================================================


def _strip_html_tags(html: str) -> str:
    text = re.sub(r"<script.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_title(html: str) -> Optional[str]:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return None


def _extract_links(html: str, base_url: str) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for m in re.finditer(
        r'<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        href = m.group(1).strip()
        text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        absolute = urljoin(base_url, href)
        links.append({"url": absolute, "text": text[:200], "href": href})
    return links


def _extract_forms(html: str, base_url: str) -> list[dict[str, Any]]:
    forms: list[dict[str, Any]] = []
    for fm in re.finditer(
        r"<form[^>]*>(.*?)</form>", html, flags=re.IGNORECASE | re.DOTALL
    ):
        form_html = fm.group(0)
        action_m = re.search(r'action=["\']([^"\']*)["\']', form_html, re.IGNORECASE)
        method_m = re.search(r'method=["\']([^"\']*)["\']', form_html, re.IGNORECASE)
        action = urljoin(base_url, action_m.group(1)) if action_m else base_url
        method = (method_m.group(1) or "GET").upper()
        inputs: list[dict[str, str]] = []
        for im in re.finditer(
            r'<input[^>]+>', form_html, flags=re.IGNORECASE
        ):
            tag = im.group(0)
            name_m = re.search(r'name=["\']([^"\']*)["\']', tag, re.IGNORECASE)
            val_m = re.search(r'value=["\']([^"\']*)["\']', tag, re.IGNORECASE)
            type_m = re.search(r'type=["\']([^"\']*)["\']', tag, re.IGNORECASE)
            inputs.append(
                {
                    "name": name_m.group(1) if name_m else "",
                    "value": val_m.group(1) if val_m else "",
                    "type": (type_m.group(1) or "text").lower(),
                }
            )
        for tm in re.finditer(
            r'<textarea[^>]*name=[\'"]([^\'"]*)\'"[^>]*>(.*?)</textarea>',
            form_html,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            inputs.append(
                {
                    "name": tm.group(1),
                    "value": re.sub(r"<[^>]+>", "", tm.group(2)).strip(),
                    "type": "textarea",
                }
            )
        forms.append({"action": action, "method": method, "inputs": inputs})
    return forms


def _find_form(
    forms: list[dict[str, Any]], submit_target: Optional[str]
) -> Optional[dict[str, Any]]:
    """Find a form by index (integer), action URL substring, or button text."""
    if not forms:
        return None
    if submit_target is None:
        return forms[0]
    # Try integer index
    try:
        idx = int(submit_target)
        if 0 <= idx < len(forms):
            return forms[idx]
    except (ValueError, TypeError):
        pass
    target_lower = submit_target.lower()
    # Match by action URL substring
    for form in forms:
        if target_lower in form.get("action", "").lower():
            return form
    # Match by input/button name or value
    for form in forms:
        for inp in form.get("inputs", []):
            if (
                target_lower in inp.get("name", "").lower()
                or target_lower in inp.get("value", "").lower()
            ):
                return form
    return forms[0]


def _extract_by_selector(html: str, selector: str) -> list[str]:
    """Very naive CSS selector extraction (tag, .class, #id, [attr])."""
    results: list[str] = []
    sel = selector.strip()
    if not sel:
        return results

    # Handle [attr=value]
    attr_m = re.match(r"^\[([^\]]+)\]$", sel)
    if attr_m:
        attr_expr = attr_m.group(1)
        eq_m = re.match(r'^([^=]+)=["\']?([^"\']*)["\']?$', attr_expr)
        if eq_m:
            attr_name, attr_val = eq_m.group(1), eq_m.group(2)
            pattern = rf'<[^>]+\s{attr_name}=["\']{re.escape(attr_val)}["\'][^>]*>'
            for m in re.finditer(pattern, html, re.IGNORECASE):
                results.append(m.group(0))
        return results

    # Handle #id
    id_m = re.match(r"^#([A-Za-z0-9_-]+)$", sel)
    if id_m:
        tag_id = id_m.group(1)
        pattern = rf'<[^>]+\sid=["\']{re.escape(tag_id)}["\'][^>]*>'
        for m in re.finditer(pattern, html, re.IGNORECASE):
            results.append(m.group(0))
        return results

    # Handle .class
    class_m = re.match(r"^\.([A-Za-z0-9_-]+)$", sel)
    if class_m:
        cls = class_m.group(1)
        pattern = rf'<[^>]+\sclass=["\'][^"\']*\b{re.escape(cls)}\b[^"\']*["\'][^>]*>'
        for m in re.finditer(pattern, html, re.IGNORECASE):
            results.append(m.group(0))
        return results

    # Handle tag name
    tag_m = re.match(r"^([A-Za-z][A-Za-z0-9]*)$", sel)
    if tag_m:
        tag = tag_m.group(1)
        pattern = rf"<{tag}\b[^>]*>.*?</{tag}>|<{tag}\b[^>]*/>"
        for m in re.finditer(pattern, html, re.IGNORECASE | re.DOTALL):
            results.append(m.group(0))
        return results

    return results


def _extract_text_from_element(html_fragment: str) -> str:
    return _strip_html_tags(html_fragment)


# ==============================================================================
# SECTION 8: Shell Resolution & Core Execution Engine
# ==============================================================================

logger = logging.getLogger("web_interact")


def _configure_logging(verbose: bool) -> None:
    if verbose:
        logger.setLevel(logging.DEBUG)
        if not logger.handlers:
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(logging.Formatter("[DEBUG %(asctime)s] %(message)s", "%H:%M:%S"))
            logger.addHandler(handler)
            logger.propagate = False
    else:
        logger.setLevel(logging.WARNING)


def _termux_bin() -> str:
    return os.path.join(
        os.environ.get("PREFIX", "/data/data/com.termux/files/usr"), "bin"
    )


def _shell_candidates(shell: str) -> list[str]:
    key = (shell or "").lower()
    if key in {"bash", "sh", "zsh", "dash", "ksh", "fish"}:
        return [
            os.path.join(_termux_bin(), key),
            f"/bin/{key}",
            f"/usr/local/bin/{key}",
            f"/usr/bin/{key}",
            key,
        ]
    return [shell]


def _resolve_shell(shell: str) -> tuple[list[str], Optional[str]]:
    requested = shell or "bash"
    for candidate in _shell_candidates(requested):
        if not candidate:
            continue
        try:
            expanded = Path(candidate).expanduser()
            if expanded.is_file() and os.access(expanded, os.X_OK):
                return [str(expanded), "-c"], None
        except OSError:
            pass
        which = shutil.which(candidate)
        if which:
            return [which, "-c"], None
    fallback = "/bin/sh"
    for candidate in (os.path.join(_termux_bin(), "sh"), "/bin/sh", "sh"):
        try:
            expanded = Path(candidate).expanduser()
            if expanded.is_file() and os.access(expanded, os.X_OK):
                fallback = str(expanded)
                break
        except OSError:
            pass
        which = shutil.which(candidate)
        if which:
            fallback = which
            break
    return [fallback, "-c"], f"Shell '{requested}' not found; falling back to {fallback}."


def _signal_process_group(process: Optional[subprocess.Popen], sig: Optional[int]) -> None:
    if process is None or sig is None or process.poll() is not None:
        return
    try:
        if hasattr(os, "killpg") and hasattr(os, "getpgid"):
            os.killpg(os.getpgid(process.pid), sig)
            return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        if sig == getattr(signal, "SIGTERM", None):
            process.terminate()
        elif sig in (getattr(signal, "SIGKILL", None), 9):
            process.kill()
        elif hasattr(process, "send_signal"):
            process.send_signal(sig)
        else:
            process.kill()
    except (ProcessLookupError, OSError):
        try:
            process.kill()
        except (ProcessLookupError, OSError):
            pass


def _kill_process_group(process: Optional[subprocess.Popen]) -> None:
    if process is None or process.poll() is not None:
        return
    sigkill = getattr(signal, "SIGKILL", None)
    if sigkill is not None:
        _signal_process_group(process, sigkill)
    else:
        try:
            process.kill()
        except (ProcessLookupError, OSError):
            pass


def _terminate_process_group(process: Optional[subprocess.Popen]) -> None:
    if process is None or process.poll() is not None:
        return
    sigterm = getattr(signal, "SIGTERM", None)
    if sigterm is None:
        _kill_process_group(process)
        return
    _signal_process_group(process, sigterm)
    try:
        process.wait(timeout=0.4)
    except subprocess.TimeoutExpired:
        _kill_process_group(process)


def _install_signal_handlers(handler: Any) -> dict[int, Any]:
    old_handlers: dict[int, Any] = {}
    try:
        if threading.current_thread() is not threading.main_thread():
            return old_handlers
    except Exception:
        return old_handlers
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            old_handlers[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):
            pass
    return old_handlers


def _restore_signal_handlers(old_handlers: dict[int, Any]) -> None:
    for sig, old_handler in old_handlers.items():
        try:
            signal.signal(sig, old_handler)
        except (ValueError, OSError):
            pass


def run_command_full(
    cmd: str,
    timeout_sec: Optional[float],
    shell: str = "bash",
    cwd: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
    strip_ansi: bool = False,
    stdin_input: Optional[str] = None,
) -> dict[str, Any]:
    warnings: list[str] = []
    shell_cmd, shell_warning = _resolve_shell(shell)
    if shell_warning:
        warnings.append(shell_warning)

    timeout_val: Optional[float]
    if timeout_sec is None:
        timeout_val = None
    else:
        try:
            timeout_val = float(timeout_sec)
            if not math.isfinite(timeout_val) or timeout_val <= 0:
                warnings.append(
                    "Timeout value is zero, negative, or non-finite; running without timeout."
                )
                timeout_val = None
        except (TypeError, ValueError):
            warnings.append(f"Invalid timeout value {timeout_sec!r}; running without timeout.")
            timeout_val = None

    env = {**os.environ, **(extra_env or {})}

    output = ""
    exit_code = EXIT_ERROR
    truncated = False
    bytes_count = 0
    process: Optional[subprocess.Popen] = None
    received_signal: Optional[int] = None
    timed_out = False

    def _signal_handler(signum: int, frame: Any) -> None:
        nonlocal received_signal
        received_signal = signum
        if process is not None:
            _kill_process_group(process)

    old_handlers = _install_signal_handlers(_signal_handler)

    try:
        with tempfile.TemporaryFile(prefix=".web_interact_", suffix=".out") as out_file:
            popen_kwargs: dict[str, Any] = {
                "stdout": out_file,
                "stderr": subprocess.STDOUT,
                "stdin": subprocess.PIPE if stdin_input is not None else subprocess.DEVNULL,
                "cwd": cwd or None,
                "env": env,
            }
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True

            try:
                process = subprocess.Popen([*shell_cmd, cmd], **popen_kwargs)
            except FileNotFoundError:
                output = f"[Shell binary not found: {shell_cmd[0]}]\n"
                exit_code = EXIT_INVALID_INPUT
            except PermissionError as exc:
                output = f"[Permission denied executing shell: {shell_cmd[0]}: {exc}]\n"
                exit_code = EXIT_PERMISSION_DENIED
            except OSError as exc:
                output = f"[Executor OS error: {exc}]\n"
                exit_code = EXIT_ERROR
            except Exception as exc:
                output = f"[Executor failure: {exc}]\n"
                exit_code = EXIT_ERROR

            if process is not None:
                if stdin_input is not None and process.stdin is not None:
                    try:
                        process.stdin.write(stdin_input.encode("utf-8", errors="replace"))
                        process.stdin.close()
                    except (BrokenPipeError, OSError) as exc:
                        warnings.append(f"Failed to write stdin: {exc}")

                try:
                    process.wait(timeout=timeout_val)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_process_group(process)
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        _kill_process_group(process)
                        try:
                            process.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
                except KeyboardInterrupt:
                    received_signal = getattr(signal, "SIGINT", 2)
                    _kill_process_group(process)
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass
                finally:
                    if process.poll() is None:
                        _kill_process_group(process)
                        try:
                            process.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            pass

                    returncode = process.returncode
                    try:
                        out_file.seek(0)
                        raw_bytes = out_file.read(MAX_BYTES + 1)
                    except OSError as exc:
                        raw_bytes = f"[Failed reading output buffer: {exc}]\n".encode("utf-8")

                    truncated = len(raw_bytes) > MAX_BYTES
                    if truncated:
                        raw_bytes = (
                            raw_bytes[:MAX_BYTES]
                            + b"\n... [Output truncated at output limit]\n"
                        )

                    output = raw_bytes.decode("utf-8", errors="replace")
                    output = output.replace("\r\n", "\n").replace("\r", "\n")
                    bytes_count = len(raw_bytes)

                    if returncode is None:
                        exit_code = EXIT_ERROR
                    elif returncode < 0:
                        exit_code = 128 + abs(returncode)
                    else:
                        exit_code = returncode

                    if timed_out:
                        suffix = timeout_val if timeout_val is not None else 0.0
                        output += f"\n[Timed out after {suffix:.1f}s]\n"
                        exit_code = EXIT_TIMEOUT

                    if received_signal == getattr(signal, "SIGINT", None):
                        output += "\n[Command execution interrupted by user]\n"
                        exit_code = EXIT_INTERRUPTED
                    elif received_signal == getattr(signal, "SIGTERM", None):
                        output += "\n[Command execution terminated]\n"
                        exit_code = 143

    except Exception as exc:
        output = f"[Executor failure: {exc}]\n"
        exit_code = EXIT_ERROR
    finally:
        _restore_signal_handlers(old_handlers)

    if strip_ansi:
        output = _strip_ansi(output)

    if output:
        lines_count = output.count("\n") + (0 if output.endswith("\n") else 1)
        if strip_ansi or bytes_count == 0:
            bytes_count = len(output.encode("utf-8", errors="ignore"))
    else:
        lines_count = 0
        bytes_count = 0

    return {
        "output": output,
        "exit_code": exit_code,
        "warnings": warnings,
        "truncated": truncated,
        "bytes_count": bytes_count,
        "lines_count": lines_count,
        "shell_cmd": shell_cmd,
        "timed_out": timed_out,
    }


def run_command(
    cmd: str,
    timeout_sec: Optional[float],
    shell: str = "bash",
    cwd: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
    strip_ansi: bool = False,
) -> tuple[str, int]:
    result = run_command_full(
        cmd=cmd,
        timeout_sec=timeout_sec,
        shell=shell,
        cwd=cwd,
        extra_env=extra_env,
        strip_ansi=strip_ansi,
    )
    return result["output"], result["exit_code"]


# ==============================================================================
# SECTION 9: Curl Request Builder & Executor
# ==============================================================================


def _find_binary(name: str) -> str:
    prefix = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
    candidates = [
        os.path.join(prefix, "bin", name),
        f"/usr/bin/{name}",
        f"/usr/local/bin/{name}",
    ]
    for c in candidates:
        try:
            if Path(c).is_file() and os.access(c, os.X_OK):
                return c
        except OSError:
            pass
    return shutil.which(name) or name


def _parse_headers(header_list: Optional[list[str]]) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not header_list:
        return headers
    for item in header_list:
        if ":" not in item:
            continue
        key, val = item.split(":", 1)
        headers[key.strip()] = val.strip()
    return headers


def _parse_fill_pairs(fill_list: Optional[list[str]]) -> dict[str, str]:
    data: dict[str, str] = {}
    if not fill_list:
        return data
    for item in fill_list:
        if "=" not in item:
            continue
        key, val = item.split("=", 1)
        data[key.strip()] = val.strip()
    return data


def _parse_set_cookie(header_block: str) -> dict[str, str]:
    """Extract cookies from Set-Cookie response headers."""
    cookies: dict[str, str] = {}
    for line in header_block.split("\n"):
        line = line.strip()
        if line.lower().startswith("set-cookie:"):
            cookie_part = line.split(":", 1)[1].strip()
            # Take the first NAME=VALUE before any semicolon
            pair = cookie_part.split(";", 1)[0].strip()
            if "=" in pair:
                k, v = pair.split("=", 1)
                cookies[k.strip()] = v.strip()
    return cookies


def _resolve_click_target(
    click_target: str, links: list[dict[str, str]]
) -> Optional[dict[str, str]]:
    """Resolve a click target by index (digit) or by text/URL substring match."""
    if not links:
        return None
    # Index-based click: "0", "1", etc.
    try:
        idx = int(click_target.strip())
        if 0 <= idx < len(links):
            return links[idx]
    except (ValueError, TypeError):
        pass
    target_lower = click_target.lower()
    for link in links:
        if target_lower in link["text"].lower() or target_lower in link["url"].lower():
            return link
    return None


def _build_curl_cmd(
    url: str,
    method: str,
    timeout_sec: float,
    user_agent: Optional[str],
    headers: dict[str, str],
    data: Optional[str],
    follow_redirects: bool,
    no_verify_ssl: bool,
    include_headers: bool = True,
    cookies: Optional[dict[str, str]] = None,
    cookie_jar: Optional[str] = None,
    referer: Optional[str] = None,
    proxy: Optional[str] = None,
    auth_header: Optional[str] = None,
    compressed: bool = False,
    max_time: Optional[float] = None,
    max_redirects: Optional[int] = None,
    connect_timeout: Optional[float] = None,
    limit_rate: Optional[str] = None,
    no_keepalive: bool = False,
    interface: Optional[str] = None,
) -> str:
    curl_bin = _find_binary("curl")
    curl_args: list[str] = [curl_bin, "-sS"]

    if not follow_redirects:
        curl_args.append("--no-location")
    else:
        curl_args.append("-L")

    if no_verify_ssl:
        curl_args.append("-k")

    if user_agent:
        curl_args += ["--user-agent", user_agent]

    for key, val in headers.items():
        curl_args += ["-H", f"{key}: {val}"]

    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        curl_args += ["-H", f"Cookie: {cookie_str}"]

    if cookie_jar:
        curl_args += ["--cookie-jar", cookie_jar, "--cookie", cookie_jar]

    if referer:
        curl_args += ["-e", referer]

    if proxy:
        curl_args += ["--proxy", proxy]

    if auth_header:
        curl_args += ["-H", f"Authorization: {auth_header}"]

    if compressed:
        curl_args.append("--compressed")

    if max_time is not None:
        curl_args += ["--max-time", str(int(max_time))]
    else:
        curl_args += ["--max-time", str(int(timeout_sec))]

    if connect_timeout is not None:
        curl_args += ["--connect-timeout", str(int(connect_timeout))]

    if max_redirects is not None:
        curl_args += ["--max-redirs", str(max_redirects)]

    if limit_rate:
        curl_args += ["--limit-rate", limit_rate]

    if no_keepalive:
        curl_args.append("--no-keepalive")

    if interface:
        curl_args += ["--interface", interface]

    if method.upper() != "GET":
        curl_args += ["-X", method.upper()]

    if data is not None:
        curl_args += ["-d", data]

    if include_headers:
        curl_args += ["-D", "-"]

    curl_args += [url]
    return " ".join(shlex.quote(a) for a in curl_args)


def _parse_curl_output(output: str) -> dict[str, Any]:
    header_block = ""
    body = output
    if "\r\n\r\n" in output:
        parts = output.split("\r\n\r\n", 1)
        header_block = parts[0]
        body = parts[1] if len(parts) > 1 else ""
    elif "\n\n" in output:
        parts = output.split("\n\n", 1)
        header_block = parts[0]
        body = parts[1] if len(parts) > 1 else ""

    status_code = None
    content_type = None
    for line in header_block.split("\n"):
        line = line.strip()
        if line.lower().startswith("http/"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    status_code = int(parts[1])
                except ValueError:
                    pass
        elif line.lower().startswith("content-type:"):
            content_type = line.split(":", 1)[1].strip()

    return {
        "header_block": header_block,
        "body": body,
        "status_code": status_code,
        "content_type": content_type,
    }


# ==============================================================================
# SECTION 10: JSONPath & Extraction
# ==============================================================================


def _extract_jsonpath(data: Any, expr: str) -> Any:
    if not expr:
        return data
    current = data
    for part in expr.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            try:
                idx = int(part)
                current = current[idx] if 0 <= idx < len(current) else None
            except (ValueError, IndexError):
                current = None
        else:
            current = None
        if current is None:
            break
    return current


# ==============================================================================
# SECTION 11: Multi-Step Workflow Engine
# ==============================================================================


def _load_steps(steps_file: Optional[str], steps_json: Optional[str]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if steps_json:
        try:
            steps = json.loads(steps_json)
        except json.JSONDecodeError as exc:
            raise ToolError(f"Invalid --steps-json: {exc}", EXIT_INVALID_INPUT)
    elif steps_file:
        try:
            with open(steps_file, "r", encoding="utf-8") as fp:
                steps = json.load(fp)
        except (OSError, json.JSONDecodeError) as exc:
            raise ToolError(f"Cannot load steps file {steps_file!r}: {exc}", EXIT_FILE_NOT_FOUND)
    if not isinstance(steps, list):
        raise ToolError("Steps must be a JSON array", EXIT_INVALID_INPUT)
    return steps


def _execute_step(
    step: dict[str, Any],
    session: WebSession,
    base_url: Optional[str],
    method: str,
    timeout_sec: float,
    user_agent: Optional[str],
    headers: dict[str, str],
    data: Optional[str],
    follow_redirects: bool,
    no_verify_ssl: bool,
    shell: str,
    cwd: Optional[str],
    extra_env: dict[str, str],
    strip_ansi: bool,
    verbose: bool,
    max_bytes_val: int,
    output_format: str,
    extract: Optional[str],
    no_color: bool,
) -> dict[str, Any]:
    action = str(step.get("action", "fetch")).lower()
    url = step.get("url") or base_url or ""
    if not url:
        return {
            "success": False,
            "error": "Step missing url",
            "step": step,
            "exit_code": EXIT_INVALID_INPUT,
        }

    step_timeout = duration_to_seconds(step.get("timeout", timeout_sec))
    step_method = str(step.get("method", method)).upper()
    step_data = step.get("data", data)
    step_headers = {**headers, **_parse_headers(step.get("headers", []))}
    step_ua = step.get("user_agent", user_agent)
    step_follow = bool(step.get("follow_redirects", follow_redirects))
    step_no_ssl = bool(step.get("no_verify_ssl", no_verify_ssl))
    step_cookies = {**session.cookies, **_parse_headers(step.get("cookies", []))}

    wait_before = duration_to_seconds(step.get("wait_before", 0))
    wait_after = duration_to_seconds(step.get("wait_after", 0))

    if wait_before > 0:
        time.sleep(wait_before)

    _enforce_step_rate_limit()

    # Build curl command
    cmd = _build_curl_cmd(
        url=url,
        method=step_method,
        timeout_sec=step_timeout,
        user_agent=step_ua,
        headers=step_headers,
        data=step_data,
        follow_redirects=step_follow,
        no_verify_ssl=step_no_ssl,
        include_headers=True,
        cookies=step_cookies,
        proxy=proxy_url,
        auth_header=auth_header,
        referer=referer or base_url,
    )

    full = run_command_full(
        cmd=cmd,
        timeout_sec=step_timeout + 5.0,
        shell=shell,
        cwd=cwd,
        extra_env=extra_env,
        strip_ansi=strip_ansi,
    )

    step_start = time.monotonic()
    exit_code = int(full.get("exit_code", EXIT_ERROR))
    output = str(full.get("output", ""))
    duration_ms = round((time.monotonic() - step_start) * 1000, 2)
    parsed = _parse_curl_output(output)
    body = parsed["body"]
    status_code = parsed["status_code"]
    content_type = parsed["content_type"]

    # Click handling within step
    click_target = step.get("click")
    if click_target and body:
        links = _extract_links(body, url)
        clicked = _resolve_click_target(str(click_target), links)
        if clicked:
            # Follow the click
            click_cmd = _build_curl_cmd(
                url=clicked["url"],
                method="GET",
                timeout_sec=step_timeout,
                user_agent=step_ua,
                headers=step_headers,
                data=None,
                follow_redirects=step_follow,
                no_verify_ssl=step_no_ssl,
                include_headers=True,
                cookies=step_cookies,
            )
            click_full = run_command_full(
                cmd=click_cmd,
                timeout_sec=step_timeout + 5.0,
                shell=shell,
                cwd=cwd,
                extra_env=extra_env,
                strip_ansi=strip_ansi,
            )
            click_output = str(click_full.get("output", ""))
            click_parsed = _parse_curl_output(click_output)
            body = click_parsed["body"]
            status_code = click_parsed["status_code"]
            content_type = click_parsed["content_type"]
            url = clicked["url"]
            # Update cookies from response
            session.cookies.update(_parse_set_cookie(click_parsed["header_block"]))
            session.push(
                {
                    "action": "click",
                    "url": url,
                    "text": clicked["text"],
                    "status_code": status_code,
                    "timestamp": datetime.now().astimezone().isoformat(),
                }
            )
        else:
            return {
                "success": False,
                "error": f"Click target not found: {click_target}",
                "step": step,
                "exit_code": EXIT_INVALID_INPUT,
                "available_links": [l["text"] or l["url"] for l in links[:10]],
            }

    # Form fill + submit
    fill_data = _parse_fill_pairs(step.get("fill", []))
    submit_target = step.get("submit")
    if fill_data or submit_target:
        forms = _extract_forms(body, url)
        form = _find_form(forms, submit_target)
        if form:
            form_data = {inp["name"]: inp["value"] for inp in form["inputs"] if inp["name"]}
            form_data.update(fill_data)
            post_data = urlencode(form_data)
            submit_cmd = _build_curl_cmd(
                url=form["action"],
                method=form["method"],
                timeout_sec=step_timeout,
                user_agent=step_ua,
                headers={**step_headers, "Content-Type": "application/x-www-form-urlencoded"},
                data=post_data,
                follow_redirects=step_follow,
                no_verify_ssl=step_no_ssl,
                include_headers=True,
                cookies=step_cookies,
            )
            submit_full = run_command_full(
                cmd=submit_cmd,
                timeout_sec=step_timeout + 5.0,
                shell=shell,
                cwd=cwd,
                extra_env=extra_env,
                strip_ansi=strip_ansi,
            )
            submit_output = str(submit_full.get("output", ""))
            submit_parsed = _parse_curl_output(submit_output)
            body = submit_parsed["body"]
            status_code = submit_parsed["status_code"]
            content_type = submit_parsed["content_type"]
            url = form["action"]
            # Update cookies from response
            session.cookies.update(_parse_set_cookie(submit_parsed["header_block"]))
            session.push(
                {
                    "action": "submit",
                    "url": url,
                    "data": fill_data,
                    "status_code": status_code,
                    "timestamp": datetime.now().astimezone().isoformat(),
                }
            )

    # Selector extraction
    selector = step.get("selector")
    extracted = None
    if selector:
        matches = _extract_by_selector(body, selector)
        extracted = [_extract_text_from_element(m) for m in matches]

    # JSONPath extraction
    jsonpath_expr = step.get("extract") or extract
    if jsonpath_expr:
        try:
            if output_format == "json" and body.strip():
                try:
                    parsed_body = json.loads(body)
                    extracted = _extract_jsonpath(parsed_body, jsonpath_expr)
                except json.JSONDecodeError:
                    extracted = None
            else:
                extracted = _extract_jsonpath(body, jsonpath_expr)
        except Exception as exc:
            extracted = None

    # Output format transform
    if output_format == "csv" and extracted is not None:
        if isinstance(extracted, list) and extracted and isinstance(extracted[0], dict):
            keys = list(extracted[0].keys())
            header = ",".join(keys)
            rows = []
            for row in extracted:
                vals = []
                for k in keys:
                    v = str(row.get(k, ""))
                    if "," in v or '"' in v or "\n" in v:
                        v = '"' + v.replace('"', '""') + '"'
                    vals.append(v)
                rows.append(",".join(vals))
            body = header + "\n" + "\n".join(rows)
        elif isinstance(extracted, list):
            body = "\n".join(str(v) for v in extracted)
        else:
            body = str(extracted)
    elif output_format == "text" and not extracted:
        if content_type and "text/html" in content_type.lower():
            body = _strip_html_tags(body)
        elif content_type and "application/json" in content_type.lower():
            try:
                parsed = json.loads(body)
                body = json.dumps(parsed, indent=2, ensure_ascii=False)
            except json.JSONDecodeError:
                pass

    if extracted is not None and output_format != "csv":
        try:
            body = json.dumps(extracted, indent=2, ensure_ascii=False, cls=ToolJSONEncoder)
        except (TypeError, ValueError):
            body = str(extracted)

    if len(body.encode("utf-8", errors="ignore")) > max_bytes_val:
        tb = body.encode("utf-8", errors="ignore")[:max_bytes_val]
        body = tb.decode("utf-8", errors="ignore") + "\n... [truncated]"

    if wait_after > 0:
        time.sleep(wait_after)

    session.push(
        {
            "action": action,
            "url": url,
            "method": step_method,
            "status_code": status_code,
            "timestamp": datetime.now().astimezone().isoformat(),
        }
    )

    return {
        "success": exit_code == EXIT_SUCCESS,
        "url": url,
        "method": step_method,
        "status_code": status_code,
        "content_type": content_type,
        "output": body,
        "exit_code": exit_code,
        "extracted": extracted,
        "links": _extract_links(body, url)[:20],
        "forms": _extract_forms(body, url)[:5],
        "title": _extract_title(body) if "text/html" in (content_type or "") else None,
        "duration_ms": duration_ms,
        "step": step,
    }


# ==============================================================================
# SECTION 12: Primary Master Tool Execution Logic
# ==============================================================================


def _error_result(
    message: str,
    exit_code: int,
    raw_command: str = "",
    warnings: Optional[list[str]] = None,
    shell: Optional[str] = None,
    cwd: Optional[str] = None,
) -> dict[str, Any]:
    now = datetime.now().astimezone().isoformat()
    output_text = f"{message}\n"
    return {
        "success": False,
        "error": message,
        "command": raw_command,
        "raw_command": raw_command,
        "output": output_text,
        "exit_code": exit_code,
        "duration_ms": 0.0,
        "lines_count": 1 if message else 0,
        "bytes_count": len(output_text.encode("utf-8", errors="ignore")),
        "truncated": False,
        "hint": None,
        "cached": False,
        "shell": shell,
        "shell_command": None,
        "cwd": cwd or os.getcwd(),
        "timeout_sec": None,
        "connect_timeout_sec": None,
        "max_time_sec": None,
        "retries_attempted": 0,
        "warnings": warnings or [],
        "started_at": now,
        "finished_at": now,
        "context": get_execution_context(),
    }


def execute_tool(
    url: Optional[str] = None,
    method: str = "GET",
    timeout: Optional[str] = None,
    user_agent: Optional[str] = None,
    header: Optional[list[str]] = None,
    data: Optional[str] = None,
    extract: Optional[str] = None,
    output_format: str = "text",
    max_bytes: Optional[str] = None,
    working_dir: Optional[str] = None,
    env: Optional[list[str]] = None,
    shell: str = "bash",
    stdin: Optional[str] = None,
    retry: int = 0,
    retry_delay: Optional[str] = None,
    use_cache: bool = False,
    no_color: bool = False,
    strip_ansi: bool = False,
    verbose: bool = False,
    dry_run: bool = False,
    follow_redirects: bool = True,
    no_verify_ssl: bool = False,
    # Discovery options
    list_links: bool = False,
    list_forms: bool = False,
    extract_title: bool = False,
    extract_meta: bool = False,
    # cURL parity options
    connect_timeout: Optional[str] = None,
    max_time: Optional[str] = None,
    max_redirects: Optional[int] = None,
    cookie_file: Optional[str] = None,
    cookie_jar: Optional[str] = None,
    dump_header: Optional[str] = None,
    compressed: bool = False,
    include_headers: bool = False,
    auth_type: str = "basic",
    limit_rate: Optional[str] = None,
    no_keepalive: bool = False,
    interface: Optional[str] = None,
    # Interactive options
    click: Optional[str] = None,
    fill: Optional[list[str]] = None,
    submit: Optional[str] = None,
    selector: Optional[str] = None,
    wait: Optional[str] = None,
    steps: Optional[str] = None,
    steps_json: Optional[str] = None,
    history: bool = False,
    back: bool = False,
    forward: bool = False,
    session_id: str = "default",
    screenshot: Optional[str] = None,
    clear_session: bool = False,
    proxy: Optional[str] = None,
    auth: Optional[str] = None,
    rate_limit: Optional[str] = None,
    referer: Optional[str] = None,
    output_file: Optional[str] = None,
) -> dict[str, Any]:
    global _COLOR_OVERRIDE
    _COLOR_OVERRIDE = False if no_color else None
    _configure_logging(verbose)

    start_time = time.monotonic()
    started_at = datetime.now().astimezone().isoformat()
    warnings: list[str] = []

    if url is None:
        raw_url = ""
    elif isinstance(url, str):
        raw_url = url
    else:
        raw_url = str(url)

    sanitize_path()

    # Session handling
    session = WebSession(session_id, get_session_dir())
    if clear_session:
        session.clear()

    if history:
        finished_at = datetime.now().astimezone().isoformat()
        return {
            "success": True,
            "command": "history",
            "raw_command": "history",
            "output": json.dumps(
                {
                    "session_id": session_id,
                    "current": session.current,
                    "history": session.history[-50:],
                    "visited_count": len(session.visited),
                },
                indent=2,
                ensure_ascii=False,
            ),
            "exit_code": EXIT_SUCCESS,
            "duration_ms": round((time.monotonic() - start_time) * 1000, 2),
            "lines_count": 0,
            "bytes_count": 0,
            "truncated": False,
            "cached": False,
            "shell": shell,
            "cwd": os.getcwd(),
            "warnings": warnings,
            "started_at": started_at,
            "finished_at": finished_at,
            "context": get_execution_context(),
        }

    if back:
        prev = session.back()
        finished_at = datetime.now().astimezone().isoformat()
        if prev:
            return {
                "success": True,
                "command": "back",
                "raw_command": "back",
                "output": json.dumps(prev, indent=2, ensure_ascii=False),
                "exit_code": EXIT_SUCCESS,
                "duration_ms": round((time.monotonic() - start_time) * 1000, 2),
                "lines_count": 0,
                "bytes_count": 0,
                "truncated": False,
                "cached": False,
                "shell": shell,
                "cwd": os.getcwd(),
                "warnings": warnings,
                "started_at": started_at,
                "finished_at": finished_at,
                "context": get_execution_context(),
            }
        return _error_result(
            "No history to go back to",
            EXIT_INVALID_INPUT,
            shell=shell,
            warnings=warnings,
        )

    if forward:
        cur = session.forward()
        finished_at = datetime.now().astimezone().isoformat()
        return {
            "success": True,
            "command": "forward",
            "raw_command": "forward",
            "output": json.dumps(cur or {}, indent=2, ensure_ascii=False),
            "exit_code": EXIT_SUCCESS,
            "duration_ms": round((time.monotonic() - start_time) * 1000, 2),
            "lines_count": 0,
            "bytes_count": 0,
            "truncated": False,
            "cached": False,
            "shell": shell,
            "cwd": os.getcwd(),
            "warnings": warnings,
            "started_at": started_at,
            "finished_at": finished_at,
            "context": get_execution_context(),
        }

    if not raw_url.strip():
        return _error_result(
            "URL must not be empty.",
            EXIT_INVALID_INPUT,
            raw_command=raw_url,
            warnings=warnings,
            shell=shell,
        )

    try:
        parsed_url = urlparse(raw_url)
        if not parsed_url.scheme or not parsed_url.netloc:
            return _error_result(
                f"Invalid URL: {raw_url!r}. Must include scheme (http/https) and host.",
                EXIT_INVALID_INPUT,
                raw_command=raw_url,
                warnings=warnings,
                shell=shell,
            )
    except Exception as exc:
        return _error_result(
            f"URL parse error: {exc}",
            EXIT_INVALID_INPUT,
            raw_command=raw_url,
            warnings=warnings,
            shell=shell,
        )

    if verbose:
        logger.debug(f"Interacting with URL: {raw_url!r} method={method}")

    # Discovery: list links or forms and exit
    if list_links or list_forms:
        # Parse timeout before discovery fetch
        try:
            discovery_timeout_sec = parse_duration(timeout, default=30.0)
        except ValueError:
            discovery_timeout_sec = 30.0
        # Do a quick fetch to get HTML
        _enforce_rate_limit()
        cmd = _build_curl_cmd(
            url=raw_url,
            method="GET",
            timeout_sec=discovery_timeout_sec,
            user_agent=user_agent,
            headers=custom_headers,
            data=None,
            follow_redirects=follow_redirects,
            no_verify_ssl=no_verify_ssl,
            include_headers=True,
            cookies=merged_cookies,
            cookie_jar=cookie_jar,
            referer=referer or raw_url,
            proxy=proxy_url,
            auth_header=auth_header,
            compressed=compressed,
            max_time=max_time_sec,
            max_redirects=max_redirects_int,
            connect_timeout=connect_timeout_sec,
            limit_rate=limit_rate,
            no_keepalive=no_keepalive,
            interface=interface,
        )
        full = run_command_full(
            cmd=cmd,
            timeout_sec=discovery_timeout_sec + 5.0,
            shell=shell,
            cwd=cwd,
            extra_env=extra_env,
            strip_ansi=strip_ansi,
        )
        output = str(full.get("output", ""))
        parsed = _parse_curl_output(output)
        body = parsed["body"]
        content_type = parsed["content_type"]
        status_code = parsed["status_code"]

        if list_links:
            links = _extract_links(body, raw_url)
            link_list = [
                {"index": i, "text": l["text"], "url": l["url"], "href": l["href"]}
                for i, l in enumerate(links)
            ]
            out_payload = {
                "success": True,
                "url": raw_url,
                "status_code": status_code,
                "content_type": content_type,
                "links": link_list,
                "link_count": len(link_list),
            }
            output_text = json.dumps(out_payload, indent=2, ensure_ascii=False)
        else:
            forms = _extract_forms(body, raw_url)
            form_list = []
            for i, f in enumerate(forms):
                form_list.append({
                    "index": i,
                    "action": f["action"],
                    "method": f["method"],
                    "inputs": f["inputs"],
                })
            out_payload = {
                "success": True,
                "url": raw_url,
                "status_code": status_code,
                "content_type": content_type,
                "forms": form_list,
                "form_count": len(form_list),
            }
            output_text = json.dumps(out_payload, indent=2, ensure_ascii=False)

        finished_at = datetime.now().astimezone().isoformat()
        duration_ms = round((time.monotonic() - start_time) * 1000, 2)
        return {
            "success": True,
            "command": "list-links" if list_links else "list-forms",
            "raw_command": raw_url,
            "output": output_text,
            "exit_code": EXIT_SUCCESS,
            "duration_ms": duration_ms,
            "duration_human": seconds_to_human(duration_ms / 1000.0),
            "lines_count": output_text.count("\n") + 1,
            "bytes_count": len(output_text.encode("utf-8", errors="ignore")),
            "truncated": False,
            "cached": False,
            "shell": shell,
            "cwd": effective_cwd,
            "warnings": warnings,
            "started_at": started_at,
            "finished_at": finished_at,
            "context": get_execution_context(),
            "session_id": session_id,
        }

    try:
        timeout_sec = parse_duration(timeout, default=30.0)
    except ValueError as exc:
        return _error_result(
            str(exc),
            EXIT_INVALID_INPUT,
            raw_command=raw_url,
            warnings=warnings,
            shell=shell,
        )

    try:
        retry_delay_sec = parse_duration(retry_delay, default=1.0) or 1.0
    except ValueError as exc:
        warnings.append(f"{exc}; using 1s retry delay.")
        retry_delay_sec = 1.0

    try:
        max_bytes_val = int(max_bytes) if max_bytes is not None else MAX_BYTES
        if max_bytes_val <= 0:
            max_bytes_val = MAX_BYTES
    except (TypeError, ValueError):
        max_bytes_val = MAX_BYTES
        warnings.append(f"Invalid max-bytes value; using default {MAX_BYTES} bytes.")

    try:
        retry_count = max(0, int(retry))
    except (TypeError, ValueError):
        warnings.append(f"Invalid retry value {retry!r}; using 0.")
        retry_count = 0
    if retry_count > 10:
        warnings.append(f"Retry count {retry_count} capped at 10.")
        retry_count = 10

    cache_ttl = 3600.0
    try:
        ttl_raw = os.environ.get(
            "LLM_TOOL_CACHE_TTL", os.environ.get("WEB_INTERACT_CACHE_TTL", "1h")
        )
        parsed_ttl = parse_duration(ttl_raw, default=3600.0)
        if parsed_ttl is not None and math.isfinite(parsed_ttl) and parsed_ttl > 0:
            cache_ttl = parsed_ttl
    except ValueError:
        warnings.append("Invalid cache TTL override; using 1h.")

    extra_env = _parse_env_vars(env, warnings)
    custom_headers = _parse_headers(header)
    fill_data = _parse_fill_pairs(fill)

    # Proxy support
    proxy_url = proxy or os.environ.get("WEB_INTERACT_PROXY", "")
    if proxy_url:
        custom_headers.setdefault("Proxy-Connection", "keep-alive")

    # Basic auth
    auth_header = None
    if auth:
        import base64

        try:
            token = base64.b64encode(auth.encode("utf-8")).decode("ascii")
            auth_header = f"Basic {token}"
        except Exception:
            warnings.append("Failed to encode auth credentials; ignoring --auth.")

    # Rate limit
    try:
        rate_limit_sec = duration_to_seconds(rate_limit, default=0.0)
    except ValueError:
        warnings.append(f"Invalid rate-limit value {rate_limit!r}; using 0.")
        rate_limit_sec = 0.0

    # Discovery: parse connect-timeout, max-time, max-redirects
    try:
        connect_timeout_sec = parse_duration(connect_timeout, default=None)
    except ValueError as exc:
        warnings.append(f"Invalid connect-timeout {connect_timeout!r}; ignoring.")
        connect_timeout_sec = None

    try:
        max_time_sec = parse_duration(max_time, default=None)
    except ValueError as exc:
        warnings.append(f"Invalid max-time {max_time!r}; ignoring.")
        max_time_sec = None

    try:
        max_redirects_int = int(max_redirects) if max_redirects is not None else None
        if max_redirects_int is not None and max_redirects_int < 0:
            max_redirects_int = None
            warnings.append("max-redirects must be non-negative; ignoring.")
    except (TypeError, ValueError):
        warnings.append(f"Invalid max-redirects {max_redirects!r}; ignoring.")
        max_redirects_int = None

    # Load cookie file if provided
    cookie_jar_data: dict[str, str] = {}
    if cookie_file:
        try:
            cf_path = Path(cookie_file).expanduser()
            if cf_path.is_file():
                with open(cf_path, "r", encoding="utf-8", errors="replace") as cf:
                    for line in cf:
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        parts = line.split("\t")
                        if len(parts) >= 7:
                            # Netscape format: domain, flag, path, secure, expires, name, value
                            cookie_jar_data[parts[5]] = parts[6]
                        elif "=" in line and not line.startswith("["):
                            k, v = line.split("=", 1)
                            cookie_jar_data[k.strip()] = v.strip()
        except OSError as exc:
            warnings.append(f"Could not read cookie file {cookie_file}: {exc}")

    # Merge session cookies with cookie file cookies (file takes precedence)
    merged_cookies = {**session.cookies, **cookie_jar_data}

    cwd: Optional[str] = None
    if working_dir:
        base_dir = get_builtin_var("__cwd__") or os.getcwd()
        try:
            wd = (Path(base_dir) / working_dir).expanduser().resolve()
            if wd.is_dir():
                cwd = str(wd)
            else:
                warnings.append(
                    f"Working directory {working_dir!r} not found; using {os.getcwd()}."
                )
        except (OSError, ValueError) as exc:
            warnings.append(f"Could not resolve working directory {working_dir!r}: {exc}")

    effective_cwd = cwd or os.getcwd()

    wait_sec = duration_to_seconds(wait, default=0.0)

    # Track last request time for rate limiting
    _last_request_time: Optional[float] = None

    def _enforce_rate_limit() -> None:
        nonlocal _last_request_time
        if rate_limit_sec <= 0 or _last_request_time is None:
            _last_request_time = time.monotonic()
            return
        elapsed = time.monotonic() - _last_request_time
        if elapsed < rate_limit_sec:
            time.sleep(rate_limit_sec - elapsed)
        _last_request_time = time.monotonic()

    if dry_run:
        finished_at = datetime.now().astimeframe().isoformat() if False else datetime.now().astimezone().isoformat()
        return {
            "success": True,
            "command": raw_url,
            "raw_command": raw_url,
            "output": f"[DRY RUN] Would interact with: {raw_url}\n[DRY RUN] Method: {method}\n[DRY RUN] CWD: {effective_cwd}\n",
            "exit_code": EXIT_SUCCESS,
            "duration_ms": 0.0,
            "lines_count": 3,
            "bytes_count": 0,
            "truncated": False,
            "hint": None,
            "cached": False,
            "dry_run": True,
            "shell": shell,
            "shell_command": None,
            "cwd": effective_cwd,
            "timeout_sec": timeout_sec,
            "connect_timeout_sec": None,
            "max_time_sec": None,
            "retries_attempted": 0,
            "warnings": warnings,
            "started_at": started_at,
            "finished_at": finished_at,
            "context": get_execution_context(),
        }

    # Multi-step workflow
    if steps or steps_json:
        try:
            step_list = _load_steps(steps, steps_json)
        except ToolError as exc:
            return exc.to_dict()

        results: list[dict[str, Any]] = []
        base_url = raw_url
        overall_success = True

        _step_last_request_time: Optional[float] = None

        def _enforce_step_rate_limit() -> None:
            nonlocal _step_last_request_time
            if rate_limit_sec <= 0 or _step_last_request_time is None:
                _step_last_request_time = time.monotonic()
                return
            elapsed = time.monotonic() - _step_last_request_time
            if elapsed < rate_limit_sec:
                time.sleep(rate_limit_sec - elapsed)
            _step_last_request_time = time.monotonic()

        for i, step in enumerate(step_list):
            if verbose:
                logger.debug(f"Executing step {i+1}/{len(step_list)}: {step.get('action', 'fetch')}")
            step_result = _execute_step(
                step=step,
                session=session,
                base_url=base_url,
                method=method,
                timeout_sec=timeout_sec,
                user_agent=user_agent,
                headers=custom_headers,
                data=data,
                follow_redirects=follow_redirects,
                no_verify_ssl=no_verify_ssl,
                shell=shell,
                cwd=cwd,
                extra_env=extra_env,
                strip_ansi=strip_ansi,
                verbose=verbose,
                max_bytes_val=max_bytes_val,
                output_format=output_format,
                extract=extract,
                no_color=no_color,
            )
            results.append(step_result)
            if not step_result.get("success", False):
                overall_success = False
                if step.get("stop_on_error", True):
                    break
            # Update base_url for relative next steps
            if step_result.get("url"):
                base_url = step_result["url"]

        if wait_sec > 0:
            time.sleep(wait_sec)

        if screenshot:
            # Placeholder: note that screenshot requires external tooling
            warnings.append(
                f"Screenshot requested at {screenshot} but no screenshot backend is configured."
            )

        finished_at = datetime.now().astimezone().isoformat()
        duration_ms = round((time.monotonic() - start_time) * 1000, 2)

        return {
            "success": overall_success,
            "command": "multi-step",
            "raw_command": f"steps={len(step_list)}",
            "output": json.dumps(results, indent=2, ensure_ascii=False, cls=ToolJSONEncoder),
            "exit_code": EXIT_SUCCESS if overall_success else EXIT_ERROR,
            "duration_ms": duration_ms,
            "duration_human": seconds_to_human(duration_ms / 1000.0),
            "lines_count": len(results),
            "bytes_count": len(json.dumps(results).encode("utf-8", errors="ignore")),
            "truncated": False,
            "hint": None,
            "cached": False,
            "shell": shell,
            "shell_command": None,
            "cwd": effective_cwd,
            "timeout_sec": timeout_sec,
            "connect_timeout_sec": None,
            "max_time_sec": None,
            "retries_attempted": 0,
            "warnings": warnings,
            "started_at": started_at,
            "finished_at": finished_at,
            "context": get_execution_context(),
            "session_id": session_id,
            "steps": results,
            "current_url": session.current.get("url") if session.current else None,
        }

    # Single action with optional click/fill/submit/selector
    full: dict[str, Any] = {}
    retries_attempted = 0

    for attempt in range(retry_count + 1):
        if attempt > 0:
            if verbose:
                logger.debug(f"Retry attempt {attempt}/{retry_count} after {retry_delay_sec}s")
            warnings.append(f"Retry attempt {attempt}/{retry_count}")
            try:
                time.sleep(retry_delay_sec)
            except KeyboardInterrupt:
                warnings.append("Retry loop interrupted.")
                break
            retries_attempted = attempt

        _enforce_rate_limit()

        cmd = _build_curl_cmd(
            url=raw_url,
            method=method,
            timeout_sec=timeout_sec,
            user_agent=user_agent,
            headers=custom_headers,
            data=data,
            follow_redirects=follow_redirects,
            no_verify_ssl=no_verify_ssl,
            include_headers=True,
            cookies=session.cookies,
            proxy=proxy_url,
            auth_header=auth_header,
            referer=referer or raw_url,
        )

        full = run_command_full(
            cmd=cmd,
            timeout_sec=timeout_sec + 5.0,
            shell=shell,
            cwd=cwd,
            extra_env=extra_env,
            strip_ansi=strip_ansi,
            stdin_input=stdin,
        )

        exit_code = int(full.get("exit_code", EXIT_ERROR))
        if exit_code == EXIT_SUCCESS or exit_code in (EXIT_INTERRUPTED, EXIT_INVALID_INPUT):
            break

    run_warnings = full.get("warnings", [])
    if isinstance(run_warnings, str):
        run_warnings = [run_warnings]
    elif not isinstance(run_warnings, list):
        run_warnings = [str(run_warnings)]

    all_warnings = warnings + run_warnings
    output = str(full.get("output", ""))
    exit_code = int(full.get("exit_code", EXIT_ERROR))
    duration_ms = round((time.monotonic() - start_time) * 1000, 2)
    finished_at = datetime.now().astimezone().isoformat()

    lines_count = int(full.get("lines_count", 0)) or (
        output.count("\n") + (0 if not output or output.endswith("\n") else 1)
    )
    bytes_count = int(
        full.get("bytes_count", len(output.encode("utf-8", errors="ignore")))
    )

    parsed = _parse_curl_output(output)
    body = parsed["body"]
    status_code = parsed["status_code"]
    content_type = parsed["content_type"]

    # Click handling
    clicked_url = None
    if click and body:
        links = _extract_links(body, raw_url)
        clicked = _resolve_click_target(click, links)
        if clicked:
            clicked_url = clicked["url"]
            click_cmd = _build_curl_cmd(
                url=clicked_url,
                method="GET",
                timeout_sec=timeout_sec,
                user_agent=user_agent,
                headers=custom_headers,
                data=None,
                follow_redirects=follow_redirects,
                no_verify_ssl=no_verify_ssl,
                include_headers=True,
                cookies=session.cookies,
            )
            click_full = run_command_full(
                cmd=click_cmd,
                timeout_sec=timeout_sec + 5.0,
                shell=shell,
                cwd=cwd,
                extra_env=extra_env,
                strip_ansi=strip_ansi,
            )
            click_output = str(click_full.get("output", ""))
            click_parsed = _parse_curl_output(click_output)
            body = click_parsed["body"]
            status_code = click_parsed["status_code"]
            content_type = click_parsed["content_type"]
            raw_url = clicked_url
            # Update cookies from response
            session.cookies.update(_parse_set_cookie(click_parsed["header_block"]))
            session.push(
                {
                    "action": "click",
                    "url": clicked_url,
                    "text": clicked["text"],
                    "status_code": status_code,
                    "timestamp": datetime.now().astimezone().isoformat(),
                }
            )
        else:
            all_warnings.append(f"Click target not found: {click}")

    # Form fill + submit
    if fill_data or submit:
        forms = _extract_forms(body, raw_url)
        form = _find_form(forms, submit)
        if form:
            form_data = {inp["name"]: inp["value"] for inp in form["inputs"] if inp["name"]}
            form_data.update(fill_data)
            post_data = urlencode(form_data)
            submit_cmd = _build_curl_cmd(
                url=form["action"],
                method=form["method"],
                timeout_sec=timeout_sec,
                user_agent=user_agent,
                headers={**custom_headers, "Content-Type": "application/x-www-form-urlencoded"},
                data=post_data,
                follow_redirects=follow_redirects,
                no_verify_ssl=no_verify_ssl,
                include_headers=True,
                cookies=session.cookies,
            )
            submit_full = run_command_full(
                cmd=submit_cmd,
                timeout_sec=timeout_sec + 5.0,
                shell=shell,
                cwd=cwd,
                extra_env=extra_env,
                strip_ansi=strip_ansi,
            )
            submit_output = str(submit_full.get("output", ""))
            submit_parsed = _parse_curl_output(submit_output)
            body = submit_parsed["body"]
            status_code = submit_parsed["status_code"]
            content_type = submit_parsed["content_type"]
            raw_url = form["action"]
            # Update cookies from response
            session.cookies.update(_parse_set_cookie(submit_parsed["header_block"]))
            session.push(
                {
                    "action": "submit",
                    "url": form["action"],
                    "data": fill_data,
                    "status_code": status_code,
                    "timestamp": datetime.now().astimezone().isoformat(),
                }
            )

    # Selector extraction
    extracted = None
    if selector:
        matches = _extract_by_selector(body, selector)
        extracted = [_extract_text_from_element(m) for m in matches]

    # JSONPath extraction
    if extract:
        try:
            if output_format == "json" and body.strip():
                try:
                    parsed_body = json.loads(body)
                    extracted = _extract_jsonpath(parsed_body, extract)
                except json.JSONDecodeError:
                    extracted = None
            else:
                extracted = _extract_jsonpath(body, extract)
        except Exception as exc:
            all_warnings.append(f"Extraction failed: {exc}")

    # Output format transform
    if output_format == "csv" and extracted is not None:
        if isinstance(extracted, list) and extracted and isinstance(extracted[0], dict):
            keys = list(extracted[0].keys())
            header = ",".join(keys)
            rows = []
            for row in extracted:
                vals = []
                for k in keys:
                    v = str(row.get(k, ""))
                    if "," in v or '"' in v or "\n" in v:
                        v = '"' + v.replace('"', '""') + '"'
                    vals.append(v)
                rows.append(",".join(vals))
            body = header + "\n" + "\n".join(rows)
        elif isinstance(extracted, list):
            body = "\n".join(str(v) for v in extracted)
        else:
            body = str(extracted)
    elif output_format == "text" and not extracted:
        if content_type and "text/html" in content_type.lower():
            body = _strip_html_tags(body)
        elif content_type and "application/json" in content_type.lower():
            try:
                parsed = json.loads(body)
                body = json.dumps(parsed, indent=2, ensure_ascii=False)
            except json.JSONDecodeError:
                pass

    if extracted is not None and output_format != "csv":
        try:
            body = json.dumps(extracted, indent=2, ensure_ascii=False, cls=ToolJSONEncoder)
        except (TypeError, ValueError):
            body = str(extracted)

    if len(body.encode("utf-8", errors="ignore")) > max_bytes_val:
        tb = body.encode("utf-8", errors="ignore")[:max_bytes_val]
        body = tb.decode("utf-8", errors="ignore") + "\n... [truncated]"

    # Wait before returning (wait-before behavior)
    if wait_sec > 0:
        time.sleep(wait_sec)

    session.push(
        {
            "action": method.lower(),
            "url": raw_url,
            "status_code": status_code,
            "timestamp": datetime.now().astimezone().isoformat(),
        }
    )

    if screenshot:
        all_warnings.append(
            f"Screenshot requested at {screenshot} but no screenshot backend is configured."
        )

    result: dict[str, Any] = {
        "success": exit_code == EXIT_SUCCESS,
        "command": raw_url,
        "raw_command": raw_url,
        "output": body,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "duration_human": seconds_to_human(duration_ms / 1000.0),
        "lines_count": lines_count,
        "bytes_count": bytes_count,
        "truncated": bool(full.get("truncated", False)),
        "timed_out": bool(full.get("timed_out", False)),
        "hint": None,
        "cached": False,
        "shell": shell,
        "shell_command": full.get("shell_cmd"),
        "cwd": effective_cwd,
        "timeout_sec": timeout_sec,
        "connect_timeout_sec": None,
        "max_time_sec": None,
        "retries_attempted": retries_attempted,
        "warnings": all_warnings,
        "started_at": started_at,
        "finished_at": finished_at,
        "context": get_execution_context(),
        "url": raw_url,
        "method": method.upper(),
        "status_code": status_code,
        "content_type": content_type,
        "headers": parsed["header_block"],
        "extracted": extracted,
        "output_format": output_format,
        "clicked_url": clicked_url,
        "links": _extract_links(body, raw_url)[:20],
        "forms": _extract_forms(body, raw_url)[:5],
        "title": _extract_title(body) if "text/html" in (content_type or "") else None,
        "session_id": session_id,
    }

    if verbose:
        logger.debug(
            f"Finished interaction with exit_code={exit_code} duration_ms={duration_ms} retries={retries_attempted}"
        )

    # Write to output file if requested
    if output_file:
        try:
            out_path = Path(output_file).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as fp:
                fp.write(result.get("output", "") + "\n")
            warnings.append(f"Output written to {out_path}")
        except OSError as exc:
            warnings.append(f"Failed to write output file {output_file}: {exc}")

    if use_cache and result["success"]:
        cache = ToolCache()
        cache_key_data = json.dumps(
            {
                "url": raw_url,
                "method": method,
                "timeout": timeout_sec,
                "user_agent": user_agent,
                "headers": custom_headers,
                "data": data,
                "click": click,
                "fill": fill_data,
                "submit": submit,
                "selector": selector,
                "extract": extract,
                "output_format": output_format,
                "max_bytes": max_bytes_val,
                "cwd": effective_cwd,
                "shell": shell,
                "strip_ansi": strip_ansi,
                "env": extra_env,
                "stdin": stdin,
                "follow_redirects": follow_redirects,
                "no_verify_ssl": no_verify_ssl,
                "wait": wait_sec,
            },
            sort_keys=True,
            ensure_ascii=False,
            cls=ToolJSONEncoder,
        )
        cache.set(cache_key_data, result)

    return result


# ==============================================================================
# SECTION 13: Output Routing (LLM vs Terminal)
# ==============================================================================


def _safe_stream_write(stream: Any, payload: str) -> None:
    try:
        stream.write(payload)
        stream.flush()
    except BrokenPipeError:
        pass
    except OSError as exc:
        try:
            sys.stderr.write(f"Failed writing output stream: {exc}\n")
        except (OSError, ValueError):
            pass


def write_llm_output(data: dict[str, Any]) -> None:
    out_path = os.environ.get("LLM_OUTPUT", "/dev/stdout").strip() or "/dev/stdout"

    try:
        json_payload = (
            json.dumps(data, indent=2, ensure_ascii=False, cls=ToolJSONEncoder) + "\n"
        )
    except (TypeError, ValueError) as exc:
        json_payload = (
            json.dumps(
                {
                    "success": False,
                    "error": "JSON serialization failed",
                    "detail": str(exc),
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    if out_path in {"/dev/stdout", "/dev/fd/1", "-"}:
        _safe_stream_write(sys.stdout, json_payload)
        return

    if out_path in {"/dev/stderr", "/dev/fd/2"}:
        _safe_stream_write(sys.stderr, json_payload)
        return

    try:
        p = Path(out_path).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)

        mode = os.environ.get("LLM_OUTPUT_MODE", "a").lower()
        if mode == "w":
            tmp = p.with_name(f".{p.name}.{os.getpid()}.{time.time_ns()}.tmp")
            with open(tmp, "w", encoding="utf-8") as fp:
                fp.write(json_payload)
            tmp.replace(p)
        else:
            with open(p, "a", encoding="utf-8") as fp:
                fp.write(json_payload)
    except OSError as err:
        try:
            sys.stderr.write(f"Failed writing to LLM_OUTPUT '{out_path}': {err}\n")
        except (OSError, ValueError):
            pass
        _safe_stream_write(sys.stdout, json_payload)


# ==============================================================================
# SECTION 14: Function Entry Point for AIChat
# ==============================================================================


def run(
    url: Optional[str] = None,
    method: str = "GET",
    timeout: Optional[str] = None,
    user_agent: Optional[str] = None,
    header: Optional[list[str]] = None,
    data: Optional[str] = None,
    extract: Optional[str] = None,
    output_format: str = "text",
    max_bytes: Optional[str] = None,
    working_dir: Optional[str] = None,
    env: Optional[list[str]] = None,
    shell: str = "bash",
    stdin: Optional[str] = None,
    retry: int = 0,
    retry_delay: Optional[str] = None,
    use_cache: bool = False,
    no_color: bool = False,
    strip_ansi: bool = False,
    verbose: bool = False,
    dry_run: bool = False,
    follow_redirects: bool = True,
    no_verify_ssl: bool = False,
    click: Optional[str] = None,
    fill: Optional[list[str]] = None,
    submit: Optional[str] = None,
    selector: Optional[str] = None,
    wait: Optional[str] = None,
    steps: Optional[str] = None,
    steps_json: Optional[str] = None,
    history: bool = False,
    back: bool = False,
    forward: bool = False,
    session_id: str = "default",
    screenshot: Optional[str] = None,
    clear_session: bool = False,
    proxy: Optional[str] = None,
    auth: Optional[str] = None,
    rate_limit: Optional[str] = None,
    referer: Optional[str] = None,
    output_file: Optional[str] = None,
) -> None:
    """Interact with web pages: fetch, click, fill forms, extract elements, and run multi-step flows.

    Args:
        url: Target URL to fetch (required for single actions)
        method: HTTP method (GET, POST, HEAD, OPTIONS)
        timeout: Request timeout duration (e.g. 10s, 30s, 1m)
        user_agent: Custom User-Agent header string
        header: Custom HTTP headers in KEY:VALUE format (repeatable)
        data: Request body payload for POST/PUT/PATCH
        extract: JSONPath dotted expression to extract data from response
        output_format: Output format: text, json, csv
        max_bytes: Maximum response bytes to capture
        working_dir: Working directory context
        env: Extra environment variables in KEY=VALUE format (repeatable)
        shell: Shell binary to execute command (bash/sh/zsh)
        stdin: Optional stdin content to pipe to command
        retry: Number of retries on failure (0-10)
        retry_delay: Delay between retries
        use_cache: Enable result caching
        no_color: Disable ANSI color output
        strip_ansi: Strip ANSI sequences from process output
        verbose: Enable detailed debug logging
        dry_run: Preview request without executing
        follow_redirects: Follow HTTP redirects
        no_verify_ssl: Disable SSL certificate verification
        click: Click a link matching text or URL substring
        fill: Form field to fill in KEY=VALUE format (repeatable)
        submit: Submit a form matching action URL or button text
        selector: CSS selector to extract element content
        wait: Wait/sleep duration before or after action
        steps: JSON file defining a multi-step workflow
        steps_json: Inline JSON multi-step workflow
        history: Show navigation history for current session
        back: Go back one page in session history
        forward: Go forward one page in session history
        session_id: Session identifier for state persistence
        screenshot: Save page screenshot placeholder (requires external tool)
        clear_session: Clear session state before starting
    """
    try:
        res = execute_tool(
            url=url,
            method=method,
            timeout=timeout,
            user_agent=user_agent,
            header=header,
            data=data,
            extract=extract,
            output_format=output_format,
            max_bytes=max_bytes,
            working_dir=working_dir,
            env=env,
            shell=shell,
            stdin=stdin,
            retry=retry,
            retry_delay=retry_delay,
            use_cache=use_cache,
            no_color=no_color,
            strip_ansi=strip_ansi,
            verbose=verbose,
            dry_run=dry_run,
            follow_redirects=follow_redirects,
            no_verify_ssl=no_verify_ssl,
            click=click,
            fill=fill,
            submit=submit,
            selector=selector,
            wait=wait,
            steps=steps,
            steps_json=steps_json,
            history=history,
            back=back,
            forward=forward,
            session_id=session_id,
            screenshot=screenshot,
            clear_session=clear_session,
        )
    except Exception as exc:
        res = _error_result(
            f"Unexpected tool failure: {exc}",
            EXIT_ERROR,
            raw_command=str(url or ""),
            shell=shell,
        )

    print_human_readable_ui(res, no_color=no_color)
    write_llm_output(res)


# ==============================================================================
# SECTION 15: CLI Argument Parser & Runner
# ==============================================================================


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="web_interact.py",
        description=f"Pyrmethus Web Page Interactor v{__version__}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--url",
        "-u",
        required=False,
        metavar="STRING",
        help="Target URL to fetch",
    )
    parser.add_argument(
        "--method",
        metavar="STRING",
        default="GET",
        help="HTTP method: GET, POST, HEAD, OPTIONS (default: GET)",
    )
    parser.add_argument(
        "--timeout",
        metavar="DURATION",
        default=None,
        help="Request timeout (e.g. 10s, 30s, 1m) (default: 30s)",
    )
    parser.add_argument(
        "--user-agent",
        metavar="STRING",
        default=None,
        help="Custom User-Agent header string",
    )
    parser.add_argument(
        "--header",
        metavar="KEY:VALUE",
        action="append",
        default=None,
        help="Custom HTTP header (repeatable)",
    )
    parser.add_argument(
        "--data",
        metavar="STRING",
        default=None,
        help="Request body payload for POST/PUT/PATCH",
    )
    parser.add_argument(
        "--extract",
        metavar="JSONPATH",
        default=None,
        help="JSONPath dotted expression to extract data",
    )
    parser.add_argument(
        "--output-format",
        metavar="FORMAT",
        default="text",
        choices=["text", "json", "csv"],
        help="Output format: text, json, csv (default: text)",
    )
    parser.add_argument(
        "--max-bytes",
        metavar="INT",
        default=None,
        help="Maximum response bytes to capture (default: 10MB)",
    )
    parser.add_argument(
        "--working-dir",
        metavar="PATH",
        default=None,
        dest="working_dir",
        help="Working directory for command execution",
    )
    parser.add_argument(
        "--env",
        metavar="KEY=VALUE",
        action="append",
        default=None,
        help="Extra environment variable (repeatable)",
    )
    parser.add_argument(
        "--shell",
        metavar="SHELL",
        default="bash",
        help="Shell interpreter to use (default: bash)",
    )
    parser.add_argument(
        "--stdin",
        metavar="STRING",
        default=None,
        help="Optional stdin content to pipe to the command",
    )
    parser.add_argument(
        "--retry",
        metavar="INT",
        type=int,
        default=0,
        help="Number of retries on failure (0-10, default: 0)",
    )
    parser.add_argument(
        "--retry-delay",
        metavar="DURATION",
        default=None,
        dest="retry_delay",
        help="Delay between retries (default: 1s)",
    )
    parser.add_argument(
        "--use-cache",
        action="store_true",
        default=False,
        dest="use_cache",
        help="Enable caching for repeated requests",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=False,
        dest="no_color",
        help="Disable ANSI colour output",
    )
    parser.add_argument(
        "--strip-ansi",
        action="store_true",
        default=False,
        dest="strip_ansi",
        help="Strip ANSI codes from output before returning",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=False,
        help="Enable detailed debug logging",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        dest="dry_run",
        help="Preview request without executing",
    )
    parser.add_argument(
        "--follow-redirects",
        action="store_true",
        default=True,
        dest="follow_redirects",
        help="Follow HTTP redirects (default: true)",
    )
    parser.add_argument(
        "--no-follow-redirects",
        action="store_false",
        default=True,
        dest="follow_redirects",
        help="Do not follow HTTP redirects",
    )
    parser.add_argument(
        "--no-verify-ssl",
        action="store_true",
        default=False,
        dest="no_verify_ssl",
        help="Disable SSL certificate verification",
    )
    # Interactive options
    parser.add_argument(
        "--click",
        metavar="STRING",
        default=None,
        help="Click a link matching text or URL substring",
    )
    parser.add_argument(
        "--fill",
        metavar="KEY=VALUE",
        action="append",
        default=None,
        help="Form field to fill in KEY=VALUE format (repeatable)",
    )
    parser.add_argument(
        "--submit",
        metavar="STRING",
        default=None,
        help="Submit a form matching action URL or button text",
    )
    parser.add_argument(
        "--selector",
        metavar="CSS",
        default=None,
        help="CSS selector to extract element content",
    )
    parser.add_argument(
        "--wait",
        metavar="DURATION",
        default=None,
        help="Wait/sleep duration before or after action (e.g. 2s)",
    )
    parser.add_argument(
        "--steps",
        metavar="FILE",
        default=None,
        help="JSON file defining a multi-step workflow",
    )
    parser.add_argument(
        "--steps-json",
        metavar="JSON",
        default=None,
        dest="steps_json",
        help="Inline JSON multi-step workflow",
    )
    parser.add_argument(
        "--history",
        action="store_true",
        default=False,
        help="Show navigation history for current session",
    )
    parser.add_argument(
        "--back",
        action="store_true",
        default=False,
        help="Go back one page in session history",
    )
    parser.add_argument(
        "--forward",
        action="store_true",
        default=False,
        help="Go forward one page in session history",
    )
    parser.add_argument(
        "--session-id",
        metavar="STRING",
        default="default",
        dest="session_id",
        help="Session identifier for state persistence (default: default)",
    )
    parser.add_argument(
        "--screenshot",
        metavar="PATH",
        default=None,
        help="Save page screenshot placeholder (requires external tool)",
    )
    parser.add_argument(
        "--clear-session",
        action="store_true",
        default=False,
        dest="clear_session",
        help="Clear session state before starting",
    )
    parser.add_argument(
        "--proxy",
        metavar="URL",
        default=None,
        help="Proxy server URL (http://host:port or socks5://...)",
    )
    parser.add_argument(
        "--auth",
        metavar="USER:PASS",
        default=None,
        help="Basic authentication credentials",
    )
    parser.add_argument(
        "--rate-limit",
        metavar="DURATION",
        default=None,
        help="Minimum seconds between requests (default: 0)",
    )
    parser.add_argument(
        "--referer",
        metavar="URL",
        default=None,
        help="Referer header to send with requests",
    )
    parser.add_argument(
        "--output-file",
        metavar="PATH",
        default=None,
        dest="output_file",
        help="Write output to file instead of stdout",
    )
    parser.add_argument(
        "--list-links",
        action="store_true",
        default=False,
        dest="list_links",
        help="List detected links on the page and exit",
    )
    parser.add_argument(
        "--list-forms",
        action="store_true",
        default=False,
        dest="list_forms",
        help="List detected forms on the page and exit",
    )
    parser.add_argument(
        "--title",
        action="store_true",
        default=False,
        dest="extract_title",
        help="Extract <title> and meta tags into output",
    )
    parser.add_argument(
        "--meta",
        action="store_true",
        default=False,
        dest="extract_meta",
        help="Extract <meta> tags into output",
    )
    parser.add_argument(
        "--connect-timeout",
        metavar="DURATION",
        default=None,
        dest="connect_timeout",
        help="Connection timeout (e.g. 5s, 10s)",
    )
    parser.add_argument(
        "--max-time",
        metavar="DURATION",
        default=None,
        dest="max_time",
        help="Maximum total transfer time (e.g. 30s, 2m)",
    )
    parser.add_argument(
        "--max-redirects",
        metavar="INT",
        type=int,
        default=None,
        dest="max_redirects",
        help="Maximum number of HTTP redirects to follow",
    )
    parser.add_argument(
        "--cookie-file",
        metavar="PATH",
        default=None,
        dest="cookie_file",
        help="Load cookies from Netscape-style cookie file",
    )
    parser.add_argument(
        "--cookie-jar",
        metavar="PATH",
        default=None,
        dest="cookie_jar",
        help="Save cookies to Netscape-style cookie file",
    )
    parser.add_argument(
        "--dump-header",
        metavar="PATH",
        default=None,
        dest="dump_header",
        help="Write raw response headers to this file",
    )
    parser.add_argument(
        "--compressed",
        action="store_true",
        default=False,
        dest="compressed",
        help="Request compressed response (gzip/deflate)",
    )
    parser.add_argument(
        "--include",
        action="store_true",
        default=False,
        dest="include_headers",
        help="Include response headers in body output",
    )
    parser.add_argument(
        "--auth-type",
        metavar="TYPE",
        default="basic",
        dest="auth_type",
        choices=["basic", "bearer"],
        help="Auth type: basic or bearer (default: basic)",
    )
    parser.add_argument(
        "--limit-rate",
        metavar="STRING",
        default=None,
        dest="limit_rate",
        help="Limit transfer rate (e.g. 100k, 1M)",
    )
    parser.add_argument(
        "--no-keepalive",
        action="store_true",
        default=False,
        dest="no_keepalive",
        help="Disable TCP keepalive",
    )
    parser.add_argument(
        "--interface",
        metavar="STRING",
        default=None,
        dest="interface",
        help="Bind to specific network interface",
    )
    parser.add_argument(
        "--stdin",
        metavar="STRING",
        default=None,
        dest="stdin",
        help="Stdin content to pipe to request body",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main() -> int:
    args = _build_parser().parse_args()

    try:
        res = execute_tool(
            url=args.url,
            method=args.method,
            timeout=args.timeout,
            user_agent=args.user_agent,
            header=args.header,
            data=args.data,
            extract=args.extract,
            output_format=args.output_format,
            max_bytes=args.max_bytes,
            working_dir=args.working_dir,
            env=args.env,
            shell=args.shell,
            stdin=args.stdin,
            retry=args.retry,
            retry_delay=args.retry_delay,
            use_cache=args.use_cache,
            no_color=args.no_color,
            strip_ansi=args.strip_ansi,
            verbose=args.verbose,
            dry_run=args.dry_run,
            follow_redirects=args.follow_redirects,
            no_verify_ssl=args.no_verify_ssl,
            click=args.click,
            fill=args.fill,
            submit=args.submit,
            selector=args.selector,
            wait=args.wait,
            steps=args.steps,
            steps_json=args.steps_json,
            history=args.history,
            back=args.back,
            forward=args.forward,
            session_id=args.session_id,
            screenshot=args.screenshot,
            clear_session=args.clear_session,
            proxy=args.proxy,
            auth=args.auth,
            rate_limit=args.rate_limit,
            referer=args.referer,
            output_file=args.output_file,
        )
    except Exception as exc:
        res = _error_result(
            f"Unexpected tool failure: {exc}",
            EXIT_ERROR,
            raw_command=str(args.url or ""),
            shell=args.shell,
        )

    print_human_readable_ui(res, no_color=args.no_color)
    write_llm_output(res)
    return int(res.get("exit_code", EXIT_ERROR))


if __name__ == "__main__":
    sys.exit(main())


# ==============================================================================
# SECTION 16: Human-Readable UI Renderer
# ==============================================================================


def _border(width: int) -> str:
    return BOX_H * max(width, 10)


def _truncate(text: str, max_len: int) -> str:
    if max_len <= 1:
        return text[:max_len]
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def _ui_max_lines() -> int:
    return _positive_int_env("WEB_INTERACT_UI_LINES", 20, minimum=0)


def print_human_readable_ui(data: dict[str, Any], no_color: bool = False) -> None:
    if not _is_tty():
        return

    with _color_context(no_color):
        success = bool(data.get("success", False))
        exit_code = int(data.get("exit_code", EXIT_ERROR))
        url = str(data.get("url") or "")
        method = str(data.get("method") or "GET")
        status_code = data.get("status_code")
        content_type = data.get("content_type")
        duration_ms = data.get("duration_ms", 0.0)
        output = str(data.get("output") or "")
        hint = data.get("hint")
        cached = bool(data.get("cached", False))
        retries = int(data.get("retries_attempted", 0))
        session_id = data.get("session_id", "default")
        clicked_url = data.get("clicked_url")
        title = data.get("title")
        links = data.get("links")
        forms = data.get("forms")

        warnings = data.get("warnings")
        if isinstance(warnings, str):
            warnings = [warnings]
        elif not isinstance(warnings, list):
            warnings = []

        bw = max(get_width() - 4, 20)
        border_str = _border(bw)
        icon = "🌐"
        display_url = _truncate(url.replace("\n", " ⏎ "), bw - 12)

        status_color = NEON_GREEN if success else NEON_RED
        status_symbol = "✓" if success else "✗"
        status_text = "SUCCESS" if success else "FAILED"

        _cprint(f"{NEON_PURPLE}{BOX_TL}{border_str}{BOX_TR}{RESET}")
        _cprint(
            f"{NEON_PINK} {icon} {GLOW_CYAN}[WEB v{__version__}]{RESET} "
            f"{status_color}{BOLD}{status_symbol} {status_text}{RESET} "
            f"{NEON_YELLOW}›{RESET} {BOLD}{method} {display_url}{RESET}"
        )

        if session_id and session_id != "default":
            _cprint(
                f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_CYAN}Session:{RESET} {NEON_LIME}{session_id}{RESET}"
            )

        duration_str = seconds_to_human(duration_ms / 1000.0)
        stats_line = (
            f"{NEON_PURPLE}{BOX_V}{RESET} "
            f"{NEON_CYAN}Duration:{RESET} {NEON_LIME}{duration_str}{RESET}  "
            f"{NEON_CYAN}Exit:{RESET} {status_color}{exit_code}{RESET}  "
            f"{NEON_CYAN}Cached:{RESET} {NEON_YELLOW}{cached}{RESET}"
        )
        if status_code is not None:
            stats_line += f"  {NEON_CYAN}HTTP:{RESET} {NEON_LIME}{status_code}{RESET}"
        if content_type:
            stats_line += f"  {NEON_CYAN}Type:{RESET} {NEON_CYAN}{content_type}{RESET}"
        if retries > 0:
            stats_line += f"  {NEON_CYAN}Retries:{RESET} {NEON_ORANGE}{retries}{RESET}"
        _cprint(stats_line)

        if title:
            _cprint(
                f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_CYAN}Title:{RESET} {NEON_GREEN}{_truncate(title, bw - 10)}{RESET}"
            )

        if clicked_url:
            _cprint(
                f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_CYAN}Clicked:{RESET} {NEON_GREEN}{_truncate(clicked_url, bw - 12)}{RESET}"
            )

        if warnings:
            _cprint(f"{NEON_PURPLE}{BOX_LT}{border_str}{BOX_RT}{RESET}")
            for warning in warnings[:5]:
                _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_ORANGE}{warning}{RESET}")
            if len(warnings) > 5:
                _cprint(
                    f"{NEON_PURPLE}{BOX_V}{RESET} {DIM}… {len(warnings) - 5} more warnings{RESET}"
                )

        _cprint(f"{NEON_PURPLE}{BOX_LT}{border_str}{BOX_RT}{RESET}")

        if hint:
            _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_RED}{hint}{RESET}")

        if links:
            _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_CYAN}Links:{RESET}")
            for link in links[:8]:
                txt = _truncate(link.get("text", "") or link.get("url", ""), bw - 14)
                _cprint(f"{NEON_PURPLE}{BOX_V}{RESET}  {NEON_GREEN}→{RESET} {txt}")

        if forms:
            _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_CYAN}Forms:{RESET}")
            for form in forms[:3]:
                inputs = ", ".join(
                    f"{i.get('name','?')}={i.get('value','')}" for i in form.get("inputs", [])[:4]
                )
                _cprint(
                    f"{NEON_PURPLE}{BOX_V}{RESET}  {form.get('method','?')} {_truncate(form.get('action',''), bw - 14)} [{inputs}]"
                )

        if output.strip():
            lines = output.rstrip("\n").splitlines()
            limit = _ui_max_lines()
            if limit <= 0:
                _cprint(
                    f"{NEON_PURPLE}{BOX_V}{RESET} {DIM}… {len(lines)} output lines hidden by WEB_INTERACT_UI_LINES{RESET}"
                )
            elif len(lines) > limit:
                head_lines = max(1, limit - 3)
                for line in lines[:head_lines]:
                    _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {line}")
                _cprint(
                    f"{NEON_PURPLE}{BOX_V}{RESET} {DIM}… {len(lines) - head_lines - 3} lines omitted …{RESET}"
                )
                for line in lines[-3:]:
                    _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {line}")
            else:
                for line in lines:
                    _cprint(f"{NEON_PURPLE}{BOX_V}{RESET} {line}")
        else:
            _cprint(
                f"{NEON_PURPLE}{BOX_V}{RESET} {DIM}(No response body){RESET}"
            )

        if exit_code != 0:
            _cprint(f"{NEON_PURPLE}{BOX_LT}{border_str}{BOX_RT}{RESET}")
            _cprint(
                f"{NEON_PURPLE}{BOX_V}{RESET} {NEON_RED}Error Info:{RESET} Unknown exit code {exit_code}"
            )

        _cprint(f"{NEON_PURPLE}{BOX_BL}{border_str}{BOX_BR}{RESET}")
