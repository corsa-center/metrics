"""
Deployment Environment Collector (CASS Report Section 4.3.5 — Accessibility)

Fills the three CI- and documentation-derived sub-metrics of section 4.3.5 by
reading the CI definitions once (GitHub workflows, or .gitlab-ci.yml and
its local includes):

  - Deployment Environment Testing    : which OS families CI builds on
  - Architecture Compatibility Analysis : which non-x86 CPU architectures and
                                          GPU accelerator targets CI covers
  - Platform Documentation Evaluation : whether the docs say what is supported

Architecture and accelerator coverage also reads GitLab CI configuration kept
in the repository (.gitlab-ci.yml, .gitlab/), since HPC projects often run
their GPU and non-x86 testing on facility GitLab instances rather than on
GitHub-hosted runners.

Portable Build System Detection and Container Availability are collected by
accessibility.py.

Runner labels are matched anywhere in the workflow text rather than only after
`runs-on:`, because most real workflows write `runs-on: ${{ matrix.os }}` and
list the concrete runners in the matrix block further down.

Labels are folded to OS *families* — a project testing ubuntu-22.04 and
ubuntu-24.04 covers one environment, not two.

YAML comments are stripped before any of this, and runner labels are looked
for outside `run:` / `script:` steps (a shell `if [ $os = macos-latest ]`
names no runner) and outside `runs-on` expression branches no matrix entry
reaches.

Architecture coverage also takes GPU targets the root build configuration
offers (CMake options, enable_language(HIP)) and CPU architectures recent
release binaries are built for. A project with no compiled code isn't tied
to a CPU architecture, so that row doesn't apply to it.
"""

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

import httpx

from collectors.common import (
    _VENDORED_DIR, COLLECTION_GAP, RepoTree, RetryingTransport, get_threshold,
)
from collectors.common import excerpt, readme_source
from forge.interface import Forge

logger = logging.getLogger(__name__)

# Runner label prefixes that GitHub-hosted and common self-hosted runners use,
# mapped to the OS family they represent.
# The version suffix matters: matching any word after the family name sweeps up
# job names like "macos-clang" and "linux-oneapi", which are toolchain labels
# rather than runners and make the reported detail wrong.
#
# GitLab runners are named by tags and container images instead of GitHub's
# hosted-runner labels: an OS plus an architecture ("linux-x86_64",
# "windows-x86_64", "macos-arm64", "os:macos-arm") or a distro image
# ("ubuntu:22.04", "ci-fedora44"). An architecture suffix is as specific as a
# version suffix, so it is accepted too; a distro name may also be followed by
# ':' or directly by its version number.
_RUNNER_SUFFIX = r"(?:latest|\d+(?:\.\d+)?)"
_ARCH_SUFFIX = r"(?:x86_64|amd64|arm64|aarch64|arm)"
_DISTROS = r"(?:ubuntu|debian|fedora|rhel|centos|rockylinux|almalinux)"
_RUNNER_FAMILIES = {
    "Linux": re.compile(
        rf"\b(?:{_DISTROS}[-:]?{_RUNNER_SUFFIX}|(?:{_DISTROS}|linux)-{_ARCH_SUFFIX})\b", re.I
    ),
    "Windows": re.compile(rf"\bwindows-(?:{_RUNNER_SUFFIX}|{_ARCH_SUFFIX})\b", re.I),
    "macOS": re.compile(rf"\bmacos-(?:{_RUNNER_SUFFIX}|{_ARCH_SUFFIX})\b", re.I),
}

# CI whose runner OS the configuration doesn't state: self-hosted GitHub
# runners (labelled by hardware -- cpu_intel, gpu_amd -- or chosen through a
# matrix variable) and other CI services.
# A label list holding self-hosted (in runs-on, or a matrix entry runs-on
# reads), a bare `runs-on: self-hosted`, or a block list under runs-on.
_SELF_HOSTED = re.compile(
    r"\[[^\]\n]*\bself-hosted\b[^\]\n]*\]"
    r"|runs-on:[ \t]*self-hosted\b[^\n]*"
    r"|runs-on:[ \t]*\n(?:[ \t]*-[^\n]*\n)*?[ \t]*-[ \t]*self-hosted\b[^\n]*(?:\n[ \t]*-[^\n]*)*",
    re.I)
