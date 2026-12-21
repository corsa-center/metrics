"""Unit tests for the 4.2.10 Project Longevity and Community Health section.

4.2.10 has no collector of its own — the orchestrator re-derives all five
sub-metrics from data ActiveMaintenanceCollector already gathered for 4.2.3.
These tests exercise that transform directly.
"""

import pytest
from formatters.dashboard import DashboardFormatter
from orchestrator import MetricsOrchestrator
from formatters.dashboard.common import apply_section_overrides


def _maint(**overrides):
    """A healthy, mature project; override individual blocks per test."""
    base = {
        "maintenance_indicators": {
            "archived": False,
            "maintenance_signals": [],
            "days_since_last_push": 3,
            "created_at": "2020-04-24T18:25:20Z",
            "first_commit_date": "1997-07-30T21:17:56Z",
            "repo_age_years": 6.3,
            "history_age_years": 29.1,
            "project_age_years": 29.1,
        },
        "commit_activity": {
            "total_commits_52w": 1200,
            "active_weeks_52w": 48,
            "recent_trend": "stable",
        },
        "release_activity": {"releases_last_year": 3},
        "contributor_activity": {
            "total_contributors": 90,
            "bus_factor": 5,
            "top_contributor_pct": 22,
        },
    }
    base.update(overrides)
    return base


def _render(maintenance):
    orch = MetricsOrchestrator.__new__(MetricsOrchestrator)
    orch.config = {}
    metrics = {
        "dimensions": {"ecosystem": {"sub_results": {"maintenance": maintenance}}}
    }
    out = DashboardFormatter().format(metrics, {})
    return out["ecosystem"]["project_longevity"]["data"]


class TestSectionShape:
    def test_all_five_submetrics_present(self):
        html = _render(_maint())
        for label in [
            "Comprehensive Activity Analysis",
            "Contributor Viability Assessment",
            "Maintenance Mode Detection",
            "Community Health Trends",
            "Project Lifecycle Assessment",
        ]:
            assert f"<strong>{label}:</strong>" in html

    def test_no_maintenance_data_returns_none(self):
        assert _render({}) is None


class TestScoring:
    def test_healthy_project_scores_full(self):
        html = _render(_maint())
        assert "<strong>Score:</strong> 5/5" in html

    def test_archived_project_scores_zero(self):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": True,
                    "maintenance_signals": ["deprecated"],
                    "days_since_last_push": 900,
                    "created_at": "2018-01-01T00:00:00Z",
                    "first_commit_date": "2018-01-02T00:00:00Z",
                    "repo_age_years": 8.7,
                    "history_age_years": 8.7,
                    "project_age_years": 8.7,
                },
                commit_activity={
                    "total_commits_52w": 0,
                    "active_weeks_52w": 0,
                    "recent_trend": "inactive",
                },
                release_activity={"releases_last_year": 0},
                contributor_activity={
                    "total_contributors": 2,
                    "bus_factor": 1,
                    "top_contributor_pct": 95,
                },
            )
        )
        assert "<strong>Score:</strong> 0/5" in html
        assert "Retired" in html


class TestActivityAnalysis:
    def test_two_of_three_dimensions_passes(self):
        # Commits and sustained activity, but no release in the last year.
        html = _render(_maint(release_activity={"releases_last_year": 0}))
        assert "2/3 dimensions active ✓" in html

    def test_one_of_three_dimensions_fails(self):
        html = _render(
            _maint(
                commit_activity={
                    "total_commits_52w": 5,
                    "active_weeks_52w": 3,
                    "recent_trend": "declining",
                },
                release_activity={"releases_last_year": 0},
            )
        )
        assert "1/3 dimensions active ✗" in html


class TestContributorViability:
    def test_bus_factor_threshold_matches_4_3_6(self):
        # active_maintenance.py and 4.3.6 both treat >= 3 as healthy.
        assert "Bus factor 3 ✓" in _render(
            _maint(
                contributor_activity={
                    "total_contributors": 8,
                    "bus_factor": 3,
                    "top_contributor_pct": 40,
                }
            )
        )
        assert "Bus factor 2 ✗" in _render(
            _maint(
                contributor_activity={
                    "total_contributors": 8,
                    "bus_factor": 2,
                    "top_contributor_pct": 60,
                }
            )
        )


class TestMaintenanceModeDetection:
    def test_stale_push_is_a_warning(self):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": False,
                    "maintenance_signals": [],
                    "days_since_last_push": 400,
                    "repo_age_years": 6.0,
                }
            )
        )
        assert "no push in 400 days" in html.lower()

    def test_missing_push_date_is_not_a_warning(self):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": False,
                    "maintenance_signals": [],
                    "days_since_last_push": None,
                    "repo_age_years": 6.0,
                }
            )
        )
        assert "Maintenance Mode Detection:</strong> No warning indicators ✓" in html


