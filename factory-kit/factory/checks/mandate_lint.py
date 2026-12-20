"""Report task vocabulary that leaks from specs into seat mandates.

Mandates must stay generic: a seat learns the task only from the dispatch message. This tool
extracts the vocabulary of the given spec files -- URL paths, quoted identifiers, snake_case
and camelCase identifiers, UPPER_SNAKE codes, JSON keys inside fenced code blocks, and HTTP
status/reason pairs -- drops generic words from a built-in stoplist, and reports every
occurrence in the mandate files with ``file:line``. A quoted identifier or JSON key that is a
plain single word (letters only, no internal capital) counts only when it is not a common
English word: the system word list (``/usr/share/dict/words``, with simple inflections such as
-s, -ed, -ing stripped) plus the stoplist; without that file the stoplist alone is used.
Multi-part identifiers, URL paths, UPPER_SNAKE codes and status pairs are kept as found. It
also checks that each mandate starts with a ``Harness:`` line and a ``Model:`` line; those
header lines (and an ``Effort:`` line) are not scanned for vocabulary.

Exit codes: 0 clean, 1 task vocabulary or a bad header found, 3 usage error.
"""
from __future__ import annotations

import dataclasses
import http
import pathlib
import re
import sys
from functools import cache

from .cli import Parser, fail_usage

MIN_LENGTH = 3
HEADER = re.compile(r"^(Harness|Model|Effort):")
WORDS_FILE = pathlib.Path("/usr/share/dict/words")
PLAIN_WORD = re.compile(r"[A-Za-z][a-z]*")

STOPLIST = frozenset("""
a an and are as at be by for from in into is it of on or the to with without not no yes
http https url uri json yaml xml html css csv txt md api apis rest rpc test tests testing
stage stages service services server client docker dockerfile container image health healthz
healthcheck ready readiness live liveness status ok error errors message messages code codes
id ids uuid name names value values type types data item list key keys field fields body
header headers query param params path paths request requests response responses result
results method get post put patch delete head options true false null none nil undefined
string str int integer float number bool boolean object array dict map int32 int64
port host localhost env config default version v1 v2 v3 index main app src lib bin usr tmp
var etc opt home dev root user users admin api_key utf utf8 content_type content-type
application text plain charset limit offset page size count total min max start end time
date timestamp created updated created_at updated_at readme spec specs run runs repo git
commit branch seat seats lead builder verifier auditor handoff candidate verdict seal pass
block final ruling stage-1 stage-2 stage-3 stage-4 todo note example foo bar baz
run.md readme.md factory.md owners map.md run.json data-testid aria-label role alt href
""".split())
STOP_PAIRS = frozenset({"200 ok"})

QUOTED = re.compile(r"""["'`]([A-Za-z_][A-Za-z0-9_.\-]*)["'`]""")
SNAKE = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")
CAMEL = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:[A-Z][a-z0-9]+)+(?![A-Za-z0-9_])")
UPPER = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![A-Za-z0-9_])")
URL_PATH = re.compile(r"(?<![\w/.:~\-])/[A-Za-z_{:<][\w\-{}:<>.]*(?:/[\w\-{}:<>.]+)*")
JSON_KEY = re.compile(r'"([A-Za-z_][\w.\-]*)"\s*:')
STATUS = re.compile(r"(?<!\d)([1-5]\d\d)\s+([A-Z][A-Za-z'\-]*(?:[ \-][A-Z][A-Za-z'\-]*){0,3})")
FENCE = re.compile(r"^\s*(```|~~~)")
PARAM = re.compile(r"^(\{.*\}|:.+|<.*>)$")
VERSION = re.compile(r"^v\d+$")


@dataclasses.dataclass(frozen=True)
class Term:
    text: str       # as found in the spec
    kind: str
    source: str     # spec file:line of first occurrence
    pattern: re.Pattern


@dataclasses.dataclass(frozen=True)
class Hit:
    path: pathlib.Path
    line: int
    term: Term

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.term.text!r} ({self.term.kind}; {self.term.source})"


def word_pattern(text: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(text) + r"(?![A-Za-z0-9_])", re.IGNORECASE)


def generic(word: str, allowed: set[str]) -> bool:
    low = word.lower()
    return len(low) < MIN_LENGTH or low in STOPLIST or low in allowed or low.isdigit()


@cache
def dictionary() -> frozenset[str]:
    """Lower-cased system word list, or an empty set when it is unavailable."""
    try:
        return frozenset(w.strip().lower() for w in WORDS_FILE.read_text(errors="replace").split())
    except OSError:
        return frozenset()


def base_forms(low: str) -> set[str]:
    """The word and its candidate stems after stripping one common English inflection."""
    forms = {low}
    for suffix, replacements in (("ies", ("y",)), ("ied", ("y",)), ("es", ("", "e")),
                                 ("s", ("",)), ("ed", ("", "e")), ("d", ("",)),
                                 ("ing", ("", "e")), ("ers", ("", "e")), ("er", ("", "e")),
                                 ("ly", ("",))):
        if low.endswith(suffix) and len(low) - len(suffix) >= 2:
            stem = low[: -len(suffix)]
            forms.update(stem + r for r in replacements)
            if len(stem) >= 3 and stem[-1] == stem[-2]:      # running -> run
                forms.add(stem[:-1])
    return forms


def common_word(word: str, allowed: set[str]) -> bool:
    """True for a plain single word that is ordinary English, hence not task vocabulary."""
    if not PLAIN_WORD.fullmatch(word):
        return False
    known = STOPLIST | allowed
    words = dictionary()
    return any(form in known or form in words for form in base_forms(word.lower()))


