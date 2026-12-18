"""Unit tests for AccessibilityCollector."""

import asyncio
import pytest
from formatters.dashboard import DashboardFormatter
from collectors.common import COLLECTION_GAP, RepoTree
from collectors.quality.accessibility import AccessibilityCollector
from tests.fakes import FakeForge
from forge.github import GitHubForge


@pytest.fixture
def collector():
    return AccessibilityCollector(GitHubForge())


def _tree(paths):
    return RepoTree(FakeForge(), "owner/repo", list(paths), truncated=False)


class TestEmptyResult:
    def test_structure(self, collector):
        result = collector._empty_result("MyPkg")
        assert result["package_name"] == "MyPkg"
        assert result["has_container"] is False
        assert result["has_portable_build_system"] is False
        assert result["categories"] == {}


class TestCollectInvalidUrl:
    def test_invalid_url_returns_empty(self, collector):
        result = asyncio.run(
            collector.collect({"name": "Bad", "repo_url": "not-a-url"})
        )
        assert result["has_container"] is False
        assert result["has_portable_build_system"] is False


class TestScan:
    """_scan now takes a RepoTree (or COLLECTION_GAP) directly, rather than
    probing paths one at a time -- see METRIC_BLIND_SPOTS.md class F1/F2.
    """

    def test_dockerfile_only(self, collector):
        result = collector._scan(_tree({"Dockerfile"}), "MyPkg", "owner/repo")
        assert result["has_container"] is True
        assert result["categories"]["containers"]["found"] == ["Docker"]
        assert result["categories"]["containers"]["count_found"] == 1

    def test_cmake_and_dockerfile(self, collector):
        result = collector._scan(_tree({"Dockerfile", "CMakeLists.txt"}), "MyPkg", "owner/repo")
        assert result["has_container"] is True
        assert result["has_portable_build_system"] is True
        assert "CMake" in result["categories"]["build_systems"]["found"]

    def test_nothing_found(self, collector):
        result = collector._scan(_tree(set()), "MyPkg", "owner/repo")
        assert result["has_container"] is False
        assert result["has_portable_build_system"] is False
        assert result["overall_score"]["percentage"] == 0.0

    def test_overall_score_increases_with_matches(self, collector):
        none = collector._scan(_tree(set()), "MyPkg", "owner/repo")
        some = collector._scan(
            _tree({"Dockerfile", "CMakeLists.txt", "pyproject.toml"}), "MyPkg", "owner/repo"
        )
        assert some["overall_score"]["percentage"] > none["overall_score"]["percentage"]

    def test_singularity_detected(self, collector):
        result = collector._scan(_tree({"Singularity"}), "MyPkg", "owner/repo")
        assert result["has_container"] is True
        assert "Singularity / Apptainer" in result["categories"]["containers"]["found"]

    def test_spack_detected(self, collector):
        result = collector._scan(_tree({"package.py"}), "MyPkg", "owner/repo")
        assert result["has_portable_build_system"] is True
        assert "Spack" in result["categories"]["build_systems"]["found"]

    def test_gnumakefile_in_template_detected(self, collector):
        # AMReX-Codes/amrex ships GNUmakefile.in (a template for its custom
        # GNU Make build) rather than a literal GNUmakefile/Makefile.
        result = collector._scan(_tree({"GNUmakefile.in"}), "MyPkg", "owner/repo")
        assert result["has_portable_build_system"] is True
        assert "Makefile" in result["categories"]["build_systems"]["found"]

    def test_makefile_am_detected(self, collector):
        # open-mpi/ompi, pmodels/mpich and four other portfolio repos build
        # with GNU Autotools and ship Makefile.am, not Makefile/GNUmakefile.
        result = collector._scan(_tree({"Makefile.am"}), "MyPkg", "owner/repo")
        assert "Makefile" in result["categories"]["build_systems"]["found"]

    def test_match_is_case_insensitive(self, collector):
        # superlu ships DOC/CMakeLists.txt-style capitalization elsewhere in
        # the portfolio; confirm a differently-cased CMakeLists.txt matches.
        result = collector._scan(_tree({"cmakelists.txt"}), "MyPkg", "owner/repo")
        assert "CMake" in result["categories"]["build_systems"]["found"]


