"""Unit tests for ReproducibilityCollector."""

import asyncio
import pytest
from formatters.dashboard import DashboardFormatter
from unittest.mock import AsyncMock, MagicMock
from collectors.common import COLLECTION_GAP, RepoTree
from collectors.quality.reproducibility import (
    ReproducibilityCollector, _FILE_CHECKS, _versioning_scheme,
)
from tests.fakes import FakeForge
from forge.github import GitHubForge


def _tree(*paths):
    return RepoTree(FakeForge(), "o/r", list(paths), truncated=False)


@pytest.fixture
def collector():
    return ReproducibilityCollector(GitHubForge())


class TestEmptyResult:
    def test_structure(self, collector):
        result = collector._empty_result("MyPkg")
        assert result["package_name"] == "MyPkg"
        assert result["has_container"] is False
        assert result["has_dependency_pinning"] is False
        assert result["has_fair4rs_metadata"] is False
        assert result["uses_semantic_versioning"] is False
        assert result["overall_score"]["percentage"] == 0.0


class TestCollectInvalidUrl:
    def test_invalid_url_returns_empty(self, collector):
        result = asyncio.run(
            collector.collect({"name": "Bad", "repo_url": "not-a-url"})
        )
        assert result["has_container"] is False
        assert result["repository"] == "unknown"


