"""Unit tests for DeploymentEnvironmentCollector (CASS Section 4.3.5)."""

import pytest
from formatters.dashboard import DashboardFormatter

from collectors.quality.deployment_environments import (
    DeploymentEnvironmentCollector, _RUNNER_FAMILIES,
)
from tests.fakes import FakeForge


@pytest.fixture
def collector():
    return DeploymentEnvironmentCollector(FakeForge())


def _families(text):
    out = {}
    for family, pattern in _RUNNER_FAMILIES.items():
        hits = sorted({m.lower() for m in pattern.findall(text)})
        if hits:
            out[family] = hits
    return out


class TestRunnerDetection:
    def test_matches_literal_runs_on(self):
        assert _families("runs-on: ubuntu-latest") == {"Linux": ["ubuntu-latest"]}

    def test_matches_runners_declared_in_a_matrix(self):
        # The common real-world shape: runs-on indirects through the matrix.
        text = """
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-24.04, windows-2022, macos-15]
        """
        assert set(_families(text)) == {"Linux", "Windows", "macOS"}

    @pytest.mark.parametrize("label", ["macos-clang", "linux-oneapi", "ubuntu-gcc", "windows-msvc"])
    def test_toolchain_job_names_are_not_runners(self, label):
        # These appear in job names; treating them as runners made the reported
        # environment list wrong.
        assert _families(f"name: {label}") == {}

    def test_versioned_and_latest_both_count(self):
        assert _families("windows-11 windows-latest")["Windows"] == [
            "windows-11", "windows-latest"
        ]

    def test_point_versions(self):
        assert _families("ubuntu-22.04")["Linux"] == ["ubuntu-22.04"]


class TestArchitectureDetection:
    @pytest.mark.parametrize("text,expected", [
        ("runs-on: ubuntu-24.04-arm", "ARM64"),   # version prefix, not letters
        ("name: arm-main", "ARM64"),
        ("os: [aarch64]", "ARM64"),
        ("os: [ppc64le]", "POWER"),
        ("arch: riscv64", "RISC-V"),
        ("container: s390x/ubuntu", "s390x"),
    ])
    def test_detects_architecture(self, text, expected):
        from collectors.quality.deployment_environments import _ARCH_PATTERNS
        assert [a for a, p in _ARCH_PATTERNS.items() if p.search(text)] == [expected]

    @pytest.mark.parametrize("text", [
        "runs-on: ubuntu-latest", "runs-on: windows-2022", "job: warm-up", "swarm-node",
        # Intel macOS runners and a workflow filename aren't Apple Silicon.
        "runs-on: macos-13", "runs-on: macos-15-intel", "runs-on: macos-14-large",
        "uses: ./.github/workflows/macos-latest.yml",
    ])
    def test_no_false_positives(self, text):
        from collectors.quality.deployment_environments import _ARCH_PATTERNS
        assert [a for a, p in _ARCH_PATTERNS.items() if p.search(text)] == []

    @pytest.mark.parametrize("text", [
        "runs-on: macos-latest", "runs-on: macos-14", "os: [macos-15, windows-latest]",
        "runs-on: macos-26", "runs-on: macos-13-xlarge",
        "os: [ubuntu-latest, macos-latest, macos-15-intel]",
    ])
    def test_apple_silicon_macos_runners_are_arm64(self, text):
        from collectors.quality.deployment_environments import _ARCH_PATTERNS
        assert _ARCH_PATTERNS["ARM64"].search(text)


