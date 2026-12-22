"""Regression tests for the dashboard formatter against not_collected shapes.

2026-09-17: the first scheduled run after the COLLECTION_GAP rollout crashed
with `TypeError: '<' not supported between instances of 'dict' and 'float'`.
chaoss_governance.py's category_scores can now hold {"not_collected": True}
dicts alongside plain numeric scores, and the dashboard transform tried to
sort/round all of them as if they were always numbers. These tests build the
exact not_collected shapes each collector in the COLLECTION_GAP rollout can
now produce and feed them straight into the dashboard transform, so a
regression here fails locally instead of on the next scheduled run.
"""

import asyncio
import json

import pytest
from formatters.dashboard import DashboardFormatter

from orchestrator import MetricsOrchestrator
from tests.fakes import FakeForge


@pytest.fixture
def orchestrator():
    return MetricsOrchestrator(config_path="config/orchestrator.yaml")


def _base_metrics(ecosystem_sub=None, quality_sub=None):
    return {
        "dimensions": {
            "ecosystem": {"sub_results": ecosystem_sub or {}},
            "quality": {"sub_results": quality_sub or {}},
            "impact": {"sub_results": {}},
        }
    }


class TestChaossCategoryScoresGapHandling:
    def test_mixed_numeric_and_gapped_categories_does_not_crash(self, orchestrator):
        # This exact shape is what crashed the 2026-09-17T00:11 scheduled run.
        metrics = _base_metrics(ecosystem_sub={
            "chaoss_activity": {
                "overall_score": {
                    "score": 42.0,
                    "status": "fair",
                    "category_scores": {
                        "project_popularity": 80.0,
                        "documentation_usability": {"not_collected": True},
                        "release_frequency": 10.0,
                    },
                }
            }
        })
        result = DashboardFormatter().format(metrics, {})
        assert result is not None

    def test_all_categories_gapped_does_not_crash(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "chaoss_activity": {
                "overall_score": {
                    "score": None,
                    "status": "not_collected",
                    "category_scores": {
                        "project_popularity": {"not_collected": True},
                        "documentation_usability": {"not_collected": True},
                    },
                }
            }
        })
        result = DashboardFormatter().format(metrics, {})
        assert result is not None

    def test_gapped_category_is_labeled_not_collected_in_output(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            # This whole section only renders if governance or scorecard is
            # truthy -- a minimal community_health.py-shaped result, unused
            # by the assertions below, gets it past that gate.
            "governance": {"overall_score": {"max_score": 3}},
            "chaoss_activity": {
                "overall_score": {
                    "score": 80.0,
                    "status": "excellent",
                    "category_scores": {
                        "project_popularity": 80.0,
                        "documentation_usability": {"not_collected": True},
                    },
                }
            }
        })
        result = DashboardFormatter().format(metrics, {})
        section_data = result["ecosystem"]["governance"]["data"]
        assert "Unavailable this run" in section_data
        assert "Documentation Usability" in section_data


def _rows(passing, failing=(), gapped=()):
    """sub_scores with the given keys passing / failing / not_collected."""
    rows = {k: {"label": k, "value": "v", "passing": True} for k in passing}
    rows.update({k: {"label": k, "value": "v", "passing": False} for k in failing})
    rows.update({k: {"label": k, "value": None, "passing": False, "not_collected": True}
                 for k in gapped})
    return rows