class TestSemanticVersioning:
    def _mock_releases(self, tags):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"tag_name": t} for t in tags]
        mock_resp.raise_for_status = MagicMock()
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        return mock_client

    def test_semver_tags_detected(self, collector):
        client = self._mock_releases(["v1.2.3", "v1.2.2", "v1.2.1"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["uses_semver"] is True
        assert result["semver_count"] == 3

    def test_non_semver_tags(self, collector):
        client = self._mock_releases(["release-2024", "latest", "nightly"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["uses_semver"] is False
        assert result["semver_count"] == 0

    def test_mixed_tags(self, collector):
        client = self._mock_releases(["v2.0.0", "nightly", "v1.9.0"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["uses_semver"] is True
        assert result["semver_count"] == 2

    def test_calendar_versioning_counts(self, collector):
        # AMReX tags 26.09 monthly on schedule; strict three-component semver
        # read that as no versioning discipline. corsa-center/metrics#53.
        client = self._mock_releases(["26.09", "26.08", "26.07"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["uses_semver"] is True
        assert result["semver_count"] == 3
        assert result["scheme"] == "calver"

    def test_four_digit_calendar_versioning_counts(self, collector):
        client = self._mock_releases(["2024.05", "2024.02"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["uses_semver"] is True
        assert result["scheme"] == "calver"

    def test_semver_still_reports_as_semver(self, collector):
        client = self._mock_releases(["v1.2.3"])
        result = asyncio.run(
            collector._check_semantic_versioning(client, "owner/repo")
        )
        assert result["scheme"] == "semver"


class TestVersioningSchemeNormalization:
    """A project-name-prefixed tag reads the same as a bare version string
    once normalized -- see corsa-center/metrics#53 (Version Control Best
    Practices) and METRIC_BLIND_SPOTS.md class F6. Each case here is a real
    tag from a specific portfolio repo the probe flagged as still failing
    after the initial CalVer fix.
    """

    @pytest.mark.parametrize("tag,expected", [
        ("llvmorg-23.1.1", "semver"),                # llvm/llvm-project
        ("trilinos-release-17-2-1", "semver"),        # trilinos/Trilinos (hyphens, not dots)
        ("papi-7-2-0-t", "semver"),                   # icl-utk-edu/papi (trailing suffix)
        ("legion-26.06.0", "semver"),                 # StanfordLegion/legion
        ("gex-2025.8.0", "semver"),                   # BerkeleyLab/gasnet
        ("upcxx-2025.10.0", "semver"),                # BerkeleyLab/upcxx
        ("vstable_2026_09_04", "semver"),              # snl-dakota/dakota (underscores)
        ("release-2022.05.15", "semver"),             # HPCToolkit/hpctoolkit
        ("release-2022.04", "calver"),                # HPCToolkit/hpctoolkit (2-part)
        ("tag.v1.10.0", "semver"),                    # Parallel-NetCDF/PnetCDF
        ("checkpoint.1.15.1", "semver"),              # Parallel-NetCDF/PnetCDF
        ("flang_20190329", "calver"),                 # flang-compiler/flang (compact date)
        ("v3.0", "major.minor"),                      # OpenACCUserGroup/OpenACCV-V
        ("v7.0", "major.minor"),                      # CODARcode/Chimbuko
        ("v0.31", "major.minor"),                     # SCOREC/pumi-pic
        ("26.09", "calver"),                          # AMReX-Codes/amrex
        ("v1.2.3", "semver"),
    ])
    def test_real_portfolio_tags_now_recognized(self, tag, expected):
        assert _versioning_scheme(tag) == expected

    @pytest.mark.parametrize("tag", [
        "main", "nightly", "latest", "gex-stable",
        "urp_rs_21", "Old_master_support_end",
    ])
    def test_non_version_tags_still_unmatched(self, tag):
        assert _versioning_scheme(tag) is None

    def test_no_releases_falls_back_to_tags(self, collector):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = []
        mock_resp.raise_for_status = MagicMock()

        tag_resp = MagicMock()
        tag_resp.status_code = 200
        tag_resp.json.return_value = [{"name": "v3.0.0"}]
        tag_resp.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=[mock_resp, tag_resp])

        result = asyncio.run(
            collector._check_semantic_versioning(mock_client, "owner/repo")
        )
        assert result["uses_semver"] is True

    def test_non_matching_releases_do_not_fall_back_to_tags(self, collector):
        # Releases exist but don't carry a real version -- reported as-is.
        # A project's raw git tags include every ad hoc marker it ever made
        # (support-end notices, downstream collaboration snapshots, ...),
        # not just its versioning history, so they aren't a reliable
        # fallback source the way "no releases at all" is: sandialabs/Albany
        # publishes exactly one non-versioned Release, and its tags are
        # dominated by tags like "compass-2026-03-21" for an external
        # collaboration's snapshots -- unrelated to Albany's own versioning
        # discipline, but shaped enough like a date to be misread as one.
        release_resp = MagicMock()
        release_resp.status_code = 200
        release_resp.json.return_value = [{"tag_name": "Initial release"}]
        release_resp.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=release_resp)

        result = asyncio.run(
            collector._check_semantic_versioning(mock_client, "owner/repo")
        )
        assert result["uses_semver"] is False
        assert result["example_tags"] == ["Initial release"]
        mock_client.get.assert_called_once()


class TestComputeOverall:
    def test_all_present(self, collector):
        categories = {
            "containers":          {"found": ["Docker"], "percentage": 100.0},
            "dependency_pinning":  {"found": ["poetry.lock"], "percentage": 100.0},
            "fair4rs_metadata":    {"found": ["CITATION.cff"], "percentage": 100.0},
            "reproducibility_docs": {"found": ["INSTALL.md"], "percentage": 100.0},
            "semantic_versioning": {"uses_semver": True},
        }
        result = collector._compute_overall(categories)
        assert result["percentage"] == 100.0

    def test_nothing_present(self, collector):
        categories = {
            "containers":          {"found": [], "percentage": 0.0},
            "dependency_pinning":  {"found": [], "percentage": 0.0},
            "fair4rs_metadata":    {"found": [], "percentage": 0.0},
            "reproducibility_docs": {"found": [], "percentage": 0.0},
            "semantic_versioning": {"uses_semver": False},
        }
        result = collector._compute_overall(categories)
        assert result["percentage"] == 0.0

    def test_partial_score(self, collector):
        categories = {
            "containers":          {"found": [], "percentage": 0.0},
            "dependency_pinning":  {"found": [], "percentage": 0.0},
            "fair4rs_metadata":    {"found": ["CITATION.cff"], "percentage": 100.0},
            "reproducibility_docs": {"found": [], "percentage": 0.0},
            "semantic_versioning": {"uses_semver": True},
        }
        result = collector._compute_overall(categories)
        # 2 of the 5 rows pass, the same 2/5 the section shows.
        assert result["percentage"] == 40.0
        assert (result["rows_passing"], result["rows_measured"]) == (2, 5)

    def test_one_alternative_meets_a_category(self, collector):
        # Trilinos: CITATION.cff, a Dockerfile, Dependabot and an install
        # guide pass every row; they used to score 33.3 because each
        # category counted the share of every alternative found.
        categories = collector._scan_files(_tree("CITATION.cff", "Dockerfile", "INSTALL.md"))
        categories["semantic_versioning"] = {"uses_semver": True}
        categories["dependency_pinning"]["found"].append("Dependabot dependency updates")
        assert collector._compute_overall(categories)["percentage"] == 100.0

    def test_missing_category_is_excluded_not_scored_as_failure(self, collector):
        # A failed sub-scan must not take down the whole dimension, and must
        # not silently drag the score toward 0 either.
        result = collector._compute_overall({"semantic_versioning": {"uses_semver": True}})
        assert result["percentage"] == 100.0
        assert result["rows_measured"] == 1

    def test_semver_gap_is_excluded(self, collector):
        categories = {
            "containers":          {"found": ["Docker"], "percentage": 100.0},
            "dependency_pinning":  {"found": [], "percentage": 0.0},
            "fair4rs_metadata":    {"found": [], "percentage": 0.0},
            "reproducibility_docs": {"found": [], "percentage": 0.0},
            "semantic_versioning": {"uses_semver": False, "not_collected": True},
        }
        assert collector._compute_overall(categories)["percentage"] == 25.0

    def test_file_category_gap_is_excluded(self, collector):
        categories = {
            "containers":          {"found": [], "percentage": None},
            "dependency_pinning":  {"found": [], "percentage": 0.0},
            "fair4rs_metadata":    {"found": [], "percentage": 0.0},
            "reproducibility_docs": {"found": [], "percentage": 0.0},
            "semantic_versioning": {"uses_semver": True},
        }
        assert collector._compute_overall(categories)["percentage"] == 25.0

    def test_everything_gapped_reports_not_collected_status(self, collector):
        categories = {
            "containers":          {"found": [], "percentage": None},
            "dependency_pinning":  {"found": [], "percentage": None},
            "fair4rs_metadata":    {"found": [], "percentage": None},
            "reproducibility_docs": {"found": [], "percentage": None},
            "semantic_versioning": {"uses_semver": False, "not_collected": True},
        }
        result = collector._compute_overall(categories)
        assert result["percentage"] is None
        assert result["status"] == "not_collected"


class TestScanFiles:
    """_scan_files now takes a RepoTree (or COLLECTION_GAP) directly, rather
    than probing paths one at a time -- see METRIC_BLIND_SPOTS.md class F2.
    """

    def _tree(self, paths):
        return RepoTree(FakeForge(), "owner/repo", list(paths), truncated=False)

    def test_dockerfile_detected(self, collector):
        result = collector._scan_files(self._tree({"Dockerfile"}))
        assert "Dockerfile" in result["containers"]["found"]

    def test_poetry_lock_detected(self, collector):
        result = collector._scan_files(self._tree({"poetry.lock"}))
        assert "Poetry lock" in result["dependency_pinning"]["found"]

    def test_citation_cff_detected(self, collector):
        result = collector._scan_files(self._tree({"CITATION.cff"}))
        assert "CITATION.cff" in result["fair4rs_metadata"]["found"]

    def test_match_is_case_insensitive(self, collector):
        result = collector._scan_files(self._tree({"Poetry.Lock"}))
        assert "Poetry lock" in result["dependency_pinning"]["found"]

    def test_nothing_found(self, collector):
        result = collector._scan_files(self._tree(set()))
        for cat in ("containers", "dependency_pinning", "fair4rs_metadata"):
            assert result[cat]["found"] == []
            assert result[cat]["percentage"] == 0.0


class TestScanFilesGapHandling:
    def test_gapped_tree_reports_every_item_not_collected(self, collector):
        result = collector._scan_files(COLLECTION_GAP)
        containers = result["containers"]
        assert containers["found"] == []
        assert containers["missing"] == []
        assert set(containers["not_collected"]) == set(_FILE_CHECKS["containers"])

    def test_category_fully_gapped_reports_no_percentage(self, collector):
        result = collector._scan_files(COLLECTION_GAP)
        assert result["fair4rs_metadata"]["percentage"] is None
        assert result["fair4rs_metadata"]["count_total"] == 0

    def test_confirmed_missing_is_not_the_same_as_gapped(self, collector):
        tree = RepoTree(FakeForge(), "owner/repo", ["README.md"], truncated=False)
        result = collector._scan_files(tree)
        containers = result["containers"]
        assert containers["not_collected"] == []
        assert set(containers["missing"]) == set(_FILE_CHECKS["containers"])


class TestSemanticVersioningGapHandling:
    def _mock_client(self, status_code, body=None):
        mock_resp = MagicMock()
        mock_resp.status_code = status_code
        mock_resp.json.return_value = body
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        return mock_client

    def test_releases_request_failure_is_not_collected_not_a_confirmed_no(self, collector):
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=ConnectionError("boom"))
        result = asyncio.run(collector._check_semantic_versioning(mock_client, "o/r"))
        assert result["uses_semver"] is False
        assert result["not_collected"] is True

    def test_releases_rate_limited_is_not_collected(self, collector):
        client = self._mock_client(403)
        result = asyncio.run(collector._check_semantic_versioning(client, "o/r"))
        assert result["not_collected"] is True

    def test_tags_request_failure_is_not_collected(self, collector):
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=ConnectionError("boom"))
        result = asyncio.run(collector._check_tags(mock_client, "o/r", 5))
        assert result["uses_semver"] is False
        assert result["not_collected"] is True

    def test_confirmed_no_releases_or_tags_is_a_real_negative(self, collector):
        # 200 with an empty body -- a real, trustworthy "no releases, no tags".
        empty_releases = self._mock_client(200, [])
        result = asyncio.run(collector._check_semantic_versioning(empty_releases, "o/r"))
        assert result["uses_semver"] is False
        assert "not_collected" not in result


class TestScanFilesAnywhereInTree:
    """Containers and environment specs are found wherever the project keeps
    them, but not inside vendored code."""

    def _scan(self, collector, paths):
        return collector._scan_files(RepoTree(FakeForge(), "o/r", paths, truncated=False))

    def test_dockerfile_in_a_subdirectory(self, collector):
        # SUNDIALS: scripts/docker/Dockerfile.
        out = self._scan(collector, ["scripts/docker/Dockerfile", "src/a.c"])
        assert out["containers"]["found"] == ["Dockerfile"]
        assert out["containers"]["details"]["Dockerfile"]["file"] == "scripts/docker/Dockerfile"

    def test_suffixed_and_containerfile_variants(self, collector):
        for path in ["ci/Dockerfile.cuda", "docker/rocm.dockerfile", "Containerfile"]:
            assert "Dockerfile" in self._scan(collector, [path])["containers"]["found"], path

    def test_vendored_dockerfile_does_not_count(self, collector):
        out = self._scan(collector, ["external/googletest/Dockerfile", "third_party/x/Dockerfile"])
        assert out["containers"]["found"] == []

    def test_spack_environment_in_a_subdirectory(self, collector):
        out = self._scan(collector, ["scripts/docker/int64-double/spack.yaml"])
        assert "Environment specification" in out["reproducibility_docs"]["found"]

    def test_uberenv_and_devcontainer(self, collector):
        for path in [".uberenv_config.json", ".devcontainer/devcontainer.json", "ci/environment-gpu.yml"]:
            assert "Environment specification" in self._scan(collector, [path])["reproducibility_docs"]["found"], path

    def test_unrelated_yaml_is_not_an_environment(self, collector):
        out = self._scan(collector, [".github/workflows/ci.yml", "docs/spack-notes.yaml"])
        assert "Environment specification" not in out["reproducibility_docs"]["found"]

    def test_documents_about_containers_are_not_definitions(self, collector):
        out = self._scan(collector, ["docs/installation/singularity.html", "docs/Dockerfile.md",
                                        "docs/_sources/installation/singularity.rst.txt"])
        assert out["containers"]["found"] == []

    def test_apptainer_def_file(self, collector):
        assert "Singularity / Apptainer" in self._scan(
            collector, ["scripts/ci/images/spack/Apptainer.def"])["containers"]["found"]

    def test_docs_build_environment_is_not_the_software_environment(self, collector):
        out = self._scan(collector, ["docs/environment.yml", "doc/source/environment.yaml"])
        assert "Environment specification" not in out["reproducibility_docs"]["found"]


class TestReadmeInstallSection:
    def _docs(self, collector, readme):
        import base64
        from unittest.mock import AsyncMock, patch
        tree = RepoTree(FakeForge(), "o/r", ["README.md", "src/a.py"], truncated=False)
        data = ({"content": base64.b64encode(readme.encode()).decode(), "path": "README.md",
                 "html_url": "https://github.com/o/r#readme"} if readme else None)
        semver = {"uses_semver": False, "releases_checked": 0, "semver_count": 0, "example_tags": []}
        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector, "_check_semantic_versioning", new=AsyncMock(return_value=semver)), \
             patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=data)):
            r = asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))
        return r

    def test_readme_installation_section_counts_as_install_guide(self, collector):
        r = self._docs(collector, "# Pkg\n## Installation\nuv sync\n")
        assert r["has_reproducibility_docs"] is True
        assert r["categories"]["reproducibility_docs"]["details"]["Install / build guide"]["file"] \
            == "README (installation section)"

    def test_readme_without_one_does_not(self, collector):
        assert self._docs(collector, "# Pkg\nSome prose about install.\n")["has_reproducibility_docs"] is False


class TestManagedDependencies:
    def _collect(self, collector, files):
        import base64
        from unittest.mock import patch
        tree = RepoTree(FakeForge(), "o/r", list(files), truncated=False)
        semver = {"uses_semver": False, "releases_checked": 0, "semver_count": 0, "example_tags": []}

        async def get(client, url, params=None):
            path = url.split("/contents/", 1)[-1]
            text = files.get(path)
            return {"content": base64.b64encode(text.encode()).decode()} if text else None

        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector, "_check_semantic_versioning", new=AsyncMock(return_value=semver)), \
             patch.object(collector.forge, "_github_get", side_effect=get):
            return asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))

    def test_fpm_dependency_pinned_to_a_tag(self, collector):
        r = self._collect(collector, {"fpm.toml": '[dependencies]\nlib = {git = "https://x", tag = "3.6.1"}\n'})
        assert r["has_dependency_pinning"]
        assert "Versioned dependency manifest" in r["categories"]["dependency_pinning"]["found"]

    def test_pyproject_with_only_python_and_build_bounds_does_not_count(self, collector):
        r = self._collect(collector, {"pyproject.toml": (
            '[project]\nname = "x"\nversion = "1.0"\nrequires-python = ">=3.9"\n'
            'dependencies = ["numpy"]\n[build-system]\nrequires = ["setuptools>=61"]\n')})
        assert not r["has_dependency_pinning"]

    def test_pyproject_with_versioned_dependencies_counts(self, collector):
        r = self._collect(collector, {"pyproject.toml": '[project]\ndependencies = ["numpy>=1.26", "click"]\n'})
        assert r["has_dependency_pinning"]

    def test_dependabot_for_ci_actions_only_does_not_count(self, collector):
        yml = 'version: 2\nupdates:\n  - package-ecosystem: "github-actions"\n    directory: "/"\n'
        assert not self._collect(collector, {".github/dependabot.yml": yml})["has_dependency_pinning"]

    def test_dependabot_for_the_softwares_packages_counts(self, collector):
        yml = 'version: 2\nupdates:\n  - package-ecosystem: "github-actions"\n  - package-ecosystem: "pip"\n'
        r = self._collect(collector, {".github/dependabot.yml": yml})
        assert "Dependabot dependency updates" in r["categories"]["dependency_pinning"]["found"]

    @pytest.mark.parametrize("path", ["shell.nix", "flake.nix", "pixi.toml",
                                      "spack/packages/py-mypkg/package.py"])
    def test_other_environment_specs(self, collector, path):
        from collectors.quality.reproducibility import _TREE_PATTERNS
        import re
        assert re.search(_TREE_PATTERNS[("reproducibility_docs", "Environment specification")], path)

    def test_spack_internals_are_not_a_recipe(self, collector):
        from collectors.quality.reproducibility import _TREE_PATTERNS
        import re
        assert not re.search(_TREE_PATTERNS[("reproducibility_docs", "Environment specification")],
                             "lib/spack/spack/package.py")


