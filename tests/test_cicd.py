"""Unit tests for CICDMetricsCollector pure computation methods."""

import asyncio

import pytest
from formatters.dashboard import DashboardFormatter

from tests.fakes import FakeForge

from collectors.quality.development_practices.ci_cd import CICDMetricsCollector


@pytest.fixture
def collector():
    # None: every test here exercises _calculate_score, which is pure and
    # never touches self.forge. URL-parsing coverage (formerly
    # _parse_repo_url here) now lives in tests/forge/test_github.py
    # against GitHubForge.extract_ref.
    return CICDMetricsCollector(None)


# ------------------------------------------------------------------ #
# _calculate_score                                                     #
# ------------------------------------------------------------------ #

class TestCalculateScore:
    def _base_results(self):
        return {
            "average_workflow_execution_time": 0,
            "workflow_success_percentage": {},
            "total_workflow_success_percentage": 0,
            "num_of_deployments_last_365_days": 0,
            "num_of_releases_last_365_days": 0,
            "average_time_to_failure": 0,
            "average_cycle_time": 0,
        }

    def test_all_zeros_score_zero(self, collector):
        result = collector._calculate_score(self._base_results())
        assert result["score"] == 0

    def test_fast_workflow_scores(self, collector):
        r = self._base_results()
        r["average_workflow_execution_time"] = 1800  # 30 minutes < 1 hour
        result = collector._calculate_score(r)
        assert result["score"] >= 1

    def test_high_success_rate_scores(self, collector):
        r = self._base_results()
        r["total_workflow_success_percentage"] = 80
        result = collector._calculate_score(r)
        assert result["score"] >= 1

    def test_deployments_present_scores(self, collector):
        r = self._base_results()
        r["num_of_deployments_last_365_days"] = 5
        result = collector._calculate_score(r)
        assert result["score"] >= 1

    def test_releases_present_scores(self, collector):
        r = self._base_results()
        r["num_of_releases_last_365_days"] = 2
        result = collector._calculate_score(r)
        assert result["score"] >= 1

    def test_fast_cycle_time_scores(self, collector):
        r = self._base_results()
        r["average_cycle_time"] = 3600  # 1 hour < 168 hours
        result = collector._calculate_score(r)
        assert result["score"] >= 1

    def test_slow_cycle_time_does_not_score(self, collector):
        r = self._base_results()
        r["average_cycle_time"] = 7 * 24 * 3600 + 1  # just over 1 week
        result = collector._calculate_score(r)
        # Only cycle_time check, and it fails, so score stays 0
        assert result["score"] == 0

    def test_none_deployments_reduces_max_score(self, collector):
        r = self._base_results()
        r["num_of_deployments_last_365_days"] = None
        r["num_of_releases_last_365_days"] = None
        r["average_time_to_failure"] = 3600
        result = collector._calculate_score(r)
        assert result["max_score"] == 4  # 6 - 2

    def test_no_failed_runs_is_not_scored(self, collector):
        # CI that never failed has no time-to-failure to judge; it used to
        # cost the project a point.
        r = self._base_results()
        r["average_time_to_failure"] = 60
        timed = collector._calculate_score(r)
        r["average_time_to_failure"] = 0
        untimed = collector._calculate_score(r)
        assert untimed["max_score"] == timed["max_score"] - 1
        assert untimed["score"] == timed["score"] - 1  # a minute is under the cap, so it was a point

    def test_percentage_computed(self, collector):
        r = self._base_results()
        r["total_workflow_success_percentage"] = 70
        result = collector._calculate_score(r)
        assert result["percentage"] == round(result["score"] / result["max_score"] * 100, 2)

    def test_average_time_to_failure_uses_correct_key(self, collector):
        # Regression: original code used average_workflow_execution_time here by mistake.
        r = self._base_results()
        r["average_time_to_failure"] = 1800  # 30 min < 1 hour  → should score
        r["average_workflow_execution_time"] = 99999  # slow, should NOT score
        result = collector._calculate_score(r)
        # Score should count time_to_failure (1pt) but not exec_time (0pt)
        assert result["score"] >= 1

    def test_all_elite_scores_max(self, collector):
        r = {
            "average_workflow_execution_time": 1800,   # < 1h
            "total_workflow_success_percentage": 95,    # > 60%
            "num_of_deployments_last_365_days": 10,    # >= 1
            "num_of_releases_last_365_days": 3,        # >= 1
            "average_time_to_failure": 600,            # < 1h
            "average_cycle_time": 3600,                # < 1 week
        }
        result = collector._calculate_score(r)
        assert result["score"] == result["max_score"]
        assert result["percentage"] == 100.0


