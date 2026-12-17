# Contributing

This Project welcomes contributions, suggestions, and feedback. All contributions, suggestions, and feedback you
submitted are accepted under the [Project's license](./LICENSE.md). You represent that if you do not own copyright in
the code that you have the authority to submit it under the [Project's license](./LICENSE.md). All feedback,
suggestions, or contributions are not confidential.

## Setting up

The collector runs on Python 3.11, and CI also tests 3.13.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install ruff==0.17.8   # the version CI uses
pip install pre-commit
pre-commit install
```

`pre-commit install` adds a git hook that runs ruff on your staged files at
each commit and fixes what it safely can. If it changes a file, the commit
stops so you can review the change: `git add` the file and commit again.
Findings it can't fix are listed for you to fix by hand.

## Making a change

1. Branch off `main`. Don't push to `main` directly.
2. Make the change, with tests (see below).
3. Run the tests and the linter locally (next sections).
4. Open a pull request against `main` that says what changed and why.
   Link any issue it resolves (`Closes #123`).
5. A maintainer reviews it (see [MAINTAINERS.md](MAINTAINERS.md)). It merges
   once it's approved and the **Tests** and **Lint** checks pass.

To propose a new metric, open an issue from the [metric template](../.github/ISSUE_TEMPLATE/metric.md) first.

## Tests

```bash
python -m pytest -q
```

The suite makes no network calls and needs no tokens. Collectors talk to
GitHub and GitLab only through `forge.interface.Forge`, so a test sets up the
repository it needs on the `FakeForge` in [`tests/fakes.py`](../tests/fakes.py)
and passes it to the collector. Put the tests for `collectors/x/y.py` in
`tests/test_y.py`.

A fix comes with a test that fails without it. A new metric comes with tests
for passing, for failing, and for a collection gap (the data couldn't be
read), which must not be reported as a failure.

## Code style

- **Lint:** `ruff check .` must pass. The rules are in
  [`ruff.toml`](../ruff.toml). The pre-commit hook fixes the safe findings
  for you; without it, run `ruff check --fix .`.
  If you use Trunk, `trunk check` runs the same rules.
- **Formatting:** match the code around your change. The codebase isn't
  machine-formatted yet, so don't reformat lines your change doesn't touch.
  That keeps diffs reviewable and avoids conflicts with other open PRs.
- **Comments** say why the code does something, not what it does. Use one
  where a reader would otherwise ask "why this way?".
- **Collection gaps:** when an API call fails, report it as a gap
  (`COLLECTION_GAP`), not as a zero or a failing metric.

## Where things go

| Change | Location |
|---|---|
| A new metric | a collector under `collectors/<dimension>/`, registered in that dimension's `dimension.py` |
| Its pass/fail thresholds | [`config/thresholds.yaml`](../config/thresholds.yaml) |
| How it shows on the dashboard | `formatters/dashboard/<dimension>.py` |
| An external API (citations, registries) | `integrations/` |
| GitHub or GitLab access | `forge/` |
| Documentation | `docs/`; update [METRICS_CATALOG.md](METRICS_CATALOG.md) when a metric is added or changes meaning |
