# Orchestrator Guide: Coordinating Metrics and Dashboard

## Overview

The **orchestrator** is the collection program. It:
1. Reads the package catalog from the
   [metrics_packages](https://github.com/corsa-center/metrics_packages)
   repository (`package_config/*.yaml`, see [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md))
2. Collects metrics for each package across the three CASS dimensions
3. Writes one `{repo}-metrics/metrics.json` (and `report.html`) per package

## Architecture

```
metrics_packages            metrics (this repo)             metrics_data (private)
package_config/*.yaml ──→  orchestrator.py, collectors ──→  data/YYYYMMDD/{repo}-metrics/
                           tools/dashboard_data.py     ──→  data/YYYYMMDD/intReposInfo.json, ...
                           tools/spack_dependencies.py,           │
                           tools/spack_batch.py                   │
                                                                  ↓
                                                    dashboard: pages.yml copies the
                                                    newest data in at each deploy
```

The workflows that run the code live in metrics_data and check out this
repository's `main`; see [Automation](#automation-via-github-actions).

## Installation

### 1. Prerequisites

```bash
git clone https://github.com/corsa-center/metrics
cd metrics
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Configuration

Edit `config/orchestrator.yaml` (every key is described in
[CONFIGURATION.md](CONFIGURATION.md)):

```yaml
# Dimensions to collect. A dimension that isn't listed is OFF.
collectors:
  impact: true
  ecosystem: true
  quality: true

# Individual sub-collectors: see ecosystem_collectors / quality_collectors

# Configure API credentials via environment variables
api_credentials:
  github:
    token: ${GITHUB_TOKEN}
  # GitLab, keyed by host. gitlab.com is recognized even without an entry
  # here -- an absent token still works for public repos, just at GitLab's
  # lower unauthenticated rate limit. A self-hosted instance (e.g.
  # gitlab.kitware.com) has no way to self-identify as GitLab from its
  # hostname alone, so it must be listed here explicitly: being listed is
  # itself what makes it recognized, not a separate allowlist.
  gitlab:
    gitlab.com:
      token: ${GITLAB_TOKEN}
    gitlab.kitware.com:
      token: ${GITLAB_KITWARE_TOKEN}
```

### 3. Set Environment Variables

```bash
export GITHUB_TOKEN="your_github_token"
export GITLAB_TOKEN="your_gitlab_com_token"           # Optional -- public repos work without it
export GITLAB_KITWARE_TOKEN="your_kitware_token"      # Optional, only needed for gitlab.kitware.com repos
export SEMANTIC_SCHOLAR_KEY="your_ss_key"  # Optional
export OPENALEX_API_KEY="your_oa_key"      # Optional but recommended (free)
export OPENALEX_EMAIL="your@email.com"     # Optional
```

### Supported hosts

Each package file's `repo_type` (see `docs/PACKAGE_CONFIG.md`) chooses the
forge that collects it:

- `github` -- GitHub, for repositories on github.com. GitHub Enterprise
  hosts are skipped: the GitHub forge only talks to api.github.com.
- `gitlab` -- GitLab, on whatever host `repo_url` names: gitlab.com or any
  self-hosted instance (e.g. `gitlab.kitware.com` for ParaView, VTK,
  Viskores). A host listed under `api_credentials.gitlab.<host>` in
  `config/orchestrator.yaml` gets that token; any other host is queried
  without one, which works for public projects at a lower rate limit.
- Anything else -- skipped entirely: the package gets no collected sections,
  rather than a false negative from querying the wrong API.

A package without `repo_type` falls back to the hostname: github.com is
GitHub; gitlab.com and hosts listed under `api_credentials.gitlab` are
GitLab; anything else is skipped.

Collectors only ever see the platform-neutral `Forge` interface
(`forge/interface.py`), implemented by `forge/github.py` and
`forge/gitlab.py`. `Forge.for_repo` is the one place a
concrete forge is chosen.

GitLab-hosted packages get the same 3-dimension coverage as GitHub ones,
with a few metrics GitLab genuinely cannot supply -- these render as
"Unavailable this run", never as a zero or a failing result, so don't mistake them
for bugs:

- **Large issue counts** -- GitLab can't OR labels in one query, so label
  counts (newcomer issues, defect trend) list matching issues per label
  and combine them. Past 2,000 issues for one label or date window the
  count is reported as not collected rather than undercounted. GitLab has
  no "Bug" issue type, so the defect trend always uses labels there.
- **Per-workflow CI breakdown** -- GitHub Actions has named workflows as a
  first-class concept; GitLab Pipelines don't have an equivalent grouping.
  `ci_workflows`/`ci_workflow_runs` always return empty for GitLab repos.
- **Token-gated lookups** -- some GitLab instances (gitlab.kitware.com
  among them) require a token to list a project's members or labels.
  Without one, every author counts as an outside contributor (GitLab has no
  author association field, so membership is the only signal), and label
  counts fall back to conventional names (`good first issue`, `bug`) instead
  of the project's own (ParaView's `triage:easy`). Set the host's token
  under `api_credentials.gitlab.<host>`.
- **Community profile** (`/community/profile`) -- a GitHub-only aggregate
  endpoint. GitLab repos rely entirely on `community_health.py`'s own
  direct file checks (CODE_OF_CONDUCT, GOVERNANCE, CONTRIBUTING), which run
  the same on both platforms.
- **OpenSSF Scorecard** -- its published dataset skews heavily toward
  GitHub-hosted projects; a GitLab repo not in that dataset reads "No OpenSSF
  Scorecard found" (✗) unless it has a Best Practices badge.
- **Weekly commit/contributor stats** -- GitHub exposes these via
  dedicated `/stats/participation` and `/stats/contributors` endpoints;
  GitLab has no equivalent, so they're derived from paged commit history
  instead (bounded to a fixed number of pages), which is close but not
  identical in methodology.

## Usage

### Basic Usage

```bash
# Collect metrics for all software
python orchestrator.py --config config/orchestrator.yaml
```

`--config` defaults to `config/orchestrator.yaml`. Every flag is listed by
`python orchestrator.py --help` and in [QUICK_REFERENCE.md](QUICK_REFERENCE.md).

### Filter Specific Software

```bash
# Test with HDF5 only
python orchestrator.py --config config/orchestrator.yaml --software HDF5

```

`--software` keeps the catalog packages whose name contains the text, ignoring
case; it takes one value, not a list or pattern. For a subset of the catalog
use `--group N --group-count M` (a round-robin slice) or `--max-packages N`.

### A Repository Not in the Catalog

```bash
python orchestrator.py --repo https://github.com/owner/repo --repo-type github --name MyProject
```

### Dry Run Mode

```bash
# Collect without writing any files (no metrics.json, report.html or summary)
python orchestrator.py --config config/orchestrator.yaml --dry-run
```

## Outputs

The orchestrator creates several files:

### 1. Per-Package Metrics
**Location:** `{output_path}/{repo}-metrics/metrics.json` (`./output` by default)

The catalog name (`package`), the package's catalog entry plus what the forge reports (`metadata`), `generated_at`,
`config_exclusions`, the dashboard data described in
[Dashboard Data Files](#5-dashboard-data-files), `collector_version` (the
commit of this repository that collected it, left out when the
orchestrator doesn't run from a git checkout), and:

`formatted` holds what the dashboard renders: each metric under its path,
so `ecosystem/licensing` is `formatted["ecosystem"]["licensing"]`, with a
`title`, its `path`, its CASS report section `number` (null for a metric
that isn't in the report) and an HTML `data` string. Files written before corsa-center/metrics#110 have these
sections at the top level instead, and the dashboard falls back to them.

`improvements` lists the rows not met and their advice, in the order of
`report.html`'s "What to improve" section: each has its CASS report `section`
number, metric `path`, row `label`, `kind` (`quick`, `ongoing` or `context`),
`text`, optional `url` and `guides` links, and `anchor`, the row's place in
`report.html`.

`history` holds the overall and dimension scores on each day the package was
collected in the year before, oldest first, for the dashboard's chart. It covers
the same days as the report's "Over time" section, and is left out when
`{output_path}` isn't one of metrics_data's `data/YYYYMMDD` directories.

`metrics` holds the measurements the scores and sections were computed
from:

```
"metrics": {
  "overall_score": 66,
  "impact":    {"score": 75.0, "citation": {...}},
  "ecosystem": {"score": 68.39, "score_components": {"governance": 80.0, ...},
                "governance": {...}, "licensing": {...}, ...},
  "quality":   {"score": 53.38, "score_components": {...},
                "ci_cd": {...}, "test_coverage": {...}, ...}
}
```

Each dimension has its `score`, each sub-collector's percentage in that
average (`score_components`), and each sub-collector's result under the
key it is stored as (`sub_results` in `collectors/<dimension>/dimension.py`).
Evidence and each result's `package_name`, `repository` and `timestamp`
are left out. A dimension that was turned off or skipped has only its
`score`. A value whose lookup failed is written as `{"not_collected": true}`,
distinct from `null` (nothing there), and a number with no finite value
(such as the median close time when most issues are still open) as `null`.

### 2. Summary Report
**Location:** `{output_path}/orchestrator_summary.json`

Contains:
- Total packages processed
- Average scores
- Score distribution
- Top performing packages
- `all_packages` and the `*_overall` fields: every package processed so far,
  across runs, which `--use-summary-as-filter` reads to skip them

### 3. Log File
**Location:** `orchestrator.log` in the working directory (`logging.file`)

Detailed logs of the collection process

### 4. Per-Project Report
**Location:** `./output/{repo}-metrics/report.html` (beside that package's `metrics.json`)

A standalone page showing how one package's results were reached, meant to
be linked from the package's dashboard page:

- every dashboard row with its value; whether it was met, not met, not
  judged ("Not scored": unavailable, not applicable, too little data) or is a
  measurement with no threshold (∞, such as 4.1.1's stars and Citation
  Score); and the evidence behind it (file links, counts, failing Scorecard
  checks)
- under each row, how it is measured, in a sentence or two from
  `config/explanations.yaml`; the same text is written into each section of
  metrics.json (`explanations`, keyed by row label) for the dashboard's row
  tooltips
- under each row, the threshold from `config/thresholds.yaml` it was judged
  against, with any `thresholds:` overrides applied
- under each row not met, what a maintainer can do about it, from
  `config/recommendations.yaml`; a "What to improve" section near the top
  lists them all, quick fixes (a file or a setting) first, then practices
  that take longer, then rows that mostly reflect circumstance
- rows whose text was set by `overrides` in the package's metrics_packages file or the
  project's own metrics file, flagged as configured rather than measured
- how the dimension scores are computed (the average of each collector's
  percentage, listed per collector) and weighted into the overall score, and
  which collectors the project's config turned off
- for rows whose collector records it, what was found and in which file
  (with the matched text quoted where a pattern matched), what was looked for
  and not found, and where it looked, so a ✗ row says which files were
  searched. Every section records this except the rows that are counts
  already shown in their value (4.2.3, 4.2.4, 4.2.10, test coverage) and
  rows that are never collected. Formal Citations (4.1.1) links the citing
  works on OpenAlex and the matched Semantic Scholar paper and names the
  DOIs looked up; CI/CD Effectiveness gives each check's measured value
  against its threshold. A lookup that failed claims nothing.
- a "How this is measured" link on each section to its entry in
  [METRICS_CATALOG.md](METRICS_CATALOG.md)
- when `{output_path}` is one of metrics_data's `data/YYYYMMDD`
  directories, an "Over time" section: the overall and dimension scores on
  each day the package was collected in the year before, from the other
  days' `metrics.json` beside it, with the sections whose score changed and
  a link to the framework's changes between the first and latest day's
  `collector_version`. Only days whose `metrics.json` records
  `collector_version` are shown, so the history starts with the first run
  that recorded it, and every point can be traced to the checks that
  scored it. `score_history.since` in the orchestrator config restarts it
  from a later day (see [CONFIGURATION.md](CONFIGURATION.md)).
  `tools/score_history.py` builds the same history for every package as
  one JSON file.

Rows and marks are rendered from the same per-section data as
`metrics.json`, so they always match the dashboard. The found / looked-in
lines come from an `evidence` entry a collector puts beside a row's `label`
(`{"found": [{text, path, url, quote}], "missing": [{text}],
"notes": [{text}], "searched": [{text, paths}]}`; an item with `unless_met` is
left off a ✓ row), on a sub-score or, for rows the dashboard formatter
builds itself, in a `row_evidence` block. An entry whose row renders in
another dimension's section names that metric's path with a `section` key
beside the label (Installation Success Tracking, from collaboration, in
`quality/usability`). The dashboard
ignores evidence and
`metrics.json` doesn't carry it. See `package_report.py`.

### 5. Dashboard Data Files

Besides the catalog entry, `metadata` records what the forge reports about
the repository: description, homepage, language, license, dates, `topics`,
`owner_avatar_url`, `parent` (the upstream of a fork), and the counts
`stars`, `forks`, `pull_requests` (`open`/`closed`/`merged`), `issues`
(`open`/`closed`) and `mentionable_users`; and, for a package with a `cdash`
URL, `clang_tidy_metrics` (whether its CDash project publishes clang-tidy
results). Each `metrics.json` also has:

- `dependencies` -- the GitHub dependency graph (`null` on GitLab, which
  has none), with `repositories`: the primary language and owner of each
  repository a dependency points at
- `spack` -- the package's Spack dependencies and dependents (`{name,
  dependencies, dependents}`; `null` when Spack has no package for the
  repository). The Spack package is the one the catalog entry names as
  `spack_package`, if any; otherwise the recipe whose homepage, url or git
  (or any version's) points at the repository -- often not the repository's
  name (SCOREC/core -> `pumi`), and of several, the one most packages depend
  on -- else a recipe named after it. Collected
  only when `spack` is on `PATH`: one `spack python
  tools/spack_dependencies.py` run per batch covers every package in it,
  searching Spack's builtin recipes and then the package repositories
  catalog entries name as `spack_repo` (a git URL, or a list) for recipes
  builtin lacks -- SCOREC's pumi-pic and pcms. Those repositories are
  searched for every package, since their recipes depend on other catalog
  packages (pcms on hdf5 and adios2) and so are among their dependents. The
  run log lists each repository's Spack package and, under "Not in Spack",
  those without one -- where to look for a recipe that needs `spack_repo`.
  A `spack_package` Spack has no recipe for is logged as a warning.

  Spack runs recipes as Python, so a run holding credentials shouldn't load
  recipes it doesn't trust. The collect workflow runs Spack in a job of
  its own without them, in three steps:

  ```bash
  python orchestrator.py --spack-request spack-request.json  # catalog -> what Spack needs (token, no Spack)
  python tools/spack_batch.py spack-request.json spack.json  # clones and runs Spack (no credentials)
  python orchestrator.py --spack-data spack.json ...         # collects, using that result
  ```

  `--spack-data` with a missing or failed result is a gap, as when Spack
  isn't on `PATH`. Without either flag the orchestrator runs Spack itself.

A key is left out when its lookup failed, rather than written empty. Both
are collected by `collectors/dependencies.py`, outside the three dimensions.

The metrics_data repository's daily "Generate dashboard data" workflow turns
those into the dashboard's `intReposInfo.json`, `intRepos_Topics.json`,
`intRepos_Dependencies.json`, `dependencyInfo.json`,
`spackPackageDependencies.json` and `spackPackageDependents.json`, beside the
day's metrics in `data/YYYYMMDD/`. No API calls; it uses each package's
newest `metrics.json` from the last 30 days, and all the dashboard-specific
shaping lives in this one script:

```bash
python tools/dashboard_data.py --data-dir data --output data/20261026
```

Unpublished packages are kept, with `"published": false` on their
`intReposInfo.json` entry. Each entry's `spackPackage` names the Spack
package built from the repository (`null` when there is none; left out when
Spack data was never collected for it).

## Automation via GitHub Actions

Collection and generation run in the
[metrics_data](https://github.com/corsa-center/metrics_data) repository,
each checking out this repository's `main`:

- **Collect Metrics** (`collect-and-sync.yml`, once a day) runs the
  orchestrator with `--least-recent --use-summary-as-filter --max-packages 20`
  and commits the results to `data/YYYYMMDD/`. That collects each package about
  every 4 days. New packages, and those whose `published` or `preview_key`
  changed, go first.
- **Generate Dashboard Data** (`generate-dashboard-data.yml`, daily at 12:30
  UTC) writes the dashboard files beside them (see
  [Dashboard Data Files](#5-dashboard-data-files)).

The dashboard's daily Pages deploy (13:30 UTC) copies the newest of both into
its `explore/github-data/`; nothing it shows is committed to the dashboard
repository.

## Configuration Options

The following sections describe the options available in the config/orchestrator.yaml file to control 
the operation of the orchestrator.

### Enable/Disable Collectors

`collectors:` turns whole dimensions on or off, and `ecosystem_collectors:` and
`quality_collectors:` turn off individual sub-collectors (an omitted key is on):

```yaml
collectors:
  impact: true
  ecosystem: true
  quality: true

ecosystem_collectors:
  licensing: true
  funding: false          # skipped, and left out of the Ecosystem average
  # ...

quality_collectors:
  ci_cd: true
  # ...
```

Each dimension's collector is in `collectors/<dimension>/dimension.py`. It
runs the dimension's sub-collectors and averages their percentages into the
dimension score. To add a sub-collector, add a `SubCollector` entry to that
file's `SUB_COLLECTORS`, which gives its toggle key, where its result is
stored, its class, and how its result becomes a percentage. Then add the
toggle to `config/orchestrator.yaml`; `tests/test_collector_toggles.py` fails
until the two match.

The dashboard's sections are built from those results by the dashboard
formatter in `formatters/dashboard/`, which has one module per dimension and
one function per metric (`format_licensing` and so on). Each metric is named
by a path, `<dimension>/<metric>` (`ecosystem/licensing`), and `SECTIONS` in
`formatters/dashboard/__init__.py` is the one list of them: its path, title,
function, sub-metric labels, whether an uncollected metric falls back to
"Not yet implemented" rows when the package overrides any of them, and its
CASS report section number. The path is
the key for its thresholds, per-package overrides, `metrics.json`'s
`formatted` block and its anchor in `report.html`. The number is only shown
to readers and used to link to the report, so a metric that isn't in the
report can be added with no number: give it a path, a function and a
`SECTIONS` entry. The orchestrator calls the formatter
through the `Formatter` interface (`formatters/base.py`), so another
presentation of the same results can be added as another `Formatter`.

### Adjust Metric Weights

```yaml
metric_weights:
  impact: 0.33     # weights of the three dimension scores in the overall score
  ecosystem: 0.34
  quality: 0.33
```

They aren't renormalized: a dimension turned off scores 0 and keeps its weight.

### Configurable Pass/Fail Thresholds

Every sub-metric's pass/fail decision (the ✓/✗ shown on the dashboard) is
governed by a value in [`config/thresholds.yaml`](../config/thresholds.yaml) --
that file **is** the full, current list of every changeable threshold and
its default, organized by metric path and the exact
sub-metric label, with an inline comment explaining each one.
([METRICS_CATALOG.md](METRICS_CATALOG.md)'s "Meets threshold when" column
shows the same values in prose, for cross-reference against the report's
own language.)

To change a default without editing collector code, copy the relevant
section/label(/param) structure from `config/thresholds.yaml` into a
`thresholds:` block in `config/orchestrator.yaml`, e.g.:

```yaml
thresholds:
  quality/reliability:
    Test Coverage Excellence: 70       # was 80 -- override a plain number
  quality/development_practices:
    CI/CD Effectiveness Assessment:
      max_cycle_time_hours: 72         # override one param, others keep their default
  ecosystem/project_longevity:
    Community Health Trends:
      - stable                         # override a set-membership list
      - increasing
      - improving
```

A few things worth knowing before overriding one:

- **Fail-fast, not silent.** An override for a section, label, or param that
  `config/thresholds.yaml` doesn't already declare a default for raises an
  error when the orchestrator starts, rather than being quietly ignored.
- **Partial overrides merge.** For a sub-metric with several named params
  (like `CI/CD Effectiveness Assessment` above), overriding one param
  leaves its siblings at their default -- no need to repeat values you're
  not changing.
- **Not every sub-metric is configurable.** A pure presence/structural
  check (e.g. "a license was identified at all") has no entry in
  `config/thresholds.yaml` and can't be overridden here -- see that file's
  header comment for what's deliberately excluded and why.
- **Thresholds never override a collection gap.** If a sub-metric's data
  couldn't be collected at all (rate limit, API error, etc.), it's excluded
  from scoring regardless of what any threshold says -- an override can
  change where the bar is, not turn "we don't know" into "it passed."
- **Per-project overrides aren't wired up yet.** This `thresholds:` block
  is global, applying to every project the orchestrator scores. Overriding
  a threshold for one project only is planned but not yet built.

### Rate Limiting

```yaml
rate_limiting:
  concurrent_packages: 1     # packages collected in parallel
  delay_between_packages: 2  # seconds each worker waits after a package
```

GitHub and GitLab requests that hit a rate limit are retried by a shared
transport (`RetryingTransport` in `forge/base.py`). The config's
`api_retry_attempts` and `api_retry_delay`, and its `filters:` and `output:`
blocks, aren't read by anything.

## Workflow Examples

### Example 1: Full Update

```bash
# Collect every package in the catalog:
python orchestrator.py --config config/orchestrator.yaml

# Results:
# - output/{repo}-metrics/metrics.json and report.html per package
# - output/orchestrator_summary.json
```

### Example 2: Test New Software

```bash
# Before adding a package file to metrics_packages:
python orchestrator.py --repo https://github.com/newproject/repo --repo-type github \
  --name NewProject --output-path /tmp/try

# Review /tmp/try/repo-metrics/report.html
```

### Example 3: Update Single Package

```bash
# HDF5 just released new version, update its metrics:
python orchestrator.py --software HDF5

# Only HDF5's files under output/ are rewritten
```

### Example 4: Collecting in Batches

```bash
# The catalog in four round-robin slices; this is the first
python orchestrator.py --group 0 --group-count 4

# Or 20 packages not yet in the summary
python orchestrator.py --use-summary-as-filter --max-packages 20

# Or the 20 collected longest ago, as the scheduled collection does
python orchestrator.py --output-path data/$(date -u +%Y%m%d) \
  --least-recent --use-summary-as-filter --max-packages 20
```

## Troubleshooting

### Issue: "Could not load the software catalog" or "No valid packages found in the catalog"
**Solution:** Check that `catalog_url` in config points to the
`package_config` directory of corsa-center/metrics_packages, and that
`GITHUB_TOKEN` is set if you are rate limited

### Issue: API rate limits exceeded
**Solution:**
- Add `SEMANTIC_SCHOLAR_KEY` for higher limits
- Lower `concurrent_packages`, or increase `delay_between_packages`, in config
- Use `--software` filter to process fewer packages

### Issue: Import errors for collectors
**Solution:**
- Ensure collectors are properly implemented
- Set collector to `false` in config if not ready
- Check Python path and virtual environment

### Issue: Scheduled collection failed
**Solution:** Collection runs in the metrics_data repository, not here: see
the "Collect Metrics" (`collect-and-sync.yml`) run there. Nothing is pushed to
the dashboard repository; its Pages deploy copies the newest data in.

## Monitoring

### Check Collection Status

```bash
# View logs
tail -f orchestrator.log

# Check summary
cat output/orchestrator_summary.json | jq '.'

# Verify per-package output
ls output/*-metrics/
```

### GitHub Actions Monitoring

1. Go to the metrics_data repository → Actions tab
2. Open the latest "Collect Metrics" or "Generate Dashboard Data" run
3. Review the step logs. The run log lists each package's Spack match and
   any `COLLECTION-GAP` lines (lookups that failed)

This repository's own workflows are `tests.yml` (the test suite, on pull
requests and pushes to main) and `portfolio-probe.yml` (weekly).

## Best Practices

1. **Start Small:** Test with 1-2 packages before full run
2. **Use Dry Run:** Always test configuration changes with `--dry-run`
3. **Monitor Logs:** Check logs for API errors or failures
4. **Set Secrets:** Never commit API keys, use environment variables
5. **Rate Limiting:** Be respectful of API rate limits
6. **Run the tests:** `python -m pytest -q` before opening a pull request

## Next Steps

What's left to build, in order, is in [METRICS_ROADMAP.md](METRICS_ROADMAP.md).

## Support

For issues or questions:
- **Metrics Repo:** https://github.com/corsa-center/metrics/issues
- **Dashboard Repo:** https://github.com/corsa-center/dashboard/issues