# ------------------------------------------------------------------ #
# _get_default_branch                                                  #
# ------------------------------------------------------------------ #

class TestGetDefaultBranch:
    def test_uses_repo_default_branch(self, collector):
        # AMReX-Codes/amrex works on "development" and has zero workflow
        # runs on a branch literally named "main" -- a hardcoded "main"
        # default silently read that as "no CI data".
        collector.forge = FakeForge(repo_info_data={"default_branch": "development"})
        assert asyncio.run(collector._get_default_branch(None, "AMReX-Codes/amrex")) == "development"

    def test_falls_back_to_main_on_error(self, collector):
        collector.forge = FakeForge(gaps={"repo_info"})
        assert asyncio.run(collector._get_default_branch(None, "o/r")) == "main"


class TestTimestampParsing:
    def test_github_and_gitlab_formats(self, collector):
        gh = collector._parse_github_datetime_string("2026-01-01T00:00:00Z")
        gl = collector._parse_github_datetime_string("2026-10-08T16:30:11.964-04:00")
        assert gh.tzinfo is not None and gl.tzinfo is not None
        assert (gl - gh).days == 280


class TestPipelineSuccessWithoutWorkflows:
    def test_gitlab_pipelines_give_the_success_rate(self):
        from collectors.quality.development_practices.ci_cd import CICDMetricsCollector
        from tests.fakes import gitlab_fake
        runs = ([{"conclusion": "success"}] * 6 + [{"conclusion": "failed"}] * 2
                + [{"conclusion": "running"}, {"conclusion": "canceled"}])
        c = CICDMetricsCollector(gitlab_fake(ci_run_list=runs))
        out = asyncio.run(c.percentage_workflow_success(None, "g/p"))
        assert out["total_workflow_success_percentage"] == 75.0