class TestRowEvidence:
    """What each 4.3.3 row found and where it looked, for report.html (#99)."""

    def _collect(self, collector, files, readme=None, semver=None):
        import base64
        from unittest.mock import patch
        tree = RepoTree(FakeForge(), "o/r", list(files), truncated=False)
        semver = semver or {"uses_semver": False, "releases_checked": 0, "semver_count": 0,
                            "example_tags": [], "tags_checked": [], "source": "releases"}

        async def get(client, url, params=None):
            if url.endswith("/readme"):
                if readme is COLLECTION_GAP or not readme:
                    return readme
                return {"content": base64.b64encode(readme.encode()).decode()}
            text = files.get(url.split("/contents/", 1)[-1])
            return {"content": base64.b64encode(text.encode()).decode()} if text else None

        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector, "_check_semantic_versioning", new=AsyncMock(return_value=semver)), \
             patch.object(collector.forge, "_github_get", side_effect=get):
            r = asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))
        return {v["label"]: v["evidence"] for v in r["row_evidence"].values()}

    def test_found_files_keep_their_path_and_link(self, collector):
        ev = self._collect(collector, {"CITATION.cff": "x", ".zenodo.json": "x",
                                       "scripts/docker/Dockerfile": "x"})
        assert ev["FAIR4RS Compliance Assessment"] == {"found": [
            {"path": "CITATION.cff", "url": "https://github.com/o/r/blob/HEAD/CITATION.cff"},
            {"path": ".zenodo.json", "url": "https://github.com/o/r/blob/HEAD/.zenodo.json",
             "text": "Zenodo metadata"},
        ]}
        assert ev["Containerization Excellence"]["found"][0]["path"] == "scripts/docker/Dockerfile"

    def test_nothing_found_says_what_was_looked_for_and_where(self, collector):
        ev = self._collect(collector, {"src/main.c": "x"})["Containerization Excellence"]
        assert ev["missing"] == [{"text": "Dockerfile, docker-compose, Singularity / Apptainer"}]
        searched = {s["text"]: [p["path"] for p in s["paths"]] for s in ev["searched"]}
        assert "docker/Dockerfile" in searched["Paths checked (any capitalization)"]
        assert "anywhere outside vendored directories" in searched["Dockerfile also looked for"][0]

    def test_gapped_tree_claims_nothing(self, collector):
        from unittest.mock import patch
        semver = {"uses_semver": False, "releases_checked": 0, "semver_count": 0,
                  "example_tags": [], "not_collected": True}
        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=COLLECTION_GAP)), \
             patch.object(collector, "_check_semantic_versioning", new=AsyncMock(return_value=semver)):
            r = asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))
        assert all(v["evidence"] == {} for v in r["row_evidence"].values())

    def test_environment_management_lists_what_it_read(self, collector):
        dependabot = 'version: 2\nupdates:\n  - package-ecosystem: "github-actions"\n'
        ev = self._collect(collector, {
            "pyproject.toml": '[project]\ndependencies = ["numpy"]\n',
            ".github/dependabot.yml": dependabot,
        })["Environment Management"]
        assert ev["missing"][0]["text"].startswith("a lockfile, a manifest")
        searched = {s["text"]: [p["path"] for p in s["paths"]] for s in ev["searched"]}
        assert searched["Root manifests read for version constraints "
                        "(pyproject.toml, fpm.toml, Project.toml)"] == ["pyproject.toml"]
        assert searched["Dependabot configuration read (it updates only github-actions)"] == [
            ".github/dependabot.yml"]
        assert "spack.yaml" in searched["Environment specification paths checked (any capitalization)"]

    def test_environment_management_without_manifests_or_dependabot(self, collector):
        ev = self._collect(collector, {"src/main.c": "x"})["Environment Management"]
        searched = {s["text"]: s["paths"] for s in ev["searched"]}
        assert searched["Root manifests read for version constraints "
                        "(pyproject.toml, fpm.toml, Project.toml)"] == []
        assert searched["Dependabot configuration (.github/dependabot.yml, "
                        ".github/dependabot.yaml)"] == []

    def test_unreadable_manifest_is_not_reported_as_absent(self, collector):
        # Present in the tree, but its contents didn't come back.
        ev = self._collect(collector, {"pyproject.toml": ""})["Environment Management"]
        assert not any(s["text"].startswith("Root manifests") for s in ev["searched"])

    def test_environment_specification_counts_for_environment_management(self, collector):
        ev = self._collect(collector, {"share/spack/spack.yaml": "x"})["Environment Management"]
        assert ev == {"found": [{"path": "share/spack/spack.yaml", "text": "Environment specification",
                                 "url": "https://github.com/o/r/blob/HEAD/share/spack/spack.yaml"}]}

    def test_readme_read_without_an_install_section_is_said(self, collector):
        ev = self._collect(collector, {"src/main.c": "x"}, readme="# Pkg\ntext\n")
        missing = [m["text"] for m in ev["Reproducibility Documentation"]["missing"]]
        assert missing[0] == "Install / build guide, Release / build notes, Environment specification"
        assert missing[1].startswith(
            "an installation section in the README (a heading or link text: install")

    def test_gapped_readme_is_not_claimed_as_read(self, collector):
        ev = self._collect(collector, {"src/main.c": "x"}, readme=COLLECTION_GAP)
        assert len(ev["Reproducibility Documentation"]["missing"]) == 1

    def test_readme_install_section_is_found_in_the_readme(self, collector):
        ev = self._collect(collector, {"src/main.c": "x"}, readme="# Pkg\n## Building\nmake\n")
        assert ev["Reproducibility Documentation"]["found"] == [{
            "text": "Install / build guide", "path": "README (installation section)",
            "url": "https://github.com/o/r"}]