class TestScoreLineUsesDynamicMaxScore:
    """A section's Score line counts only rows actually measured -- see
    orchestrator._rescore_section. Uncollected placeholders used to inflate
    the denominator (4.2.7 0/5, 4.2.9 1/5, 4.3.4 2/5 for packages passing
    every measured row).
    """

    def test_outreach_score_line_excludes_uncollected_rows(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "outreach": {"overall_score": {"score": 2, "max_score": 5, "sub_scores": _rows(
                ["new_contributor_tracking", "contributor_lifecycle"],
                ["contributor_retention", "good_first_issue", "onboarding_infrastructure"],
                ["contribution_type_diversity", "external_event_participation", "training_material_integration"],
            )}}
        })
        result = DashboardFormatter().format(metrics, {})
        assert "Score:</strong> 2/5" in result["ecosystem"]["outreach"]["data"]

    def test_outreach_fully_gapped_score_renders_as_text_not_none(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "outreach": {"overall_score": {
                "score": None, "max_score": 0, "percentage": None,
                "status": "not_collected", "sub_scores": {},
            }}
        })
        result = DashboardFormatter().format(metrics, {})
        assert "None/0" not in result["ecosystem"]["outreach"]["data"]
        assert "Score:</strong> Not collected" in result["ecosystem"]["outreach"]["data"]

    def test_missing_sub_score_is_not_rendered_as_a_fail(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "welcomeness": {"overall_score": {"score": 1, "max_score": 1,
                                              "sub_scores": _rows(["decision_making_visibility"])}}
        })
        data = DashboardFormatter().format(metrics, {})["ecosystem"]["welcomeness"]["data"]
        assert "✗" not in data
        assert "Score:</strong> 1/1" in data

    def test_funding_score_line_matches_its_rows(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "funding": {"overall_score": {"score": 3, "max_score": 4, "sub_scores": _rows(
                ["funding_documentation", "institutional_affiliation", "corporate_sponsorship",
                 "institutional_support"],
                ["funding_portfolio"], ["nih_r50"],
            )}}
        })
        result = DashboardFormatter().format(metrics, {})
        assert "Score:</strong> 3/4" in result["ecosystem"]["financial_sustainability"]["data"]
        assert "Score:</strong> 1/1" in result["ecosystem"]["institutional_support"]["data"]

    def test_collaboration_and_usability_exclude_uncollected_rows(self, orchestrator):
        collab = _rows(["advanced_dependency_analysis", "installation_success"],
                       ["collaboration_network"],
                       ["cross_project_reference", "interoperability", "standards_compliance"])
        usab = _rows(["documentation_completeness"], [],
                     ["user_experience", "accessibility_features", "usage_analytics"])
        metrics = _base_metrics(
            ecosystem_sub={"collaboration": {"overall_score": {"score": 1, "sub_scores": collab}}},
            quality_sub={"usability": {"overall_score": {"score": 1, "sub_scores": usab}}},
        )
        result = DashboardFormatter().format(metrics, {})
        assert "Score:</strong> 1/2" in result["ecosystem"]["collaboration"]["data"]
        assert "Score:</strong> 2/2" in result["quality"]["usability"]["data"]

    def test_institutional_support_gap_does_not_render_as_confirmed_zero(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "funding": {"overall_score": {"score": 2, "max_score": 3, "sub_scores": _rows(
                [], [], ["institutional_support"])}}
        })
        section_429 = DashboardFormatter().format(metrics, {})["ecosystem"]["institutional_support"]["data"]
        assert "0/5" not in section_429
        assert "Score:</strong> Not collected" in section_429


class TestRescoreSection:
    def test_counts_marked_rows_only(self):
        from formatters.dashboard.common import rescore_section as _rescore_section
        html = "\n".join([
            "<p><strong>A:</strong> x ✓</p>",
            '<p class="sub-detail">detail ✓</p>',
            "<p><strong>B:</strong> y ✗</p>",
            "<p><strong>C:</strong> Unavailable this run</p>",
            "<p><strong>D:</strong> N/A</p>",
            "<p><strong>Score:</strong> 1/4</p>",
        ])
        assert "<p><strong>Score:</strong> 1/2</p>" in _rescore_section(html)

    def test_sections_without_a_score_line_are_untouched(self):
        from formatters.dashboard.common import rescore_section as _rescore_section
        html = "<p><strong>Citation Score:</strong> 70.0/100</p>"
        assert _rescore_section(html) == html
        assert _rescore_section(None) is None