class TestAcceleratorDetection:
    def _hits(self, text):
        from collectors.quality.deployment_environments import _ACCELERATOR_PATTERNS
        return sorted(a for a, p in _ACCELERATOR_PATTERNS.items() if p.search(text))

    @pytest.mark.parametrize("text,expected", [
        ('SPEC: "%gcc +mpi+cuda cuda_arch=70"', "NVIDIA GPU (CUDA)"),
        ("cmake -DKokkos_ENABLE_CUDA=ON ..", "NVIDIA GPU (CUDA)"),
        ("-DCMAKE_CUDA_ARCHITECTURES=80", "NVIDIA GPU (CUDA)"),
        ("image: nvidia/cuda:12.4.0-devel-ubuntu22.04", "NVIDIA GPU (CUDA)"),
        ("SPEC: +rocm amdgpu_target=gfx90a", "AMD GPU (ROCm/HIP)"),
        ("-DENABLE_HIP=ON", "AMD GPU (ROCm/HIP)"),
        ("-DAMReX_GPU_BACKEND=HIP", "AMD GPU (ROCm/HIP)"),
        ("-DENABLE_SYCL=ON", "Intel GPU (SYCL)"),
        # Self-hosted GPU runner labels and Kokkos architecture names.
        ("target-runner-labels: \"['self-hosted', 'gpu:A100']\"", "NVIDIA GPU (CUDA)"),
        ("genconfig-string: rhel_cuda-12-gcc_release_Ampere80_no-asan", "NVIDIA GPU (CUDA)"),
        ("-DKokkos_ARCH_VOLTA70=ON", "NVIDIA GPU (CUDA)"),
        ("-DKokkos_ARCH_AMD_GFX90A=ON", "AMD GPU (ROCm/HIP)"),
        ("runs-on: [self-hosted, MI250X]", "AMD GPU (ROCm/HIP)"),
        ("-DKokkos_ARCH_INTEL_PVC=ON", "Intel GPU (SYCL)"),
    ])
    def test_detects_accelerator(self, text, expected):
        assert self._hits(text) == [expected]

    @pytest.mark.parametrize("text", [
        "export CUDA_LAUNCH_BLOCKING=1", "name: cuda-build", "# TODO: add a ROCm job",
        "-DENABLE_CUDA=OFF", "~cuda", "runs-on: ubuntu-latest",
        "version: 100", "Adam89", "Volta700", "MI3",
    ])
    def test_no_false_positives(self, text):
        assert self._hits(text) == []


class TestArchitectureAndDocs:
    def test_extra_architecture_passes(self, collector):
        s = collector._calculate_score(
            {"Linux": ["ubuntu-latest"]}, ["ARM64"], [])
        info = s["sub_scores"]["architecture_compatibility"]
        assert info["passing"]
        assert info["value"] == "x86-64 plus ARM64"

    def test_x86_only_fails(self, collector):
        # x86-64 is the implicit default for every standard runner, so naming
        # it proves nothing about portability.
        s = collector._calculate_score({"Linux": ["ubuntu-latest"]}, [], [])
        info = s["sub_scores"]["architecture_compatibility"]
        assert not info["passing"]
        assert info["value"] == "x86-64 only"

    def test_accelerator_alone_passes(self, collector):
        s = collector._calculate_score(
            {"Linux": ["ubuntu-latest"]}, [], [], ["AMD GPU (ROCm/HIP)"])
        info = s["sub_scores"]["architecture_compatibility"]
        assert info["passing"]
        assert info["value"] == "x86-64 only; GPU targets: AMD GPU (ROCm/HIP)"

    def test_accelerator_found_without_github_runners(self, collector):
        # GPU testing configured only in GitLab CI, no GitHub-hosted runners.
        info = collector._calculate_score({}, [], [], ["NVIDIA GPU (CUDA)"])["sub_scores"][
            "architecture_compatibility"]
        assert info["passing"]
        assert "NVIDIA GPU (CUDA)" in info["value"]

    def test_platform_documentation_threshold(self, collector):
        one = collector._calculate_score({}, [], ["Windows"])
        two = collector._calculate_score({}, [], ["Linux", "Windows"])
        assert not one["sub_scores"]["platform_documentation"]["passing"]
        assert two["sub_scores"]["platform_documentation"]["passing"]

    def test_no_platforms_named(self, collector):
        info = collector._calculate_score({}, [], [])["sub_scores"]["platform_documentation"]
        assert not info["passing"]
        assert "No supported platforms" in info["value"]

    def test_max_score_is_three(self, collector):
        assert collector._calculate_score({}, [], [])["max_score"] == 3


