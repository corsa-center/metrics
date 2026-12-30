# Sustainability Metrics Collection Framework

A system for collecting and analyzing software sustainability metrics for scientific open-source software.

## Overview

This framework collects metrics from multiple sources and integrates with the [CORSA Sustainability Dashboard](https://github.com/corsa-center/dashboard/).

### Key Features

- **Multi-Source Data Collection**: GitHub, GitLab, Semantic Scholar, OpenAlex, Zenodo, OpenSSF, package registries, Spack and more (see [METRICS_CATALOG.md § API sources](docs/METRICS_CATALOG.md#api-sources))
- **CASS Sustainability Metrics Report**: Three dimensions - Impact, Ecosystem, Quality
- **Dashboard Integration**: per-package `metrics.json` and `report.html`, plus the dashboard's catalog files
- **Extensible Framework**: Modular collector design for incremental implementation

The packages to collect are listed in [corsa-center/metrics_packages](https://github.com/corsa-center/metrics_packages) (see [PACKAGE_CONFIG.md](docs/PACKAGE_CONFIG.md)). Scheduled collection runs in the metrics_data repository's workflows; this repository's own workflows run the tests on pull requests (`tests.yml`) and a weekly portfolio check (`portfolio-probe.yml`).

## Quick Start

### Prerequisites

- Python 3.11+
- Git
- Optional: [Spack](https://spack.io), on `PATH`, for Spack dependency data and recipe matching

### Installation

```bash
# Clone repository
git clone https://github.com/corsa-center/metrics
cd metrics

# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### Basic Usage

#### Using the Orchestrator

```bash
# Credentials are read from the environment (see Configuration below)
export GITHUB_TOKEN="your_github_token"

# Collect one package from the catalog
python orchestrator.py --software HDF5 --output-path ./output

# Or scan a repository that isn't in the catalog
python orchestrator.py --repo https://github.com/owner/repo --repo-type github \
  --name MyProject --output-path ./output
```

Each package gets `output/<repo>-metrics/metrics.json` and `report.html`. See
[ORCHESTRATOR_GUIDE.md](docs/ORCHESTRATOR_GUIDE.md) for every option.

#### Running the tests

```bash
python -m pytest -q
```

#### Generate Citation Metrics (standalone)

```bash
python scripts/generate_corsa_citations.py \
  --catalog /path/to/intRepo_Metadata.json \
  --output output/citationMetrics.json
```

## Sustainability Dimensions

The framework follows the [CASS Sustainability Metrics Report](https://doi.org/10.5281/zenodo.17704988), which defines three dimensions:

| Dimension | Status | Description |
|----------|--------|-------------|
| **Impact** | Partially implemented | 4.1.1 software citation and adoption; 4.1.2 field research impact shows only Comprehensive Institutional Tracking, unscored, from OpenAlex |
| **Ecosystem** | Partially implemented | All ten sections (4.2.1–4.2.10) collected; some sub-metrics in 4.2.5–4.2.9 are not yet implemented |
| **Quality** | Partially implemented | 4.3.1–4.3.6 and 4.3.8 collected; 4.3.7 performance and efficiency shows only Scalability and Performance Portability Assessment, unscored, from the Spack recipe |

Each dimension contains multiple sub-categories and metrics that contribute to an overall sustainability score. Per-row detail is in [METRICS_CATALOG.md](docs/METRICS_CATALOG.md); what's left is in [METRICS_ROADMAP.md](docs/METRICS_ROADMAP.md).

## Project Structure

```text
metrics/
├── orchestrator.py          # Main orchestrator: catalog -> collection -> metrics.json / report.html
├── package_report.py        # Per-package report.html
│
├── catalog/catalog.py       # Loads the package catalog from metrics_packages
├── forge/                   # GitHub and GitLab clients, chosen per package by repo_type
│
├── collectors/              # Sustainability dimension collectors
│   ├── dimension.py               # Base class: runs a dimension's sub-collectors and averages them
│   ├── common.py                  # Shared helpers (thresholds, repository tree)
│   ├── dependencies.py            # Dependency graph and Spack dependency data
│   ├── cdash.py                   # Does a package's CDash project publish clang-tidy metrics?
│   ├── impact/
│   │   ├── citation.py            # 4.1.1 Citation and adoption
│   │   └── dimension.py
│   ├── ecosystem/
│   │   ├── community_health.py    # 4.2.1 CoC, governance & contributor guidelines
│   │   ├── chaoss_governance.py   # 4.2.1 CHAOSS governance metrics
│   │   ├── openssf_badge.py       # 4.2.1, 4.3.2 OpenSSF Best Practices badge
│   │   ├── openssf_scorecard.py   # 4.2.1 OpenSSF Scorecard
│   │   ├── licensing.py           # 4.2.2 License detection, OSI validation
│   │   ├── fair_licensing.py      # 4.2.2 FAIR4RS, license exceptions, citation metadata
│   │   ├── active_maintenance.py  # 4.2.3 Active maintenance (4.2.10 is derived from it)
│   │   ├── engagement.py          # 4.2.4 Engagement
│   │   ├── outreach.py            # 4.2.5 Outreach
│   │   ├── welcomeness.py         # 4.2.6 Welcomeness
│   │   ├── collaboration.py       # 4.2.7 Collaboration (also 4.1.1 reverse dependencies, 4.3.4 install paths)
│   │   ├── funding.py             # 4.2.8 Financial sustainability, 4.2.9 Institutional support
│   │   └── dimension.py
│   └── quality/
│       ├── test_coverage.py       # 4.3.1 Test coverage (Codecov)
│       ├── static_analysis.py     # 4.3.1 Security analysis (CodeQL, GitLab SAST)
│       ├── reliability.py         # 4.3.1 Static analysis tools, hardening, defect trend
│       ├── development_practices/
│       │   ├── ci_cd.py           # 4.3.2 CI/CD effectiveness
│       │   └── dev_tooling.py     # 4.3.2 Testing, code review, tool integration
│       ├── reproducibility.py     # 4.3.3 Reproducibility
│       ├── usability.py           # 4.3.4 Usability
│       ├── accessibility.py       # 4.3.5 Accessibility (portability)
│       ├── deployment_environments.py  # 4.3.5 CI runner OS families
│       ├── maintainability.py     # 4.3.6 Maintainability
│       ├── supply_chain.py        # 4.3.8 Supply chain integrity
│       └── dimension.py
│
├── formatters/              # Present the collected results
│   ├── base.py                    # Formatter interface
│   └── dashboard/                 # Dashboard sections: one module per dimension, plus SECTIONS
│
├── integrations/            # Scholarly API clients
│   ├── base.py
│   ├── datacite.py
│   ├── semantic_scholar.py
│   ├── software_heritage.py
│   ├── openalex.py
│   └── zenodo.py
│
├── scripts/
│   └── generate_corsa_citations.py  # Standalone citation metrics
│
├── config/
│   ├── orchestrator.yaml          # Run configuration
│   ├── explanations.yaml          # How each row is measured, in plain words
│   ├── recommendations.yaml       # What a maintainer can do about each row not met
│   └── thresholds.yaml            # Every "meets threshold when" value
│
├── tools/
│   ├── check_package_config.py    # Checks metrics_packages' package files; run by its workflows
│   ├── dashboard_data.py          # Builds the dashboard's files from metrics.json
│   ├── score_history.py           # Each package's scores over time, from the daily metrics.json
│   ├── spack_dependencies.py      # Run under `spack python` by collectors/dependencies.py
│   ├── spack_batch.py             # Spack data for a whole catalog, run separately
│   └── portfolio_probe.py         # Checks the heuristics against every tracked repository
│
└── tests/                   # pytest suite
```

## Configuration

Credentials are read from environment variables through `${VAR}` placeholders in
`config/orchestrator.yaml`:

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKEN` | GitHub personal access token. Needed in practice: the catalog itself is fetched from the GitHub API, and unauthenticated requests are limited to 60 an hour |
| `GITLAB_TOKEN` | gitlab.com token (optional; public projects work without one, at a lower rate limit) |
| `GITLAB_KITWARE_TOKEN` | gitlab.kitware.com token (optional, as above) |
| `SEMANTIC_SCHOLAR_KEY` | Semantic Scholar API key (optional; improves rate limits) |
| `OPENALEX_API_KEY` | OpenAlex API key (free; recommended, ten times the daily request budget) |
| `OPENALEX_EMAIL` | Contact email sent to OpenAlex (optional) |

See [CONFIGURATION.md](docs/CONFIGURATION.md) for the rest of the configuration.

## Documentation

- [ORCHESTRATOR_GUIDE.md](docs/ORCHESTRATOR_GUIDE.md) - How a run works, and every option
- [CONFIGURATION.md](docs/CONFIGURATION.md) - `config/orchestrator.yaml` and thresholds
- [PACKAGE_CONFIG.md](docs/PACKAGE_CONFIG.md) - Package files in metrics_packages
- [METRICS_CATALOG.md](docs/METRICS_CATALOG.md) - What each metric measures, and its threshold
- [METRICS_ROADMAP.md](docs/METRICS_ROADMAP.md) - What's done and what's next
- [QUICK_START.md](docs/QUICK_START.md) - Getting started guide
- [QUICK_REFERENCE.md](docs/QUICK_REFERENCE.md) - Command reference
- [CASS-Sustainability-Metrics-Report.pdf](docs/CASS-Sustainability-Metrics-Report.pdf) - the CASS Sustainability Metrics Report ([Zenodo](https://doi.org/10.5281/zenodo.17704988))

## License

MIT License - See [LICENSE](LICENSE) for details.

## Contact

- **CORSA Dashboard**: info@corsa.center
- **Issues**: [GitHub Issues](https://github.com/corsa-center/metrics/issues)

## Acknowledgements

This work is supported by the U.S. Department of Energy, Office of Science, Office of Advanced Scientific Computing Research, Next-Generation Scientific Software Technologies program, under contract number DE-AC05-00OR22725.
