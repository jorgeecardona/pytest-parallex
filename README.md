# pytest-parallex

[![pipeline status](https://gitlab.com/cardona-oss/pytest-parallex/badges/main/pipeline.svg)](https://gitlab.com/cardona-oss/pytest-parallex/-/pipelines)
[![PyPI version](https://img.shields.io/pypi/v/pytest-parallex.svg)](https://pypi.org/project/pytest-parallex/)
[![Python versions](https://img.shields.io/pypi/pyversions/pytest-parallex.svg)](https://pypi.org/project/pytest-parallex/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/LICENSE)

Parallel pytest where `scope="session"` means session: fork-based warm workers that inherit
session fixtures, plus thread, async and process modes. For suites whose session fixtures
are expensive — a container, a login, a compiled asset — and should exist once per run, not
once per worker.

## Why pytest-parallex

xdist starts each worker as a fresh interpreter, and each one runs its own session. So a
`scope="session"` fixture runs once *per worker*. The xdist docs say this and suggest a
`FileLock` workaround. You can't fix it in your conftest — there's no point in xdist's
design where one process could build something and hand it to the others.

Forking gives you that point. `--parallel=fork` collects the tests, runs your session
fixtures in the controller, and then forks. Each child inherits the already-built fixture
results through copy-on-write and never re-runs them.

```python
@pytest.fixture(scope="session")
def postgres():
    with PostgresContainer("postgres:16") as pg:   # runs once
        yield pg.get_connection_url()              # every worker gets this URL
```

What that buys:

- **One copy of the resource, not N.** Eight xdist workers boot eight Postgres
  containers: 8x the memory, 8x the Docker daemon pressure, 8x whatever you pay per seat
  or per API call. Here it's one.
- **You write the fixture the obvious way.** No `FileLock`, no shared tmpdir, no "am I
  worker gw0" branch.
- **No per-worker interpreter boot.** A forked child starts warm, at about a millisecond,
  instead of re-importing and re-collecting the suite.

What it does not do:

- It does not make a session fixture that holds a live connection, thread or event loop
  fork-safe. Such fixtures must stay in the workers (see [Fork safety](#fork-safety)).
- It does not split a module that owns a module- or class-scoped fixture across workers.
  That module runs on one worker, so the fixture is set up once for it.
- It does not run `fork` on Windows. Use `--parallel=process` there.
- It is not a drop-in `-n` replacement with xdist's full option surface (`--dist`
  strategies, `--loadgroup`, remote hosts). It covers the four modes below.

### Is it faster?

Usually, though speed isn't the main reason to reach for it. Both tools run your tests on
N processes; the difference is startup. Measured on 16 cores:

| suite | xdist | parallex fork | |
|---|---|---|---|
| 4 modules, 64 quick tests | 1.39s | 0.33s | fork skips 16 interpreter boots |
| 4 modules, 32 slow tests | 2.62s | 1.30s | ~2x |
| 1 module, 16 slow tests | 2.02s | 0.76s | tests dealt individually fill the machine |

The honest limit: a module that owns a module- or class-scoped fixture stays on one
worker. If one giant such module dominates your runtime, xdist (which re-runs that fixture
per worker) can still spread it wider — at the cost of running it N times.
[docs/benchmarks.md](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/docs/benchmarks.md)
has the method, and the measurements that looked convincing and were wrong.

## Install

```bash
pip install pytest-parallex
pytest --parallel=fork
```

Requires Python 3.10+ and pytest 8.1+. `fork` is Linux-first (macOS works with caveats,
see below); `thread`, `async` and `process` run anywhere.

## Quickstart

A session fixture that counts how many times its body runs, used by eight tests across
four modules:

```python
# conftest.py
import pytest

@pytest.fixture(scope="session")
def server():
    with open("boots", "a") as fh:   # count how many times this body runs
        fh.write("x")
    return "postgres://localhost/app"
```

```python
# test_mod1.py … test_mod4.py
def test_a(server): assert server
def test_b(server): assert server
```

```console
$ pytest -q -n 4                                   # pytest-xdist
8 passed in 0.65s
$ wc -c boots
4                                                  # one boot per worker

$ pytest -q --parallel=fork --parallel-workers=4   # pytest-parallex
pytest-parallex fork: 4 worker(s), 8 claim(s) | session fixtures: 1 hoisted
8 passed in 0.10s
$ wc -c boots
1                                                  # one boot per run
```

The summary line is printed on every parallel run: how many workers ran, how many claims
they raced for, and what happened to each session fixture (`hoisted`, `per-worker`, or
`FAILED to hoist`). "8 passed" alone cannot tell a parallel run from a serial one; this
line can.

## Key features

- **Session fixtures hoisted into the controller** under `fork`; children inherit the
  cached result and the controller tears it down once, after every worker is done.
- **Dynamic work claiming.** Forked workers race for work off a shared counter rather than
  being dealt a static partition, so a slow module can't strand a worker. Modules using
  only function and session fixtures are dealt test-by-test; modules owning a
  module/class/package fixture stay whole.
- **Fork-safety refusal, not a deadlock.** The run stops with a message naming the
  offending thread or event loop. Logging `QueueListener` threads (litestar, anything
  using `QueueHandler`) are stopped and restarted around the fork automatically.
- **Per-worker fixtures with no new syntax.** A session fixture that requests `worker_id`
  stays in the workers. One server for the run, one database per worker on it.
- **xdist-compatible identity.** `worker_id` fixture and `PYTEST_XDIST_WORKER` /
  `PYTEST_XDIST_WORKER_COUNT` environment variables, so suites written against xdist run
  unchanged.
- **Thread-safe fixtures under `thread`/`async`.** Shared fixtures are built exactly once
  even when several workers request them at the same moment; function-scoped state is
  per-thread.
- **Coverage under fork** works (workers save their data before exiting).
- **Dead workers are loud.** A worker killed mid-run (OOM, segfault) fails the run and says
  which tests are missing, rather than letting them vanish.

## Modes

```bash
pytest --parallel=fork --parallel-workers=8
```

| mode | isolation | `scope="session"` runs | use when |
|---|---|---|---|
| `fork` | process per worker, forked warm from the controller | once, in the controller | Linux (macOS: see below), process quiet at fork time |
| `thread` | shared address space | once | tests are I/O-bound and don't mind sharing globals |
| `async` | shared address space, driven from an event loop | once | same as `thread` |
| `process` | fresh interpreter per worker | once per worker | tests mutate process-global state, Windows, or when fork refuses |

`--parallel-workers` defaults to `auto` (CPU count; override with the
`pytest_parallex_auto_num_workers` hook).

## Fork safety

`fork()` only copies the calling thread. Whatever the other threads were holding — a lock,
a half-written buffer, a connection mid-handshake — gets copied in that state and belongs
to nobody in the child. This is the usual way forked children deadlock, and CPython 3.12
warns about it.

parallex checks first and refuses, naming what's in the way:

```
--parallel=fork requires a quiet process at fork time, but 1 non-main thread(s)
are running (Thread-1 (_monitor)). Move the offending setup into a fixture so it
runs after the fork, or use --parallel=process.
```

This puts one constraint on a hoisted session fixture: what it builds has to survive a
fork. An address survives — a URL, a path, a port. A live connection, a thread, or an
event loop doesn't. So keep the server in the controller and open connections per worker:

```python
@pytest.fixture(scope="session")
def db_url():                     # controller: owns the server, survives the fork
    with PostgresContainer("postgres:16") as pg:
        yield pg.get_connection_url()

@pytest.fixture                   # per test: owns the connection, can't survive a fork
def db(db_url):
    conn = psycopg.connect(db_url)
    yield conn
    conn.close()
```

A session fixture that fails in the controller is not fatal: it is left to the worker that
needs it, which builds it fresh and attributes any real failure to the test that wanted
it. The summary line reports it as `FAILED to hoist`; `PARALLEX_TRACE=1` prints why.

If a session fixture can't survive the fork at all, `--parallex-no-session-scope` leaves
them all to the workers and you're back to xdist's behaviour.

## Fixtures that differ per worker

Some session fixtures are supposed to differ between workers — usually one that gives each
worker its own database. Running that in the controller breaks things: every worker gets
the same database, and a per-test `create_all`/`drop_all` wipes the other workers' schemas
while they're using them.

A fixture that asks for `worker_id`, directly or through another fixture, is per-worker and
stays in the workers. Everything else scope-session runs once in the controller. There's no
new syntax for this because suites already write it:

```python
@pytest.fixture(scope="session")
def postgres_server():                          # controller: one container
    with PostgresContainer("postgres:16") as pg:
        yield pg.get_connection_url()

@pytest.fixture(scope="session")
def database_url(worker_id, postgres_server):   # per worker: asks for worker_id
    url = f"{postgres_server}/test_{worker_id}"
    create_database(url)
    yield url
    drop_database(url)
```

`worker_id` is xdist's fixture name on purpose — it's what lets existing suites work
unchanged. With both plugins installed, `--parallel` takes the name so you get a real
per-worker id, and a plain `pytest -n 4` still gets xdist's. `parallex_worker_id` is an
alias if you'd rather be explicit; it marks a fixture per-worker the same way.

## Reference

### Options

| option | |
|---|---|
| `--parallel=MODE` | `thread`, `process`, `async` or `fork` |
| `--parallel-workers=N` | worker count; default `auto` = CPU count |
| `--parallex-no-session-scope` | don't hoist session fixtures into the controller (xdist's once-per-worker behaviour) |

### Fixtures

| fixture | gives you |
|---|---|
| `worker_id` | `'f0'`, `'w1'`, `'a2'`… or `'main'`. Asking for it marks a fixture per-worker |
| `parallex_worker_id` | the same value, under a name xdist can't shadow |
| `parallex_mode` | the active mode, or `None` |
| `parallex_setup_data` | whatever `pytest_parallex_setup` returned |

### Worker environment variables

Some code reads worker identity where no fixture exists — at module import, in
`pytest_collection_modifyitems`, in `pytest_sessionfinish`. scikit-learn elects a dataset
downloader with `PYTEST_XDIST_WORKER == "gw0"`; scipy divides its BLAS thread pool by
`PYTEST_XDIST_WORKER_COUNT`. Fork and process workers export what that code expects:

| variable | value |
|---|---|
| `PYTEST_XDIST_WORKER` | `gw0`, `gw1`… — xdist's format, since consumers compare or parse it |
| `PYTEST_XDIST_WORKER_COUNT` | how many workers this run has |
| `PYTEST_PARALLEX_WORKER` | the native id: `f0`, `w1`… |
| `PYTEST_PARALLEX_WORKER_COUNT` | same count, under the native name |

The controller sets none of these — under fork, that includes everything pre-fork, so a
hoisted session fixture sees the same environment it would under xdist's controller.
Thread and async workers share one `os.environ`, so those modes set nothing; use the
`worker_id` fixture there.

### Hooks

```python
# conftest.py
def pytest_parallex_setup(config):
    """Runs once in the controller, before any worker starts. Pre-fork, so no I/O handles."""
    return {"token": build_expensive_thing()}

def pytest_parallex_teardown(config, data):
    """Runs once in the controller, after every worker has finished."""

def pytest_parallex_auto_num_workers(config):
    """Override --parallel-workers=auto. Defaults to os.cpu_count()."""
    return 8
```

## Limitations

- `--maxfail` won't cut a fork run short. Workers finish the group they claimed and the
  controller replays the reports afterwards, so the count is right but the run isn't
  stopped early.
- A module that owns a module-, class- or package-scoped fixture runs on one worker.
- `thread` and `async` don't get around the GIL. They help suites that wait, not suites
  that compute. Tests under them share globals, `os.environ` and the working directory.
- `fork` is Linux-first. On Windows use `--parallel=process`. **On macOS, forked children
  can be killed by Apple frameworks** (a "Python quit unexpectedly" dialog per worker and
  `no tests ran`). Two traps are disarmed automatically in workers: the `_scproxy` proxy
  lookup ([CPython #105912](https://github.com/python/cpython/issues/105912); botocore
  reaches it on every client creation) and DNS resolution via libinfo (real hostnames are
  resolved in a short-lived subprocess). The Objective-C `+initialize` trap is not
  disarmable from inside a running process; `export
  OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` before Python starts is Apple's escape hatch.
  If workers still die, `--parallel=process` is the dependable mode on macOS — you lose
  the shared session fixtures, not the parallelism.
- Needs pytest 8.1 or newer (8.0 changed the signature of an internal the fork runner
  relies on).

## Coverage

Under fork, workers are forked children, and two things conspire to silently undercount:
coverage restarts collection in a forked child only when told how, and the worker exits via
`os._exit`, which skips the exit hook coverage saves from (the plugin saves explicitly for
you). The working recipe:

```toml
# pyproject.toml
[tool.coverage.run]
patch = ["fork"]
parallel = true
```

```bash
COVERAGE_PROCESS_START=pyproject.toml pytest --parallel=fork --cov
```

Without the env var, `patch = fork` silently does nothing and every line that ran only in a
worker counts as unexecuted. If your CI gates on coverage, set it in the job env.

## Links

- **Repository:** https://gitlab.com/cardona-oss/pytest-parallex
- **PyPI:** https://pypi.org/project/pytest-parallex/
- **Changelog:** [CHANGELOG.md](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/CHANGELOG.md)
- **Documentation:** <https://cardona-oss.gitlab.io/pytest-parallex/>

## Contributing

```bash
uv sync                # toolchain
make install-hooks     # one-time, after cloning
make check             # lint + typecheck + test, same as CI
```

Releases publish themselves from a green `main` pipeline:

- **Version** lives in `src/pytest_parallex/__init__.py` (hatchling reads it, so `pyproject.toml`
  never disagrees).
- **Pre-commit hook** bumps the patch on any `src/` change; `make bump TYPE=minor` for a
  deliberate minor/major. `version-guard` enforces it in CI.
- **`:release`** publishes via OIDC when the version is new on PyPI.

[CONTRIBUTING.md](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/CONTRIBUTING.md) has the toolchain and release process; [AGENTS.md](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/AGENTS.md) has the build, test and convention detail for coding agents.

## License

MIT © Jorge Cardona. See [LICENSE](https://gitlab.com/cardona-oss/pytest-parallex/-/blob/main/LICENSE).
