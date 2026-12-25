"""Make untrusted text safe to show in a terminal."""

import re

# C0/C1 control characters except tab and newline, the bidirectional controls that
# reorder what a reader sees, and lone surrogates, which can't be encoded at all.
_UNPRINTABLE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)


def printable(text: str) -> str:
    """`text` with control characters spelled out, e.g. ESC as the four characters \\x1b.

    Model and tool output can contain terminal escape sequences that clear the screen,
    fake a prompt or write to the clipboard. Spelled out, they show up and do nothing.
    A carriage return is dropped: it's half of a Windows line ending, and the other half
    can arrive in the next streamed token.
    """
    return _UNPRINTABLE.sub(
        lambda m: m.group().encode("unicode_escape").decode("ascii"),
        text.replace("\r", ""),
    )
