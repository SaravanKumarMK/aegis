"""Mutation operators: the breaker's fallback when no model is available.

Each operator finds every place in a file where it applies and returns them
as candidate :class:`Mutation` s; the breaker picks one at random. A small
lexer marks every character as code, string, quote or comment, so a code
operator never edits a comment or a string literal (which would be a no-op),
and the string operators (env names, queries, keys) edit only literal text in
the contexts where that text matters.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass

LANGUAGE_BY_SUFFIX = {
    ".py": "python", ".js": "javascript", ".cs": "csharp", ".go": "go", ".java": "java",
}

FAULT_TYPES = (
    "comparison_flip", "arithmetic_flip", "off_by_one", "wrong_env_var", "wrong_port",
    "bad_query", "removed_check", "broken_serialisation_key",
)

CODE, STRING, QUOTE, COMMENT = "c", "s", "q", "m"
_QUOTES = {"python": "'\"", "javascript": "'\"`", "go": "\"`'", "csharp": "\"'", "java": "\"'"}


@dataclass(frozen=True, slots=True)
class Mutation:
    start: int
    end: int
    replacement: str
    fault_type: str
    description: str

    def apply(self, text: str) -> str:
        return text[: self.start] + self.replacement + text[self.end :]


def classify(text: str, lang: str) -> str:
    """One kind character per source character (see module constants)."""
    n = len(text)
    kinds = [CODE] * n

    def mark(a: int, b: int, kind: str) -> None:
        for k in range(max(a, 0), min(b, n)):
            kinds[k] = kind

    line_comment = "#" if lang == "python" else "//"
    quotes = _QUOTES[lang]
    i = 0
    while i < n:
        if text.startswith(line_comment, i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            mark(i, j, COMMENT)
            i = j
            continue
        if lang != "python" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            mark(i, j, COMMENT)
            i = j
            continue
        if lang == "python" and text.startswith(('"""', "'''"), i):
            delim = text[i : i + 3]
            j = text.find(delim, i + 3)
            j = n if j < 0 else j
            mark(i, i + 3, QUOTE)
            mark(i + 3, j, STRING)
            mark(j, j + 3, QUOTE)
            i = j + 3
            continue
        ch = text[i]
        if ch in quotes:
            raw = lang == "go" and ch == "`"
            verbatim = lang == "csharp" and i > 0 and text[i - 1] == "@"
            multiline = ch == "`"
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\" and not (raw or verbatim):
                    j += 2
                    continue
                if c == ch:
                    if verbatim and j + 1 < n and text[j + 1] == '"':
                        j += 2
                        continue
                    break
                if c == "\n" and not (multiline or verbatim):
                    break
                j += 1
            mark(i, i + 1, QUOTE)
            mark(i + 1, j, STRING)
            if j < n and text[j] == ch:
                mark(j, j + 1, QUOTE)
            i = j + 1
            continue
        i += 1
    return "".join(kinds)


# ---------------------------------------------------------------- helpers


