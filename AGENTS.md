# ClipperTV

A transit dashboard for Bay Area Clipper riders: a FastAPI app and a daily import, on Modal, with a Turso database. How each part works is in [CLAUDE.md](CLAUDE.md); read the section on the part you're changing.

Before each push, run every check:

```sh
uv run python scripts/check.py
```

## Pull requests

- This repo is public. Keep riders' data, secrets and private notes out of code, tests, commits and pull requests.
- Open a pull request as a draft and keep it one while you work: GitHub runs nothing on a draft. When it's finished, rebase it on `main`, run the checks, push, and mark it ready.
- Land it by squash or fast-forward, never a merge commit. A push to `main` deploys once CI passes.
- After changing a workflow, run `uvx zizmor --offline .github/workflows`. Fix what it finds, or say why not on the line.

## Testing

- Test end to end: drive the real entry point (a route through `TestClient`, `run_ingestion()`) on a real in-memory database, and assert on what a rider would see. Write a unit test only for a bug that would miss.
- Fake only outside services, as near the wire as you can: `_StatusAdapter` in `tests/ingest/test_clipper_login.py` answers as clippercard.com does, and Cloudflare Access is the `access` fixture in `tests/web/conftest.py`. When a real service surprises you, teach the fake to do the same.
- Many older tests patch this repo's own code. Add no new ones: `scripts/check.py` holds the count, and lowers it with you.
- The suite uses no network, credentials or money, and runs in parallel, so a test can't lean on another.
- A bug fix starts with a test that fails. See every new test fail once before trusting it.
- Never skip, retry or loosen a test to get green. A flaky test is a bug: find its cause.

## Logging

- One wide event per unit of work (`logs.event()` in `src/clippertv/logs.py`): add fields to it with `logs.annotate()` as the work runs, and don't log lines of your own beside it.
- Every event has a fixed name, with its data in fields. The list is `logs.EVENTS`; add a name there first. Names are an interface: before renaming one, find what searches for it.
- INFO is normal. WARNING is trouble the code got past (`logs.trouble()`). ERROR pages: use it only when someone should act.
- Never log a token, an email address, a name, a card number, a place a rider went, a whole object, or an exception's own text: use `logs.describe(exc)`. A rider is their `user_id`.

## Comments

- A comment gives a reason, an outside fact, a promise, a unit or a warning: something the code can't say. Describe the code as it stands; what changed goes in the commit message.
- A public function or class says what it promises in a line or two. Don't repeat the signature.
- A suppression names its rule and why (`# noqa: E402 - the path is set above`). A TODO names its issue.
- Change a comment in the same commit as its code. Don't delete one you can't show is wrong.
