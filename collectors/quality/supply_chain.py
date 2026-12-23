"""
Software Supply Chain Integrity Collector (CASS Report Section 4.3.8)

Checks the transparency and verifiability of a project's build and
distribution pipeline:
  - SBOM Detection                : an SPDX/CycloneDX bill of materials,
                                     committed to the repository root or
                                     published as a release asset
  - Build Provenance              : a SLSA / in-toto / Sigstore attestation
                                     published alongside a release, or with
                                     the container images a GitHub workflow
                                     pushes (SBOM Detection too)
  - Dependency Vulnerability Posture : known vulnerabilities in the
                                     project's own pinned dependencies, via
                                     OSV.dev's free batch query API -- no
                                     Dependabot alert access needed on the
                                     target repo, unlike GitHub's own
                                     vulnerability-alerts API. Reads the
                                     root-level lockfiles in
                                     collectors.common.LOCKFILES (the list
                                     4.3.3 uses) that _LOCKFILE_PARSERS can
                                     parse. With no lockfile, or nothing in
                                     one it can check, the row is reported
                                     as not measured rather than passed.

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

import yaml

from collectors.common import COLLECTION_GAP, LOCKFILES, RepoTree, RetryingTransport, requirements_pins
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

_WORKFLOW_PATH = r"^\.github/workflows/[^/]+\.ya?ml$"
_MAX_WORKFLOWS = 40


def _enabled(value: Any) -> bool:
    """A workflow input that is on: true, or an expression or mode string
    (`mode=max`), but not false or empty."""
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() not in ("", "false", "0")


def _workflow_attestations(text: str) -> set:
    """"sbom" and/or "provenance", for each a workflow publishes: an image
    pushed by docker/build-push-action with that input on, or GitHub's
    attest-build-provenance / attest-sbom actions."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return set()
    kinds = set()
    jobs = data.get("jobs") if isinstance(data, dict) else None
    for job in (jobs or {}).values():
        for step in (job.get("steps") if isinstance(job, dict) else None) or []:
            if not isinstance(step, dict):
                continue
            action = str(step.get("uses") or "").split("@", 1)[0].lower()
            inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
            if action == "docker/build-push-action" and _enabled(inputs.get("push")):
                kinds.update(k for k in ("sbom", "provenance") if _enabled(inputs.get(k)))
            elif action == "actions/attest-build-provenance":
                kinds.add("provenance")
            elif action == "actions/attest-sbom":
                kinds.add("sbom")
    return kinds

_RELEASES_SAMPLE = 5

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
    Ranges (>=, ~=), bare names, VCS/URL requirements and pip options are
    skipped -- real dependencies, just not ones a single-version query can
    check."""
    return requirements_pins(text)[0]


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


def _parse_gemfile_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs from a Gemfile.lock's GEM section: its specs
    are indented four spaces as `name (version)`, their own dependencies
    six. GIT and PATH sections aren't published gems."""
    deps, in_gem = [], False
    for line in text.splitlines():
        if line and not line[0].isspace():
            in_gem = line.strip() == "GEM"
            continue
        match = re.match(r"^ {4}([A-Za-z0-9][\w.-]*) \(([^)\s]+)\)$", line) if in_gem else None
        if match:
            # A platform suffix (nokogiri 1.16.0-x86_64-linux) isn't part of the version.
            deps.append((match.group(1), re.sub(r"-(?:x86|arm|aarch|universal|java|x64)[\w-]*$", "",
                                               match.group(2))))
    return deps


def _parse_pixi_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs for pixi.lock's PyPI packages downloaded from a
    package index. Its conda packages are left out: OSV has no conda
    ecosystem to check them against."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        logger.debug(f"Could not parse pixi.lock: {e}")
        return []
    deps = []
    for pkg in (data or {}).get("packages") or []:
        url = pkg.get("pypi") if isinstance(pkg, dict) else None
        name, version = (pkg.get("name"), pkg.get("version")) if url else (None, None)
        if name and version and isinstance(url, str) and url.startswith("https://"):
            deps.append((name, str(version)))
    return list(dict.fromkeys(deps))


def _parse_package_lock(text: str) -> List[Tuple[str, str]]:
    """(name, version) pairs from an npm package-lock.json (lockfile v2/v3
    "packages"), skipping the root project and linked workspace packages."""
    try:
        data = json.loads(text)
    except ValueError as e:
        logger.debug(f"Could not parse package-lock.json: {e}")
        return []
    deps = []
    for path, info in (data.get("packages") or {}).items():
        if not path or not isinstance(info, dict) or info.get("link"):
            continue
        name = info.get("name") or path.rsplit("node_modules/", 1)[-1]
        if info.get("version"):
            deps.append((name, info["version"]))
    return list(dict.fromkeys(deps))