class TestScanGapHandling:
    def test_gapped_tree_is_not_collected_not_a_confirmed_missing(self, collector):
        result = collector._scan(COLLECTION_GAP, "MyPkg", "owner/repo")
        containers = result["categories"]["containers"]
        assert containers["missing"] == []
        assert "Docker" in containers["not_collected"]

    def test_confirmed_missing_is_not_the_same_as_gapped(self, collector):
        result = collector._scan(_tree({"README.md"}), "MyPkg", "owner/repo")
        containers = result["categories"]["containers"]
        assert containers["not_collected"] == []
        assert "Docker" in containers["missing"]

    def test_found_item_survives_confirmed_misses_on_siblings(self, collector):
        result = collector._scan(_tree({"CMakeLists.txt"}), "MyPkg", "owner/repo")
        assert "CMake" in result["categories"]["build_systems"]["found"]

    def test_category_fully_gapped_reports_no_percentage(self, collector):
        result = collector._scan(COLLECTION_GAP, "MyPkg", "owner/repo")
        install_docs = result["categories"]["install_docs"]
        assert install_docs["percentage"] is None
        assert install_docs["count_total"] == 0

    def test_everything_gapped_reports_not_collected_overall(self, collector):
        result = collector._scan(COLLECTION_GAP, "MyPkg", "owner/repo")
        assert result["overall_score"]["score"] is None
        assert result["overall_score"]["max_score"] == 0
        assert result["overall_score"]["percentage"] is None
        assert result["overall_score"]["status"] == "not_collected"


class TestContainersAnywhereInTree:
    def test_dockerfile_in_a_subdirectory_counts(self):
        tree = RepoTree(FakeForge(), "o/r", ["scripts/docker/Dockerfile", "CMakeLists.txt"], truncated=False)
        out = AccessibilityCollector(GitHubForge())._scan(tree, "r", "o/r")
        assert out["has_container"] is True

    def test_vendored_dockerfile_does_not_count(self):
        tree = RepoTree(FakeForge(), "o/r", ["extern/tool/Dockerfile", "CMakeLists.txt"], truncated=False)
        assert AccessibilityCollector(GitHubForge())._scan(tree, "r", "o/r")["has_container"] is False


class TestPythonPackagingBelowTheRoot:
    """A C++ project's pip package kept in a bindings directory."""

    def test_nested_pyproject_is_found(self, collector):
        r = collector._scan(_tree(["CMakeLists.txt", "bindings/python/pyproject.toml",
                                   "bindings/python/setup.py"]), "T", "owner/repo")
        details = r["categories"]["python_packaging"]["details"]
        assert details["pyproject.toml"]["file"] == "bindings/python/pyproject.toml"
        assert details["setup.py"]["file"] == "bindings/python/setup.py"
        assert r["categories"]["python_packaging"]["found"] == ["pyproject.toml", "setup.py"]

    def test_root_file_is_preferred(self, collector):
        r = collector._scan(_tree(["pyproject.toml", "python/pyproject.toml"]), "T", "owner/repo")
        assert r["categories"]["python_packaging"]["details"]["pyproject.toml"]["file"] == "pyproject.toml"

    @pytest.mark.parametrize("path", ["docs/pyproject.toml", "examples/pkg/setup.py",
                                      "tests/fixtures/setup.cfg", "third_party/lib/pyproject.toml"])
    def test_tests_examples_docs_and_vendored_do_not_count(self, collector, path):
        r = collector._scan(_tree([path]), "T", "owner/repo")
        assert r["categories"]["python_packaging"]["found"] == []


