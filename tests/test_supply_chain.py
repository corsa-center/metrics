"""Unit tests for SupplyChainCollector (CASS Section 4.3.8)."""

import asyncio
import base64
import httpx
import pytest
from formatters.dashboard import DashboardFormatter
from unittest.mock import AsyncMock, MagicMock, patch

from collectors.common import COLLECTION_GAP, LOCKFILES, RepoTree
from formatters.dashboard.common import sub_row
from collectors.quality.supply_chain import (
    SupplyChainCollector, _parse_pinned_pypi_deps, _parse_uv_lock,
    _parse_poetry_lock, _parse_cargo_lock, _parse_go_sum, _parse_pipfile_lock,
)
from tests.fakes import FakeForge
from forge.github import GitHubForge


@pytest.fixture
def collector():
    return SupplyChainCollector(GitHubForge())


class TestEmptyResult:
    def test_structure(self, collector):
        result = collector._empty_result("MyPkg")
        assert result["package_name"] == "MyPkg"
        assert result["has_sbom"] is False
        assert result["has_build_provenance"] is False
        assert result["overall_score"] == {"score": None, "max_score": 0, "percentage": None}
        for sub in result["sub_metrics"].values():
            assert sub["not_collected"] is True

    def test_rows_read_unavailable_not_failed(self, collector):
        sub = collector._empty_result("MyPkg")["sub_metrics"]
        for key in ("sbom_detection", "build_provenance"):
            row = sub_row(sub, key)
            assert "Unavailable this run" in row
            assert "✗" not in row


class TestCollectInvalidUrl:
    def test_invalid_url_returns_empty(self, collector):
        result = asyncio.run(
            collector.collect({"name": "Bad", "repo_url": "not-a-url"})
        )
        assert result["has_sbom"] is False
        assert result["repository"] == "unknown"


class TestFindSbom:
    def test_root_file_wins(self, collector):
        result = collector._find_sbom("https://github.com/o/r/blob/main/sbom.spdx.json", [])
        assert result["passing"] is True
        assert result["value"] == "Committed to repository"

    def test_release_asset_match(self, collector):
        assets = [{"name": "app-v1.0.0.sbom.spdx.json", "url": "http://x", "release": "v1.0.0"}]
        result = collector._find_sbom(None, assets)
        assert result["passing"] is True
        assert "v1.0.0" in result["value"]

    def test_cyclonedx_asset_match(self, collector):
        assets = [{"name": "bom.cdx.json", "url": "http://x", "release": "v2.0.0"}]
        result = collector._find_sbom(None, assets)
        assert result["passing"] is True

    def test_no_match(self, collector):
        assets = [{"name": "checksums.txt", "url": "http://x", "release": "v1.0.0"}]
        result = collector._find_sbom(None, assets)
        assert result["passing"] is False
        assert result["value"] == "No SBOM found"

    def test_unrelated_filename_is_not_a_false_positive(self, collector):
        # "bom.xml" hint shouldn't match an unrelated file like "abomination.txt"
        assets = [{"name": "abomination.txt", "url": "http://x", "release": "v1"}]
        result = collector._find_sbom(None, assets)
        assert result["passing"] is False

    def test_no_match_under_gap_is_not_collected_not_a_negative(self, collector):
        result = collector._find_sbom(None, [], has_gap=True)
        assert result["passing"] is False
        assert result["not_collected"] is True

    def test_positive_match_survives_a_gap_elsewhere(self, collector):
        # Found in a release asset despite has_gap=True (e.g. the root
        # check gapped but the release-assets fetch succeeded) -- still real.
        assets = [{"name": "sbom.spdx.json", "url": "http://x", "release": "v1"}]
        result = collector._find_sbom(None, assets, has_gap=True)
        assert result["passing"] is True
        assert "not_collected" not in result


class TestFindProvenance:
    def test_intoto_attestation_match(self, collector):
        assets = [{"name": "multiple.intoto.jsonl", "url": "http://x", "release": "v1.0.0"}]
        result = collector._find_provenance(assets)
        assert result["passing"] is True

    def test_slsa_match(self, collector):
        assets = [{"name": "slsa-provenance.json", "url": "http://x", "release": "v1.0.0"}]
        result = collector._find_provenance(assets)
        assert result["passing"] is True

    def test_no_match(self, collector):
        assets = [{"name": "release.tar.gz", "url": "http://x", "release": "v1.0.0"}]
        result = collector._find_provenance(assets)
        assert result["passing"] is False
        assert result["value"] == "No build provenance found"

    def test_no_match_under_gap_is_not_collected_not_a_negative(self, collector):
        result = collector._find_provenance([], has_gap=True)
        assert result["passing"] is False
        assert result["not_collected"] is True


