# Quick Start Guide

Collect the metrics for one package and look at the result.

---

## Step 1: Set up

```bash
git clone https://github.com/corsa-center/metrics
cd metrics
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Check that the tests pass:

```bash
python -m pytest -q
```

---

## Step 2: Set credentials

Credentials come from environment variables, which `config/orchestrator.yaml`
reads through `${VAR}` placeholders.

```bash
# Needed in practice: the package catalog is read from the GitHub API, and
# unauthenticated requests are limited to 60 an hour
export GITHUB_TOKEN="ghp_xxxxxxxxxxxx"

# Optional
export GITLAB_TOKEN="..."            # gitlab.com projects
export SEMANTIC_SCHOLAR_KEY="..."    # higher citation-lookup rate limits
export OPENALEX_API_KEY="..."        # free; ten times the daily request budget
export OPENALEX_EMAIL="you@example.com"
```

---

## Step 3: Collect one package

`--software` keeps the catalog packages whose name contains the text you give
(case-insensitive). The catalog is
[corsa-center/metrics_packages](https://github.com/corsa-center/metrics_packages).

```bash
python orchestrator.py --software HDF5 --output-path ./output
```

To scan a repository that isn't in the catalog:

```bash
python orchestrator.py --repo https://github.com/owner/repo --repo-type github \
  --name MyProject --output-path ./output
```

Add `--dry-run` to collect without writing anything.

---

## Step 4: Look at the result

```bash
open output/hdf5-metrics/report.html            # every row, its evidence and threshold
jq '.formatted' output/hdf5-metrics/metrics.json  # the sections the dashboard shows
jq '.all_packages' output/orchestrator_summary.json   # overall score per package
```

The directory is named after the last part of the repository URL
(`HDFGroup/hdf5` → `hdf5-metrics`), not the catalog name.

---

## Troubleshooting

### Rate limits

GitHub and GitLab requests that hit a rate limit are retried automatically.
The scholarly APIs (Semantic Scholar, OpenAlex, Zenodo) pace their own requests
but aren't retried, so a rate-limited citation lookup leaves its row
"Unavailable this run". If a run still runs out of quota, set `GITHUB_TOKEN`
and `SEMANTIC_SCHOLAR_KEY`, and lower `rate_limiting.concurrent_packages` in
`config/orchestrator.yaml`.

### "Unavailable this run" rows

A lookup failed during this run (a rate limit, a network error). The row isn't
scored, and the next run may fill it in. "Not yet implemented" rows are
sub-metrics nothing measures yet.

### No formal citations

The citation lookup needs the software's DOI. Set `doi:` in the package's
metrics_packages file, or add a `CITATION.cff` with a DOI to the repository.
See [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md).

---

## Next steps

- [ORCHESTRATOR_GUIDE.md](ORCHESTRATOR_GUIDE.md): how a run works, and every option
- [CONFIGURATION.md](CONFIGURATION.md): `config/orchestrator.yaml` and thresholds
- [METRICS_CATALOG.md](METRICS_CATALOG.md): what each metric measures
