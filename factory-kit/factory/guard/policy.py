#!/usr/bin/env python3
"""Tool-call policy shared by the Claude Code hook and the OpenCode plugin.

The policy decides whether one tool call of a seat is allowed. It denies:

  spec     reading a requirement file of a stage later than `open_stage`
  held     reading paths matching `held_paths`
  blind    the verifier reading, listing, diffing or running anything under the open
           stage folder until `verification/stage-N/seal` exists on hub main
  secret   printing environment secrets or reading credential files
  history  force pushes, ref deletion and history rewrites of `main`

Inputs: the seat name (`FACTORY_SEAT`), the run directory (`FACTORY_RUN_DIR`, holding
`input/` and `hub.git`) and `plan/run.json`. The run configuration is read from hub `main`
when the hub is reachable, so an uncommitted local edit cannot widen what a seat sees;
otherwise it is read from the seat's clone (cwd upward, then `<run>/seat/<seat>/`).

Command line: `policy.py --json` reads {"tool", "input", "cwd"} on stdin and prints
{"decision": "allow"|"deny", "reason": "..."}. Tool names of Claude Code (Read, Bash, ...)
and OpenCode (read, bash, ...) are both accepted.
"""
from __future__ import annotations

import fnmatch
import functools
import glob as globmod
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import globs, runconf  # noqa: E402

SEATS = ("lead", "builder", "verifier", "auditor")

# Credential locations. Patterns starting with `/**/` are checked on direct access only;
# the home-anchored forms below also stop recursive searches that would reach them.
SECRET_GLOBS = (
    "/**/.config/dark-factory/**",
    "/**/.ssh/**",
    "/**/.aws/credentials",
    "/**/.netrc",
    "/**/.git-credentials",
    "/**/.docker/config.json",
    "/**/.config/gh/hosts.yml",
    "/**/.claude/.credentials.json",
    "/**/.local/share/opencode/auth.json",
    "/proc/*/environ",
)
SECRET_HOME_GLOBS = (".config/dark-factory/**", ".ssh/**", ".aws/credentials")
HOME_ROOTS = ("/Users/*", "/home/*", "/root", "/var/root")
# File names that hold credentials wherever they are.
SECRET_NAMES = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_dsa", "id_ecdsa",
                "id_ed25519", ".env", ".env.*", "credentials", "credentials.json", ".netrc",
                ".git-credentials", "*.keychain", "*.keychain-db")
SECRET_NAME_SAFE = re.compile(r"\.(example|sample|template|dist|pub)$")
# Option values that are file-name patterns or filters, never paths that are read.
PATTERN_OPTION = re.compile(r"include|exclude|glob|ignore|name|type|regex|pattern|filter")
SECRET_REASON = "credential location; its content must never be printed"

SECRET_VAR = re.compile(r"(?i)(api[_-]?key|token|secret|passw(or)?d|credential|private[_-]?key|auth)")
VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
ENV_DUMP = re.compile(
    r"os\.environ(?!\s*(\[|\.get\b|\.setdefault\b|\.pop\b))"
    r"|process\.env(?!\s*(\.|\[))"
    r"|ENV\.(to_h|to_a|inspect|each)\b|%ENV\b"
)

NO_READ = {"echo", "printf", "true", "false", "test", "[", "[[", "basename", "dirname",
           "mkdir", "touch", "sleep", "which", "type", "command", "kill", "exit", "export",
           "unset", "set", "wait", ":"}
