# Metrics Implementation Roadmap

What is collected for each section of the CASS Sustainability Metrics Report
v3, what is left, and the order to take it in. Per-row detail (thresholds,
sources) is in [METRICS_CATALOG.md](METRICS_CATALOG.md); the "Filled" counts
below are its "Coverage at a glance" table.

---

## Infrastructure

| Issue | Title | Status |
|-------|-------|--------|
| [#1](https://github.com/corsa-center/metrics/issues/1) | Phase 1: Infrastructure & Setup | 🟡 Open: no CI runs the tests or a linter on pull requests (the only workflow is the weekly Portfolio Probe) |
| [#2](https://github.com/corsa-center/metrics/issues/2) | Software Package Data Ingestion | ✅ Done: a curated catalog in [metrics_packages](https://github.com/corsa-center/metrics_packages), loaded on every run ([`../catalog/catalog.py`](../catalog/catalog.py)) |
| [#3](https://github.com/corsa-center/metrics/issues/3) | GitHub/GitLab API Integration Framework | ✅ Done: [`../forge/`](../forge/) (GitHub and GitLab), with shared retry and rate-limit handling |
| [#24](https://github.com/corsa-center/metrics/issues/24) | Metrics of interest file | ✅ Done |

---

## Section status

| Section | Title | Filled | Issue |
|---------|-------|--------|-------|
| 4.1.1 | Software Citation and Adoption | 7/7 rendered rows | [#6](https://github.com/corsa-center/metrics/issues/6) open: training detection and DOI tracking beyond Zenodo |
| 4.1.2 | Field Research Impact | ⬜ 0/3 | [#7](https://github.com/corsa-center/metrics/issues/7) open |
| 4.2.1 | CoC, Governance, and Contributor Guidelines | 5/5 | [#8](https://github.com/corsa-center/metrics/issues/8) |
| 4.2.2 | Open-Source Licensing and FAIR Compliance | 5/5 | [#9](https://github.com/corsa-center/metrics/issues/9) |
| 4.2.3 | Active Maintenance | 6/6 | [#10](https://github.com/corsa-center/metrics/issues/10) |
| 4.2.4 | Engagement | 7/7 | [#11](https://github.com/corsa-center/metrics/issues/11) closed |
| 4.2.5 | Outreach | 5/8 | [#12](https://github.com/corsa-center/metrics/issues/12) closed |
| 4.2.6 | Welcomeness | 1/7 | — |
| 4.2.7 | Collaboration | 2/5 | [#13](https://github.com/corsa-center/metrics/issues/13) open |
| 4.2.8 | Financial Sustainability | 4/5 | [#14](https://github.com/corsa-center/metrics/issues/14) closed |
| 4.2.9 | Institutional & Organizational Support | 1/5 | [#15](https://github.com/corsa-center/metrics/issues/15) closed |
| 4.2.10 | Project Longevity and Community Health | 5/5 | [#16](https://github.com/corsa-center/metrics/issues/16) closed |
| 4.3.1 | Reliability and Robustness | 5/5 | [#17](https://github.com/corsa-center/metrics/issues/17) |
| 4.3.2 | Development Practices | 5/5 | [#18](https://github.com/corsa-center/metrics/issues/18) |
| 4.3.3 | Reproducibility | 5/5 | [#19](https://github.com/corsa-center/metrics/issues/19) closed |
| 4.3.4 | Usability | 2/5 | [#20](https://github.com/corsa-center/metrics/issues/20) open |
| 4.3.5 | Accessibility | 5/5 | [#21](https://github.com/corsa-center/metrics/issues/21) |
| 4.3.6 | Maintainability and Understandability | 5/5 | [#22](https://github.com/corsa-center/metrics/issues/22) |
| 4.3.7 | Performance and Efficiency | 0/10 (Scalability Assessment shown unscored) | [#23](https://github.com/corsa-center/metrics/issues/23) open |
| 4.3.8 | Software Supply Chain Integrity | 4/5 | — |

The section issues were generated from the report's text, so their checklists
name tools and methods (DeepSource, F-UJI, "AI-powered" analysis) that the
framework doesn't use. A section counts as done when every row is measured
from data the framework can get, whatever the method; the closing comment on
each issue says how each checklist item is measured.

---

## Remaining work

In order. Each wave's rows can ship one PR at a time.

### Wave A: public APIs, or data already fetched

| Row(s) | Source |
|--------|--------|
| 4.2.8 NIH R50 Award Tracking and 4.2.9 NIH R50 Award Integration | [NIH RePORTER API](https://api.reporter.nih.gov/) (public, no key): R50 awards whose title, terms or abstract name the package or its repository. One lookup fills both rows. |
| 4.3.7 Performance Portability Assessment | The Spack recipe's conditional dependencies (`cuda`, `hip`, `kokkos`, `sycl`), already in the data [`../tools/spack_dependencies.py`](../tools/spack_dependencies.py) writes. No new API calls. Scalability Assessment, from the same data (`mpi`), is shown unscored. |
| 4.3.7 Performance Benchmarking Integration, Optimization Practice Evaluation, Memory Efficiency Analysis | Repository files: benchmark directories or CI jobs (google-benchmark, asv), profiling hooks (Caliper, TAU, NVTX), Valgrind or sanitizers in CI. These detect the practice, not the performance; the rows must say so. |
| 4.2.7 Cross-project Reference Detection | Cross-references from other repositories on the repository's sampled issues and PRs (GitHub timeline `CrossReferencedEvent`; GitLab "mentioned in" system notes). |
| 4.3.8 Dependency Freshness (libyears) | [deps.dev](https://deps.dev/) release dates for the dependency versions [`../collectors/quality/supply_chain.py`](../collectors/quality/supply_chain.py) already sends to OSV. |
| 4.1.2 Comprehensive Institutional Tracking | OpenAlex: institutions of the works that cite the software, which [`../collectors/impact/citation.py`](../collectors/impact/citation.py) already finds. |
| 4.1.1 Improved DOI Tracking | Software Heritage archive status and DataCite DOIs, alongside the existing Zenodo lookup. Both APIs are public. |

### Wave B: repository heuristics (agree each row's threshold first)

| Row | Signal |
|-----|--------|
| 4.2.5 Contribution Type Diversity | `.all-contributorsrc` contribution types; spread of issue and PR labels |
| 4.2.5 Training Material Integration, 4.1.1 Training Detection | Tutorial directories, notebooks, Binder links, tutorial links in the README. One detector for both. |
| 4.2.6 CHAOSS Community Experience Metrics | Time to first response and acceptance rate for first-time contributors' PRs |
| 4.2.6 Contributor Journey Mapping | Share of first-time contributors who become repeat contributors, then maintainers (reuses 4.2.5's lifecycle data) |
| 4.2.6 Language and Communication Review | A fixed inclusive-language word list over the documentation, as the `alex` and `woke` tools do |
| 4.3.4 Accessibility Feature Detection | Translation files (gettext catalogs, locale directories); alt text on images in the documentation |
| 4.3.4 Usage Analytics Integration | Analytics in the documentation site's config (MkDocs, Sphinx), or opt-in telemetry |
| 4.2.7 Interoperability Assessment | An exported CMake package config or pkg-config file |
| 4.2.7 Standards Compliance Tracking | xSDK membership, from a curated list |

### Wave C: needs a decision on using an LLM

| Row | Input |
|-----|-------|
| 4.1.2 AI-Enhanced Publication Analysis, Impact Narrative Extraction | Abstracts of citing works, from OpenAlex |
| 4.2.6 Response Quality and Tone Analysis, Communication Sentiment Analysis | Sampled issue threads |

The report specifies AI for these rows. Before building them, agree on the
per-run cost, how to keep results repeatable (a pinned model and prompt,
cached results), and whether an LLM's verdict should count toward a score.

### Out of reach: stay "Not yet implemented"

A package can still supply a value for any of these through its
`package_config` overrides (see [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)).

| Row | Why |
|-----|-----|
| 4.3.4 User Experience Assessment | The report's instrument (UEQ) is a user survey |
| 4.2.6 Leadership Role Representation | Needs maintainer demographics, which shouldn't be inferred from names or profiles |
| 4.2.9 RSE Position Detection, Career Development Indicators, Institutional Policy Analysis | Not visible from the repository; needs institutional directories or HR data |
| 4.2.5 External Event Participation | Needs conference programmes |
| 4.3.7 Environmental Impact, Resource Utilization, I/O Performance Profiling, Algorithmic Complexity, Power Measurement | Need benchmark runs on real hardware |

### Decisions for the team

- Should rows that detect a practice or capability rather than measure an
  outcome (4.3.7 Scalability Assessment, Wave A's 4.3.7 file signals, most of
  Wave B) count toward section scores, or be shown unscored? Scalability
  Assessment is shown unscored until this is decided.
- Go or no-go on Wave C.
- Is xSDK membership an acceptable stand-in for 4.2.7 Standards Compliance?

---

## Notes on shipped choices

- **4.2.10** has no collector of its own. All five of its sub-metrics are
  re-derived in the dashboard formatter from data `ActiveMaintenanceCollector`
  already fetches for 4.2.3, so the section costs zero additional API calls.
  `community_health.py`, despite its name, is the **4.2.1** collector.
- **Test Coverage %** uses Codecov's public `v2` API
  (`api.codecov.io/api/v2/github/{owner}/repos/{repo}/`), which needs no
  authentication for public repositories. Coveralls' public JSON endpoint
  returns HTTP 403 to non-browser requests, so it isn't used.
- **SBOM Detection & Build Provenance** check for files only (`sbom.spdx.json`,
  `bom.xml`, …, plus SBOM or SLSA/in-toto attestation assets on the last 5
  releases); their contents aren't parsed.
- **Download telemetry and reverse dependencies** (4.1.1) come from the
  `packages.ecosyste.ms` response 4.2.7 already fetches. `downloads_period`
  differs by registry ("total" for conda, "last-month" for PyPI), so downloads
  are shown but not scored.
- **4.2.8 / 4.2.9**: funding *amounts* stay out of reach; they are often
  confidential.
