"""
Reproducibility Collector (CASS Report Section 4.3.3)

Measures a project's ability to produce consistent, verifiable results by
checking for:
  - Containers       : Dockerfile, docker-compose, Singularity / Apptainer
  - Dependency locks : pip lock files, Poetry, Conda-lock, Cargo, Go, etc.
  - FAIR4RS metadata : CITATION.cff, codemeta.json, .zenodo.json
  - Release versioning: whether GitHub releases follow semver (x.y.z) or
                       calendar versioning (26.09, 2024.05)

Semantic versioning is the one "Moderate" step — it requires a GitHub
releases API call rather than a simple file-existence check.
"""

import asyncio
import httpx
import logging
import re
import tomllib
from typing import Any, Dict, List, Optional

from collectors.quality.usability import README_SECTION_TERMS, readme_covers
from collectors.common import (
    COLLECTION_GAP, CONTAINER_FILE_PATTERNS, ENVIRONMENT_SPEC_PATTERN, LOCKFILES, RepoTree,
    RetryingTransport, readme_container_image, requirements_pins,
)
from forge.interface import Forge

logger = logging.getLogger(__name__)

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")

# Calendar versioning (YY.MM or YYYY.MM, optional patch), which several CASS
# projects release on -- AMReX tags 26.09 monthly on schedule. Strict
# three-component semver read that as no versioning discipline at all.
_CALVER_RE = re.compile(r"^v?(\d{2}|\d{4})\.(\d{1,2})(?:\.\d+)?(?:[-+].*)?$")

# A compact all-numeric date tag (flang-compiler/flang: flang_20190329),
# once the project-name prefix below has been stripped.
_COMPACT_DATE_RE = re.compile(r"^\d{8}$")

# Bare major.minor (OpenACCV-V: v3.0; CODARcode/Chimbuko: v7.0) -- a real,
# deliberate versioning discipline, just without a patch component. Checked
# last since it would also match the leading two components of a genuine
# semver/calver tag if those didn't already match first.
_MAJOR_MINOR_RE = re.compile(r"^\d+\.\d+$")

# The version core of a tag: a run of digits and internal separators that
# starts and ends on a digit (so a trailing non-numeric suffix like papi's
# "-t" or "b2" pre-release marker is excluded), or a single digit run.
_TAG_VERSION_CORE_RE = re.compile(r"\d[\d._-]*\d|\d+")


def _normalize_tag(tag: str) -> str:
    """Strip a project-name prefix and normalize hyphen/underscore-separated
    numeric groups to dots, so a prefixed tag reads the same as a bare
    version string.

    A fixed list of exact-format regexes rejected any tag that wasn't
    already bare digits-and-dots, which is the exception rather than the
    rule in this portfolio: llvm tags llvmorg-23.1.1, Trilinos tags
    trilinos-release-17-2-1 (hyphens as the version separator, not dots),
    and papi tags papi-7-2-0-t (a trailing non-version suffix). All three
    normalize to a recognizable scheme once the prefix is gone and hyphens
    read as dots.
    """
    match = _TAG_VERSION_CORE_RE.search(tag)
    if not match:
        return tag
    return re.sub(r"[-_]", ".", match.group(0))


def _versioning_scheme(tag: str) -> Optional[str]:
    """"semver", "calver", "major.minor", or None for a tag matching none."""
    normalized = _normalize_tag(tag)
    if _SEMVER_RE.match(normalized):
        return "semver"
    if _CALVER_RE.match(normalized):
        return "calver"
    if _COMPACT_DATE_RE.match(normalized):
        return "calver"
    if _MAJOR_MINOR_RE.match(normalized):
        return "major.minor"
    return None


