"""Importable targets for subprocess timeout mode.

The child process does not share the parent's objects, files, or policy store.
"""

from __future__ import annotations

import time


def pause(seconds: float) -> str:
    """Sleep, then return ``done``. A subprocess timeout can terminate this child."""
    if seconds > 0:
        time.sleep(seconds)
    return "done"
