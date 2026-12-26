"""Decorators: wrappers that are Providers themselves and add one behavior each.

Every wrapper takes an inner Provider, exposes the same `complete()` and
`model`, and delegates. Because the result is still a Provider, wrappers
stack, and the stacking order changes the behavior:

    DiskCache(Retry(BudgetGuard(UsageTracker(base))))

- the cache is outermost, so a cache hit costs nothing and skips the budget
- retry sits outside the budget, so every attempt is checked against it
- the tracker is innermost, so it sees every real call, including failed ones
  (a FallbackChain inside it adds what its skipped links were billed, D213)

Streaming (stage 15): `_Wrapper.stream()` goes through the wrapper's own
`complete()`, so a wrapper that doesn't know about streaming still applies
its behavior and just stops being live (DECISIONS.md D158). The wrappers
below override `stream()` to stay live. Forwarding to `inner.stream()` by
default would have silently skipped the budget.
"""

import hashlib
import json
import math
from collections.abc import Iterator
from dataclasses import asdict, replace
from pathlib import Path

import anthropic
import openai

from miniharness.errors import BudgetExceeded, CircuitOpenError, MalformedResponseError
from miniharness.providers.base import Provider
from miniharness.providers.proxies import LazyProvider
from miniharness.providers.streaming import as_stream, stream_from
from miniharness.storage import write_atomic
from miniharness.text import describe_error
from miniharness.types import (
    Completed,
    LLMResponse,
    Message,
    StreamChunk,
    TextDelta,
    ToolSpec,
    Usage,
    message_from_dict,
    message_to_dict,
)


class _Wrapper:
    def __init__(self, inner: Provider):
        self.inner = inner

    @property
    def model(self) -> str:
        return self.inner.model

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        raise NotImplementedError  # every wrapper overrides it

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        # Safe default: this wrapper's own complete(), replayed. Correct, but not live
        yield from as_stream(self.complete(messages, tools))


class UsageTracker(_Wrapper):
    """Records the usage of every call that reaches the provider."""

    def __init__(self, inner: Provider):
        super().__init__(inner)
        self.calls: list[Usage] = []

    def _record(self, usage: Usage) -> None:
        cost = usage.cost_usd
        if cost is not None and not 0 <= cost < math.inf:
            usage = replace(usage, cost_usd=None)  # a negative price would be a refund
        self.calls.append(usage)

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        try:
            response = self.inner.complete(messages, tools)
        except Exception as e:
            if (usage := _billed_by(e)) is not None:
                self._record(usage)
            raise
        self._record(response.usage or Usage())
        return response

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        started = recorded = False
        try:
            for chunk in stream_from(self.inner, messages, tools):
                if isinstance(chunk, Completed):
                    self._record(chunk.response.usage or Usage())
                    recorded = True
                started = True
                yield chunk
        except Exception as e:
            if (usage := _billed_by(e)) is not None:
                self._record(usage)
                recorded = True
            raise
        finally:
            if started and not recorded:
                # Abandoned or broken mid-stream: tokens were generated and billed,
                # but the usage never arrived. Unknown cost makes the budget fail closed.
                self._record(Usage())

    @property
    def total(self) -> Usage:
        total = Usage(cost_usd=0.0)
        for usage in self.calls:
            total = total + usage
        return total


class BudgetGuard(_Wrapper):
    """Refuses to start a call once the tracked spend reaches the limit.

    Strictly a *protection proxy*, not a decorator: it never changes a response,
    it only decides whether the call happens (DECISIONS.md D72).

    Cost is only known after a call, so the last call can overshoot the limit.
    """

    def __init__(self, tracker: UsageTracker, limit_usd: float):
        super().__init__(tracker)
        if not limit_usd >= 0:  # catches NaN too: `spent >= nan` is never true
            raise ValueError(f"The budget must be 0 or more, not {limit_usd}")
        self.tracker = tracker
        self.limit_usd = limit_usd

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        self._check()
        return self.inner.complete(messages, tools)

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        self._check()  # before the first token, like before a call
        yield from stream_from(self.inner, messages, tools)

    def _check(self) -> None:
        spent = self.tracker.total.cost_usd
        if spent is None or not math.isfinite(spent):
            # Fail closed: a budget we can't measure is a budget we can't enforce
            raise BudgetExceeded(
                "Cost of an earlier call is unknown; can't enforce the budget"
            )
        if spent >= self.limit_usd:
            raise BudgetExceeded(f"Spent ${spent:.6f} of ${self.limit_usd:.6f}")