_MATRIX_RUNNER = re.compile(r"runs-on:\s*\$\{\{", re.I)
# GitHub's default self-hosted labels include the OS.
_SELF_HOSTED_OS = {"Linux": re.compile(r"\blinux\b", re.I),
                   "Windows": re.compile(r"\bwindows\b", re.I),
                   "macOS": re.compile(r"\bmacos\b", re.I)}
_OTHER_CI = r"^(?:Jenkinsfile|\.travis\.ya?ml|azure-pipelines\.ya?ml|\.circleci/config\.ya?ml|\.buildkite/[^/]+\.ya?ml)$"

# Explicit CPU architecture tokens. x86-64 is not listed: it is the implicit
# default for every standard runner, so naming it proves nothing. What this
# detects is a project that went out of its way to test something else.
_ARCH_PATTERNS = {
    # The `-arm` runner suffix follows a version, not letters
    # (`ubuntu-24.04-arm`), so the prefix must not be constrained to [a-z].
    # GitHub-hosted macos-14 and later (and macos-latest) run on Apple
    # Silicon, as does any `-xlarge` macOS runner; `-large` and `-intel`
    # are x86-64.
    "ARM64": re.compile(
        r"\barm64\b|\baarch64\b|-arm\b|\barm-"
        r"|\bmacos-(?:latest|1[4-9]|[2-9]\d)(?![\w.-])"
        r"|\bmacos-(?:latest|\d+)-xlarge\b",
        re.I,
    ),
    "POWER": re.compile(r"\b(?:ppc64le|ppc64|power[89])\b", re.I),
    "RISC-V": re.compile(r"\briscv(?:64)?\b", re.I),
    "s390x": re.compile(r"\bs390x\b", re.I),
}

# GPU build targets in CI configuration. Build-option tokens only (Spack
# variants, CMake options, GPU arch targets, vendor images) -- a bare "cuda"
# also appears in comments, job names and environment variables.
_ACCELERATOR_PATTERNS = {
    # GPU model names in self-hosted runner labels (gpu:A100) and Kokkos
    # architecture names (Ampere80, Kokkos_ARCH_VOLTA70) are build
    # configuration too, for CI that targets a GPU without any of the flag
    # spellings above.
    "NVIDIA GPU (CUDA)": re.compile(
        r"\+cuda\b|\bcuda_arch=|CMAKE_CUDA_ARCHITECTURES\b|-D\w*_CUDA=ON\b"
        r"|GPU_BACKEND=CUDA\b|\bnvidia/cuda:"
        r"|\b(?:[AHV]100|P100|GH200|H200|B200)\b|\bnvcc(?:_wrapper)?\b"
        r"|(?:\b|_)(?:Kepler|Maxwell|Pascal|Volta|Turing|Ampere|Ada|Hopper|Blackwell)\d{2}(?![a-z0-9])",
        re.I,
    ),
    "AMD GPU (ROCm/HIP)": re.compile(
        r"\+rocm\b|\bamdgpu_target=|CMAKE_HIP_ARCHITECTURES\b|-D\w*_HIP=ON\b"
        r"|GPU_BACKEND=HIP\b|(?:\b|_)gfx9[0-4][0-9a-f](?![a-z0-9])"
        r"|\bMI(?:50|60|100|210|250X?|300[AX]?)\b|\bhipcc\b|\brocm/[\w.-]+",
        re.I,
    ),
    "Intel GPU (SYCL)": re.compile(
        r"\+sycl\b|-D\w*_SYCL=ON\b|GPU_BACKEND=SYCL\b|(?:\b|_)INTEL_(?:PVC|XEHP|DG[12])\b",
        re.I,
    ),
}

