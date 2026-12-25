"""Exceptions shared across the harness."""

from miniharness.types import Usage


class MalformedResponseError(Exception):
    """The model replied, but the reply can't be used (e.g. invalid tool-call JSON).

    Carries the usage of the failed call: a bad reply still costs money.
    """

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage


class RequestRejectedError(Exception):
    """The provider refused the request itself (bad key, no credit, unknown model).

    A configuration problem: not retried, and never hidden by a fallback. `billed` is
    what was generated before the refusal, if anything was.
    """

    def __init__(self, message: str, billed: Usage | None = None):
        super().__init__(message)
        self.billed = billed


class StopRun(Exception):
    """Raised by anything that wants the agent to end the run cleanly.

    The agent catches this one base class, so it never needs to know which
    wrapper (budget, rate limit, ...) decided to stop.
    """

    reason = "stopped"


class BudgetExceeded(StopRun):
    reason = "budget"


class CircuitOpenError(Exception):
    """A circuit breaker is open: the provider is skipped without being called."""