def static_path(raw: str, allowed: set[str]) -> str | None:
    """The literal prefix of a URL path before its first parameter, if it is task-specific."""
    raw = raw.rstrip(".,;:)")
    segments = []
    for segment in raw.strip("/").split("/"):
        if not segment or PARAM.match(segment) or "{" in segment or "<" in segment:
            break
        segments.append(segment)
    meaningful = [s for s in segments if not generic(s, allowed) and not VERSION.match(s)]
    if not meaningful:
        return None
    return "/" + "/".join(segments)


def status_pair(code: str, reason: str) -> str | None:
    """'409 Conflict' when the reason is the standard phrase for the code."""
    try:
        phrase = http.HTTPStatus(int(code)).phrase
    except ValueError:
        return None
    if not reason.lower().startswith(phrase.lower()):
        return None
    return f"{code} {phrase}"


def extract(spec: pathlib.Path, allowed: set[str], terms: dict[str, Term]) -> None:
    """Add the spec's task vocabulary to ``terms`` (keyed by lower-case text)."""
    in_code = False

    def add(text: str, kind: str, number: int, pattern: re.Pattern | None = None) -> None:
        key = text.lower()
        if key not in terms:
            terms[key] = Term(text, kind, f"{spec.name}:{number}", pattern or word_pattern(text))

    for number, line in enumerate(spec.read_text(errors="replace").splitlines(), 1):
        if FENCE.match(line):
            in_code = not in_code
            continue
        for match in URL_PATH.finditer(line):
            path = static_path(match.group(0), allowed)
            if path:
                add(path, "URL path", number,
                    re.compile(r"(?<![\w/.\-])" + re.escape(path) + r"(?![\w\-])", re.IGNORECASE))
        for match in STATUS.finditer(line):
            pair = status_pair(match.group(1), match.group(2))
            if pair and pair.lower() not in STOP_PAIRS and pair.lower() not in allowed:
                code, phrase = pair.split(" ", 1)
                add(pair, "HTTP status", number, re.compile(
                    r"(?<!\d)" + code + r"\s+" + r"\s+".join(map(re.escape, phrase.split()))
                    + r"(?![A-Za-z])", re.IGNORECASE))
        for regex, kind in ((UPPER, "UPPER_SNAKE code"), (SNAKE, "snake_case identifier"),
                            (CAMEL, "camelCase identifier")):
            for match in regex.finditer(line):
                if not generic(match.group(0), allowed):
                    add(match.group(0), kind, number)
        if in_code:
            for match in JSON_KEY.finditer(line):
                key = match.group(1)
                if not generic(key, allowed) and not common_word(key, allowed):
                    add(key, "JSON key", number)
        for match in QUOTED.finditer(line):
            word = match.group(1).strip(".-")
            if not generic(word, allowed) and not common_word(word, allowed):
                add(word, "quoted identifier", number)


def check_header(path: pathlib.Path, lines: list[str]) -> list[str]:
    problems = []
    for index, label in enumerate(("Harness", "Model")):
        line = lines[index] if index < len(lines) else ""
        if not re.match(rf"^{label}:\s*\S", line):
            problems.append(f"{path}:{index + 1}: line {index + 1} must be '{label}: <value>'")
    return problems


def scan(path: pathlib.Path, terms: list[Term]) -> tuple[list[Hit], list[str]]:
    lines = path.read_text(errors="replace").splitlines()
    problems = check_header(path, lines)
    skip = 0
    while skip < min(3, len(lines)) and HEADER.match(lines[skip]):
        skip += 1
    hits = []
    for number, line in enumerate(lines[skip:], skip + 1):
        for term in terms:
            if term.pattern.search(line):
                hits.append(Hit(path, number, term))
    return hits, problems


def main(argv: list[str] | None = None) -> int:
    parser = Parser(prog="mandate-lint",
                    description="Report task vocabulary from spec files that appears in "
                                "mandates, and check mandate headers. Exit 0 clean, 1 findings, "
                                "3 usage error.")
    parser.add_argument("--mandates", required=True, type=pathlib.Path,
                        help="directory of mandate .md files (searched recursively)")
    parser.add_argument("--spec", required=True, nargs="+", type=pathlib.Path,
                        help="spec files to take the task vocabulary from")
    parser.add_argument("--allow", action="append", default=[], metavar="WORD",
                        help="treat WORD as generic (repeatable)")
    parser.add_argument("--list-terms", action="store_true",
                        help="print the extracted vocabulary before scanning")
    args = parser.parse_args(argv)
    if not args.mandates.is_dir():
        return fail_usage(f"mandates directory not found: {args.mandates}")
    mandates = sorted(args.mandates.rglob("*.md"))
    if not mandates:
        return fail_usage(f"no .md files under {args.mandates}")
    missing = [str(s) for s in args.spec if not s.is_file()]
    if missing:
        return fail_usage(f"spec file not found: {', '.join(missing)}")
    allowed = {w.lower() for w in args.allow}
    vocabulary: dict[str, Term] = {}
    for spec in args.spec:
        extract(spec, allowed, vocabulary)
    terms = list(vocabulary.values())
    if args.list_terms:
        for term in terms:
            print(f"term: {term.text!r} ({term.kind}; {term.source})")
    hits: list[Hit] = []
    problems: list[str] = []
    for mandate in mandates:
        found, bad = scan(mandate, terms)
        hits += found
        problems += bad
    for problem in problems:
        print(problem)
    for hit in hits:
        print(hit)
    print(f"mandate-lint: {len(mandates)} mandate(s), {len(terms)} spec term(s), "
          f"{len(hits)} vocabulary hit(s), {len(problems)} header problem(s)")
    return 1 if hits or problems else 0


if __name__ == "__main__":
    sys.exit(main())