def _line_no(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _line(text: str, pos: int) -> str:
    a = text.rfind("\n", 0, pos) + 1
    b = text.find("\n", pos)
    return text[a : (len(text) if b < 0 else b)]


_SKIP_LINE = re.compile(r"^\s*(import|from\s+\S+\s+import|using|package|#include|require\(|@)")


def _is_code(kinds: str, a: int, b: int) -> bool:
    return a < b and all(k == CODE for k in kinds[a:b])


def _strings(kinds: str) -> list[tuple[int, int]]:
    """Spans of string literal contents (between the quotes)."""
    spans: list[tuple[int, int]] = []
    i, n = 0, len(kinds)
    while i < n:
        if kinds[i] == QUOTE and i + 1 < n and kinds[i + 1] in (STRING, QUOTE):
            j = i + 1
            while j < n and kinds[j] == STRING:
                j += 1
            if j < n and kinds[j] == QUOTE:
                spans.append((i + 1, j))
            i = j + 1
            continue
        i += 1
    return spans


def _code_matches(pattern: str, text: str, kinds: str) -> list[re.Match[str]]:
    out = []
    for m in re.finditer(pattern, text):
        if _is_code(kinds, m.start(), m.end()) and not _SKIP_LINE.match(_line(text, m.start())):
            out.append(m)
    return out


# -------------------------------------------------------------- operators

_COMPARE = {
    "===": "!==", "!==": "===", "==": "!=", "!=": "==",
    " <= ": " > ", " >= ": " < ", " < ": " >= ", " > ": " <= ",
}


def comparison_flip(text: str, kinds: str, lang: str) -> list[Mutation]:
    out = []
    for m in _code_matches(r"===|!==|==|!=| <= | >= | < | > ", text, kinds):
        new = _COMPARE[m.group(0)]
        out.append(Mutation(m.start(), m.end(), new, "comparison_flip",
                            f"comparison `{m.group(0).strip()}` flipped to `{new.strip()}` "
                            f"on line {_line_no(text, m.start())}"))
    if lang == "python":
        for m in _code_matches(r"\bis not None\b|\bis None\b", text, kinds):
            new = "is None" if "not" in m.group(0) else "is not None"
            out.append(Mutation(m.start(), m.end(), new, "comparison_flip",
                                f"`{m.group(0)}` changed to `{new}` on line "
                                f"{_line_no(text, m.start())}"))
    return out


_ARITH = {" + ": " - ", " - ": " + ", " * ": " / ", " / ": " * ", "+=": "-=", "-=": "+="}


def arithmetic_flip(text: str, kinds: str, _lang: str) -> list[Mutation]:
    return [
        Mutation(m.start(), m.end(), _ARITH[m.group(0)], "arithmetic_flip",
                 f"operator `{m.group(0).strip()}` changed to `{_ARITH[m.group(0)].strip()}` "
                 f"on line {_line_no(text, m.start())}")
        for m in _code_matches(r" \+ | - | \* | / |\+=|-=", text, kinds)
    ]


def off_by_one(text: str, kinds: str, _lang: str) -> list[Mutation]:
    out = []
    for m in _code_matches(r"(?<![\w.])\d+(?![\w.])", text, kinds):
        value = int(m.group(0))
        if value > 100_000:
            continue
        new = value + 1 if value == 0 or value % 2 else value - 1
        out.append(Mutation(m.start(), m.end(), str(new), "off_by_one",
                            f"literal {value} changed to {new} on line "
                            f"{_line_no(text, m.start())}"))
    return out


_ENV_CONTEXT = re.compile(
    r"getenv|environ|process\.env|GetEnvironmentVariable|mustMapEnv|LookupEnv|"
    r"Configuration\[|System\.getenv|getOrDefault"
)
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")


def _rename_env(name: str) -> str:
    return name.replace("_", "", 1) if "_" in name else name + "S"


def wrong_env_var(text: str, kinds: str, lang: str) -> list[Mutation]:
    out = []
    for a, b in _strings(kinds):
        name = text[a:b]
        if _ENV_NAME.match(name) and _ENV_CONTEXT.search(_line(text, a)):
            new = _rename_env(name)
            out.append(Mutation(a, b, new, "wrong_env_var",
                                f"environment variable {name} read as {new} on line "
                                f"{_line_no(text, a)}"))
    if lang == "javascript":
        for m in _code_matches(r"process\.env\.([A-Z][A-Z0-9_]{2,})", text, kinds):
            name = m.group(1)
            new = _rename_env(name)
            out.append(Mutation(m.start(1), m.end(1), new, "wrong_env_var",
                                f"environment variable {name} read as {new} on line "
                                f"{_line_no(text, m.start())}"))
    return out


_KNOWN_PORTS = {80, 3550, 5000, 5050, 5432, 6379, 7000, 7070, 8080, 9555, 50051}
_PORT_CONTEXT = re.compile(r"(?i)port|addr|listen|host|:\d{2,5}")


def wrong_port(text: str, kinds: str, _lang: str) -> list[Mutation]:
    out = []
    for m in re.finditer(r"(?<![\w.])\d{2,5}(?![\w.])", text):
        if kinds[m.start()] not in (CODE, STRING) or kinds[m.start()] != kinds[m.end() - 1]:
            continue
        value = int(m.group(0))
        line = _line(text, m.start())
        if value in _KNOWN_PORTS and _PORT_CONTEXT.search(line) and not _SKIP_LINE.match(line):
            out.append(Mutation(m.start(), m.end(), str(value + 1), "wrong_port",
                                f"port {value} changed to {value + 1} on line "
                                f"{_line_no(text, m.start())}"))
    return out


_SQL = re.compile(r"(?i)\b(SELECT|INSERT|UPDATE|DELETE)\b")
_SQL_NAME = re.compile(r"(?i)\b(?:FROM|INTO|UPDATE|JOIN)\s+([A-Za-z_]\w*)")


def bad_query(text: str, kinds: str, _lang: str) -> list[Mutation]:
    out = []
    for a, b in _strings(kinds):
        content = text[a:b]
        if not _SQL.search(content):
            continue
        for m in _SQL_NAME.finditer(content):
            name = m.group(1)
            new = name[:-1] if name.endswith("s") and len(name) > 2 else name + "s"
            out.append(Mutation(a + m.start(1), a + m.end(1), new, "bad_query",
                                f"query table {name} changed to {new} on line "
                                f"{_line_no(text, a)}"))
    return out


_NULLISH = re.compile(r"\bnil\b|\bnull\b|\bNone\b|\bundefined\b|\berr\b|^\s*!|^\s*not\b|"
                      r"IsNullOrEmpty|\.Length\s*==\s*0|len\(")


def _paren_end(text: str, kinds: str, open_at: int) -> int:
    depth = 0
    for k in range(open_at, len(text)):
        if kinds[k] != CODE:
            continue
        if text[k] == "(":
            depth += 1
        elif text[k] == ")":
            depth -= 1
            if depth == 0:
                return k
        elif text[k] == "\n" and depth == 0:
            break
    return -1


def removed_check(text: str, kinds: str, lang: str) -> list[Mutation]:
    out: list[Mutation] = []

    def add(a: int, b: int, cond: str, new: str) -> None:
        out.append(Mutation(a, b, new, "removed_check",
                            f"guard `{cond.strip()}` disabled on line {_line_no(text, a)}"))

    if lang == "python":
        for m in _code_matches(r"(?m)^[ \t]*(?:el)?if (.+):[ \t]*$", text, kinds):
            cond = m.group(1)
            if _NULLISH.search(cond):
                add(m.start(1), m.end(1), cond, f"False and ({cond})")
    elif lang == "go":
        for m in _code_matches(r"(?m)^[ \t]*(?:\} else )?if (.+) \{[ \t]*$", text, kinds):
            header = m.group(1)
            init, sep, cond = header.rpartition("; ")
            if not _NULLISH.search(cond):
                continue
            start = m.start(1) + (len(init) + len(sep) if sep else 0)
            add(start, m.end(1), cond, f"false && ({cond})")
    else:
        for m in re.finditer(r"\bif\s*\(", text):
            open_at = m.end() - 1
            if not _is_code(kinds, m.start(), m.end()):
                continue
            close = _paren_end(text, kinds, open_at)
            if close < 0:
                continue
            cond = text[open_at + 1 : close]
            if _NULLISH.search(cond):
                add(open_at + 1, close, cond, f"false && ({cond})")
    return out


_KEY = re.compile(r"^[A-Za-z_][\w\-]{1,40}$")


def _rename_key(key: str) -> str:
    if "_" in key:
        return key.replace("_", "")
    return key[0].lower() + key[1:] if key[0].isupper() else key[0].upper() + key[1:]


def broken_serialisation_key(text: str, kinds: str, lang: str) -> list[Mutation]:
    out = []
    for a, b in _strings(kinds):
        key = text[a:b]
        left = text[: a - 1].rstrip()
        right = text[b + 1 :].lstrip()
        if lang == "go" and text[a - 1] == "`":
            for m in re.finditer(r'json:"(\w+)', key):
                new = _rename_key(m.group(1))
                out.append(Mutation(a + m.start(1), a + m.end(1), new,
                                    "broken_serialisation_key",
                                    f"JSON field {m.group(1)} renamed {new} on line "
                                    f"{_line_no(text, a)}"))
            continue
        if not _KEY.match(key):
            continue
        is_key = (
            (left.endswith("[") and right.startswith("]"))
            or (lang in ("python", "javascript") and right.startswith(":")
                and left.endswith(("{", ",")))
            or left.endswith((".get(", ".emit(", ".on(", "rpush(", "lpush(", "ListLeftPopAsync("))
        )
        if is_key:
            new = _rename_key(key)
            out.append(Mutation(a, b, new, "broken_serialisation_key",
                                f"key {key!r} renamed {new!r} on line {_line_no(text, a)}"))
    return out


OPERATORS: dict[str, Callable[[str, str, str], list[Mutation]]] = {
    "comparison_flip": comparison_flip,
    "arithmetic_flip": arithmetic_flip,
    "off_by_one": off_by_one,
    "wrong_env_var": wrong_env_var,
    "wrong_port": wrong_port,
    "bad_query": bad_query,
    "removed_check": removed_check,
    "broken_serialisation_key": broken_serialisation_key,
}


def candidates(text: str, lang: str) -> dict[str, list[Mutation]]:
    kinds = classify(text, lang)
    found: dict[str, list[Mutation]] = {}
    for name, op in OPERATORS.items():
        muts = [m for m in op(text, kinds, lang) if text[m.start : m.end] != m.replacement]
        if muts:
            found[name] = muts
    return found


# Relative odds of picking an operator. Silent faults (a price off by a few
# cents) are real bugs, but a journey probe cannot see them, so every such
# pick costs a full rebuild and a rejection. Loud fault classes are favoured;
# the location inside the file stays uniformly random.
WEIGHTS = {
    "removed_check": 3, "comparison_flip": 3, "wrong_env_var": 2, "wrong_port": 2,
    "broken_serialisation_key": 2, "bad_query": 2, "off_by_one": 1, "arithmetic_flip": 1,
}
_GUARD = re.compile(r"\b(err|nil|null|None|undefined|ok)\b")


def choose(text: str, lang: str, rng: random.Random) -> Mutation | None:
    """A weighted-random operator among those that apply, then a random site.

    For comparisons, sites on an error or null guard are preferred when the
    file has any: flipping one sends the happy path down the failure branch.
    """
    found = candidates(text, lang)
    if not found:
        return None
    ops = sorted(found)
    op = rng.choices(ops, weights=[WEIGHTS.get(o, 1) for o in ops])[0]
    sites = found[op]
    if op == "comparison_flip":
        guards = [m for m in sites if _GUARD.search(_line(text, m.start))]
        if guards and rng.random() < 0.75:
            sites = guards
    return rng.choice(sites)
