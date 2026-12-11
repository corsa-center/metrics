"""
Software Supply Chain Integrity Collector (CASS Report Section 4.3.8)

Checks the transparency and verifiability of a project's build and
distribution pipeline:
  - SBOM Detection                : an SPDX/CycloneDX bill of materials,
                                     committed to the repository root or
                                     published as a release asset
  - Build Provenance              : a SLSA / in-toto attestation published
                                     alongside a release
  - Dependency Vulnerability Posture : known vulnerabilities in the
                                     project's own pinned dependencies, via
                                     OSV.dev's free batch query API -- no
                                     Dependabot alert access needed on the
                                     target repo, unlike GitHub's own
                                     vulnerability-alerts API. Reads six
                                     kinds of lockfiles, root-level only:
                                     requirements.txt and Pipfile.lock
                                     (PyPI, exact == pins), uv.lock and
                                     poetry.lock (PyPI, registry-sourced
                                     packages), Cargo.lock (crates.io,
                                     registry+ sourced packages), and go.sum
                                     (Go -- the module system IS the
                                     registry, so every entry qualifies).
                                     package-lock.json / yarn.lock aren't
                                     parsed yet. See _LOCKFILE_SPECS.

Dependency Freshness (libyears) is not collected here: it needs a
machine-readable dependency manifest with enough history to compute a lag,
which is a separate, larger undertaking from checking pinned versions
against known vulnerabilities. Per CASS §3.5, it's reported as
not-yet-collected rather than scored zero.

Badge and Scorecard level are not fetched here either — they're already
collected by openssf_badge.py / openssf_scorecard.py (Section 4.2) and are
surfaced alongside this section by the dashboard transform rather than
re-fetched.
"""

import asyncio
import httpx
import json
import logging
import re
import tomllib
from typing import Any, Dict, List, Optional, Tuple

from collectors.common import COLLECTION_GAP, RepoTree, RetryingTransport
from forge.interface import Forge

logger = logging.getLogger(__name__)

_SBOM_ROOT_FILES = [
    "sbom.spdx.json", "SBOM.spdx.json", "sbom.json", "SBOM.json",
    "bom.json", "bom.xml", ".github/sbom.spdx.json",
]

# Filename fragments matched against release-asset names (lower-cased).
_SBOM_ASSET_HINTS = ["sbom", "spdx", "cyclonedx", "bom.xml", "bom.json", ".cdx.json"]
_PROVENANCE_ASSET_HINTS = [
    "intoto", "in-toto", "provenance", "slsa", ".sigstore", "attestation",
]

_RELEASES_SAMPLE = 5

# Root-level only, matching reproducibility.py's own "pip lock" candidates.
# requirements.txt shows up at 25 other, nested paths across the portfolio
# (docs/requirements.txt, .github/workflows/.../requirements.txt,
# tests/requirements.txt) that are Sphinx/CI/test tooling pins, not the
# project's own dependency surface -- deliberately not matched here, unlike
# the case-insensitive-but-otherwise-permissive RepoTree.match() used
# elsewhere, since flagging a stale Sphinx theme pin as a "supply chain"
# finding would be noise, not signal.
_REQUIREMENTS_TXT_PATHS = ["requirements.txt", "requirements/requirements.txt"]
_UV_LOCK_PATHS = ["uv.lock"]
_POETRY_LOCK_PATHS = ["poetry.lock"]
_CARGO_LOCK_PATHS = ["Cargo.lock"]
_GO_SUM_PATHS = ["go.sum"]
_PIPFILE_LOCK_PATHS = ["Pipfile.lock"]

# An exactly-pinned PyPI requirement line: name[extras]==version, with an
# optional environment marker or comment already stripped by the caller.
# OSV.dev's query API takes a single version, not a range, so anything
# short of == (>=, ~=, a bare name) names a real dependency this can't
# check -- silently skipped rather than guessed at.
_PYPI_PIN_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9][A-Za-z0-9.+!_-]*)$"
)

