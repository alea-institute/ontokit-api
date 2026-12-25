"""Carry a provider's billed token count to the budget without changing its results.

A provider returns vectors only. It reports the tokens it was billed for here, and
the budget code around the call collects them. The collector lives in a context
variable, so concurrent calls never see each other's usage.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class BilledUsage:
    """Token counts reported by the requests of one embedding call."""

    reports: list[int | None] = field(default_factory=list)

    @property
    def tokens(self) -> int | None:
        """The total, or None unless every request reported its count."""
        counts = [count for count in self.reports if count is not None]
        return sum(counts) if counts and len(counts) == len(self.reports) else None


_current: ContextVar[BilledUsage | None] = ContextVar("embedding_billed_usage", default=None)


@contextmanager
def collect_billed_usage() -> Iterator[BilledUsage]:
    """Collect what providers report while the block runs."""
    usage = BilledUsage()
    token = _current.set(usage)
    try:
        yield usage
    finally:
        _current.reset(token)


def report_billed_usage(response: object) -> None:
    """Record ``usage.total_tokens`` of one OpenAI-style embeddings response."""
    usage = _current.get()
    if usage is None:
        return
    reported = response.get("usage") if isinstance(response, dict) else None
    count = reported.get("total_tokens") if isinstance(reported, dict) else None
    usage.reports.append(count if type(count) is int and count >= 0 else None)
