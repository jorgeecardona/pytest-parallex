"""pytest-parallex: Simple parallel test execution for pytest."""

from __future__ import annotations

import threading

# The single source of truth for the version; hatchling reads this literal (see
# [tool.hatch.version] in pyproject.toml) so the two never disagree. scripts/bump-version
# rewrites it, and version-guard enforces a bump on any src change.
__version__ = "0.2.2"

_worker_id_local = threading.local()


def get_worker_id() -> str:
    """Return the current worker ID ('w0', 'w1', ...) or 'main'."""
    return getattr(_worker_id_local, "id", "main")


def is_parallel_worker() -> bool:
    """Return True if running inside a parallel worker."""
    return get_worker_id() != "main"