# A go.sum content-hash line: "module version h1:hash". Each real
# dependency also gets a second line for its bare go.mod file's hash
# (version suffixed "/go.mod"), which this deliberately excludes --
# requiring the version token to contain no "/" is what tells the two
# apart, since a plain regex on "v\S+" would swallow "/go.mod" too.
_GO_SUM_RE = re.compile(r"^(\S+)\s+(v[0-9][^\s/]*)\s+h1:")

_OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"

# Advisory IDs listed per vulnerable dependency in the report; an old pin can
# carry dozens, and the first few are enough to look the rest up.
_VULN_IDS_SHOWN = 5


def _parse_pinned_pypi_deps(text: str) -> List[Tuple[str, str]]:
    """Exactly-pinned (name, version) pairs from a requirements.txt file.
    Lines using a range (>=, ~=, <), a bare name, a VCS/URL
    requirement, or a pip option (-e, -r, --index-url) are skipped --
    real dependencies, just not ones a single-version query can check.
    """
    deps = []
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].split(";", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = _PYPI_PIN_RE.match(line)
        if match:
            deps.append((match.group(1), match.group(2)))
    return deps


def _parse_uv_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs for uv.lock packages sourced from a plain PyPI
    registry. uv.lock records `source = { registry = "..." }` for a normal
    published package and `{ path = ... }` / `{ git = ... }` / `{ editable =
    ... }` / `{ virtual = ... }` for anything else -- only the registry
    form names a real, queryable release.
    """
    try:
        data = tomllib.loads(text)
    except Exception as e:
        logger.debug(f"Could not parse uv.lock: {e}")
        return []
    deps = []
    for pkg in data.get("package", []):
        name, version, source = pkg.get("name"), pkg.get("version"), pkg.get("source")
        if name and version and isinstance(source, dict) and "registry" in source:
            deps.append((name, version))
    return deps


def _parse_poetry_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs for poetry.lock packages from a standard (or
    legacy custom-index) PyPI source. Unlike uv.lock, poetry.lock only
    records a [package.source] table at all for git/url/directory/file
    dependencies -- its *absence* is what marks a normal registry package,
    the reverse of uv.lock's convention.
    """
    try:
        data = tomllib.loads(text)
    except Exception as e:
        logger.debug(f"Could not parse poetry.lock: {e}")
        return []
    deps = []
    for pkg in data.get("package", []):
        name, version = pkg.get("name"), pkg.get("version")
        source_type = pkg.get("source", {}).get("type")
        if name and version and source_type not in {"git", "url", "directory", "file"}:
            deps.append((name, version))
    return deps


def _parse_cargo_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs for Cargo.lock packages from the public
    crates.io registry. A path or git dependency (or one of the workspace's
    own crates) has no "registry+" source string -- either a different
    source form or no source field at all -- and is skipped.
    """
    try:
        data = tomllib.loads(text)
    except Exception as e:
        logger.debug(f"Could not parse Cargo.lock: {e}")
        return []
    deps = []
    for pkg in data.get("package", []):
        name, version, source = pkg.get("name"), pkg.get("version"), pkg.get("source")
        if name and version and isinstance(source, str) and source.startswith("registry+"):
            deps.append((name, version))
    return deps


def _parse_go_sum(text: str) -> List[Tuple[str, str]]:
    """(module path, version) pairs from a go.sum file's content-hash
    lines. The module path is used as-is as the OSV package name (Go's
    module system IS the registry -- there's no separate package name), and
    the version keeps its "v" prefix, since that's the literal tag Go
    itself resolved and the form OSV's Go ecosystem expects.
    """
    deps = []
    seen = set()
    for line in text.splitlines():
        match = _GO_SUM_RE.match(line.strip())
        if match:
            key = (match.group(1), match.group(2))
            if key not in seen:
                seen.add(key)
                deps.append(key)
    return deps


def _parse_pipfile_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs from a Pipfile.lock's "default" and "develop"
    sections. Unlike the root-only rule for *where* a lockfile is allowed
    to live, a vulnerable entry inside one legitimate lockfile isn't
    excluded just for being a dev/test dependency -- it still runs
    somewhere, if only in CI, and a known vulnerability there is a real
    finding, not noise. Only exactly-pinned ("==...") entries are usable,
    same reasoning as requirements.txt.
    """
    try:
        data = json.loads(text)
    except Exception as e:
        logger.debug(f"Could not parse Pipfile.lock: {e}")
        return []
    deps = []
    for section in ("default", "develop"):
        for name, info in (data.get(section) or {}).items():
            version = info.get("version", "") if isinstance(info, dict) else ""
            if isinstance(version, str) and version.startswith("=="):
                deps.append((name, version[2:]))
    return deps


# (OSV ecosystem, root-level candidate paths, parser) for every lockfile
# this checks. All six happen to overlap with reproducibility.py's
# own "dependency_pinning" candidates, but each needs its own parser --
# requirements.txt and go.sum are line-oriented, Pipfile.lock is JSON, and
# the rest are TOML with three different conventions for telling a
# registry package apart from a git/path/url one.
_LOCKFILE_SPECS: List[Tuple[str, List[str], Any]] = [
    ("PyPI", _REQUIREMENTS_TXT_PATHS, _parse_pinned_pypi_deps),
    ("PyPI", _UV_LOCK_PATHS, _parse_uv_lock),
    ("PyPI", _POETRY_LOCK_PATHS, _parse_poetry_lock),
    ("PyPI", _PIPFILE_LOCK_PATHS, _parse_pipfile_lock),
    ("crates.io", _CARGO_LOCK_PATHS, _parse_cargo_lock),
    ("Go", _GO_SUM_PATHS, _parse_go_sum),
]


class SupplyChainCollector:
    """Collects supply-chain transparency indicators (CASS Report Section 4.3.8)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        repo_url = package.get("repo_url", "")

        ref = self.forge.extract_ref(repo_url)
        if not ref:
            logger.error(f"Could not extract a repo reference from {repo_url}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting supply chain metrics for {ref}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            (release_assets, assets_gap, releases), tree = await asyncio.gather(
                self._fetch_release_assets(client, ref),
                RepoTree.fetch(client, self.forge, ref),
            )
            root_sbom, root_gap = self._check_root_sbom(tree)
            dep_vulns = await self._check_dependency_vulnerabilities(client, ref, tree)

        sbom = self._find_sbom(root_sbom, release_assets, root_gap or assets_gap)
        provenance = self._find_provenance(release_assets, assets_gap)
        root_path = tree.match(_SBOM_ROOT_FILES) if root_sbom else None
        sbom["evidence"] = self._sbom_evidence(sbom, root_path, releases)
        provenance["evidence"] = self._release_evidence(
            provenance, releases, _PROVENANCE_ASSET_HINTS)

        sub_metrics = {
            "sbom_detection": sbom,
            "build_provenance": provenance,
            "dependency_vulnerability_posture": dep_vulns,
            "dependency_freshness": {
                "label": "Dependency Freshness",
                "value": None, "passing": False, "not_collected": True, "not_implemented": True,
            },
        }

        overall = self._compute_overall(sub_metrics)

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "has_sbom": sbom["passing"],
            "has_build_provenance": provenance["passing"],
            "sub_metrics": sub_metrics,
            "overall_score": overall,
        }

    # ------------------------------------------------------------------ #
    # Fetching                                                             #
    # ------------------------------------------------------------------ #

    def _check_root_sbom(self, tree) -> tuple:
        """Returns (html_url_or_None, saw_gap). Resolved against a RepoTree
        (case-insensitive, single fetch) rather than probed one literal path
        at a time -- see METRIC_BLIND_SPOTS.md class F1.
        """
        if tree is COLLECTION_GAP:
            return None, True
        return tree.match_url(_SBOM_ROOT_FILES), False

    async def _fetch_release_assets(
        self, client: httpx.AsyncClient, ref: str
    ) -> tuple:
        """Returns (flat list of {name, url, release}, is_gap, releases). An
        empty list with is_gap=False is a real, confirmed result (no
        releases); is_gap=True means the release list itself couldn't be
        fetched, so an empty list here says nothing trustworthy about
        SBOM/provenance presence. `releases` lists the releases read, as
        {"path": tag, "url"}, including any with no assets, so a report
        can say which were checked.

        Reads each release's "assets" list ({name, browser_download_url}).
        That is GitHub's native shape; GitLabForge.releases() maps GitLab's
        release links onto it.
        """
        releases = await self.forge.releases(client, ref, per_page=_RELEASES_SAMPLE)
        if releases is COLLECTION_GAP:
            return [], True, []

        assets, checked = [], []
        for release in releases or []:
            # GitLab's release page is under _links rather than html_url.
            checked.append({"path": release.get("tag_name", ""),
                            "url": release.get("html_url")
                                   or (release.get("_links") or {}).get("self")})
            for asset in release.get("assets", []) or []:
                name = asset.get("name")
                if name:
                    assets.append({
                        "name": name,
                        "url": asset.get("browser_download_url", ""),
                        "release": release.get("tag_name", ""),
                    })
        return assets, False, checked

    async def _check_dependency_vulnerabilities(
        self, client: httpx.AsyncClient, ref: str, tree
    ) -> Dict[str, Any]:
        """Dependency Vulnerability Posture: known vulnerabilities in the
        project's own pinned dependencies, via OSV.dev's free, unauthenticated
        batch query API -- no Dependabot alert access needed on the target
        repo, unlike GitHub's own vulnerability-alerts API.

        Every lockfile in _LOCKFILE_SPECS present at the repository
        root is read and merged into one query; a repo can have more than
        one (Python bindings pinned via requirements.txt alongside a Rust
        component's Cargo.lock, say). A gap fetching one file doesn't lose
        the ones that were read successfully -- same "a positive finding
        stands regardless of gaps elsewhere" convention as everywhere else
        in this codebase -- but if nothing was found across the files that
        DID come back clean, and something else gapped, that's reported as
        not_collected rather than a confident "no vulnerabilities".
        """
        if tree is COLLECTION_GAP:
            return {"label": "Dependency Vulnerability Posture", "value": None,
                    "passing": False, "not_collected": True}

        found_files: List[str] = []
        all_deps: List[Tuple[str, str, str]] = []
        # For the report: each lockfile read and what it pinned, and the
        # first lockfile each dependency came from.
        lockfiles: List[Dict[str, Any]] = []
        source: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        saw_gap = False
        for ecosystem, paths, parser in _LOCKFILE_SPECS:
            path = tree.match(paths)
            if not path:
                continue
            text = await self.forge.file_content(client, ref, path)
            if text is COLLECTION_GAP:
                saw_gap = True
                continue
            if text is None:
                continue
            found_files.append(path)
            deps = [(ecosystem, name, version) for name, version in parser(text)]
            all_deps.extend(deps)
            lockfile = {"path": path, "url": tree.match_url([path])}
            lockfiles.append({**lockfile, "ecosystem": ecosystem, "pinned": len(deps)})
            for dep in deps:
                source.setdefault(dep, lockfile)

        if not found_files:
            if saw_gap:
                return {"label": "Dependency Vulnerability Posture", "value": None,
                        "passing": False, "not_collected": True}
            return {
                "label": "Dependency Vulnerability Posture", "passing": True,
                "value": "No dependency lockfile found at the repository root",
                "evidence": {"searched": [{
                    "text": "Lockfiles looked for (any capitalization)",
                    "paths": [{"path": p} for _, paths, _ in _LOCKFILE_SPECS for p in paths],
                }]},
            }

        read = {"found": [
            {"text": f"{f['pinned']} pinned {f['ecosystem']} "
                     f"dependenc{'y' if f['pinned'] == 1 else 'ies'}",
             "path": f["path"], "url": f["url"]}
            for f in lockfiles
        ]}
        if not all_deps:
            return {
                "label": "Dependency Vulnerability Posture", "passing": True,
                "value": f"{', '.join(found_files)} has no exactly-pinned/registry "
                         f"dependencies to check",
                "detail": found_files,
                "evidence": read,
            }

        vulnerable = await self._query_osv_batch(client, all_deps)
        if vulnerable is COLLECTION_GAP:
            return {"label": "Dependency Vulnerability Posture", "value": None,
                    "passing": False, "not_collected": True}
        if not vulnerable and saw_gap:
            # Confirmed clean among what was read, but another lockfile's
            # content fetch failed -- it could be hiding the real answer.
            return {"label": "Dependency Vulnerability Posture", "value": None,
                    "passing": False, "not_collected": True}

        # The advisories behind each failing dependency, so a team can see
        # what to upgrade past without querying OSV themselves.
        for ecosystem, name, version, ids in sorted(vulnerable):
            shown = ", ".join(ids[:_VULN_IDS_SHOWN])
            if len(ids) > _VULN_IDS_SHOWN:
                shown += f" and {len(ids) - _VULN_IDS_SHOWN} more"
            read["found"].append({
                "text": f"{name}=={version} ({ecosystem}) with known vulnerabilities"
                        + (f" ({shown})" if shown else ""),
                **source[(ecosystem, name, version)],
            })
        return {
            "label": "Dependency Vulnerability Posture",
            "passing": not vulnerable,
            "value": f"{len(vulnerable)} of {len(all_deps)} pinned dependencies "
                     f"have a known vulnerability",
            "detail": sorted(f"{name}=={version} ({ecosystem})"
                             for ecosystem, name, version, _ in vulnerable) or None,
            "evidence": read,
        }

    async def _query_osv_batch(
        self, client: httpx.AsyncClient, deps: List[Tuple[str, str, str]]
    ):
        """(ecosystem, name, version, vulnerability IDs) for each dep with at
        least one known OSV vulnerability, or COLLECTION_GAP if the query
        itself failed. A dep absent from the result had a confirmed-clean
        scan, same as every other triple not returned. Severity isn't
        fetched -- OSV.dev's batch endpoint returns only vulnerability IDs,
        and a second round of per-ID lookups for detail isn't worth it for a
        boolean pass/fail sub-metric.
        """
        queries = [{"package": {"name": name, "ecosystem": ecosystem}, "version": version}
                   for ecosystem, name, version in deps]
        try:
            resp = await client.post(_OSV_BATCH_URL, json={"queries": queries})
        except Exception as e:
            logger.warning(f"COLLECTION-GAP url={_OSV_BATCH_URL} status=exception reason={e!r}")
            return COLLECTION_GAP
        if resp.status_code != 200:
            logger.warning(f"COLLECTION-GAP url={_OSV_BATCH_URL} status={resp.status_code}")
            return COLLECTION_GAP

        results = resp.json().get("results", [])
        return [(*deps[i], [v.get("id") for v in r["vulns"] if v.get("id")])
                for i, r in enumerate(results) if r.get("vulns")]

    # ------------------------------------------------------------------ #
    # Matching                                                             #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _find_sbom(
        root_url: Optional[str], assets: List[Dict[str, str]], has_gap: bool = False
    ) -> Dict[str, Any]:
        if root_url:
            return {
                "label": "SBOM Detection", "passing": True,
                "value": "Committed to repository", "detail": root_url,
            }
        for asset in assets:
            lower = asset["name"].lower()
            if any(hint in lower for hint in _SBOM_ASSET_HINTS):
                return {
                    "label": "SBOM Detection", "passing": True,
                    "value": f'Published with release {asset["release"]}: {asset["name"]}',
                    "detail": asset["url"],
                }
        if has_gap:
            return {"label": "SBOM Detection", "passing": False,
                     "value": None, "not_collected": True}
        return {"label": "SBOM Detection", "passing": False, "value": "No SBOM found"}

    @staticmethod
    def _find_provenance(assets: List[Dict[str, str]], has_gap: bool = False) -> Dict[str, Any]:
        for asset in assets:
            lower = asset["name"].lower()
            if any(hint in lower for hint in _PROVENANCE_ASSET_HINTS):
                return {
                    "label": "Build Provenance", "passing": True,
                    "value": f'Published with release {asset["release"]}: {asset["name"]}',
                    "detail": asset["url"],
                }
        if has_gap:
            return {"label": "Build Provenance", "passing": False,
                     "value": None, "not_collected": True}
        return {
            "label": "Build Provenance", "passing": False,
            "value": "No build provenance found",
        }

    @classmethod
    def _sbom_evidence(
        cls, sbom: Dict[str, Any], root_path: Optional[str], releases: List[Dict[str, Any]]
    ) -> Dict[str, List]:
        """For the report: the committed SBOM's file, or, with none found,
        the names looked for at the root and the releases checked."""
        if root_path:
            return {"found": [{"text": "SBOM", "path": root_path, "url": sbom.get("detail")}]}
        evidence = cls._release_evidence(sbom, releases, _SBOM_ASSET_HINTS)
        if evidence:
            names = list(dict.fromkeys(p.lower() for p in _SBOM_ROOT_FILES))
            evidence["searched"].insert(0, {
                "text": "SBOM files looked for (any capitalization)",
                "paths": [{"path": p} for p in names],
            })
        return evidence

    @staticmethod
    def _release_evidence(
        result: Dict[str, Any], releases: List[Dict[str, Any]], hints: List[str]
    ) -> Dict[str, List]:
        """For a row matched against release asset names and not found: the
        releases whose assets were checked, and the name fragments that
        would have matched. Nothing when found (the value names the asset)
        or when the release list couldn't be read."""
        if result.get("passing") or result.get("not_collected"):
            return {}
        return {"searched": [{
            "text": f"Asset names containing {', '.join(hints)} looked for in the "
                    f"latest releases",
            "paths": releases,
        }]}

    # ------------------------------------------------------------------ #
    # Scoring                                                              #
    # ------------------------------------------------------------------ #

    def _compute_overall(self, sub_metrics: Dict[str, Any]) -> Dict[str, Any]:
        """Score only what was actually measured.

        Mirrors the convention in collaboration.py / orchestrator.yaml:
        an indicator that can't be automated is dropped from the average
        rather than counted as a failure (CASS §3.5).
        """
        scorable = {k: v for k, v in sub_metrics.items() if not v.get("not_collected")}
        score = sum(1 for v in scorable.values() if v.get("passing"))
        max_score = len(scorable)
        return {
            "score": score,
            "max_score": max_score,
            "percentage": round(score / max_score * 100, 2) if max_score else 0.0,
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        sub_metrics = {
            "sbom_detection": {"label": "SBOM Detection", "value": None, "passing": False},
            "build_provenance": {"label": "Build Provenance", "value": None, "passing": False},
            "dependency_vulnerability_posture": {
                "label": "Dependency Vulnerability Posture",
                "value": None, "passing": False, "not_collected": True,
            },
            "dependency_freshness": {
                "label": "Dependency Freshness",
                "value": None, "passing": False, "not_collected": True, "not_implemented": True,
            },
        }
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "has_sbom": False,
            "has_build_provenance": False,
            "sub_metrics": sub_metrics,
            "overall_score": {"score": 0, "max_score": 2, "percentage": 0.0},
        }
