# Configuration Guide

A run is configured by [`config/orchestrator.yaml`](../config/orchestrator.yaml)
(or another file given with `--config`), plus the thresholds in
[`config/thresholds.yaml`](../config/thresholds.yaml). What each package gets
collected is set in its package file; see [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md).

---

## Credentials

`api_credentials` uses `${VAR}` placeholders, filled from the environment when
the config is loaded. Don't put tokens in the file itself.

```yaml
api_credentials:
  github:
    token: ${GITHUB_TOKEN}
  gitlab:                      # keyed by host
    gitlab.com:
      token: ${GITLAB_TOKEN}
    gitlab.kitware.com:
      token: ${GITLAB_KITWARE_TOKEN}
  semantic_scholar:
    api_key: ${SEMANTIC_SCHOLAR_KEY}
  openalex:
    api_key: ${OPENALEX_API_KEY}
    email: ${OPENALEX_EMAIL}
  zenodo:                      # no auth needed for the public API
```

| Variable | Needed? | Why |
|---|---|---|
| `GITHUB_TOKEN` | In practice, yes | The catalog is read from the GitHub API, one request per package file, and every GitHub-hosted package uses it. Unauthenticated requests are limited to 60 an hour. A token for public repositories needs no scopes. |
| `GITLAB_TOKEN`, `GITLAB_KITWARE_TOKEN` | No | Public GitLab projects work without one, at a lower rate limit, except 4.2.7 Cross-project Reference Detection: GitLab serves issue notes only with a token, so without one that row reads "Unavailable this run". Listing a host here also makes a self-hosted instance count as GitLab for a package with no `repo_type`. |
| `SEMANTIC_SCHOLAR_KEY` | No | A key raises the client's own pacing from 100 to 5,000 requests per window. |
| `OPENALEX_API_KEY` | Recommended | OpenAlex meters requests by cost: $0.10 a day without a key, shared by everyone on the same network, or $1 a day with one. A batch of 20 packages uses about $0.07. A key is free from <https://openalex.org/settings/api>. |
| `OPENALEX_EMAIL` | No | A contact address sent with OpenAlex requests. |

---

## Settings

| Key | Default | What it does |
|---|---|---|
| `catalog_url` | metrics_packages' `package_config` directory | GitHub contents-API URL of the package files |
| `output_path` | `./output` | Where `metrics.json`, `report.html` and the summary are written; `--output-path` overrides it |
| `collectors` | — | Turns whole dimensions on or off: `impact`, `ecosystem`, `quality`. **A dimension that isn't listed is off.** |
| `ecosystem_collectors`, `quality_collectors` | every key `true` | Turns individual sub-collectors on or off. Keys left out default to on, so deleting a block runs all of it. A sub-collector turned off makes no API calls and is left out of its dimension's average; the sections it feeds are usually left out too, and the dashboard lists them as excluded by configuration. |
| `metric_weights` | `impact: 0.33`, `ecosystem: 0.34`, `quality: 0.33` | Weights of the three dimension scores in the overall score. They aren't renormalized: a dimension turned off scores 0 and keeps its weight. |
| `rate_limiting.concurrent_packages` | 1 in the config (2 if the key is missing) | Packages collected in parallel |
| `rate_limiting.delay_between_packages` | 2 | Seconds each worker waits after finishing a package |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `logging.file` | `orchestrator.log` | Log file, relative to the working directory |
| `spack.timeout` | 1800 | Seconds allowed for the one `spack python` run per batch (only when Spack is on `PATH`) |
| `thresholds` | `{}` | Overrides for values in `config/thresholds.yaml` (below) |
| `score_history.since` | `0` (none) | First day `report.html`'s score history shows, as `2027-01-15` (below) |
| `carry_forward.max_age_days` | 30 | Days back a citation input this run couldn't collect is taken from; `0` turns it off (below) |

These keys are in the shipped config but nothing reads them, so changing them
has no effect: `filters.*`, `output.*`, `rate_limiting.api_retry_attempts`,
`rate_limiting.api_retry_delay` and `logging.console`. Requests to GitHub and
GitLab are retried by a shared transport instead (`RetryingTransport` in
`forge/base.py`).

