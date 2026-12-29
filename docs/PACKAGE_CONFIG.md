# Package configuration

Tracked packages are obtained from yaml files, one file per package, in the
`package_config` directory of the
[`metrics_packages`](https://github.com/corsa-center/metrics_packages) repository.

Package files contain mandatory fields and optional fields. Additionally, a package file can override
collectors and metrics output. The contents of the file are included as metadata in the `metrics.json`
file that is consumed by the dashboard. This allows the dashboard to annotate the package entry with
required user interface elements, etc.

metrics_packages checks every package file with
[`tools/check_package_config.py`](../tools/check_package_config.py), run from
its own workflows, and the collector ignores any key that checker doesn't
accept, so the keys below are all a file can use. A new key has to be added
there, and documented here, before a collector can read it.

Files must end in `.yaml` or `.yml`. A file that doesn't parse, or lacks a
required field, is logged and skipped; so is a second file using a `name`
another file already has.

A tracked package must supply the following information:

```yaml
schema: 1
name: HDF5  # must be a unique name
repo_type: github
repo_url: "https://github.com/HDFGroup/hdf5"
```

`repo_type` selects the code-hosting platform the metrics are collected
from (it is read case-insensitively):

- `github` -- repositories on github.com (GitHub Enterprise is not
  supported).
- `gitlab` -- gitlab.com or any self-hosted GitLab instance; the host is
  taken from `repo_url`. Add a token for a self-hosted host under
  `api_credentials.gitlab.<host>` in `config/orchestrator.yaml` to raise
  its rate limit or reach a private project.

Any other value is logged and collection is skipped for the package. Its
`metrics.json` and `report.html` are still written, with no collected sections,
rather than with false negatives.

Everything else is optional:

```yaml
published: true        # default true; see below
description: "Official HDF5 \u00ae Library Repository"
homepage: "https://www.hdfgroup.org"
default_branch: develop
doi: "10.xxxx/software-doi"   # placeholder
dois:                         # papers to credit; placeholders
  - "10.xxxx/main-paper"
  - "10.xxxx/later-paper"
repo_branch: develop
cdash: "https://my.cdash.org/index.php?project=HDF5"
documentation: "https://support.hdfgroup.org/documentation/"
primary_language: C
```

- `description`, `homepage` and `default_branch` are replaced by the
  repository's own values whenever the forge has them, so a value here only
  shows when the repository has none.
- `doi` -- the software's own DOI (its Zenodo record, say). DOI Resolutions
  reads the Zenodo record for it, and Formal Citations counts works citing it.
- `dois` -- a list of the papers to credit the software with: Formal Citations
  counts the distinct works citing any of them, together with the DOIs the
  repository declares (CITATION.cff, a citation file, a README "Citing"
  section). Set it when the paper the community cites isn't declared in the
  repository -- a conference paper or a project overview published under
  another title -- and Formal Citations comes back far lower than the software's
  citations. A paper titled "*name*: …" is found without it, but only when the
  catalog `name` matches its title. Values may be bare DOIs or `https://doi.org/`
  URLs; at most 10 DOIs are used in all.
- `repo_branch` -- the branch 4.3.2's CI/CD check reads runs for, instead of the
  default branch.
- `documentation` -- copied into the metadata only; no collector reads it.
- `primary_language` -- filled in by the dashboard's Add a Package form from
  the repository's languages, and copied into the metadata only: the
  collectors use the language the forge reports.

For a package with a `cdash` URL, collection also asks that CDash instance (its GraphQL API, for the
project named in `?project=`) whether any of the project's 200 most recent builds has a file attached,
and records the answer as `clang_tidy_metrics: true|false` in the `metrics.json` metadata. The key is
left out when CDash couldn't be reached or doesn't know the project, and the dashboard data then keeps
an earlier day's answer. When it is `true`, the dashboard shows the package's Code Complexity Metrics link.

A tracked package can also narrow which sub-collectors run against its own repo using
a `collectors` and/or `overrides` sections.

```yaml
collectors:
  quality:
    supply_chain: false      # stop the 4.3.8 collector from running for this repo

overrides:
  ecosystem/financial_sustainability:
    NIH R50 Award Tracking: "N/A — not US-funded"
```

- **`collectors`** stops a sub-collector from running at all for this
  package: no API calls, and the section it feeds drops out of the dimension
  average rather than scoring zero -- the same effect as the
  global `ecosystem_collectors:` / `quality_collectors:` toggles in
  `config/orchestrator.yaml`, just scoped to one repo. It is only possible to
  to turn a sub-collector off, if it is off at the configuration level it cannot
  be re-enabled here. Boolean only.
- **`overrides`** rewrites the displayed text of a specific sub-metric row,
  whether that row was actually collected or reads "Not yet implemented".
  An overridden row's detail line is dropped with its value. 4.1.2 renders
  only when the package overrides at least one of its rows on a run whose
  citation collector didn't run; so does 4.3.7 on a run whose Spack lookup
  was a gap. A project can show its own scaling study
  this way, in place of 4.3.7's Scalability Assessment row, which reads only
  the Spack recipe (so can a performance study, in place of Performance
  Portability Assessment):

  ```yaml
  overrides:
    quality/performance:
      Scalability Assessment: "Weak scaling to 8,192 nodes (link to the study)"
  ```
 Keys are metric paths (`ecosystem/financial_sustainability` for
  CASS section 4.2.8; each section's path is under its heading in
  [METRICS_CATALOG.md](METRICS_CATALOG.md)); values map the exact sub-metric
  label (as it appears in the rendered output, or the canonical label listed
  in `SECTIONS` in `formatters/dashboard/__init__.py` for a fully-stubbed
  section) to replacement text.
- These don't imply each other. Disabling a collector via `collectors` does not
  by itself produce a visible reason -- the section (or the rows only that
  collector fed) is left out, or reads "Unavailable this run", exactly like a
  global disable; `config_exclusions` (below) records why. If you want
  a labeled "N/A — reason" instead, set it explicitly via `overrides`; you can
  do either independently of the other.

A package can add indicators of its own that no collector measures -- a
scaling study, a list of research projects that use it, papers it enabled --
with an `indicators` list. Each is shown as a row of the section it names,
marked as reported by the project, with a link to its source:

```yaml
indicators:
  - section: quality/performance          # a metric path, as for overrides
    label: Scaling study
    value: "Weak scaling to 4,096 nodes on Frontier"
    url: "https://doi.org/10.xxxx/scaling"  # optional, http(s) only
  - section: impact/field_research
    label: Downstream research codes
    value: "Used by three climate and combustion codes"
    url: "https://example.org/users"
```

- `section` and `label` and `value` are required; `url` is optional but
  lets a reader check the claim. A section with no data of its own (4.1.2
  when the citation collector didn't run, 4.3.7 when the Spack lookup was a
  gap) renders when it has an indicator, as it does when it has an override.
- Indicators are never scored: they don't count toward the section score,
  the dimension score or the overall score, even if their text contains ✓.
  `report.html` badges them "Project-reported".
- They add rows; they don't replace one. An indicator whose label is one of
  its section's own sub-metrics is skipped, since that's what `overrides` is
  for. So is one naming an unknown section, missing a label or a value, or
  with a `url` that isn't an http(s) link; each is logged.

A package whose work is split across repositories can list the companions in
`related_repositories` (`owner/repo` entries). Contributor Abandonment
Forecasting then merges contributor activity across all of them, so work moving
to a companion repository isn't read as contributors leaving.

```yaml
related_repositories:
  - spack/spack-packages
```

Two fields tell the Spack lookup where to find the package's recipe. The
lookup matches a repository to the recipe whose homepage or download URLs point
at it (SCOREC/core is `pumi`), searching Spack's builtin recipes.

- **`spack_repo`** -- a package repository (an `https://` git URL, or a list
  of them) to also search, for a recipe that isn't in Spack's builtin
  repository. Spack runs recipes as Python, so pin each one to the commit
  that was reviewed by adding `#<full 40-character commit sha>`. An unpinned
  URL follows the repository's default branch and is logged as a warning.
- **`spack_package`** -- the Spack package to use, for a repository several
  recipes build from. Without it, the lookup picks the recipe most packages
  depend on. A name Spack has no recipe for is logged and ignored.

```yaml
spack_repo: "https://github.com/SCOREC/scorec-spack-packages.git#0123456789abcdef0123456789abcdef01234567"
spack_package: "darshan-runtime"
```

**`pypi_package`** names the project's PyPI package. It is rarely needed:
PyPI is looked up by any name a `pyproject.toml` or `setup.py` in the
repository declares, and by the repository name, which counts only if the
package's homepage, repository or project URLs link back to the repository.
Set it when the package is built from somewhere else and doesn't link back:

```yaml
pypi_package: "mypackage"
```

**`mention_context`** tells Informal Mentions (4.1.1) which papers are about
the software, for a package whose name is also a common word, a place or
another field's term ("caffeine", "dakota", "zfp"). A paper then counts only
if its title or abstract contains the name **and** one of these terms, each
matched as a whole phrase in any case. Choose words that appear beside the
name in papers about the software and rarely elsewhere: the lab, the method,
the field.

```yaml
mention_context: ["Sandia", "uncertainty quantification", "optimization toolkit"]
```

**`mention_names`** lists what papers call the software, when that isn't the
catalog's `name`: the TAU Performance System is `tau2` here, and Open MPI is
`ompi`. Informal Mentions then counts papers using any of these names **instead
of** `name`, so list `name` too if papers use both. `mention_context` still
applies, and is needed when one of the names is ambiguous:

```yaml
mention_names: ["Open MPI", "OpenMPI"]
```

Without `mention_context`, a name is treated as ambiguous when at least 20 papers name it
and fewer than 40% of them mention software at all, or when more than
10,000 papers name it. Informal Mentions
then reads "Not measurable" and is left out of the Citation Score, and the
report's evidence lists the most-cited papers that matched.

A package that isn't ready to be shown publicly can set `published: false`.
Its metrics are still collected, but the dashboard hides the package from the
catalog by default and shows its metrics only to someone with the package's
preview password:

```yaml
published: false
preview_key:
  x25519: "<public key>"
  salt: "<salt>"
  iterations: 600000
```

Don't write `preview_key` by hand: the dashboard's add-package form makes the
password and this key, and its change-password form replaces them. The
collection copies the key into `metrics.json`'s `metadata`, and the dashboard's
build encrypts the package's metrics to it, so only the password opens them.

## Provenance

Every package's output includes `config_exclusions`, listing which toggle
keys were turned off by `package_config` specifically -- as opposed to a collector
that crashed, which leaves the same gap in `sub_results` but isn't a deliberate
exclusion. Use this to tell the two apart when a section is unexpectedly empty.

