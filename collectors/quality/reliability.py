"""
Reliability Collector (CASS Report Section 4.3.1 — Reliability and Robustness)

Fills the three sub-metrics StaticAnalysisCollector and TestCoverageCollector do
not cover:

  - Advanced Static Analysis    : defect-finding tools beyond CodeQL
  - CERT Guidelines Compliance  : secure-coding practice indicators
  - Reliability Trend Analysis  : defect reports over two comparable windows

Enhanced Security Analysis (CodeQL) and Test Coverage Excellence stay with their
existing collectors.

Two honesty notes. "CERT Guidelines Compliance" is reported as *practice
indicators* — hardening flags, sanitizers, an explicit CERT/MISRA reference —
not as conformance, which needs an audit against the guideline set. And the
trend needs the project to label defects: HDF5 labels by component and has no
bug label at all, so the row says the trend cannot be measured rather than
reporting a meaningless 0 vs 0.
"""

import asyncio
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from collectors.common import (
    _VENDORED_DIR, COLLECTION_GAP, RepoTree, RetryingTransport, get_threshold,
)
from collectors.common import excerpt, readme_source
from forge.interface import Forge

logger = logging.getLogger(__name__)

# Configuration files that mean a defect-finding tool is wired in. Style linters
# are deliberately absent — dev_tooling.py scores those, and formatting is not
# the same concern as defect detection. Type checkers (mypy, Pyright) and the
# Bandit security scanner are included: they find defects in Python code the
# way clang-tidy and Cppcheck do in C/C++, which the list otherwise covers
# exclusively.
_ANALYSIS_CONFIGS = {
    "SonarQube/SonarCloud": ["sonar-project.properties", ".sonarcloud.properties"],
    "clang-tidy": [".clang-tidy"],
    "Cppcheck": [".cppcheck-suppressions", "cppcheck-suppressions.txt"],
    "Semgrep": [".semgrep.yml", ".semgrep.yaml", ".semgrepignore"],
    "DeepSource": [".deepsource.toml"],
    "Codacy": [".codacy.yml", ".codacy.yaml"],
    "Coverity": [".coverity.yml", "cov-int"],
    "mypy": ["mypy.ini", ".mypy.ini"],
    "Pyright": ["pyrightconfig.json"],
    "Bandit": [".bandit"],
}

# CERT has no secure-coding standard for these, and compiler hardening flags
# don't apply to them, so a project written mainly in one is marked not
# applicable rather than failed when no indicators are found. A list of
# exclusions rather than of compiled languages, because GitHub's primary
# language often misreports C/C++ repositories whose bulk is IR, docs or data
# ("LLVM", "HTML", "Gnuplot").
_CERT_NOT_APPLICABLE = {"python", "jupyter notebook", "r", "julia", "javascript", "typescript", "matlab"}

# GitHub's primary language is the byte majority, which notebooks distort:
# xolotl is a C++ code whose 6.4 MB of notebooks outweigh 2.9 MB of C++, so
# it was reported as a Jupyter Notebook project. CERT still applies when C or
# C++ is at least this share of the code; notebook bytes (mostly embedded
# output) are left out of the total.
_CERT_LANGUAGES = {"c", "c++", "cuda", "objective-c", "objective-c++"}
_CERT_MIN_SHARE = 0.25
_NOT_CODE_LANGUAGES = {"jupyter notebook"}

# Hosted analysis services leave no config file in the tree; a README badge
# for this repository is the evidence the project is registered with one.
# {repo} is filled with owner/repo (or its underscore form) where the badge
# URL names the repository.
_ANALYSIS_BADGES = {
    "CodeFactor": r"codefactor\.io/repository/github/{repo}\b",
    "SonarQube/SonarCloud": r"sonarcloud\.io/(?:api/project_badges|summary|dashboard)\S*?{repo_}\b",
    "Codacy": r"app\.codacy\.com/(?:gh/{repo}|project/badge/Grade/)",
    "DeepSource": r"deepsource\.io/gh/{repo}\b",
    "Coverity": r"scan\.coverity\.com/projects/",
}

