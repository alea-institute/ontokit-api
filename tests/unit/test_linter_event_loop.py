"""Linting leaves the event loop free for the worker's other jobs."""

from __future__ import annotations

import asyncio
import threading
import time
from uuid import uuid4

import pytest
from rdflib import Graph

from ontokit.services.linter import LintResult, OntologyLinter


class BusyLinter(OntologyLinter):
    """Rules that compute for a while without awaiting, as the real ones do."""

    ran: list[str]

    async def _check_missing_label(self, graph: Graph) -> list[LintResult]:
        return self._busy(graph, "missing-label")

    async def _check_missing_comment(self, graph: Graph) -> list[LintResult]:
        return self._busy(graph, "missing-comment")

    def _busy(self, _graph: Graph, rule_id: str) -> list[LintResult]:
        self.ran.append(rule_id)
        time.sleep(0.4)
        return [LintResult(issue_type="info", rule_id=rule_id, message="busy")]


def _linter() -> BusyLinter:
    linter = BusyLinter(enabled_rules={"missing-label", "missing-comment"})
    linter.ran = []
    return linter


async def test_other_work_runs_while_rules_compute() -> None:
    lint = asyncio.create_task(_linter().lint(Graph(), uuid4()))
    ticks = 0
    while not lint.done():
        await asyncio.sleep(0.01)
        ticks += 1

    assert {issue.rule_id for issue in lint.result()} == {"missing-label", "missing-comment"}
    assert ticks > 10


async def test_timeout_ends_the_job_and_stops_the_remaining_rules() -> None:
    linter = _linter()
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(linter.lint(Graph(), uuid4()), 0.1)

    assert time.monotonic() - started < 0.35
    await asyncio.sleep(0.6)
    assert len(linter.ran) == 1


async def test_a_failing_rule_still_fails_the_lint() -> None:
    class Broken(OntologyLinter):
        async def _check_missing_label(self, graph: Graph) -> list[LintResult]:  # noqa: ARG002
            raise RuntimeError(threading.current_thread().name)

    with pytest.raises(RuntimeError):
        await Broken(enabled_rules={"missing-label"}).lint(Graph(), uuid4())