# GPU targets the root build configuration offers: an option, language or
# package for the GPU programming model (STRUMPACK's STRUMPACK_USE_HIP,
# MFEM's find_package(HIP), superlu_dist's TPL_ENABLE_HIPLIB), or an
# Autoconf --with/--enable flag. Read with comments stripped.
_BUILD_GPU_PATTERNS = {
    "NVIDIA GPU (CUDA)": re.compile(
        r"\benable_language\s*\(\s*CUDA\b|\bfind_package\s*\(\s*CUDA(?:Toolkit)?\b"
        r"|\boption\s*\(\s*(?:\w*_)?CUDA\w*\s|\bAC_ARG_(?:WITH|ENABLE)\s*\(\s*\[?cuda\b",
        re.I,
    ),
    "AMD GPU (ROCm/HIP)": re.compile(
        r"\benable_language\s*\(\s*HIP\b|\bfind_package\s*\(\s*(?:hip|rocm\w*)\b"
        r"|\boption\s*\(\s*(?:\w*_)?(?:HIP|ROCM)\w*\s|\bAC_ARG_(?:WITH|ENABLE)\s*\(\s*\[?(?:hip|rocm)\b",
        re.I,
    ),
    "Intel GPU (SYCL)": re.compile(
        r"\bfind_package\s*\(\s*IntelSYCL\b|\boption\s*\(\s*(?:\w*_)?SYCL\w*\s|-fsycl\b"
        r"|\bAC_ARG_(?:WITH|ENABLE)\s*\(\s*\[?sycl\b",
        re.I,
    ),
}
_BUILD_CONFIG_FILES = ["CMakeLists.txt", "configure.ac"]
# Releases whose binaries are checked for CPU architectures (visit ships
# darwin-arm64 builds no CI job names).
_RELEASES_READ = 5

# Source files that are compiled for a CPU, and files of interpreted code.
# A project with the second and none of the first runs wherever its
# interpreter does.
_COMPILED_SOURCE = re.compile(
    r"\.(?:c|cc|cpp|cxx|c\+\+|h|hh|hpp|hxx|inl|cu|cuh|hip|cl|f|for|f77|f90|f95|f03|f08|fpp"
    r"|rs|go|zig|swift|m|mm|pyx|pxd|s|asm|ispc)$", re.I)
_INTERPRETED_SOURCE = re.compile(r"\.(?:py|jl|r|js|ts)$", re.I)

# Words that make a platform mention a statement it isn't supported or
# tested ("The programs have not been evaluated on Windows or MacOS").
_NEGATION = re.compile(r"\b(?:not|never|no|cannot|unsupported|nor)\b|n't\b", re.I)
# The same, said after the mention in its own clause ("Windows is not
# supported"). Only the clause up to a comma or "but" is read, so "Linux
# works, Windows is not supported" still credits Linux.
_TRAILING_NEGATION = re.compile(
    r"\b(?:is|are)\s+(?:not|no\s+longer|currently\s+not)\s+(?:supported|tested|evaluated|available)\b"
    r"|\b(?:isn't|aren't)\s+(?:supported|tested|evaluated|available)\b|\bunsupported\b", re.I)
_CLAUSE_END = re.compile(r"[,;:.!?)]|\bbut\b|\n", re.I)
# Where the sentence holding a mention starts: a full stop, a blank line, or
# a new list item, table row or heading.
_SENTENCE_BREAK = re.compile(r"[.!?;](?=\s)|\n[ \t]*\n|\n[ \t]*(?:[-*+|#]|\d+[.)])")
# A fenced block; its info string tells code from a MyST directive
# (```{note}), which is prose.
_FENCED_CODE = re.compile(r"^[ \t]*(```|~~~)[ \t]*([^\n]*)\n.*?^[ \t]*\1[^\n]*$", re.M | re.S)

# Installation guides, read with the README for Platform Documentation:
# SUNDIALS's README names no platforms, while its install guide
# (doc/shared/sundials/Install.rst) has "Linux/Unix systems" and "Windows
# Systems" sections.
# "build" only as the whole name or "building_*": build_settings.rst,
# build_requirements.txt and build_and_release.rst aren't install guides.
_INSTALL_DOC = (
    r"(?:^|/)INSTALL(?:\.(?:md|rst|txt))?$"
    r"|(?:^|/)install(?:ation|ing)?(?:[-_][\w-]*)?\.(?:md|rst|txt)$"
    r"|(?:^|/)build(?:ing)?\.(?:md|rst|txt)$"
    r"|(?:^|/)building[-_][\w-]*\.(?:md|rst|txt)$"
)
_MAX_INSTALL_DOCS = 2
# Getting-started and platform-requirements pages, which is where many
# projects list what they run on when their INSTALL files don't.
# requirements.txt is a pip file.
_PLATFORM_GUIDE = (
    r"(?:^|/)(?:getting[-_]?started|quick[-_]?start|system[-_]requirements"
    r"|supported[-_]platforms|platforms)\.(?:md|rst|txt)$"
)

_GITLAB_CI_RE = re.compile(r"^(?:\.gitlab-ci\.ya?ml|\.gitlab/.*\.ya?ml)$", re.I)
_MAX_GITLAB_FILES = 10

