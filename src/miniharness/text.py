"""Make untrusted text safe to show in a terminal, and error text safe to keep."""

import re

# C0/C1 control characters except tab and newline, the bidirectional controls that
# reorder what a reader sees, and lone surrogates, which can't be encoded at all.
_UNPRINTABLE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)

_URL = re.compile(r"://(\S+)")
# Without a scheme: `/path?anything` and `?key=...` or `#key=...`. Not every `#`,
# because it is also a normal character in a file name.
_QUERY = re.compile(r"(/[^\s?#/]*)\?\S+|\?[^\s=?]*=\S*|#[^\s=?#/]*=\S*")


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
    that can hold credentials: its query, its fragment and its user info.

    Best effort: it can't know every form a secret takes in free text (D250).
    """
    text = _URL.sub(_without_credentials, f"{type(error).__name__}: {error}")
    return _QUERY.sub(lambda m: f"{m[1] or ''}?...", text)


def _without_credentials(url: re.Match[str]) -> str:
    # Real passwords contain unescaped `/`, `?`, `#` and `@`, so when it isn't clear
    # where the user info ends, nothing is kept: a lost host name beats a leaked key
    user_info, at, rest = url[1].rpartition("@")
    first, slash, _ = user_info.partition("/")
    if re.search(r"[?#]", user_info) or (slash and ":" in first):
        return "://..."
    if slash:  # `https://host/@types/node`: the @ is part of the path
        user_info, at, rest = "", "", url[1]
    kept = re.split(r"[?#]", rest, maxsplit=1)[0]
    return f"://{'...@' if at else ''}{kept}{'?...' if kept != rest else ''}"
