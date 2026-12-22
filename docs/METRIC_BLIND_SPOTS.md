# Metric Blind Spots and Remediation Plan

False-negative analysis of the metrics framework, measured against the real file
trees of the tracked portfolio, plus the plan to close what it found.

Seven false-negative reports arrived from AMReX on 2026-09-21
([#48](https://github.com/corsa-center/metrics/issues/48)–[#54](https://github.com/corsa-center/metrics/issues/54)).
They are not seven bugs. They are six recurring defect classes, and the same
code paths are already mis-scoring most of the portfolio.

> [!IMPORTANT]
> Every one of these defects is the same: **the framework asks "is the
> file at this exact path?" when it should ask "what is actually here?"** A
> literal path list can only match spellings somebody thought to write down, and
> there are ~112 such literals across 14 collectors.
>
> One collector already does it right. [`maintainability.py`](../collectors/quality/maintainability.py)
> pulls the recursive git tree once and counts what it finds — it cannot suffer
> F1, F2 or F3, at a cost of one API call. That is the fix, and it is
> architectural, not a longer list of strings.

---

## How this was measured

A probe fetched the recursive git tree, default branch and release tags for
every repository in the production catalog
(`{dashboard}/explore/github-data/intReposInfo.json`), then ran every
path- and format-matching heuristic in the collectors against what is actually
in those repositories.

| | |
|---|---|
| Repositories in catalog | 71 |
| Successfully probed | 65 |
| Excluded — LLNL org blocks classic PATs >30 days | `llnl/libROM`, `llnl/pylibROM`, `llnl/sundials`, `llnl/zfp` |
| Excluded — URL returns HTTP 404 | `vtk/vtk`, `paraview/paraview` |
| Probe date | 2026-09-22 |

The LLNL exclusion affects **local auditing only** — production uses the
ephemeral `secrets.GITHUB_TOKEN` from GitHub Actions, which is an installation
token and not subject to that organization policy.

---

## Measured blast radius

"Affected" means the project has the thing the metric is looking for, in a form
the metric cannot see — a false negative waiting to be reported.

| Class | Defect | Affected | Share | Worst cases |
|---|---|---|---|---|
| **F5** | Hard-coded default branch `main` | 46 / 65 | 71% | spack, Trilinos, HDF5, kokkos, mfem |
| **F4** | CI workflows skipped by filename gate | 40 / 65 | 62% | HDF5 reads 2/76, llvm 4/62, papi 0/19 |
| **F2** | Dependency-pinning file outside path list | 23 / 65 | 35% | petsc, llvm, spack, AMReX, ADIOS2 |
| **F2** | Container definition outside path list | 20 / 65 | 31% | kokkos, ADIOS2, ascent, E4S, visit |
| **F6** | Tag scheme fails the semver regex | 19 / 65 | 29% | llvm, Trilinos, papi, Legion, GASNet |
| **F2** | Getting-started guide in a doc tree, unmatched | 16 / 65 | 25% | AMReX, HDF5, ompi, petsc, libCEED |
| **F3** | Compiler-flag file outside scanned directories | 8 / 65 | 12% | AMReX, HDF5, Trilinos, ADIOS2, llvm |
| **F1** | Directory exists under a different case | 6 / 65 | 9% | superlu `DOC/` `TESTING/`, AMReX `Docs/` |
| **F13** | Catalog points at a repo that does not exist | 5 / 71 | 7% | vtk/vtk, paraview/paraview, RAJA, Umpire, xsdk |

---

## Defect classes

### F1 — Case-sensitive path lookup

GitHub's Contents API is case-sensitive. A literal `docs` never matches `Docs`;
`tests` never matches `TESTING`. Diagnosed and fixed once — in
`community_health.py`, which lists each directory and matches
case-insensitively — but never propagated.

```
community_health.py   →  _build_file_index()    case-insensitive   ✅
14 other collectors   →  _check_file_exists()   literal            ✗
```

Reported: [#54](https://github.com/corsa-center/metrics/issues/54) AMReX `Docs/`.
Predicted: `superlu`, `superlu_dist`, `superlu_mt` ship `DOC/` and `TESTING/`.

### F2 — Finite path enumeration

Even case-corrected, a fixed candidate list cannot anticipate real layouts.

```
getting-started, code knows:  docs/getting-started.md  docs/getting_started.md
                              docs/quickstart.md       doc/getting-started.md
                              GETTING_STARTED.md       docs/source/getting_started.rst

portfolio actually has:       AMReX     Docs/sphinx_documentation/source/GettingStarted.rst
                              HDF5      docs/doxygen/dox/GettingStarted.dox
                              open-mpi  docs/building-apps/quickstart.rst
                              petsc     doc/install/install_tutorial.md
                              …12 more
```

Reported: [#49](https://github.com/corsa-center/metrics/issues/49). The same
list-shaped assumption governs containers, dependency locks, citation metadata
and analysis configs.

### F3 — Shallow scan depth

Hardening flags are read from four root build files plus four named directories
(`cmake/`, `config/cmake/`, `config/sanitizer/`, `CMake/`). Large projects keep
compiler flags in their own build tree.

```
AMReX     Tools/CMake/AMReXFlagsTargets.cmake                        (#51)
HDF5      config/flags/HDFClangCXXFlags.cmake
Trilinos  packages/kokkos-kernels/cmake/kokkoskernels_warnings.cmake
ADIOS2    scripts/ci/cmake/ci-uo-sanitizer-asan.cmake
```

### F4 — Keyword-gated reads with a hard cap

Only workflows whose *filename* matches an analysis-shaped regex are read,
capped at eight. HPC projects name workflows after compilers and platforms —
`gcc.yml`, `cuda.yml`, `macos.yml` — and set hardening flags there. The gate was
added to bound request volume; it bounds the evidence instead.

```
HDF5     2 of 76 workflows read        papi      0 of 19
llvm     4 of 62                       dyninst   0 of 16
AMReX    2 of 30          (#51)        ginkgo    0 of 14
```

### F5 — Hard-coded default branch

A branch filter naming a branch that does not exist returns zero rows and no
error, so the metric reads "no CI data" for projects with tens of thousands of
runs.

```
main 19 · master 29 · develop 11 · development 2 · migration-notice 2 · stable 1 · devel 1

AMReX:  0 runs on "main"  vs  63,598 on "development"
```

Fixed 2026-09-19 — `ci_cd.py` now resolves the repository's real default branch.

### F6 — Format and scheme rigidity

A strict three-component semver regex rejects the versioning conventions this
community uses. Calendar versioning was accepted first; the dominant HPC
pattern — a project-name-prefixed tag — accounted for most of the remaining 16,
and was fixed in Phase 3 (15 of 16 now resolve; see #53 below).

```
llvm       llvmorg-23.1.1              Legion   legion-26.06.0
Trilinos   trilinos-release-17-2-1     GASNet   gex-2025.8.0
papi       papi-7-2-0-t                dakota   vstable_2026_09_04
AMReX      26.09     ✅ fixed — CalVer now accepted   (#53)
```

### F7 — Fallback suppression

A primary source returning a non-zero but insufficient result blocks the
fallback that would have found the real signal.

```
was:  if recent + previous == 0:                 try labels
now:  if recent + previous < min_trend_volume:   try labels, keep the larger

AMReX: 1 typed issue suppressed 35 bug-labelled ones   (#52)
```

Look for any fallback guarded by `== 0` rather than by "is this enough to answer
the question?".

### F8 — Domain-inappropriate proxy

The hardest class, because the code works as written. Registry dependents
measure adoption in ecosystems that publish packages; HPC libraries are consumed
at source level through submodules and `AMREX_HOME`, which no registry records.

- [#50](https://github.com/corsa-center/metrics/issues/50) — AMReX downstream
  (WarpX, Castro, PeleC, MFiX-Exa) invisible to ecosyste.ms; its conda-forge
  package missing from the index entirely.
- A spurious `go` registry entry is returned for a C++ library.

### F9 — Practice-shape penalty

The metric penalises a deliberate, effective workflow.
[#48](https://github.com/corsa-center/metrics/issues/48): AMReX uses issues as a
bug tracker; maintainers filed a batch of audit defects, each closed by a PR that
fixes it. Engagement Quality reads median 0 comments against a minimum of 2, and
Community Participation reads 3% from outside — both describing effective triage
as disengagement.

### F10–F14 — Supporting classes

| Class | Defect |
|---|---|
| **F10** | Sample-window and pagination bias — 30-issue samples, 5-page contributor cap, 10-page commit cap, last-50-PR windows |
| **F11** | Gap vs. confirmed-absent conflation — a 403 or timeout read as "does not exist" |
| **F12** | Third-party index gaps — ecosyste.ms coverage, Codecov inactivity, bestpractices.dev tier confusion |
| **F13** | Catalog identity drift — entries pointing at renamed or deleted repositories |
| **F14** | Multi-repo projects — governance, docs or tests in a sibling repository |

---

## Per-metric exposure

**Legend:** 🔴 confirmed (reported or verified) · 🟡 measured (probe found
affected repos) · ⚪ latent (same code path, no portfolio hit yet)

| § | Sub-metric | Exposure | Why |
|---|---|---|---|
| 4.1.1 | Formal Citations / Informal Mentions | 🟡 F8, F12 | literature-DB name matching: title matches need a "*name*: …" title; mentions of a common-word name still over-count |
| 4.1.1 | Dependent Packages | 🟡 F8, F12 | registry proxy; same ecosyste.ms gap as 4.2.7 |
| 4.2.1 | Enhanced Document Detection | ⚪ F2; F14 mitigated | only collector immune to F1; `.rst` gap fixed; the owner's `governance` and `.github` repositories are checked too |
| 4.2.1 | Governance Keyword Analysis | ⚪ F6 | fixed keyword vocabulary |
| 4.2.1 | Governance Effectiveness | 🟡 F1, ⚪ F2 | CODEOWNERS at three literal paths |
| 4.2.1 | CHAOSS Governance Metrics | ⚪ F10, F8 | 30–50 item samples; popularity weighted on stars |
| 4.2.2 | FAIR Metadata Assessment | ✅ fixed | `citation.cff` (Lab-Notebooks/CodeScribe) now resolved case-insensitively |
| 4.2.2 | Enhanced License Detection | ⚪ F12 | NOASSERTION on modified licenses — text fallback mitigates |
| 4.2.3 | Release Pattern Assessment | 🟡 F6, ⚪ F10 | tag-name parsing; `per_page=20` |
| 4.2.3 | Multi-Channel Communication | ⚪ F2, F6 | README link detection by pattern |
| 4.2.3 | Contributor Abandonment | ⚪ F10, F11 | `/stats/` returns 202 while computing |
| 4.2.4 | **Engagement Quality Metrics** | ◐ F9, ⚪ F10 | **#48** — internal triage tickets now excluded; median-comments threshold unchanged |
| 4.2.4 | **Community Participation** | ◐ F9 | **#48** — internal triage tickets now excluded |
| 4.2.4 | Response Time / Issue Resolution | ⚪ F10, F9 | 30-issue sample; bot-closed issues counted |
| 4.2.5 | **Onboarding Infrastructure** | ✅ fixed | **#49** — fixed via RepoTree; getting-started guide now found by regex, not 6 literal paths |
| 4.2.5 | New Contributor / Retention / Lifecycle | ⚪ F10 | 5-page contributor cap, 10-page commit cap |
| 4.2.5 | Good First Issue Effectiveness | ⚪ F6, F9 | label vocabulary; penalises promptly-fixed issues |
| 4.2.6 | Decision-Making Visibility | ✅ fixed | roadmap/meeting-notes now regex-matched (CHIP-SPV, Viskores, petsc, llvm all confirmed live) |
| 4.2.7 | **Collaboration Network Analysis** | 🔴 F8, F12 | **#50** — source-level coupling invisible to registries |
| 4.2.7 | Advanced Dependency Analysis | ✅ fixed | spurious zero-dependent `go` entries dropped; conda-forge now looked up by name on anaconda.org, credited only if it links back |
| 4.2.8 | Funding Documentation Analysis | ⚪ F2, F6 | award-number regex is DOE/NSF/NIH-shaped only |
| 4.2.8 | Institutional Affiliation | ⚪ F10, F12 | top-25 sample; free-text `company` often blank; current employer, not the one at the time of the work; not measured on GitLab |
| 4.3.1 | **CERT Guidelines Compliance** | ✅ fixed | **#51** — flag-file scan whole-tree (`.cmake`); workflow read hinted-then-all, partial scans now honest |
| 4.3.1 | **Reliability Trend Analysis** | ✅ fixed | **#52**, **#72** — label fallback no longer suppressed by one typed issue; a trend needs a significant change |
| 4.3.1 | Advanced Static Analysis | ✅ fixed | config paths via RepoTree; workflow read now hinted-then-all |
| 4.3.1 | Test Coverage Excellence | ⚪ F12 | Codecov-only; near-universally unmeasurable for HPC |
| 4.3.2 | CI/CD Effectiveness | ✅ F5 fixed, ⚪ F10 | was zeroing 71% of the portfolio |
| 4.3.2 | Testing Framework Excellence | ✅ fixed | `Tests/`, `TESTING/`, `TEST/`, vendored frameworks all case-insensitive now |
| 4.3.2 | Development Tool Integration | ⚪ F1, F2 | literal config paths at repo root |
| 4.3.2 | Code Review Quality | ⚪ F10, F9 | last 50 PRs; self-merge conventions differ |
| 4.3.3 | **Version Control Best Practices** | ✅ fixed | **#53** — CalVer, prefixed/normalized tags, major.minor, compact date; 15/16 flagged repos confirmed live (the 16th, Albany, has no real versioning to detect — see Phase 4) |
| 4.3.3 | Environment Management | ✅ fixed | case-insensitive, and environment specs searched tree-wide outside vendored code |
| 4.3.3 | Containerization Excellence | ✅ fixed | case-insensitive, and container definitions searched tree-wide outside vendored code |
| 4.3.3 | FAIR4RS / Reproducibility Docs | ⚪ F1, F2 | literal path lists |
| 4.3.4 | **Documentation Completeness** | ◐ F1 fixed, ⚪ F6 | **#54** — `Docs`/`DOC/` fixed; heading-regex rigidity pending |
| 4.3.5 | Portable Build System | ✅ fixed | `GNUmakefile.in`, `Makefile.am` (6 autotools repos) both now detected |
| 4.3.5 | Platform Documentation | ⚪ F6 | README platform-name regex |
| 4.3.5 | Deployment Environment Testing | ✅ fixed | workflow scan cap raised from 25 to 100 (a monorepo's macOS runners were in its 55th of 72) |
| 4.3.6 | Complexity / Code Quality / Docs Quality | ⚪ F8 | **immune to F1–F3** — reads the recursive tree |
| 4.3.8 | SBOM / Build Provenance | ⚪ F2, F6, F10 | filename matching only; last 5 releases |
| — | Catalog repository identity | ◐ pipeline-side fixed | pipeline now skips a 404'd entry loudly instead of scoring nothing silently; stale entries are fixed in metrics_packages' `package_config/` files |

---

## Remediation plan

Ordered by how much of the defect surface each phase removes, not by effort.
Phases 1–5 are mechanical; phase 6 needs a product decision.

### Phase 0 — Landed

| Fix | Class | Closes | Commit |
|---|---|---|---|
| `.rst` governance/CoC/contributing docs | F2 | — | `ec30acd` |
| `ci_cd.py` resolves real default branch | F5 | — | `8cb02a8` |
| `Tests/` capitalisation, `GNUmakefile.in` | F1, F2 | — | `8cb02a8` |
| `Docs`/`Doc` doc-directory waiver | F1 | [#54](https://github.com/corsa-center/metrics/issues/54) | `2e89d9f` |
| CalVer release tags | F6 | [#53](https://github.com/corsa-center/metrics/issues/53) | `2e89d9f` |
| Defect-trend fallback threshold | F7 | [#52](https://github.com/corsa-center/metrics/issues/52) | `2e89d9f` |

### Phase 1 — Tree-based file detection ⭐ highest value — complete

**Removes F1 and F3 outright, and F2 wherever a candidate is genuinely
locatable by regex.**

Added `RepoTree` to [`../collectors/common.py`](../collectors/common.py):
one `GET /repos/{owner}/{repo}/git/trees/HEAD?recursive=1` per repository,
indexing both files and (inferred) directories case-insensitively.

- `match(candidates)` / `match_url(candidates)` — first candidate present as a
  file **or** directory, case-insensitive, real casing returned;
- `has_dir(path)` — case-insensitive directory presence;
- `find(pattern)` / `find_url(pattern)` — regex over the whole tree, for "this
  concept, any spelling" checks a literal list can't express;
- `fetch()` returns `COLLECTION_GAP` on failure, preserving existing gap
  semantics; `.truncated` is carried through for callers that want to know.

**Feasibility, measured:** 64 of 65 repositories return a complete tree.
Only `llvm/llvm-project` truncates (64,859 paths); Trilinos at 51,729 does not.
`community_health.py` keeps a per-path check (`_check_file_exists`) for a
truncated tree.

**This reduces request volume.** Up to ~112 per-path probes per repository
collapse into one tree call.

Migration order, by measured exposure:

| Order | Collector | Metrics fixed | Status |
|---|---|---|---|
| 1 | `usability.py` | 4.3.4 Documentation Completeness (`DOC/`) | ✅ landed |
| 2 | `outreach.py` | 4.2.5 Onboarding — 16 repos, incl. AMReX's getting-started guide (#49) | ✅ landed |
| 3 | `reproducibility.py` | 4.3.3 Environment, Containers — case-insensitive + single-fetch | ✅ landed¹ |
| 4 | `dev_tooling.py` | 4.3.2 Testing (`TESTING/`, `TEST/`, vendored frameworks) | ✅ landed |
| 5 | `accessibility.py` | 4.3.5 Portable Build (`Makefile.am`, 6 repos) | ✅ landed |
| 6 | `reliability.py` | 4.3.1 Static Analysis configs; CERT flag-file scan now whole-tree (#51) | ✅ landed |
| 7 | `fair_licensing.py` | 4.2.2 `citation.cff` | ✅ landed |
| 8 | `welcomeness.py` | 4.2.6 roadmap / meeting notes (broadened to regex, like #49) | ✅ landed |
| 9 | `chaoss_governance.py`, `openssf_badge.py`, `funding.py`, `supply_chain.py` | 4.2.4 docs usability, 4.2.1/4.2.5 badge fallback, 4.2.8 funding files, 4.3.8 SBOM | ✅ landed |

`static_analysis.py` and `licensing.py` were checked and found not to need
migration: `static_analysis.py`'s literal CodeQL-workflow filenames are
already backed by a whole-directory content-scan fallback (finds ADIOS2's
`everything.yml`), so it isn't actually exposed to F1/F2 the way the others
were; `licensing.py` asks the forge's license API first, and only then
probes a literal `LICENSE_PATTERNS` path list.

¹ *Superseded:* container definitions and environment specs are now searched
tree-wide outside vendored code (see the issue table below). At the time:
**Containers/Environment Management were case-insensitive and single-fetch,
but still exact-path matching, not regex.** Broadening them to "found
anywhere in the tree" was deliberately *not* done: the probe's F2 counts for
these two categories included CI-only artifacts (e.g. kokkos's
`scripts/docker/Dockerfile.gcc-10`, built to test compilers, not shipped for
users) that arguably shouldn't count toward a *reproducibility* signal the
way a root `Dockerfile` does. Broadening needs a product decision about which
nested locations legitimately count; case-insensitivity and the tree-based
fetch were the parts safe to land without one.

**Also found while migrating `reliability.py`'s CERT flag-file scan:**
broadening `_find_flag_files` to search the whole tree (instead of four fixed
directories) initially let `SECURITY.md` ("secur") and a CI workflow named
`flag_prs_to_master.yml` ("flag") match the keyword regex by name alone,
crowding out genuine `.cmake` files within the small 4-file result cap on
Trilinos. Fixed by restricting the whole-tree search to `.cmake` files
specifically, which is what the four original directories implied in the
first place. Worth remembering as a general risk when Phase 2 broadens the
CI-workflow read the same way: a wider net needs a correspondingly tighter
filter, or a small result cap silently fills with noise.

### Phase 2 — Read every CI workflow — landed

**Removes F4 — was 62% of the portfolio.**

`reliability.py`'s `_read_analysis_workflows` no longer reads *only*
keyword-matched workflow filenames. It now enumerates every workflow via
`RepoTree.find(r"^\.github/workflows/.*\.ya?ml$")`, reads hinted ones first,
then fills the remaining budget (raised from 8 to 25, matching
`static_analysis.py`'s existing precedent) with whatever's left. AMReX went
from reading 2 of 30 workflows to reading all 30; HDF5 went from 2 of 76 to
25 of 76.

**Where the cap still binds, the result is now a partial scan, not a
confident absence** (the `F11`-correct behavior): if more workflows exist
than fit the budget, an empty find is reported `not_collected` rather than
"no tooling found" — HDF5's Advanced Static Analysis and CERT Guidelines
Compliance now correctly read as unmeasured instead of a false 0, since 51 of
its 76 workflows are still unread. A positive match still stands regardless
of truncation, per the existing gap convention used everywhere else in the
codebase.

Kept simpler than originally proposed: prioritizing by file size or recency
would need either the tree's per-blob size (not currently indexed) or a
commit-history lookup per file (expensive at portfolio scale) for a benefit
that hinted-first-then-fill already captures in practice.

### Phase 3 — Scheme detection instead of exact formats — landed

**Removes 15 of the 16 remaining F6 repos.**

`_normalize_tag` strips a project-name prefix and normalizes hyphen/underscore
separators to dots before `_versioning_scheme` checks semver/calver, so a
prefixed or differently-separated tag reads the same as a bare version
string:

```
llvmorg-23.1.1            → 23.1.1            (semver)
trilinos-release-17-2-1   → 17.2.1            (semver, hyphens as separator)
papi-7-2-0-t              → 7.2.0             (semver, trailing suffix dropped)
gex-2025.8.0              → 2025.8.0          (semver)
vstable_2026_09_04        → 2026.09.04        (semver, underscores as separator)
release-2022.04           → 2022.04           (calver, 2-part)
```

Two additional schemes were added, both real conventions found in the
portfolio rather than noise: **compact date** (`flang-compiler/flang` tags
`flang_20190329` — an 8-digit `YYYYMMDD`) and **major.minor**
(`OpenACCUserGroup/OpenACCV-V` tags `v3.0`; `CODARcode/Chimbuko` tags `v7.0`)
— a deliberate versioning discipline, just without a patch component.

Verified against all 16 originally-flagged repos: 15 now resolve, each
checked against its real tags via the live GitHub API. The one holdout,
`sandialabs/Albany`, samples only `Old_master_support_end` in its one
GitHub Release — genuinely not a version marker of any kind. Its raw git
tags aren't a usable substitute either: they're dominated by names like
`QCAD_support_end` and `compass-2026-03-21`, markers for retired
application modules and a downstream collaboration's dated snapshots, not
Albany's own release history (see Phase 4 for why this rules out a
tags-based fallback here, not just a smarter regex).

Checked for false positives against real non-version tags in the same
portfolio (`main`, `nightly`, `latest`, `gex-stable`, `urp_rs_21`) — none
match.

Deferred: auditing the other exact-format regexes for the same rigidity
(award numbers in 4.2.8, defect labels in 4.3.1, README headings in 4.3.4,
platform names in 4.3.5) — no measured exposure found for these yet, so
this is speculative until a specific project trips one.

### Phase 4 — Audit every `== 0` fallback guard — landed

**Removes latent F7.** Every `== 0` in `../collectors` (12 call sites) plus every
comment mentioning "fallback" was checked against "is this enough to answer
the question?" rather than "is this empty?".

Eleven of twelve `== 0` guards were legitimate: division-by-zero protection,
per-item bookkeeping, or (in `ci_cd.py`) an already-correct pattern that
explicitly disambiguates a confirmed zero from "not applicable" via a second
call — the opposite of the bug, not an instance of it.

One candidate for the actual F7 pattern turned up, structurally similar to
issue #52 but gated by `if not releases:` instead of `== 0`:
`reproducibility.py`'s `_check_semantic_versioning` only fell back from
GitHub Releases to raw git tags when Releases were completely *absent* — not
when they existed but didn't match any recognized scheme. The candidate fix
tried also checking tags whenever the release sample came up empty-handed,
on the theory that a project's tags are usually a superset of what it chose
to publish as a Release.

**Tried, then reverted after checking it against the one real repo it
affected.** `sandialabs/Albany` was the only originally-flagged repo this
changed anything for — its lone GitHub Release, `Old_master_support_end`,
carries no version. But a maintainer review (see PR #60) correctly caught
that Albany's raw git tags don't carry one either: they're a mix of
support-end markers for retired application modules
(`QCAD_support_end`, `PERIDIGM_support_end`, …) and dated snapshot tags cut
for an external collaboration (`compass-2026-03-21`, `e3sm-2023-02-21`) —
neither reflects Albany's own release-versioning practice, and Albany
doesn't appear to have one. The `compass-*` tags parse as valid dates and
were what tripped the fallback into a false "passes" — a normal git tag can
be created for any reason, so treating a project's whole tag list as a
stand-in for its deliberately-curated Release list isn't safe the way
falling back to tags when *zero* Releases exist at all is (that fallback,
predating this phase, stays unchanged: a project with no Releases but a
real `vX.Y.Z` tagging habit is a different, common, legitimate case).

Net result: 15 of 16 originally-flagged repos for #53 are fixed by Phase 3;
`sandialabs/Albany` is confirmed to have no real versioning discipline to
detect, not a bug in the detector.

### Phase 5 — Validate the catalog before every run — landed (metrics side)

**Removes F13's silent-zero symptom.** `collect_all_metrics` now updates
repo metadata which has the side effect of checking that the repo actually
exists before running any of the three CASS dimensions:

- one `GET /repos/{owner}/{repo}` per package, ahead of everything else;
- a confirmed `404` skips collection entirely for that package (same
  "leave sub-metrics unset" shape already used for the non-GitHub-repo
  gate right above it), logged as an **error**, not silently absorbed into
  a battery of confident zeros;
- anything else (200, or a transient 403/5xx) **fails open** — a rate limit
  or network hiccup here must not drop a perfectly valid package from the
  run. Confirmed live: `LLNL/RAJA` 403'd against this session's own token
  (the same classic-PAT-lifetime org policy noted throughout this doc) and
  correctly still counted as existing rather than being skipped.

**Not done here:** correcting the stale catalog entries themselves. The
catalog now lives in
[metrics_packages](https://github.com/corsa-center/metrics_packages)
(`package_config/*.yaml`); `intReposInfo.json` is generated from the collected
data. What landed here makes the pipeline *notice and skip* a bad entry loudly
instead of silently scoring on nothing; the entries are fixed in
metrics_packages. Known corrections, confirmed live
via the GitHub API:

| Catalog entry | Correct location |
|---|---|
| `vtk/vtk` | `Kitware/VTK` (3,211★) |
| `paraview/paraview` | `Kitware/ParaView` (1,702★) |
| `RAJA-llnl/RAJA` | `LLNL/RAJA` (599★) |
| `Umpire-project/Umpire` | `LLNL/Umpire` (422★) |
| `xsdk-project/xsdk` | no such repository — needs a product decision |

> A project whose URL is wrong is not scored badly. It is scored on nothing,
> which is the version of this that maintainers notice fastest.

### Phase 6 — For F8/F9, change the claim, not the threshold

Where the available signal genuinely does not measure the thing, the honest move
is to mark it **not measurable** rather than publish a low score. The framework
already has that convention for gaps; these are gaps.

| Issue | Metric | Status |
|---|---|---|
| [#48](https://github.com/corsa-center/metrics/issues/48) | Engagement Quality | ✅ Fixed |
| [#48](https://github.com/corsa-center/metrics/issues/48) | Community Participation | ✅ Fixed |
| [#50](https://github.com/corsa-center/metrics/issues/50) | Collaboration Network | 🔲 Todo |
| [#50](https://github.com/corsa-center/metrics/issues/50) | Advanced Dependency Analysis | ✅ Fixed |

**#48 — landed.** `engagement.py`'s `_compute_issue_stats` now excludes
issues where the author is inside the maintainer group *and* the issue
carries zero comments — a self-contained triage record (a defect ticket
immediately closed by its own fixing PR), not a conversation. Used the
author association alone rather than "author and closer both inside" as
originally proposed: `closed_by` has no `author_association` field on the
list endpoint, and neither the collaborators API (403s for a read-only
token: "must have push access") nor a per-issue timeline lookup (one extra
call per issue) were affordable ways to resolve it independently. Zero
comments already captures the reported shape without needing to know who
closed it — a real discussion, even one comment's worth, isn't silent
triage regardless of who has the final word.

Excluded only from the discussion-shaped metrics (comment-depth median,
Community Participation's denominator) — not from close time or
first-response time, which weren't reported as broken and would already
look *better*, not worse, for a fast, silent close.

**Verified live against `AMReX-Codes/amrex`, the reporting project**: 27 of
its 30 sampled issues matched this exact shape, leaving a discussion sample
of 3. Community Participation moved from a diluted, failing reading to
`15% of 33 issues and PRs` (passing) once those 27 were removed from the
denominator.

**#50 is partly landed.** Advanced Dependency Analysis is fixed:
`collaboration.py` now drops a `go` registry entry carrying zero dependents
whenever the repo's own primary language isn't Go (kept whenever the
primary language actually is Go, or isn't known at all — absence of
information isn't license to discard real data). Verified live: AMReX's
`ecosystems` list went from `["go", "spack"]` (several spurious `go`
variants, in the original audit) down to `["spack"]`, its one real registry.

Collaboration Network itself — the source-level-coupling half of #50 — is
still open. It needs either a new source-level data signal (GitHub code
search for `AMREX_HOME`-style includes or submodule references) or a
decision to mark registry-only measurement not applicable for
source-included libraries, and neither is a mechanical fix like the rest of
this plan: it's a genuine scope/data-source decision this pass didn't
attempt to make unilaterally.

### Phase 7 — Keep the probe, run it continuously — landed

This analysis found more than the maintainers reported, because it tested the
heuristics against reality instead of waiting for complaints. Made that
permanent: `../tools/portfolio_probe.py`, run weekly by
`.github/workflows/portfolio-probe.yml` over the live catalog.

**Reuses the real collector code rather than re-deriving it** —
`RepoTree`, `ReproducibilityCollector._check_semantic_versioning`,
`_MAX_ANALYSIS_WORKFLOWS` — imported directly, so the probe stays in sync
with the collectors automatically instead of drifting into its own,
eventually-wrong idea of what they do. This wasn't hypothetical: a first
draft reimplemented the version-scheme check as a simplified standalone
helper, which immediately fell one Phase behind the real
`_check_semantic_versioning` (missing its zero-releases → tags fallback)
and wrongly re-flagged `sandialabs/Albany` as unresolved. Caught by running
the probe against the live catalog before committing it, same as every
other fix in this document.

Three checks, not the "assert zero on every heuristic" originally sketched
— narrower in scope, because most of what Phases 1-4 fixed (case
sensitivity, finite path enumeration) has no ongoing signal to probe for
once `RepoTree` handles it uniformly; there's no "count of repos where the
concept is present but unmatched" left to watch once the matching itself is
generic:

1. **Catalog identity** (hard gate, exit 1). Confirmed live over the real
   catalog: `paraview/paraview` and `vtk/vtk` still 404 today.
2. **CI-workflow read coverage** (report only). Confirmed live: HDF5 (76),
   llvm (62), and AMReX (30) all exceed the 25-workflow cap — expected and
   accepted, not a bug, but worth watching if the share grows.
3. **Version-scheme coverage** (report only). Confirmed live: 8 repos have
   no releases and no tags at all (a different, legitimate finding from
   "tags exist but don't match a scheme") — a worklist, not a pass/fail bar.

Not attempted: probing #48/#50-shaped issues (deliberate-process
misreadings, registry-index noise) continuously. Those needed a human
reading an actual maintainer report to recognize the pattern in the first
place; there's no mechanical "count of repos affected" to assert against
zero the way there is for a path-matching heuristic.

---

## Issue mapping

| Issue | Metric | Class | Phase | Status |
|---|---|---|---|---|
| [#48](https://github.com/corsa-center/metrics/issues/48) | Engagement Quality / Community Participation / Communication Pattern | F9, F10 | 6 | ◐ Triage tickets excluded from all three discussion rows (Communication Pattern divided by them: AMReX 10% with every outside issue answered); paging continues until 30 community issues; under 5, the rows are reported but unscored. Median-comments threshold unchanged |
| [#49](https://github.com/corsa-center/metrics/issues/49) | Onboarding Infrastructure | F1, F2 | 1 | ✅ Fixed |
| [#50](https://github.com/corsa-center/metrics/issues/50) | Advanced Dependency / Collaboration Network Analysis | F8, F12 | 6 | ◐ conda-forge found by name on anaconda.org, credited only if it links back to the repo (AMReX: 2 ecosystems); Spack dependents from Spack's own index (AMReX 2 → 6). Source-level consumers (submodules, `AMREX_HOME`) still invisible |
| [#51](https://github.com/corsa-center/metrics/issues/51) | CERT Guidelines Compliance | F3, F4 | 1 + 2 | ✅ Fixed |
| [#52](https://github.com/corsa-center/metrics/issues/52) | Reliability Trend Analysis | F7 | 0 | ✅ Fixed |
| [#53](https://github.com/corsa-center/metrics/issues/53) | Version Control Best Practices | F6 | 0 + 3 | ✅ Fixed (15/16; Albany has no real version tags to recover — see Phase 4) |
| [#54](https://github.com/corsa-center/metrics/issues/54) | Documentation Completeness | F1 | 0 + 1 | ◐ `Docs`/`DOC/` fixed; heading-regex rigidity (F6) pending |
| [#67](https://github.com/corsa-center/metrics/issues/67) | FAIR Metadata Assessment | F2 | — | ✅ Fixed — BibTeX citation files now read; SUNDIALS scores 3/6 (paper entries carry no software version/license/repository) |
| [#68](https://github.com/corsa-center/metrics/issues/68) | Multi-Channel Communication Activity | F8 | — | ✅ Fixed — used issue tracker counts; empty wikis no longer do |
| [#69](https://github.com/corsa-center/metrics/issues/69) | Funding Portfolio Analysis | F6 | — | ✅ Fixed — `DE-SC-0021354` award format |
| [#70](https://github.com/corsa-center/metrics/issues/70) | Contributor Viability Assessment | F8 | — | No change — co-author credit, bot exclusion and recent windows all still give bus factor 2 |
| [#71](https://github.com/corsa-center/metrics/issues/71) | Enhanced Security Analysis | F2 | — | ✅ Fixed — CodeQL default setup (no workflow file) detected |
| [#72](https://github.com/corsa-center/metrics/issues/72) | Reliability Trend Analysis | F7 | — | ✅ Fixed — trend needs a significant change; off-GitHub bug reports remain unmeasurable |
| [#73](https://github.com/corsa-center/metrics/issues/73) | Architecture Compatibility Analysis | F2 | — | ✅ Fixed — Apple Silicon runners, GPU targets, GitLab CI |
| [#74](https://github.com/corsa-center/metrics/issues/74) | Knowledge Distribution Analysis | F8 | — | No change — same analysis as #70 |
| — | OSI License Validation / License Exception Handling / FAIR4RS | F6 | — | ✅ Fixed — unnamed licence bodies matched by clause (AMReX's verbatim BSD-3 never says "BSD"); CITATION.cff `license` used as last resort, OSI families only |
| — | Software Citation and Adoption | F2, F12 | — | ✅ Fixed — DOIs read from CITATION.cff; distinct citing works via OpenAlex `cites:` (AMReX 0 → 602); Zenodo concept DOIs; fork count no longer labelled "Dependent Packages" |
| — | Enhanced Funding Documentation / Funding Portfolio | F2, F6 | — | ✅ Fixed — NOTICE/ACKNOWLEDGMENTS/FUNDING/COPYRIGHT read; agency named in a funding sentence counts without an award number |
| — | Section Score lines (all sections) | F11 | — | ✅ Fixed — one rule: ✓ over ✓+✗; uncollected/N/A rows no longer count as misses (4.2.7/4.2.9/4.3.4 in all packages, 4.2.1 in 48) |
| — | Containerization / Container Availability / Environment Management | F2 | — | ✅ Fixed — container definitions and environment specs searched tree-wide outside vendored code (SUNDIALS scripts/docker/Dockerfile, Spack environments, uberenv); portfolio-checked for false positives |
| — | Testing Framework Excellence | F2 | — | ✅ Fixed — CTest/pytest/GoogleTest read from CMake modules, pyproject.toml and setup.cfg (SUNDIALS 1/4 → 4/4) |
| — | CERT Guidelines Compliance | F3, F6 | — | ✅ Fixed — compiler-setup CMake modules read; CMake sanitizer and warnings-as-errors options recognised (SUNDIALS 0 → 2 indicators) |
| — | Software Citation and Adoption | F2 | — | ✅ Fixed — DOIs from BibTeX citation files when there's no CITATION.cff (SUNDIALS 0 → 2,681 citing works) |
| — | Software Citation and Adoption | F1, F2, F8, F12 | — | ✅ Fixed — Semantic Scholar retried with backoff (formal citations were Unavailable for 35/78); CITATION.cff in any casing (a lower-case citation.cff took one package from 0 to 33), README citing sections and catalog `dois` read and combined; papers titled "*name*: …" added; a title that only contains the name no longer counts (a common-word name went from 137 to 0); Dependent Packages is registry dependents, not forks; no Zenodo record is unscored, not 0 |
| — | Decision-Making Visibility | F8 | — | ✅ Fixed — README-linked mailing lists/forums/chat count; empty wikis don't (same rule as #68) |
| — | Platform Documentation Evaluation | F2 | — | ✅ Fixed — install guides read with the README (SUNDIALS 0 → 4 platforms) |