class TestChecksEvidence:
    """Which of the six checks passed, failed or wasn't scored (#99)."""

    RESULTS = {
        "average_workflow_execution_time": 12 * 60,
        "total_workflow_success_percentage": 55.0,
        "num_of_deployments_last_365_days": None,
        "num_of_releases_last_365_days": 9,
        "average_time_to_failure": 2 * 3600,
        "average_cycle_time": 16 * 3600,
    }

    def _evidence(self, results=None):
        from collectors.quality.development_practices.ci_cd import CICDMetricsCollector
        scored = CICDMetricsCollector(None)._calculate_score(results or self.RESULTS)
        return scored, scored["row_evidence"]["cicd"]

    def test_each_check_says_what_was_measured_against_what(self):
        scored, row = self._evidence()
        assert row["label"] == "CI/CD Effectiveness Assessment"
        ev = row["evidence"]
        assert {"text": "Average workflow run time under 1 h (measured: 12 min)"} in ev["found"]
        assert {"text": "Release frequency at least 1 (measured: 9 in the last 365 days)"} in ev["found"]
        assert {"text": "Workflow success rate over 60% (measured: 55%)"} in ev["missing"]
        assert {"text": "Average time to a failed run under 1 h (measured: 2.0 h)"} in ev["missing"]
        assert ev["notes"] == [{"text": "Deployment frequency not scored: the repository records no deployments"}]
        assert scored["score"] == len(ev["found"])
        assert scored["max_score"] == len(ev["found"]) + len(ev["missing"])

    def test_evidence_reaches_the_row(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        orch = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        scored, _ = self._evidence()
        metrics = {"overall_score": 0, "last_updated": None, "dimensions": {
            "impact": {"sub_results": {}}, "ecosystem": {"sub_results": {}},
            "quality": {"sub_results": {"ci_cd": scored}}}}
        page = render_package_report("o/r", DashboardFormatter().format(metrics, {}), metrics,
                                     orch._metric_weights())
        assert "<b>Not found:</b> Workflow success rate over 60% (measured: 55%)" in page
        assert "Deployment frequency not scored: the repository records no deployments" in page


class TestDuration:
    @pytest.mark.parametrize("seconds,shown", [(25, "25 s"), (12 * 60, "12 min"),
                                               (2 * 3600, "2.0 h"), (113 * 3600, "113 h")])
    def test_units_match_the_thresholds(self, seconds, shown):
        from collectors.quality.development_practices.ci_cd import _duration
        assert _duration(seconds) == shown


class TestNoCI:
    """A repository with no CI can't pass on release cadence or PR cycle
    time alone (1/4 ✓ and 2/5 ✓ were seen)."""

    RESULTS = {
        "average_workflow_execution_time": 0,
        "workflow_success_percentage": {},
        "num_of_deployments_last_365_days": None,
        "num_of_releases_last_365_days": 3,
        "average_time_to_failure": 0,
        "average_cycle_time": 16 * 3600,
        "has_ci": False,
    }

    def test_no_ci_scores_zero_and_says_why(self, collector):
        scored = collector._calculate_score(dict(self.RESULTS))
        assert scored["score"] == 0 and scored["no_ci"] is True
        ev = scored["row_evidence"]["cicd"]["evidence"]
        assert ev["found"] == []
        assert ev["missing"][0]["text"].startswith("A CI workflow or pipeline")
        assert any(n["text"].startswith("Release frequency not scored without CI") for n in ev["notes"])
        assert "has_ci" not in dict(scored["details"])

    def test_row_fails_on_the_dashboard(self, collector):
        scored = collector._calculate_score(dict(self.RESULTS))
        metrics = {"overall_score": 0, "last_updated": None, "dimensions": {
            "impact": {"sub_results": {}}, "ecosystem": {"sub_results": {}},
            "quality": {"sub_results": {"ci_cd": scored}}}}
        html = str(DashboardFormatter().format(metrics, {}))
        assert "CI/CD Effectiveness Assessment:</strong> 0/4 ✗" in html
        assert "No CI workflow or pipeline found" in html

    def test_collect_marks_a_repo_without_workflow_files(self):
        forge = FakeForge(files={"README.md": "x"}, release_list=[], pr_list=[])
        result = asyncio.run(CICDMetricsCollector(forge).collect(
            {"name": "r", "repo_url": "https://github.com/o/r"}))
        assert result["no_ci"] is True

    def test_unknown_ci_listing_is_not_taken_as_no_ci(self):
        forge = FakeForge(gaps={"ci_config_files"})
        result = asyncio.run(CICDMetricsCollector(forge).collect(
            {"name": "r", "repo_url": "https://github.com/o/r"}))
        assert "no_ci" not in result


class TestRunsOffTheDefaultBranch:
    """When a project's only CI runs are on a feature branch, its run time and
    time to failure were measured over zero default-branch runs and failed."""

    class _Forge(FakeForge):
        async def ci_runs(self, client, ref, *, branch=None, status=None, per_page=100, page=1):
            self.calls.append(("ci_runs", branch, status))
            if branch is not None or page > 1:
                return []
            run = {"status": "completed", "conclusion": status or "success",
                   "created_at": "2026-10-31T00:00:00Z", "updated_at": "2026-10-31T00:10:00Z"}
            return [run]

    def test_falls_back_to_every_branch(self):
        forge = self._Forge(files={".github/workflows/test.yml": "on: push"},
                            repo_info_data={"default_branch": "master"})
        result = asyncio.run(CICDMetricsCollector(forge).collect(
            {"name": "r", "repo_url": "https://github.com/o/r"}))
        details = dict(result["details"])
        assert details["average_workflow_execution_time"] == 600
        assert details["average_time_to_failure"] == 600

    def test_configured_branch_is_kept(self):
        forge = self._Forge(files={".github/workflows/test.yml": "on: push"})
        asyncio.run(CICDMetricsCollector(forge).collect(
            {"name": "r", "repo_url": "https://github.com/o/r", "repo_branch": "dev"}))
        assert all(c[1] == "dev" for c in forge.calls if c[0] == "ci_runs")
