"""The dimension collectors (collectors/<dimension>/dimension.py, #104):
their sub-collector registries, how each sub-collector's result becomes a
score component, and how collect_all_metrics combines the dimensions.
"""

import asyncio
import importlib
from unittest.mock import AsyncMock, patch

import pytest

from collectors.dimension import percentage_at
from collectors.ecosystem.dimension import EcosystemDimensionCollector
from collectors.impact.dimension import ImpactDimensionCollector
from collectors.quality.dimension import QualityDimensionCollector
from orchestrator import MetricsOrchestrator

PACKAGE = {"name": "p", "repo_url": "https://github.com/o/r", "repository": "o/r"}
ON = {"collectors": {"impact": True, "ecosystem": True, "quality": True}}


def _sub(cls, key):
    return next(s for s in cls.SUB_COLLECTORS if s.result_key == key)


class TestRegistries:
    @pytest.mark.parametrize("cls", [EcosystemDimensionCollector, QualityDimensionCollector])
    def test_every_sub_collector_class_exists(self, cls):
        for sub in cls.SUB_COLLECTORS:
            assert hasattr(importlib.import_module(sub.module), sub.cls), sub

    @pytest.mark.parametrize("cls", [EcosystemDimensionCollector, QualityDimensionCollector])
    def test_toggles_and_result_keys_are_unique(self, cls):
        toggles = [s.toggle for s in cls.SUB_COLLECTORS]
        keys = [s.result_key for s in cls.SUB_COLLECTORS]
        assert len(set(toggles)) == len(toggles)
        assert len(set(keys)) == len(keys)


class TestScoreFunctions:
    def test_percentage_at_ignores_non_numbers(self):
        score = percentage_at("overall_score", "percentage")
        assert score({"overall_score": {"percentage": 40}}) == 40
        assert score({"overall_score": {"percentage": None}}) is None
        assert score({"overall_score": None}) is None
        assert score({}) is None

    def test_engagement_is_points_over_max(self):
        score = _sub(EcosystemDimensionCollector, "engagement").score
        assert score({"overall_score": {"score": 3, "max_score": 7}}) == 43
        assert score({"overall_score": {"score": None, "max_score": 7}}) is None
        assert score({"overall_score": {"score": 3, "max_score": 0}}) is None

    def test_scorecard_reads_top_level_percentage(self):
        score = _sub(EcosystemDimensionCollector, "openssf_scorecard").score
        assert score({"percentage": 62.5}) == 62.5
        assert score({}) is None

    def test_coverage_counts_only_when_a_report_exists(self):
        score = _sub(QualityDimensionCollector, "test_coverage").score
        assert score({"coverage_exists": True, "coverage_percentage": 81.2}) == 81.2
        assert score({"coverage_exists": False, "coverage_percentage": 0}) is None

    def test_static_analysis_is_all_or_nothing_unless_gapped(self):
        score = _sub(QualityDimensionCollector, "static_analysis").score
        assert score({"has_codeql": True}) == 100
        assert score({"has_codeql": False}) == 0
        assert score({"has_codeql": False, "not_collected": True}) is None


class TestCollect:
    def test_disabled_dimension_returns_the_empty_result(self):
        result = asyncio.run(QualityDimensionCollector({}).collect(PACKAGE))
        assert result == {"dimension": "quality", "score": 0.0, "max_score": 100.0}

    def test_a_failing_sub_collector_is_left_out(self, monkeypatch):
        import collectors.quality.reliability as reliability_mod
        import collectors.quality.usability as usability_mod

        async def boom(self, package):
            raise RuntimeError("boom")

        async def ok(self, package):
            return {"overall_score": {"percentage": 80}}

        monkeypatch.setattr(reliability_mod.ReliabilityCollector, "collect", boom)
        monkeypatch.setattr(usability_mod.UsabilityCollector, "collect", ok)
        dim = QualityDimensionCollector(ON)
        monkeypatch.setattr(dim, "sub_enabled",
                            lambda key, package=None: key in ("reliability", "usability"))

        result = asyncio.run(dim.collect(PACKAGE))
        assert set(result["sub_results"]) == {"usability"}
        assert result["score_components"] == {"usability": 80}
        assert result["score"] == 80.0

    def test_impact_falls_back_to_a_placeholder(self, monkeypatch):
        import collectors.impact.citation as citation_mod

        async def boom(self, package):
            raise RuntimeError("boom")

        monkeypatch.setattr(citation_mod.CitationMetricCollector, "collect", boom)
        result = asyncio.run(ImpactDimensionCollector(ON).collect(PACKAGE))
        assert result["score"] == 0.0
        assert result["metadata"]["status"] == "placeholder"


