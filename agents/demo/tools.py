"""Offline demo action that reports the local Python runtime."""

import platform
import sys


def get_runtime_info():
    """Return Python version and host platform without making network calls."""
    return {
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "architecture": platform.machine(),
    }
