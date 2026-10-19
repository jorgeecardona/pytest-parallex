"""xdist-ecosystem compatibility: worker env vars and report-attribute transport.

Real suites reach for pytest-xdist's environment variables in places no fixture exists —
module import, collection hooks, ``pytest_sessionfinish`` — and plugins (hypothesis) ship
data home by stuffing extra attributes into ``TestReport.__dict__``. These tests pin down
parallex's answer to both: process-workers export the variables, the controller never
does, and the report channel round-trips attributes it has never heard of.
"""

from __future__ import annotations

import pytest

from pytest_parallex._env import worker_environ

#: Popped by the generated conftests below so an outer xdist run (someone running THIS
#: suite under `pytest -n`) can't leak PYTEST_XDIST_WORKER into the pytester child and
#: turn an absence assertion into a false failure. Guarded on PYTEST_PARALLEX_WORKER:
#: inside a --parallel=process worker the conftest re-imports with our vars legitimately
#: set, and popping there would test the pop instead of the feature.
_SCRUB = """
import os

if "PYTEST_PARALLEX_WORKER" not in os.environ:
    for _name in ("PYTEST_XDIST_WORKER", "PYTEST_XDIST_WORKER_COUNT",
                  "PYTEST_PARALLEX_WORKER", "PYTEST_PARALLEX_WORKER_COUNT"):
        os.environ.pop(_name, None)
"""


class TestWorkerEnviron:
    def test_gw_number_follows_the_worker_number(self) -> None:
        env = worker_environ("f3", 4)
        assert env["PYTEST_XDIST_WORKER"] == "gw3"
        assert env["PYTEST_XDIST_WORKER_COUNT"] == "4"
        assert env["PYTEST_PARALLEX_WORKER"] == "f3"
        assert env["PYTEST_PARALLEX_WORKER_COUNT"] == "4"

    def test_fork_worker_exports_the_variables(self, pytester: pytest.Pytester) -> None:
        """A forked worker sees xdist's variables; scikit-learn-style code keeps working."""
        pytester.makeconftest(_SCRUB)
        pytester.makepyfile(
            """
            import os

            def _check(worker_id):
                assert os.environ["PYTEST_XDIST_WORKER"] == "gw" + worker_id[1:]
                assert os.environ["PYTEST_XDIST_WORKER_COUNT"] == "2"
                assert os.environ["PYTEST_PARALLEX_WORKER"] == worker_id
                assert os.environ["PYTEST_PARALLEX_WORKER_COUNT"] == "2"

            def test_a(worker_id): _check(worker_id)
            def test_b(worker_id): _check(worker_id)
            def test_c(worker_id): _check(worker_id)
            def test_d(worker_id): _check(worker_id)
            """
        )
        result = pytester.runpytest("--parallel=fork", "--parallel-workers=2")
        result.assert_outcomes(passed=4)

    def test_controller_is_clean_under_fork(self, pytester: pytest.Pytester) -> None:
        """Pre-fork is the controller, post-fork is a worker — like xdist's own split.

        The session fixture is hoisted and runs before the fork, so it must not see a
        worker identity; the test body runs in a forked child, so it must. One test
        asserting both pins the seam exactly where _run_claimed sets the variables.
        """
        pytester.makeconftest(_SCRUB)
        pytester.makepyfile(
            """
            import os
            import pytest

            @pytest.fixture(scope="session")
            def env_seen_at_session_setup():
                return os.environ.get("PYTEST_XDIST_WORKER")

            def test_split(env_seen_at_session_setup):
                assert env_seen_at_session_setup is None
                assert "PYTEST_XDIST_WORKER" in os.environ

            def test_other(): pass
            """
        )
        result = pytester.runpytest("--parallel=fork", "--parallel-workers=2")
        result.assert_outcomes(passed=2)

    def test_process_worker_exports_the_variables(self, pytester: pytest.Pytester) -> None:
        """A spawned worker gets them through its subprocess environment.

        There they are readable even at conftest import time, which is where
        sentry-style suites read them.
        """
        pytester.makeconftest(_SCRUB)
        pytester.makepyfile(
            """
            import os

            def test_env(worker_id):
                assert os.environ["PYTEST_XDIST_WORKER"] == "gw" + worker_id[1:]
                assert os.environ["PYTEST_XDIST_WORKER_COUNT"] == "2"
                assert os.environ["PYTEST_PARALLEX_WORKER"] == worker_id

            def test_env_again(worker_id):
                assert os.environ["PYTEST_PARALLEX_WORKER"] == worker_id
            """
        )
        result = pytester.runpytest("--parallel=process", "--parallel-workers=2")
        result.assert_outcomes(passed=2)

    @pytest.mark.parametrize("argv", [(), ("--parallel=thread", "--parallel-workers=2")])
    def test_absent_when_workers_share_a_process(
        self, pytester: pytest.Pytester, argv: tuple[str, ...]
    ) -> None:
        """Serial runs and thread workers set nothing.

        ``os.environ`` is one dict per process; a per-worker value written there by one
        thread would be read by every other. Absence is the honest answer, and code that
        needs identity under thread mode has the ``worker_id`` fixture.
        """
        pytester.makeconftest(_SCRUB)
        pytester.makepyfile(
            """
            import os

            def test_a(): assert "PYTEST_XDIST_WORKER" not in os.environ
            def test_b(): assert "PYTEST_XDIST_WORKER_COUNT" not in os.environ
            """
        )
        result = pytester.runpytest(*argv)
        result.assert_outcomes(passed=2)


class TestReportAttributeTransport:
    """Extra attributes on a report must survive the worker→controller channel.

    hypothesis ships its per-test statistics (and ``--hypothesis-explain`` patches) by
    writing into ``TestReport.__dict__`` and reading them back from
    ``terminalreporter.stats`` on the controller — its plugin source calls this
    "cargo-culting a way to get strings back … even if the test were distributed with
    pytest-xdist". It works there because xdist's serializer keeps unknown attributes;
    parallex uses pytest's ``_to_json``/``_from_json`` (the same code, upstreamed), so it
    works here too. These tests exist so a future custom transport can't silently drop it.
    """

    @pytest.mark.parametrize("mode", ["fork", "process"])
    def test_extra_attrs_survive_the_channel(self, pytester: pytest.Pytester, mode: str) -> None:
        pytester.makeconftest(
            """
            import pytest

            @pytest.hookimpl(hookwrapper=True)
            def pytest_runtest_makereport(item, call):
                outcome = yield
                report = outcome.get_result()
                if report.when == "call":
                    report.smuggled = f"blob-for-{report.nodeid}"

            def pytest_terminal_summary(terminalreporter):
                seen = sum(
                    1
                    for report in terminalreporter.stats.get("passed", [])
                    if getattr(report, "smuggled", "") == f"blob-for-{report.nodeid}"
                )
                terminalreporter.write_line(f"SMUGGLED-INTACT={seen}")
            """
        )
        pytester.makepyfile(
            """
            def test_a(): pass
            def test_b(): pass
            def test_c(): pass
            def test_d(): pass
            """
        )
        result = pytester.runpytest(f"--parallel={mode}", "--parallel-workers=2")
        result.assert_outcomes(passed=4)
        result.stdout.fnmatch_lines(["*SMUGGLED-INTACT=4*"])