class TestCollectAllMetrics:
    def test_a_dimension_that_raises_keeps_its_default(self):
        # It used to be passed on as the exception object, and the overall
        # score's .get("score") then crashed the whole package.
        o = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dim = {"dimension": "x", "score": 50.0, "max_score": 100.0,
               "score_components": {"some_collector": 50.0}}
        with patch.object(o, "_update_repo_info", new=AsyncMock(return_value=(True, ""))), \
             patch.object(o.dependency_collector, "collect", new=AsyncMock(return_value={})), \
             patch.object(o.dimensions["impact"], "collect", new=AsyncMock(side_effect=RuntimeError("boom"))), \
             patch.object(o.dimensions["ecosystem"], "collect", new=AsyncMock(return_value=dim)), \
             patch.object(o.dimensions["quality"], "collect", new=AsyncMock(return_value=dim)):
            metrics = asyncio.run(o.collect_all_metrics(dict(PACKAGE)))
        assert metrics["dimensions"]["impact"] == {"dimension": "impact", "score": 0.0, "max_score": 100.0}
        assert metrics["dimensions"]["ecosystem"] == dim
        # The raised dimension is absent, not a 0: the average is over the
        # two that were scored.
        assert metrics["overall_score"] == 50

    def test_impact_dependents_come_from_the_ecosystem_result(self):
        o = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        citation = {"score": 0.0, "sub_metrics": {
            "formal_citations": {"raw_value": 0, "normalized_score": 0.0, "weight": 0.4},
            "dependent_packages": {"raw_value": None, "normalized_score": None, "weight": 0.3,
                                   "not_collected": True}}}
        impact = {"dimension": "impact", "score": 0.0, "max_score": 100.0,
                  "sub_results": citation, "score_components": {"citation": 0.0}}
        eco = {"dimension": "ecosystem", "score": 50.0, "max_score": 100.0, "score_components": {"c": 50.0},
               "sub_results": {"collaboration": {"registries": [{"dependent_packages": 100}]}}}
        with patch.object(o, "_update_repo_info", new=AsyncMock(return_value=(True, ""))), \
             patch.object(o.dependency_collector, "collect", new=AsyncMock(return_value={})), \
             patch.object(o.dimensions["impact"], "collect", new=AsyncMock(return_value=impact)), \
             patch.object(o.dimensions["ecosystem"], "collect", new=AsyncMock(return_value=eco)), \
             patch.object(o.dimensions["quality"], "collect", new=AsyncMock(return_value=eco)):
            metrics = asyncio.run(o.collect_all_metrics(dict(PACKAGE)))
        result = metrics["dimensions"]["impact"]
        assert result["sub_results"]["sub_metrics"]["dependent_packages"]["raw_value"] == 100
        # 100 dependents is the top of the scale; 0 citations scores 0.
        assert result["score"] == result["score_components"]["citation"] == 30.0


def _dim(score):
    """A dimension result that was scored over one sub-collector."""
    return {"dimension": "x", "score": score, "max_score": 100.0,
            "score_components": {"c": score}}


def _absent():
    """What a dimension reports when it was off, raised or fully gapped."""
    return {"dimension": "x", "score": 0.0, "max_score": 100.0}


class TestOverallScore:
    @pytest.fixture
    def o(self):
        return MetricsOrchestrator(config_path="config/orchestrator.yaml")

    def test_all_dimensions_present_is_the_weighted_average(self, o):
        w = o._metric_weights()
        expected = round((60 * w["impact"] + 70 * w["ecosystem"] + 80 * w["quality"])
                         / sum(w.values()))
        assert o._calculate_overall_score(_dim(60), _dim(70), _dim(80)) == expected

    def test_an_absent_dimension_is_left_out_not_counted_as_zero(self, o):
        assert o._calculate_overall_score(_absent(), _dim(80), _dim(80)) == 80

    def test_a_dimension_with_no_scored_components_is_absent(self, o):
        gapped = {**_absent(), "score_components": {}}
        assert o._calculate_overall_score(gapped, _dim(40), _absent()) == 40

    def test_a_scored_zero_still_counts(self, o):
        w = o._metric_weights()
        expected = round(100 * w["ecosystem"] / (w["impact"] + w["ecosystem"]))
        assert o._calculate_overall_score(_dim(0), _dim(100), _absent()) == expected

    def test_no_dimension_present_has_no_overall_score(self, o):
        assert o._calculate_overall_score(_absent(), _absent(), _absent()) is None

    def test_impact_records_its_citation_score_as_a_component(self, monkeypatch):
        collector = ImpactDimensionCollector(ON)
        monkeypatch.setattr(collector, "forge_for", lambda package: object())

        class _Citations:
            def __init__(self, config, forge):
                pass

            async def collect(self, package):
                return self.result

        _Citations.result = {"score": 30.0}
        monkeypatch.setattr("collectors.impact.citation.CitationMetricCollector", _Citations)
        assert asyncio.run(collector.collect(dict(PACKAGE)))["score_components"] == {"citation": 30.0}

        _Citations.result = {"score": None}
        result = asyncio.run(collector.collect(dict(PACKAGE)))
        assert result["score_components"] == {} and result["score"] == 0