class TestComputeOverall:
    def test_both_passing(self, collector):
        sub = {
            "sbom_detection": {"passing": True},
            "build_provenance": {"passing": True},
            "dependency_vulnerability_posture": {"passing": False, "not_collected": True},
            "dependency_freshness": {"passing": False, "not_collected": True},
        }
        overall = collector._compute_overall(sub)
        assert overall == {"score": 2, "max_score": 2, "percentage": 100.0}

    def test_not_collected_excluded_from_max_score(self, collector):
        sub = {
            "sbom_detection": {"passing": False},
            "build_provenance": {"passing": False},
            "dependency_vulnerability_posture": {"passing": False, "not_collected": True},
            "dependency_freshness": {"passing": False, "not_collected": True},
        }
        overall = collector._compute_overall(sub)
        assert overall["max_score"] == 2
        assert overall["score"] == 0

    def test_all_not_collected_gives_no_percentage_not_error(self, collector):
        sub = {"x": {"passing": False, "not_collected": True}}
        overall = collector._compute_overall(sub)
        assert overall == {"score": 0, "max_score": 0, "percentage": None}

    def test_unmeasured_excluded_from_max_score(self, collector):
        # No lockfile to check is neither a pass nor a fail.
        sub = {
            "sbom_detection": {"passing": True},
            "build_provenance": {"passing": False},
            "dependency_vulnerability_posture": {"passing": False, "unmeasured": True},
        }
        assert collector._compute_overall(sub) == {"score": 1, "max_score": 2, "percentage": 50.0}


class TestCheckRootSbom:
    """_check_root_sbom now takes a RepoTree (or COLLECTION_GAP) directly --
    see METRIC_BLIND_SPOTS.md class F1.
    """

    def test_found(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["sbom.spdx.json"], truncated=False)
        url, saw_gap = collector._check_root_sbom(tree)
        assert url is not None
        assert saw_gap is False

    def test_not_found(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        url, saw_gap = collector._check_root_sbom(tree)
        assert url is None
        assert saw_gap is False

    def test_gapped_tree_is_tracked(self, collector):
        url, saw_gap = collector._check_root_sbom(COLLECTION_GAP)
        assert url is None
        assert saw_gap is True

    def test_match_is_case_insensitive(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["SBOM.SPDX.JSON"], truncated=False)
        url, saw_gap = collector._check_root_sbom(tree)
        assert url is not None


class TestFetchReleaseAssets:
    def _mock_client(self, status_code, body=None):
        mock_resp = MagicMock()
        mock_resp.status_code = status_code
        mock_resp.json.return_value = body
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        return mock_client

    def test_flattens_assets_across_releases(self, collector):
        releases = [
            {"tag_name": "v2.0.0", "assets": [{"name": "a.tar.gz", "browser_download_url": "u1"}]},
            {"tag_name": "v1.0.0", "assets": [{"name": "sbom.json", "browser_download_url": "u2"}]},
        ]
        client = self._mock_client(200, releases)
        assets, is_gap, _ = asyncio.run(collector._fetch_release_assets(client, "o/r"))
        assert len(assets) == 2
        assert assets[1]["release"] == "v1.0.0"
        assert is_gap is False

    def test_no_assets(self, collector):
        client = self._mock_client(200, [{"tag_name": "v1.0.0", "assets": []}])
        assets, is_gap, _ = asyncio.run(collector._fetch_release_assets(client, "o/r"))
        assert assets == []
        assert is_gap is False

    def test_confirmed_404_is_a_real_empty_list_not_a_gap(self, collector):
        # A repo with no releases at all -- a real, trustworthy result.
        client = self._mock_client(404)
        assets, is_gap, _ = asyncio.run(collector._fetch_release_assets(client, "o/r"))
        assert assets == []
        assert is_gap is False

    def test_request_failure_is_a_gap_not_a_confirmed_empty_list(self, collector):
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("boom"))
        assets, is_gap, _ = asyncio.run(collector._fetch_release_assets(mock_client, "o/r"))
        assert assets == []
        assert is_gap is True

    def test_rate_limited_after_retries_is_a_gap(self, collector):
        client = self._mock_client(403)
        assets, is_gap, _ = asyncio.run(collector._fetch_release_assets(client, "o/r"))
        assert assets == []
        assert is_gap is True