# File-presence categories: label -> candidate paths
_FILE_CHECKS: Dict[str, Dict[str, List[str]]] = {
    "containers": {
        "Dockerfile": ["Dockerfile", "docker/Dockerfile", ".docker/Dockerfile"],
        "docker-compose": ["docker-compose.yml", "docker-compose.yaml"],
        "Singularity / Apptainer": [
            "Singularity",
            "singularity/Singularity",
            "Apptainer",
            "apptainer/Apptainer",
        ],
    },
    # The same list 4.3.8 reads, so the two sections agree on what a lockfile is.
    "dependency_pinning": dict(LOCKFILES),
    "fair4rs_metadata": {
        "CITATION.cff": ["CITATION.cff"],
        "codemeta.json": ["codemeta.json"],
        "Zenodo metadata": [".zenodo.json", "zenodo.json"],
    },
    # Documentation telling someone how to rebuild the software as released.
    # Reproducibility that isn't written down can't be followed by anyone else.
    "reproducibility_docs": {
        "Install / build guide": [
            "INSTALL.md", "INSTALL", "INSTALL.txt", "BUILD.md", "BUILDING.md",
            "docs/install.md", "docs/installation.md", "doc/install.md",
            "docs/INSTALL.md", "release_docs/INSTALL", "release_docs/INSTALL.md",
        ],
        "Release / build notes": [
            "CHANGELOG.md", "CHANGELOG", "NEWS.md", "RELEASE.txt",
            "release_docs/CHANGELOG.md", "release_docs/RELEASE.txt",
            "docs/changelog.md", "HISTORY.md",
        ],
        # Dockerfile is deliberately absent: the "containers" category already
        # scores it, and counting it twice would inflate the section.
        "Environment specification": [
            "environment.yml", "environment.yaml", "spack.yaml", "spack.lock",
            ".devcontainer/devcontainer.json", ".devcontainer.json",
        ],
    },
}

# Labels also searched across the whole tree when no candidate path matches.
_TREE_PATTERNS = {
    ("containers", "Dockerfile"): CONTAINER_FILE_PATTERNS["Docker"],
    ("containers", "docker-compose"): CONTAINER_FILE_PATTERNS["docker-compose"],
    ("containers", "Singularity / Apptainer"): CONTAINER_FILE_PATTERNS["Singularity / Apptainer"],
    ("reproducibility_docs", "Environment specification"): ENVIRONMENT_SPEC_PATTERN,
}

# Where each tree-wide search above looked, in words, for the report.
_TREE_SEARCHES = {
    ("containers", "Dockerfile"):
        "a Dockerfile or Containerfile (or a variant such as Dockerfile.cuda, or *.dockerfile) "
        "anywhere outside vendored directories",
    ("containers", "docker-compose"):
        "a compose.yml or docker-compose.yml anywhere outside vendored directories",
    ("containers", "Singularity / Apptainer"):
        "a Singularity or Apptainer file (or a variant), or a .def file naming either, "
        "anywhere outside vendored directories",
    ("reproducibility_docs", "Environment specification"):
        "environment*.yml or conda-env*.yml (not under docs/), spack.yaml, spack.lock, "
        ".devcontainer, .uberenv_config.json, shell.nix, flake.nix, pixi.toml, or a Spack "
        "package recipe, anywhere outside vendored directories",
}

_SCHEME_NAMES = {"semver": "semantic versions", "calver": "calendar versions",
                 "major.minor": "major.minor versions"}


def _found_item(label: str, detail: Dict[str, Any]) -> Dict[str, Any]:
    """A found file as a report evidence item. The label is kept only when
    the file's name doesn't already say it (Zenodo metadata, .zenodo.json)."""
    path = detail.get("file") or ""
    item: Dict[str, Any] = {"path": path, "url": detail.get("url")}
    if label.lower() != path.rsplit("/", 1)[-1].lower():
        item["text"] = label
    return item


def _searched_files(category: str, labels: List[str], text: str) -> List[Dict[str, Any]]:
    """Where `labels` were looked for: the candidate paths, then any
    tree-wide search."""
    searched = [{"text": text, "paths": [{"path": p} for label in labels
                                         for p in _FILE_CHECKS[category][label]]}]
    for label in labels:
        where = _TREE_SEARCHES.get((category, label))
        if where:
            searched.append({"text": f"{label} also looked for", "paths": [{"path": where}]})
    return searched


