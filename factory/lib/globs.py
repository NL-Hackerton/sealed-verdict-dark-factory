"""Path glob matching with `**` support, shared by the guard and the ownership hook.

Semantics:
- `*` matches within one path segment, `?` one character, `[...]` a character class.
- `**` as a whole segment matches zero or more segments.
- A trailing `/**` also matches the directory itself.
"""
from __future__ import annotations

import fnmatch
import functools
import re

MAGIC = re.compile(r"[*?\[]")


def has_magic(text: str) -> bool:
    return bool(MAGIC.search(text))


def _translate(pattern: str) -> str:
    out = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if pattern.startswith("**", i):
            seg_start = i == 0 or pattern[i - 1] == "/"
            j = i + 2
            if seg_start and j < n and pattern[j] == "/":
                out.append("(?:.*/)?")
                i = j + 1
                continue
            out.append(".*")
            i = j
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 2 if i + 1 < n and pattern[i + 1] in "!^" else i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j + 1
                continue
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=512)
def glob_regex(pattern: str) -> re.Pattern:
    if pattern.endswith("/**"):
        return re.compile(_translate(pattern[:-3]) + r"(?:/.*)?\Z", re.S)
    return re.compile(_translate(pattern) + r"\Z", re.S)


def glob_match(pattern: str, path: str) -> bool:
    return bool(glob_regex(pattern).match(path))


def segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s not in ("", ".")]


def static_prefix(pattern: str) -> str:
    """Leading segments of a pattern that contain no wildcard, joined back with '/'."""
    out = []
    for seg in pattern.split("/"):
        if has_magic(seg):
            break
        out.append(seg)
    prefix = "/".join(out)
    if pattern.startswith("/") and not prefix.startswith("/"):
        prefix = "/" + prefix
    return prefix or ("/" if pattern.startswith("/") else "")


def pattern_reaches(pattern: str, target: str, target_is_dir: bool) -> bool:
    """True if some path matching `pattern` equals `target` or, when `target` is a
    directory, lies below it. Both arguments must use the same root (both absolute or
    both relative to the same directory)."""
    pat = tuple(segments(pattern))
    tgt = tuple(segments(target))

    @functools.lru_cache(maxsize=None)
    def walk(pi: int, ti: int) -> bool:
        if ti == len(tgt):
            if pi == len(pat):
                return True
            return target_is_dir or all(p == "**" for p in pat[pi:])
        if pi == len(pat):
            return False
        if pat[pi] == "**":
            return walk(pi + 1, ti) or walk(pi, ti + 1)
        return fnmatch.fnmatchcase(tgt[ti], pat[pi]) and walk(pi + 1, ti + 1)

    return walk(0, 0)