WRAPPERS = {"sudo", "doas", "nohup", "time", "nice", "timeout", "stdbuf", "caffeinate",
            "exec", "builtin", "command", "xargs", "watch", "chronic", "unbuffer"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INTERPRETER = re.compile(r"^(python[0-9.]*|node|nodejs|bun|deno|ruby|perl|php)$")
INLINE_FLAGS = {"-c", "-e", "-p", "-E", "-r", "--eval", "--print"}

# Options that take a separate value, per command, so the value is not taken for a path
# (or for the pattern that grep-like tools expect as their first positional).
VALUE_OPTS = {
    "grep": {"-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--regexp", "--file",
             "--max-count", "--context", "--include", "--exclude", "--exclude-dir"},
    "rg": {"-e", "-f", "-g", "-t", "-T", "-m", "-A", "-B", "-C", "-j", "-M", "-E", "--glob",
           "--iglob", "--type", "--type-not", "--max-count", "--max-depth", "--regexp",
           "--file", "--context", "--encoding", "--threads", "--max-columns"},
    "ag": {"-G", "-g", "-m", "-A", "-B", "-C", "--ignore", "--file-search-regex"},
    "sed": {"-e", "-f", "--expression", "--file"},
    "awk": {"-f", "-v", "-F"},
    "jq": {"--arg", "--argjson", "--slurpfile", "--rawfile", "-L"},
    "find": set(),
    "pytest": {"-k", "-m", "-c", "-p", "-o", "--rootdir", "--maxfail", "--junitxml",
               "--deselect", "--ignore", "--ignore-glob", "--basetemp"},
}
PATTERN_FIRST = {"grep": ("-e", "-f", "--regexp", "--file"),
                 "rg": ("-e", "-f", "--regexp", "--file"),
                 "ag": (), "ack": (), "sed": ("-e", "-f", "--expression", "--file"),
                 "awk": ("-f",), "jq": ()}
GREP_ALIASES = {"egrep": "grep", "fgrep": "grep", "zgrep": "grep", "ggrep": "grep",
                "gawk": "awk", "mawk": "awk", "nawk": "awk", "gsed": "sed", "ack": "ag"}
RECURSIVE_ALWAYS = {"find", "tree", "rg", "ag", "ack", "fd", "fdfind", "rsync", "tar",
                    "pytest", "py.test"}
RECURSIVE_FLAGS = {"grep": "rR", "ls": "R", "cp": "rRa", "scp": "r", "diff": "r", "zip": "r"}
IMPLICIT_CWD = {"find", "tree", "rg", "ag", "fd", "fdfind", "grep", "ls", "pytest", "py.test"}

GIT_VALUE_GLOBALS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
GIT_CONTENT = {"show", "diff", "log", "whatchanged", "format-patch", "grep", "archive",
               "blame", "annotate", "cat-file", "ls-tree", "ls-files", "difftool",
               "range-diff", "stash", "diff-tree", "diff-files", "diff-index", "bundle"}
GIT_NAMES_ONLY = {"--stat", "--name-only", "--name-status", "--numstat", "--shortstat",
                  "--summary", "--dirstat", "--no-patch", "-s", "--quiet"}
GIT_PATCH = {"-p", "-u", "--patch", "--patch-with-stat", "--patch-with-raw", "--cc", "-c",
             "--word-diff", "--full-diff", "--binary"}


@dataclass
class Protected:
    kind: str
    target: str
    is_glob: bool
    is_dir: bool
    reason: str
    reach: bool = True


@dataclass
class Context:
    seat: str
    env: dict
    run_dir: str | None = None
    hub: str | None = None
    clone: str | None = None
    conf: dict | None = None
    open_stage: int = 1
    items: list[Protected] = field(default_factory=list)
    # (folder relative to a clone root, reason): folders this seat may not open.
    blind: list[tuple[str, str]] = field(default_factory=list)
    # Reasons plan/run.json is invalid; non-empty puts the guard in recovery mode.
    config_error: list[str] = field(default_factory=list)
    # How the shipped-check program is recognised in a command line (builder only).
    check_sig: dict | None = None


# ---------------------------------------------------------------- paths


def real(path: str) -> str:
    return os.path.realpath(path)


def expand(token: str, cwd: str, env: dict) -> str:
    def repl(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        if name == "PWD":
            return cwd
        return env.get(name, m.group(0))

    out = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", repl, token)
    if out.startswith("~"):
        home = env.get("HOME") or os.path.expanduser("~")
        if out == "~" or out.startswith("~/"):
            out = home + out[1:]
    return out


def resolve(token: str, cwd: str, env: dict) -> str:
    path = expand(token, cwd, env)
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return real(path)


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def real_glob(pattern: str) -> str:
    """Resolve symlinks in the literal prefix of a glob so it compares with real paths."""
    prefix = globs.static_prefix(pattern)
    rest = pattern[len(prefix):]
    return real(prefix) + rest if prefix else pattern


# ---------------------------------------------------------------- context


def git_out(args: list[str]) -> str | None:
    try:
        proc = subprocess.run(["git", *args], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.decode(errors="replace") if proc.returncode == 0 else None


def find_clone(cwd: str) -> str | None:
    cur = Path(cwd)
    for cand in (cur, *cur.parents):
        if (cand / runconf.RUN_JSON).is_file():
            return str(cand)
    return None


def build_context(seat: str, cwd: str, env: dict) -> Context:
    ctx = Context(seat=seat, env=env)
    run_dir = env.get("FACTORY_RUN_DIR")
    ctx.clone = find_clone(cwd)
    if not ctx.clone and run_dir and seat:
        cand = os.path.join(run_dir, "seat", seat)
        if os.path.isfile(os.path.join(cand, runconf.RUN_JSON)):
            ctx.clone = cand
    local_data = None
    if ctx.clone:
        try:
            local_data = Path(ctx.clone, runconf.RUN_JSON).read_bytes()
        except OSError:
            local_data = None
    local_raw = runconf.parse(local_data)
    if not run_dir and env.get("FACTORY_HOME") and local_raw and isinstance(local_raw.get("run_id"), str):
        run_dir = os.path.join(env["FACTORY_HOME"], "runs", local_raw["run_id"])
    ctx.run_dir = real(run_dir) if run_dir else None

    hub = env.get("FACTORY_HUB")
    if not hub and ctx.run_dir and os.path.isdir(os.path.join(ctx.run_dir, "hub.git")):
        hub = os.path.join(ctx.run_dir, "hub.git")
    if not hub and ctx.clone:
        url = (git_out(["-C", ctx.clone, "remote", "get-url", "origin"]) or "").strip()
        if url and os.path.isdir(url):
            hub = url
    ctx.hub = hub

    # Hub main is authoritative; the clone's copy is used until run.json is on main.
    hub_data = git_out(["-C", hub, "cat-file", "blob", "main:" + runconf.RUN_JSON]) if hub else None
    data = hub_data if hub_data is not None else local_data
    ctx.conf, ctx.config_error = runconf.load(data, ctx.run_dir)
    ctx.open_stage = runconf.open_stage(ctx.conf)

    base = ctx.clone or cwd
    for entry in runconf.stages(ctx.conf):
        if entry["n"] > ctx.open_stage:
            path = real(entry["spec"])
            ctx.items.append(Protected(
                "spec", path, False, False,
                f"requirement file of stage {entry['n']} is closed until stage "
                f"{entry['n']} opens (open_stage is {ctx.open_stage})"))
    for held in (ctx.conf or {}).get("held_paths") or []:
        pattern = real_glob(held)
        is_glob = globs.has_magic(pattern)
        ctx.items.append(Protected("held", pattern, is_glob, is_glob or os.path.isdir(pattern),
                                   "held-back path; no seat may read it"))

    for pattern in SECRET_GLOBS:
        ctx.items.append(Protected("secret", pattern, True, True, SECRET_REASON, reach=False))
    reach_globs = [f"{root}/{g}" for root in HOME_ROOTS for g in SECRET_HOME_GLOBS]
    if env.get("HOME"):
        reach_globs += [f"{real(env['HOME'])}/{g}" for g in SECRET_HOME_GLOBS]
    if env.get("FACTORY_SECRETS_DIR"):
        reach_globs.append(real(expand(env["FACTORY_SECRETS_DIR"], base, env)) + "/**")
    if env.get("FACTORY_HOME"):
        fh = real(expand(env["FACTORY_HOME"], base, env))
        reach_globs += [f"{fh}/seats/{other}/**" for other in SEATS if other != seat]
    for pattern in reach_globs:
        ctx.items.append(Protected("secret", pattern, True, True, SECRET_REASON))

    if seat == "verifier":
        folder = runconf.folder(ctx.conf, ctx.open_stage)
        seal = f"main:verification/stage-{ctx.open_stage}/seal"
        sealed = bool(hub) and git_out(["-C", hub, "cat-file", "-e", seal]) is not None
        if not sealed:
            ctx.blind.append((folder, f"the verifier may not open {folder}/ until "
                                      f"verification/stage-{ctx.open_stage}/seal is on hub main"))
    if seat == "builder":
        ctx.blind.append(("verification", "the builder may not read or run the verifier's "
                                          "suite, seals or verdicts (verification/)"))
        ctx.check_sig = check_signature((ctx.conf or {}).get("check_cmd"), base, env)
    if ctx.blind:
        roots = [r for r in (ctx.clone,) if r]
        if ctx.run_dir:
            roots.append(os.path.join(ctx.run_dir, "result"))
            roots.extend(str(p) for p in Path(ctx.run_dir, "seat").glob("*") if p.is_dir())
        seen = set()
        for folder, reason in ctx.blind:
            for root in roots:
                target = os.path.join(real(root), folder)
                if target not in seen:
                    seen.add(target)
                    ctx.items.append(Protected("blind", target, False, True, reason))
    return ctx


GENERIC_RUNNERS = {"make", "npm", "npx", "pnpm", "yarn", "docker", "uv", "uvx", "poetry",
                   "pipenv", "bash", "sh", "zsh", "env", "node", "bun", "deno"}


def check_signature(check_cmd, base: str, env: dict) -> dict | None:
    """What identifies the shipped-check program in a command line, from `check_cmd`."""
    if not isinstance(check_cmd, str) or not check_cmd.strip():
        return None
    text = re.sub(r"\{[a-z_]+\}", "X", check_cmd)
    cmds = simple_commands(tokenize(text))
    if not cmds:
        return None
    words = strip_prefix(cmds[0][0])
    if not words:
        return None
    name = os.path.basename(words[0])
    args = words[1:]
    if INTERPRETER.match(name):
        if "-m" in args[:-1]:
            return {"module": args[args.index("-m") + 1]}
        script = next((a for a in args if not a.startswith("-")), None)
        return {"script": resolve(script, base, env)} if script else None
    if name in GENERIC_RUNNERS:
        target = next((a for a in args if not a.startswith("-")), None)
        if target and ("/" in target or "." in target):
            return {"script": resolve(target, base, env)}
        return {"program": name, "subcommand": target} if target else None
    if "/" in words[0]:
        return {"script": resolve(words[0], base, env)}
    return {"program": name}


def blind_reason(ctx: Context, folder: str) -> str:
    return next((r for f, r in ctx.blind if f == folder), "closed folder")


# ---------------------------------------------------------------- matching


def dynamic_blind(ctx: Context, path: str) -> Protected | None:
    """`path` lies in a closed folder of any clone of the result repository."""
    for folder, reason in ctx.blind:
        depth = len(globs.segments(folder))
        cur = Path(path)
        for cand in (cur, *cur.parents):
            parts = cand.parts
            if len(parts) <= depth:
                break
            if "/".join(parts[-depth:]) == folder:
                root = Path(*parts[:-depth])
                if (root / runconf.RUN_JSON).is_file():
                    return Protected("blind", str(cand), False, True, reason)
    return None


def secret_name(name: str) -> bool:
    return not SECRET_NAME_SAFE.search(name) and any(
        fnmatch.fnmatchcase(name, p) for p in SECRET_NAMES)


def witnesses(segment: str) -> list[str]:
    """Concrete names a glob segment matches (shortest and padded forms)."""
    base = re.sub(r"\[[^\]]*\]", "x", segment).replace("?", "x")
    return [base.replace("*", ""), base.replace("*", "x")]


def segments_overlap(a: str, b: str) -> bool:
    """Some single path segment may match both glob segments `a` and `b`."""
    if not globs.has_magic(a) and not globs.has_magic(b):
        return a == b
    return any(fnmatch.fnmatchcase(w, b) for w in witnesses(a)) or any(
        fnmatch.fnmatchcase(w, a) for w in witnesses(b))


def patterns_intersect(a: str, b: str) -> bool:
    """Some path may match both absolute globs `a` and `b`."""
    pa, pb = tuple(globs.segments(a)), tuple(globs.segments(b))

    @functools.lru_cache(maxsize=None)
    def walk(i: int, j: int) -> bool:
        if i < len(pa) and pa[i] == "**":
            return walk(i + 1, j) or (j < len(pb) and walk(i, j + 1))
        if j < len(pb) and pb[j] == "**":
            return walk(i, j + 1) or (i < len(pa) and walk(i + 1, j))
        if i == len(pa) or j == len(pb):
            return i == len(pa) and j == len(pb)
        return segments_overlap(pa[i], pb[j]) and walk(i + 1, j + 1)

    return walk(0, 0)


def names_secret(segment: str) -> bool:
    """A file-name glob that itself names a credential file (`*.pem`, `.env*`, ...)."""
    if not re.sub(r"\[[^\]]*\]|[*?]", "", segment):
        return False
    if not globs.has_magic(segment):
        return secret_name(segment)
    return any(segments_overlap(segment, p) for p in SECRET_NAMES) and not any(
        SECRET_NAME_SAFE.search(w) for w in witnesses(segment))


def hit_access(ctx: Context, path: str) -> Protected | None:
    for item in ctx.items:
        if item.is_glob:
            cur = Path(path)
            if any(globs.glob_match(item.target, str(p)) for p in (cur, *cur.parents)):
                return item
        elif inside(path, item.target):
            return item
    found = dynamic_blind(ctx, path)
    if found:
        return found
    if secret_name(os.path.basename(path)):
        return Protected("secret", path, False, False, SECRET_REASON)
    return None


def hit_recursive(ctx: Context, path: str) -> Protected | None:
    """A recursive read rooted at `path` (search, copy, archive, test run)."""
    found = hit_access(ctx, path)
    if found:
        return found
    for item in ctx.items:
        if not item.reach:
            continue
        if item.is_glob:
            if globs.pattern_reaches(item.target, path, True):
                return item
        elif inside(item.target, path):
            return item
    if os.path.isfile(os.path.join(path, runconf.RUN_JSON)):
        for folder, reason in ctx.blind:
            if os.path.exists(os.path.join(path, folder)):
                return Protected("blind", os.path.join(path, folder), False, True, reason)
    return None


def hit_pattern(ctx: Context, pattern: str) -> Protected | None:
    """An absolute glob pattern that names a protected path, or whose actual matches
    include one. A pattern that could only match one in theory is not refused."""
    prefix = globs.static_prefix(pattern)
    found = hit_access(ctx, real(prefix)) if prefix and prefix != "/" else None
    if found:
        return found
    last = (globs.segments(pattern) or [""])[-1]
    if names_secret(last):
        return Protected("secret", pattern, True, False, SECRET_REASON)
    for item in ctx.items:
        if not item.reach:
            continue
        if item.is_glob:
            if not patterns_intersect(pattern, item.target):
                continue
            # Decide on the files that exist where both patterns can match.
            mine, theirs = real(prefix or "/"), globs.static_prefix(item.target)
            root = mine if inside(mine, theirs) else theirs
            matches = (lambda f: globs.glob_match(pattern, f)
                       and globs.glob_match(item.target, f))
        else:
            if not globs.pattern_reaches(pattern, item.target, item.is_dir):
                continue
            root = item.target if item.is_dir else None
            matches = (lambda f: globs.glob_match(pattern, f))
        if root and os.path.isdir(root):
            files = list(itertools.islice(walk_files(root), 5001))
            if len(files) <= 5000 and not any(matches(f) for f in files):
                continue
        return item
    # Expand against the file system (without descending through `**`, as a shell without
    # globstar would) to catch protected files in clones the context does not list.
    for path in itertools.islice(globmod.iglob(pattern), 2000):
        found = hit_access(ctx, real(path))
        if found:
            return found
    return None


def walk_files(root: str):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            yield os.path.join(dirpath, name)


def deny(item: Protected, what: str) -> str:
    return f"[{item.kind}] {what}: {item.reason}"


# ---------------------------------------------------------------- shell parsing


@dataclass
class Heredoc:
    prefix: str
    body: str


def scan_shell(text: str) -> tuple[str, list[str], list[Heredoc]]:
    """Split out command substitutions and heredoc bodies.

    Returns the top-level text (substitutions replaced by a placeholder, unquoted newlines
    turned into ';'), the substitution bodies and the heredoc bodies."""
    out: list[str] = []
    subs: list[str] = []
    docs: list[Heredoc] = []
    pending: list[tuple[str, bool, str]] = []
    i, n = 0, len(text)
    quote = None
    line_start = 0
    while i < n:
        c = text[i]
        if quote == "'":
            out.append(c)
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if text[i + 1] == "\n":
                out.append(" ")
            else:
                out.append(text[i:i + 2])
            i += 2
            continue
        if c == "'" and quote is None:
            quote = "'"
            out.append(c)
            i += 1
            continue
        if c == '"':
            quote = None if quote == '"' else '"'
            out.append(c)
            i += 1
            continue
        if text.startswith("$(", i) or c == "`" or (quote is None and text.startswith(("<(", ">("), i)):
            if c == "`":
                j = text.find("`", i + 1)
                j = n if j == -1 else j
                subs.append(text[i + 1:j])
                i = j + 1
            else:
                depth, j = 1, i + 2
                while j < n and depth:
                    if text[j] == "(":
                        depth += 1
                    elif text[j] == ")":
                        depth -= 1
                    j += 1
                subs.append(text[i + 2:j - 1] if depth == 0 else text[i + 2:])
                i = j
            out.append("__SUBST__")
            continue
        if quote is None and c == "#" and (i == 0 or text[i - 1] in " \t\n;&|()"):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        if quote is None and text.startswith("<<", i) and not text.startswith("<<<", i):
            m = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z0-9_.-]+)\2", text[i:])
            if m:
                pending.append((m.group(3), m.group(1) == "-", "".join(out)[line_start:]))
                out.append(" ")
                i += m.end()
                continue
        if quote is None and c in ";&|":
            line_start = len("".join(out)) + 1
        if quote is None and c == "\n":
            out.append(";")
            line_start = len("".join(out))
            i += 1
            for delim, strip, prefix in pending:
                body = []
                while i < n:
                    end = text.find("\n", i)
                    end = n if end == -1 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    body.append(line)
                docs.append(Heredoc(prefix, "\n".join(body)))
            pending = []
            continue
        out.append(c)
        i += 1
    return "".join(out), subs, docs


SEPARATORS = {";", ";;", "&&", "||", "|", "|&", "&", "(", ")", "{", "}", "!"}
REDIRECTS = {">", ">>", "<", "<>", ">|", "&>", "&>>", ">&", "<&"}


def tokenize(text: str) -> list[str]:
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:
        return text.split()


def simple_commands(tokens: list[str]) -> list[tuple[list[str], list[str]]]:
    """Split tokens into simple commands: (words, redirection targets)."""
    out = []
    words: list[str] = []
    redirs: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in SEPARATORS or (tok and set(tok) <= set(";&|()") and tok not in REDIRECTS):
            if words or redirs:
                out.append((words, redirs))
            words, redirs = [], []
        elif tok in REDIRECTS or (tok and set(tok) <= set("<>&") and tok != "&"):
            if i + 1 < len(tokens) and not (tok.endswith("&") and tokens[i + 1].isdigit()):
                redirs.append(tokens[i + 1])
            if words and words[-1].isdigit():
                words.pop()
            i += 1
        else:
            words.append(tok)
        i += 1
    if words or redirs:
        out.append((words, redirs))
    return out


def strip_prefix(words: list[str]) -> list[str]:
    """Drop variable assignments and wrapper commands in front of the real command."""
    i = 0
    while i < len(words):
        w = words[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            i += 1
            continue
        name = os.path.basename(w)
        if name in WRAPPERS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or re.fullmatch(r"[0-9.]+[smhd]?", words[i])):
                if words[i] in ("-n", "-u", "-g", "-k", "-s", "-I", "-L", "-P", "-d") \
                        and i + 1 < len(words):
                    i += 1
                i += 1
            continue
        if name == "env":
            j = i + 1
            while j < len(words) and (words[j].startswith("-") or "=" in words[j]):
                if words[j] in ("-u", "-C", "-S", "--unset", "--chdir") and j + 1 < len(words):
                    j += 1
                j += 1
            if j >= len(words):
                return words[i:]
            i = j
            continue
        break
    return words[i:]


def path_candidates(token: str) -> list[str]:
    if not token or "://" in token or token == "__SUBST__" or token == "-":
        return []
    out = []
    if token.startswith("-"):
        if "=" in token:
            token = token.split("=", 1)[1]
        else:
            return []
    elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
        token = token.split("=", 1)[1]
    if token.startswith("@"):
        out.append(token[1:])
    out.append(token)
    if ":" in token:
        out.extend(p for p in token.split(":") if p)
    return [t for t in out if t]


# ---------------------------------------------------------------- shell rules


class Shell:
    def __init__(self, ctx: Context, cwd: str):
        self.ctx = ctx
        self.cwd = cwd

    def check(self, command: str, depth: int = 0) -> str | None:
        if depth > 6:
            return "[guard] command nesting too deep to analyse"
        top, subs, docs = scan_shell(command)
        for sub in subs:
            found = self.check(sub, depth + 1)
            if found:
                return found
        for doc in docs:
            found = self.check_heredoc(doc, depth)
            if found:
                return found
        for words, redirs in simple_commands(tokenize(top)):
            found = self.check_simple(words, redirs, depth)
            if found:
                return found
        return None

    def check_heredoc(self, doc: Heredoc, depth: int) -> str | None:
        cmds = simple_commands(tokenize(doc.prefix))
        if not cmds:
            return None
        words = strip_prefix(cmds[-1][0])
        if not words:
            return None
        name = os.path.basename(words[0])
        if name in SHELLS:
            return self.check(doc.body, depth + 1)
        if INTERPRETER.match(name):
            return self.check_code(doc.body)
        return None

    # -- one simple command

    def check_simple(self, words: list[str], redirs: list[str], depth: int) -> str | None:
        ctx = self.ctx
        for target in redirs:
            found = self.access_token(target)
            if found:
                return found
        words = strip_prefix(words)
        if not words:
            return None
        name = os.path.basename(words[0])
        args = words[1:]

        if name in ("cd", "pushd"):
            dest = next((a for a in args if not a.startswith("-")), None)
            if dest is None:
                self.cwd = ctx.env.get("HOME", self.cwd)
                return None
            if dest == "__SUBST__":
                return None
            path = resolve(dest, self.cwd, ctx.env)
            found = hit_access(ctx, path)
            if found:
                return deny(found, f"cd {dest}")
            self.cwd = path
            return None
        if name == "popd":
            return None

        here = hit_access(ctx, real(self.cwd))
        if here:
            return deny(here, f"working directory {self.cwd}")

        found = self.secret_command(name, args) or self.shipped_check(words[0], args)
        if found:
            return found

        if name in SHELLS:
            for i, a in enumerate(args):
                if a == "-c" or (a.startswith("-") and not a.startswith("--") and a.endswith("c")):
                    if i + 1 < len(args):
                        return self.check(args[i + 1], depth + 1)
        if name == "eval":
            return self.check(" ".join(args), depth + 1)
        if INTERPRETER.match(name):
            for i, a in enumerate(args):
                if a in INLINE_FLAGS and i + 1 < len(args):
                    found = self.check_code(args[i + 1])
                    if found:
                        return found
        if name == "git":
            return self.check_git(args)
        if name in NO_READ:
            return None
        return self.check_paths(name, args)

    def secret_command(self, name: str, args: list[str]) -> str | None:
        reason = None
        if name == "printenv":
            reason = "printenv prints environment values"
        elif name == "env":
            reason = "env without a command prints the environment"
        elif name == "set":
            if not args:
                reason = "set without arguments prints every variable"
        elif name in ("export", "declare", "typeset", "readonly"):
            if not args or all(re.fullmatch(r"-[pxr]+", a) for a in args):
                reason = f"{name} without names prints the environment"
        elif name == "security" and args and (
                args[0].startswith("find-") and args[0].endswith("password")
                or args[0] in ("dump-keychain", "export", "find-key")):
            reason = "keychain secrets may not be read"
        elif name == "ps" and any(a == "-E" or (not a.startswith("-") and "e" in a and a.isalpha())
                                  for a in args):
            reason = "ps with the environment column prints secrets"
        elif name in ("echo", "printf", "print"):
            for a in args:
                for var in VAR_REF.findall(a):
                    if SECRET_VAR.search(var):
                        reason = f"printing ${var} would expose a credential"
        elif name == "gh" and args[:2] == ["auth", "token"] or (
                name == "gh" and args[:2] == ["auth", "status"]
                and any(a in ("-t", "--show-token") for a in args)):
            reason = "gh auth token prints a credential"
        elif name == "launchctl" and args[:1] == ["getenv"]:
            reason = "launchctl getenv prints environment values"
        if reason:
            return f"[secret] {reason}"
        return None

    def shipped_check(self, command: str, args: list[str]) -> str | None:
        """The builder may not run the shipped checks (only verifier and auditor do)."""
        sig = self.ctx.check_sig
        if not sig:
            return None
        name = os.path.basename(command)
        hit = False
        if "module" in sig and INTERPRETER.match(name) and "-m" in args[:-1]:
            module = args[args.index("-m") + 1]
            hit = module == sig["module"] or module.startswith(sig["module"] + ".")
        elif "script" in sig:
            hit = any(resolve(t, self.cwd, self.ctx.env) == sig["script"]
                      for t in [command, *args] if t and not t.startswith("-") and "://" not in t)
        elif "program" in sig and name == sig["program"]:
            hit = not sig.get("subcommand") or sig["subcommand"] in args
        if hit:
            return ("[check] only the verifier and the auditor run the shipped checks "
                    "(plan/run.json check_cmd); run your own tests on explicit paths")
        return None

    def check_code(self, code: str) -> str | None:
        if ENV_DUMP.search(code):
            return "[secret] inline code dumps the whole environment"
        for m in re.finditer(r"'([^'\n]*)'|\"([^\"\n]*)\"", code):
            literal = m.group(1) if m.group(1) is not None else m.group(2)
            if literal and not re.search(r"\s", literal):
                found = self.access_token(literal)
                if found:
                    return found
        return None

    def access_token(self, token: str) -> str | None:
        for cand in path_candidates(token):
            if globs.has_magic(cand):
                pattern = resolve(cand, self.cwd, self.ctx.env) if not os.path.isabs(cand) \
                    else expand(cand, self.cwd, self.ctx.env)
                found = hit_pattern(self.ctx, pattern)
            else:
                found = hit_access(self.ctx, resolve(cand, self.cwd, self.ctx.env))
            if found:
                return deny(found, token)
        return None

    def recursive_token(self, token: str) -> str | None:
        found = self.access_token(token)
        if found:
            return found
        for cand in path_candidates(token):
            if globs.has_magic(cand):
                continue
            item = hit_recursive(self.ctx, resolve(cand, self.cwd, self.ctx.env))
            if item:
                return deny(item, f"recursive read of {token}")
        return None

    def check_paths(self, name: str, args: list[str]) -> str | None:
        family = GREP_ALIASES.get(name, name)
        if INTERPRETER.match(name) and "-m" in args[:-1]:
            at = args.index("-m")
            family, args = args[at + 1], args[at + 2:]
        value_opts = VALUE_OPTS.get(family, set())
        positionals: list[str] = []
        options: list[str] = []
        pattern_given = False
        if family == "find":
            i = 0
            while i < len(args) and args[i] in ("-H", "-L", "-P"):
                i += 1
            while i < len(args) and not args[i].startswith(("-", "(", "!")):
                positionals.append(args[i])
                i += 1
            options = [a for a in args[i:] if a.startswith("-")]
        else:
            i = 0
            end_of_opts = False
            while i < len(args):
                a = args[i]
                if not end_of_opts and a == "--":
                    end_of_opts = True
                elif not end_of_opts and a.startswith("-") and a != "-":
                    options.append(a)
                    if a.split("=", 1)[0] in PATTERN_FIRST.get(family, ()):
                        pattern_given = True
                    if a in value_opts and i + 1 < len(args):
                        i += 1
                else:
                    positionals.append(a)
                i += 1
        if family in PATTERN_FIRST and not pattern_given and positionals:
            positionals = positionals[1:]

        recursive = family in RECURSIVE_ALWAYS
        flags = RECURSIVE_FLAGS.get(family, "")
        for o in options:
            if o in ("--recursive", "--dereference-recursive", "--archive") and flags:
                recursive = True
            elif flags and not o.startswith("--") and any(ch in o[1:] for ch in flags):
                recursive = True
        targets = positionals
        if recursive and not targets and family in IMPLICIT_CWD:
            targets = ["."]
        for opt in options:
            name = opt.split("=", 1)[0]
            if "=" in opt and not PATTERN_OPTION.search(name) and "deselect" not in name:
                found = self.access_token(opt)
                if found:
                    return found
        for t in targets:
            found = self.recursive_token(t) if recursive else self.access_token(t)
            if found:
                return found
        return None

    # -- git

    def check_git(self, args: list[str]) -> str | None:
        ctx = self.ctx
        cwd = self.cwd
        i = 0
        while i < len(args) and args[i].startswith("-"):
            a = args[i]
            if a in GIT_VALUE_GLOBALS and i + 1 < len(args):
                if a == "-C":
                    cwd = resolve(args[i + 1], cwd, ctx.env)
                    found = hit_access(ctx, cwd)
                    if found:
                        return deny(found, f"git -C {args[i + 1]}")
                i += 2
                continue
            i += 1
        if i >= len(args):
            return None
        sub, rest = args[i], args[i + 1:]

        found = self.git_history(sub, rest, cwd)
        if found:
            return f"[history] {found}"
        if sub == "credential" or (sub == "config" and any("credential" in a for a in rest)):
            return "[secret] git credential data may not be printed"
        if sub in GIT_CONTENT:
            return self.git_content(sub, rest, cwd)
        return None

    def git_history(self, sub: str, rest: list[str], cwd: str) -> str | None:
        if sub in ("filter-branch", "filter-repo", "replace"):
            return f"git {sub} rewrites history"
        if sub == "update-ref" and any(a in ("main", "refs/heads/main") for a in rest):
            return "git update-ref on main rewrites history"
        if sub == "branch" and "main" in rest and any(
                a in ("-f", "--force", "-D", "-d", "--delete", "-M", "-m", "--move", "-C")
                for a in rest):
            return "moving or deleting branch main rewrites history"
        if sub != "push":
            return None
        force = delete = everything = False
        positionals = []
        for a in rest:
            if a in ("--force", "--force-if-includes") or a.startswith("--force-with-lease"):
                force = True
            elif a in ("--delete", "--prune"):
                delete = True
            elif a == "--mirror":
                return "git push --mirror can overwrite main"
            elif a in ("--all", "--branches"):
                everything = True
            elif a.startswith("-") and not a.startswith("--"):
                if "f" in a[1:]:
                    force = True
                if "d" in a[1:]:
                    delete = True
            elif not a.startswith("-"):
                positionals.append(a)
        refspecs = positionals[1:]
        current = (git_out(["-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"]) or "").strip()

        def dst_is_main(spec: str) -> bool:
            spec = spec.lstrip("+")
            dst = spec.split(":", 1)[1] if ":" in spec else spec
            if dst in ("HEAD", "@", ""):
                dst = current
            return dst in ("main", "refs/heads/main")

        targets_main = everything or any(dst_is_main(s) for s in refspecs) or (
            not refspecs and current in ("main", "", "HEAD"))
        if any(s.startswith("+") and dst_is_main(s) for s in refspecs):
            return "forced refspec on main"
        if any(s.startswith(":") and dst_is_main(s) for s in refspecs):
            return "deleting main"
        if targets_main and force:
            return "git push --force on main rewrites history"
        if targets_main and delete:
            return "deleting main"
        return None

    def git_content(self, sub: str, rest: list[str], cwd: str) -> str | None:
        ctx = self.ctx
        top = self.repo_top(cwd)
        pathspecs: list[str] = []
        excludes: list[str] = []
        revpaths: list[str] = []
        options: list[str] = []
        positionals: list[str] = []
        after = False
        for a in rest:
            if after:
                pathspecs.append(a)
            elif a == "--":
                after = True
            elif a.startswith("-"):
                options.append(a)
            else:
                positionals.append(a)
        if sub == "grep" and not any(o in ("-e", "-f") or o.startswith(("-e", "--regexp")) for o in options):
            positionals = positionals[1:]
        if sub == "stash":
            if not positionals or positionals[0] != "show":
                return None
            positionals = positionals[1:]
        for p in positionals:
            m = re.match(r"^([^:]*):(.+)$", p)
            if m and not os.path.exists(os.path.join(cwd, p)):
                revpaths.append(m.group(2))
            elif os.path.lexists(os.path.join(cwd, expand(p, cwd, ctx.env))) or globs.has_magic(p):
                pathspecs.append(p)
        includes = []
        for spec in pathspecs:
            m = re.match(r"^:(?:\(([^)]*)\)|([!^/]*))(.*)$", spec)
            if m:
                magic = (m.group(1) or m.group(2) or "")
                body = m.group(3)
                if "exclude" in magic or "!" in magic or "^" in magic:
                    excludes.append(self.root_join(top, cwd, body, "top" in magic or "/" in magic))
                    continue
                includes.append(self.root_join(top, cwd, body, "top" in magic or "/" in magic))
            else:
                includes.append(resolve(spec, cwd, ctx.env))

        for path in revpaths:
            base = cwd if path.startswith(("./", "../")) else (top or cwd)
            full = real(os.path.join(base, path))
            found = hit_access(ctx, full)
            if not found and ctx.blind:
                found = hit_recursive(ctx, full)
                if found and found.kind != "blind":
                    found = None
                if not found:
                    found = self.rel_in_blind(path)
            if found:
                return deny(found, f"git {sub} {path}")

        for path in includes:
            found = hit_access(ctx, path)
            if found:
                return deny(found, f"git {sub} pathspec")
            if ctx.blind:
                found = hit_recursive(ctx, path)
                if found and found.kind == "blind" and not self.excluded(found, excludes, top):
                    return deny(found, f"git {sub} pathspec covers a closed folder")

        if not ctx.blind:
            return None
        if self.git_patchy(sub, options, positionals) and not includes and not revpaths:
            folders = ", ".join(f"{f}/" for f, _ in ctx.blind)
            return (f"[blind] git {sub} without a pathspec may show {folders}; restrict it "
                    f"with `-- <path>` outside them ({'; '.join(r for _, r in ctx.blind)})")
        return None

    def excluded(self, item: Protected, excludes: list[str], top: str | None) -> bool:
        return any(inside(item.target, e) for e in excludes)

    def git_patchy(self, sub: str, options: list[str], positionals: list[str]) -> bool:
        names_only = any(o in GIT_NAMES_ONLY or o.startswith(("--stat", "--dirstat")) for o in options)
        patch = any(o in GIT_PATCH or o.startswith(("--word-diff", "-L", "--unified", "-U"))
                    for o in options)
        if sub in ("log", "whatchanged", "stash", "diff-tree"):
            return patch
        if sub in ("show", "diff", "difftool", "diff-files", "diff-index", "range-diff",
                   "format-patch"):
            return patch or not names_only
        if sub == "cat-file":
            return not any(o in ("-t", "-s", "-e") for o in options)
        if sub == "ls-tree":
            return any(o in ("-r", "-t") or (o.startswith("-") and "r" in o[1:] and not o.startswith("--"))
                       for o in options)
        return True

    def repo_top(self, cwd: str) -> str | None:
        cur = Path(cwd)
        for cand in (cur, *cur.parents):
            if (cand / ".git").exists():
                return str(cand)
        return None

    def root_join(self, top: str | None, cwd: str, body: str, from_top: bool) -> str:
        base = top if (from_top and top) else cwd
        return real(os.path.join(base, body)) if body else real(base)

    def rel_in_blind(self, rel: str) -> Protected | None:
        rel = rel.strip("/")
        for folder, reason in self.ctx.blind:
            if rel == folder or rel.startswith(folder + "/"):
                return Protected("blind", rel, False, True, reason)
        return None


# ---------------------------------------------------------------- tool calls

TOOL_ALIASES = {
    "read": "read", "notebookread": "read", "view": "read",
    "write": "write", "edit": "write", "multiedit": "write", "notebookedit": "write",
    "glob": "glob", "grep": "grep", "ls": "list", "list": "list",
    "bash": "bash", "shell": "bash",
    "patch": "patch", "apply_patch": "patch", "applypatch": "patch",
}


def first(d: dict, *keys: str):
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v:
            return v
    return None


def patch_paths(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        m = re.match(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", line) \
            or re.match(r"^\*\*\* Move to: (.+)$", line) \
            or re.match(r"^(?:---|\+\+\+) (?:[ab]/)?(\S+)", line)
        if m and m.group(1) != "/dev/null":
            out.append(m.group(1).strip())
    return out


PATH_KEYS = ("file_path", "filePath", "notebook_path", "notebookPath", "path", "paths",
             "file", "files", "dir", "directory", "target", "source", "destination")
COMMAND_KEYS = ("command", "cmd", "script")
RECOVERY_COMMANDS = {"git", "cd", "pwd", "true", "echo", "printf", "ls"}
RECOVERY_READERS = {"cat", "head", "tail", "jq", "python", "python3"}


def is_run_json(token: str, cwd: str, env: dict) -> bool:
    return resolve(token, cwd, env).endswith("/" + runconf.RUN_JSON)


def recovery_command(command: str, cwd: str, env: dict) -> bool:
    """Commands the lead may run while plan/run.json is invalid: git, plus reading or
    rewriting plan/run.json itself."""
    top, subs, docs = scan_shell(command)
    if not all(recovery_command(s, cwd, env) for s in subs):
        return False
    for words, redirs in simple_commands(tokenize(top)):
        if any(r != "/dev/null" and not r.isdigit() and not is_run_json(r, cwd, env)
               for r in redirs):
            return False
        words = strip_prefix(words)
        if not words:
            continue
        name = os.path.basename(words[0])
        if name == "cd":
            dest = next((a for a in words[1:] if not a.startswith("-")), None)
            cwd = resolve(dest, cwd, env) if dest else env.get("HOME", cwd)
            continue
        if name in RECOVERY_COMMANDS:
            continue
        args = words[1:]
        if name in ("python", "python3"):
            if args[:2] != ["-m", "json.tool"]:
                return False
            args = args[2:]
        files = [a for a in args if not a.startswith("-")]
        if name == "jq":
            files = files[1:]
        if name in RECOVERY_READERS and files and all(is_run_json(f, cwd, env) for f in files):
            continue
        return False
    return True


def recovery_allowed(ctx: Context, kind: str | None, tool_input: dict, cwd: str) -> bool:
    if ctx.seat != "lead":
        return False
    if kind in ("read", "write"):
        path = first(tool_input, "file_path", "filePath", "path")
        return bool(path) and is_run_json(path, cwd, ctx.env)
    if kind == "bash":
        command = first(tool_input, "command", "cmd") or ""
        workdir = first(tool_input, "workdir", "cwd")
        return recovery_command(command, resolve(workdir, cwd, ctx.env) if workdir else cwd,
                                ctx.env)
    return False


def decide(tool: str, tool_input: dict, cwd: str, env: dict | None = None,
           seat: str | None = None) -> tuple[str, str]:
    """Return ("allow"|"deny", reason)."""
    env = dict(os.environ if env is None else env)
    seat = seat if seat is not None else env.get("FACTORY_SEAT", "")
    cwd = real(cwd or os.getcwd())
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    kind = TOOL_ALIASES.get((tool or "").lower())
    if kind is None:
        # Unknown tools (MCP, plugins): apply the path and command rules to whatever path
        # or command arguments they carry; tools without such arguments are allowed.
        if first(tool_input, *COMMAND_KEYS):
            kind = "bash"
            tool_input = {"command": first(tool_input, *COMMAND_KEYS),
                          "workdir": first(tool_input, "workdir", "cwd")}
        elif any(tool_input.get(k) for k in PATH_KEYS):
            kind = "paths"
        else:
            return "allow", ""
    ctx = build_context(seat, cwd, env)
    reason = None
    if ctx.config_error and not recovery_allowed(ctx, kind, tool_input, cwd):
        return "deny", (f"factory guard ({seat or 'no seat'}): [config] plan/run.json invalid: "
                        f"{'; '.join(ctx.config_error)}; lead must fix it (the lead may still "
                        f"read and write plan/run.json and run git)")

    if kind == "paths":
        values = []
        for k in PATH_KEYS:
            v = tool_input.get(k)
            values.extend(v if isinstance(v, list) else [v])
        for path in values:
            if isinstance(path, str) and path and "://" not in path:
                found = hit_access(ctx, resolve(path, cwd, env))
                if found:
                    reason = deny(found, path)
                    break
    if kind in ("read", "write"):
        path = first(tool_input, "file_path", "filePath", "notebook_path", "notebookPath", "path")
        if path:
            found = hit_access(ctx, resolve(path, cwd, env))
            reason = deny(found, path) if found else None
    elif kind == "list":
        path = first(tool_input, "path", "dir", "directory") or cwd
        found = hit_access(ctx, resolve(path, cwd, env))
        reason = deny(found, path) if found else None
    elif kind == "glob":
        pattern = first(tool_input, "pattern") or "**"
        base = resolve(first(tool_input, "path", "cwd") or cwd, cwd, env)
        found = hit_access(ctx, base)
        if not found:
            full = expand(pattern, cwd, env)
            full = full if os.path.isabs(full) else os.path.join(base, full)
            found = hit_pattern(ctx, full)
        reason = deny(found, f"glob {pattern}") if found else None
    elif kind == "grep":
        base = resolve(first(tool_input, "path") or cwd, cwd, env)
        found = hit_access(ctx, base)
        if not found and os.path.isdir(base):
            filt = first(tool_input, "glob", "include")
            if filt and not first(tool_input, "type"):
                filt = filt if "/" in filt else "**/" + filt
                patterns = [os.path.join(base, f) for f in expand_braces(filt)]
                found = next((f for f in (hit_pattern(ctx, p) for p in patterns) if f), None)
            else:
                found = hit_recursive(ctx, base)
        reason = deny(found, f"search in {base}") if found else None
    elif kind == "bash":
        command = first(tool_input, "command", "cmd") or ""
        workdir = first(tool_input, "workdir", "cwd")
        shell = Shell(ctx, resolve(workdir, cwd, env) if workdir else cwd)
        reason = shell.check(command)
    elif kind == "patch":
        text = first(tool_input, "patchText", "patch", "input") or ""
        for path in patch_paths(text):
            found = hit_access(ctx, resolve(path, cwd, env))
            if found:
                reason = deny(found, path)
                break
    if reason:
        return "deny", f"factory guard ({seat or 'no seat'}): {reason}"
    return "allow", ""


def expand_braces(pattern: str) -> list[str]:
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    out = []
    for part in m.group(1).split(","):
        out.extend(expand_braces(pattern[:m.start()] + part + pattern[m.end():]))
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["--json"]:
        print("usage: policy.py --json  (request JSON on stdin)", file=sys.stderr)
        return 2
    try:
        req = json.load(sys.stdin)
        tool = req.get("tool") or req.get("tool_name") or ""
        tool_input = req.get("input") or req.get("args") or req.get("tool_input") or {}
        decision, reason = decide(tool, tool_input, req.get("cwd") or os.getcwd(),
                                  seat=req.get("seat"))
    except Exception as exc:  # fail closed: an unreadable request is refused
        decision, reason = "deny", f"factory guard error: {type(exc).__name__}: {exc}"
    print(json.dumps({"decision": decision, "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
