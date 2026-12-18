"""
Accessibility / Portability Collector (CASS Report Section 4.3.5)

Detects the presence of portable build systems and container configurations
that allow software to run across diverse computing environments.

Checks (per the report):
  - Container images     : Dockerfile, Singularity / Apptainer definition files
  - Portable build tools : CMakeLists.txt, Spack recipe (package.py), Conda
                           recipe (meta.yaml / environment.yml), Makefile,
                           Autoconf (configure.ac / configure.in)
  - Python packaging     : pyproject.toml, setup.py, setup.cfg
  - Documentation        : INSTALL, INSTALL.md

The score is the two rows this collector fills (Portable Build System,
Container Availability), each passing on any one alternative; the categories
record every alternative found, for the report.
"""

import asyncio
import httpx
import logging
import re
from typing import Any, Dict, List, Optional

from collectors.common import (
    _VENDORED_DIR, COLLECTION_GAP, CONTAINER_FILE_PATTERNS, NON_BUILD_PATH, RepoTree,
    RetryingTransport, readme_container_image,
)
from forge.interface import Forge

logger = logging.getLogger(__name__)

# E4S builds its Docker / Singularity images (ecpe4s/e4s-cpu and the GPU
# variants) from these Spack environments, so a package listed here is
# available as a container even without a recipe in its own repository.
_E4S_ENVIRONMENT = ("https://raw.githubusercontent.com/E4S-Project/e4s/HEAD/"
                    "environments/x86_64/gnu/cpu/spack.yaml")
_E4S_SPEC = re.compile(r"^\s*-\s*([a-z0-9][\w-]*)", re.M)
_E4S_ENVIRONMENT_PAGE = ("https://github.com/E4S-Project/e4s/blob/HEAD/"
                         "environments/x86_64/gnu/cpu/spack.yaml")
_e4s_specs: Optional[set] = None
_e4s_lock = asyncio.Lock()

# Each category maps a human-readable label to candidate file paths, matched
# case-insensitively against a RepoTree (see base.py).
_CHECKS: Dict[str, Dict[str, List[str]]] = {
    "containers": {
        "Docker": ["Dockerfile", "docker/Dockerfile", ".docker/Dockerfile"],
        "Singularity / Apptainer": [
            "Singularity",
            "singularity/Singularity",
            "Apptainer",
            "apptainer/Apptainer",
        ],
    },
    "build_systems": {
        "CMake": ["CMakeLists.txt"],
        "Spack": ["package.py", "spack/package.py"],
        "Conda": [
            "meta.yaml",
            "conda/meta.yaml",
            "recipe/meta.yaml",
            "environment.yml",
            "environment.yaml",
        ],
        "Autoconf": ["configure.ac", "configure.in"],
        "Makefile": [
            "Makefile", "makefile", "GNUmakefile", "Makefile.in", "GNUmakefile.in",
            # Autotools projects (open-mpi/ompi, pmodels/mpich, and four
            # other portfolio repos) ship Makefile.am, the automake source,
            # not a literal Makefile/GNUmakefile.
            "Makefile.am",
        ],
    },
    "python_packaging": {
        "pyproject.toml": ["pyproject.toml"],
        "setup.py": ["setup.py"],
        "setup.cfg": ["setup.cfg"],
    },
    "install_docs": {
        "INSTALL": ["INSTALL", "INSTALL.md", "INSTALL.rst", "INSTALL.txt"],
    },
}


# Where a labelled build system is looked for below the root when the root
# has none: a CMake or Autoconf build one directory down (llvm/, src/), and a
# Spack recipe in Spack's repository layout or a Spack environment anywhere.
# These count for the same label, so the scored category and the row agree.
_NON_BUILD_DIR = r"(?!(?:tests?|examples?|docs?|data|tutorials?|benchmarks?|demos?|sphinx)/)"
_NON_BUILD_PATH = NON_BUILD_PATH
_BUILD_BELOW_ROOT = {
    "CMake": rf"^{_NON_BUILD_DIR}[^/.][^/]*/CMakeLists\.txt$",
    "Spack": r"(?:^|/)packages/[^/]+/package\.py$|(?:^|/)spack\.yaml$",
    "Autoconf": rf"^{_NON_BUILD_DIR}[^/.][^/]*/configure\.(?:ac|in)$",
}
# Other portable build and install paths, in order of preference: other
# build systems, a configure script, and a root installation script -- which
# the report names alongside build systems.
_OTHER_BUILD_PATTERNS = [
    ("Meson", r"^meson\.build$"),
    ("Fortran Package Manager", r"^fpm\.toml$"),
    ("Autoconf / configure", rf"^(?:{_NON_BUILD_DIR}[^/.][^/]*/)?configure$"),
    ("Install script", r"^(?:install|build)\.sh$"),
]
# The same, in words, for the report's "not found" line.
_OTHER_BUILD_LOOKED_FOR = ("a CMakeLists.txt or configure.ac one directory down, a Spack recipe or "
                           "spack.yaml anywhere, a root meson.build or fpm.toml, a configure script at "
                           "the root or one directory down, or a root install.sh or build.sh")