# Tool and sanitizer names to look for inside CI workflow definitions.
_ANALYSIS_IN_CI = {
    "SonarQube/SonarCloud": re.compile(r"\bsonar(?:cloud|qube|-scanner)?\b", re.I),
    "Coverity": re.compile(r"\bcoverity\b", re.I),
    "Cppcheck": re.compile(r"\bcppcheck\b", re.I),
    "Semgrep": re.compile(r"\bsemgrep\b", re.I),
    "clang-tidy": re.compile(r"\bclang-tidy\b", re.I),
    "scan-build": re.compile(r"\bscan-build\b", re.I),
    "Flawfinder": re.compile(r"\bflawfinder\b", re.I),
    "Sanitizers": re.compile(r"-fsanitize=|\b(?:asan|ubsan|tsan|msan)\b", re.I),
    "mypy": re.compile(r"\bmypy\b", re.I),
    "Pyright": re.compile(r"\bpyright\b", re.I),
    "Bandit": re.compile(r"\bbandit\b", re.I),
}

# Workflows whose names suggest analysis are read first; the rest of the
# request budget then fills with whatever workflows remain (see
# _read_analysis_workflows). Previously this was the ONLY thing read, which
# meant a repo naming its per-compiler CI jobs generically -- AMReX's gcc.yml,
# clang.yml, cuda.yml, hip.yml -- had zero of its workflows read at all
# (METRIC_BLIND_SPOTS.md class F4). "check" is deliberately absent from the
# hint: it matched linkchecker, markdown-link-check and review-checklist,
# which used to consume the whole (smaller) budget on its own.
_ANALYSIS_WORKFLOW_HINT = re.compile(
    r"(analy|lint|scan|secur|sanitiz|tidy|sonar|coverity|codeql|nightly|asan|ubsan)", re.I
)
_MAX_ANALYSIS_WORKFLOWS = 25
# GitHub Actions workflows and GitLab CI files (the root file and the
# .gitlab/ files it typically includes).
_WORKFLOW_FILES = r"^(?:\.github/workflows/.*|\.gitlab-ci|\.gitlab/.*)\.ya?ml$"

# Build-configuration files likely to carry hardening settings.
_BUILD_FILES = ["CMakeLists.txt", "configure.ac", "Makefile.am", "meson.build"]

# Larger projects keep compiler flags out of the root build file -- AMReX's
# live in Tools/CMake/, HDF5's in config/flags/. Rather than guessing which
# directories to list, any file anywhere in the tree whose name suggests
# flags is read.
_FLAG_FILE_HINT = re.compile(r"(sanitiz|warn|flag|harden|secur)", re.I)
# Compiler-setup modules carry flags too, under names the hint above never
# matches -- SUNDIALS sets -Werror and -fsanitize=address in
# cmake/SundialsSetupCompilers.cmake. Read after the stronger hints, so
# they can't crowd those out of the cap.
_COMPILER_FILE_HINT = re.compile(
    r"setup[-_]?compilers?|compiler[-_]?(?:flags|options|settings|warnings)", re.I
)
# CMake's generated build tree, sometimes committed by accident (TAU ships
# CMakeFiles/3.22.1/CMakeCXXCompiler.cmake) -- not the project's settings.
_GENERATED_CMAKE_DIR = re.compile(r"(?:^|/)CMakeFiles/")
_MAX_FLAG_FILES = 6

_HARDENING_MARKERS = {
    # CMAKE_COMPILE_WARNING_AS_ERROR is CMake's native switch (3.24+).
    "Warnings as errors": re.compile(r"-Werror\b|COMPILE_WARNING_AS_ERROR\b|WARNINGS_AS_ERRORS\b"),
    "Fortify source": re.compile(r"_FORTIFY_SOURCE", re.I),
    "Stack protector": re.compile(r"-fstack-protector", re.I),
    # Also the CMake options projects expose for them
    # (SUNDIALS_ENABLE_ADDRESS_SANITIZER, ENABLE_UBSAN, ...).
    "Sanitizers": re.compile(
        r"-fsanitize=|(?:\b\w*(?:ADDRESS|MEMORY|LEAK|THREAD|UNDEFINED(?:_BEHAVIOR)?)_SANITIZER"
        r"|ENABLE_[AUMT]SAN)\b(?![ \t]*=[ \t]*[\"']?(?:OFF|FALSE|NO|0)\b)",
        re.I,
    ),
    "CERT / MISRA reference": re.compile(r"\b(?:CERT[- ]?C\b|MISRA)\b", re.I),
}
# What each marker matches, in words, for the report's "not found" lines.
_HARDENING_LOOKED_FOR = {
    "Warnings as errors": "-Werror, CMAKE_COMPILE_WARNING_AS_ERROR or a WARNINGS_AS_ERRORS option",
    "Fortify source": "_FORTIFY_SOURCE",
    "Stack protector": "-fstack-protector",
    "Sanitizers": "-fsanitize=, or an option such as ADDRESS_SANITIZER or ENABLE_ASAN",
    "CERT / MISRA reference": "CERT C or MISRA named",
}