class TestStaticAnalysisGapNotShownAsConfirmedFail:
    def test_gapped_codeql_check_does_not_render_as_no_codeql_found(self, orchestrator):
        metrics = _base_metrics(quality_sub={
            "reliability": {},
            "static_analysis": {"has_codeql": False, "not_collected": True},
        })
        result = DashboardFormatter().format(metrics, {})
        section_431 = result["quality"]["reliability"]["data"]
        assert "No CodeQL workflow found" not in section_431
        assert "Unavailable this run" in section_431

    def test_confirmed_no_codeql_still_renders_as_a_real_negative(self, orchestrator):
        metrics = _base_metrics(quality_sub={
            "reliability": {},
            "static_analysis": {"has_codeql": False},
        })
        result = DashboardFormatter().format(metrics, {})
        assert "No CodeQL workflow found" in result["quality"]["reliability"]["data"]


class TestReproducibilityAndAccessibilityGapRows:
    def test_reproducibility_gapped_category_is_not_a_confirmed_fail(self, orchestrator):
        metrics = _base_metrics(quality_sub={
            "reproducibility": {
                "has_fair4rs_metadata": False,
                "has_container": False,
                "uses_semantic_versioning": False,
                "has_dependency_pinning": False,
                "has_reproducibility_docs": False,
                "categories": {
                    "fair4rs_metadata": {"found": [], "not_collected": ["CITATION.cff"]},
                },
            },
        })
        result = DashboardFormatter().format(metrics, {})
        section = result["quality"]["reproducibility"]["data"]
        assert "FAIR4RS Compliance Assessment:</strong> ✗" not in section
        assert "FAIR4RS Compliance Assessment:</strong> Unavailable this run" in section

    def test_accessibility_gapped_category_is_not_a_confirmed_fail(self, orchestrator):
        metrics = _base_metrics(quality_sub={
            "accessibility": {
                "has_portable_build_system": False,
                "has_container": False,
                "categories": {
                    "build_systems": {"found": [], "not_collected": ["CMakeLists.txt"]},
                },
            },
        })
        result = DashboardFormatter().format(metrics, {})
        section = result["quality"]["accessibility"]["data"]
        assert "Portable Build System Detection:</strong> ✗" not in section
        assert "Portable Build System Detection:</strong> Unavailable this run" in section


class TestScoreAggregationDoesNotCrashOnNonePercentage:
    """The scores lists in the ecosystem and quality dimension collectors
    use dict.get(key, 0), which only substitutes the default when the key is
    *missing* -- not when a collector legitimately returns percentage: None
    for a fully-gapped result. sum()/len() over a list containing None
    crashes with a TypeError. These exercise the real async collection path
    with mocked sub-collectors so a regression here fails the same way the
    2026-09-17 run did, rather than only in the dashboard-transform layer.
    """

    def test_ecosystem_dimension_survives_a_fully_gapped_sub_collector(self, orchestrator, monkeypatch):
        import collectors.ecosystem.community_health as community_health_mod

        async def fake_collect(self, package):
            return {"overall_score": {"score": None, "percentage": None, "status": "not_collected"}}

        monkeypatch.setattr(
            community_health_mod.CommunityHealthCollector, "collect", fake_collect
        )
        # Only let "governance" (community_health.py) through, so no other
        # sub-collector makes a real network call.
        monkeypatch.setattr(
            orchestrator.dimensions["ecosystem"], "sub_enabled",
            lambda key, package=None: key == "community_health",
        )

        result = asyncio.run(orchestrator.dimensions["ecosystem"].collect(
            {"name": "x", "repo_url": "https://github.com/o/r", "repository": "o/r"}
        ))
        assert result["score"] == 0.0

    def test_quality_dimension_survives_a_fully_gapped_sub_collector(self, orchestrator, monkeypatch):
        import collectors.quality.reliability as reliability_mod

        async def fake_collect(self, package):
            return {"overall_score": {"score": None, "percentage": None, "status": "not_collected"}}

        monkeypatch.setattr(reliability_mod.ReliabilityCollector, "collect", fake_collect)
        monkeypatch.setattr(
            orchestrator.dimensions["quality"], "sub_enabled",
            lambda key, package=None: key == "reliability",
        )

        result = asyncio.run(orchestrator.dimensions["quality"].collect(
            {"name": "x", "repo_url": "https://github.com/o/r", "repository": "o/r"}
        ))
        assert result["score"] == 0.0