class TestRobustness:
    def test_a_non_dict_result_is_collected_but_not_scored(self, monkeypatch):
        import collectors.ecosystem.engagement as engagement_mod
        import collectors.ecosystem.licensing as licensing_mod

        async def odd(self, package):
            return None

        async def lic(self, package):
            return {"compliance_score": {"percentage": 50}}

        monkeypatch.setattr(engagement_mod.EngagementCollector, "collect", odd)
        monkeypatch.setattr(licensing_mod.LicensingCollector, "collect", lic)
        dim = EcosystemDimensionCollector(ON)
        monkeypatch.setattr(dim, "sub_enabled",
                            lambda key, package=None: key in ("engagement", "licensing"))
        result = asyncio.run(dim.collect(PACKAGE))
        assert result["score_components"] == {"licensing": 50}

    def test_config_is_read_when_collecting(self):
        config = {"collectors": {"quality": False}}
        dim = QualityDimensionCollector(config)
        config["collectors"]["quality"] = True
        config["quality_collectors"] = {"ci_cd": False}
        assert dim.enabled and not dim.sub_enabled("ci_cd")


class TestRawMetrics:
    """What each dimension writes to metrics.json's `metrics` (#105)."""

    RESULT = {
        "dimension": "quality", "score": 60.0, "max_score": 100.0,
        "score_components": {"ci_cd": 60.0},
        "excluded_by_config": [],
        "sub_results": {"ci_cd": {
            "package_name": "p", "repository": "o/r", "timestamp": "t",
            "percentage": 60.0,
            "details": {"has_ci": True, "checks": [{"name": "build", "evidence": {"found": []}}]},
            "row_evidence": {"ci": {"evidence": {"found": []}}},
        }},
    }

    def test_scores_and_measurements_kept(self):
        metrics = QualityDimensionCollector(ON).raw_metrics(self.RESULT)
        assert metrics == {
            "score": 60.0,
            "score_components": {"ci_cd": 60.0},
            "ci_cd": {"percentage": 60.0,
                      "details": {"has_ci": True, "checks": [{"name": "build"}]}},
        }

    def test_the_collected_result_is_not_modified(self):
        QualityDimensionCollector(ON).raw_metrics(self.RESULT)
        assert "row_evidence" in self.RESULT["sub_results"]["ci_cd"]
        assert "evidence" in self.RESULT["sub_results"]["ci_cd"]["details"]["checks"][0]

    def test_a_dimension_that_did_not_run_has_only_its_score(self):
        collector = EcosystemDimensionCollector({})
        assert collector.raw_metrics(collector.empty_result()) == {"score": 0.0}

    def test_impact_nests_its_result_under_citation(self):
        result = {"dimension": "impact", "score": 75.0, "max_score": 100.0, "sub_results": {
            "score": 75.0, "sub_metrics": {"formal_citations": {"raw_value": 3}},
            "row_evidence": {"formal_citations": {"evidence": {}}}}}
        assert ImpactDimensionCollector(ON).raw_metrics(result) == {
            "score": 75.0,
            "citation": {"score": 75.0, "sub_metrics": {"formal_citations": {"raw_value": 3}}},
        }

    def test_impact_placeholder_has_only_its_score(self):
        collector = ImpactDimensionCollector(ON)
        assert collector.raw_metrics(collector.placeholder(PACKAGE)) == {"score": 0.0}

    def test_values_json_cannot_hold_are_replaced(self):
        from forge.base import COLLECTION_GAP
        result = {"score": float("nan"), "score_components": {"x": float("inf")},
                  "sub_results": {"x": {"gap": COLLECTION_GAP, "neg": float("-inf"),
                                        "pair": (1, COLLECTION_GAP), "ok": 1.5}}}
        assert QualityDimensionCollector(ON).raw_metrics(result) == {
            "score": None, "score_components": {"x": None},
            "x": {"gap": {"not_collected": True}, "neg": None,
                  "pair": [1, {"not_collected": True}], "ok": 1.5},
        }
