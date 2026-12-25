"""Memento: a snapshot of an agent that can be restored, saved and loaded.

The Agent creates checkpoints and restores from them; everyone else just
holds on to them. A checkpoint is a deep copy taken at one moment, so later
changes to the agent never leak into it (or the other way round).
"""

import copy
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from miniharness.storage import write_atomic
from miniharness.tools import ToolMark
from miniharness.types import Message, message_from_dict, message_to_dict

FORMAT_VERSION = 1


@dataclass(frozen=True)
class Checkpoint:
    messages: tuple[Message, ...]
    state: dict[str, Any]  # from AgentState.snapshot()
    model_calls: int
    tool_mark: ToolMark | None  # None: the agent's tools can't rewind
    created_at: str

    @classmethod
    def capture(
        cls,
        messages: list[Message],
        state: dict[str, Any],
        model_calls: int,
        tool_mark: ToolMark | None,
    ) -> "Checkpoint":
        return cls(
            messages=tuple(copy.deepcopy(messages)),
            state=copy.deepcopy(state),
            model_calls=model_calls,
            tool_mark=tool_mark,
            created_at=datetime.now(UTC).isoformat(),
        )

    # --- persistence ---------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": FORMAT_VERSION,
            "created_at": self.created_at,
            "model_calls": self.model_calls,
            "state": self.state,
            "tool_mark": None if self.tool_mark is None else vars(self.tool_mark),
            "messages": [message_to_dict(m) for m in self.messages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Checkpoint":
        if data.get("version") != FORMAT_VERSION:
            raise ValueError(f"Unsupported checkpoint version {data.get('version')!r}")
        mark, model_calls = data["tool_mark"], data["model_calls"]
        if type(model_calls) is not int or model_calls < 0:
            # It counts toward max_steps: a negative number would lift that limit
            raise ValueError(f"Invalid model_calls in checkpoint: {model_calls!r}")
        return cls(
            messages=tuple(message_from_dict(m) for m in data["messages"]),
            state=data["state"],
            model_calls=model_calls,
            tool_mark=None if mark is None else ToolMark(**mark),
            created_at=data["created_at"],
        )

    def save(self, path: Path | str) -> None:
        # Atomic: a crash mid-write never leaves half a checkpoint
        write_atomic(Path(path), json.dumps(self.to_dict(), indent=2).encode())

    @classmethod
    def load(cls, path: Path | str) -> "Checkpoint":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
