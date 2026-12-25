"""Make untrusted text safe to show in a terminal, and error text safe to keep."""

import re

# C0/C1 control characters except tab and newline, the bidirectional controls that
# reorder what a reader sees, and lone surrogates, which can't be encoded at all.
_UNPRINTABLE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)

# Everything after `?` or `#` in a URL or path, anything else like `?key=...`, and
# `user:password@`. Greedy on purpose: losing some error text beats keeping a key.
_QUERY = re.compile(r"(/[^\s?#/]*)[?#]\S+|\?[^\s=?]*=\S*")
_USERINFO = re.compile(r"(?<=://)[^\s/]+@")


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


def describe_error(error: BaseException) -> str:
    """`Type: message` for traces, observers and the model, without the parts of a URL
    that can hold credentials: its query string and its user info (D250)."""
    text = f"{type(error).__name__}: {error}"
    return _USERINFO.sub("...@", _QUERY.sub(lambda m: f"{m[1] or ''}?...", text))