# Labels also searched across the whole tree when no candidate path matches.
_TREE_PATTERNS = {
    ("containers", label): pattern
    for label, pattern in CONTAINER_FILE_PATTERNS.items() if label != "docker-compose"
}
# A Python package kept below the root, as a C++ project's bindings often are
# (bindings/python/pyproject.toml). Not one under tests, examples or docs.
_TREE_PATTERNS.update({
    ("python_packaging", name): rf"(?:^|/){re.escape(name)}$"
    for name in _CHECKS["python_packaging"]
})

class AccessibilityCollector:
    """Detects portable build systems and container configs (Section 4.3.5)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        repo_url = package.get("repo_url", "")

        ref = self.forge.extract_ref(repo_url)
        if not ref:
            logger.error(f"Could not extract a repo reference from {repo_url}")
            return self._empty_result(repo_name)

        logger.info(f"Checking accessibility / portability for {ref}")

        e4s_names = pyproject_read = None
        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            tree = await RepoTree.fetch(client, self.forge, ref)
            result = self._scan(tree, repo_name, ref)
            if tree is not COLLECTION_GAP and tree.truncated:
                await self._probe_main_dir(client, ref, result)
            if not result["has_portable_build_system"] and tree is not COLLECTION_GAP:
                other = self._other_build(tree, ref)
                if other:
                    result["has_portable_build_system"] = True
                    result["other_build"] = other
            if not result["has_container"] and tree is not COLLECTION_GAP:
                image, e4s_names = await self._e4s_image(client, ref, package)
                if image:
                    result["has_container"] = True
                    result["container_image"] = image
            if not result["has_container"] and tree is not COLLECTION_GAP:
                # A published image the README names (pcms: ghcr.io/scorec/pcms),
                # the evidence 4.3.3 Containerization also credits.
                readme = await self.forge.readme(client, ref)
                image = readme_container_image(readme if isinstance(readme, str) else None)
                if image:
                    result["has_container"] = True
                    result["container_image"] = f"Published container image ({image})"
            if not result["has_portable_build_system"] and tree is not COLLECTION_GAP:
                package, pyproject_read = await self._python_package(client, ref, result)
                if package:
                    result["has_portable_build_system"] = True
                    result["python_package"] = package
        result["overall_score"] = self._row_score(result)
        if tree is not COLLECTION_GAP:
            result["row_evidence"] = self._row_evidence(result, e4s_names, pyproject_read)
        return result

    @staticmethod
    def _row_evidence(result: Dict[str, Any], e4s_names: Optional[List[str]],
                      pyproject_read: Optional[str]) -> Dict[str, Dict]:
        """What the two 4.3.5 rows built from this collector found and where
        they looked, for the report. The dashboard formatter builds these rows
        itself, so they are keyed by row label here.

        The rows name what was found (CMake, Docker) but not the file, so
        that is what's added; a row that didn't pass lists what would have
        counted and where. Only called with a tree, so every search named
        here ran.
        """
        cats = result["categories"]

        def found_files(category: str) -> List[Dict[str, Any]]:
            details = cats[category]["details"]
            return [{"text": label, "path": details[label]["file"], "url": details[label]["url"]}
                    for label in cats[category]["found"]]

        def root_files(*categories: str) -> List[Dict[str, str]]:
            return [{"path": p} for c in categories for paths in _CHECKS[c].values() for p in paths]

        build: Dict[str, List] = {"found": found_files("build_systems")}
        if not result["has_portable_build_system"]:
            build["missing"] = [{"text": "A portable build system (looked for: "
                                         + ", ".join(_CHECKS["build_systems"])
                                         + " files, listed below; " + _OTHER_BUILD_LOOKED_FOR
                                         + "; a pip-installable Python package)"}]
            if pyproject_read:
                build["missing"].append({"text": f"A [build-system] or [project] table in {pyproject_read}"})
            build["searched"] = [{"text": "Build and packaging files looked for (any capitalization)",
                                  "paths": root_files("build_systems", "python_packaging")}]

        container: Dict[str, List] = {"found": found_files("containers")}
        image = result.get("container_image") or ""
        if image.startswith("Published container image"):
            container["found"].append({"text": f"{image}, named in the README", "path": "README"})
        elif image:
            container["found"].append({"text": "Listed in the E4S image environment",
                                       "path": "E4S-Project/e4s spack.yaml", "url": _E4S_ENVIRONMENT_PAGE})
        if not result["has_container"]:
            container["missing"] = [{"text": "A container recipe (looked for: a Dockerfile or Containerfile, "
                                             "or a Singularity or Apptainer definition, anywhere in the "
                                             "project's own code)"}]
            container["searched"] = [{"text": "Container file paths tried first (any capitalization)",
                                      "paths": root_files("containers")}]
            # No names means nothing was looked for: the E4S environment
            # couldn't be read (None), or Spack has no recipe for this
            # repository ([]).
            if e4s_names:
                container["searched"].append({
                    "text": "Spack package names looked for in the E4S image environment",
                    "paths": [{"path": n} for n in e4s_names]})

        return {
            "portable_build": {"label": "Portable Build System Detection", "evidence": build},
            "container": {"label": "Container Availability Assessment", "evidence": container},
        }

    async def _e4s_image(self, client: httpx.AsyncClient, ref: str,
                         package: Optional[Dict[str, Any]] = None) -> tuple:
        """(image, names): image is "E4S container image (Spack package
        <name>)" when the project's Spack recipe is in the E4S image
        environment, else None; names are the Spack package names looked
        for, or None if the environment couldn't be read, so that no lookup
        is claimed."""
        global _e4s_specs
        async with _e4s_lock:
            if _e4s_specs is None:
                try:
                    resp = await client.get(_E4S_ENVIRONMENT)
                except httpx.HTTPError:
                    return None, None
                if resp.status_code != 200:
                    return None, None
                _e4s_specs = set(_E4S_SPEC.findall(resp.text.split("specs:", 1)[-1]))
        if package is not None and "spack_match" in package:
            # The orchestrator ran Spack, which matched this repository to
            # its recipe, or found it has none (then there's nothing to
            # look for in the image).
            match = package["spack_match"]
            if match is None:
                names = []
            else:
                names = [match["name"]]
        else:
            # The same recipe lookup the collaboration collector uses: the
            # catalog entry's spack_package, the repo's own name, then
            # recipes whose URLs are this repository.
            from collectors.ecosystem.collaboration import CollaborationCollector
            owner, _, repo = ref.rpartition("/")
            names = [repo.lower()] + await CollaborationCollector(self.forge)._main_spack_recipe(
                client, owner, repo)
            spack_package = (package or {}).get("spack_package")
            if isinstance(spack_package, str) and spack_package.strip():
                names.insert(0, spack_package.strip())
            names = list(dict.fromkeys(names))
        for name in names:
            if name in _e4s_specs:
                return f"E4S container image (Spack package {name})", names
        return None, names

    @staticmethod
    def _packaging_file(tree, pattern: str) -> Optional[str]:
        """Shallowest file matching pattern in the project's own code,
        outside its tests, examples and docs."""
        hits = [p for p in tree.find(pattern)
                if not _VENDORED_DIR.search(p) and not _NON_BUILD_PATH.search(p)]
        return min(hits, key=lambda p: (p.count("/"), p), default=None)

    @staticmethod
    def _build_file(tree, pattern: str, ref: str) -> Optional[str]:
        """The project's main file matching pattern below the root, or None.

        Shallowest first; among equals, a monorepo's main directory -- the
        one the repository is named for (llvm/ in llvm-project) or src/ --
        rather than the alphabetically first subproject (bolt/)."""
        hits = [p for p in tree.find(pattern)
                if not _VENDORED_DIR.search(p) and not _NON_BUILD_PATH.search(p)]
        repo = ref.rpartition("/")[2].lower()

        def main_dir(path: str) -> bool:
            top = path.split("/", 1)[0].lower()
            return (top in (repo, "src", "source")
                    or bool(re.match(re.escape(top) + r"[-_.]", repo)))
        return min(hits, key=lambda p: (p.count("/"), not main_dir(p), p), default=None)

    async def _probe_main_dir(self, client: httpx.AsyncClient, ref: str, result: Dict[str, Any]) -> None:
        """A truncated tree can stop before the directory a monorepo is
        named for (llvm-project's listing ends in libc/, before llvm/), so a
        CMake build found below the root is replaced by that directory's,
        read directly, when it has one."""
        cmake = result["categories"]["build_systems"]["details"].get("CMake", {})
        if "/" not in (cmake.get("file") or ""):
            return
        repo = ref.rpartition("/")[2]
        for name in dict.fromkeys([repo, re.split(r"[-_.]", repo)[0]]):
            path = f"{name}/CMakeLists.txt"
            if path.lower() == cmake["file"].lower():
                return
            if await self.forge.raw_text(client, ref, path):
                cmake.update(file=path, url=self.forge.web_url(ref, path))
                return

    @classmethod
    def _other_build(cls, tree, ref: str = "") -> Optional[str]:
        """A portable build or install path none of the build-system labels
        covers, described with its file, or None."""
        for label, pattern in _OTHER_BUILD_PATTERNS:
            hit = cls._build_file(tree, pattern, ref)
            if hit:
                return f"{label} ({hit})"
        return None

    async def _python_package(
        self, client: httpx.AsyncClient, ref: str, result: Dict[str, Any]
    ) -> tuple:
        """(the file that makes the project pip-installable or None, the
        pyproject.toml read for it or None).

        A pip-installable package is the portable, cross-platform install for
        a Python project, which otherwise has none of the listed build
        systems. A pyproject.toml counts only if it declares a build or
        project table; many hold nothing but tool settings (ruff, black)
        for a C++ codebase.
        """
        details = result["categories"].get("python_packaging", {}).get("details", {})
        if details.get("setup.py", {}).get("exists"):
            return details["setup.py"]["file"], None
        path = details.get("pyproject.toml", {}).get("file")
        if not path:
            return None, None
        text = await self.forge.file_content(client, ref, path)
        if not text:
            return None, None
        return (path if re.search(r"^\[(?:build-system|project)\]", text, re.M) else None), path

    def _scan(
        self,
        tree,
        repo_name: str,
        ref: str,
    ) -> Dict[str, Any]:
        """Resolved against a RepoTree (or COLLECTION_GAP) rather than probed
        one literal path at a time -- see METRIC_BLIND_SPOTS.md class F1/F2.
        """
        category_results: Dict[str, Any] = {}

        for category, items in _CHECKS.items():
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
                    matched_path = (self._packaging_file(tree, pattern)
                                    if category == "python_packaging" else tree.find_owned(pattern))
                    url = tree.url_for(matched_path) if matched_path else None
                if not matched_path and category == "build_systems" and label in _BUILD_BELOW_ROOT:
                    matched_path = self._build_file(tree, _BUILD_BELOW_ROOT[label], ref)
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
            category_results[category] = {
                "found": found,
                "missing": missing,
                "not_collected": not_collected,
                "details": details,
                "count_found": len(found),
                "count_total": count_total,
                "percentage": round(len(found) / count_total * 100, 1) if count_total else None,
            }

        result = {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "has_container": bool(category_results["containers"]["found"]),
            "has_portable_build_system": bool(category_results["build_systems"]["found"]),
            "categories": category_results,
        }
        result["overall_score"] = self._row_score(result)
        return result

    @staticmethod
    def _row_score(result: Dict[str, Any]) -> Dict[str, Any]:
        """Score the two 4.3.5 rows this collector fills, each passing on any
        one of its alternatives, exactly as the dashboard renders them.

        The categories list every alternative found, but a project needs one
        build system and one container route, not all of them: scoring the
        fraction of every listed file held a CMake project near 9%.
        """
        cats = result["categories"]
        rows = {
            "portable_build": ("Portable Build System Detection",
                               result["has_portable_build_system"], "build_systems"),
            "container": ("Container Availability Assessment", result["has_container"], "containers"),
        }
        sub = {}
        for key, (label, passing, category) in rows.items():
            sub[key] = {"label": label, "passing": bool(passing)}
            # A tree that couldn't be read is a gap, not a miss.
            if not passing and cats.get(category, {}).get("not_collected"):
                sub[key]["not_collected"] = True
        scored = [v for v in sub.values() if not v.get("not_collected")]
        score = sum(1 for v in scored if v["passing"])
        return {
            "score": score if scored else None,
            "max_score": len(scored),
            "percentage": round(score / len(scored) * 100, 1) if scored else None,
            "sub_scores": sub,
            **({"status": "not_collected"} if not scored else {}),
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "has_container": False,
            "has_portable_build_system": False,
            "categories": {},
            "overall_score": {"score": 0, "max_score": 0, "percentage": 0.0},
        }