# Comment lines in CMake, YAML, shell, Makefiles and configure.ac, and
# trailing " # ..." comments. A commented-out option is not a setting: dyninst
# was credited with sanitizers for "#  opts+=\"-DENABLE_TSAN=OFF \"".
_COMMENT = re.compile(r"(?m)^[ \t]*(?:#|dnl\b).*$|[ \t]#[ \t].*$")

# Labels projects use for defect reports, across the conventions in common use.
# Used when the repository's own labels can't be listed (GitLab answers an
# anonymous label listing with 401): HPCToolkit labels with GitLab's scoped
# "type::bug". GitHub search caps a query at 256 characters, so the list
# stays short.
_DEFECT_LABELS = ["bug", "defect", "crash", "regression", "type: bug", "type::bug",
                  "kind/bug", "kind::bug", "type/bug", "bug report"]

# GitHub issue *types* are a native field, separate from labels, and are what
# several of these projects actually use. HDF5 carries no bug label at all but
# has 479 Bug-typed issues, so a label-only query reported it as unmeasurable.
_DEFECT_ISSUE_TYPES = ["Bug", "Defect"]

# A repository's own labels are matched by shape rather than exact spelling:
# projects write "type-bug", "is:bug", "kind/bug", "Bug". Negations
# ("not-a-bug", "no bug") are excluded; "bugfix" and "debugger" don't match.
_BUG_LABEL = re.compile(
    r"(?:^|[\s:/_.-])(?:bugs?|defects?|regressions?|crash(?:es)?)(?:[\s_-]*reports?)?$", re.I)
_NEGATED_LABEL = re.compile(r"(?:^|[\s:/_-])(?:not|no|non)(?:[\s_-]|$)", re.I)
_MAX_LABEL_PAGES = 3

_TREND_WINDOW_DAYS = 365


def _url(tree, path: str) -> Optional[str]:
    return tree.url_for(path) if isinstance(tree, RepoTree) else None


def _strip_comments(text: str) -> str:
    """`text` with comments blanked, keeping line breaks so match offsets
    still point at the right lines for an excerpt."""
    return _COMMENT.sub("", text)


def _cert_applies(language: Optional[str], languages: Any) -> bool:
    """Whether CERT's C/C++ guidance applies. Only a primary language in
    _CERT_NOT_APPLICABLE can rule it out, and then only if the language
    breakdown (when there is one) doesn't show substantial C or C++."""
    if not language or language.lower() not in _CERT_NOT_APPLICABLE:
        return True
    if not isinstance(languages, dict):
        return False
    sizes = {k.lower(): v for k, v in languages.items() if isinstance(v, (int, float))}
    total = sum(v for k, v in sizes.items() if k not in _NOT_CODE_LANGUAGES)
    c_family = sum(v for k, v in sizes.items() if k in _CERT_LANGUAGES)
    return total > 0 and c_family / total >= _CERT_MIN_SHARE


def _binomial_tail(recent: int, total: int, direction: str) -> float:
    """One-sided p-value for `recent` of `total` defect reports falling in the
    recent window, if the defect rate were unchanged (each report equally
    likely to land in either window)."""
    ks = range(recent, total + 1) if direction == "increasing" else range(0, recent + 1)
    return sum(math.comb(total, k) for k in ks) / 2 ** total