# Platform names a project might document support for, matched as whole
# words; listed (rather than written as regexes) so the report can say what
# was looked for.
_PLATFORM_DOC_WORDS = {
    "Linux": ["linux", "ubuntu", "debian", "centos", "rhel", "red hat", "fedora", "suse"],
    "Windows": ["windows", "win32", "win64", "msvc", "mingw"],
    "macOS": ["macos", "mac os", "osx", "darwin", "apple"],
    "HPC systems": ["cray", "frontier", "summit", "perlmutter", "aurora", "slurm", "hpc cluster"],
}
# "Kokkos is a Linux Foundation project" names an organization, not a
# supported platform.
_PLATFORM_DOC_TERMS = {
    name: re.compile(r"\b(?:" + "|".join(map(re.escape, words)) + r")\b(?!\s+foundation\b)", re.I)
    for name, words in _PLATFORM_DOC_WORDS.items()
}

# Runner labels each OS family is recognized by, as examples for the
# report's "not found" lines.
_RUNNER_EXAMPLES = {
    "Linux": "ubuntu-24.04, ubuntu-latest, linux-x86_64 or fedora:40",
    "Windows": "windows-2022, windows-latest or windows-x86_64",
    "macOS": "macos-14, macos-latest or macos-arm64",
}

# Cap on workflow files read, to bound the request count on repositories that
# carry dozens of them. Raw reads spend no API quota, and llvm-project's
# premerge.yaml, the only file with its macOS runners, is its 55th of 72.
_MAX_WORKFLOW_FILES = 100


def _blank(text: str, start: int, end: int) -> str:
    """text with [start, end) replaced by spaces, newlines kept, so match
    positions and line numbers stay those of the file."""
    return text[:start] + re.sub(r"[^\n]", " ", text[start:end]) + text[end:]


def _strip_comments(text: str) -> str:
    """YAML (or CMake, or shell) text with its # comments blanked. A # starts
    a comment at a line start or after whitespace, outside quotes."""
    out = []
    for line in text.split("\n"):
        quote = None
        for i, ch in enumerate(line):
            if quote:
                if ch == quote:
                    quote = None
            elif ch in "'\"" and (i == 0 or line[i - 1] in " \t[{(,:=!"):
                quote = ch
            elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
                line = line[:i] + " " * (len(line) - i)
                break
        out.append(line)
    return "\n".join(out)


_STEP_SCRIPT = re.compile(r"([ \t]*)(-[ \t]+)?(run|script|before_script|after_script):(.*)")
_COND_RUNNER = re.compile(r"matrix\.([\w-]+)\s*==\s*'([^']*)'\s*&&\s*'([^']*)'")


def _runner_text(text: str) -> str:
    """Comment-stripped CI text with what can't choose a runner blanked:
    `run:` and GitLab `script:` bodies, and a `runs-on` expression branch
    for a matrix value no entry has (the CodeQL template's
    `matrix.language == 'swift' && 'macos-latest'` in a C++ project)."""
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        m = _STEP_SCRIPT.fullmatch(lines[i])
        if not m:
            i += 1
            continue
        key_col = len(m.group(1)) + len(m.group(2) or "")
        lines[i] = lines[i][:m.start(4)] + " " * len(m.group(4))
        i += 1
        # The body: deeper lines, or (GitLab) a list at the key's own column.
        while i < len(lines) and (
                not lines[i].strip()
                or len(lines[i]) - len(lines[i].lstrip()) > key_col
                or (m.group(3) != "run" and len(lines[i]) - len(lines[i].lstrip()) == key_col
                    and lines[i].lstrip().startswith("-"))):
            lines[i] = " " * len(lines[i])
            i += 1
    text = "\n".join(lines)
    for m in list(_COND_RUNNER.finditer(text)):
        rest = text[:m.start()] + text[m.end():]
        if not re.search(r"(?<![\w-])" + re.escape(m.group(2)) + r"(?![\w-])", rest):
            text = _blank(text, m.start(3), m.end(3))
    return text


def _doc_mention(pattern: "re.Pattern", text: str) -> Optional["re.Match"]:
    """The first mention not after a negation in its sentence ("The
    programs have not been evaluated on Windows or MacOS")."""
    for m in pattern.finditer(text):
        before = text[max(0, m.start() - 300):m.start()]
        breaks = list(_SENTENCE_BREAK.finditer(before))
        sentence = before[breaks[-1].end():] if breaks else before
        after = text[m.end():m.end() + 200]
        end = _CLAUSE_END.search(after)
        clause = after[:end.start()] if end else after
        if not _NEGATION.search(sentence) and not _TRAILING_NEGATION.search(clause):
            return m
    return None