class TestUnmeasuredRowsCarryNoMark:
    def test_environment_spec_counts_for_environment_management(self, orchestrator):
        metrics = _base_metrics(quality_sub={"reproducibility": {
            "has_dependency_pinning": False,
            "categories": {
                "dependency_pinning": {"found": []},
                "reproducibility_docs": {"found": ["Environment specification"], "details": {
                    "Environment specification": {"exists": True, "file": "spack.yaml"}}},
                "semantic_versioning": {},
            },
        }})
        section = DashboardFormatter().format(metrics, {})["quality"]["reproducibility"]["data"]
        assert "<p><strong>Environment Management:</strong> ✓</p>" in section
        assert "spack.yaml" in section

    def test_short_history_abandonment_is_unmarked(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={"maintenance": {
            "maintenance_indicators": {}, "commit_activity": {}, "release_activity": {},
            "contributor_activity": {}, "score": {}, "channels": {"found": []},
            "abandonment": {"measurable": False},
        }})
        section = DashboardFormatter().format(metrics, {})["ecosystem"]["active_maintenance"]["data"]
        row = [l for l in section.split("\n") if "Contributor Abandonment" in l][0]
        assert "✗" not in row and "needs two years" in row

    def test_unaudited_collaboration_network_is_unmarked(self, orchestrator):
        from collectors.ecosystem.collaboration import CollaborationCollector
        score = CollaborationCollector(FakeForge())._calculate_score([])
        metrics = _base_metrics(ecosystem_sub={"collaboration": {"overall_score": score, "registries": []}})
        section = DashboardFormatter().format(metrics, {})["ecosystem"]["collaboration"]["data"]
        row = [l for l in section.split("\n") if "Collaboration Network" in l][0]
        assert "✗" not in row and "not audited" in row


class TestChaossScoreNone:
    def test_all_categories_unmeasured_renders_not_collected(self, orchestrator):
        metrics = _base_metrics(ecosystem_sub={
            "governance": {"effectiveness": {}},
            "chaoss_activity": {"overall_score": {
                "score": None, "max_score": 100, "status": "not_collected", "category_scores": {}}}})
        section = DashboardFormatter().format(metrics, {})["ecosystem"]["governance"]["data"]
        assert "<p><strong>CHAOSS Governance Metrics:</strong> Unavailable this run</p>" in section

    def test_one_failing_package_does_not_drop_the_others(self, orchestrator, tmp_path, monkeypatch):
        real = orchestrator.formatter.format

        def transform(metrics, overrides, *rest):
            if "bad" in overrides.keys():
                raise TypeError("boom")
            return real(metrics, overrides, *rest)
        monkeypatch.setattr(orchestrator.formatter, "format", transform)
        with pytest.raises(RuntimeError, match="bad/pkg"):
            orchestrator.write_metrics(tmp_path, {"bad/pkg": {"overrides":{"bad": True}}, "good/pkg": {}}, {"bad/pkg": _base_metrics(), "good/pkg": _base_metrics()})
        assert (tmp_path / "pkg-metrics" / "metrics.json").exists()

    def test_same_named_packages_are_reported(self, orchestrator, tmp_path, caplog):
        orchestrator.write_metrics(tmp_path, {"A/tool": {}, "a/Tool": {}}, {"A/tool": _base_metrics(), "a/Tool": _base_metrics()})
        assert "both write tool-metrics/metrics.json" in caplog.text.lower()