class TestPythonPackageAsPortableBuild:
    def _collect(self, collector, paths, pyproject=None):
        import asyncio
        import base64
        from unittest.mock import AsyncMock, patch
        tree = RepoTree(FakeForge(), "o/r", paths, truncated=False)
        content = {"content": base64.b64encode(pyproject.encode()).decode()} if pyproject else None
        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=content)):
            return asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))

    def test_pyproject_with_project_table_is_portable(self, collector):
        r = self._collect(collector, ["pyproject.toml", "lib/pkg/x.py"],
                          '[project]\nname = "spack"\n[build-system]\nrequires = ["hatchling"]\n')
        assert r["has_portable_build_system"] is True
        assert r["python_package"] == "pyproject.toml"

    def test_pyproject_with_only_tool_settings_is_not(self, collector):
        r = self._collect(collector, ["pyproject.toml"], "[tool.ruff]\nline-length = 99\n")
        assert r["has_portable_build_system"] is False

    def test_setup_py_is_portable_without_a_read(self, collector):
        r = self._collect(collector, ["setup.py"])
        assert r["python_package"] == "setup.py"

    def test_cmake_project_is_unchanged(self, collector):
        r = self._collect(collector, ["CMakeLists.txt", "pyproject.toml"], "[tool.black]\n")
        assert r["has_portable_build_system"] is True
        assert "python_package" not in r


class TestOtherBuildPaths:
    @pytest.mark.parametrize("paths,label", [
        (["meson.build"], "Meson"),
        (["fpm.toml", "src/a.f90"], "Fortran Package Manager"),
        (["src/configure"], "Autoconf / configure"),
        (["configure", "src/a.c"], "Autoconf / configure"),
        (["install.sh"], "Install script"),
    ])
    def test_found(self, collector, paths, label):
        assert collector._other_build(RepoTree(FakeForge(), "o/r", paths, False)).startswith(label)

    @pytest.mark.parametrize("paths", [
        ["docs/CMakeLists.txt"], ["examples/CMakeLists.txt"], ["lib/pkg/package.py"],
        ["docs/spack.yaml"], ["var/test_repos/packages/mock/package.py"],
        ["share/templates/spack.yaml"], ["third_party/zlib/CMakeLists.txt"], ["a/b/CMakeLists.txt"],
    ])
    def test_not_a_build(self, collector, paths):
        assert collector._other_build(RepoTree(FakeForge(), "o/r", paths, False)) is None


class TestBuildSystemsBelowTheRoot:
    """The scored build-system category and the row read the same files
    (llvm-project's row said "CMake (bolt/CMakeLists.txt) ✓" while the
    category found nothing)."""

    @pytest.mark.parametrize("paths,label,file", [
        (["src/CMakeLists.txt", "src/a.c"], "CMake", "src/CMakeLists.txt"),
        (["spack/packages/py-x/package.py"], "Spack", "spack/packages/py-x/package.py"),
        (["environments/gnu/spack.yaml"], "Spack", "environments/gnu/spack.yaml"),
        (["lib/configure.ac"], "Autoconf", "lib/configure.ac"),
    ])
    def test_counted_in_the_category(self, collector, paths, label, file):
        r = collector._scan(_tree(paths), "r", "o/r")
        assert r["has_portable_build_system"] is True
        assert r["categories"]["build_systems"]["details"][label]["file"] == file

    @pytest.mark.parametrize("paths", [
        ["docs/CMakeLists.txt"], ["examples/CMakeLists.txt"], ["lib/pkg/package.py"],
        ["docs/spack.yaml"], ["var/test_repos/packages/mock/package.py"],
        ["third_party/zlib/CMakeLists.txt"], ["a/b/CMakeLists.txt"],
    ])
    def test_not_a_build(self, collector, paths):
        assert collector._scan(_tree(paths), "r", "o/r")["has_portable_build_system"] is False

    def test_monorepo_prefers_the_directory_it_is_named_for(self, collector):
        tree = RepoTree(FakeForge(), "llvm/llvm-project",
                        ["bolt/CMakeLists.txt", "clang/CMakeLists.txt", "llvm/CMakeLists.txt"], False)
        r = collector._scan(tree, "llvm-project", "llvm/llvm-project")
        assert r["categories"]["build_systems"]["details"]["CMake"]["file"] == "llvm/CMakeLists.txt"

    def test_src_is_preferred_over_a_sibling(self, collector):
        r = collector._scan(_tree(["app/CMakeLists.txt", "src/CMakeLists.txt"]), "r", "o/repo")
        assert r["categories"]["build_systems"]["details"]["CMake"]["file"] == "src/CMakeLists.txt"

    def test_root_file_wins(self, collector):
        r = collector._scan(_tree(["CMakeLists.txt", "src/CMakeLists.txt"]), "r", "o/r")
        assert r["categories"]["build_systems"]["details"]["CMake"]["file"] == "CMakeLists.txt"

    def test_truncated_tree_reads_the_main_directory(self):
        # llvm-project's tree listing ends before llvm/.
        forge = FakeForge(ref="llvm/llvm-project", files={"bolt/CMakeLists.txt": "", "llvm/CMakeLists.txt": "x"})
        tree = RepoTree(forge, "llvm/llvm-project", ["bolt/CMakeLists.txt"], truncated=True)
        c = AccessibilityCollector(forge)
        from unittest.mock import AsyncMock, patch
        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)):
            r = asyncio.run(c.collect({"name": "llvm-project", "repo_url": "https://github.com/llvm/llvm-project"}))
        assert r["categories"]["build_systems"]["details"]["CMake"]["file"] == "llvm/CMakeLists.txt"

    def test_dashboard_row_names_the_file(self):
        result = _collect_on(FakeForge(files={"llvm/CMakeLists.txt": "", "bolt/CMakeLists.txt": ""}))
        rows = _dashboard_435(result)
        assert "CMake (bolt/CMakeLists.txt)" in rows  # o/r: no directory named for the repo