class TestParsePinnedPypiDeps:
    """OSV.dev's query API takes a single version, not a range -- only an
    exact == pin is a checkable dependency.
    """

    def test_exact_pin_parsed(self):
        assert _parse_pinned_pypi_deps("numpy==1.24.0") == [("numpy", "1.24.0")]

    def test_range_specifier_skipped(self):
        assert _parse_pinned_pypi_deps("numpy>=1.20") == []

    def test_bare_name_skipped(self):
        assert _parse_pinned_pypi_deps("numpy") == []

    def test_comment_and_blank_lines_ignored(self):
        text = "# a comment\n\nnumpy==1.24.0\n"
        assert _parse_pinned_pypi_deps(text) == [("numpy", "1.24.0")]

    def test_pip_option_lines_skipped(self):
        text = "-e .\n-r base.txt\n--index-url https://example.com\nnumpy==1.24.0"
        assert _parse_pinned_pypi_deps(text) == [("numpy", "1.24.0")]

    def test_extras_bracket_stripped(self):
        assert _parse_pinned_pypi_deps("requests[security]==2.31.0") == [
            ("requests", "2.31.0")
        ]

    def test_environment_marker_stripped(self):
        text = 'numpy==1.24.0; python_version >= "3.8"'
        assert _parse_pinned_pypi_deps(text) == [("numpy", "1.24.0")]

    def test_inline_comment_stripped(self):
        assert _parse_pinned_pypi_deps("numpy==1.24.0  # pinned for CI") == [
            ("numpy", "1.24.0")
        ]

    def test_vcs_requirement_skipped(self):
        text = "git+https://github.com/foo/bar.git@v1.0#egg=bar"
        assert _parse_pinned_pypi_deps(text) == []

    def test_multiple_lines(self):
        text = "numpy==1.24.0\nscipy>=1.10\npandas==2.0.1\n"
        assert _parse_pinned_pypi_deps(text) == [
            ("numpy", "1.24.0"), ("pandas", "2.0.1"),
        ]


class TestQueryOsvBatch:
    def _client(self, status_code, body=None, side_effect=None):
        client = AsyncMock()
        if side_effect:
            client.post = AsyncMock(side_effect=side_effect)
        else:
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = body or {}
            client.post = AsyncMock(return_value=resp)
        return client

    def test_no_vulnerabilities_returns_empty(self, collector):
        client = self._client(200, {"results": [{}]})
        result = asyncio.run(collector._query_osv_batch(client, [("PyPI", "numpy", "1.24.0")]))
        assert result == []

    def test_vulnerable_dependency_returned(self, collector):
        client = self._client(200, {"results": [
            {"vulns": [{"id": "GHSA-xxxx"}]},
            {},
        ]})
        deps = [("PyPI", "requests", "2.6.0"), ("PyPI", "numpy", "1.24.0")]
        result = asyncio.run(collector._query_osv_batch(client, deps))
        assert result == [("PyPI", "requests", "2.6.0", ["GHSA-xxxx"])]

    def test_multiple_ecosystems_in_one_batch(self, collector):
        client = self._client(200, {"results": [{}, {"vulns": [{"id": "GHSA-yyyy"}]}]})
        deps = [("PyPI", "numpy", "1.24.0"), ("crates.io", "serde", "1.0.0")]
        result = asyncio.run(collector._query_osv_batch(client, deps))
        assert result == [("crates.io", "serde", "1.0.0", ["GHSA-yyyy"])]

    def test_non_200_is_a_gap(self, collector):
        client = self._client(500)
        result = asyncio.run(collector._query_osv_batch(client, [("PyPI", "numpy", "1.24.0")]))
        assert result is COLLECTION_GAP

    def test_network_exception_is_a_gap(self, collector):
        client = self._client(None, side_effect=httpx.ConnectError("boom"))
        result = asyncio.run(collector._query_osv_batch(client, [("PyPI", "numpy", "1.24.0")]))
        assert result is COLLECTION_GAP

    def test_empty_deps_list(self, collector):
        client = self._client(200, {"results": []})
        result = asyncio.run(collector._query_osv_batch(client, []))
        assert result == []