class TestWriteMetrics:
    def test_metrics_file_is_created(self, orchestrator, tmp_path):
        metrics = {"org/pkg": {**_base_metrics(), "overall_score": 42}}
        orchestrator.write_metrics(tmp_path, {"org/pkg": {}}, metrics)
        assert (tmp_path / "pkg-metrics" / "metrics.json").exists()

    def test_summary_file_is_created(self, orchestrator, tmp_path):
        summary_file = tmp_path / "orchestrator_summary.json"
        metrics = {"org/pkg": {**_base_metrics(), "overall_score": 42}}
        orchestrator.write_summary(summary_file, metrics, {})
        assert summary_file.exists()

    def test_summary_file_is_updated(self, orchestrator, tmp_path):
        summary_file = tmp_path / "orchestrator_summary.json"
        metrics = {"org/pkg": {**_base_metrics(), "overall_score": 42}}
        packages = {"org/pkg2": 82}
        orchestrator.write_summary(summary_file, metrics, packages)
        with open(summary_file, "r") as f:
            all_packages = json.load(f).get("all_packages", {})
        assert "org/pkg" in all_packages
        assert "org/pkg2" in all_packages

    def test_unscored_packages_are_left_out_of_averages_and_bands(self, orchestrator, tmp_path):
        summary_file = tmp_path / "orchestrator_summary.json"
        metrics = {
            "org/a": {**_base_metrics(), "overall_score": 80},
            "org/b": {**_base_metrics(), "overall_score": None},
        }
        orchestrator.write_summary(summary_file, metrics, {"org/c": None, "org/d": 40})
        summary = json.loads(summary_file.read_text())
        assert summary["total_packages"] == 2
        assert summary["unscored_packages"] == 1
        assert summary["avg_overall_score"] == 80
        assert summary["packages_by_score"]["needs_improvement (0-39)"] == 0
        assert summary["top_packages"] == [["org/a", 80]]
        assert summary["total_packages_overall"] == 4
        assert summary["avg_overall_score_overall"] == 60
        assert summary["all_packages"]["org/b"] is None


    def test_metrics_json_layout(self, orchestrator, tmp_path):
        # #105: the formatted sections under `formatted` only, and the
        # measurements under `metrics`.
        metrics = _base_metrics(quality_sub={"ci_cd": {"percentage": 50.0, "row_evidence": {}}})
        metrics["overall_score"] = 42
        metrics["dimensions"]["quality"].update(score=50.0, score_components={"ci_cd": 50.0})
        orchestrator.write_metrics(tmp_path, {"org/pkg": {}}, {"org/pkg": metrics})
        data = json.loads((tmp_path / "pkg-metrics" / "metrics.json").read_text())
        assert set(data["formatted"]) == {"impact", "ecosystem", "quality"}
        assert data["formatted"]["quality"]["development_practices"]["title"] == "Development Practices"
        assert not {"impact", "ecosystem", "quality"} & set(data)
        assert set(data["config_exclusions"]) == {"ecosystem", "quality"}
        assert data["metrics"]["overall_score"] == 42
        assert data["metrics"]["quality"] == {
            "score": 50.0, "score_components": {"ci_cd": 50.0}, "ci_cd": {"percentage": 50.0}}

    def test_metrics_json_for_a_skipped_package(self, orchestrator, tmp_path):
        # A package whose collection was skipped has each dimension's default.
        metrics = {"overall_score": 0, "dimensions": {
            name: dim.empty_result() for name, dim in orchestrator.dimensions.items()}}
        orchestrator.write_metrics(tmp_path, {"org/pkg": {}}, {"org/pkg": metrics})
        data = json.loads((tmp_path / "pkg-metrics" / "metrics.json").read_text())
        assert data["metrics"] == {"overall_score": 0, "impact": {"score": 0.0},
                                   "ecosystem": {"score": 0.0}, "quality": {"score": 0.0}}


    def test_raw_values_json_cannot_hold_are_replaced(self, orchestrator, tmp_path):
        # A failed first-commit lookup leaves the COLLECTION_GAP sentinel in
        # active maintenance's result, and engagement's median close time is
        # infinite when most issues are still open. Neither may break the
        # write or produce JSON a browser rejects.
        from forge.base import COLLECTION_GAP
        metrics = _base_metrics(ecosystem_sub={
            "maintenance": {"maintenance_indicators": {"first_commit_date": COLLECTION_GAP}},
            "engagement": {"issue_flow": {"median_close_hours": float("inf"), "cohort_size": 3}},
        })
        orchestrator.write_metrics(tmp_path, {"org/pkg": {}}, {"org/pkg": metrics})
        text = (tmp_path / "pkg-metrics" / "metrics.json").read_text()
        data = json.loads(text, parse_constant=lambda c: pytest.fail(f"non-standard JSON constant {c}"))
        eco = data["metrics"]["ecosystem"]
        assert eco["maintenance"]["maintenance_indicators"]["first_commit_date"] == {"not_collected": True}
        assert eco["engagement"]["issue_flow"] == {"median_close_hours": None, "cohort_size": 3}

    def test_an_unserializable_value_fails_only_its_package(self, orchestrator, tmp_path):
        # Anything for_metrics_json doesn't know about fails that package's
        # write without leaving a partial file, and the others are written.
        bad = _base_metrics(quality_sub={"ci_cd": {"details": object()}})
        with pytest.raises(RuntimeError, match="bad/pkg"):
            orchestrator.write_metrics(
                tmp_path, {"bad/pkg": {}, "good/other": {}},
                {"bad/pkg": bad, "good/other": _base_metrics()})
        assert not (tmp_path / "pkg-metrics").exists()
        assert json.loads((tmp_path / "other-metrics" / "metrics.json").read_text())

