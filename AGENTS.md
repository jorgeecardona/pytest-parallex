# AGENTS.md

Guidance for AI coding agents working in this repo. Humans: read README.md and CHANGELOG.md.

## Overview

pytest-parallex is a pytest plugin that parallelises test runs via `--parallel=fork|thread|async|process`.
The key difference from pytest-xdist: session-scoped fixtures run **once in the controller** before
workers start, not once per worker. Under `fork` mode, workers are forked warm from the controller
and inherit the already-built session fixture results through copy-on-write.

Entry-point: `pytest_parallex.plugin` (registered via `[project.entry-points.pytest11]`).
Core machinery lives in `src/pytest_parallex/`: one runner module per mode (`runner_fork.py`,
`runner_thread.py`, `runner_async.py`, `runner_process.py`), a `scheduler.py` for dynamic work
claiming, `session_scope.py` for the controller-side fixture hoisting, and `_safety.py` for
pre-fork thread/event-loop checks.

## Build

- Toolchain (moon, uv) is pinned in `.prototools`. `proto install` brings up the whole toolchain.
- `uv sync` installs all dev dependencies.
- `make build` builds sdist and wheel into `dist/` (`uv build --out-dir dist`).
- `make install-hooks` is a **one-time step after cloning** — points git at `.githooks/`
  (pre-commit auto-bumps the patch version when `src/` changes).

## Test

- Tests live in `testing/` — the plugin's own suite exercises all four modes.
- `make test` runs pytest (same as `uv run pytest -q`).
- `make check` = lint + typecheck + test; must pass clean before every commit.
- Full CI: `moon run :ci` (lint + format-check + typecheck + test + test-pytest-floor + build + docs + version-guard).
- On `main`: `moon run :release` (runs `:ci` first, then publishes if the version is new on PyPI).
- `test-pytest-floor` in `moon.yml` runs the suite against the minimum supported versions
  (pytest 8.1.1, Python 3.10) in an isolated venv — catches internal-API breakage the locked
  version can't surface.

## Style

- `make format` — `ruff format` + `ruff check --fix` over `src/` and `testing/`.
- `make lint` — `ruff check src testing` (same as CI; `select = ["ALL"]` with per-file ignores).
- `make typecheck` — `pyright` (strict mode; `reportPrivateUsage = false` because the plugin
  deliberately reaches into pytest internals).
- Line length: 100. Target: Python 3.10.
- Local imports inside functions are **intentional and load-bearing** — they defer work past fork
  or collection time. Don't hoist them to the module level.

## Gotchas

- **Version:** the `__version__` literal in `src/pytest_parallex/__init__.py`, which hatchling reads
  so `pyproject.toml` never disagrees. Do not edit it by hand: the pre-commit hook auto-bumps it when
  anything under `src/` changes, and CI's version-guard enforces that a `src/` change carries a bump.
  Use `make bump TYPE=minor|major` for non-patch releases. Never use `--no-verify` to skip the hook.
- **pytest >= 8.1 hard requirement** (not 8.0). `FixtureManager.getfixturedefs` changed signature
  between 8.0 and 8.1; the plugin passes a `Node`, not a nodeid string. Keep the floor.
- **pytest-xdist is an intentional dev dependency**, not a stale leftover. The suite asserts that
  parallex fixtures (`worker_id`, etc.) resolve correctly when xdist is installed alongside.
- **Fork-mode session fixtures must survive a fork.** They can hold a URL, a path, a port — not a
  live connection, an open socket, a thread, or an event loop. Post-fork per-worker work goes in
  function-scoped (or worker-scoped) fixtures. A session fixture that requests `worker_id` is
  treated as per-worker automatically.
- **Fork mode checks for non-main threads at fork time** and refuses with a named diagnostic rather
  than forking into a deadlock. `QueueListener` threads are stopped and restarted around the fork
  automatically. Any other pre-fork threads mean `--parallel=process` or moving setup into a
  fixture.
- **macOS fork caveats.** `_scproxy` (urllib/botocore) is disarmed automatically in workers.
  The ObjC `+initialize` trap is not; `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` is the escape
  hatch. If workers still die, use `--parallel=process`.
- **Coverage under fork** — For projects that USE this plugin: add `patch = ["fork"]` +
  `parallel = true` to `[tool.coverage.run]` *and* set `COVERAGE_PROCESS_START=pyproject.toml`
  in the environment. Without the env var, the patch is silently inert and worker lines are
  counted as unexecuted.