class TestVersioningEvidence:
    def test_tags_that_carried_a_version_by_scheme(self):
        from collectors.quality.reproducibility import _versioning_evidence
        semver = ReproducibilityCollector._summarize_tags(["26.09", "v1.2.3", "nightly", "26.08"])
        assert _versioning_evidence(semver) == {"found": [
            {"text": "26.09, 26.08 (calendar versions)"}, {"text": "v1.2.3 (semantic versions)"}]}

    def test_release_tags_without_a_version(self):
        from collectors.quality.reproducibility import _versioning_evidence
        semver = {**ReproducibilityCollector._summarize_tags(["Initial release"]), "source": "releases"}
        ev = _versioning_evidence(semver)
        assert ev["missing"][0]["text"].startswith("a version in any tag checked")
        assert ev["searched"] == [{"text": "Tags of the most recent releases checked",
                                   "paths": [{"path": "Initial release"}]}]

    def test_no_releases_says_tags_were_checked_instead(self, collector):
        from collectors.quality.reproducibility import _versioning_evidence
        release_resp = MagicMock(status_code=200)
        release_resp.json.return_value = []
        tag_resp = MagicMock(status_code=200)
        tag_resp.json.return_value = [{"name": "nightly"}]
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[release_resp, tag_resp])
        semver = asyncio.run(collector._check_semantic_versioning(client, "o/r"))
        assert _versioning_evidence(semver)["searched"] == [
            {"text": "Published releases", "paths": []},
            {"text": "Tags checked instead", "paths": [{"path": "nightly"}]},
        ]

    def test_gap_claims_nothing(self):
        from collectors.quality.reproducibility import _versioning_evidence
        assert _versioning_evidence({"uses_semver": False, "not_collected": True}) == {}

    def test_every_tree_search_is_described(self):
        from collectors.quality.reproducibility import _TREE_PATTERNS, _TREE_SEARCHES
        assert _TREE_SEARCHES.keys() == _TREE_PATTERNS.keys()


