"""A limit on how deeply tool-call arguments may nest."""

from typing import Any

MAX_DEPTH = 50


def check_depth(value: Any) -> None:
    """Raise ValueError past MAX_DEPTH.

    json.loads accepts far deeper nesting than tracing (`asdict`) and checkpoints
    (`deepcopy`) survive, so such a call would go missing from both.
    """
    level = [value]
    for _ in range(MAX_DEPTH + 1):
        level = [
            child
            for item in level
            if isinstance(item, dict | list)
            for child in (item.values() if isinstance(item, dict) else item)
        ]
        if not level:
            return
    raise ValueError(f"nested more than {MAX_DEPTH} levels deep")