def _file_evidence(category: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Evidence for a row that passes on any one file of a category: the
    files found, or else what was looked for and where. Labels that gapped
    sit in not_collected rather than missing, so nothing is claimed for them."""
    found = [_found_item(label, result["details"][label]) for label in result.get("found", [])]
    if found:
        return {"found": found}
    labels = result.get("missing", [])
    if not labels:
        return {}
    return {"missing": [{"text": ", ".join(labels)}],
            "searched": _searched_files(category, labels, "Paths checked (any capitalization)")}


def _versioning_evidence(semver: Dict[str, Any]) -> Dict[str, Any]:
    """The tags that carried a version, by scheme, or else the tags read."""
    if semver.get("not_collected"):
        return {}
    tags = [t for t in semver.get("tags_checked", semver.get("example_tags", [])) if t]
    by_scheme: Dict[str, List[str]] = {}
    for tag in tags:
        scheme = _versioning_scheme(tag)
        if scheme:
            by_scheme.setdefault(scheme, []).append(tag)
    if by_scheme:
        return {"found": [{"text": f"{', '.join(t)} ({_SCHEME_NAMES[s]})"}
                          for s, t in by_scheme.items()]}
    searched = []
    if semver.get("source") == "tags":
        # No releases at all, which is what sent the check to tags.
        searched.append({"text": "Published releases", "paths": []})
        searched.append({"text": "Tags checked instead", "paths": [{"path": t} for t in tags]})
    else:
        searched.append({"text": "Tags of the most recent releases checked",
                         "paths": [{"path": t} for t in tags]})
    return {
        "missing": [{"text": "a version in any tag checked (x.y.z, a calendar version "
                             "such as 26.09 or 2024.05.1, or major.minor)"}],
        "searched": searched,
    }


def _environment_evidence(
    pinning: Dict[str, Any], docs: Dict[str, Any], managed: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Environment Management passes on a lockfile, managed dependencies or
    an environment specification, so its evidence spans both categories."""
    found = [_found_item(label, pinning["details"][label]) for label in pinning.get("found", [])]
    env = docs.get("details", {}).get("Environment specification", {})
    if env.get("exists"):
        found.append(_found_item("Environment specification", env))
    if found:
        return {"found": found}
    if pinning.get("not_collected") or not pinning.get("missing"):
        return {}
    searched = _searched_files("dependency_pinning", pinning["missing"],
                               "Lockfile paths checked (any capitalization)")
    if managed is not None:
        # A manifest that couldn't be read wasn't checked, so the line would
        # undercount; leave it out rather than say less was there.
        if not managed["manifests_unread"]:
            searched.append({
                "text": f"Root manifests read for version constraints "
                        f"({', '.join(_VERSIONED_MANIFESTS)})",
                "paths": managed["manifests"],
            })
        dependabot = managed["dependabot"]
        if dependabot:
            ecosystems = ", ".join(dependabot["ecosystems"]) or "no package ecosystem"
            searched.append({"text": f"Dependabot configuration read (it updates only {ecosystems})",
                             "paths": [{"path": dependabot["path"], "url": dependabot["url"]}]})
        elif not managed["dependabot_present"]:
            searched.append({"text": f"Dependabot configuration ({', '.join(_DEPENDABOT_PATHS)})",
                             "paths": []})
    if "Environment specification" in docs.get("missing", []):
        searched += _searched_files("reproducibility_docs", ["Environment specification"],
                                    "Environment specification paths checked (any capitalization)")
    missing = [{"text": "a lockfile, a manifest that constrains dependency versions, "
                        "Dependabot updating the project's own dependencies, or an "
                        "environment specification"}]
    unpinned = pinning["details"].get("pip lock (requirements.txt)", {}).get("unpinned")
    if unpinned:
        missing.append({"text": f"exact (==) pins for every requirement: only {unpinned['pinned']} "
                                f"of {unpinned['total']} are pinned, so it isn't a lock",
                        "path": unpinned["path"], "url": unpinned["url"]})
    return {"missing": missing, "searched": searched}


# Dependency management shown by content rather than by a lockfile: a
# manifest that constrains versions, or Dependabot keeping the software's own
# dependencies current (not just CI actions or pre-commit hooks).
_PEP508_VERSION = re.compile(r"(?:===?|>=|<=|~=|!=|<|>)\s*\d|\s@\s")
_VERSION_SPEC = re.compile(r"^\s*(?:[<>=~^!]=?\s*)?\d")


def _versioned_dependencies(name: str, text: str) -> bool:
    """Whether a root manifest constrains any dependency's version."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    if name == "pyproject.toml":
        # PEP 621 requirement strings ("numpy>=1.26"), and Poetry tables
        # ({numpy = "^1.26"}); python itself isn't a dependency.
        reqs = data.get("project", {}).get("dependencies", [])
        if any(isinstance(r, str) and _PEP508_VERSION.search(r.split(";")[0]) for r in reqs):
            return True
        poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
        return any(k.lower() != "python" and _VERSION_SPEC.search(v if isinstance(v, str) else str(v.get("version", "")))
                   for k, v in poetry.items() if isinstance(v, (str, dict)))
    if name == "fpm.toml":
        # A dependency pinned to a tag, revision or version.
        return any(isinstance(v, dict) and ({"tag", "rev", "version"} & v.keys())
                   for v in data.get("dependencies", {}).values())
    if name == "Project.toml":
        # Julia [compat] bounds other than julia itself.
        return any(k != "julia" for k in data.get("compat", {}))
    return False


_VERSIONED_MANIFESTS = ["pyproject.toml", "fpm.toml", "Project.toml"]
_DEPENDABOT_PATHS = [".github/dependabot.yml", ".github/dependabot.yaml"]
_DEPENDABOT_CI_ONLY = {"github-actions", "pre-commit", "docker", "docker-compose", "devcontainers"}


def reproducibility_rows(categories: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The five 4.3.3 rows, each a plain pass or fail on any one qualifying
    item. The collector scores these and the dashboard renders them, so the
    section's "Score: x/5" and the percentage in the Quality score agree.

    `not_collected` is set when the row's evidence couldn't be read; a row
    that didn't pass on such evidence isn't a confirmed miss.
    """
    def category(key: str) -> tuple:
        # Absent, or every candidate gapped (no percentage), is unmeasured.
        cat = categories.get(key) or {}
        gap = not cat or bool(cat.get("not_collected")) or cat.get("percentage", 0) is None
        return list(cat.get("found", [])), gap

    fair, fair_gap = category("fair4rs_metadata")
    containers, containers_gap = category("containers")
    pinning, pinning_gap = category("dependency_pinning")
    docs, docs_gap = category("reproducibility_docs")
    env = categories.get("reproducibility_docs", {}).get("details", {}).get("Environment specification", {})
    env_spec = [env["file"]] if env.get("exists") and env.get("file") else []
    semver = categories.get("semantic_versioning", {})
    tags = semver.get("example_tags") or []

    def row(key, label, passing, detail, gap):
        return {"key": key, "label": label, "passing": bool(passing),
                "detail": ", ".join(detail) or None, "not_collected": gap}

    return [
        row("fair4rs_metadata", "FAIR4RS Compliance Assessment", fair, fair, fair_gap),
        row("containers", "Containerization Excellence", containers, containers, containers_gap),
        row("semantic_versioning", "Version Control Best Practices", semver.get("uses_semver"),
            tags[:2], not semver or bool(semver.get("not_collected"))),
        # A lockfile or managed dependencies, or an environment specification
        # (Spack env, conda environment, devcontainer): the report's
        # "dependency management practices, environment specification".
        row("environment", "Environment Management", pinning or env_spec,
            pinning + env_spec, pinning_gap),
        row("reproducibility_docs", "Reproducibility Documentation", docs, docs, docs_gap),
    ]


def _refresh(category: Dict[str, Any]) -> None:
    """Recount a file category after an item was credited outside the scan."""
    category["count_found"] = len(category["found"])
    category["percentage"] = 100.0 if category["found"] else 0.0


class ReproducibilityCollector:
    """Collects reproducibility indicators (CASS Report Section 4.3.3)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        repo_url = package.get("repo_url", "")

        ref = self.forge.extract_ref(repo_url)
        if not ref:
            logger.error(f"Could not extract a repo reference from {repo_url}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting reproducibility metrics for {ref}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            tree, semver = await asyncio.gather(
                RepoTree.fetch(client, self.forge, ref),
                self._check_semantic_versioning(client, ref),
            )
            categories = {**self._scan_files(tree), "semantic_versioning": semver}
            pinning = categories["dependency_pinning"]
            containers = categories["containers"]
            docs = categories["reproducibility_docs"]
            managed_read = None
            readme_read = False
            if tree is not COLLECTION_GAP:
                await self._drop_unpinned_requirements(client, ref, pinning)
                if not pinning["found"]:
                    managed, managed_read = await self._managed_dependencies(client, ref, tree)
                    for label, path in managed:
                        pinning["found"].append(label)
                        pinning["details"][label] = {"exists": True, "file": path, "url": tree.url_for(path)}
                    _refresh(pinning)
                install_missing = "Install / build guide" in docs["missing"]
                readme_text = None
                if install_missing or not containers["found"]:
                    readme_text = await self.forge.readme(client, ref)
                if not containers["found"]:
                    await self._container_image(client, ref, package, containers, readme_text)
                if install_missing:
                    readme_read = isinstance(readme_text, str)
                    if readme_text and readme_covers(readme_text, "Installation"):
                        docs["missing"].remove("Install / build guide")
                        docs["found"].append("Install / build guide")
                        docs["details"]["Install / build guide"] = {
                            "exists": True, "file": "README (installation section)",
                            "url": f"https://{self.forge.host}/{ref}"}
                        _refresh(docs)
        overall = self._compute_overall(categories)

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "has_container": bool(categories["containers"]["found"]),
            "has_dependency_pinning": bool(categories["dependency_pinning"]["found"]),
            "has_fair4rs_metadata": bool(categories["fair4rs_metadata"]["found"]),
            "has_reproducibility_docs": bool(categories["reproducibility_docs"]["found"]),
            "uses_semantic_versioning": semver["uses_semver"],
            "categories": categories,
            "rows": reproducibility_rows(categories),
            "overall_score": overall,
            # The dashboard formatter builds 4.3.3's rows itself, so the evidence the
            # per-package report shows under them is keyed by row label here.
            "row_evidence": self._row_evidence(categories, managed_read, readme_read),
        }

    @staticmethod
    def _row_evidence(
        categories: Dict[str, Any], managed_read: Optional[Dict[str, Any]], readme_read: bool,
    ) -> Dict[str, Dict]:
        """What each 4.3.3 row found and where it looked, for the report.

        The dashboard names what was found but not the file it was found in,
        and says nothing when a row fails; a team needs the paths tried to
        know where to put theirs.
        """
        docs = categories["reproducibility_docs"]
        docs_evidence = _file_evidence("reproducibility_docs", docs)
        if readme_read and not docs.get("found"):
            docs_evidence.setdefault("missing", []).append({
                "text": "an installation section in the README (a heading or link text: "
                        f"{README_SECTION_TERMS['Installation']})"})
        return {
            "fair4rs_metadata": {
                "label": "FAIR4RS Compliance Assessment",
                "evidence": _file_evidence("fair4rs_metadata", categories["fair4rs_metadata"]),
            },
            "containers": {
                "label": "Containerization Excellence",
                "evidence": _file_evidence("containers", categories["containers"]),
            },
            "semantic_versioning": {
                "label": "Version Control Best Practices",
                "evidence": _versioning_evidence(categories["semantic_versioning"]),
            },
            "environment": {
                "label": "Environment Management",
                "evidence": _environment_evidence(
                    categories["dependency_pinning"], docs, managed_read),
            },
            "reproducibility_docs": {"label": "Reproducibility Documentation",
                                     "evidence": docs_evidence},
        }

    # ------------------------------------------------------------------ #
    # File scanning                                                        #
    # ------------------------------------------------------------------ #

    def _scan_files(self, tree) -> Dict[str, Any]:
        """Resolved against a RepoTree (or COLLECTION_GAP) rather than probed
        one literal path at a time -- see METRIC_BLIND_SPOTS.md class F2.
        A candidate list can only match spellings someone thought to write
        down; matching against the whole tree, case-insensitively, catches
        e.g. AMReX's GNUmakefile.in and the 23/20 portfolio repos whose
        dependency-pinning/container files sit at an unenumerated path.
        """
        results: Dict[str, Any] = {}

        for category, items in _FILE_CHECKS.items():
            found: List[str] = []
            missing: List[str] = []
            not_collected: List[str] = []
            details: Dict[str, Any] = {}

            for label, paths in items.items():
                if tree is COLLECTION_GAP:
                    not_collected.append(label)
                    details[label] = {"not_collected": True}
                    continue
                matched_path = tree.match(paths)
                url = tree.match_url(paths) if matched_path else None
                pattern = _TREE_PATTERNS.get((category, label))
                if not matched_path and pattern:
                    matched_path = tree.find_owned(pattern)
                    url = tree.url_for(matched_path) if matched_path else None
                if matched_path:
                    found.append(label)
                    details[label] = {
                        "exists": True,
                        "file": matched_path,
                        "url": url,
                    }
                    logger.debug(f"  {category}/{label}: {matched_path}")
                else:
                    missing.append(label)
                    details[label] = {"exists": False}

            count_total = len(items) - len(not_collected)
            results[category] = {
                "found": found,
                "missing": missing,
                "not_collected": not_collected,
                "details": details,
                "count_found": len(found),
                "count_total": count_total,
                # Alternatives: any one of them meets the category.
                "percentage": (100.0 if found else 0.0) if count_total else None,
            }

        return results

    async def _managed_dependencies(
        self, client: httpx.AsyncClient, ref: str, tree
    ) -> tuple:
        """(label, path) for root manifests that constrain dependency
        versions, and for Dependabot configured for the software's own
        package ecosystem; and what was read to decide, for the report."""
        found = []
        read: Dict[str, Any] = {"manifests": [], "manifests_unread": False,
                                "dependabot": None, "dependabot_present": False}
        for name in _VERSIONED_MANIFESTS:
            path = tree.match([name])
            if path:
                text = await self._file_text(client, ref, path)
                if text:
                    read["manifests"].append({"path": path, "url": tree.url_for(path)})
                else:
                    read["manifests_unread"] = True
                if text and _versioned_dependencies(name, text):
                    found.append(("Versioned dependency manifest", path))
                    break
        path = tree.match(_DEPENDABOT_PATHS)
        if path:
            read["dependabot_present"] = True
            text = await self._file_text(client, ref, path)
            ecosystems = set(re.findall(r"package-ecosystem:\s*[\"']?([\w-]+)", text or ""))
            if text:
                read["dependabot"] = {"path": path, "url": tree.url_for(path),
                                      "ecosystems": sorted(ecosystems)}
            if ecosystems - _DEPENDABOT_CI_ONLY:
                found.append(("Dependabot dependency updates", path))
        return found, read

    async def _file_text(self, client: httpx.AsyncClient, ref: str, path: str) -> Optional[str]:
        text = await self.forge.file_content(client, ref, path)
        return text or None

    async def _drop_unpinned_requirements(
        self, client: httpx.AsyncClient, ref: str, pinning: Dict[str, Any]
    ) -> None:
        """A requirements.txt is a lock only when every requirement in it is
        exactly pinned, the same rule 4.3.8 checks vulnerabilities by;
        `numpy>=1.20` leaves the installed version open."""
        label = "pip lock (requirements.txt)"
        if label not in pinning["found"]:
            return
        detail = pinning["details"][label]
        text = await self.forge.file_content(client, ref, detail["file"])
        pinning["found"].remove(label)
        if text is COLLECTION_GAP:
            pinning["not_collected"].append(label)
            pinning["details"][label] = {"not_collected": True}
        else:
            pins, total = requirements_pins(text or "")
            if total and len(pins) == total:
                pinning["found"].append(label)
                return
            pinning["missing"].append(label)
            pinning["details"][label] = {"exists": False, "unpinned": {
                "path": detail["file"], "url": detail.get("url"),
                "pinned": len(pins), "total": total}}
        _refresh(pinning)

    async def _container_image(
        self, client: httpx.AsyncClient, ref: str, package: Dict[str, Any],
        containers: Dict[str, Any], readme_text: Optional[str],
    ) -> None:
        """Credit a published image when the repository has no container
        recipe: one the README tells users to pull, or the E4S image when
        the project's Spack recipe is in it -- the same E4S rule 4.3.5
        Container Availability applies, so the two rows agree."""
        image = readme_container_image(readme_text if isinstance(readme_text, str) else None)
        if image:
            label = f"Published container image ({image})"
            containers["details"][label] = {"exists": True, "file": "README",
                                            "url": f"https://{self.forge.host}/{ref}"}
        else:
            from collectors.quality.accessibility import AccessibilityCollector, _E4S_ENVIRONMENT_PAGE
            label, _ = await AccessibilityCollector(self.forge)._e4s_image(client, ref, package)
            if not label:
                return
            containers["details"][label] = {"exists": True, "file": "E4S-Project/e4s spack.yaml",
                                            "url": _E4S_ENVIRONMENT_PAGE}
        containers["found"].append(label)
        _refresh(containers)

    # ------------------------------------------------------------------ #
    # Semantic versioning (GitHub releases API)                           #
    # ------------------------------------------------------------------ #

    async def _check_semantic_versioning(
        self, client: httpx.AsyncClient, ref: str, sample: int = 5
    ) -> Dict[str, Any]:
        """The newest `sample` releases, counting version tags that have no
        release object (the same merge 4.2.3 uses). The tags API lists in
        name order, not date order: omega_h's first tags are v9.17.x from
        2018 while it now tags scorec-v11.x."""
        releases = await self.forge.releases(client, ref, per_page=20)
        if releases is COLLECTION_GAP:
            return {
                "uses_semver": False, "releases_checked": 0, "semver_count": 0,
                "example_tags": [], "not_collected": True,
            }
        releases = list(releases or [])
        named = {r.get("tag_name") for r in releases}
        dated = releases + [t for t in await self.forge.version_tags(client, ref)
                            if t.get("tag_name") not in named]
        if not dated:
            # Confirmed no formal releases or dated version tags -- fall back
            # to whatever tags there are.
            return await self._check_tags(client, ref, sample)

        # Dated by the earlier of publish date and the tagged commit's date,
        # as 4.2.3 does: upcxx back-filled its whole release history in
        # 2026, which put upcxx-2023.3.0 first by publish date.
        dated.sort(key=lambda r: min((d for d in (r.get("published_at"), r.get("created_at")) if d),
                                     default=""), reverse=True)
        tags = [r.get("tag_name", "") for r in dated[:sample]]
        return {**self._summarize_tags(tags), "source": "releases" if releases else "tags"}

    async def _check_tags(
        self, client: httpx.AsyncClient, ref: str, sample: int
    ) -> Dict[str, Any]:
        tags_data = await self.forge.tags(client, ref, per_page=sample)
        if tags_data is COLLECTION_GAP:
            return {
                "uses_semver": False, "releases_checked": 0, "semver_count": 0,
                "example_tags": [], "not_collected": True,
            }

        tags = [t.get("name", "") for t in tags_data or []]
        return {**self._summarize_tags(tags), "source": "tags"}

    @staticmethod
    def _summarize_tags(tags: List[str]) -> Dict[str, Any]:
        """Whether the tags follow a recognized release-versioning scheme.

        The `uses_semver`/`semver_count` keys are kept as-is for the
        dashboard, but now count calendar versioning too; `scheme` says which
        one was actually seen.
        """
        schemes = [s for s in (_versioning_scheme(t) for t in tags) if s]
        return {
            "uses_semver": len(schemes) > 0,
            "releases_checked": len(tags),
            "semver_count": len(schemes),
            "scheme": schemes[0] if schemes else None,
            "example_tags": tags[:3],
            "tags_checked": tags,
        }

    # ------------------------------------------------------------------ #
    # Scoring                                                              #
    # ------------------------------------------------------------------ #

    def _compute_overall(self, categories: Dict[str, Any]) -> Dict[str, Any]:
        """The share of the five rows that pass. A row that couldn't be
        measured is left out rather than counted as a fail (CASS §3.5)."""
        rows = reproducibility_rows(categories)
        measured = [r for r in rows if r["passing"] or not r["not_collected"]]
        if not measured:
            return {"score": None, "max_score": 100.0, "percentage": None, "status": "not_collected"}
        pct = round(sum(r["passing"] for r in measured) / len(measured) * 100, 1)
        return {
            "score": pct,
            "max_score": 100.0,
            "percentage": pct,
            "rows_passing": sum(r["passing"] for r in measured),
            "rows_measured": len(measured),
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "has_container": False,
            "has_dependency_pinning": False,
            "has_fair4rs_metadata": False,
            "has_reproducibility_docs": False,
            "uses_semantic_versioning": False,
            "categories": {},
            "overall_score": {"score": 0.0, "max_score": 100.0, "percentage": 0.0},
        }
