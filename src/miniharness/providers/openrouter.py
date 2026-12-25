import os
from collections.abc import Iterator
from typing import Any

import openai
from openai import OpenAI

from miniharness.adapters.openai_chat import OpenAIChatAdapter, embedded_error
from miniharness.providers.registry import register_provider
from miniharness.types import LLMResponse, Message, StreamChunk, ToolSpec, Usage

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def _has_output(choice: Any) -> bool:
    """Whether a chunk holds anything generated. The first one often has only a role."""
    fields = {
        **vars(choice.delta),
        **(getattr(choice.delta, "model_extra", None) or {}),
    }
    return any(value for name, value in fields.items() if name != "role")


@register_provider("openrouter")
class OpenRouterProvider:
    def __init__(self, model: str | None = None, client: Any = None):
        self.model = model or os.environ.get(
            "OPENROUTER_MODEL", "deepseek/deepseek-chat"
        )
        if client is None:
            client = OpenAI(
                base_url=OPENROUTER_BASE_URL, api_key=os.environ["OPENROUTER_API_KEY"]
            )
        self.client = client
        self.adapter = OpenAIChatAdapter()

    def complete(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> LLMResponse:
        request = self.adapter.to_wire(messages, tools)
        response = self.client.chat.completions.create(model=self.model, **request)
        return self.adapter.from_wire(response)

    def stream(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> Iterator[StreamChunk]:
        request = self.adapter.to_wire(messages, tools)
        response = self.client.chat.completions.create(
            model=self.model,
            stream=True,
            stream_options={
                "include_usage": True
            },  # otherwise a stream reports no usage
            **request,
        )
        received = False

        def chunks() -> Iterator[Any]:
            nonlocal received
            for chunk in response:
                received = received or any(_has_output(c) for c in chunk.choices or ())
                yield chunk

        try:
            yield from self.adapter.from_stream(chunks())
        except openai.APIError as e:
            if type(e) is not openai.APIError:
                raise  # a connection or HTTP error: transient_errors() knows those
            # An error sent inside a 200 stream, e.g. the upstream model went down. Once
            # output has arrived something was generated, at a cost nobody reported
            raise embedded_error(
                e.body or e.message, Usage(cost_usd=None if received else 0.0)
            ) from e
        finally:
            # Runs when the consumer stops early, too: don't leave the connection open
            close = getattr(response, "close", None)
            if close is not None:
                close()