# OSV ecosystem and parser for each lockfile in collectors.common.LOCKFILES
# this can read. Lockfiles without one (yarn.lock, conda-lock, pdm.lock,
# Manifest.toml, renv.lock) are still recognized, so the row says one was
# found instead of claiming there is none.
_LOCKFILE_PARSERS: Dict[str, Tuple[str, Any]] = {
    "pip lock (requirements.txt)": ("PyPI", _parse_pinned_pypi_deps),
    "uv.lock": ("PyPI", _parse_uv_lock),
    "Poetry lock": ("PyPI", _parse_poetry_lock),
    "Pipfile.lock": ("PyPI", _parse_pipfile_lock),
    "pixi.lock": ("PyPI", _parse_pixi_lock),
    "Cargo.lock": ("crates.io", _parse_cargo_lock),
    "go.sum": ("Go", _parse_go_sum),
    "Gemfile.lock": ("RubyGems", _parse_gemfile_lock),
    "package-lock.json": ("npm", _parse_package_lock),
}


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
            if tree is not COLLECTION_GAP and not (sbom["passing"] and provenance["passing"]):
                await self._apply_workflow_attestations(client, ref, tree, sbom, provenance)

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

        Every lockfile in collectors.common.LOCKFILES present at the repository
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
        unparsed: List[str] = []
        for label, paths in LOCKFILES.items():
            path = tree.match(paths)
            if not path:
                continue
            if label not in _LOCKFILE_PARSERS:
                unparsed.append(path)
                continue
            ecosystem, parser = _LOCKFILE_PARSERS[label]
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
        all_deps = list(dict.fromkeys(all_deps))

        if not found_files and not unparsed:
            if saw_gap:
                return {"label": "Dependency Vulnerability Posture", "value": None,
                        "passing": False, "not_collected": True}
            # Nothing to check isn't a clean result: no mark, not scored.
            return {
                "label": "Dependency Vulnerability Posture", "passing": False, "unmeasured": True,
                "value": "Not measured: no dependency lockfile at the repository root",
                "evidence": {"searched": [{
                    "text": "Lockfiles looked for (any capitalization)",
                    "paths": [{"path": p} for paths in LOCKFILES.values() for p in paths],
                }]},
            }

        read = {"found": [
            {"text": f"{f['pinned']} pinned {f['ecosystem']} "
                     f"dependenc{'y' if f['pinned'] == 1 else 'ies'}",
             "path": f["path"], "url": f["url"]}
            for f in lockfiles
        ] + [{"text": "a lockfile this can't read yet", "path": p, "url": tree.match_url([p])}
             for p in unparsed]}
        if not all_deps:
            if saw_gap:
                return {"label": "Dependency Vulnerability Posture", "value": None,
                        "passing": False, "not_collected": True}
            return {
                "label": "Dependency Vulnerability Posture", "passing": False, "unmeasured": True,
                "value": f"Not measured: {', '.join(found_files + unparsed)} has no exactly-pinned "
                         f"registry dependencies this can check",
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

    async def _apply_workflow_attestations(
        self, client: httpx.AsyncClient, ref: str, tree,
        sbom: Dict[str, Any], provenance: Dict[str, Any],
    ) -> None:
        """Pass SBOM Detection / Build Provenance on a GitHub workflow that
        publishes them with the images it pushes (docker/build-push-action
        with `sbom: true` / `provenance: true`) or with
        GitHub's attest actions. Those land in the registry, not among the
        release assets."""
        paths = sorted(tree.find(_WORKFLOW_PATH))[:_MAX_WORKFLOWS]
        found: Dict[str, str] = {}
        unread = False
        for path in paths:
            text = await self.forge.raw_text(client, ref, path)
            if text is None:
                unread = True
                continue
            for kind in _workflow_attestations(text):
                found.setdefault(kind, path)
        for kind, result, label in (("sbom", sbom, "SBOM"), ("provenance", provenance, "provenance")):
            if result["passing"]:
                continue
            path = found.get(kind)
            if path:
                url = tree.url_for(path)
                result.clear()
                result.update({
                    "label": "SBOM Detection" if kind == "sbom" else "Build Provenance",
                    "passing": True,
                    "value": f"Published with container images by {path}",
                    "detail": url,
                    "evidence": {"found": [{"text": f"{label} attestation in a CI workflow",
                                            "path": path, "url": url}]},
                })
            elif unread and not result.get("not_collected"):
                # A workflow that couldn't be read may be the one that publishes it.
                result.update({"value": None, "not_collected": True, "evidence": {}})
            elif paths and result.get("evidence", {}).get("searched") is not None:
                result["evidence"]["searched"].append({
                    "text": "Workflows read for docker/build-push-action sbom/provenance "
                            "inputs and the actions/attest-* actions",
                    "paths": [{"path": p, "url": tree.url_for(p)} for p in paths],
                })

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
        names = {a["name"].lower() for a in assets}
        for asset in assets:
            lower = asset["name"].lower()
            # A Sigstore bundle published beside the file it attests, named
            # after it (tool-23.1.8-Linux-X64.tar.xz.jsonl).
            companion = lower.endswith(".jsonl") and lower[:-len(".jsonl")] in names
            if companion or any(hint in lower for hint in _PROVENANCE_ASSET_HINTS):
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
        scorable = {k: v for k, v in sub_metrics.items()
                    if not v.get("not_collected") and not v.get("unmeasured")}
        score = sum(1 for v in scorable.values() if v.get("passing"))
        max_score = len(scorable)
        return {
            "score": score,
            "max_score": max_score,
            "percentage": round(score / max_score * 100, 2) if max_score else None,
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        """Nothing could be looked up: every row is a gap, not a fail."""
        sub_metrics = {
            "sbom_detection": {
                "label": "SBOM Detection", "value": None, "passing": False, "not_collected": True,
            },
            "build_provenance": {
                "label": "Build Provenance", "value": None, "passing": False, "not_collected": True,
            },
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
            "overall_score": {"score": None, "max_score": 0, "percentage": None},
        }
