# Metrics Catalog

Every metric the framework collects, organized by the section numbering of the
**CASS Sustainability Metrics Report v3**. Each section lists the sub-metrics
named by the report, whether the framework fills them today, and where the data comes from.
The framework names each metric by a path, `<dimension>/<metric>`, given
under each heading; configuration (thresholds, per-package overrides) and
`metrics.json` use the path, and the section number is for reading against
the report.

The report defines three dimensions — **4.1 Impact**, **4.2 Sustainability**,
**4.3 Quality** — and 19 sections beneath them. Sub-metric names below are the
report's own; they are also the labels used by the overrides in metrics_packages'
`package_config/` files and by `SECTIONS` in [`formatters/dashboard/__init__.py`](../formatters/dashboard/__init__.py).

> [!NOTE]
> Throughout the metrics collection framework and sustainability dashboard, we refer to 'Ecosystem' in place of the CASS 'Sustainability' dimension.

Each package's `report.html` links every section to its entry here ("How this
is measured"). For a project's own results, that report also shows, for rows
whose collector records it, what was found and in which file, and where the
collector looked when it found nothing. Under each row not met, it says what
would meet it ([`../config/recommendations.yaml`](../config/recommendations.yaml)).

Each row also carries a sentence or two on how it is measured, from
[`../config/explanations.yaml`](../config/explanations.yaml): shown on the
row in `report.html` and in the dashboard's row tooltip. That text is the
short form of the tables below; a change to how a row is measured changes
both. Tests require an explanation for every sub-metric, for each row
4.1.1 renders and for 4.2.1's two OpenSSF rows, and check that every
explanation names a row the code renders.

**Legend:** ✅ collected · 🔲 rendered as "Not yet implemented" · ⬜ whole section
is a stub.

**What a row without a value means.** A row on the dashboard or in
`report.html` shows one of:

| Shown | Meaning | Counts toward the score? |
|---|---|---|
| a value with ✓ | Measured, and meets its threshold. | Yes, as a pass |
| a value with ✗, or 0 | Measured, and below its threshold -- including a lookup that succeeded and found nothing (no Code of Conduct file, no OpenSSF Scorecard published for the repository). | Yes, as a miss |
| "Not yet implemented" | The framework has no collector for this sub-metric yet. It reads the same for every package and every run. | No |
| "Unavailable this run" | A collector exists, but this run couldn't get an answer: an API call failed or was rate-limited. The next run may fill it in. | No |
| "Not applicable", "Unavailable", or a short note (e.g. a sample too small to judge) | Measured, but the result can't fairly be called a pass or a miss; the row says why. | No |

A section's "Score: X/Y" counts only the ✓ and ✗ rows, so neither "Not yet
implemented" nor "Unavailable this run" lowers it. A collector turned off in the
config usually removes its section altogether; the dashboard lists it as
excluded by configuration.

Each collected sub-metric below now lists a **Meets threshold when** column —
the value it's checked against today. Framed as a threshold rather than
"pass"/"fail": a sub-metric below its threshold isn't a defect, and the report
itself (§3.5) treats an unmeasured indicator as excluded from scoring, not as a
failure.