class TestLifecycleStages:
    @pytest.mark.parametrize(
        "age,releases,commits,expected,passes",
        [
            (1.2, 2, 300, "Emerging", False),
            (3.0, 2, 300, "Growing", True),
            (8.0, 1, 300, "Mature", True),
            (8.0, 0, 0, "Legacy", False),
            (None, 2, 300, "Unknown", False),
        ],
    )
    def test_stage_classification(self, age, releases, commits, expected, passes):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": False,
                    "maintenance_signals": [],
                    "days_since_last_push": 3,
                    "project_age_years": age,
                },
                commit_activity={
                    "total_commits_52w": commits,
                    "active_weeks_52w": 40 if commits else 0,
                    "recent_trend": "stable",
                },
                release_activity={"releases_last_year": releases},
            )
        )
        mark = "✓" if passes else "✗"
        assert f"Project Lifecycle Assessment:</strong> {expected} {mark}" in html


class TestOverrides:
    def test_override_replaces_row_and_recounts_score(self):
        html = _render(_maint(commit_activity={
            "total_commits_52w": 1200,
            "active_weeks_52w": 48,
            "recent_trend": "declining",
        }))
        assert "<strong>Score:</strong> 4/5" in html

        overridden = apply_section_overrides(
            html, {"Community Health Trends": "N/A"}
        )
        assert "<strong>Community Health Trends:</strong> N/A</p>" in overridden
        # The N/A row is neither a hit nor a miss, and sub-details stay excluded.
        assert "<strong>Score:</strong> 4/4" in overridden

    def test_override_drops_the_replaced_rows_detail(self):
        html = ("<p><strong>A:</strong> 1 ✓</p>\n<p class=\"sub-detail\">about 1</p>\n"
                "<p><strong>B:</strong> 2 ✓</p>\n<p class=\"sub-detail\">about 2</p>\n"
                "<p><strong>Score:</strong> 2/2</p>")
        overridden = apply_section_overrides(html, {"A": "N/A"})
        assert "about 1" not in overridden
        assert "about 2" in overridden
        assert "<strong>Score:</strong> 1/1" in overridden


class TestProjectAgeDates:
    def test_both_dates_are_reported(self):
        html = _render(_maint())
        assert "first commit 1997-07-30 (29.1 yrs)" in html
        assert "repository created 2020-04-24 (6.3 yrs)" in html

    def test_lifecycle_uses_the_longer_age(self):
        # Repo created 2 years ago but history imported from 29 years back:
        # the project is Mature, not Growing.
        html = _render(_maint())
        assert "Project Lifecycle Assessment:</strong> Mature" in html

    def test_falls_back_to_repo_age_when_history_unknown(self):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": False,
                    "maintenance_signals": [],
                    "days_since_last_push": 3,
                    "created_at": "2019-01-01T00:00:00Z",
                    "repo_age_years": 7.7,
                }
            )
        )
        assert "Project Lifecycle Assessment:</strong> Mature" in html
        assert "repository created 2019-01-01 (7.7 yrs)" in html
        assert "first commit" not in html

    def test_no_dates_reads_as_unknown(self):
        html = _render(
            _maint(
                maintenance_indicators={
                    "archived": False,
                    "maintenance_signals": [],
                    "days_since_last_push": 3,
                }
            )
        )
        assert "Project Lifecycle Assessment:</strong> Unknown ✗" in html
        assert "Project age: age unknown" in html


class TestAgeDerivation:
    def test_longer_of_the_two_ages_wins(self):
        from collectors.ecosystem.active_maintenance import ActiveMaintenanceCollector

        c = ActiveMaintenanceCollector(None)
        out = c._analyze_maintenance_indicators(
            {"archived": False, "description": "", "pushed_at": None,
             "created_at": "2020-04-24T18:25:20Z"},
            first_commit_date="1997-07-30T21:17:56Z",
        )
        assert out["project_age_years"] == out["history_age_years"]
        assert out["project_age_years"] > out["repo_age_years"]

    def test_empty_repo_created_before_first_commit(self):
        # zfp's first commit landed a day after the repo was created; repo age
        # is then the longer span and must not be discarded.
        from collectors.ecosystem.active_maintenance import ActiveMaintenanceCollector

        c = ActiveMaintenanceCollector(None)
        out = c._analyze_maintenance_indicators(
            {"archived": False, "description": "", "pushed_at": None,
             "created_at": "2016-03-24T02:10:02Z"},
            first_commit_date="2016-03-25T22:08:59Z",
        )
        assert out["project_age_years"] == out["repo_age_years"]

    def test_no_dates_yields_none(self):
        from collectors.ecosystem.active_maintenance import ActiveMaintenanceCollector

        c = ActiveMaintenanceCollector(None)
        out = c._analyze_maintenance_indicators(
            {"archived": False, "description": "", "pushed_at": None}
        )
        assert out["project_age_years"] is None
        assert out["repo_age_years"] is None
        assert out["history_age_years"] is None