class TestReportRendering:
    def test_row_evidence_reaches_the_four_three_three_rows(self):
        from orchestrator import MetricsOrchestrator
        from package_report import build_report, render_package_report
        orchestrator = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        collector = ReproducibilityCollector(GitHubForge())
        categories = collector._scan_files(
            RepoTree(FakeForge(), "o/r", ["CITATION.cff", "src/main.c"], truncated=False))
        categories["semantic_versioning"] = {
            **ReproducibilityCollector._summarize_tags(["v1.2.3"]), "source": "releases"}
        reproducibility = {
            "has_fair4rs_metadata": True, "has_container": False,
            "uses_semantic_versioning": True, "has_dependency_pinning": False,
            "has_reproducibility_docs": False, "categories": categories,
            "overall_score": {"percentage": 50.0},
            "row_evidence": collector._row_evidence(categories, None, False),
        }
        metrics = {"overall_score": 0, "last_updated": "2026-11-05T00:00:00+00:00", "dimensions": {
            "impact": {"score": 0.0, "metadata": {"status": "placeholder"}},
            "ecosystem": {"score": 0.0, "sub_results": {}},
            "quality": {"score": 50.0, "sub_results": {"reproducibility": reproducibility}},
        }}
        dashboard = DashboardFormatter().format(metrics, {})
        report = build_report("o/r", dashboard, metrics, orchestrator._metric_weights())
        sec = next(s for d in report["dimensions"] for s in d["sections"] if s["number"] == "4.3.3")
        rows = {r["label"]: r["evidence"] for r in sec["rows"]}
        assert rows["FAIR4RS Compliance Assessment"]["found"][0]["path"] == "CITATION.cff"
        assert rows["Containerization Excellence"]["missing"][0]["text"].startswith("Dockerfile")
        assert rows["Version Control Best Practices"]["found"] == [
            {"text": "v1.2.3 (semantic versions)"}]

        page = render_package_report("o/r", dashboard, metrics, orchestrator._metric_weights())
        assert ('<b>Found:</b> <a href="https://github.com/o/r/blob/HEAD/CITATION.cff">'
                'CITATION.cff</a>') in page
        assert "<b>Found:</b> v1.2.3 (semantic versions)" in page
        assert "<b>Not found:</b> Dockerfile, docker-compose, Singularity / Apptainer" in page
        assert "<b>Paths checked (any capitalization):</b> Dockerfile, docker/Dockerfile" in page
        assert "<b>Lockfile paths checked (any capitalization):</b> requirements.txt" in page


