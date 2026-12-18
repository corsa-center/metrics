"""Unit tests for TestCoverageCollector."""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock
from collectors.quality.test_coverage import TestCoverageCollector
from tests.fakes import FakeForge


@pytest.fixture
def collector():
    return TestCoverageCollector(FakeForge(ref="owner/repo"))


SAMPLE_ACTIVE_REPO = {
    "active": True,
    "totals": {"coverage": 94.77, "hits": 11897, "lines": 12553},
}

SAMPLE_INACTIVE_REPO = {"active": False, "totals": None}


class TestEmptyResult:
    def test_structure(self, collector):
        result = collector._empty_result("MyPkg")
        assert result["package_name"] == "MyPkg"
        assert result["coverage_exists"] is False
        assert result["coverage_percentage"] is None


class TestNoCoverageResult:
    def test_structure(self, collector):
        result = collector._no_coverage_result("MyPkg", "owner/repo")
        assert result["coverage_exists"] is False
        assert result["repository"] == "owner/repo"


class TestFetchCoverage:
    def test_successful_fetch(self, collector):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = SAMPLE_ACTIVE_REPO
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)

        result = asyncio.run(
            collector._fetch_coverage(mock_client, "MyPkg", "owner/repo")
        )

        assert result["coverage_exists"] is True
        assert result["coverage_percentage"] == 94.8
        assert result["lines_covered"] == 11897
        assert result["lines_total"] == 12553
        assert result["source"] == "codecov"

    def test_inactive_repo_returns_no_coverage(self, collector):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = SAMPLE_INACTIVE_REPO
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)

        result = asyncio.run(
            collector._fetch_coverage(mock_client, "MyPkg", "owner/repo")
        )
        assert result["coverage_exists"] is False

    def test_404_returns_no_coverage(self, collector):
        mock_response = MagicMock()
        mock_response.status_code = 404

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_response)

        result = asyncio.run(
            collector._fetch_coverage(mock_client, "MyPkg", "owner/repo")
        )
        assert result["coverage_exists"] is False

    def test_collect_invalid_url(self, collector):
        result = asyncio.run(
            collector.collect({"name": "Bad", "repo_url": "not-a-url"})
        )
        assert result["coverage_exists"] is False
        assert result["repository"] == "unknown"


class TestCoverageInCi:
    @pytest.mark.parametrize("text", [
        'genconfig-string: "rhel8_gcc-openmpi_debug-coverage_shared"',
        "-DCMAKE_BUILD_TYPE=Coverage",
        "coverage_test_linux_GCC:",
        "run: coverage run -m pytest tests/",
        "CXXFLAGS: --coverage -O0",
        "uses: coverallsapp/github-action@v2",
        "cmake -DENABLE_COVERAGE=ON ..",
    ])
    def test_coverage_measurement_is_recognized(self, text):
        from collectors.quality.test_coverage import _COVERAGE_IN_CI
        assert _COVERAGE_IN_CI.search(text)

    @pytest.mark.parametrize("text", [
        "name: coverage", "# improve test coverage later", "runs-on: ubuntu-latest",
        # ompi's CodeQL workflow: a job checking scheduled runs, not code coverage.
        "  check-scheduled-coverage:",
    ])
    def test_prose_is_not(self, text):
        from collectors.quality.test_coverage import _COVERAGE_IN_CI
        assert not _COVERAGE_IN_CI.search(text)

    def test_first_ci_file_measuring_coverage_is_reported(self, collector):
        import asyncio
        collector.forge.files = {".github/workflows/ci.yml": "run: make",
                                 ".github/workflows/nightly.yml": "run: gcovr -r ."}
        found = asyncio.run(collector._coverage_in_ci(None, "o/r"))
        assert found == ".github/workflows/nightly.yml"


class TestCoverageRow:
    """How 4.3.1's coverage row reads without a public report."""

    def _row(self, test_coverage):
        from formatters.dashboard.common import Context
        from formatters.dashboard.quality import format_reliability
        html = format_reliability(Context({"quality": {"sub_results": {"test_coverage": test_coverage}}}))
        return next(line for line in html.split("\n") if "Test Coverage Excellence" in line)

    def test_no_public_report_is_not_a_fail(self):
        # A project may measure coverage offline and publish nothing.
        row = self._row({"coverage_exists": False, "coverage_in_ci": None})
        assert "Unavailable" in row and "✗" not in row
        assert "No public coverage report found" in row

    def test_codecov_report_below_threshold_is_a_fail(self):
        row = self._row({"coverage_exists": True, "coverage_percentage": 40.0, "coverage_url": ""})
        assert "40.0%" in row and "✗" in row