class TestCheckDependencyVulnerabilities:
    def test_gapped_tree_is_not_collected(self, collector):
        result = asyncio.run(
            collector._check_dependency_vulnerabilities(None, "o/r", COLLECTION_GAP)
        )
        assert result["not_collected"] is True

    def test_no_lockfile_is_not_measured_not_a_pass(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        result = asyncio.run(
            collector._check_dependency_vulnerabilities(None, "o/r", tree)
        )
        assert result["passing"] is False
        assert result["unmeasured"] is True
        assert "no dependency lockfile" in result["value"]
        assert sub_row({"d": result}, "d") == (
            "<p><strong>Dependency Vulnerability Posture:</strong> "
            "Not measured: no dependency lockfile at the repository root</p>")

    def test_nested_requirements_txt_not_matched(self, collector):
        # docs/requirements.txt is Sphinx tooling, not the project's own
        # dependency surface -- deliberately out of scope.
        tree = RepoTree(FakeForge(), "o/r", ["docs/requirements.txt"], truncated=False)
        result = asyncio.run(
            collector._check_dependency_vulnerabilities(None, "o/r", tree)
        )
        assert result["unmeasured"] is True
        assert "no dependency lockfile" in result["value"]

    def test_clean_scan_passes(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt"], truncated=False)
        content = base64.b64encode(b"numpy==1.24.0\n").decode()

        async def fake_get(client, url, params=None):
            return {"content": content}

        async def fake_batch(client, deps):
            return []

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["passing"] is True
        assert "0 of 1" in result["value"]

    def test_vulnerable_dependency_fails(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt"], truncated=False)
        content = base64.b64encode(b"requests==2.6.0\n").decode()

        async def fake_get(client, url, params=None):
            return {"content": content}

        async def fake_batch(client, deps):
            return [("PyPI", "requests", "2.6.0", ["GHSA-xxxx"])]

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["passing"] is False
        assert result["detail"] == ["requests==2.6.0 (PyPI)"]

    def test_no_pinned_deps_is_not_measured(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt"], truncated=False)
        content = base64.b64encode(b"numpy>=1.20\nscipy\n").decode()

        async def fake_get(client, url, params=None):
            return {"content": content}

        with patch.object(collector.forge, "_github_get", side_effect=fake_get):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["passing"] is False
        assert result["unmeasured"] is True
        assert "no exactly-pinned registry dependencies" in result["value"]

    def test_content_fetch_gap_is_not_collected(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt"], truncated=False)

        async def fake_get(client, url, params=None):
            return COLLECTION_GAP

        with patch.object(collector.forge, "_github_get", side_effect=fake_get):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["not_collected"] is True

    def test_osv_query_gap_is_not_collected(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt"], truncated=False)
        content = base64.b64encode(b"numpy==1.24.0\n").decode()

        async def fake_get(client, url, params=None):
            return {"content": content}

        async def fake_batch(client, deps):
            return COLLECTION_GAP

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["not_collected"] is True

    def test_multiple_lockfiles_merged_into_one_query(self, collector):
        # A repo can pin dependencies more than one way -- Python bindings
        # via requirements.txt alongside a Rust component's Cargo.lock.
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt", "Cargo.lock"], truncated=False)
        py_content = base64.b64encode(b"numpy==1.24.0\n").decode()
        cargo_content = base64.b64encode(
            b'[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            b'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        ).decode()

        async def fake_get(client, url, params=None):
            if "requirements.txt" in url:
                return {"content": py_content}
            return {"content": cargo_content}

        seen = []

        async def fake_batch(client, deps):
            seen.extend(deps)
            return []

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["passing"] is True
        assert set(seen) == {("PyPI", "numpy", "1.24.0"), ("crates.io", "serde", "1.0.0")}

    def test_a_positive_finding_stands_despite_a_gap_on_another_lockfile(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt", "Cargo.lock"], truncated=False)
        py_content = base64.b64encode(b"requests==2.6.0\n").decode()

        async def fake_get(client, url, params=None):
            if "requirements.txt" in url:
                return {"content": py_content}
            return COLLECTION_GAP  # Cargo.lock content fetch fails

        async def fake_batch(client, deps):
            return [("PyPI", "requests", "2.6.0", ["GHSA-xxxx"])]

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        assert result["passing"] is False
        assert "not_collected" not in result

    def test_clean_result_with_a_gap_on_another_lockfile_is_not_collected(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["requirements.txt", "Cargo.lock"], truncated=False)
        py_content = base64.b64encode(b"numpy==1.24.0\n").decode()

        async def fake_get(client, url, params=None):
            if "requirements.txt" in url:
                return {"content": py_content}
            return COLLECTION_GAP

        async def fake_batch(client, deps):
            return []

        with patch.object(collector.forge, "_github_get", side_effect=fake_get), \
             patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            result = asyncio.run(
                collector._check_dependency_vulnerabilities(None, "o/r", tree)
            )
        # A clean scan of requirements.txt alone can't stand in for the
        # Cargo.lock that couldn't be read -- it might have held the issue.
        assert result["not_collected"] is True


class TestParseUvLock:
    def test_registry_sourced_package_included(self):
        text = (
            '[[package]]\nname = "requests"\nversion = "2.31.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )
        assert _parse_uv_lock(text) == [("requests", "2.31.0")]

    def test_path_sourced_package_excluded(self):
        text = (
            '[[package]]\nname = "mypkg"\nversion = "0.1.0"\n'
            'source = { editable = "." }\n'
        )
        assert _parse_uv_lock(text) == []

    def test_git_sourced_package_excluded(self):
        text = (
            '[[package]]\nname = "mypkg"\nversion = "0.1.0"\n'
            'source = { git = "https://github.com/foo/bar" }\n'
        )
        assert _parse_uv_lock(text) == []

    def test_invalid_toml_returns_empty(self):
        assert _parse_uv_lock("not valid toml {{{") == []

    def test_no_package_table_returns_empty(self):
        assert _parse_uv_lock("version = 1\n") == []


class TestParsePoetryLock:
    def test_default_source_is_a_registry_package(self):
        # poetry.lock only records [package.source] for git/url/directory/
        # file dependencies -- its ABSENCE means a normal PyPI package.
        text = '[[package]]\nname = "requests"\nversion = "2.31.0"\n'
        assert _parse_poetry_lock(text) == [("requests", "2.31.0")]

    def test_legacy_index_source_still_included(self):
        text = (
            '[[package]]\nname = "requests"\nversion = "2.31.0"\n'
            '[package.source]\ntype = "legacy"\nurl = "https://example.com/simple"\n'
        )
        assert _parse_poetry_lock(text) == [("requests", "2.31.0")]

    def test_git_source_excluded(self):
        text = (
            '[[package]]\nname = "mypkg"\nversion = "0.1.0"\n'
            '[package.source]\ntype = "git"\nurl = "https://github.com/foo/bar"\n'
        )
        assert _parse_poetry_lock(text) == []

    def test_directory_source_excluded(self):
        text = (
            '[[package]]\nname = "mypkg"\nversion = "0.1.0"\n'
            '[package.source]\ntype = "directory"\nurl = "./local"\n'
        )
        assert _parse_poetry_lock(text) == []

    def test_invalid_toml_returns_empty(self):
        assert _parse_poetry_lock("not valid toml {{{") == []


class TestParseCargoLock:
    def test_registry_sourced_package_included(self):
        text = (
            '[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        )
        assert _parse_cargo_lock(text) == [("serde", "1.0.0")]

    def test_workspace_crate_with_no_source_excluded(self):
        # The workspace's own crates have no source field at all.
        text = '[[package]]\nname = "my-local-crate"\nversion = "0.1.0"\n'
        assert _parse_cargo_lock(text) == []

    def test_git_sourced_package_excluded(self):
        text = (
            '[[package]]\nname = "mycrate"\nversion = "0.1.0"\n'
            'source = "git+https://github.com/foo/bar#abc123"\n'
        )
        assert _parse_cargo_lock(text) == []

    def test_invalid_toml_returns_empty(self):
        assert _parse_cargo_lock("not valid toml {{{") == []

    def test_multiple_packages(self):
        text = (
            '[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n\n'
            '[[package]]\nname = "local-crate"\nversion = "0.1.0"\n'
        )
        assert _parse_cargo_lock(text) == [("serde", "1.0.0")]


class TestParseGoSum:
    def test_content_hash_line_included(self):
        text = "github.com/gin-gonic/gin v1.7.0 h1:jGZM8QwSXvipzXW4gAG8AGN0nfp/1QLZC/QVjyGH5Ys=\n"
        assert _parse_go_sum(text) == [("github.com/gin-gonic/gin", "v1.7.0")]

    def test_go_mod_line_excluded(self):
        # Each module also gets a "/go.mod h1:..." line -- a duplicate of
        # the same (module, version) pair that must not be double-counted.
        text = (
            "github.com/gin-gonic/gin v1.7.0 h1:jGZM8QwSXvipzXW4gAG8AGN0nfp/1QLZC/QVjyGH5Ys=\n"
            "github.com/gin-gonic/gin v1.7.0/go.mod h1:jD2toBW3GZUr5UMcdX21G4wIt0Zjuvcz/1BqRDwFdCU=\n"
        )
        assert _parse_go_sum(text) == [("github.com/gin-gonic/gin", "v1.7.0")]

    def test_duplicate_content_hash_lines_deduped(self):
        text = (
            "github.com/gin-gonic/gin v1.7.0 h1:aaa=\n"
            "github.com/gin-gonic/gin v1.7.0 h1:aaa=\n"
        )
        assert _parse_go_sum(text) == [("github.com/gin-gonic/gin", "v1.7.0")]

    def test_malformed_lines_skipped(self):
        assert _parse_go_sum("not a go.sum line at all\n") == []

    def test_multiple_modules(self):
        text = (
            "github.com/gin-gonic/gin v1.7.0 h1:aaa=\n"
            "github.com/gin-gonic/gin v1.7.0/go.mod h1:bbb=\n"
            "golang.org/x/net v0.0.0-20210226172049-e18ecbb05110 h1:ccc=\n"
        )
        assert _parse_go_sum(text) == [
            ("github.com/gin-gonic/gin", "v1.7.0"),
            ("golang.org/x/net", "v0.0.0-20210226172049-e18ecbb05110"),
        ]


class TestParsePipfileLock:
    def test_default_section_pinned_entry_included(self):
        text = '{"default": {"requests": {"version": "==2.31.0"}}}'
        assert _parse_pipfile_lock(text) == [("requests", "2.31.0")]

    def test_develop_section_included(self):
        # A dev/test-only dependency still runs in CI, so it's a real
        # finding, not noise -- unlike the root-only lockfile-location rule.
        text = '{"develop": {"pytest": {"version": "==7.4.0"}}}'
        assert _parse_pipfile_lock(text) == [("pytest", "7.4.0")]

    def test_both_sections_merged(self):
        text = (
            '{"default": {"requests": {"version": "==2.31.0"}}, '
            '"develop": {"pytest": {"version": "==7.4.0"}}}'
        )
        assert _parse_pipfile_lock(text) == [
            ("requests", "2.31.0"),
            ("pytest", "7.4.0"),
        ]

    def test_non_pinned_entry_excluded(self):
        text = '{"default": {"requests": {"version": "*"}}}'
        assert _parse_pipfile_lock(text) == []

    def test_vcs_entry_with_no_version_excluded(self):
        text = '{"default": {"mypkg": {"git": "https://github.com/foo/bar"}}}'
        assert _parse_pipfile_lock(text) == []

    def test_invalid_json_returns_empty(self):
        assert _parse_pipfile_lock("not valid json {{{") == []


def _collect(collector=None, **forge_kwargs):
    collector = collector or SupplyChainCollector(FakeForge(**forge_kwargs))
    return asyncio.run(collector.collect({"name": "R", "repo_url": "https://github.com/o/r"}))


_RELEASE = {"tag_name": "v1.0", "html_url": "https://github.com/o/r/releases/tag/v1.0",
            "assets": [{"name": "r-1.0.tar.gz", "browser_download_url": "https://x/r.tgz"}]}


class TestEvidence:
    """What report.html shows under each 4.3.8 row (issue #99)."""

    def test_releases_checked_include_ones_without_assets(self, collector):
        gitlab_style = {"tag_name": "v0.9", "_links": {"self": "https://gl/r/-/releases/v0.9"},
                        "assets": []}
        forge = FakeForge(release_list=[_RELEASE, gitlab_style])
        _, _, releases = asyncio.run(
            SupplyChainCollector(forge)._fetch_release_assets(None, "o/r"))
        assert releases == [
            {"path": "v1.0", "url": "https://github.com/o/r/releases/tag/v1.0"},
            {"path": "v0.9", "url": "https://gl/r/-/releases/v0.9"},
        ]

    def test_committed_sbom_names_its_file(self):
        sub = _collect(files={"docs/x.md": "x", "SBOM.spdx.json": "{}"})["sub_metrics"]
        assert sub["sbom_detection"]["evidence"] == {"found": [{
            "text": "SBOM", "path": "SBOM.spdx.json",
            "url": "https://github.com/o/r/blob/HEAD/SBOM.spdx.json"}]}

    def test_nothing_found_lists_names_and_releases_checked(self):
        sub = _collect(files={"README.md": "x"}, release_list=[_RELEASE])["sub_metrics"]
        searched = sub["sbom_detection"]["evidence"]["searched"]
        assert searched[0]["text"] == "SBOM files looked for (any capitalization)"
        # Matching is case-insensitive, so each name is listed once.
        assert [p["path"] for p in searched[0]["paths"]] == [
            "sbom.spdx.json", "sbom.json", "bom.json", "bom.xml", ".github/sbom.spdx.json"]
        assert searched[1]["text"].startswith("Asset names containing sbom, spdx, cyclonedx")
        assert searched[1]["paths"] == [
            {"path": "v1.0", "url": "https://github.com/o/r/releases/tag/v1.0"}]
        provenance = sub["build_provenance"]["evidence"]["searched"]
        assert provenance[0]["text"].startswith("Asset names containing intoto, in-toto")
        assert provenance[0]["paths"] == searched[1]["paths"]

    def test_found_release_asset_adds_nothing_the_value_names(self):
        release = dict(_RELEASE, assets=[{"name": "r.intoto.jsonl", "browser_download_url": "u"}])
        sub = _collect(files={"README.md": "x"}, release_list=[release])["sub_metrics"]
        assert sub["build_provenance"]["passing"] is True
        assert sub["build_provenance"]["evidence"] == {}

    def test_gapped_release_list_claims_no_search(self):
        sub = _collect(files={"README.md": "x"}, gaps={"releases"})["sub_metrics"]
        assert sub["sbom_detection"]["not_collected"] is True
        assert sub["sbom_detection"]["evidence"] == {}
        assert sub["build_provenance"]["evidence"] == {}

    def test_no_lockfile_lists_the_lockfiles_looked_for(self):
        sub = _collect(files={"README.md": "x"})["sub_metrics"]
        searched = sub["dependency_vulnerability_posture"]["evidence"]["searched"][0]
        paths = [p["path"] for p in searched["paths"]]
        assert paths == [p for candidates in LOCKFILES.values() for p in candidates]
        assert {"pixi.lock", "Gemfile.lock", "requirements.txt"} <= set(paths)

    def test_gapped_tree_claims_no_search(self):
        sub = _collect(gaps={"repo_tree"})["sub_metrics"]
        assert "evidence" not in sub["dependency_vulnerability_posture"]

    def test_vulnerable_dependency_names_its_lockfile_and_advisories(self):
        collector = SupplyChainCollector(FakeForge(files={
            "requirements.txt": "requests==2.6.0\nnumpy==1.24.0\nscipy>=1\n"}))
        ids = [f"GHSA-{i}" for i in range(7)]

        async def fake_batch(client, deps):
            return [("PyPI", "requests", "2.6.0", ids)]

        with patch.object(collector, "_query_osv_batch", side_effect=fake_batch):
            sub = _collect(collector)["sub_metrics"]
        url = "https://github.com/o/r/blob/HEAD/requirements.txt"
        assert sub["dependency_vulnerability_posture"]["evidence"] == {"found": [
            {"text": "2 pinned PyPI dependencies", "path": "requirements.txt", "url": url},
            {"text": "requests==2.6.0 (PyPI) with known vulnerabilities "
                     "(GHSA-0, GHSA-1, GHSA-2, GHSA-3, GHSA-4 and 2 more)",
             "path": "requirements.txt", "url": url},
        ]}


class TestReportEvidence:
    def test_evidence_reaches_the_four_three_eight_rows(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        result = _collect(files={"README.md": "x"}, release_list=[_RELEASE])
        metrics = {
            "overall_score": 27,
            "last_updated": "2026-09-30T02:25:04.582663+00:00",
            "dimensions": {
                "impact": {"score": 0.0, "metadata": {"status": "placeholder"}},
                "ecosystem": {"score": 80.0, "sub_results": {}},
                "quality": {"score": 0.0, "sub_results": {"supply_chain": result}},
            },
        }
        orchestrator = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("o/r", dashboard, metrics, orchestrator._metric_weights())

        def row(label):
            start = page.index(f"<b>{label}:</b>")
            end = page.find("<li>", start)
            return page[start:end if end != -1 else None]

        releases = '<a href="https://github.com/o/r/releases/tag/v1.0">v1.0</a>'
        assert ("<b>SBOM files looked for (any capitalization):</b> sbom.spdx.json, sbom.json"
                in row("SBOM Detection"))
        assert f"in the latest releases:</b> {releases}" in row("SBOM Detection")
        assert (f"<b>Asset names containing intoto, in-toto, provenance, slsa, .sigstore, "
                f"attestation looked for in the latest releases:</b> {releases}"
                in row("Build Provenance"))
        assert ("<b>Lockfiles looked for (any capitalization):</b> requirements.txt"
                in row("Dependency Vulnerability Posture"))


def _vuln_row(files, osv=None):
    """Dependency Vulnerability Posture for a repo holding `files`, with OSV
    answering `osv` (vulnerable triples)."""
    collector = SupplyChainCollector(FakeForge(files=files))
    tree = RepoTree(collector.forge, "o/r", list(files), truncated=False)
    queried = []

    async def batch(client, deps):
        queried.extend(deps)
        return osv or []

    with patch.object(collector, "_query_osv_batch", side_effect=batch):
        result = asyncio.run(collector._check_dependency_vulnerabilities(None, "o/r", tree))
    return result, queried


_PIXI_LOCK = """version: 6
environments:
  default:
    packages:
      linux-64:
      - conda: https://conda.anaconda.org/conda-forge/linux-64/python-3.13.9-h.conda
      - pypi: https://files.pythonhosted.org/packages/aa/attrs-25.4.0-py3-none-any.whl
packages:
- conda: https://conda.anaconda.org/conda-forge/linux-64/python-3.13.9-h.conda
  sha256: abc
- pypi: https://files.pythonhosted.org/packages/aa/attrs-25.4.0-py3-none-any.whl
  name: attrs
  version: 25.4.0
  sha256: def
- pypi: ./
  name: my-tool
  version: 1.0.1
"""

_GEMFILE_LOCK = """GEM
  remote: https://rubygems.org/
  specs:
    jekyll (4.3.3)
      addressable (~> 2.4)
    nokogiri (1.16.0-x86_64-linux)

PLATFORMS
  x86_64-linux

DEPENDENCIES
  jekyll
"""


class TestSharedLockfiles:
    """4.3.8 reads the lockfiles 4.3.3 recognizes (collectors.common.LOCKFILES)."""

    def test_pixi_lock_pypi_packages_are_checked(self):
        result, queried = _vuln_row({"pixi.lock": _PIXI_LOCK})
        assert queried == [("PyPI", "attrs", "25.4.0")]
        assert result["passing"] is True
        assert result["evidence"]["found"][0]["path"] == "pixi.lock"

    def test_gemfile_lock_gems_are_checked(self):
        result, queried = _vuln_row({"Gemfile.lock": _GEMFILE_LOCK},
                                    osv=[("RubyGems", "nokogiri", "1.16.0", ["GHSA-x"])])
        assert queried == [("RubyGems", "jekyll", "4.3.3"), ("RubyGems", "nokogiri", "1.16.0")]
        assert result["passing"] is False

    def test_lockfile_this_cannot_parse_is_not_measured_not_absent(self):
        result, queried = _vuln_row({"yarn.lock": "x"})
        assert queried == []
        assert result["unmeasured"] is True
        assert "yarn.lock" in result["value"]
        assert result["evidence"]["found"][0]["path"] == "yarn.lock"

    def test_hashed_requirements_are_pinned(self):
        text = "numpy==1.26.4 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n"
        _, queried = _vuln_row({"requirements.txt": text})
        assert queried == [("PyPI", "numpy", "1.26.4")]

    def test_package_lock_entries_are_checked(self):
        text = ('{"packages": {"": {"name": "app"}, "node_modules/lodash": {"version": "4.17.20"},'
                ' "packages/local": {"link": true}}}')
        _, queried = _vuln_row({"package-lock.json": text})
        assert queried == [("npm", "lodash", "4.17.20")]


class TestNotMeasuredIsNotScored:
    def test_no_lockfile_leaves_the_row_out_of_the_score(self):
        result = _collect(files={"README.md": "x"})
        assert result["overall_score"] == {"score": 0, "max_score": 2, "percentage": 0.0}
        page = DashboardFormatter().format({"dimensions": {"quality": {"sub_results": {
            "supply_chain": result}}}}, {})
        assert "Not measured: no dependency lockfile" in str(page)


_SIGNED_RELEASE = {"tag_name": "tool-23.1.8", "html_url": "https://github.com/org/tool/x",
                 "assets": [{"name": n, "browser_download_url": f"https://x/{n}"} for n in (
                     "tool-23.1.8-Linux-X64.tar.xz", "tool-23.1.8-Linux-X64.tar.xz.jsonl")]}

_BUILD_PUSH = """on: push
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: docker/build-push-action@v7
        with:
          push: true
          tags: ghcr.io/org/tool
          provenance: true
          sbom: true
"""


class TestAttestationsOutsideNamedAssets:
    def test_sigstore_bundle_named_after_its_asset(self):
        sub = _collect(files={"README.md": "x"}, release_list=[_SIGNED_RELEASE])["sub_metrics"]
        assert sub["build_provenance"]["passing"] is True
        assert sub["build_provenance"]["value"].endswith("tool-23.1.8-Linux-X64.tar.xz.jsonl")

    def test_unrelated_jsonl_asset_is_not_provenance(self):
        release = {**_SIGNED_RELEASE, "assets": [{"name": "benchmarks.jsonl", "browser_download_url": "u"}]}
        sub = _collect(files={"README.md": "x"}, release_list=[release])["sub_metrics"]
        assert sub["build_provenance"]["passing"] is False

    def test_docker_build_push_with_sbom_and_provenance(self):
        sub = _collect(files={".github/workflows/publish-postgis.yml": _BUILD_PUSH})["sub_metrics"]
        for key in ("sbom_detection", "build_provenance"):
            assert sub[key]["passing"] is True
            assert sub[key]["evidence"]["found"][0]["path"] == ".github/workflows/publish-postgis.yml"

    @pytest.mark.parametrize("workflow", [
        _BUILD_PUSH.replace("push: true", "push: false"),
        _BUILD_PUSH.replace("provenance: true", "provenance: false").replace("sbom: true", "# sbom: true"),
    ])
    def test_not_published_or_switched_off_does_not_count(self, workflow):
        sub = _collect(files={".github/workflows/p.yml": workflow})["sub_metrics"]
        assert sub["build_provenance"]["passing"] is False
        assert sub["sbom_detection"]["passing"] is False
        searched = sub["build_provenance"]["evidence"]["searched"]
        assert searched[-1]["paths"][0]["path"] == ".github/workflows/p.yml"

    def test_attest_build_provenance_action(self):
        wf = "jobs:\n  a:\n    steps:\n      - uses: actions/attest-build-provenance@v2\n"
        sub = _collect(files={".github/workflows/r.yml": wf})["sub_metrics"]
        assert sub["build_provenance"]["passing"] is True
        assert sub["sbom_detection"]["passing"] is False

    def test_unreadable_workflow_is_not_a_confirmed_miss(self):
        sub = _collect(files={".github/workflows/r.yml": "x"},
                       gap_paths={".github/workflows/r.yml"})["sub_metrics"]
        assert sub["build_provenance"]["not_collected"] is True