class Retry(_Wrapper):
    """Retries failures the SDKs can't see. (The SDKs already retry 429/5xx.)"""

    def __init__(
        self,
        inner: Provider,
        attempts: int = 3,
        on: tuple[type[Exception], ...] = (MalformedResponseError,),
    ):
        super().__init__(inner)
        self.attempts = attempts
        self.on = on
        self.retries = 0

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        for attempt in range(1, self.attempts + 1):
            try:
                return self.inner.complete(messages, tools)
            except self.on:
                if attempt == self.attempts:
                    raise
                self.retries += 1
        raise AssertionError("unreachable")

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        """Retries only while no text has been passed on: the consumer can't un-see tokens."""
        for attempt in range(1, self.attempts + 1):
            shown = False
            try:
                for chunk in stream_from(self.inner, messages, tools):
                    shown = shown or isinstance(chunk, TextDelta)
                    yield chunk
                return
            except self.on:
                if shown or attempt == self.attempts:
                    raise
                self.retries += 1


class DiskCache(_Wrapper):
    """Replays stored responses for identical requests. For development only.

    Stored as JSON, so loading a file can't run code. A hit is still trusted as
    if the model had said it, tool calls included: only point it at a directory
    you control.
    """

    def __init__(self, inner: Provider, path: Path | str, namespace: str | None = None):
        super().__init__(inner)
        self.path = Path(path)
        self._namespace = namespace
        self.hits = 0
        self.misses = 0

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        file = self.path / f"{self.key(messages, tools)}.json"
        if file.exists():
            self.hits += 1
            return _load(file)
        response = self.inner.complete(messages, tools)
        self.misses += 1
        _store(file, response)
        return response

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        file = self.path / f"{self.key(messages, tools)}.json"
        if file.exists():
            self.hits += 1
            yield from as_stream(_load(file))  # a hit replays all at once
            return
        for chunk in stream_from(self.inner, messages, tools):
            if isinstance(chunk, Completed):
                self.misses += 1
                _store(file, chunk.response)
            yield chunk

    @property
    def namespace(self) -> str:
        # Resolved on first use: unwrapping a LazyProvider builds it
        if self._namespace is None:
            self._namespace = type(_innermost(self.inner)).__name__
        return self._namespace

    def key(self, messages: list[Message], tools: dict[str, ToolSpec]) -> str:
        payload = {
            "namespace": self.namespace,
            "model": self.model,
            "tools": tools,
            # `raw` is left out: it's provider-specific and derived from the rest
            "messages": [
                [
                    m.role,
                    m.content,
                    [[tc.id, tc.name, tc.arguments] for tc in m.tool_calls],
                    m.tool_call_id,
                ]
                for m in messages
            ],
        }
        blob = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()


def _load(file: Path) -> LLMResponse:
    data = json.loads(file.read_text(encoding="utf-8"))
    usage = data["usage"]
    return LLMResponse(
        message_from_dict(data["message"]),
        data["stop_reason"],
        None if usage is None else Usage(**usage),
    )


def _store(file: Path, response: LLMResponse) -> None:
    blob = json.dumps(
        {
            "message": message_to_dict(response.message),
            "stop_reason": response.stop_reason,
            "usage": None if response.usage is None else asdict(response.usage),
        }
    )
    file.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(file, blob.encode())  # private: a response can quote anything


def _innermost(provider: Provider) -> Provider:
    while True:
        if isinstance(provider, _Wrapper):
            provider = provider.inner
        elif isinstance(provider, LazyProvider):
            provider = provider.materialize()
        else:
            return provider


def transient_errors() -> tuple[type[Exception], ...]:
    """Errors that mean "this provider can't answer right now".

    Deliberately excludes auth, permission, bad-request and not-found errors:
    those are configuration bugs, and falling back would hide them.
    """
    return (
        anthropic.APIConnectionError,  # includes timeouts
        anthropic.RateLimitError,
        anthropic.InternalServerError,  # 5xx
        anthropic.OverloadedError,  # 529: not an InternalServerError before anthropic 2.6
        openai.APIConnectionError,
        openai.RateLimitError,
        openai.InternalServerError,
        MalformedResponseError,
        CircuitOpenError,  # an open breaker: skip this provider
    )


