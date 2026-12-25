"""The Strategy interface: anything that can turn a conversation into a reply."""

from collections.abc import Iterator
from typing import Protocol, TypeGuard

from miniharness.types import LLMResponse, Message, StreamChunk, ToolSpec


class Provider(Protocol):
    # Read-only, so a plain attribute and a wrapper's delegating property both qualify
    @property
    def model(self) -> str: ...

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse: ...


class StreamingProvider(Provider, Protocol):
    """Optional: a provider that can also stream its reply (DECISIONS.md D157, D253)."""

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]: ...


def can_stream(provider: Provider) -> TypeGuard[StreamingProvider]:
    # getattr, not isinstance: that would miss a proxy that delegates via `__getattr__`
    return callable(getattr(provider, "stream", None))