class TestPlatformLabels:
    """Stars, forks and code scanning are labelled by the package's forge,
    so a GitLab project isn't reported as having "GitHub Stars"."""

    def _impact(self, orchestrator, impact_sub):
        metrics = _base_metrics()
        metrics["dimensions"]["impact"]["sub_results"] = {
            "sub_metrics": {"formal_citations": {"raw_value": 0}}, **impact_sub}
        return DashboardFormatter().format(metrics, {})

    def test_gitlab_stars_and_forks(self, orchestrator):
        result = self._impact(orchestrator, {"repo_stats": {"stars": 12, "forks": 3, "platform": "GitLab"}})
        section = result["impact"]["citation_and_adoption"]["data"]
        assert "GitLab Stars:</strong> 12" in section and "GitLab Forks:</strong> 3" in section
        assert "GitHub" not in section

    def test_results_stored_before_the_rename_still_render(self, orchestrator):
        result = self._impact(orchestrator, {"github_stats": {"stars": 5, "forks": 1}})
        assert "GitHub Stars:</strong> 5" in result["impact"]["citation_and_adoption"]["data"]

    def test_gitlab_sast_rendering(self, orchestrator):
        found = _base_metrics(quality_sub={"reliability": {}, "static_analysis": {
            "has_codeql": True, "scanner": "GitLab SAST", "workflow_file": ".gitlab-ci.yml",
            "workflow_url": "https://gitlab.example.com/g/p/-/blob/HEAD/.gitlab-ci.yml"}})
        assert "GitLab SAST enabled" in DashboardFormatter().format(found, {})["quality"]["reliability"]["data"]
        missing = _base_metrics(quality_sub={"reliability": {}, "static_analysis": {
            "has_codeql": False, "scanners_checked": "CodeQL or GitLab SAST"}})
        assert ("No CodeQL or GitLab SAST workflow found"
                in DashboardFormatter().format(missing, {})["quality"]["reliability"]["data"])