The weights inside the Citation Score (4.1.1) can be set under
`metric_weights.impact_metrics.citation.sub_metrics`; see
[METRICS_CATALOG.md §4.1.1](METRICS_CATALOG.md#411-software-citation-and-adoption).

---

## Thresholds

Every "meets threshold when" value in [METRICS_CATALOG.md](METRICS_CATALOG.md)
comes from [`config/thresholds.yaml`](../config/thresholds.yaml), which lists
each one with its default and the reason for it. To change one for a run, add
only that value under `thresholds:` in the orchestrator config, in the same
shape:

```yaml
thresholds:
  ecosystem/active_maintenance:
    Release Pattern Assessment: 2          # require 2 releases a year, not 1
  quality/development_practices:
    CI/CD Effectiveness Assessment:
      max_cycle_time_hours: 48             # tighten from the 168-hour default
```

A key that `thresholds.yaml` doesn't define stops the run at startup, rather
than being silently ignored.

---

## Score history

Each package's `report.html` charts its scores on the days it has been
collected, counting only days whose `metrics.json` records the version of
this repository that collected it (`collector_version`). Days before that
was recorded aren't shown, since their scores can't be traced to the checks
that produced them.

A change to the checks can move many packages' scores at once. To start the
history over from the first run after such a change, set its date:

```yaml
score_history:
  since: 2027-01-15
```

`0` shows every day that records its version. A value that isn't a date stops the run at startup.

## Carrying citation inputs forward

When Formal Citations, Informal Mentions or DOI Resolutions can't be
collected (Semantic Scholar rate-limiting the run, say), the collector takes
that input from the package's `metrics.json` on the most recent of the last
`max_age_days` days that collected it, so one failed lookup doesn't move the
score. The row reads "730 (last collected 2026-12-20; unavailable this run)"
and `metrics.json` marks the input `carried_from`. See
[METRICS_CATALOG.md](METRICS_CATALOG.md#how-the-citation-score-is-calculated).

```yaml
carry_forward:
  max_age_days: 30
```

The earlier days are read from the `data/YYYYMMDD` directories beside
`output_path`, so this applies only when the run writes to one, as
metrics_data's collect workflow does. `0` turns it off: the input is then left
out of the score for the day. A value that isn't a whole number of days stops
the run at startup.

---

## Recommendations

[`config/recommendations.yaml`](../config/recommendations.yaml) holds the
advice `report.html` shows under each row that isn't met, keyed the same way
as `thresholds.yaml`. Each entry has a `kind` (`quick`, `ongoing` or
`context`), which orders the report's "What to improve" list, the advice
`text`, an optional `url` (a "How" link) and an optional `guides` (a
"Guides" link, usually to a section of
[corsa-center/oss-documents](https://github.com/corsa-center/oss-documents)).
The tests require an entry for every row that has a threshold, and reject one
that names no row. When a row's check changes, change its advice with it.

---

## Rate limits

| Service | Limit |
|---|---|
| GitHub | 60 requests an hour without a token, 5,000 with one. Requests hitting a rate limit (429, or 403 with `Retry-After`) and server errors are retried with backoff. |
| GitLab | Lower without a token; retried like GitHub. |
| Semantic Scholar | The client paces itself to 100 requests per window, or 5,000 with a key. A request that is still rate-limited isn't retried, and that row reads "Unavailable this run". |
| OpenAlex | A daily budget: $0.10 without a key, $1 with `OPENALEX_API_KEY`; a search costs $0.001. Once it is spent, requests fail until midnight UTC. The client also paces mention searches to 50 a minute. |
| Zenodo | The client paces itself to 1,000 requests. |
| Software Heritage | 700 requests an hour; one to three a package. |
| DataCite | One request for each declared DOI, at most 10 a package. |

A full catalog run at `concurrent_packages: 2` once exhausted the 5,000-an-hour
GitHub quota partway through, which is why the shipped config uses 1.

---

## Security

- Keep tokens in environment variables, or in your CI system's secrets; the
  config only names them.
- A token for public repositories needs no scopes. Give it no more.
- Nothing in the per-package output contains credentials. `metrics.json`'s
  `metadata` is a copy of the package file, including an unpublished
  package's `preview_key` (see [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)); that
  key is a public key, so publishing it is safe.
