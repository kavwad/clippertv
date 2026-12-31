"""Every check a change has to pass: `uv run python scripts/check.py`.

Run it before each push; CI runs the same command. All of them run even when one
fails, so a red run reports everything. The dependency audit is CI's alone: an
advisory published overnight isn't a fault in the change.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# No paths on ruff or ty: [tool.ruff] and [tool.ty.src] own the file set, so a new
# directory can't be skipped here by mistake.
COMMANDS = [
    ["ruff", "check"],
    ["ruff", "format", "--check"],
    ["ty", "check"],
    [sys.executable, "scripts/check_comments.py"],
    ["pytest", "-q", "--tb=short", "-n", "auto"],
]

# How many times the tests patch something, held here so that it only falls. New tests
# fake outside services at the wire instead (AGENTS.md, Testing).
PATCHES = 263
PATCH = re.compile(r"\b(patch(\.object)?|setattr)\(")


def patches_held() -> bool:
    """Whether the tests hold exactly ``PATCHES`` patches; prints what to do if not."""
    files = (ROOT / "tests").rglob("*.py")
    found = sum(len(PATCH.findall(f.read_text())) for f in files)
    if found > PATCHES:
        print(f"{found} patches in tests, up from {PATCHES}: fake at the wire instead")
    elif found < PATCHES:
        print(f"{found} patches in tests, down from {PATCHES}: set PATCHES to {found}")
    return found == PATCHES


def main() -> int:
    """Run every check from the repo's root; 1 if any failed."""
    failed = []
    for command in COMMANDS:
        name = " ".join(command).replace(sys.executable, "python")
        print(f"$ {name}", flush=True)
        if subprocess.run(command, cwd=ROOT).returncode:
            failed.append(name)
    if not patches_held():
        failed.append("the count of patches in tests")
    print("\nFAILED: " + "; ".join(failed) if failed else "\nAll checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