def _dashboard_435(accessibility, deployment_environments=None):
    sub = {"accessibility": accessibility}
    if deployment_environments:
        sub["deployment_environments"] = deployment_environments
    metrics = {"dimensions": {"quality": {"sub_results": sub}}}
    return DashboardFormatter().format(metrics, {})["quality"]["accessibility"]["data"]


class TestScoreMatchesRows:
    """The collector's percentage is the two rows it fills, each passing on
    any one alternative (a CMake project scored 9.1 with "CMake ✓")."""

    def test_one_build_system_and_no_container_is_half(self, collector):
        r = collector._scan(_tree(["CMakeLists.txt"]), "r", "o/r")
        assert r["overall_score"]["percentage"] == 50.0
        assert r["overall_score"]["sub_scores"]["portable_build"]["passing"] is True
        assert r["overall_score"]["sub_scores"]["container"]["passing"] is False

    def test_build_and_container_is_full(self, collector):
        r = collector._scan(_tree(["CMakeLists.txt", "docker/Dockerfile"]), "r", "o/r")
        assert r["overall_score"]["percentage"] == 100.0

    def test_e4s_image_counts_in_the_score(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", {"r"})
        result = _collect_on(FakeForge(files={"CMakeLists.txt": ""}))
        assert result["container_image"]
        assert result["overall_score"]["sub_scores"]["container"]["passing"] is True
        assert result["overall_score"]["percentage"] == 100.0

    def test_readme_published_image_counts(self, monkeypatch):
        # pcms has no recipe in the tree and isn't in E4S, but its README
        # documents ghcr.io/scorec/pcms -- the image 4.3.3 also credits.
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", set())
        forge = FakeForge(files={"CMakeLists.txt": ""})
        forge.readme_text = "Run it with `docker pull ghcr.io/scorec/pcms:latest`."
        result = _collect_on(forge)
        assert result["has_container"] is True
        assert "ghcr.io/scorec/pcms" in result["container_image"]
        assert result["overall_score"]["percentage"] == 100.0
        found = result["row_evidence"]["container"]["evidence"]["found"]
        assert any("README" in f["text"] for f in found)

    def test_readme_without_an_image_is_no_container(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", set())
        forge = FakeForge(files={"CMakeLists.txt": ""})
        forge.readme_text = "Build with CMake."
        result = _collect_on(forge)
        assert result["has_container"] is False

    def test_other_build_counts_in_the_score(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", set())
        result = _collect_on(FakeForge(files={"meson.build": ""}))
        assert result["other_build"] == "Meson (meson.build)"
        assert result["overall_score"]["percentage"] == 50.0

    def test_score_agrees_with_the_rendered_rows(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", {"r"})
        result = _collect_on(FakeForge(files={"llvm/CMakeLists.txt": ""}))
        data = _dashboard_435(result)
        assert "<strong>Portable Build System Detection:</strong> ✓" in data
        assert "<strong>Container Availability Assessment:</strong> ✓" in data
        assert result["overall_score"]["percentage"] == 100.0


class TestE4SContainerImage:
    def test_package_in_e4s_image_is_container_available(self, monkeypatch):
        from collectors.quality import accessibility
        from collectors.ecosystem import collaboration
        monkeypatch.setattr(accessibility, "_e4s_specs", {"tau", "aml"})
        monkeypatch.setattr(collaboration, "_spack_by_repo", {"uo-oaciss/tau2": ["tau"]})
        c = accessibility.AccessibilityCollector(GitHubForge())
        assert asyncio.run(c._e4s_image(None, "UO-OACISS/tau2")) == (
            "E4S container image (Spack package tau)", ["tau2", "tau"])
        assert asyncio.run(c._e4s_image(None, "anlsys/aml"))[0] == "E4S container image (Spack package aml)"

    def test_spack_match_is_used_when_spack_ran(self, monkeypatch):
        from collectors.quality import accessibility
        from collectors.ecosystem import collaboration
        monkeypatch.setattr(accessibility, "_e4s_specs", {"pumi"})
        monkeypatch.setattr(collaboration, "_spack_by_repo", {})  # no name guess needed
        c = accessibility.AccessibilityCollector(GitHubForge())
        assert asyncio.run(c._e4s_image(None, "SCOREC/core", {"spack_match": {"name": "pumi"}})) == (
            "E4S container image (Spack package pumi)", ["pumi"])
        assert asyncio.run(c._e4s_image(None, "o/r", {"spack_match": None})) == (None, [])

    def test_spack_package_is_looked_for_without_spack(self, monkeypatch):
        from collectors.quality import accessibility
        from collectors.ecosystem import collaboration
        monkeypatch.setattr(accessibility, "_e4s_specs", {"darshan-runtime"})
        monkeypatch.setattr(collaboration, "_spack_by_repo", {})
        c = accessibility.AccessibilityCollector(GitHubForge())
        assert asyncio.run(c._e4s_image(None, "darshan-hpc/darshan", {"spack_package": "darshan-runtime"})) == (
            "E4S container image (Spack package darshan-runtime)", ["darshan-runtime", "darshan"])

    def test_package_not_in_e4s_is_not(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", {"tau"})
        image, names = asyncio.run(accessibility.AccessibilityCollector(GitHubForge())._e4s_image(None, "o/other"))
        assert image is None and names == ["other"]

    def test_e4s_listing_is_where_the_image_was_found(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", {"r"})
        result = _collect_on(FakeForge(files={"CMakeLists.txt": ""}))
        found = _row(result, "Container Availability Assessment")["found"]
        assert found == [{"text": "Listed in the E4S image environment",
                          "path": "E4S-Project/e4s spack.yaml",
                          "url": accessibility._E4S_ENVIRONMENT_PAGE}]

    def test_unreadable_e4s_list_claims_no_lookup(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", None)
        client = MagicMock(get=AsyncMock(return_value=MagicMock(status_code=503)))
        c = accessibility.AccessibilityCollector(GitHubForge())
        assert asyncio.run(c._e4s_image(client, "o/r")) == (None, None)


def _collect_on(forge):
    return asyncio.run(AccessibilityCollector(forge).collect(
        {"name": "r", "repo_url": "https://github.com/o/r"}))


def _row(result, label):
    rows = {r["label"]: r["evidence"] for r in result["row_evidence"].values()}
    return rows[label]


class TestRowEvidence:
    """The two 4.3.5 rows built from this collector name the file behind
    what they found, or say what would have counted and where (#99)."""

    def test_found_names_the_file(self):
        result = _collect_on(FakeForge(files={"cmakelists.txt": "", "docker/Dockerfile": ""}))
        assert _row(result, "Portable Build System Detection") == {"found": [
            {"text": "CMake", "path": "cmakelists.txt",
             "url": "https://github.com/o/r/blob/HEAD/cmakelists.txt"}]}
        assert _row(result, "Container Availability Assessment")["found"] == [
            {"text": "Docker", "path": "docker/Dockerfile",
             "url": "https://github.com/o/r/blob/HEAD/docker/Dockerfile"}]

    def test_nothing_found_says_what_would_count_and_where(self):
        result = _collect_on(FakeForge(files={"src/a.c": "", "pyproject.toml": "[tool.ruff]\n"}))
        build = _row(result, "Portable Build System Detection")
        assert build["missing"][0]["text"].startswith(
            "A portable build system (looked for: CMake, Spack, Conda, Autoconf, Makefile files, listed below;")
        assert build["missing"][1] == {"text": "A [build-system] or [project] table in pyproject.toml"}
        paths = [p["path"] for p in build["searched"][0]["paths"]]
        assert "CMakeLists.txt" in paths and "setup.py" in paths
        container = _row(result, "Container Availability Assessment")
        assert "Singularity or Apptainer" in container["missing"][0]["text"]
        roots, e4s = container["searched"]
        assert {"path": "Dockerfile"} in roots["paths"]
        assert e4s["paths"] == [{"path": "r"}]

    def test_unread_pyproject_claims_no_missing_table(self):
        forge = FakeForge(files={"pyproject.toml": "[project]\n"}, gap_paths={"pyproject.toml"})
        build = _row(_collect_on(forge), "Portable Build System Detection")
        assert len(build["missing"]) == 1

    def test_gapped_tree_claims_nothing(self):
        assert "row_evidence" not in _collect_on(FakeForge(gaps={"repo_tree"}))


class TestRowEvidenceInReport:
    def test_evidence_lines_appear_under_the_four_three_five_rows(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        accessibility = _collect_on(FakeForge(files={"CMakeLists.txt": "", "src/a.c": ""}))
        metrics = {"dimensions": {
            "impact": {"metadata": {"status": "placeholder"}},
            "ecosystem": {"sub_results": {}},
            "quality": {"sub_results": {"accessibility": accessibility}},
        }}
        orchestrator = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("o/r", dashboard, metrics, orchestrator._metric_weights())

        build = page.split("<b>Portable Build System Detection:</b>")[1].split("</li>")[0]
        assert ('<b>Found:</b> CMake in <a href="https://github.com/o/r/blob/HEAD/CMakeLists.txt">'
                'CMakeLists.txt</a>') in build
        container = page.split("<b>Container Availability Assessment:</b>")[1].split("</li>")[0]
        assert "<b>Not found:</b> A container recipe" in container
        assert "<b>Container file paths tried first (any capitalization):</b> Dockerfile, " in container

    def test_section_score_counts_only_marked_rows(self, monkeypatch):
        from collectors.quality import accessibility
        from tests.test_deployment_environments import _collect_on as collect_env
        monkeypatch.setattr(accessibility, "_e4s_specs", set())
        files = {"setup.py": "", "pkg/__init__.py": "", ".github/workflows/ci.yml": "runs-on: ubuntu-latest\n"}
        env = collect_env(FakeForge(files=files, readme_text="Runs on Linux and macOS."))
        data = _dashboard_435(_collect_on(FakeForge(files=files)), env)
        # Architecture doesn't apply to a pure-Python package: build ✓,
        # container ✗, platforms ✓, environments ✗, out of 4.
        assert "Not applicable: no compiled code" in data
        assert "<strong>Score:</strong> 2/4" in data