class TestScoring:
    def test_single_family_fails(self, collector):
        s = collector._calculate_score({"Linux": ["ubuntu-latest"]})
        assert not s["sub_scores"]["deployment_environment_testing"]["passing"]

    def test_two_families_pass(self, collector):
        s = collector._calculate_score(
            {"Linux": ["ubuntu-latest"], "Windows": ["windows-latest"]}
        )
        assert s["sub_scores"]["deployment_environment_testing"]["passing"]

    def test_no_families(self, collector):
        s = collector._calculate_score({})
        info = s["sub_scores"]["deployment_environment_testing"]
        assert not info["passing"]
        assert "No CI runner" in info["value"]
        assert info["detail"] is None

    def test_value_is_a_summary_not_a_label_dump(self, collector):
        s = collector._calculate_score({
            "Windows": ["windows-11", "windows-2022", "windows-latest"],
            "Linux": ["ubuntu-24.04", "ubuntu-latest"],
        })
        info = s["sub_scores"]["deployment_environment_testing"]
        assert info["value"] == "2 environments: Linux, Windows"
        # Individual runner labels are kept in os_families, not rendered.
        assert info["detail"] is None
        assert "ubuntu-24.04" not in info["value"]

    def test_single_environment_is_singular(self, collector):
        s = collector._calculate_score({"Linux": ["ubuntu-latest"]})
        assert s["sub_scores"]["deployment_environment_testing"]["value"] == (
            "1 environment: Linux"
        )


class TestEmptyResult:
    def test_invalid_url(self, collector):
        import asyncio
        r = asyncio.run(collector.collect({"name": "x", "repo_url": "nope"}))
        assert r["os_families"] == {}
        assert r["overall_score"]["score"] == 0


class TestInstallDocPattern:
    @pytest.mark.parametrize("path", [
        "INSTALL", "INSTALL.md", "doc/shared/sundials/Install.rst", "docs/installation.md",
        "docs/building.rst", "doc/install_guide/source/Install_link.rst", "BUILD.md",
        "src/doc/building_visit/Building_Directly_With_CMake.rst",
    ])
    def test_install_guides_match(self, path):
        import re
        from collectors.quality.deployment_environments import _INSTALL_DOC
        assert re.search(_INSTALL_DOC, path, re.I), path

    @pytest.mark.parametrize("path", [
        "src/install.c", "scripts/install.sh", "cmake/SundialsInstall.cmake", "docs/uninstalling.md",
        "lib/spack/docs/build_settings.rst", "docs/build_requirements.txt", "docs/build_and_release.rst",
    ])
    def test_non_guides_do_not_match(self, path):
        import re
        from collectors.quality.deployment_environments import _INSTALL_DOC
        assert not re.search(_INSTALL_DOC, path, re.I), path


@pytest.mark.parametrize("path,ok", [
    ("llvm/docs/GettingStarted.rst", True), ("docs/source/quick_start.rst", True),
    ("docs/supported_platforms.md", True), ("docs/system-requirements.md", True),
    ("requirements.txt", False), ("docs/requirements.txt", False), ("src/platforms.cpp", False),
])
def test_platform_guides_match(path, ok):
    import re
    from collectors.quality.deployment_environments import _PLATFORM_GUIDE
    assert bool(re.search(_PLATFORM_GUIDE, path, re.I)) is ok