class TestDependencyInfoInMetricsJson:
    def test_written_into_metrics_json(self, orchestrator, tmp_path):
        metrics = {**_base_metrics(), "dependency_info": {"spack": None}}
        orchestrator.write_metrics(tmp_path, {"o/r": {"repo_url": "https://github.com/o/r"}}, {"o/r": metrics})
        data = json.loads((tmp_path / "r-metrics" / "metrics.json").read_text())
        assert data["spack"] is None
        assert "dependencies" not in data


class TestRepoActivity:
    PACKAGE = {"name": "P", "repo_type": "gitlab", "repo_url": "https://gitlab.com/g/p"}
    COUNTS = {"pull_requests": {"open": 1, "closed": 2, "merged": 3},
              "issues": {"open": 4, "closed": 5}, "mentionable_users": None}

    def _activity(self, orchestrator, forge, **package):
        return asyncio.run(orchestrator._get_repo_activity(forge, {**self.PACKAGE, **package}))

    def test_counts_and_language_from_languages(self, orchestrator):
        forge = FakeForge(activity=self.COUNTS, languages_data={"C": 70.0, "Fortran": 30.0})
        assert self._activity(orchestrator, forge) == {**self.COUNTS, "language": "C"}

    def test_language_from_repo_info_is_kept(self, orchestrator):
        forge = FakeForge(activity=self.COUNTS, languages_data={"C": 70.0})
        assert "language" not in self._activity(orchestrator, forge, language="Python")
        assert ("languages",) not in forge.calls

    def test_gaps_leave_keys_out(self, orchestrator):
        forge = FakeForge(gaps={"activity_counts", "languages"})
        assert self._activity(orchestrator, forge) == {}


class TestSubDetailRendering:
    def test_list_detail_is_joined_not_shown_as_a_python_list(self, orchestrator):
        metrics = _base_metrics(quality_sub={"supply_chain": {"sub_metrics": {
            "dependency_vulnerability_posture": {
                "label": "Dependency Vulnerability Posture", "value": "2 vulnerable",
                "passing": False, "detail": ["a==1 (PyPI)", "b==2 (PyPI)"],
            },
        }}})
        data = DashboardFormatter().format(metrics, {})["quality"]["supply_chain"]["data"]
        assert '<p class="sub-detail">a==1 (PyPI), b==2 (PyPI)</p>' in data
        assert "['" not in data

    def test_gapped_governance_document_is_not_reported_as_not_found(self, orchestrator):
        found = {"exists": True, "file_path": "CODE_OF_CONDUCT.md", "url": "u"}
        metrics = _base_metrics(ecosystem_sub={"governance": {
            "code_of_conduct": found,
            "governance": {"exists": False, "not_collected": True},
            "contributing_guidelines": {"exists": False},
            "overall_score": {"max_score": 2},
        }})
        data = DashboardFormatter().format(metrics, {})["ecosystem"]["governance"]["data"]
        assert "Governance: Unavailable this run" in data
        assert "Contributing Guidelines: Not found" in data