def _collect_fake(forge, package=None):
    package = package or {"name": "r", "repo_url": "https://github.com/o/r"}
    return asyncio.run(ReproducibilityCollector(forge).collect(package))


def _section(result):
    from formatters.dashboard.common import Context
    from formatters.dashboard.quality import format_reproducibility
    return format_reproducibility(Context({"quality": {"sub_results": {"reproducibility": result}}}))


class TestScoreMatchesRows:
    """The section's "Score: x/5" and the collector's percentage come from
    the same pass/fail per row."""

    def test_trilinos_five_of_five_scores_100(self):
        # CITATION.cff, a Dockerfile, Dependabot for its own packages, an
        # INSTALL guide and versioned releases: 5/5 on the page, 33.3 before.
        forge = FakeForge(
            files={"CITATION.cff": "x", "Dockerfile": "x", "INSTALL.md": "x",
                   ".github/dependabot.yml": "updates:\n  - package-ecosystem: pip\n"},
            release_list=[{"tag_name": "trilinos-release-17-3-0", "published_at": "2026-11-01"}])
        r = _collect_fake(forge)
        assert "Score:</strong> 5/5" in _section(r)
        assert r["overall_score"]["percentage"] == 100.0

    def test_managed_dependencies_are_counted_in_the_category(self):
        forge = FakeForge(files={".github/dependabot.yml": "updates:\n  - package-ecosystem: pip\n"})
        pinning = _collect_fake(forge)["categories"]["dependency_pinning"]
        assert pinning["found"] == ["Dependabot dependency updates"]
        assert (pinning["count_found"], pinning["percentage"]) == (1, 100.0)

    @pytest.mark.parametrize("files, rows", [
        ({"README.md": "x"}, 0),
        ({"CITATION.cff": "x", "codemeta.json": "x"}, 1),
        ({"CITATION.cff": "x", "docker-compose.yml": "x", "CHANGELOG.md": "x"}, 3),
    ])
    def test_percentage_is_the_share_of_rows_shown(self, files, rows):
        r = _collect_fake(FakeForge(files=files))
        assert f"Score:</strong> {rows}/5" in _section(r)
        assert r["overall_score"]["percentage"] == rows * 20.0