class TestUnstatedRunners:
    def test_self_hosted_only_is_unmeasured(self):
        from collectors.quality.deployment_environments import DeploymentEnvironmentCollector
        s = DeploymentEnvironmentCollector(FakeForge())._calculate_score({}, unstated_ci=True)
        row = s["sub_scores"]["deployment_environment_testing"]
        assert row["unmeasured"] is True
        assert row["value"] == "CI runs on self-hosted or non-GitHub runners whose OS isn't stated"
        assert s["max_score"] == 2

    def test_hosted_linux_plus_self_hosted(self):
        from collectors.quality.deployment_environments import DeploymentEnvironmentCollector
        s = DeploymentEnvironmentCollector(FakeForge())._calculate_score({"Linux": ["ubuntu-latest"]}, unstated_ci=True)
        assert s["sub_scores"]["deployment_environment_testing"]["value"].startswith("1 environment: Linux; other CI runs")

    def test_no_ci_at_all_is_still_a_fail(self):
        from collectors.quality.deployment_environments import DeploymentEnvironmentCollector
        row = DeploymentEnvironmentCollector(FakeForge())._calculate_score({})["sub_scores"]["deployment_environment_testing"]
        assert not row.get("unmeasured") and row["passing"] is False

    @pytest.mark.parametrize("text,hit", [
        ("runs-on: [self-hosted, cpu_intel]", True), ("runs-on: self-hosted", True),
        ("runs-on:\n      - self-hosted\n      - gpu", True), ("runs-on: ubuntu-latest", False),
    ])
    def test_self_hosted_pattern(self, text, hit):
        from collectors.quality.deployment_environments import _SELF_HOSTED
        assert bool(_SELF_HOSTED.search(text)) is hit


class TestCollectRunnerKinds:
    def _collect(self, workflow_text, tree_paths=()):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from collectors.common import RepoTree
        from collectors.quality.deployment_environments import DeploymentEnvironmentCollector
        c = DeploymentEnvironmentCollector(FakeForge())
        tree = RepoTree(FakeForge(), "o/r", [".github/workflows/ci.yml", *tree_paths], truncated=False)
        with patch.object(c, "_list_workflows", new=AsyncMock(return_value=[{"name": "ci.yml", "path": ".github/workflows/ci.yml"}])), \
             patch.object(c, "_read_platform_docs", new=AsyncMock(return_value="")), \
             patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(c, "_read_workflow", new=AsyncMock(return_value=workflow_text)):
            return asyncio.run(c.collect({"name": "r", "repo_url": "https://github.com/o/r"}))

    def test_matrix_of_standard_runners_is_stated(self):
        r = self._collect("runs-on: ${{ matrix.os }}\nstrategy:\n  matrix:\n    os: [ubuntu-latest]\n")
        row = r["overall_score"]["sub_scores"]["deployment_environment_testing"]
        assert not row.get("unmeasured") and row["value"] == "1 environment: Linux"

    def test_hardware_labelled_self_hosted_is_unmeasured(self):
        r = self._collect("runs-on: [self-hosted, gpu_amd]\n")
        assert r["overall_score"]["sub_scores"]["deployment_environment_testing"]["unmeasured"] is True

    def test_self_hosted_os_labels_count(self):
        r = self._collect("jobs:\n a:\n  runs-on: [self-hosted, macOS]\n b:\n  runs-on: ubuntu-latest\n")
        row = r["overall_score"]["sub_scores"]["deployment_environment_testing"]
        assert row["passing"] and "macOS" in row["value"]


def _collect_on(forge):
    import asyncio
    return asyncio.run(DeploymentEnvironmentCollector(forge).collect(
        {"name": "r", "repo_url": "https://github.com/o/r"}))


def _blob(path):
    return f"https://github.com/o/r/blob/HEAD/{path}"