class TestMaintainabilityWithoutMaintenanceData:
    def test_collected_rows_render_without_contributor_activity(self, orchestrator):
        metrics = _base_metrics(quality_sub={"maintainability": {"overall_score": {"sub_scores": {
            "complexity_analysis": {"label": "Advanced Complexity Analysis", "value": "10 source files",
                                    "passing": True},
        }}}})
        data = DashboardFormatter().format(metrics, {})["quality"]["maintainability"]["data"]
        assert "Advanced Complexity Analysis:</strong> 10 source files ✓" in data
        assert "Knowledge Distribution Analysis:</strong> Unavailable this run" in data
        # Rescored from the marks shown: only the one measured row counts.
        assert "Score:</strong> 1/1" in data

    @pytest.mark.parametrize("bus_factor", [1, 5])
    def test_bus_factor_is_shown_but_scored_only_in_4_2_10(self, orchestrator, bus_factor):
        # Issue #166: 4.2.10's Contributor Viability Assessment scores it.
        activity = {"bus_factor": bus_factor, "top_contributor_pct": 40, "total_contributors": 12}
        metrics = _base_metrics(
            ecosystem_sub={"maintenance": {"contributor_activity": activity}},
            quality_sub={"maintainability": {"overall_score": {"sub_scores": {
                "complexity_analysis": {"label": "Advanced Complexity Analysis", "value": "10 source files",
                                        "passing": True},
            }}}})
        data = DashboardFormatter().format(metrics, {})["quality"]["maintainability"]["data"]
        row = next(line for line in data.split("\n") if "Knowledge Distribution Analysis" in line)
        assert f"Bus factor {bus_factor} (scored under 4.2.10" in row
        assert "✓" not in row and "✗" not in row
        assert "Score:</strong> 1/1" in data

    def test_neither_source_leaves_the_section_empty(self, orchestrator):
        data = DashboardFormatter().format(_base_metrics(), {})["quality"]["maintainability"]["data"]
        assert "Advanced Complexity Analysis" not in (data or "")


class TestNotImplementedVersusUnavailable:
    """#121: a sub-metric nothing measures reads "Not yet implemented", not
    "Unavailable this run", which is kept for a lookup that failed."""

    def test_welcomeness_placeholders_read_not_yet_implemented(self, orchestrator):
        from collectors.ecosystem.welcomeness import WelcomenessCollector
        collector = WelcomenessCollector(FakeForge())
        overall = collector._calculate_score([], {"found": [], "not_collected": ["Roadmap"]},
                                             channels_gap=True)
        metrics = _base_metrics(ecosystem_sub={"welcomeness": {"overall_score": overall}})
        data = DashboardFormatter().format(metrics, {})["ecosystem"]["welcomeness"]["data"]
        assert "Leadership Role Representation:</strong> Not yet implemented" in data
        assert data.count("Not yet implemented") == 6
        # Decision-Making Visibility is implemented; its lookup gapped.
        assert "Decision-Making Visibility:</strong> Unavailable this run" in data

    def test_placeholder_flag_wins_over_not_collected(self):
        from formatters.dashboard.common import sub_row
        row = sub_row({"k": {"label": "X", "not_collected": True, "not_implemented": True}}, "k")
        assert row == "<p><strong>X:</strong> Not yet implemented</p>"


class TestOpenSSFRowInGovernance:
    def _governance(self, scorecard=None, badge=None):
        sub = {"governance": {"overall_score": {"max_score": 3}}}
        if scorecard is not None:
            sub["openssf_scorecard"] = scorecard
        if badge is not None:
            sub["openssf_badge"] = badge
        return DashboardFormatter().format(_base_metrics(ecosystem_sub=sub), {})[
            "ecosystem"]["governance"]["data"]

    def test_no_scorecard_published_is_a_miss(self, orchestrator):
        data = self._governance(scorecard={"scorecard_exists": False, "score": None,
                                           "recommendation": "Run Scorecard via: u"})
        assert "OpenSSF Badge Integration:</strong> No OpenSSF Scorecard found ✗" in data
        assert "Run Scorecard via: u" in data

    def test_failed_scorecard_lookup_is_unavailable(self, orchestrator):
        data = self._governance(scorecard={"scorecard_exists": False, "not_collected": True})
        assert "OpenSSF Badge Integration:</strong> Unavailable this run" in data

    def test_best_practices_badge_stands_in_without_a_scorecard(self, orchestrator):
        badge = {"badge_exists": True, "badge_status": {
            "level": "passing", "url": "https://www.bestpractices.dev/projects/1",
            "progress_percentage": 100}}
        data = self._governance(scorecard={"scorecard_exists": False}, badge=badge)
        assert "OpenSSF Best Practices Badge:</strong>" in data
        assert "passing (100%)</a> ✓" in data
        assert "No OpenSSF Scorecard found" not in data