class FallbackChain:
    """Chain of Responsibility over providers: the first one that answers wins.

    A provider passes the request on by failing with a transient error or by
    refusing. Configuration errors (bad key, unknown model) and StopRun (e.g. a
    budget) are never swallowed.

    A refusal or a malformed reply that is passed on was still billed, so its
    usage is added to the usage of the answer (or error) the chain finally
    returns. A tracker around the chain then counts the whole cost (D66, D213).
    """

    def __init__(
        self,
        providers: list[Provider],
        on: tuple[type[Exception], ...] | None = None,
        on_refusal: bool = True,
    ):
        if not providers:
            raise ValueError("FallbackChain needs at least one provider")
        self.providers = providers
        self.on = on if on is not None else transient_errors()
        self.on_refusal = on_refusal
        self.served_by: Provider | None = None
        self.failures: list[tuple[Provider, str]] = []  # why each link passed

    @property
    def model(self) -> str:
        return self.providers[0].model

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        last = len(self.providers) - 1
        billed: list[Usage] = []  # usage of the links that passed the request on
        for i, provider in enumerate(self.providers):
            try:
                response = provider.complete(messages, tools)
            except Exception as e:
                if not isinstance(e, self.on):
                    _charge_earlier_links(e, billed)
                    raise
                self.failures.append((provider, describe_error(e)))
                if i == last:
                    _charge_earlier_links(e, billed)
                    raise
                _keep_billed(e, billed)
                continue
            if self.on_refusal and response.stop_reason == "refusal" and i < last:
                self.failures.append((provider, "refusal"))
                billed.append(response.usage or Usage())
                continue
            self.served_by = provider
            return _add_billed(response, billed)
        raise AssertionError("unreachable")

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        """Falls back only while no text has been passed on, for the same reason as Retry.

        A refusal is detected at Completed, so a refusal that already streamed its
        text is kept: switching then would show two answers glued together.
        """
        last = len(self.providers) - 1
        billed: list[Usage] = []  # usage of the links that passed the request on
        for i, provider in enumerate(self.providers):
            shown = False
            response = (
                None  # Completed is held back until we know we're keeping this answer
            )
            try:
                for chunk in stream_from(provider, messages, tools):
                    if isinstance(chunk, TextDelta):
                        shown = True
                        yield chunk
                    else:
                        response = chunk.response
                if response is None:
                    raise RuntimeError("Stream ended without a Completed chunk")
            except Exception as e:
                if not isinstance(e, self.on):
                    _charge_earlier_links(e, billed, partial=shown)
                    raise
                self.failures.append((provider, describe_error(e)))
                if shown or i == last:
                    _charge_earlier_links(e, billed, partial=shown)
                    raise
                _keep_billed(e, billed)
                continue
            if (
                self.on_refusal
                and response.stop_reason == "refusal"
                and i < last
                and not shown
            ):
                self.failures.append((provider, "refusal"))
                billed.append(response.usage or Usage())
                continue
            self.served_by = provider
            yield Completed(_add_billed(response, billed))
            return
        raise AssertionError("unreachable")


def _keep_billed(error: Exception, billed: list[Usage]) -> None:
    if (usage := _billed_by(error)) is not None:
        billed.append(usage)


def _total(usage: Usage | None, billed: list[Usage]) -> Usage | None:
    if not billed:
        return usage
    total = usage or Usage()  # no usage reported: the cost stays unknown
    for earlier in billed:
        total = total + earlier
    return total


def _add_billed(response: LLMResponse, billed: list[Usage]) -> LLMResponse:
    return (
        replace(response, usage=_total(response.usage, billed)) if billed else response
    )


def _charge_earlier_links(
    error: Exception, billed: list[Usage], partial: bool = False
) -> None:
    """Let the error the chain gives up with carry the earlier links' usage.

    A MalformedResponseError has its own usage to add to. Any other error (say the
    backup is down too) was free, but the skipped replies before it weren't (D242).
    `partial`: text had already arrived, so the failed reply's own cost is unknown.
    """
    if not billed:
        return
    if isinstance(error, MalformedResponseError):
        error.usage = _total(error.usage, billed)
    else:
        # A nested chain may have put its own skipped links on the error already
        own = _billed_by(error) or Usage(cost_usd=None if partial else 0.0)
        error.billed = sum(billed, own)  # type: ignore[attr-defined]


def _billed_by(error: Exception) -> Usage | None:
    """What a failed call cost, or None if nothing was billed for it."""
    if isinstance(error, MalformedResponseError):
        return error.usage or Usage()  # a bad reply was still generated and billed
    return getattr(error, "billed", None)