class TestRequirementsTxtLock:
    def test_unpinned_requirements_is_not_a_lock(self):
        r = _collect_fake(FakeForge(files={"requirements.txt": "httpx>=0.24.0\npyyaml>=6.0\n"}))
        assert not r["has_dependency_pinning"]
        assert "Environment Management:</strong> ✗" in _section(r)
        missing = r["row_evidence"]["environment"]["evidence"]["missing"]
        assert missing[1]["path"] == "requirements.txt"
        assert "only 0 of 2 are pinned" in missing[1]["text"]

    def test_partly_pinned_requirements_is_not_a_lock(self):
        text = "torch==2.2.0\nray[tune]>=2.0.0\n"
        assert not _collect_fake(FakeForge(files={"requirements.txt": text}))["has_dependency_pinning"]

    def test_fully_pinned_requirements_is_a_lock(self):
        text = ("# pip-compile output\n-r base.txt\nnumpy==1.26.4 \\\n    --hash=sha256:abc\n"
                "torch==2.2.0+cu118 ; python_version >= '3.9'\n")
        r = _collect_fake(FakeForge(files={"requirements.txt": text}))
        assert r["categories"]["dependency_pinning"]["found"] == ["pip lock (requirements.txt)"]

    def test_unreadable_requirements_is_not_a_confirmed_miss(self):
        r = _collect_fake(FakeForge(files={"requirements.txt": "numpy==1\n"},
                                    gap_paths={"requirements.txt"}))
        assert "Environment Management:</strong> Unavailable this run" in _section(r)


