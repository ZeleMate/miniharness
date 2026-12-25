"""Adapter: our types <-> the OpenAI chat-completions wire format.

Pure translation, no network. Works for any OpenAI-compatible server
(OpenRouter, Ollama, vLLM, ...).
"""

import json
import math
from collections.abc import Iterable, Iterator
from typing import Any

from miniharness.adapters.depth import check_depth
from miniharness.errors import MalformedResponseError, RequestRejectedError
from miniharness.types import (
    Completed,
    LLMResponse,
    Message,
    StreamChunk,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

# HTTP codes for a problem with the request, which a retry or a fallback would only hide
_REJECTED = {"400", "401", "402", "403", "404"}


class OpenAIChatAdapter:
    def to_wire(
        self, messages: list[Message], tools: dict[str, ToolSpec]
    ) -> dict[str, Any]:
        request: dict[str, Any] = {"messages": [self._message(m) for m in messages]}
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": spec["description"],
                        "parameters": spec["parameters"],
                    },
                }
                for name, spec in tools.items()
            ]
        return request

    def from_wire(self, response: Any) -> LLMResponse:
        if not response.choices:
            raise embedded_error(
                getattr(response, "error", None), self._usage(response)
            )
        choice = response.choices[0]
        calls = [
            (tc.id, tc.function.name, tc.function.arguments)
            for tc in (choice.message.tool_calls or [])
        ]
        return self._response(
            choice.message.content or "",
            calls,
            choice.finish_reason,
            self._usage(response),
        )

    def from_stream(self, chunks: Iterable[Any]) -> Iterator[StreamChunk]:
        """Translate a `stream=True` response: text as it arrives, then the whole response.

        Tool calls arrive in fragments keyed by `index` (the id and name first, then
        pieces of the JSON arguments), so they are assembled here and only appear in
        the final Completed. Usage comes in a last chunk with no choices.
        """
        text: list[str] = []
        calls: dict[int, list[str]] = {}  # index -> [id, name, arguments so far]
        finish_reason = None
        usage = None
        answered = False
        for chunk in chunks:
            if getattr(chunk, "usage", None) is not None:
                usage = self._usage(chunk)
            if not chunk.choices:
                continue
            answered = True
            choice = chunk.choices[0]
            delta = choice.delta
            if delta.content:
                text.append(delta.content)
                yield TextDelta(delta.content)
            for tc in delta.tool_calls or []:
                call = calls.setdefault(tc.index, ["", "", ""])
                call[0] = tc.id or call[0]
                if tc.function is not None:
                    call[1] = tc.function.name or call[1]
                    call[2] += tc.function.arguments or ""
            finish_reason = choice.finish_reason or finish_reason
        if not answered:
            raise embedded_error(None, usage)
        ordered = [(call[0], call[1], call[2]) for _, call in sorted(calls.items())]
        yield Completed(self._response("".join(text), ordered, finish_reason, usage))

    def _response(
        self,
        content: str,
        calls: list[tuple[str, str, str]],
        finish_reason: str | None,
        usage: Usage | None,
    ) -> LLMResponse:
        try:
            tool_calls = [
                ToolCall(id=id_, name=name, arguments=_arguments(arguments))
                for id_, name, arguments in calls
            ]
        # ValueError: bad JSON or a number too long to parse. RecursionError: nested too deep
        except (ValueError, RecursionError) as e:
            raise MalformedResponseError(
                f"Tool-call arguments are not valid JSON: {e}", usage
            ) from e
        if tool_calls:
            stop = "tool_calls"
        elif finish_reason == "length":
            stop = "max_tokens"
        elif finish_reason == "content_filter":
            stop = "refusal"  # so a FallbackChain can pass it on, like Anthropic's refusals
        else:
            stop = "end"
        return LLMResponse(
            message=Message(role="assistant", content=content, tool_calls=tool_calls),
            stop_reason=stop,
            usage=usage,
        )

    def _usage(self, response: Any) -> Usage | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        # OpenRouter adds `cost` (USD); plain OpenAI-compatible servers don't
        cost = getattr(usage, "cost", None)
        if (
            isinstance(cost, bool)
            or not isinstance(cost, int | float)
            or not 0 <= cost < math.inf
        ):
            cost = None  # not a usable price: unknown, so a budget fails closed (D48)
        return Usage(usage.prompt_tokens, usage.completion_tokens, cost)

    def _message(self, m: Message) -> dict[str, Any]:
        if m.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            # Not every server accepts the non-object a model may have sent
                            "arguments": json.dumps(
                                tc.arguments if isinstance(tc.arguments, dict) else {}
                            ),
                        },
                    }
                    for tc in m.tool_calls
                ]
            return entry
        if m.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": m.tool_call_id,
                "content": m.content,
            }
        return {"role": m.role, "content": m.content}


def embedded_error(error: Any, usage: Usage | None) -> Exception:
    """The exception for a reply without an answer, or with an error instead of one.

    OpenRouter reports some failures inside a 200. With no usage either, nothing was
    generated: that's free, not unknown, so a retry may follow.
    """
    code = error.get("code") if isinstance(error, dict) else None
    if str(code) in _REJECTED:
        return RequestRejectedError(
            f"The provider rejected the request: {error}", usage
        )
    return MalformedResponseError(
        f"The reply has no answer (error: {error})", usage or Usage(cost_usd=0.0)
    )


def _arguments(text: str | None) -> Any:
    arguments = json.loads(
        text or "{}", parse_constant=_reject_constant, parse_float=_finite
    )
    check_depth(arguments)
    # Some servers send null for "no arguments". Anything else that isn't an object goes
    # on to the Toolbox, which tells the model, so it can correct the call (D241)
    return {} if arguments is None else arguments


def _reject_constant(name: str) -> None:
    # Python accepts NaN and Infinity, but they aren't JSON: replaying them would fail
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    if not math.isfinite(
        number := float(text)
    ):  # 1e999 is valid JSON, but parses to inf
        raise ValueError(f"{text} is too large")
    return number
