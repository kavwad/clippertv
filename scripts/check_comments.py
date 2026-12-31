"""Fail on the comment faults a pattern can find for certain, in every tracked file.

Part of scripts/check.py; on its own, `uv run python scripts/check_comments.py [path]`.
It finds a marker (TODO, FIXME) that names no issue, and a suppression that names no
rule or gives no reason. Whether a comment is worth having is a reader's call
(AGENTS.md, Comments).
"""

import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

HASH = {".py", ".sh", ".toml", ".yml", ".yaml"}
SLASH = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".swift"}

# (path, text found in the line): why it stays. Keep it short.
ALLOW: dict[tuple[str, str], str] = {}

# Rules whose name is the whole reason, so a suppression needs no more words.
SAYS_IT_ALL = {"E402"}  # an import below the code that makes it importable

MARKER = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")
ISSUE = re.compile(r"[A-Z][A-Z0-9]+-\d+|#\d+|https?://")
# A suppression, then its rule, then whatever follows. The reason is what follows.
SUPPRESSIONS = [
    (
        "noqa",
        re.compile(
            r"#\s*noqa\b(?P<rule>:\s*[A-Z]+\d+(?:\s*,\s*[A-Z]+\d+)*)?(?P<rest>.*)"
        ),
    ),
    (
        "type: ignore",
        re.compile(r"#\s*type:\s*ignore\b(?P<rule>\[[^\]]+\])?(?P<rest>.*)"),
    ),
    ("ty: ignore", re.compile(r"#\s*ty:\s*ignore\b(?P<rule>\[[^\]]+\])?(?P<rest>.*)")),
    (
        "eslint-disable",
        re.compile(
            r"eslint-disable(?:-next-line|-line)?\b(?P<rule>\s+[@\w/-]+(?:\s*,\s*[@\w/-]+)*)?(?P<rest>.*)"
        ),
    ),
    ("@ts-expect-error", re.compile(r"@ts-expect-error\b(?P<rule>)(?P<rest>.*)")),
]


def outside_quotes(line: str, mark: str) -> str | None:
    """The comment that ends the line, or None. A mark in a quoted string isn't one."""
    quote, escaped = "", False
    for i, char in enumerate(line):
        if escaped:
            escaped = False
        elif quote:
            escaped = char == "\\"
            if char == quote:
                quote = ""
        elif char in "\"'`":
            quote = char
        elif line.startswith(mark, i) and (i == 0 or line[i - 1].isspace()):
            return line[i:]
    return None


def comments(path: Path) -> list[tuple[int, str]]:
    """Each comment in the file as (line number, text). Line comments only.

    Python is read with its own tokenizer. Other languages are read a line at a time,
    so a mark inside a string that spans lines can still be taken for a comment: allow
    it above.
    """
    text = path.read_text(errors="replace")
    if path.suffix == ".py":
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            return [
                (t.start[0], t.string) for t in tokens if t.type == tokenize.COMMENT
            ]
        except (tokenize.TokenError, SyntaxError):
            pass  # a file Python can't parse is read like the others
    mark = "#" if path.suffix in HASH else "//"
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if (comment := outside_quotes(line, mark)) is not None:
            found.append((number, comment))
    return found


def rules(spec: str) -> set[str]:
    """The rule names in a suppression's rule part; empty when it has none to name."""
    return set(re.findall(r"[\w@/-]+", spec)) or {""}


def faults(text: str) -> list[str]:
    out = []
    if MARKER.search(text) and not ISSUE.search(text):
        out.append("a marker with no issue; name the issue, or do it, or delete it")
    if "@ts-ignore" in text:
        out.append("@ts-ignore; use @ts-expect-error with a reason")
    for name, pattern in SUPPRESSIONS:
        if match := pattern.search(text):
            if match.group("rule") is None:
                out.append(f"{name} with no rule; name the rule it silences")
            elif (
                not re.search(r"\w{3}", match.group("rest"))
                and not rules(match.group("rule")) <= SAYS_IT_ALL
            ):
                out.append(f"{name} with no reason; say why after it")
    return out


def main() -> int:
    listing = subprocess.run(
        ["git", "ls-files", "--", *sys.argv[1:]],
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = listing.stdout.split("\n")
    here = Path(__file__).resolve()
    bad = 0
    for name in filter(None, tracked):
        path = Path(name)
        if (
            path.suffix not in HASH | SLASH
            or not path.is_file()
            or path.resolve() == here
        ):
            continue
        for number, text in comments(path):
            if any(p == name and fragment in text for p, fragment in ALLOW):
                continue
            for fault in faults(text):
                print(f"{name}:{number}: {fault}\n    {text.strip()[:160]}")
                bad += 1
    if bad:
        print(f"\n{bad} comment(s) to fix (AGENTS.md, Comments).")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