class ReliabilityCollector:
    """Collects static-analysis, hardening and defect-trend signals (Section 4.3.1)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        ref = self.forge.extract_ref(package.get("repo_url", ""))
        if not ref:
            logger.error(f"Could not extract a repo reference from {package.get('repo_url')}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting reliability metrics for {repo_name}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            tree = await RepoTree.fetch(client, self.forge, ref)
            workflows, workflows_gap = await self._read_analysis_workflows(client, ref, tree)
            results = await asyncio.gather(
                self._find_analysis_tools(tree, workflows),
                self._find_hardening(client, ref, tree, workflows),
                self._defect_trend(client, ref),
                self._analysis_badges(client, ref),
                return_exceptions=True,
            )
            language = package.get("language")
            # Only needed to overturn a primary language CERT doesn't cover.
            languages = (await self.forge.languages(client, ref)
                         if language and language.lower() in _CERT_NOT_APPLICABLE else None)

        if isinstance(results[0], Exception):
            logger.warning(f"COLLECTION-GAP category=analysis_tools reason=exception:{results[0]!r}")
            tools, tools_gap, tool_sources = [], True, {}
        else:
            tools, tools_gap, tool_sources = results[0]
        # None when the README couldn't be read, so no badge search is claimed.
        badges = results[3] if isinstance(results[3], dict) else None
        readme = readme_source(tree)
        if badges:
            tools = sorted(set(tools) | set(badges))
            for tool, badge in badges.items():
                tool_sources.setdefault(tool, {"text": f"{tool} badge", **readme, "quote": badge})

        if isinstance(results[1], Exception):
            logger.warning(f"COLLECTION-GAP category=hardening reason=exception:{results[1]!r}")
            hardening, hardening_gap, hardening_seen = [], True, {"found": [], "read": []}
        else:
            hardening, hardening_gap, hardening_seen = results[1]

        if isinstance(results[2], Exception):
            logger.warning(f"COLLECTION-GAP category=defect_trend reason=exception:{results[2]!r}")
            trend = {"measurable": False, "recent": 0, "previous": 0,
                     "direction": None, "not_collected": True}
        else:
            trend = results[2]

        tools_gap = tools_gap or workflows_gap
        hardening_gap = hardening_gap or workflows_gap

        overall = self._calculate_score(
            tools, hardening, trend, tools_gap, hardening_gap,
            language=language, languages=languages)
        workflows_read = [{"path": p, "url": _url(tree, p)} for p, _ in workflows]
        self._add_evidence(
            overall["sub_scores"], workflows_read,
            [tool_sources[t] for t in tools if t in tool_sources],
            [readme] if badges is not None else [],
            hardening_seen, trend,
            workflows_listed=len(tree.find(_WORKFLOW_FILES)) if isinstance(tree, RepoTree) else None,
        )
        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "analysis_tools": tools,
            "hardening": hardening,
            "defect_trend": trend,
            "overall_score": overall,
        }

    @staticmethod
    def _add_evidence(
        sub: Dict[str, Dict], workflows_read: List[Dict], tools_found: List[Dict],
        readme_read: List[Dict], hardening_seen: Dict, trend: Dict,
        workflows_listed: Optional[int] = 0,
    ) -> None:
        """What each 4.3.1 row found and where it looked, for the report.

        A row that didn't pass also lists what would have counted and every
        file read, so a team can see where to put it; a gapped row claims no
        search, since the gap may be where the thing was.
        """
        def looked(entry: Dict) -> bool:
            return not entry["passing"] and not entry.get("not_collected")

        workflows_searched = {"text": "CI workflows read", "paths": workflows_read}
        # A row left unscored because not every workflow was read still
        # says why, and what was read in full -- just not that the thing is
        # missing, since an unread file may hold it.
        if workflows_listed is None:
            unscored_note = {"text": "Not scored: the repository's file list couldn't be fetched."}
        elif workflows_listed > _MAX_ANALYSIS_WORKFLOWS:
            unscored_note = {"text": f"Not scored: {len(workflows_read)} of the {workflows_listed} CI "
                                     f"workflow files were read (at most {_MAX_ANALYSIS_WORKFLOWS} "
                                     "are), and one not read may hold what this row looks for."}
        else:
            unscored_note = {"text": "Not scored: a CI workflow or build file couldn't be read, "
                                     "and it may hold what this row looks for."}

        analysis = sub["advanced_static_analysis"]
        evidence: Dict[str, List] = {"found": tools_found}
        if looked(analysis):
            tools = sorted(set(_ANALYSIS_CONFIGS) | set(_ANALYSIS_IN_CI) | set(_ANALYSIS_BADGES))
            evidence["missing"] = [{"text": "A defect-finding tool configured, run in CI or badged "
                                            f"in the README (looked for: {', '.join(tools)})"}]
            evidence["searched"] = [
                {"text": "Analysis tool config files looked for (any capitalization)",
                 "paths": [{"path": p} for paths in _ANALYSIS_CONFIGS.values() for p in paths]},
                workflows_searched,
            ] + ([{"text": "README read for hosted-analysis badges", "paths": readme_read}]
                 if readme_read else [])
        elif analysis.get("not_collected") and not analysis["passing"]:
            evidence["notes"] = [unscored_note]
            if workflows_listed is not None:
                evidence["searched"] = [workflows_searched]
        analysis["evidence"] = evidence

        cert = sub["cert_compliance"]
        evidence = {"found": hardening_seen["found"]}
        if looked(cert):
            found = {item["text"] for item in hardening_seen["found"]}
            evidence["missing"] = [{"text": f"{label} (looked for: {terms})"}
                                   for label, terms in _HARDENING_LOOKED_FOR.items()
                                   if label not in found]
            evidence["searched"] = [
                {"text": "Build and compiler-flag files read", "paths": hardening_seen["read"]},
                workflows_searched,
            ]
        elif cert.get("not_collected") and not cert["passing"] and not cert.get("not_applicable"):
            evidence["notes"] = [unscored_note]
            if workflows_listed is not None:
                evidence["searched"] = [workflows_searched]
        cert["evidence"] = evidence

        # The row says which convention the count came from; this says which
        # types and labels (an issue with either counts once), which is what a
        # project needs to adopt to be counted.
        if not trend.get("not_collected") and trend.get("issue_types"):
            searched = [{"text": "Defect reports counted by issue type",
                         "paths": [{"path": t} for t in trend["issue_types"]]}]
            if trend.get("labels_searched"):
                searched.append({"text": "Defect reports counted by label",
                                 "paths": [{"path": l} for l in trend["labels_searched"]]})
            sub["reliability_trend"]["evidence"] = {"searched": searched}

    # ------------------------------------------------------------------ fetch

    async def _analysis_badges(self, client: httpx.AsyncClient, ref: str) -> Optional[Dict[str, str]]:
        """Hosted analysis services with a README badge for this repository,
        each with the badge URL text that matched; None if there was no
        README to read."""
        text = await self.forge.readme(client, ref)
        if not text:
            return None
        slug = re.escape(ref)
        slug_ = re.escape(ref.replace("/", "_"))
        found = {}
        for tool, pattern in _ANALYSIS_BADGES.items():
            m = re.search(pattern.format(repo=slug, repo_=slug_), text, re.I)
            if m:
                found[tool] = m.group(0)
        return found

    async def _find_analysis_tools(self, tree, workflows: List[Tuple[str, str]]) -> tuple:
        """Defect-finding tools, from config files and analysis-shaped workflows.

        Returns (sorted tool names, saw_gap, sources): sources maps each tool
        to where it was first found, as a report evidence item. A tool found
        via a config file or in the CI text is real regardless of gaps
        elsewhere; saw_gap only matters to the caller when the result is
        otherwise empty. Config files are matched against a RepoTree
        (case-insensitive, one fetch) rather than probed one literal path at
        a time -- see METRIC_BLIND_SPOTS.md class F1.
        """
        found: Dict[str, Dict[str, Any]] = {}
        saw_gap = tree is COLLECTION_GAP

        if not saw_gap:
            for tool, paths in _ANALYSIS_CONFIGS.items():
                path = tree.match(paths)
                if path:
                    found[tool] = {"text": f"{tool} configuration", "path": path,
                                   "url": tree.match_url(paths)}

        for path, text in workflows:
            text = _strip_comments(text)
            for tool, pattern in _ANALYSIS_IN_CI.items():
                m = pattern.search(text)
                if m and tool not in found:
                    found[tool] = {"text": f"{tool} in CI", "path": path,
                                   "url": _url(tree, path), "quote": excerpt(text, m, None)}
        return sorted(found), saw_gap, found

    async def _read_analysis_workflows(
        self, client: httpx.AsyncClient, ref: str, tree
    ) -> tuple:
        """(path, text) of up to _MAX_ANALYSIS_WORKFLOWS workflow files, and
        whether any candidate read gapped.

        Workflows whose name suggests analysis are read first; the rest of
        the budget is then filled with whatever workflows remain, rather
        than reading only keyword-matched names. A repo whose per-compiler
        jobs are named generically (AMReX's gcc.yml, cuda.yml, hip.yml) used
        to have zero of its workflows read at all -- this still prioritizes
        the likely-relevant ones, but no longer reads nothing when the
        naming convention doesn't cooperate (METRIC_BLIND_SPOTS.md class F4).
        """
        if tree is COLLECTION_GAP:
            return [], True
        all_workflows = tree.find(_WORKFLOW_FILES)
        hinted = [w for w in all_workflows if _ANALYSIS_WORKFLOW_HINT.search(w.rsplit("/", 1)[-1])]
        rest = [w for w in all_workflows if w not in hinted]
        candidates = (hinted + rest)[:_MAX_ANALYSIS_WORKFLOWS]
        # More workflows exist than the cap allows reading: an empty result
        # from what follows isn't a confirmed absence, since the unread
        # remainder could hold the marker being searched for (HDF5 has 76
        # workflows; this repo's cap only reaches 25 of them).
        truncated = len(all_workflows) > len(candidates)

        async def read(path: str) -> Optional[str]:
            text = await self.forge.file_content(client, ref, path)
            if text is COLLECTION_GAP:
                return None
            return text or ""

        texts = await asyncio.gather(*[read(p) for p in candidates])
        saw_gap = truncated or any(t is None for t in texts)
        return [(p, t) for p, t in zip(candidates, texts) if t], saw_gap

    async def _find_hardening(
        self, client: httpx.AsyncClient, ref: str,
        tree, workflows: List[Tuple[str, str]],
    ) -> tuple:
        """Secure-coding practice indicators in the build files and in CI.

        Large projects keep compiler flags out of the root build file — AMReX's
        live under Tools/CMake/, HDF5's under config/flags/ — and sanitizer runs
        are usually CI jobs rather than build settings, so both corpora are
        searched. Returns (markers found, saw_gap, seen): a marker actually
        found is real regardless of gaps elsewhere, but an empty result needs
        saw_gap to tell "no hardening configured" from "couldn't read enough
        of the repo to tell". `seen` is for the report: {"found": the file
        and line each marker was first found in, "read": the build files
        read}.
        """

        async def read(path: str):
            text = await self.forge.file_content(client, ref, path)
            if text is COLLECTION_GAP:
                return COLLECTION_GAP
            return text or ""

        flag_paths, flag_gap = self._find_flag_files(tree)
        build_paths = _BUILD_FILES + flag_paths
        texts = await asyncio.gather(*[read(p) for p in build_paths])
        saw_gap = flag_gap or any(t is COLLECTION_GAP for t in texts)
        # COLLECTION_GAP is falsy, same as "", so this filter drops both.
        build = [(p, t) for p, t in zip(build_paths, texts) if t]
        seen: Dict[str, List] = {"found": [], "read": [{"path": p, "url": _url(tree, p)}
                                                       for p, _ in build]}
        corpus = build + list(workflows)
        uncommented = [(p, _strip_comments(t)) for p, t in corpus]
        markers = []
        for label, pattern in _HARDENING_MARKERS.items():
            # A comment naming CERT or MISRA is still a reference to it; a
            # commented-out flag is not a setting.
            texts = corpus if label == "CERT / MISRA reference" else uncommented
            for path, text in texts:
                m = pattern.search(text)
                if m:
                    markers.append(label)
                    seen["found"].append({"text": label, "path": path, "url": _url(tree, path),
                                          "quote": excerpt(text, m, None)})
                    break
        return markers, saw_gap, seen

    def _find_flag_files(self, tree) -> tuple:
        """Paths of .cmake files whose names suggest compiler flags, searched
        across the whole tree rather than four fixed directories -- AMReX
        keeps its flags in Tools/CMake/, which a directory allowlist never
        reached even though a real hardening setting (-Werror in
        AMReXFlagsTargets.cmake) was sitting right there
        (corsa-center/metrics#51, METRIC_BLIND_SPOTS.md class F3).

        Restricted to .cmake specifically (not any file with a flag-shaped
        name) so the small result cap isn't spent on false positives a
        whole-tree search otherwise turns up -- SECURITY.md ("secur") and a
        CI workflow named flag_prs_to_master.yml ("flag") both matched
        _FLAG_FILE_HINT on Trilinos and would have crowded out its real
        TriBITS compiler-flag .cmake files.
        """
        if tree is COLLECTION_GAP:
            return [], True
        cmake = [p for p in tree.paths if p.endswith(".cmake")
                 and not _VENDORED_DIR.search(p) and not _GENERATED_CMAKE_DIR.search(p)]
        strong = [p for p in cmake if _FLAG_FILE_HINT.search(p.rsplit("/", 1)[-1])]
        compiler = [p for p in cmake if p not in strong
                    and _COMPILER_FILE_HINT.search(p.rsplit("/", 1)[-1])]
        compiler.sort(key=lambda p: (p.count("/"), p))
        return (strong + compiler)[:_MAX_FLAG_FILES], False

    async def _repo_defect_labels(
        self, client: httpx.AsyncClient, ref: str
    ) -> List[str]:
        """The repository's own labels that mark a defect, or [] if none (or
        the listing failed), in which case the conventional list is used."""
        found: List[str] = []
        for page in range(1, _MAX_LABEL_PAGES + 1):
            data = await self.forge.labels(client, ref, page=page, per_page=100)
            if not isinstance(data, list):
                break
            found += [l["name"] for l in data if isinstance(l, dict)
                      and _BUG_LABEL.search(l.get("name", ""))
                      and not _NEGATED_LABEL.search(l.get("name", ""))]
            if len(data) < 100:
                break
        # Search queries are limited to 256 characters.
        return found[:8]

    async def _defect_trend(
        self, client: httpx.AsyncClient, ref: str
    ) -> Dict[str, Any]:
        """Defect reports opened in the last year against the year before.

        Returns measurable=False when the project labels no defects at all —
        HDF5 labels by component, and reporting "0 vs 0, stable" would be a
        fabricated pass.
        """
        today = datetime.now(timezone.utc).date()
        recent_start = today - timedelta(days=_TREND_WINDOW_DAYS)
        prev_start = today - timedelta(days=_TREND_WINDOW_DAYS * 2)

        labels = await self._repo_defect_labels(client, ref) or _DEFECT_LABELS

        async def count(start, end, **match) -> tuple:
            total = await self.forge.count_issues(
                client, ref, created_after=str(start), created_before=str(end), **match)
            if total is None:
                # Exhausted retries or a non-200: we don't know the real
                # count, so this is not the same as a confirmed 0.
                return 0, True
            return total, False


        # Both conventions are always counted, and an issue carrying either
        # counts once. Preferring whichever came first undercounted badly:
        # Trilinos has 2 Bug-typed issues in the last year and 129 labelled
        # "type: bug", and was reported as improving on the strength of the 2.
        # GitHub ANDs the type: and label: qualifiers, so the overlap is one
        # more query per window, made only when both conventions are in use.
        types = list(_DEFECT_ISSUE_TYPES)
        windows = [(recent_start, today), (prev_start, recent_start)]
        by_type = await asyncio.gather(*[count(s, e, issue_types=types) for s, e in windows])
        by_label = await asyncio.gather(*[count(s, e, labels=labels) for s, e in windows])
        saw_gap = any(gap for _, gap in by_type + by_label)
        totals = []
        for (s_, e_), (typed, _), (labelled, _) in zip(windows, by_type, by_label):
            both = 0
            if typed and labelled:
                both, gap = await count(s_, e_, issue_types=types, labels=labels)
                saw_gap = saw_gap or gap
            totals.append(typed + labelled - both)
        recent, previous = totals
        typed_any = any(n for n, _ in by_type)
        labelled_any = any(n for n, _ in by_label)
        source = ("issue type and label" if typed_any and labelled_any
                  else "issue type" if typed_any else "label")
        # What was counted, for the report.
        searched: Dict[str, List[str]] = {"issue_types": types, "labels_searched": list(labels)}

        if saw_gap:
            return {"measurable": False, "recent": recent, "previous": previous,
                    "direction": None, "source": source, "not_collected": True}

        if recent + previous < get_threshold("quality/reliability", "Reliability Trend Analysis", "min_trend_volume"):
            return {"measurable": False, "recent": recent, "previous": previous,
                    "direction": None, "source": source, **searched}

        if previous == 0:
            direction = "increasing"
        else:
            ratio = recent / previous
            direction = ("stable" if ratio <= get_threshold("quality/reliability", "Reliability Trend Analysis", "trend_tolerance")
                         else "increasing")
            if ratio < 0.75:
                direction = "improving"
        # At these volumes a large ratio is often chance: 18 vs 11 is within
        # normal year-to-year variation. Only call a trend when the split
        # between the two windows is unlikely under an unchanged rate.
        within_variation = (direction != "stable" and _binomial_tail(recent, recent + previous, direction)
                            >= get_threshold("quality/reliability", "Reliability Trend Analysis", "significance"))
        if within_variation:
            direction = "stable"
        return {"measurable": True, "recent": recent, "previous": previous,
                "direction": direction, "source": source,
                "within_normal_variation": within_variation, **searched}

    # ---------------------------------------------------------------- scoring

    def _calculate_score(
        self, tools: List[str], hardening: List[str], trend: Dict,
        tools_gap: bool = False, hardening_gap: bool = False,
        language: Optional[str] = None, languages: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        sub: Dict[str, Dict[str, Any]] = {}

        analysis_entry: Dict[str, Any] = {
            "label": "Advanced Static Analysis",
            "value": ", ".join(tools) if tools
                     else "No defect-analysis tooling found beyond CodeQL",
            "passing": len(tools) >= get_threshold("quality/reliability", "Advanced Static Analysis"),
        }
        # An empty result built on a gap isn't a confirmed "no tooling" --
        # a found tool stands regardless, since it came from data that did
        # come back.
        if not tools and tools_gap:
            analysis_entry["not_collected"] = True
        sub["advanced_static_analysis"] = analysis_entry

        cert_entry: Dict[str, Any] = {
            "label": "CERT Guidelines Compliance",
            "value": f"{len(hardening)} secure-coding indicator"
                     f"{'s' if len(hardening) != 1 else ''}: " + ", ".join(hardening)
                     if hardening else "No hardening settings found in the build files or CI",
            "detail": "Practice indicators, not audited conformance",
            "passing": len(hardening) >= get_threshold("quality/reliability", "CERT Guidelines Compliance"),
        }
        if not hardening and hardening_gap:
            cert_entry["not_collected"] = True
        elif not hardening and not _cert_applies(language, languages):
            cert_entry.update({
                "value": f"Not applicable to a {language} project",
                "detail": None, "not_collected": True, "not_applicable": True,
            })
        sub["cert_compliance"] = cert_entry

        if trend.get("not_collected"):
            value = "Defect trend could not be measured (search rate limited)"
            passing = False
        elif not trend.get("measurable"):
            # Too few typed or labelled defect reports to compare two years.
            # Unmeasurable, not a failure: excluded from the score below.
            n = trend.get("recent", 0) + trend.get("previous", 0)
            value = (f"{n} defect report(s) found by issue type or label over two years, "
                     f"too few to judge a trend")
            passing = False
        else:
            direction = trend["direction"]
            if trend.get("within_normal_variation"):
                direction += " -- change within normal variation"
            value = (f"{trend['recent']} defect reports in the last year vs "
                     f"{trend['previous']} the year before ({direction}, "
                     f"by {trend.get('source', 'label')})")
            passing = trend["direction"] in get_threshold("quality/reliability", "Reliability Trend Analysis", "passing_directions")
        trend_entry: Dict[str, Any] = {
            "label": "Reliability Trend Analysis",
            "value": value,
            "passing": passing,
        }
        if trend.get("not_collected"):
            trend_entry["not_collected"] = True
        elif not trend.get("measurable"):
            trend_entry.update({"not_collected": True, "insufficient_sample": True})
        sub["reliability_trend"] = trend_entry

        scorable = {k: v for k, v in sub.items() if not v.get("not_collected")}
        score = sum(1 for s in scorable.values() if s["passing"])
        max_score = len(scorable)
        if not max_score:
            return {
                "score": None, "max_score": 0, "percentage": None,
                "status": "not_collected", "sub_scores": sub,
            }
        return {
            "score": score,
            "max_score": max_score,
            "percentage": round(score / max_score * 100, 2),
            "sub_scores": sub,
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        trend = {"measurable": False, "recent": 0, "previous": 0,
                 "direction": None, "source": "label"}
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "analysis_tools": [],
            "hardening": [],
            "defect_trend": trend,
            "overall_score": self._calculate_score([], [], trend),
        }