class TestEvidence:
    """Each row names the file and line behind what it found, or says what
    would have counted and which files were read (#99)."""

    _CI = ".github/workflows/ci.yml"

    def _sub(self, **forge):
        return _collect_on(FakeForge(**forge))["overall_score"]["sub_scores"]

    def test_found_runner_architecture_and_platform_keep_file_and_line(self):
        sub = self._sub(files={self._CI: "jobs:\n  a:\n    runs-on: ubuntu-24.04-arm\n",
                               "INSTALL.md": "Supported on Windows 11.\n", "README.md": ""},
                        readme_text="Runs on Linux.\n")
        assert sub["deployment_environment_testing"]["evidence"]["found"] == [
            {"text": "Linux runner", "path": self._CI, "url": _blob(self._CI),
             "quote": "runs-on: ubuntu-24.04-arm"}]
        assert sub["architecture_compatibility"]["evidence"] == {"found": [
            {"text": "ARM64", "path": self._CI, "url": _blob(self._CI),
             "quote": "runs-on: ubuntu-24.04-arm"}]}
        assert sub["platform_documentation"]["evidence"] == {"found": [
            {"text": "Linux", "path": "README.md", "url": _blob("README.md"), "quote": "Runs on Linux."},
            {"text": "Windows", "path": "INSTALL.md", "url": _blob("INSTALL.md"),
             "quote": "Supported on Windows 11."},
        ]}

    def test_not_passing_says_what_would_count_and_what_was_read(self):
        sub = self._sub(files={self._CI: "runs-on: ubuntu-latest\n"}, readme_text="A library.\n")
        env = sub["deployment_environment_testing"]["evidence"]
        assert [m["text"].split(" (")[0] for m in env["missing"]] == ["Windows runners", "macOS runners"]
        assert env["searched"] == [{"text": "CI files read", "paths": [
            {"path": self._CI, "url": _blob(self._CI)}]}]
        arch = sub["architecture_compatibility"]["evidence"]
        assert [m["text"].split(" (")[0] for m in arch["missing"]] == [
            "A non-x86 CPU architecture", "A GPU build target"]
        docs = sub["platform_documentation"]["evidence"]
        assert docs["missing"][0]["text"] == (
            "Linux (looked for: linux, ubuntu, debian, centos, rhel, red hat, fedora, suse)")
        assert docs["searched"] == [{"text": "Documents read", "paths": [{"path": "README", "url": None}]}]

    def test_facility_gitlab_ci_is_listed_for_architectures_only(self):
        sub = self._sub(files={self._CI: "runs-on: ubuntu-latest\n", ".gitlab-ci.yml": "script: make\n"})
        # Runners the GitLab CI names no OS for: the environment row is unmeasured.
        assert "missing" not in sub["deployment_environment_testing"]["evidence"]
        arch = sub["architecture_compatibility"]["evidence"]
        assert arch["searched"][1] == {"text": "Other GitLab CI files read", "paths": [
            {"path": ".gitlab-ci.yml", "url": _blob(".gitlab-ci.yml")}]}

    def test_capped_ci_read_says_how_many_were_listed(self):
        files = {f".github/workflows/w{i}.yml": "runs-on: ubuntu-latest\n" for i in range(110)}
        env = self._sub(files=files)["deployment_environment_testing"]["evidence"]
        assert env["searched"][0]["text"] == "CI files read, the first 100 of 110 listed"

    def test_failed_ci_listing_claims_no_search(self):
        sub = self._sub(files={self._CI: "runs-on: ubuntu-latest\n"}, gaps={"ci_config_files"})
        for key in ("deployment_environment_testing", "architecture_compatibility"):
            assert sub[key]["evidence"] == {"found": []}

    def test_failed_ci_listing_is_not_collected_not_a_fail(self):
        result = _collect_on(FakeForge(files={self._CI: "runs-on: ubuntu-latest\n"},
                                       gaps={"ci_config_files"}))
        sub = result["overall_score"]["sub_scores"]
        for key in ("deployment_environment_testing", "architecture_compatibility"):
            assert sub[key]["not_collected"] is True
        # Only the platform-documentation row is left to score.
        assert result["overall_score"]["max_score"] == 1

    def test_nothing_read_claims_no_missing_platforms(self):
        docs = self._sub()["platform_documentation"]["evidence"]
        assert "missing" not in docs
        assert docs["searched"] == [{"text": "Documents read", "paths": []}]


