# Quick Reference Guide

## Commands

```bash
# Every package in the catalog
python orchestrator.py

# Packages whose catalog name contains "hdf5" (case-insensitive)
python orchestrator.py --software hdf5

# A repository that isn't in the catalog (all three flags together)
python orchestrator.py --repo https://github.com/owner/repo --repo-type github --name MyProject

# Collect without writing anything (no metrics.json, report.html or summary)
python orchestrator.py --software hdf5 --dry-run

# Write somewhere other than output_path in the config
python orchestrator.py --output-path /tmp/metrics

# Another config file (default: config/orchestrator.yaml)
python orchestrator.py --config my-config.yaml

# Batches: the 2nd of 4 round-robin slices of the catalog, at most 10 packages
python orchestrator.py --group 1 --group-count 4 --max-packages 10

# Skip packages already in the summary file, and add the new ones to it
python orchestrator.py --use-summary-as-filter --max-packages 10

# Spack data from a separate run of tools/spack_batch.py
python orchestrator.py --spack-request spack-request.json   # write its input, and exit
python orchestrator.py --spack-data spack-data.json         # use its output

# The dashboard's files from a metrics_data checkout
python tools/dashboard_data.py --data-dir metrics_data/data --output metrics_data/data/20261026

# Tests
python -m pytest -q
```

---

## Environment Variables

Read through `${VAR}` placeholders in `config/orchestrator.yaml`.

| Variable | Purpose | Required? |
|----------|---------|-----------|
| `GITHUB_TOKEN` | GitHub API: raises the limit from 60 to 5,000 requests an hour; the catalog itself is read from the GitHub API | Needed in practice |
| `GITLAB_TOKEN` | gitlab.com projects | Optional |
| `GITLAB_KITWARE_TOKEN` | gitlab.kitware.com projects | Optional |
| `SEMANTIC_SCHOLAR_KEY` | Higher rate limits for citation lookups | Optional |
| `OPENALEX_API_KEY` | Ten times OpenAlex's daily request budget (free key) | Recommended |
| `OPENALEX_EMAIL` | Contact address sent to OpenAlex | Optional |

---

## Output Files

`{output}` is `--output-path`, or `output_path` in the config (default `./output`).

| File | Description |
|------|-------------|
| `{output}/orchestrator_summary.json` | Run summary (scores, counts, top packages), plus every package processed so far |
| `{output}/{repo}-metrics/metrics.json` | Per-package dashboard data (CASS sections) |
| `{output}/{repo}-metrics/report.html` | Per-package report: each row's evidence, its threshold, and how the scores were computed |
| `orchestrator.log` | Detailed collection log, in the working directory (`logging.file`) |

`{repo}` is the last part of the repository URL (`HDFGroup/hdf5` → `hdf5`), not
the catalog name.

---

## Documentation

| File | Purpose |
|------|---------|
| [README.md](../README.md) | Project overview, setup, and where each collector lives |
| [ORCHESTRATOR_GUIDE.md](ORCHESTRATOR_GUIDE.md) | How a run works, and every option |
| [CONFIGURATION.md](CONFIGURATION.md) | `config/orchestrator.yaml` and thresholds |
| [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md) | Package files in metrics_packages |
| [QUICK_START.md](QUICK_START.md) | Getting started quickly |
| [METRICS_CATALOG.md](METRICS_CATALOG.md) | What each metric measures, and its threshold |
| [METRICS_ROADMAP.md](METRICS_ROADMAP.md) | Implementation status of all metrics |