def _render_423(maintenance):
    metrics = {"dimensions": {"ecosystem": {"sub_results": {"maintenance": maintenance}}}}
    out = DashboardFormatter().format(metrics, {})
    return out["ecosystem"]["active_maintenance"]["data"]


class TestCommitActivityWording:
    @pytest.mark.parametrize("commits,days,trend,expected", [
        (0, 481, "inactive", "Inactive — 0 commits (52 weeks) ✗"),
        (1, 302, "inactive", "Sporadic — 1 commit (52 weeks), none in the last 6 months ✗"),
        (40, 3, "stable", "Active — 40 commits (52 weeks) ✓"),
    ])
    def test_status_word_matches_count_and_mark(self, commits, days, trend, expected):
        html = _render_423(_maint(commit_activity={
            "total_commits_52w": commits, "active_weeks_52w": min(commits, 52),
            "days_since_last_commit": days, "recent_trend": trend}))
        assert f"Commit Activity Pattern Analysis:</strong> {expected}" in html

    def test_archived_is_not_active(self):
        html = _render_423(_maint(maintenance_indicators={"archived": True, "maintenance_signals": []}))
        assert "Commit Activity Pattern Analysis:</strong> Archived" in html
        assert "✓</p>" not in html.split("Commit Activity Pattern Analysis")[1].split("\n")[0]

    def test_measured_branch_is_named(self):
        html = _render_423(_maint(commit_activity={
            "total_commits_52w": 764, "active_weeks_52w": 50, "recent_trend": "stable",
            "days_since_last_commit": 0, "branch": "develop", "default_branch": "main",
            "default_branch_commits_52w": 202}))
        assert "Measured on branch develop, the most active; the default branch main had 202 commits" in html


class TestMaintenanceSectionsAgree:
    @pytest.mark.parametrize("indicators,flagged", [
        ({"archived": False, "maintenance_signals": [], "days_since_last_push": 477}, True),
        ({"archived": False, "maintenance_signals": ["deprecated"], "days_since_last_push": 3}, True),
        ({"archived": False, "maintenance_signals": [], "days_since_last_push": 3}, False),
    ])
    def test_same_evidence_same_verdict(self, indicators, flagged):
        m = _maint(maintenance_indicators={**indicators, "project_age_years": 8.0})
        html_423, html_4210 = _render_423(m), _render(m)
        mark = "✗" if flagged else "✓"
        assert f"{mark}</p>" in html_423.split("Maintenance Mode Indicator Detection:</strong>")[1].split("\n")[0]
        assert f"{mark}</p>" in html_4210.split("Maintenance Mode Detection:</strong>")[1].split("\n")[0]
        if flagged:
            assert "No maintenance flags" not in html_423


class TestDormantProjects:
    @pytest.mark.parametrize("commits,trend", [(0, "inactive"), (1, "inactive")])
    def test_young_inactive_project_is_not_growing(self, commits, trend):
        html = _render(_maint(
            maintenance_indicators={"archived": False, "maintenance_signals": [],
                                    "days_since_last_push": 300, "project_age_years": 3.0},
            commit_activity={"total_commits_52w": commits, "active_weeks_52w": commits,
                             "recent_trend": trend},
            release_activity={"releases_last_year": 0}))
        assert "Project Lifecycle Assessment:</strong> Dormant ✗" in html


class TestAbandonmentGap:
    def test_unavailable_statistics_are_not_called_short_history(self):
        html = _render_423(_maint(abandonment={"measurable": False, "reason": "unavailable"}))
        assert "Contributor Abandonment Forecasting:</strong> Unavailable this run" in html
        assert "needs two years" not in html


class TestPartialGitLabHistory:
    def test_contributor_window_is_stated(self):
        html = _render(_maint(contributor_activity={
            "total_contributors": 65, "bus_factor": 3, "top_contributor_pct": 25.1,
            "commit_window": 2000}))
        assert "65 contributors in the latest 2,000 commits; top contributor 25.1%" in html

    def test_truncated_commit_count_is_a_floor(self):
        html = _render(_maint(commit_activity={
            "total_commits_52w": 40000, "active_weeks_52w": 30,
            "recent_trend": "stable", "truncated": True}))
        assert "at least 40,000 commits" in html
        assert "active in at least 30/52 weeks" in html