class TestEvidenceInReport:
    def test_evidence_lines_appear_under_the_four_three_five_rows(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        deployment = _collect_on(FakeForge(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n"},
                                           readme_text="Tested on Ubuntu and macOS.\n"))
        metrics = {"dimensions": {
            "impact": {"metadata": {"status": "placeholder"}},
            "ecosystem": {"sub_results": {}},
            "quality": {"sub_results": {"deployment_environments": deployment,
                                        "accessibility": {"categories": {}}}},
        }}
        orchestrator = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("o/r", dashboard, metrics, orchestrator._metric_weights())

        env = page.split("<b>Deployment Environment Testing:</b>")[1].split("</li>")[0]
        assert ('<b>Found:</b> Linux runner in <a href="https://github.com/o/r/blob/HEAD/.github/'
                'workflows/ci.yml">.github/workflows/ci.yml</a>: “runs-on: ubuntu-latest”') in env
        assert "<b>Not found:</b> Windows runners (looked for labels such as windows-2022" in env
        docs = page.split("<b>Platform Documentation Evaluation:</b>")[1].split("</li>")[0]
        assert "<b>Found:</b> macOS in README: “Tested on Ubuntu and macOS.”" in docs


class TestOrganizationNamesAreNotPlatforms:
    def test_linux_foundation_is_not_linux_support(self):
        from collectors.quality.deployment_environments import _PLATFORM_DOC_TERMS
        text = "Kokkos is a [Linux Foundation](https://linuxfoundation.org) project."
        assert not _PLATFORM_DOC_TERMS["Linux"].search(text)

    def test_a_later_real_mention_still_counts(self):
        from collectors.quality.deployment_environments import _PLATFORM_DOC_TERMS
        text = "A Linux Foundation project.\n\nTested on Linux and macOS."
        m = _PLATFORM_DOC_TERMS["Linux"].search(text)
        assert m and text[m.start():].startswith("Linux and")


class TestCommentsAndScriptsNameNoRunner:
    """libROM and PnetCDF were credited macOS (and libROM ARM64) from
    commented-out YAML; PnetCDF's shell steps also test the matrix OS."""

    def _sub(self, ci, **forge):
        return _collect_on(FakeForge(files={".github/workflows/ci.yml": ci, **forge.pop("files", {})},
                                     **forge))["overall_score"]["sub_scores"]

    def test_commented_out_job_is_not_a_runner(self):
        ci = ("jobs:\n  linux:\n    runs-on: ubuntu-latest\n"
              "  # mac:\n  #   runs-on: macos-latest\n")
        assert self._sub(ci)["deployment_environment_testing"]["value"] == "1 environment: Linux"

    def test_trailing_comment_is_not_a_runner(self):
        ci = "strategy:\n  matrix:\n    os: [ ubuntu-latest ]   # [ubuntu-latest, macos-latest]\n"
        assert self._sub(ci)["deployment_environment_testing"]["value"] == "1 environment: Linux"

    def test_commented_out_platform_is_not_an_architecture(self):
        ci = ("runs-on: ubuntu-latest\nsteps:\n  - uses: docker/build-push-action@v6\n    with:\n"
              "      # platforms: linux/amd64,linux/arm64\n      platforms: linux/amd64\n")
        assert self._sub(ci)["architecture_compatibility"]["value"] == "x86-64 only"

    def test_shell_step_naming_a_runner_is_not_one(self):
        ci = ("jobs:\n  build:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n"
              "        os: [ ubuntu-latest ]\n    steps:\n      - run: |\n"
              '          if test "${{ matrix.os }}" = "macos-latest" ; then\n            brew install m4\n'
              "          fi\n      - name: next\n        run: echo windows-latest\n")
        assert self._sub(ci)["deployment_environment_testing"]["value"] == "1 environment: Linux"

    def test_hash_inside_quotes_or_words_is_kept(self):
        from collectors.quality.deployment_environments import _strip_comments
        assert _strip_comments('a: "x # y"  # c') == 'a: "x # y"     '
        assert _strip_comments("n=${#arr[@]}") == "n=${#arr[@]}"

    def test_macos_in_a_shell_step_is_not_apple_silicon(self):
        ci = ("runs-on: ubuntu-latest\nsteps:\n  - run: |\n"
              '      if test "${{ matrix.os }}" = "macos-latest" ; then brew install m4 ; fi\n'
              "  - run: cmake -DCMAKE_OSX_ARCHITECTURES=arm64 .\n")
        # The cmake flag still names an ARM64 build.
        assert self._sub(ci)["architecture_compatibility"]["evidence"]["found"][0]["quote"].startswith("run: cmake")

    def test_unreached_codeql_branch_is_not_apple_silicon(self):
        ci = ("runs-on: ${{ (matrix.language == 'swift' && 'macos-latest') || 'ubuntu-latest' }}\n"
              "strategy:\n  matrix:\n    include:\n    - language: c-cpp\n")
        assert self._sub(ci)["architecture_compatibility"]["value"] == "x86-64 only"

    def test_unreached_codeql_branch_is_not_a_runner(self):
        # HeCBench's CodeQL template: swift isn't in the matrix, so macOS never runs.
        ci = ("runs-on: ${{ (matrix.language == 'swift' && 'macos-latest') || 'ubuntu-latest' }}\n"
              "strategy:\n  matrix:\n    include:\n    - language: c-cpp\n    - language: python\n")
        assert self._sub(ci)["deployment_environment_testing"]["value"] == "1 environment: Linux"

    def test_reached_branch_still_counts(self):
        ci = ("runs-on: ${{ (matrix.language == 'swift' && 'macos-latest') || 'ubuntu-latest' }}\n"
              "strategy:\n  matrix:\n    language: [swift, python]\n")
        assert self._sub(ci)["deployment_environment_testing"]["value"] == "2 environments: Linux, macOS"

    @pytest.mark.parametrize("ci", [
        "runs-on: [self-hosted, macOS, ARM64, apple-runners]\n",
        "runs-on:\n  - self-hosted\n  - macOS\n",
        "runs-on: ${{ matrix.runner }}\nstrategy:\n  matrix:\n    runner: [[self-hosted, macOS]]\n",
    ])
    def test_self_hosted_macos_labels(self, ci):
        # llvm-project's premerge-check-macos job.
        assert "macOS" in self._sub("jobs:\n a:\n  runs-on: ubuntu-latest\n b:\n  " + ci.replace(
            "\n", "\n  "))["deployment_environment_testing"]["value"]


class TestNegatedAndCodeBlockPlatforms:
    def _docs(self, readme):
        return _collect_on(FakeForge(readme_text=readme))["documented_platforms"]

    def test_negated_mention_is_not_support(self):
        # HeCBench's README.
        readme = ("Tested on Linux.\n\nThe programs have not been evaluated on Windows or MacOS.\n")
        assert self._docs(readme) == ["Linux"]

    def test_negation_after_the_mention_is_not_support(self):
        assert self._docs("Builds on Linux. Windows is not supported.") == ["Linux"]
        assert self._docs("Windows and macOS are not supported.") == []

    def test_trailing_negation_of_another_clause_does_not_carry(self):
        assert self._docs("Linux works, but Windows isn't supported.") == ["Linux"]

    def test_negation_in_an_earlier_sentence_does_not_carry(self):
        assert self._docs("No GPU is needed. Builds on macOS and Linux.") == ["Linux", "macOS"]

    def test_code_block_remark_is_not_a_platform(self):
        # tagtorch's venv instructions.
        readme = ("## Install\n\n```bash\npython -m venv .venv\n"
                  "source .venv/bin/activate  # On Windows: .venv\\Scripts\\activate\n```\n")
        assert self._docs(readme) == []

    def test_myst_directive_is_prose(self):
        # oineus's install guide: a ```{note} block.
        readme = "```{note}\nThe pre-built macOS wheels are built for x86_64.\n```\n\n```bash\npip install x\n```\n"
        assert self._docs(readme) == ["macOS"]


class TestArchitectureBeyondCI:
    def _sub(self, **forge):
        return _collect_on(FakeForge(**forge))["overall_score"]["sub_scores"]["architecture_compatibility"]

    @pytest.mark.parametrize("cmake,accel", [
        ('option(STRUMPACK_USE_HIP     "Use HIP for AMD or NVIDIA GPU acceleration" OFF)\n', "AMD GPU (ROCm/HIP)"),
        ('option(TPL_ENABLE_HIPLIB   "Enable the HIP libraries" OFF)\n', "AMD GPU (ROCm/HIP)"),
        ("if (MFEM_USE_HIP)\n  find_package(HIP REQUIRED)\nendif()\n", "AMD GPU (ROCm/HIP)"),
        ("enable_language(CUDA)\n", "NVIDIA GPU (CUDA)"),
        ('option(STRUMPACK_USE_SYCL "Use SYCL" OFF)\n', "Intel GPU (SYCL)"),
    ])
    def test_gpu_option_in_the_root_build(self, cmake, accel):
        row = self._sub(files={"CMakeLists.txt": cmake, ".github/workflows/ci.yml": "runs-on: ubuntu-latest\n",
                               "src/a.cpp": ""})
        assert row["passing"] and accel in row["value"]
        assert row["evidence"]["found"][0]["path"] == "CMakeLists.txt"

    @pytest.mark.parametrize("cmake", [
        "# option(FOO_USE_HIP \"x\" OFF)\n", 'option(TPL_ENABLE_KBLAS "Build with KBLAS (requires CUDA)" OFF)\n',
        'option(BUILD_CHIPS "x" OFF)\n',
    ])
    def test_no_gpu_option(self, cmake):
        row = self._sub(files={"CMakeLists.txt": cmake, ".github/workflows/ci.yml": "runs-on: ubuntu-latest\n",
                               "src/a.cpp": ""})
        assert row["value"] == "x86-64 only"

    def test_hipcc_build_in_ci(self):
        # Albany's gcc-hip job: hipcc as the compiler in a ROCm container.
        ci = "runs-on: ubuntu-latest\nsteps:\n  - run: cmake -D CMAKE_CXX_COMPILER=hipcc .\n"
        assert "AMD GPU (ROCm/HIP)" in self._sub(files={".github/workflows/ci.yml": ci})["value"]

    def test_release_binary_architecture(self):
        # visit ships visit3_5_0.darwin24-arm64.dmg.
        release = {"tag_name": "v3.5.0", "assets": [
            {"name": "visit3_5_0.linux-x86_64-ubuntu22.tar.gz", "browser_download_url": "https://x/1"},
            {"name": "visit3_5_0.darwin24-arm64.dmg", "browser_download_url": "https://x/2"}]}
        row = self._sub(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n", "src/a.cpp": ""},
                        release_list=[release])
        assert row["passing"] and row["value"] == "x86-64 plus ARM64"
        assert row["evidence"]["found"] == [
            {"text": "ARM64 release binary", "path": "visit3_5_0.darwin24-arm64.dmg", "url": "https://x/2"}]

    def test_release_listing_gap_is_no_evidence(self):
        row = self._sub(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n", "src/a.cpp": ""},
                        gaps={"releases"})
        assert row["value"] == "x86-64 only"

    def test_pure_python_is_not_applicable(self):
        result = _collect_on(FakeForge(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n",
                                              "pkg/__init__.py": "", "pyproject.toml": ""}))
        row = result["overall_score"]["sub_scores"]["architecture_compatibility"]
        assert row["not_applicable"] is True and "no compiled code" in row["value"]
        assert "missing" not in row["evidence"]
        assert result["overall_score"]["max_score"] == 2

    def test_python_with_an_extension_is_still_measured(self):
        row = self._sub(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n",
                               "pkg/__init__.py": "", "pkg/_ext.cpp": ""})
        assert not row.get("not_applicable") and row["passing"] is False

    def test_truncated_tree_is_not_taken_as_pure_python(self):
        row = self._sub(files={".github/workflows/ci.yml": "runs-on: ubuntu-latest\n", "a.py": ""},
                        tree_truncated=True)
        assert not row.get("not_applicable")