The values shown are current defaults, not fixed constants —
[`../config/thresholds.yaml`](../config/thresholds.yaml) is the authoritative,
configurable source (see [`ORCHESTRATOR_GUIDE.md`](ORCHESTRATOR_GUIDE.md#configurable-passfail-thresholds)
for how to override one). If a deployment has overridden a value, what
actually runs may differ from what's written here; this table isn't
regenerated from that file automatically. Per-project/per-package overrides
(letting one project use a different value than everyone else) aren't wired
up yet.

---

## Coverage at a glance

| Section | Title | Filled |
|---|---|---|
| 4.1.1 | Software Citation and Adoption | 7/7 |
| 4.1.2 | Field Research Impact | 0/3 (1 row shown, unscored) |
| 4.2.1 | CoC, Governance, and Contributor Guidelines | 5/5 |
| 4.2.2 | Open-Source Licensing and FAIR Compliance | 5/5 |
| 4.2.3 | Active Maintenance | 6/6 |
| 4.2.4 | Engagement | 7/7 |
| 4.2.5 | Outreach | 5/8 |
| 4.2.6 | Welcomeness | 1/7 |
| 4.2.7 | Collaboration | 3/5 |
| 4.2.8 | Financial Sustainability | 4/5 |
| 4.2.9 | Institutional & Organizational Support | 1/5 |
| 4.2.10 | Project Longevity and Community Health | 5/5 |
| 4.3.1 | Reliability and Robustness | 5/5 |
| 4.3.2 | Development Practices | 5/5 |
| 4.3.3 | Reproducibility | 5/5 |
| 4.3.4 | Usability | 2/5 |
| 4.3.5 | Accessibility | 5/5 |
| 4.3.6 | Maintainability and Understandability | 4/5 (1 row shown, unscored) |
| 4.3.7 | Performance and Efficiency | 0/10 (2 rows shown, unscored) |
| 4.3.8 | Software Supply Chain Integrity | 4/5 |

A stub section renders nothing unless the package's `package_config/` file
supplies overrides or project-reported `indicators`, in which case it renders
those values. Its score counts only override values that carry ✓ or ✗, and
reads "Not collected" otherwise; indicators are never scored (see
[PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)).

---

## 4.1 Impact

### 4.1.1 Software Citation and Adoption
**Path:** `impact/citation_and_adoption`
**Collector:** [`../collectors/impact/citation.py`](../collectors/impact/citation.py)

This section renders its own labels rather than the report's five sub-metric
names, because the underlying sources return directly comparable counts. None
of these rows are evaluated against a threshold: they're reported as raw
counts, plus the Citation Score composite, not a pass/fail bar. A count row is
shown only when it is above zero; the two rows that aren't counts, Software
Heritage Archive and Software DOI, are always shown.

| Rendered metric | Source | In the Citation Score? |
|---|---|---|
| Formal Citations | The larger of two counts: OpenAlex's distinct works citing any of the software's papers, and Semantic Scholar's citation count for the first DOI | Yes, 40% |
| Informal Mentions | Papers in OpenAlex whose title or abstract names the software (by its catalog name, or the package's `mention_names` when it sets them; blog posts and documentation aren't searched), and one of the package's `mention_context` terms when it sets them. "Not measurable" when over 10,000 papers match the name (a name that common is an ordinary word), or for an ambiguous name, see below. Neither is a failed lookup: each gives the same result every run | Yes, 20% |
| DOI Resolutions | Zenodo downloads plus views of the software's Zenodo record; no row, and not scored, when it has none | Yes, 10% |
| Software Heritage Archive | Whether the Software Heritage archive has the repository, and the date of its latest copy. The archive matches an address exactly, so the catalog's spelling, the forge's current one and lower case are tried | No, context only |
| Software DOI | DataCite: the first of the project's declared DOIs registered as software, with its publisher and version; "None found" when every one is a paper's or there are none. A record the project doesn't declare isn't found, because DataCite's search by repository is too slow to use and missed known records | No, context only |
| GitHub (or GitLab) Stars | Forge API | No, context only |
| GitHub (or GitLab) Forks | Forge API | No, context only |
| Reverse-Dependency Analysis | ecosyste.ms package registries and Spack (from 4.2.7's data): the largest dependent-package count across registries, plus dependent repositories when any were found | The package count is Dependent Packages, 30% |
| Package-Manager Downloads | ecosyste.ms package registries, per registry (from 4.2.7's data) | No, evidence only |
| Citation Score | Computed, see below | (the composite) |

**The software's papers** are every DOI the project declares, wherever it
declares it: the catalog entry's `doi` and `dois` (see
[PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)); CITATION.cff in any casing (its own
DOI, `preferred-citation` and `references`); a CITATION/CITATIONS `.md`/`.bib`
file at the root; and the README -- DOIs in a section headed "Citation",
"Citing", "How to cite" and the like, on a line that names the package, or in
a Zenodo DOI badge. Other README DOIs (background reading, applications) are
not counted. Up to 10 DOIs are used.

To these OpenAlex adds up to 5 papers titled "*name*: …" ("Tool: A
Compilation Framework…") from a
search on the package name -- the form most software papers take, and the
only way to find a paper the project doesn't declare. A title that merely
contains the name doesn't count ("ACRONYM models for developmental toxicity"
isn't about a package named ACRONYM), and case must match unless the catalog name is all lower case.
The evidence says when the count rests on a title match; declaring the papers
makes it exact.

**Dependent Packages** is the fourth input to the Citation Score (30%): the
dependent-package count the Reverse-Dependency Analysis row shows, from 4.2.7
Collaboration's registry lookups. It is 0 for a package in no registry, and
not collected when 4.2.7 didn't run. Forks are shown but not scored.

#### How the Citation Score is calculated

Each input is first put on a 0–100 scale:

| Input | Scale | Examples |
|---|---|---|
| Formal Citations (*n*) | 100 × log₁₀(*n*+1) / log₁₀(101), capped at 100 | 1 → 15, 10 → 52, 100+ → 100 |
| Dependent Packages (*n*) | the same log scale | 10 → 52, 100+ → 100 |
| Informal Mentions (*n*) | 2 × *n*, capped at 100 | 5 → 10, 50+ → 100 |
| DOI Resolutions (*n*) | 100 × log₁₀(*n*+1) / log₁₀(1001), capped at 100 | 10 → 35, 100 → 67, 1000+ → 100 |

The Citation Score is the weighted sum: 0.40 × Formal Citations + 0.30 ×
Dependent Packages + 0.20 × Informal Mentions + 0.10 × DOI Resolutions, on a
0–100 scale. An input that couldn't be collected this run (Semantic Scholar
still refusing after its retries, say), or that doesn't apply (no Zenodo record
for DOI Resolutions), is left out and the remaining weights are rescaled to add
up to 1, so a gap isn't scored as zero.

**A failed lookup carries the last value forward.** Leaving a gap out still
moved the score: on a day Semantic Scholar refused, HDF5's Impact fell from 74
to 68 and was back the next day, with nothing about the project changed
(#155). So when Formal Citations, Informal Mentions or DOI Resolutions can't
be collected, the collector takes that input from the most recent of the last
30 days that collected it (`carry_forward` in `config/orchestrator.yaml`), scaled
and weighted as today, and the row says so: "730 (last collected 2026-12-20;
unavailable this run)". `metrics.json` marks the input `carried_from` that day.
A value carried forward isn't carried again, so none is more than 30 days old;
after that the input is left out as above. Dependent Packages isn't carried,
since its row, Reverse-Dependency Analysis, comes from 4.2.7 and would still
show the gap. An input that doesn't apply (no Zenodo record, an ambiguous name)
isn't a gap and isn't carried.

**Ambiguous names.** A name that is also a common word, a place or another
field's term matches mostly unrelated papers: "dakota" is mostly the Dakotas,
and "zfp" is also zinc finger proteins. Since 50 mentions already score the
maximum, such a name would always score 100. Without `mention_context` in the
package config (see [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)), a name is treated
as ambiguous when at least 20 papers name it and fewer than 40% of them use a
word about software (software, library, toolkit, solver, GPU, parallel, HPC,
…). Its Informal Mentions row then reads "Not measurable", is left out of the
Citation Score, and its evidence lists the most-cited matches. Measured on 18
names, the share was 6–30% for ambiguous names and 46% or more for distinctive
ones. A name in more than 10,000 papers is taken to be an ordinary word without
that check. With `mention_context`, the terms are part of the search, so
neither rule applies.

Because a missing input moves the score, the lookups are retried rather than
given up on. Semantic Scholar requests are spaced at least 1.2 seconds apart
(3 seconds without an API key), and a throttled or failed one is tried up to
five times, waiting 2, 4, 8 and 16 seconds, or as long as a `Retry-After`
header asks, up to a minute. OpenAlex's mention searches are also spaced
1.2 seconds apart. OpenAlex and Zenodo requests that are rate limited
or fail with a server error are retried once, as the forge requests are; a
network error is not retried.

The weights can be changed under `metric_weights.impact_metrics.citation.sub_metrics`
in the orchestrator config; the defaults above are in
[`citation.py`](../collectors/impact/citation.py). The Citation Score is also the
Impact dimension's score, since 4.1.1 is Impact's only collected section.

### 4.1.2 Field Research Impact
**Path:** `impact/field_research`
**Collector:** none; one row from [`citation.py`](../collectors/impact/citation.py)'s OpenAlex lookup

| Sub-metric | Status | Shows | Source |
|---|---|---|---|
| Comprehensive Institutional Tracking | ◐ unscored | how many institutions and countries the works citing the project come from, and the three institutions with the most citing works | OpenAlex: the works citing any of the project's DOIs or its papers titled "*name*: …" (the same set Formal Citations counts), grouped by their authors' institutions and countries |

A work counts for every institution and country of its authors, as OpenAlex
records them. Without an OpenAlex API key only the first 200 institutions come
back, so a larger set reads "200+". The row is a count of reach with no
threshold, so it carries no ✓ or ✗ and the section's score reads "Not
collected". With neither a DOI nor a titled paper OpenAlex has a work for, it
reads "Not measured"; a failed lookup reads "Unavailable this run". The report lists the ten
institutions with the most citing works, each linked to OpenAlex. Two more
OpenAlex requests per package with citing works.

AI-Enhanced Publication Analysis and Impact Narrative Extraction read "Not yet
implemented": they need LLM analysis of the citing literature. See "Remaining
work" in [METRICS_ROADMAP.md](METRICS_ROADMAP.md).

---

## 4.2 Ecosystem

### 4.2.1 Codes of Conduct, Governance, and Contributor Guidelines
**Path:** `ecosystem/governance`
**Collectors:** [`community_health.py`](../collectors/ecosystem/community_health.py),
[`chaoss_governance.py`](../collectors/ecosystem/chaoss_governance.py),
[`openssf_badge.py`](../collectors/ecosystem/openssf_badge.py),
[`openssf_scorecard.py`](../collectors/ecosystem/openssf_scorecard.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Enhanced Document Detection | ✅ | ≥2 of CoC / Governance / Contributing found | CODE_OF_CONDUCT / GOVERNANCE / CONTRIBUTING files (`.md`, `.markdown`, `.rst`, `.txt` or no extension) at the root, `.github/`, `docs/`, or deeper in the project's own top-level documentation tree (`docs/source/…`, `src/docs/…`); contributor guidelines may also be a README "Contributing" section that describes a process (fork/branch/pull request/issues/style/tests/review). Documents still missing are looked for in the owner's `governance` and `.github` repositories |
| Governance Keyword Analysis | ✅ | ≥2 of 4 concept groups (decision process, defined roles, membership lifecycle, conflict resolution) found in the text | read from the full governance/CoC/contributing documents |
| OpenSSF Badge Integration | ✅ | the OpenSSF Scorecard's overall score is ≥7/10; with no Scorecard, a Best Practices badge at 100% | When a Scorecard exists (`api.securityscorecards.dev`) the row is labelled *OpenSSF Scorecard* and lists each check scoring below 7/10. Without one, a `bestpractices.dev` badge entry is shown instead, labelled *OpenSSF Best Practices Badge*. An override keyed "OpenSSF Badge Integration" therefore applies only when neither exists. With neither a Scorecard nor a badge entry the row reads "No OpenSSF Scorecard found ✗"; only a failed lookup reads "Unavailable this run" |
| CHAOSS Governance Metrics | ✅ | weighted score ≥60/100 | [`chaoss_governance.py`](../collectors/ecosystem/chaoss_governance.py) — weighted 0–100 health score, with a per-category breakdown (popularity 15%, docs 20%, time-to-close 15%, issue age 10%, PR closure ratio 15%, release frequency 15%, issue inclusivity 10%). A category that couldn't be measured is dropped from both the score and its weight, not counted as 0 |
| Governance Effectiveness Assessment | ✅ | CODEOWNERS present (root, `docs/` or `.github/`) **and** the GOVERNANCE or CONTRIBUTING document changed within 1,095 days (3 years) | the Code of Conduct's age isn't considered |

> `community_health.py` is named for the report's older phrasing but is the
> **4.2.1** collector: it detects governance documents. It has nothing to do
> with 4.2.10.

**Document detection is case-insensitive.** GitHub's Contents API is
case-sensitive, so the old enumerated pattern list could only match spellings
somebody thought to write down. ADIOS2 names its guide `Contributing.md`, which
no list of upper/lower variants catches, and the file was invisible. The root,
`.github/` and `docs/` directories are now listed once and matched
case-insensitively — fewer requests as well as more hits.

### 4.2.2 Open-Source Licensing and FAIR Compliance
**Path:** `ecosystem/licensing`
**Collectors:** [`licensing.py`](../collectors/ecosystem/licensing.py) (Enhanced
License Detection, OSI License Validation),
[`fair_licensing.py`](../collectors/ecosystem/fair_licensing.py) (the other
three)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Enhanced License Detection | ✅ | a license is identified, from the API or the text fallback; a license the forge only calls "Other" isn't | the forge's license API and SPDX identifier (on GitLab, which gives no SPDX id, its license key). When it returns `NOASSERTION`, "Other" or nothing, falls back to the license named in the text (a bare "BSD License" refined by its clauses), then the license's standard clauses reproduced without a name, then a reviewed license (below), then the license declared in CITATION.cff |
| Automated FAIR4RS Assessment | ✅ | ≥3 of the 4 FAIR4RS principles satisfied: **Findable** (a DOI in CITATION.cff, or `.zenodo.json` / `zenodo.json`), **Accessible** (a license identified), **Interoperable** (a CITATION.cff exists, or `codemeta.json`), **Reusable** (a license identified **and** ≥1 release, or a version tag among the 20 most recent tags) | each principle is an AND/OR of independently-fetched signals; one that couldn't be fully checked (a gap on one signal, with the others not yet enough to decide it either way) is excluded rather than counted against the total |
| OSI License Validation | ✅ | the license is one of the 13 OSI-approved licenses the framework knows (`KNOWN_LICENSES` in [`licensing.py`](../collectors/ecosystem/licensing.py): MIT, Apache-2.0, GPL-2.0/3.0, LGPL-2.1/3.0, BSD-2/3-Clause, MPL-2.0, AGPL-3.0, Unlicense, ISC, HPND) | a reviewed license reads "No" ✗, any other license "Unknown" ✗; a family resolved from the text counts as approved |
| License Exception Handling | ✅ | a license family is identified — from the API, or recovered by the fallbacks above when the API can't name it | plus exception / extra-terms markers surfaced as detail (dual licensing means an explicit "dual-licensed" or "licensed under either …", not the GPL's "either version 3 of the License"). Markers are looked for outside the body of a standard licence the file reproduces (`TERMS AND CONDITIONS` … `END OF TERMS AND CONDITIONS`, MPL's sections), whose own wording says "additional terms"; multiple holders means 3 or more `Copyright <year>/(c)` notices other than the licence's own |
| FAIR Metadata Assessment | ✅ | ≥4 of 6 citation fields present (title, authors, version, license, repository-code, DOI) | CITATION.cff; without one, BibTeX entries in a root-level citation file (`CITATION.bib`, `CITATIONS.md`, …) or under the README's Citation / How to cite heading. BibTeX fields are scored here only — not in FAIR4RS, since a cited paper's DOI identifies the paper, not the software |

**GitHub returns `NOASSERTION` for any licence it cannot match verbatim.** HDF5's
LICENSE states plainly that the software "is covered by the 3-clause BSD
License", but the extra copyright notices stop the classifier recognising it — so
the framework reported HDF5 as licence "Other", category "Unknown", OSI
"unknown". It now resolves to BSD-3-Clause, Permissive, OSI-approved. (HDF5 is
also being fixed at source so GitHub classifies it directly; the fallback stays
for every other project with a modified licence.)

**Other licenses are accepted after review.** FAIR needs a clear license, not
an OSI-approved one. A license the steps above can't name, such as ReSolve's
from UT-Battelle and Battelle, counts as identified once its text is in
[`../config/reviewed_licenses.yaml`](../config/reviewed_licenses.yaml). So do
Darshan's (SPDX `mpich2`) and PnetCDF's (SPDX `NetCDF`), which are on the SPDX
list but not OSI-approved. None of these meets OSI License Validation. The whole
license file must match the reviewed text, apart from line wrapping, copyright
years, version number and any names the entry marks as variable, so added terms
need a new review. When the license file only points to another file, as
PnetCDF's `COPYING` does, that file is read instead.

### 4.2.3 Active Maintenance
**Path:** `ecosystem/active_maintenance`
**Collector:** [`active_maintenance.py`](../collectors/ecosystem/active_maintenance.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Commit Activity Pattern Analysis | ✅ | Active: >0 commits in the last 52 weeks, at least one in the last 6 months, and not archived (otherwise Sporadic, Inactive or Archived) | `/stats/participation`, 52-week series, on the most active branch: another branch with more than twice the default branch's commits in the year (gitflow's develop) is measured instead, from its commit history |
| Maintenance Mode Indicator Detection | ✅ | no warnings: not archived, no maintenance-mode keywords, pushed (any branch) within the last 365 days — the same test as 4.2.10's Maintenance Mode Detection | `archived` flag, description keywords, `pushed_at` |
| Activity Trend Monitoring | ✅ | last 13 weeks' commit volume is stable or increasing vs. the previous 13 | `/stats/participation` |
| Release Pattern Assessment | ✅ | ≥1 release in the last year | `/releases` (paged until a year back), plus version tags without a Release object (every tag from the last year). Each is dated by when the version came out: a Release object by the earlier of its publish date and its tagged commit's date (so a history back-filled as Release objects isn't counted as this year's), a tag by the annotated tag or its commit. Drafts, pre-releases, release candidates, alphas, betas, dated snapshots (`<name>-YYYY-MM-DD`, `vstable_YYYY_MM_DD`, a `.YYYYMMDD` build stamp, nightly) and post-release aliases (`1.0.1.post0`) are excluded from the count and the latest release |
| Multi-Channel Communication Activity | ✅ | ≥2 of: Discussions, wiki, GitHub Issues, mailing list, chat, forum, help-desk link in the README | Discussions flag; wiki only if it has pages (GitHub's `has_wiki` flag is on by default); issue tracker only if ≥5 issues or pull requests opened in the last year came from outside the maintainer group (same outsider test as 4.2.4's Community Participation; up to 500 of each scanned); links detected in the README, where a link counts only if its URL names the project (owner, repository or package name) or is a chat invite — a link to someone else's forum (mpi-forum.org, an openreview.net/forum citation) isn't the project's channel |
| Contributor Abandonment Forecasting | ✅ | departure rate ≤50% (unmeasurable if there's no prior-year contributor history to compare against; "Unavailable this run" when GitHub doesn't return the statistics) | contributors active in the prior 52 weeks who committed nothing in the last 52, from `/stats/contributors`; bots excluded |

### 4.2.4 Engagement
**Path:** `ecosystem/engagement`
**Collector:** [`engagement.py`](../collectors/ecosystem/engagement.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Response Time Tracking | ✅ | median time to first response < 168 hours (1 week) | `/issues`, time to the first comment by someone other than a bot or the issue's author |
| Issue Resolution Analysis | ✅ | median time to close < 720 hours (30 days), over up to 100 of the newest issues opened between a year ago and 30 days ago; still-open issues count as unresolved | search API, fixed cohort — not the recently-updated sample, which only sees recent closures of any age |
| Pull Request Flow Assessment | ✅ | merge rate > 50% | `/pulls`, median cycle time |
| Support Request Closure Analysis | ✅ | issues opened per issue closed between a year ago and 30 days ago < 2.0 | search API totals for that window (the report's "closed versus opened ... over time") |
| Engagement Quality Metrics | ✅ | median comments per issue ≥2 | discussion issues only: maintainer-filed issues with no comments are left out |
| Communication Pattern Analysis | ✅ | ≥70% of issues answered within a week | discussion issues only, as above |
| Community Participation Assessment | ✅ | ≥15% of issues and PRs opened from outside the maintainer group | discussion issues only, as above. The maintainer group is the owners, members and collaborators (`author_association`) plus the committers behind 80% of the commits, each with at least 2% of them (`/contributors`), since GitHub reports a private organization member as a mere CONTRIBUTOR to an unprivileged token; bots are never outsiders |

On GitLab, issue comments and project members can't be read without a token
(gitlab.com and gitlab.kitware.com answer 401). Response Time Tracking and
Communication Pattern Analysis then read "Unavailable this run", and so does
Community Participation Assessment, since GitLab marks maintainers by
project membership. Set the host's token under `api_credentials.gitlab` in
`config/orchestrator.yaml` to measure them.

**The issue sample was silently 4 items.** GitHub's `/issues` endpoint returns
pull requests too and offers no way to exclude them, so one page of 30 yielded
26 PRs and 4 real issues on HDF5 — every median in this section was computed
from those four. Pages of 100 are now pulled until 30 issues that aren't internal triage tickets are in hand (at most 4 pages).
Fixing it moved HDF5's median first response from 301 hours to 26, its median
close time from 1463 to 928, and its backlog ratio from 3.00 to 2.00.

**Consistency is measured absolutely, not as a p90/median ratio.** The ratio is
scale-sensitive: a project that usually replies within minutes scores
thousands-to-one the moment one issue waits a fortnight, which says more about
the arithmetic than the project. ADIOS2 measured 3846×. The share answered
within a week separates the portfolio meaningfully instead — HDF5 43%,
ADIOS2 53%, zfp 93%.

### 4.2.5 Outreach
**Path:** `ecosystem/outreach`
**Collector:** [`outreach.py`](../collectors/ecosystem/outreach.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| New Contributor Tracking | ✅ | >0 new contributors found | contributors whose all-time count is fully inside the last 365 days; not measurable (no mark) when many recent authors are missing from GitHub's contributor list, which links only the first 500 author emails, or when 1000 commits don't reach back a year |
| Contributor Retention Analysis | ✅ | ≥50% of new contributors made ≥2 commits | share of newcomers with ≥2 commits; no mark with fewer than 3 newcomers, or when newcomers aren't measurable |
| Contributor Lifecycle Mapping | ✅ | ≥3 repeat contributors (5+ commits) | one-time (1) / casual (2–4) / repeat (5+) buckets from `/contributors`; not measurable when that list is cut off |
| Contribution Type Diversity | 🔲 | — | non-code contributions aren't recorded in the repo |
| Good First Issue Effectiveness | ✅ | ≥1 **open** issue with a newcomer label | the repository's own labels matching good-first / newcomer / beginner / first-timer / starter / easy (e.g. `is:good-first-issue`, `difficulty: easy`); the common names if none match; search API counts. "help wanted" isn't a newcomer label and isn't counted |
| External Event Participation | 🔲 | — | needs conference programmes |
| Training Material Integration | 🔲 | — | needs course syllabi |
| Onboarding Infrastructure Assessment | ✅ | ≥3 of 4: Contributing guide, issue template, PR template, getting-started guide | Contributing guide and getting-started guide also found in the project's own docs tree, a top-level tutorial directory, or a README section (a Contributing section must describe a process) |

> "New" is inferred by comparing each author's all-time contribution count
> against their commits in the window, rather than walking the whole log to find
> each first commit. Cheap and accurate for normal repos. When the 10-page
> pagination cap ends the walk before a year is covered, the newcomer rows read
> "Not measurable" unless newcomers were already found.

### 4.2.6 Welcomeness
**Path:** `ecosystem/welcomeness`
**Collector:** [`welcomeness.py`](../collectors/ecosystem/welcomeness.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| CHAOSS Community Experience Metrics | 🔲 | — | — |
| Response Quality and Tone Analysis | 🔲 | — | needs NL analysis of conversations |
| Communication Sentiment Analysis | 🔲 | — | needs NL analysis of conversations |
| Contributor Journey Mapping | 🔲 | — | — |
| Language and Communication Review | 🔲 | — | needs NL analysis of documentation |
| Leadership Role Representation | 🔲 | — | needs maintainer demographics |
| Decision-Making Visibility | ✅ | ≥2 of: Discussions, wiki (with pages), Pages, a mailing list / forum / chat linked from the README, roadmap doc, meeting notes, decision records, governance doc | `has_discussions` / `has_wiki` / `has_pages`, README links, plus roadmap, meeting notes, decision records, governance doc |

### 4.2.7 Collaboration
**Path:** `ecosystem/collaboration`
**Collector:** [`collaboration.py`](../collectors/ecosystem/collaboration.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Advanced Dependency Analysis | ✅ | ≥2 distinct package ecosystems carrying the software | ecosyste.ms by repository URL; Spack via the orchestrator's Spack match; conda-forge looked up by name on anaconda.org, and PyPI by name on ecosyste.ms, each counted only when its metadata links back to the repository; a PyPI package is also counted when a `pyproject.toml` or `setup.py` in the project's own code declares its name (`bindings/python/pyproject.toml`), or the catalog names it as `pypi_package`. A lookup that gets no answer leaves the row unavailable rather than failed |
| Cross-project Reference Detection | ✅ (credit only) | ≥2 other projects referenced the 50 most recently updated issues and 50 most recently updated pull requests (GitLab: 25 of each) | GitHub `CrossReferencedEvent`s (one GraphQL query); GitLab "mentioned in issue" and "mentioned in merge request" system notes, one request per issue or merge request and one per referring project to tell a fork, which GitLab serves only with a token. Commit mentions aren't counted on either forge. Not counted, but listed in the report: forks of the project, the project's own organization (top-level owner), and packaging or link-list repositories (Spack, conda-forge feedstocks, NixOS, EasyBuild, MSYS2, Yggdrasil, EESSI, Homebrew and other distributions, `*-packages`, `awesome-*`). A count short of the threshold is shown unmarked and left out of the score: recent issues show only part of a project's use |
| Interoperability Assessment | 🔲 | — | needs domain-specific standards knowledge |
| Collaboration Network Analysis | ✅ | ≥10 dependent packages **or** ≥50 dependent repositories | registry dependents (ecosyste.ms, Spack, conda-forge), plus source-level dependents from the project's [dependency-audit](https://github.com/corsa-center/dependent-audit) graph in `corsa-center/project-dependent-tracking` (high/medium-confidence `DEPENDS_ON` edges from other organizations; vendored copies and mirrors excluded). The larger repository count stands. Without an audit graph, a registry shortfall is *not collected* — registries can't see code consumed from source — while a registry count that already clears the bar still passes |
| Standards Compliance Tracking | 🔲 | — | needs domain-specific standards knowledge |

Cross-project Reference Detection reads who links to the project's issues and
pull requests: another project doing so is usually reporting or tracking its
own use of the software (zfp's come from numcodecs, zarr, Blosc and
hdf5plugin; superlu_dist's from FEniCS, Palace and MOOSE). On the 2026-12-21
catalog, 22 of the 74 GitHub repositories reached two such projects. HDF5,
among the most used, had none in its sample: its references came from forks,
which is why a shortfall isn't scored as a miss.

Data comes from the free, unauthenticated **ecosyste.ms** APIs, looked up by
**repository URL** rather than by guessing a package name — HDF5's PyPI
presence is `h5py`, a different project entirely.

Spack is additionally looked up by name, because Spack recipes usually record
the project's own homepage as their repository URL rather than the GitHub repo.
HDF5's Spack entry points at `support.hdfgroup.org`, so the repository-URL
lookup alone misses the single most relevant package manager for this portfolio
— and with it HDF5's 161 Spack dependents. When the recipe goes by another
name, it is found through Spack's own index as the recipe whose homepage or
download URLs are this repository (SCOREC/core is `pumi`, UO-OACISS/tau2 is
`tau`); of several such recipes, the one most packages depend on. A fork is
not credited with its upstream's recipe.

When the collection run has Spack itself (the scheduled runs do), none of
that guessing is needed: the orchestrator has already matched each repository
to its recipe by running Spack (see `tools/spack_dependencies.py`), including
recipes a version fetches from a fork (SCOREC/omega_h is `omega-h`) and
recipes in a package repository a catalog entry names as `spack_repo`
(SCOREC's pcms and pumi-pic). A catalog entry can also name its recipe as
`spack_package`, for a repository several recipes build from; the name lookup
tries it first as well. That match is used here and for the E4S image
check in 4.3.5, with Spack's own dependent count; a repository Spack has no
recipe for isn't looked up at all. The name lookup above is the fallback for
runs without Spack.

Spack's own dependent count includes the packages that depend on a virtual
package the recipe provides. Spack recipes depend on `mpi`, not on a
particular MPI library, so an MPI implementation is credited with every
package that needs `mpi` (about 640 of them); without this it would be
credited only with the few recipes that name it outright. The
compiler-language virtuals (`c`, `cxx`, `fortran`) are not credited, since
needing a compiler isn't using the compiler that provides one. packages.spack.io
doesn't say which virtuals a recipe provides, so the name-lookup fallback
counts direct dependents only.

Duplicate entries for one package are collapsed keeping the highest count:
conda-forge and anaconda.org both index `hdf5`, and summing would double-count.

Either downstream signal meets the threshold on its own. A library can be
depended on by many packages (HDF5: 176 conda packages) or by many
repositories (zfp: 111 repos from
only 9 packages); both are real evidence of ecosystem integration.

### 4.2.8 Financial Sustainability
**Path:** `ecosystem/financial_sustainability`
**Collector:** [`funding.py`](../collectors/ecosystem/funding.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Enhanced Funding Documentation Analysis | ✅ | a funding file exists, **or** ≥1 award reference or funder acknowledgment found | FUNDING.yml / funding.json; award numbers in the README, root NOTICE/ACKNOWLEDGMENTS/FUNDING/COPYRIGHT/LICENSE/COPYING files, and the docs funding, acknowledgments and landing pages, in formats used by US (DOE, NNSA, NSF, NIH, DoD), EU/ERC, UKRI, DFG, ANR, NSERC, JSPS/JST, ARC, NSFC, SNSF and Wellcome awards, or given in context ("grant agreement No …", "project number …"); funders named in a funding sentence, a sentence naming a DOE funding program (SciDAC), or under an Acknowledgments/Funding heading (Markdown or reStructuredText) |
| Institutional Affiliation Tracking | ✅ | ≥3 distinct organizations found | `company` field of the top 25 contributors' GitHub profiles (bots and AI coding agents such as `claude` and Copilot left out), as it reads today: a contributor who has changed employers counts for the new one, and individual and institutional contributions aren't told apart. Not measured on GitLab, whose contributor list gives commit-author names rather than accounts: the row reads "Not measured" and is left out of the score |
| NIH R50 Award Tracking | 🔲 | — | NIH RePORTER API is public and unauthenticated — a Tier 2 win, not yet wired |
| Corporate Sponsorship Detection | ✅ | ≥1 declared funding platform, **or** the repository is organization-owned | platforms are FUNDING.yml's keys, or the channels a funding.json lists under `funding.channels`; organization-owned means a GitHub organization or a GitLab group |
| Funding Portfolio Analysis | ✅ | ≥2 distinct sources (funding platforms, award references, and acknowledged funders not already represented by an award) | |

> Contributor affiliations are folded onto a canonical key, so "The HDF Group",
> "HDFGroup" and "The HDFgroup" count as one organization. Without that the
> free-text `company` field inflates the diversity figure — HDF5 read as 5
> organizations instead of its actual 3.
> The field is also split on commas, semicolons and bars, a split-off
> corporate form ("Kitware, Inc.") or US state is dropped, "role @ Org"
> yields Org, and @-handles after a name (GitHub organizations the person
> belongs to) are ignored. Corporate suffixes and Lab/Laboratory are folded,
> and a short alias table merges acronyms and former names (ORNL, LLNL, LBNL,
> SNL, ANL, LANL, AWS/Amazon, Meta/Facebook …). Each person counts once per
> organization.

### 4.2.9 Institutional & Organizational Support
**Path:** `ecosystem/institutional_support`
**Collector:** [`funding.py`](../collectors/ecosystem/funding.py) — shares
4.2.8's contributor-affiliation pass rather than fetching it twice.

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| RSE Position Detection | 🔲 | — | needs LinkedIn / institutional directories |
| Institutional Support Tracking | ✅ | ≥3 distinct organizations found (same threshold and underlying data as 4.2.8's Institutional Affiliation Tracking) | distinct organizations backing the top contributors; not measured on GitLab, as for 4.2.8 |
| Career Development Indicators | 🔲 | — | not visible from the repository |
| NIH R50 Award Integration | 🔲 | — | NIH RePORTER, as for 4.2.8 |
| Institutional Policy Analysis | 🔲 | — | not visible from the repository |

### 4.2.10 Project Longevity and Community Health
**Path:** `ecosystem/project_longevity`
**Collector:** none of its own — derived in the dashboard formatter
([`formatters/dashboard/ecosystem.py`](../formatters/dashboard/ecosystem.py)) from data `active_maintenance.py`
already fetched for 4.2.3. Costs **zero additional API calls**.

| Sub-metric | Status | Meets threshold when | Derivation |
|---|---|---|---|
| Comprehensive Activity Analysis | ✅ | ≥2 of 3 dimensions active: >0 commits in 52w, ≥1 release/yr, active in ≥26 of the last 52 weeks | commits, releases and sustained activity |
| Contributor Viability Assessment | ✅ | bus factor ≥3 (4.3.6's Knowledge Distribution Analysis shows the same number unscored, so it is scored once; 4.2.3 shows it unscored) | |
| Maintenance Mode Detection | ✅ | no warnings: not archived, no maintenance-mode keywords, pushed within the last 365 days | archived flag, description keywords, days since last push |
| Community Health Trends | ✅ | last 13 weeks' commit volume is stable or increasing vs. the previous 13 (the same trend as 4.2.3's Activity Trend Monitoring; inactive when both are zero) | |
| Project Lifecycle Assessment | ✅ | lifecycle stage is Growing (2–5 yrs) or Mature (≥5 yrs with a release or commit in the last year) — Emerging, Dormant (under 5 yrs, no release in the year and no commit in 6 months), Legacy and Retired don't meet it | project age (longer of first-commit and repo-creation dates) × current release activity |

On GitLab the weekly commit counts are built by paging the last two years of
commits (about 140 requests on the busiest project); if paging stops short of the year the
counts read "at least". GitLab's contributors endpoint tallies only the newest
2,000 non-merge commits, so on a busy project the contributor count, bus
factor and top-contributor share cover months, not the whole history; the
rows then say "in the latest 2,000 commits".

**Project age reports both dates**, because for a migrated project they differ
by decades and neither alone is honest:

- **First commit** — the age of the code history. Found via the `rel="last"`
  Link header on `/commits?per_page=1`, so it costs two requests regardless of
  history size. GitLab sends no such header and ignores `sort=asc`, so there
  the date is found by bisecting `until=` (about 16 one-commit requests).
  Reset by a history rewrite.
- **Repository creation** — `created_at` on GitHub or GitLab. Understates any
  project that moved to its current host from another VCS or forge.

Lifecycle staging uses the longer of the two. HDF5 renders as
`first commit 1997-07-30 (29.1 yrs); repository created 2020-04-24 (6.3 yrs)`
— a 23-year gap. A repo created empty has its first commit land *after*
creation (zfp, by one day), so the repo date is sometimes the longer span.

---

## 4.3 Quality

### 4.3.1 Reliability and Robustness
**Path:** `quality/reliability`
**Collectors:** [`test_coverage.py`](../collectors/quality/test_coverage.py),
[`static_analysis.py`](../collectors/quality/static_analysis.py),
[`reliability.py`](../collectors/quality/reliability.py)

**Defects are counted by GitHub issue *type* first, then by label.** Issue types
are a native field, separate from labels, and are what several of these projects
use — HDF5 carries no `bug` label at all but has 479 Bug-typed issues, so a
label-only query reported it as unmeasurable. A project that records defects
neither way is reported as unmeasurable rather than scored 0-vs-0 "stable",
which would falsely claim the threshold was met. ADIOS2 is genuinely in that
position: its last `bug`-labelled issue was October 2024.

**Hardening flags are looked for beyond the root build file.** Large projects
keep them elsewhere — HDF5's sanitizer setup lives in
`config/sanitizer/sanitizers.cmake` — so the conventional CMake config
directories are listed and any file whose name suggests flags is read, alongside
the CI workflow definitions.

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Advanced Static Analysis | ✅ | ≥1 defect-finding tool found (Sonar, Coverity, cppcheck, Semgrep, clang-tidy, scan-build, Flawfinder, sanitizers; mypy, Pyright, Bandit for Python; hosted services CodeFactor, Codacy, SonarCloud, DeepSource, Coverity Scan) | configs and analysis workflows, plus a README badge for this repository for hosted services, which leave no config file; style linters (ruff, black, flake8) deliberately not counted |
| Enhanced Security Analysis | ✅ | CodeQL runs, from a workflow file or GitHub's default setup (enabled in repository settings, no file in the tree); on GitLab, the SAST template is included in `.gitlab-ci.yml` | workflow files; Actions workflows list for default setup |
| CERT Guidelines Compliance | ✅ | ≥1 hardening indicator found (warnings-as-errors, fortify source, stack protector, sanitizers, explicit CERT/MISRA reference) | hardening flags, sanitizers and explicit CERT/MISRA references; commented-out lines (`#`, `dnl`) and options set to OFF don't count as settings. Not applicable (excluded, not failed) when none are found, the primary language is one CERT has no standard for (Python, R, Julia, JavaScript/TypeScript, MATLAB, notebooks), and C/C++ is under 25% of the code in the forge's language breakdown (notebooks left out of the total) |
| Test Coverage Excellence | ✅ | ≥80% line coverage | Codecov v2 public API. With no Codecov project, "Unavailable" (unscored) rather than failed: coverage measured offline or kept private can't be told apart from none. The row says when CI shows coverage being measured (`--coverage`, gcovr/lcov, pytest-cov, Coveralls, a Coverage build) |
| Reliability Trend Analysis | ✅ | defect volume over the last 52 weeks is not significantly higher than the prior 52 weeks: over 1.25× **and** a one-sided binomial p < 0.05 counts as increasing; a rise within normal variation counts as stable. Unmeasurable below 5 total defects across both windows | defect reports over two 52-week windows; an issue with a Bug/Defect type or a defect label (the repository's own, else common spellings including scoped `type::bug`) counts once. Only GitHub-filed reports are visible; defects reported by email or mailing list aren't |

Codecov's `api.codecov.io/api/v2/{provider}/{owner}/repos/{repo}/` (`github`
or `gitlab`) is public and unauthenticated for public repos. Repos with no active Codecov integration
render "Unavailable" rather than a number or a fail. Coveralls was evaluated
and rejected — its public JSON endpoint returns HTTP 403 to non-browser clients.

### 4.3.2 Development Practices
**Path:** `quality/development_practices`
**Collectors:** [`ci_cd.py`](../collectors/quality/development_practices/ci_cd.py),
[`dev_tooling.py`](../collectors/quality/development_practices/dev_tooling.py),
[`openssf_badge.py`](../collectors/ecosystem/openssf_badge.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| CI/CD Effectiveness Assessment | ✅ | ≥1 of 6 checks met: average workflow run under 1 hour; workflow success rate over 60%; ≥1 deployment a year (dropped from the count when the repository records no deployments); ≥1 release a year; average failed run under 1 hour; average PR cycle time under 168 hours. Scores 0 when the repository has no CI configuration (`.github/workflows/*.yml`, or `.gitlab-ci.yml` on GitLab) | workflow runs, deployments, releases and pull requests from the forge API. Run time and time to failure are measured on the default branch, or on every branch when the default branch has no runs |
| Testing Framework Excellence | ✅ | ≥2 of 4: test directory (at the root, or the shallowest `test/`/`tests/`/`testing/`/`unit_test(s)/` outside vendored and hidden trees), build-system test target (CTest config or `enable_testing`, an automake `TESTS`/`check-local` target, an fpm project with `test/`, or CI running `ctest` / `make check|test` / `fpm test`), pytest (config, `conftest.py`, or CI running pytest), unit-test framework | CI YAML comments are ignored |
| Code Review Quality Analysis | ✅ | ≥70% of the merged PRs among the 50 most recently updated closed PRs had ≥1 review | PRs whose review lookup failed are left out; no merged PRs leaves the row unmarked |
| Development Tool Integration | ✅ | ≥2 of 4: pre-commit hooks, formatter config, linter config, Dependabot/Renovate config | pre-commit hooks also as a committed git hook (`githooks/pre-commit`, `.husky/pre-commit`); formatter (clang-format, cmake-format, gersemi, fprettify, yapf, prettier, rustfmt, JuliaFormatter, astyle, uncrustify) and linter (clang-tidy, flake8, pylint, ruff, mypy, eslint, lintr, cpplint, cppcheck) configs anywhere outside vendored code, or as `[tool.*]` / `[flake8]` sections in pyproject.toml, setup.cfg or tox.ini |
| Community Contribution Facilitation | ✅ | OpenSSF Best Practices badge progress = 100% (the *passing* level) | proxy — the report's own metric needs data this framework doesn't have another source for. A badge registered at 0% gets the repository scan for its criteria, like no badge |

### 4.3.3 Reproducibility
**Path:** `quality/reproducibility`
**Collector:** [`reproducibility.py`](../collectors/quality/reproducibility.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| FAIR4RS Compliance Assessment | ✅ | any of CITATION.cff, codemeta.json, `.zenodo.json` found | |
| Containerization Excellence | ✅ | any of Dockerfile, Containerfile, docker-compose file, Singularity/Apptainer definition found; failing those, a published image the README tells users to pull or run (`docker pull ghcr.io/…`), or the project's Spack recipe in the E4S container image environment (the same E4S rule as 4.3.5 Container Availability) | |
| Version Control Best Practices | ✅ | ≥1 of the 5 newest releases follows a recognized versioning scheme: semantic versioning, calendar versioning (YY.MM), plain major.minor, or a compact date | `/releases` plus dated version tags that have no release object (as in 4.2.3), newest first; with neither, the first tags `/tags` lists. A project-name prefix is stripped and `-`/`_` read as dots |
| Environment Management | ✅ | any root lockfile found (`poetry.lock`, `Pipfile.lock`, `uv.lock`, `pdm.lock`, `conda-lock.yml`, `pixi.lock`, `package-lock.json`, `yarn.lock`, `Gemfile.lock`, `Cargo.lock`, `go.sum`, Julia `Manifest.toml`, `renv.lock`, or a `requirements.txt` in which every requirement is pinned with `==` — the same list 4.3.8 reads), a root manifest that constrains dependency versions (`pyproject.toml` dependencies, `fpm.toml` tag/rev, Julia `[compat]`), Dependabot configured for the software's own packages (not only CI actions), **or** an environment specification (Spack `spack.yaml`/`spack.lock` or an in-repo Spack recipe, conda `environment*.yml`, Nix, pixi, `.devcontainer`, uberenv config) | the report's "dependency management practices, environment specification completeness" |
| Reproducibility Documentation | ✅ | any of an install/build guide, release notes, or environment spec (`environment.yml`, `spack.yaml`, devcontainer) found | |

Each row is a plain pass or fail, and passes on any one of its alternatives.
The collector's percentage for the Quality dimension score is the share of
the five rows that pass, so it always agrees with the section's "Score: x/5";
a row that couldn't be measured (its files couldn't be read) is left out
rather than counted as 0.

### 4.3.4 Usability
**Path:** `quality/usability`
**Collectors:** [`usability.py`](../collectors/quality/usability.py),
[`collaboration.py`](../collectors/ecosystem/collaboration.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| User Experience Assessment | 🔲 | — | the report specifies the UEQ instrument, which needs a survey |
| Documentation Completeness Analysis | ✅ | README covers ≥3 of 4 core sections (installation / usage / examples / support); or, with ≥1 section, a `docs/` tree **and** a published site | README headings, and link text that starts with a section keyword ("Getting Started…", "Contact Us"); examples also covered by `examples/`, `demos/` or `tutorials/` directories anywhere outside vendored code (`solver/Examples/`); `docs/`, `doc/`, `documentation/` or `doxygen/` tree, published site |
| Accessibility Feature Detection | 🔲 | — | — |
| Installation Success Tracking | ✅ | ≥1 package manager with a documented install command | from 4.2.7's registry data |
| Usage Analytics Integration | 🔲 | — | — |

README sections are matched against **heading text only**, so "you can install
it somehow" in a paragraph doesn't count as an installation section.

A thin README still meets the threshold when it is backed by both a `docs/` tree and a
published site — HDF5's README covers 2 of 4 sections but its real
documentation lives elsewhere.

Installation Success reuses the 4.2.7 registry lookup rather than querying
ecosyste.ms a second time for the same answer.

### 4.3.5 Accessibility
**Path:** `quality/accessibility`
**Collectors:** [`accessibility.py`](../collectors/quality/accessibility.py),
[`deployment_environments.py`](../collectors/quality/deployment_environments.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Portable Build System Detection | ✅ | any of CMake, Spack recipe, Conda recipe, Autoconf, Makefile found at the root, or a CMakeLists.txt / configure.ac one directory down, or a Spack recipe or environment anywhere; failing those, Meson, the Fortran Package Manager, a configure script, a root install script, or a pip-installable Python package (`setup.py`, or `pyproject.toml` with `[project]`/`[build-system]`) | docs, test, example and template directories are ignored; one directory down, the directory the repository is named for (`tool/` in tool-project) or `src/` is named first |
| Container Availability Assessment | ✅ | any of Dockerfile, Singularity/Apptainer definition found, **or** the project's Spack recipe is in the E4S container image environment | E4S builds its Docker/Singularity images (ecpe4s/e4s-cpu) from `environments/x86_64/gnu/cpu/spack.yaml` in E4S-Project/e4s; the recipe is found as for Collaboration (repository name, or the recipe whose URLs are this repository). 4.3.3 Containerization credits the same image. |
| Architecture Compatibility Analysis | ✅ | ≥1 non-x86 CPU architecture (ARM64, POWER, RISC-V, s390x) or GPU accelerator target (CUDA, ROCm/HIP, SYCL) in CI, in the root build configuration, or in recent release binaries — x86-64 alone doesn't count; not applicable (no mark) to a project with no compiled code (only Python, Julia, R or JavaScript sources), which no CPU architecture limits | GitHub workflows plus GitLab CI config kept in the repo (`.gitlab-ci.yml`, `.gitlab/`), comments stripped; Apple Silicon macOS runners (`macos-14`+, `macos-latest`) count as ARM64; GPU targets from build configuration only (Spack variants, CMake options, GPU arch targets, vendor images, `nvcc`/`hipcc`, GPU model names in runner labels, Kokkos architecture names), and from the root `CMakeLists.txt` / `configure.ac` (a CUDA, HIP/ROCm or SYCL `option()`, `enable_language`, `find_package` or `--with`/`--enable` flag); CPU architectures from the asset names of the 5 newest releases (`darwin24-arm64.dmg`) |
| Platform Documentation Evaluation | ✅ | ≥2 platform families named in the README | also the two shallowest install guides and the two shallowest getting-started / platform-requirements pages; a mention in a fenced code block, or after a negation in its sentence ("not evaluated on Windows"), doesn't count |
| Deployment Environment Testing | ✅ | ≥2 distinct OS families across CI runner labels (GitHub-hosted labels, and the OS labels of self-hosted runners, in `runs-on` or a matrix), ignoring YAML comments, `run:`/`script:` step bodies and `runs-on` expression branches for a matrix value no entry has; up to 100 workflow files are read; no mark when it falls short and some CI runs on runners whose OS the configuration doesn't state (hardware-labelled self-hosted runners, a matrix variable with no standard labels in the file, GitLab CI, Jenkins, Travis, Azure, CircleCI, Buildkite) | [`deployment_environments.py`](../collectors/quality/deployment_environments.py) |

`accessibility.py`'s percentage for the Quality dimension score is the two
rows it fills (Portable Build System, Container Availability), each passing
on any one alternative, so it agrees with those rows;
`deployment_environments.py`'s is the other three. The section's Score line
counts only rows with a mark, so a row that doesn't apply or couldn't be
measured isn't a fail.

### 4.3.6 Maintainability and Understandability
**Path:** `quality/maintainability`
**Collector:** [`maintainability.py`](../collectors/quality/maintainability.py),
plus the bus factor reused from `active_maintenance.py`.

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| Advanced Complexity Analysis | ✅ | <5% of source files over 100 KB, **and** directory depth ≤10 | source-file size distribution; depth over non-test source files, so test-data fixtures don't set it. GitLab's tree listing has no file sizes, so on GitLab the row shows the file count and depth, says sizes were not collected, and is not scored |
| Code Quality Assessment | ✅ | test-file-to-source-file ratio ≥0.20 | tests by directory or file name with test(s) as a word, splitting on `_`, `-`, `.` and camelCase (`tests/`, `testing/`, `unit_test/`, `FortranTests/`; `test_io.py`, `io_test.c`, `testParser.cpp`, `Map_UnitTests.cpp`); a name merely ending in "test" (`coretest_main.cpp`) counts only beside a file already counted |
| Documentation Quality Evaluation | ✅ | a doc generator (Doxygen / Sphinx / MkDocs) is configured, **or** doc-file-to-source-file ratio ≥5% | |
| Knowledge Distribution Analysis | ◐ unscored | the bus factor, shown for information: 4.2.10's Contributor Viability Assessment scores the same number (≥3), so it counts once (#166) | top-contributor share shown as context |
| Refactoring and Evolution Tracking | ✅ | ≥2% of a 300-commit sample are refactor-intent commits | |

The whole section comes from the recursive git tree, the language breakdown,
and three pages of recent commit messages (300 commits).

**Complexity is a structural proxy, not static analysis.** The report asks for
tools that measure computational complexity; that needs the source checked out.
What this reports is file size and nesting, and says so in the rendered row.

**Two counting rules that materially change the numbers.** Files under a `docs/`
tree only count as documentation if they are prose — HDF5's docs tree holds 165
`.gif`, 82 `.png` and 33 `.c` files, which had doubled its documentation figure.
And `.txt` counts only at the repo root or under a doc directory, since deeper in
the tree it is almost always test fixtures.

**Churn is measured from commit subjects, not `/stats/code_frequency`.** That
endpoint returns HTTP 422 for any repository over 10,000 commits, which rules out
most of this portfolio — HDF5 alone has ~24,500. Sampling 300 commits rather than
100 matters too: at 100, each commit is worth a full percentage point and a 2%
threshold is indistinguishable from noise.

### 4.3.7 Performance and Efficiency
**Path:** `quality/performance`
**Collector:** none; two rows from the Spack data
[`../collectors/dependencies.py`](../collectors/dependencies.py) already
gathers ([`../formatters/dashboard/quality.py`](../formatters/dashboard/quality.py))

| Sub-metric | Status | Shows | Source |
|---|---|---|---|
| Scalability Assessment | ◐ unscored | whether the package uses MPI or another runtime for running across nodes (GASNet, UPC++, Charm++), and whether the recipe requires it or uses it only when built with a variant (`+mpi`) or for some versions; an MPI implementation or such a runtime itself says so | the package's Spack recipe dependencies |
| Performance Portability Assessment | ◐ unscored | the GPU backends (NVIDIA CUDA, AMD ROCm/HIP, Intel SYCL/oneAPI) and programming models (Kokkos, RAJA, OpenMP) the package can be built with | the package's Spack recipe: dependency names (`cuda`; `hip`, `hsa-rocr-dev`, `llvm-amdgpu` and the `roc*`/`hip*` libraries; `oneapi-level-zero`; `kokkos`, `raja`, `llvm-openmp`) and the variants in their conditions (`+cuda`, `+rocm`, `+hip`, `+sycl`, `+kokkos`, `+raja`, `+openmp`; never a `~` variant) |

Both rows show capability, not measured scaling or performance, so they carry
no ✓ or ✗ and the section's score reads "Not collected". A recipe without an
MPI-like dependency doesn't rule out scaling by other means (threads, GPUs, a
runtime the recipe doesn't name). A recipe without a GPU backend may still run
on CPUs other than x86-64; the CPU architectures CI tests are under 4.3.5
Architecture Compatibility Analysis. A package with no Spack recipe reads "Not
measured"; when the Spack lookup was a gap, the section is left out for the
run. The recipe data records one condition per dependency: a recipe that
declares `mpi` under several conditions shows one of them. A backend Spack
builds without a dependency or variant (LLVM's AMD GPU target, say) isn't seen.

A project with a scaling or performance study can show it in place of either
row by overriding it in its package config ([PACKAGE_CONFIG.md](PACKAGE_CONFIG.md)).

The other eight (Performance Benchmarking Integration · Environmental Impact
Assessment · Resource Utilization Analysis · Optimization Practice Evaluation
· Memory Efficiency Analysis · I/O Performance Profiling · Algorithmic
Complexity Assessment · Power Measurement Integration) read "Not yet
implemented". They require running
benchmarks on target hardware, profiling (Valgrind/Darshan/RAPL/NVML), or
domain expertise to interpret.

### 4.3.8 Software Supply Chain Integrity
**Path:** `quality/supply_chain`
**Collector:** [`supply_chain.py`](../collectors/quality/supply_chain.py)

| Sub-metric | Status | Meets threshold when | Source |
|---|---|---|---|
| SBOM Detection | ✅ | an SPDX/CycloneDX-named file found at the repo root, or among the last 5 releases' assets, or a GitHub workflow that publishes one with the images it pushes | filename matching — no SBOM content is parsed or validated; workflows: `docker/build-push-action` with `push` and `sbom` on, or `actions/attest-sbom` |
| Build Provenance | ✅ | a SLSA/in-toto/Sigstore attestation among the last 5 releases' assets (named for it, or `<asset>.jsonl` beside the asset it attests), or a GitHub workflow that publishes one with the images it pushes | filename matching; workflows: `docker/build-push-action` with `push` and `provenance` on, or `actions/attest-build-provenance` |
| Dependency Vulnerability Posture | ✅ | no pinned dependency in a root lockfile has a known OSV.dev vulnerability. With no lockfile, or none with a dependency this can check, the row says so with no mark and is left out of the score | [OSV.dev](https://osv.dev) batch query API — free, unauthenticated, no Dependabot alert access needed on the target repo |
| Dependency Freshness | 🔲 | — | needs a machine-readable dependency manifest with enough history to compute a lag, not just pinned versions |

The score counts SBOM Detection, Build Provenance and Dependency
Vulnerability Posture, each when it was measured (a project without a
lockfile isn't scored on vulnerabilities); Dependency Freshness isn't
collected and is left out rather than scored as a failure (§3.5). When the
project has an OpenSSF Best Practices badge or a Scorecard, its level is shown
as an unscored context line, since this section explicitly "does not restate
practices already assessed by the OpenSSF Best Practices Badge."

SBOM/Build Provenance remain file-presence and filename matching against a
small hint list (`sbom`, `spdx`, `cyclonedx`, `intoto`, `slsa`, `.sigstore`,
…) — no SBOM/attestation content is parsed or validated against the
SPDX/CycloneDX/SLSA specs.

**Dependency Vulnerability Posture's coverage is real but narrow.** It
looks for the same root lockfiles as 4.3.3 Environment Management
(`LOCKFILES` in `collectors/common.py`) and parses these, all at the
repository root (plus `requirements/requirements.txt`), all resolved
against `RepoTree`: `pixi.lock` (its PyPI packages; OSV has no conda
ecosystem), `Gemfile.lock` (RubyGems), `package-lock.json` (npm), `requirements.txt` and `Pipfile.lock` (PyPI, only exact
`==` pins — OSV.dev's query API takes a single version, not a range, so
`numpy>=1.20` names a real dependency the check can't evaluate; `Pipfile.lock`
is checked in both its `default` and `develop` sections, since a dev/test-only
dependency still runs somewhere, if only in CI), `uv.lock` (PyPI, packages
sourced from a plain registry), `poetry.lock` (PyPI, everything except a
recorded git/url/directory/file source), `Cargo.lock` (crates.io, only
`registry+`-sourced packages), and `go.sum` (Go — the module path doubles as
the OSV package name, since Go's module system is itself the registry). A
repo with more than one is fully supported — findings are merged into a
single query. Nested lockfiles anywhere other than the root
(`docs/requirements.txt`, a sub-package's own `poetry.lock`, CI-tooling pins)
are deliberately not matched, since a stale doc-theme or sub-tool pin isn't a
supply-chain finding the way a stale runtime dependency is. `yarn.lock`,
`pdm.lock`, `conda-lock.yml`, `Manifest.toml` and `renv.lock` are recognized
but not parsed yet; a project with only those gets "Not measured", naming the file.

Of the 71 tracked repositories, 9 pin `requirements.txt` at the repository
root and 1 has a root-level `uv.lock` — this check found two real, currently
unpatched vulnerabilities during development: a **CRITICAL**
remote-code-execution in `torch==2.2.0+cu118`
([GHSA-53q9-r3pm-6pq6](https://github.com/advisories/GHSA-53q9-r3pm-6pq6))
pinned via `requirements.txt`, and 3 vulnerable packages (`pillow`,
`setuptools`, `torch`) pinned via `uv.lock`. No portfolio repository
currently has a root-level `Cargo.lock`, `poetry.lock`, `go.sum`, or
`Pipfile.lock` — all four parsers are verified against real, unmodified
files from other projects (`python-poetry/poetry`'s own `poetry.lock`, 69
packages; a Rust tool bundled in `StanfordLegion/legion`'s `Cargo.lock`, 659
packages; `gin-gonic/gin`'s `go.sum`, 20 modules; `pypa/pipenv`'s own
`Pipfile.lock`, 110 packages across both sections) rather than synthetic
fixtures, so the capability is ready the moment a tracked project adopts any
of these formats at its root.

### 4.1.1 / 4.2.7 additions: downloads and reverse dependencies

Two more automated signals ride on data `collaboration.py` (4.2.7) already
fetches from ecosyste.ms and are surfaced in the 4.1.1 Citation and Adoption
section as unweighted evidence, the same way GitHub stars/forks already are:

- **Reverse-Dependency Analysis** — the same `dependent_packages` /
  `dependent_repos` counts 4.2.7 scores against, rendered under 4.1.1 too
  (the largest count across registries, not a sum). The package count is the
  Citation Score's Dependent Packages input; the repository count is shown
  only when above zero.
- **Package-Manager Downloads** — `downloads` / `downloads_period`
  per registry, shown when the total is above zero. Not scored: `downloads_period` differs by registry ("total"
  for conda, "last-month" for PyPI), so raw totals aren't comparable across
  ecosystems and the report's own 4.1.1 Considerations says as much.

---

## Scoring

Four levels, each computed differently:

- **Section score** (`Score: X/Y` on the dashboard): X is the rows marked ✓
  and Y the rows marked ✓ or ✗. Rows that read "Not yet implemented",
  "Unavailable this run", "Not applicable" or a sample too thin to judge are
  neither, so they are left out of Y. With no marked rows the score reads
  "Not collected". Section scores are for display; they don't feed the
  dimension score.
- **Dimension score** (0–100): the average of the dimension's enabled
  sub-collectors' own percentages (test_coverage contributes its coverage
  %, for example). A sub-collector that failed, returned nothing, or is
  turned off is left out of the average.
- **Impact**: the Citation Score (see 4.1.1), its only collected section.
- **Overall score**: the weighted sum of the three dimension scores, rounded,
  using the weights in [`../config/orchestrator.yaml`](../config/orchestrator.yaml):

```yaml
metric_weights:
  impact: 0.33
  ecosystem: 0.34
  quality: 0.33
```

The weights aren't renormalized: a dimension turned off under `collectors:`
scores 0 and still carries its weight. 4.1.2 and 4.3.7 play no part in any
score.

The same holds one level up: a dimension with no scored collector (turned
off, failed, or every collector gapped) is left out of the overall score, and
the remaining weights are rescaled to sum to 1. A package with no dimension
scored has no overall score (`null`) and is left out of the summary's
averages and score bands.

---

## Configuration

Collectors are toggled per **dimension** in
[`../config/orchestrator.yaml`](../config/orchestrator.yaml):

```yaml
collectors:
  impact: true          # 4.1
  ecosystem: true        # 4.2
  quality: true         # 4.3
```

Individual sub-collectors are toggled within a dimension:

```yaml
ecosystem_collectors:
  community_health: true    # 4.2.1 governance docs
  chaoss_activity: true     # 4.2.1 CHAOSS Governance Metrics
  openssf_scorecard: true   # 4.2.1 OpenSSF Scorecard
  openssf_badge: true       # 4.2.1 + 4.3.2
  licensing: true           # 4.2.2
  fair_licensing: true      # 4.2.2 FAIR4RS, licence exceptions, metadata
  active_maintenance: true  # 4.2.3, and 4.2.10 + 4.3.6 derive from it
  engagement: true          # 4.2.4
  outreach: true            # 4.2.5
  welcomeness: true         # 4.2.6
  collaboration: true       # 4.2.7 + 4.3.4 install paths
  funding: true             # 4.2.8 + 4.2.9

quality_collectors:
  test_coverage: true       # 4.3.1
  static_analysis: true     # 4.3.1
  reliability: true         # 4.3.1 static analysis tools, hardening, defect trend
  ci_cd: true               # 4.3.2
  dev_tooling: true         # 4.3.2
  reproducibility: true     # 4.3.3
  usability: true           # 4.3.4
  maintainability: true     # 4.3.6
  accessibility: true       # 4.3.5
  deployment_environments: true  # 4.3.5
  supply_chain: true        # 4.3.8
```

Within `ecosystem_collectors` and `quality_collectors`, omitted keys default
to `true`, so deleting either block runs all of its sub-collectors. Under
`collectors:` it's the reverse: a dimension that isn't listed is off. Disabling
a sub-collector skips its API calls and drops it from the dimension average
rather than scoring it zero; the sections it feeds render "Unavailable this run".
Turning off `active_maintenance` also empties 4.2.10, which is derived from
it, and 4.3.6's Knowledge Distribution Analysis row reads "Unavailable this run".

Every "Meets threshold when" value above comes from
[`../config/thresholds.yaml`](../config/thresholds.yaml). A deployment can
change one under `thresholds:` in its orchestrator config; unknown keys are
rejected when the run starts.

Each package's catalog entry in the
[metrics_packages](https://github.com/corsa-center/metrics_packages) repository
(`package_config/*.yaml`) can narrow these toggles with its own `collectors:`
block -- it can turn a sub-collector off, never back on -- and can declare
`overrides:` for sub-metrics that are genuinely N/A; override keys are the exact
sub-metric labels from this catalog. See [PACKAGE_CONFIG.md](PACKAGE_CONFIG.md).

The same entry can list `related_repositories:` (`owner/repo` entries) for a
project whose work is split across repositories. Contributor Abandonment
Forecasting then merges contributor activity across all of them, so work moving
to a companion repository isn't read as contributors leaving (Spack moved its
package recipes to `spack/spack-packages`).

---

## API sources

| Service | Auth | Used for |
|---|---|---|
| GitHub REST and GraphQL APIs | token | GitHub-hosted packages, most sections; the package catalog itself |
| GitLab REST API | optional token per host | GitLab-hosted packages, most sections |
| Semantic Scholar | optional key | 4.1.1 citations |
| OpenAlex | optional key (free; recommended) | 4.1.1 citations and mentions, 4.1.2 institutions |
| Zenodo | none (optional token) | 4.1.1 DOI resolutions |
| DataCite | none | 4.1.1 Software DOI |
| Software Heritage | none | 4.1.1 Software Heritage Archive |
| OpenSSF Scorecard | none | 4.2.1, and the 4.3.8 context line |
| OpenSSF Best Practices | none | 4.2.1, 4.3.2, and the 4.3.8 context line |
| Codecov v2 | none | 4.3.1 test coverage |
| OSV.dev | none | 4.3.8 Dependency Vulnerability Posture |
| ecosyste.ms packages, anaconda.org, packages.spack.io | none | 4.2.7, 4.1.1 reverse dependencies and downloads, 4.3.4 install paths |
| raw.githubusercontent.com | none | E4S's `spack.yaml` (4.3.5 Container Availability); corsa-center/project-dependent-tracking (4.2.7) |
| CDash GraphQL | none | the dashboard's clang-tidy link (`clang_tidy_metrics` metadata), not a row |
| Spack (`spack python`, run locally) | — | Spack recipe matching, and the dashboard's dependency pages |

---

## Contact

- CORSA Dashboard: info@corsa.center
- Issues: [corsa-center/metrics](https://github.com/corsa-center/metrics/issues)
