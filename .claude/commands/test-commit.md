Run pre-commit checks and commit with jj.

1. **Check** (skip if it already passed since the last substantive code change:
   formatting-only or comment edits don't count):
   `uv run python scripts/check.py`

2. If checks pass, run `jj status` and suggest a commit message (or suggest
   splitting/squashing if appropriate). Check recent commits with `jj log`.

3. Run `jj commit -m "<message>"` with the agreed-upon message.

If any check fails, stop and help me fix the issue before retrying.

Notes:
- Add `integration` tests (`uv run pytest -m integration`) only if they bear on the
  code changed in this session.
- `jj fix` already formats, so a format failure in the check means it isn't set up.