def _without_code_blocks(text: str) -> str:
    """Fenced code blocks blanked: a command's comment there
    (`# On Windows: .venv/Scripts/activate`) isn't a platform statement."""
    for m in reversed(list(_FENCED_CODE.finditer(text))):
        if not m.group(2).startswith("{"):
            text = _blank(text, m.start(), m.end())
    return text


def _no_compiled_code(tree) -> bool:
    """Whether the whole tree was listed and the project's own code is all
    interpreted (Python, Julia, R, JavaScript)."""
    if not isinstance(tree, RepoTree) or tree.truncated:
        return False
    own = [p for p in tree.paths if not _VENDORED_DIR.search(p)]
    return (any(_INTERPRETED_SOURCE.search(p) for p in own)
            and not any(_COMPILED_SOURCE.search(p) for p in own))


class DeploymentEnvironmentCollector:
    """Detects the OS families a project's CI exercises (Section 4.3.5)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        ref = self.forge.extract_ref(package.get("repo_url", ""))
        if not ref:
            logger.error(f"Could not extract a repo reference from {package.get('repo_url')}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting deployment environment metrics for {repo_name}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            files, doc_text, tree = await asyncio.gather(
                self._list_workflows(client, ref),
                self._read_platform_docs(client, ref),
                RepoTree.fetch(client, self.forge, ref),
                return_exceptions=True,
            )
            if isinstance(files, Exception):
                logger.warning(f"Workflow listing failed: {files}")
                files = None
            # A failed listing reads the same as no CI here, but the report
            # mustn't say the CI files were searched.
            listing_ok = files is not None
            files = files or []
            if isinstance(doc_text, Exception):
                logger.warning(f"Platform doc read failed: {doc_text}")
                doc_text = ""
            # GitLab CI files the forge's CI listing didn't already return.
            # In a GitHub repository these are facility CI (often GPU and
            # non-x86), read for architecture coverage only; in a GitLab
            # repository they are more of the project's own CI.
            listed = {f["path"] for f in files}
            gitlab_paths = (
                [p for p in tree.find(_GITLAB_CI_RE.pattern) if p not in listed][:_MAX_GITLAB_FILES]
                if isinstance(tree, RepoTree) else []
            )
            own_gitlab_ci = self.forge.platform == "gitlab"

            contents = await asyncio.gather(
                *[self._read_workflow(client, ref, f["path"]) for f in files[:_MAX_WORKFLOW_FILES]],
                return_exceptions=True,
            ) if files else []
            install_docs = []
            if isinstance(tree, RepoTree):
                def owned(pattern):
                    return sorted((p for p in tree.find(pattern) if not _VENDORED_DIR.search(p)),
                                  key=lambda p: (p.count("/"), p))[:_MAX_INSTALL_DOCS]
                install_docs = owned(_INSTALL_DOC) + owned(_PLATFORM_GUIDE)
            install_texts = await asyncio.gather(
                *[self._read_workflow(client, ref, p) for p in install_docs],
                return_exceptions=True,
            ) if install_docs else []
            # Searched one at a time, so the report can say which named what.
            readme = readme_source(tree if isinstance(tree, RepoTree) else None)
            docs = [(readme, doc_text)] + [
                ({"path": p, "url": self.forge.web_url(ref, p)}, t)
                for p, t in zip(install_docs, install_texts)]
            docs = [(source, t) for source, t in docs if isinstance(t, str) and t]
            gitlab_contents = await asyncio.gather(
                *[self._read_workflow(client, ref, p) for p in gitlab_paths],
                return_exceptions=True,
            ) if gitlab_paths else []
            build_paths = ([p for p in (tree.match([f]) for f in _BUILD_CONFIG_FILES) if p]
                           if isinstance(tree, RepoTree) else [])
            build_texts = await asyncio.gather(
                *[self._read_workflow(client, ref, p) for p in build_paths],
                return_exceptions=True,
            ) if build_paths else []
            release_assets = await self._release_assets(client, ref)
            ci_paths = [f["path"] for f in files[:_MAX_WORKFLOW_FILES]]
            if own_gitlab_ci:
                contents = list(contents) + list(gitlab_contents)
                ci_paths += gitlab_paths
                gitlab_contents = []

        def read_ok(paths, texts):
            return [(p, t) for p, t in zip(paths, texts) if isinstance(t, str) and t]
        ci_read = [(p, _strip_comments(t)) for p, t in read_ok(ci_paths, contents)]
        facility_read = [(p, _strip_comments(t)) for p, t in read_ok(gitlab_paths, gitlab_contents)]
        build_read = [(p, _strip_comments(t)) for p, t in read_ok(build_paths, build_texts)]
        runner_read = [(p, _runner_text(t)) for p, t in ci_read]
        # Where each family, architecture and accelerator was first seen,
        # as report evidence items.
        seen: Dict[str, Dict[str, Any]] = {}

        def note(key: str, text: str, path: str, file_text: str, m) -> None:
            if key not in seen:
                seen[key] = {"text": text, "path": path, "url": self.forge.web_url(ref, path),
                             "quote": excerpt(file_text, m, None)}

        families: Dict[str, set] = {name: set() for name in _RUNNER_FAMILIES}
        for path, text in runner_read:
            for family, pattern in _RUNNER_FAMILIES.items():
                for m in pattern.finditer(text):
                    families[family].add(m.group(0).lower())
                    note(family, f"{family} runner", path, text, m)

        architectures: set = set()
        accelerators: set = set()
        runner_texts = dict(runner_read)
        for path, text in ci_read + facility_read:
            runner = runner_texts.get(path) or _runner_text(text)
            for arch, pattern in _ARCH_PATTERNS.items():
                # A macOS runner label is Apple Silicon only where it can
                # choose a runner (not PnetCDF's `if test $os = macos-latest`).
                m = next((m for m in pattern.finditer(text)
                          if not m.group(0).lower().startswith("macos-")
                          or runner[m.start():m.end()] == m.group(0)), None)
                if m:
                    architectures.add(arch)
                    note(arch, arch, path, text, m)
            for accel, pattern in _ACCELERATOR_PATTERNS.items():
                m = pattern.search(text)
                if m:
                    accelerators.add(accel)
                    note(accel, accel, path, text, m)
        for path, text in build_read:
            for accel, pattern in _BUILD_GPU_PATTERNS.items():
                m = pattern.search(text)
                if m:
                    accelerators.add(accel)
                    note(accel, f"{accel} build option", path, text, m)
        for name, url in release_assets:
            for arch, pattern in _ARCH_PATTERNS.items():
                if arch not in seen and pattern.search(name):
                    architectures.add(arch)
                    seen[arch] = {"text": f"{arch} release binary", "path": name, "url": url}

        if own_gitlab_ci:
            # GitLab runners are often named only by site-specific tags, so
            # CI that exists but names no OS family is "unstated", not absent.
            unstated_ci = bool(contents) and not any(families.values())
        else:
            unstated_ci = bool(gitlab_paths)
        unstated_ci = unstated_ci or (isinstance(tree, RepoTree) and bool(tree.find(_OTHER_CI)))
        for path, text in runner_read:
            for m in _SELF_HOSTED.finditer(text):
                named = [f for f, p in _SELF_HOSTED_OS.items() if p.search(m.group(0))]
                for family in named:
                    families[family].add("self-hosted")
                    note(family, f"{family} self-hosted runner", path, text, m)
                unstated_ci = unstated_ci or not named
            # A matrix-chosen runner is stated when the file lists standard ones.
            if _MATRIX_RUNNER.search(text) and not any(p.search(text) for p in _RUNNER_FAMILIES.values()):
                unstated_ci = True
        detected = {f: sorted(labels) for f, labels in families.items() if labels}
        documented = []
        docs = [(source, _without_code_blocks(text)) for source, text in docs]
        for name, pattern in _PLATFORM_DOC_TERMS.items():
            for source, text in docs:
                m = _doc_mention(pattern, text)
                if m:
                    documented.append(name)
                    seen[f"doc:{name}"] = {"text": name, **source, "quote": excerpt(text, m, None)}
                    break
        documented.sort()

        overall = self._calculate_score(
            detected, sorted(architectures), documented, sorted(accelerators), unstated_ci,
            ci_gap=not listing_ok, no_compiled_code=_no_compiled_code(tree))
        ci_searched = {"text": "CI files read", "paths": [
            {"path": p, "url": self.forge.web_url(ref, p)} for p, _ in ci_read]}
        if len(files) > _MAX_WORKFLOW_FILES:
            ci_searched["text"] += f", the first {_MAX_WORKFLOW_FILES} of {len(files)} listed"
        self._add_evidence(
            overall["sub_scores"], seen, listing_ok, ci_searched,
            [{"path": p, "url": self.forge.web_url(ref, p)} for p, _ in facility_read],
            [source for source, _ in docs],
        )
        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "workflow_count": len(files),
            "workflows_scanned": min(len(files), _MAX_WORKFLOW_FILES),
            "gitlab_ci_files_scanned": len(gitlab_paths),
            "os_families": detected,
            "architectures": sorted(architectures),
            "accelerators": sorted(accelerators),
            "documented_platforms": documented,
            "overall_score": overall,
        }

    @staticmethod
    def _add_evidence(
        sub: Dict[str, Dict], seen: Dict[str, Dict], listing_ok: bool, ci_searched: Dict,
        facility_read: List[Dict], docs_read: List[Dict],
    ) -> None:
        """What each 4.3.5 row from this collector found and where it looked.

        The rows name the families, architectures and platforms found; this
        adds the file and line each was first seen in. A row that didn't pass
        also lists what would have counted and the files read -- unless the
        CI listing failed, when nothing was searched.
        """
        def looked(entry: Dict) -> bool:
            return not entry["passing"] and not entry.get("unmeasured") and not entry.get("not_applicable")

        env = sub["deployment_environment_testing"]
        evidence: Dict[str, List] = {"found": [seen[f] for f in _RUNNER_FAMILIES if f in seen]}
        if looked(env) and listing_ok:
            evidence["missing"] = [{"text": f"{family} runners (looked for labels such as {examples})"}
                                   for family, examples in _RUNNER_EXAMPLES.items()
                                   if family not in seen]
            evidence["searched"] = [ci_searched]
        env["evidence"] = evidence

        arch = sub["architecture_compatibility"]
        keys = list(_ARCH_PATTERNS) + list(_ACCELERATOR_PATTERNS)
        evidence = {"found": [seen[k] for k in keys if k in seen]}
        if looked(arch) and listing_ok:
            evidence["missing"] = [
                {"text": "A non-x86 CPU architecture (looked for: " + ", ".join(_ARCH_PATTERNS)
                         + " runners or build targets)"},
                {"text": "A GPU build target (looked for CUDA, ROCm/HIP or SYCL build options, "
                         "and NVIDIA, AMD or Intel GPU architecture names)"},
            ]
            evidence["searched"] = [ci_searched]
            if facility_read:
                evidence["searched"].append({"text": "Other GitLab CI files read", "paths": facility_read})
        arch["evidence"] = evidence

        docs = sub["platform_documentation"]
        evidence = {"found": [seen[f"doc:{n}"] for n in _PLATFORM_DOC_WORDS if f"doc:{n}" in seen]}
        if looked(docs):
            if docs_read:
                evidence["missing"] = [{"text": f"{name} (looked for: {', '.join(words)})"}
                                       for name, words in _PLATFORM_DOC_WORDS.items()
                                       if f"doc:{name}" not in seen]
            evidence["searched"] = [{"text": "Documents read", "paths": docs_read}]
        docs["evidence"] = evidence

    async def _release_assets(self, client: httpx.AsyncClient, ref: str) -> List[tuple]:
        """(name, download URL) of the binaries attached to the newest
        releases; [] if there are none or they couldn't be listed."""
        try:
            releases = await self.forge.releases(client, ref, per_page=_RELEASES_READ)
        except Exception as e:
            logger.debug(f"Release listing failed: {e!r}")
            return []
        if not isinstance(releases, list):
            return []
        assets = []
        for release in releases:
            # GitHub lists assets; GitLab lists links under assets.
            items = release.get("assets") or []
            if isinstance(items, dict):
                items = items.get("links") or []
            for a in items:
                if isinstance(a, dict) and a.get("name"):
                    assets.append((a["name"], a.get("browser_download_url") or a.get("url")))
        return assets

    async def _read_platform_docs(
        self, client: httpx.AsyncClient, ref: str
    ) -> str:
        """README text, used to see which platforms the project claims to support."""
        text = await self.forge.readme(client, ref)
        return text or ""

    async def _list_workflows(
        self, client: httpx.AsyncClient, ref: str
    ) -> List[Dict[str, str]]:
        """CI definition files (GitHub workflows, .gitlab-ci.yml and its
        includes), or None if the listing failed."""
        entries = await self.forge.ci_config_files(client, ref)
        if entries is COLLECTION_GAP:
            return None
        if not entries:
            return []
        return [{"name": e["name"], "path": e["path"]} for e in entries]

    async def _read_workflow(self, client: httpx.AsyncClient, ref: str, path: str) -> Optional[str]:
        """Fetch a CI or doc file's raw text (outside the REST API, so no
        rate-limit quota is spent)."""
        return await self.forge.raw_text(client, ref, path) or None

    def _calculate_score(
        self,
        detected: Dict[str, List[str]],
        architectures: Optional[List[str]] = None,
        documented: Optional[List[str]] = None,
        accelerators: Optional[List[str]] = None,
        unstated_ci: bool = False,
        ci_gap: bool = False,
        no_compiled_code: bool = False,
    ) -> Dict[str, Any]:
        """Summarise coverage by OS family.

        Individual runner labels stay in `os_families` for anyone consuming the
        JSON, but they are not rendered: "ubuntu-24.04, ubuntu-latest,
        windows-11, windows-2022, windows-latest, macos-15, macos-latest" is a
        wall of text that says nothing the family list doesn't already say.
        """
        names = sorted(detected)
        passing = len(names) >= get_threshold("quality/accessibility", "Deployment Environment Testing")
        if names:
            value = f"{len(names)} environment{'s' if len(names) != 1 else ''}: " + ", ".join(names)
        else:
            value = "No CI runner environments detected"
        architectures = architectures or []
        documented = documented or []
        accelerators = accelerators or []

        arch_ok = (len(architectures) + len(accelerators)
                   >= get_threshold("quality/accessibility", "Architecture Compatibility Analysis"))
        if detected or architectures or accelerators:
            arch_value = ("x86-64 plus " + ", ".join(architectures) if architectures
                          else "x86-64 only")
            if accelerators:
                arch_value += "; GPU targets: " + ", ".join(accelerators)
        else:
            arch_value = "No CI architectures detected"

        docs_ok = len(documented) >= get_threshold("quality/accessibility", "Platform Documentation Evaluation")
        docs_value = (
            f"{len(documented)} platform{'s' if len(documented) != 1 else ''} named: "
            + ", ".join(documented)
        ) if documented else "No supported platforms named in the README, install or getting-started guide"

        sub = {
            "deployment_environment_testing": {
                "label": "Deployment Environment Testing",
                "value": value,
                "detail": None,
                "passing": passing,
            },
            "architecture_compatibility": {
                "label": "Architecture Compatibility Analysis",
                "value": arch_value,
                "detail": None,
                "passing": arch_ok,
            },
            "platform_documentation": {
                "label": "Platform Documentation Evaluation",
                "value": docs_value,
                "detail": None,
                "passing": docs_ok,
            },
        }
        if no_compiled_code and not arch_ok:
            # Nothing is built for a CPU, so CI on x86-64 alone says nothing
            # about where it runs.
            sub["architecture_compatibility"].update(
                value="Not applicable: no compiled code, so not tied to a CPU architecture",
                not_applicable=True)
        if not passing and unstated_ci:
            # Runners the configuration doesn't name an OS for may cover more.
            sub["deployment_environment_testing"].update(
                value=(value + "; other CI runs" if names else "CI runs")
                      + " on self-hosted or non-GitHub runners whose OS isn't stated",
                unmeasured=True)
        if ci_gap:
            # The CI listing failed, so a row read from CI that came up short
            # may only be missing what wasn't listed: not a measured fail.
            for key in ("deployment_environment_testing", "architecture_compatibility"):
                if not sub[key]["passing"] and not sub[key].get("unmeasured") \
                        and not sub[key].get("not_applicable"):
                    sub[key]["not_collected"] = True
        scored = [v for v in sub.values()
                  if not v.get("unmeasured") and not v.get("not_collected") and not v.get("not_applicable")]
        score = sum(1 for v in scored if v["passing"])
        return {
            "score": score,
            "max_score": len(scored),
            "percentage": round(score / len(scored) * 100, 2) if scored else None,
            "sub_scores": sub,
        }

    def _empty_result(self, repo_name: str, repository: str = "unknown") -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": repository,
            "timestamp": self.forge.get_timestamp(),
            "workflow_count": 0,
            "workflows_scanned": 0,
            "os_families": {},
            "architectures": [],
            "documented_platforms": [],
            "overall_score": self._calculate_score({}, [], []),
        }
