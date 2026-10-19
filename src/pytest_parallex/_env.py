"""Worker-identity environment variables, in pytest-xdist's wire format.

Real suites read xdist's environment variables in places no fixture can reach — module
import, ``pytest_collection_modifyitems``, ``pytest_sessionfinish``: scikit-learn elects a
downloader with ``environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0"``, scipy and
scikit-learn divide the BLAS thread pool by ``PYTEST_XDIST_WORKER_COUNT``, hypothesis and
home-assistant write per-worker result files named after the worker and merge them at
session end, and pytest-postgresql suffixes database names with the raw value. Exporting
the same variables is what lets those suites run under ``--parallel`` unchanged.

``PYTEST_XDIST_WORKER`` carries ``gw<n>``, not parallex's own ``f0``/``w0`` — the format
is the interface. Consumers compare the literal (scikit-learn above) or strip the ``gw``
prefix and parse the integer (sentry carves per-worker Redis databases that way); either
one breaks on ``f0``. The parallex-named twins carry the native id for suites that want
the mode letter.

Only workers that are *processes* get these. A thread or async worker shares the one
``os.environ`` with every sibling, so a per-worker value there would be a race wearing a
compatibility costume — those modes set none of this, and code needing worker identity
under them uses the ``worker_id`` fixture.
"""

from __future__ import annotations

WORKER_ENV_VARS = (
    "PYTEST_XDIST_WORKER",
    "PYTEST_XDIST_WORKER_COUNT",
    "PYTEST_PARALLEX_WORKER",
    "PYTEST_PARALLEX_WORKER_COUNT",
)


def worker_environ(worker_id: str, worker_count: int) -> dict[str, str]:
    """The variables one process-worker exports. ``worker_id`` is parallex-native (``f0``)."""
    number = "".join(ch for ch in worker_id if ch.isdigit()) or "0"
    return {
        "PYTEST_XDIST_WORKER": f"gw{number}",
        "PYTEST_XDIST_WORKER_COUNT": str(worker_count),
        "PYTEST_PARALLEX_WORKER": worker_id,
        "PYTEST_PARALLEX_WORKER_COUNT": str(worker_count),
    }