class TestSharedLockfiles:
    @pytest.mark.parametrize("path", ["Gemfile.lock", "pixi.lock"])
    def test_same_lockfiles_as_supply_chain(self, collector, path):
        from collectors.common import LOCKFILES
        assert _FILE_CHECKS["dependency_pinning"] == LOCKFILES
        assert collector._scan_files(_tree(path))["dependency_pinning"]["found"]


class TestPublishedContainerImage:
    def test_e4s_image_counts_as_in_four_three_five(self, monkeypatch):
        from collectors.quality import accessibility
        monkeypatch.setattr(accessibility, "_e4s_specs", {"ginkgo"})
        r = _collect_fake(FakeForge(files={"README.md": "x"}),
                          {"name": "ginkgo", "repo_url": "https://github.com/o/r",
                           "spack_match": {"name": "ginkgo"}})
        assert r["has_container"]
        assert r["categories"]["containers"]["found"] == ["E4S container image (Spack package ginkgo)"]
        assert "Containerization Excellence:</strong> ✓" in _section(r)

    def test_image_documented_in_readme(self):
        readme = "## Containers\n```\n$ docker pull ghcr.io/scorec/pcms:develop\n```\n"
        r = _collect_fake(FakeForge(files={"README.md": readme}, readme_text=readme))
        assert r["categories"]["containers"]["found"] == [
            "Published container image (ghcr.io/scorec/pcms:develop)"]

    @pytest.mark.parametrize("readme, image", [
        ("docker run --rm -it myorg/tool:1.2 bash", "myorg/tool:1.2"),
        ("apptainer pull docker://ghcr.io/o/r:latest", "docker://ghcr.io/o/r:latest"),
        ("singularity pull library://sylabs/lolcow", "library://sylabs/lolcow"),
        ("Build it yourself: docker build -t tool .\ndocker run tool", None),
        ("docker run -v data/dir:/x tool", None),
    ])
    def test_readme_image_matching(self, readme, image):
        from collectors.common import readme_container_image
        assert readme_container_image(readme) == image

    def test_no_image_stays_a_miss(self):
        r = _collect_fake(FakeForge(files={"README.md": "x"}, readme_text="# r\n"))
        assert not r["has_container"]


class TestLatestVersionsShown:
    def test_dated_version_tags_newest_first(self):
        # omega_h: no release objects; the tags API lists v9.17.x (2018)
        # ahead of scorec-v11.2.0 (2026) because it sorts by name.
        forge = FakeForge(
            tag_list=[{"name": "v9.17.2"}, {"name": "v9.17.1"}, {"name": "scorec-v11.2.0"}],
            version_tag_list=[
                {"tag_name": "v9.17.2", "published_at": "2018-05-01T00:00:00Z", "from_tag": True},
                {"tag_name": "scorec-v11.2.0", "published_at": "2026-07-26T00:00:00Z", "from_tag": True},
                {"tag_name": "scorec-v11.1.0", "published_at": "2026-03-01T00:00:00Z", "from_tag": True},
            ])
        semver = _collect_fake(forge)["categories"]["semantic_versioning"]
        assert semver["example_tags"][:2] == ["scorec-v11.2.0", "scorec-v11.1.0"]
        assert semver["source"] == "tags"

    def test_newer_tag_without_a_release_object_is_shown(self):
        forge = FakeForge(
            release_list=[{"tag_name": "v0.31", "published_at": "2021-01-01T00:00:00Z"}],
            version_tag_list=[{"tag_name": "2.1.2", "published_at": "2024-08-19T00:00:00Z",
                               "from_tag": True}])
        assert _collect_fake(forge)["categories"]["semantic_versioning"]["example_tags"] == [
            "2.1.2", "v0.31"]

    def test_back_filled_releases_are_dated_by_their_commits(self):
        # upcxx published its whole release history as Release objects in
        # 2026; created_at is each tagged commit's date.
        forge = FakeForge(release_list=[
            {"tag_name": "upcxx-2023.3.0", "published_at": "2026-04-06T00:00:00Z",
             "created_at": "2023-03-31T00:00:00Z"},
            {"tag_name": "upcxx-2025.10.1", "published_at": "2025-11-02T00:00:00Z",
             "created_at": "2025-11-01T00:00:00Z"},
        ])
        semver = _collect_fake(forge)["categories"]["semantic_versioning"]
        assert semver["example_tags"][0] == "upcxx-2025.10.1"
