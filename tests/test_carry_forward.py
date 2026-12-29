"""Carrying a citation input this run couldn't collect forward from an
earlier day, so one failed lookup doesn't move the score (#155)."""

import json

import pytest

from collectors.impact.citation import CitationMetricCollector, carry_forward
from collectors.impact.dimension import ImpactDimensionCollector
from formatters.dashboard import DashboardFormatter

N = CitationMetricCollector


def _collected(name, value, weight):
    normalize = {"formal_citations": N._normalize_citations, "informal_mentions": N._normalize_mentions,
                 "doi_resolutions": N._normalize_dois, "dependent_packages": N._normalize_dependents}
    return {"raw_value": value, "normalized_score": normalize[name](value), "weight": weight}


def _gap(weight, **flags):
    return {"raw_value": None, "normalized_score": None, "weight": weight, "not_collected": True, **flags}


def _citation(**subs):
    full = {"formal_citations": _collected("formal_citations", 16, 0.4),
            "informal_mentions": _collected("informal_mentions", 100, 0.2),
            "dependent_packages": _collected("dependent_packages", 228, 0.3),
            "doi_resolutions": _collected("doi_resolutions", 2689, 0.1)}
    full.update(subs)
    from collectors.impact.citation import _weighted_score
    return {"metric_name": "citation", "score": _weighted_score(full), "sub_metrics": full}


class TestCarryForward:
    def test_a_gap_takes_the_newest_earlier_value_and_the_score_does_not_move(self):
        collected = _citation()
        today = _citation(informal_mentions=_gap(0.2))
        assert today["score"] != collected["score"]
        earlier = [("2026-12-21", _citation(informal_mentions=_gap(0.2))["sub_metrics"]),
                   ("2026-12-20", collected["sub_metrics"]),
                   ("2026-12-19", _citation(informal_mentions=_collected("informal_mentions", 3, 0.2))
                    ["sub_metrics"])]
        out = carry_forward(today, earlier)
        mentions = out["sub_metrics"]["informal_mentions"]
        assert mentions == {**_collected("informal_mentions", 100, 0.2), "carried_from": "2026-12-20"}
        assert out["score"] == collected["score"]
        assert today["sub_metrics"]["informal_mentions"]["not_collected"]  # not changed in place

    def test_each_gap_is_filled_from_its_own_day(self):
        today = _citation(formal_citations=_gap(0.4), doi_resolutions=_gap(0.1))
        earlier = [("2026-12-21", _citation(formal_citations=_collected("formal_citations", 20, 0.4),
                                            doi_resolutions=_gap(0.1))["sub_metrics"]),
                   ("2026-12-18", _citation()["sub_metrics"])]
        subs = carry_forward(today, earlier)["sub_metrics"]
        assert (subs["formal_citations"]["raw_value"], subs["formal_citations"]["carried_from"]) \
            == (20, "2026-12-21")
        assert (subs["doi_resolutions"]["raw_value"], subs["doi_resolutions"]["carried_from"]) \
            == (2689, "2026-12-18")

    def test_rescaled_and_weighted_as_today(self):
        # An earlier day's weight or score from an older scale isn't reused.
        today = _citation(formal_citations=_gap(0.5))
        then = {**_collected("formal_citations", 16, 0.4), "normalized_score": 1.0}
        out = carry_forward(today, [("2026-12-20", {"formal_citations": then})])
        assert out["sub_metrics"]["formal_citations"]["weight"] == 0.5
        assert out["sub_metrics"]["formal_citations"]["normalized_score"] == N._normalize_citations(16)

    @pytest.mark.parametrize("then", [
        {"raw_value": 7, "carried_from": "2026-12-01"},  # carried itself: would outlive the window
        {"raw_value": None, "not_collected": True},
        {"raw_value": 5706, "not_measurable": "ambiguous_name"},
        {"raw_value": "7"}, {"raw_value": True}, None, "x"])
    def test_only_a_value_collected_that_day_is_carried(self, then):
        today = _citation(informal_mentions=_gap(0.2))
        out = carry_forward(today, [("2026-12-20", {"informal_mentions": then})])
        assert out is today

    def test_what_does_not_apply_is_not_filled(self):
        # No Zenodo record, an ambiguous name: the same every day, not a gap.
        ambiguous = {"raw_value": 5706, "normalized_score": None, "weight": 0.2,
                     "not_measurable": "ambiguous_name"}
        today = _citation(doi_resolutions=_gap(0.1, no_record=True), informal_mentions=ambiguous)
        assert carry_forward(today, [("2026-12-20", _citation()["sub_metrics"])]) is today

    def test_dependent_packages_are_not_carried(self):
        # Its row (Reverse-Dependency Analysis) comes from 4.2.7 and would still show the gap.
        today = _citation(dependent_packages=_gap(0.3))
        assert carry_forward(today, [("2026-12-20", _citation()["sub_metrics"])]) is today

    def test_nothing_earlier(self):
        today = _citation(informal_mentions=_gap(0.2))
        assert carry_forward(today, []) is today
        assert carry_forward({"score": 0}, [("2026-12-20", {})]) == {"score": 0}

    def test_the_impact_dimension_takes_the_new_score(self):
        citation = _citation(informal_mentions=_gap(0.2))
        impact = {"dimension": "impact", "score": citation["score"], "sub_results": citation,
                  "score_components": {"citation": citation["score"]}}
        out = ImpactDimensionCollector({}).carry_forward(impact, [("2026-12-20", _citation()["sub_metrics"])])
        assert out["score"] == out["score_components"]["citation"] == _citation()["score"]
        assert ImpactDimensionCollector({}).carry_forward(impact, []) is impact
        placeholder = {"dimension": "impact", "score": 0.0}
        assert ImpactDimensionCollector({}).carry_forward(placeholder, [("d", {})]) is placeholder


def test_the_row_says_the_count_was_carried():
    citation = _citation(informal_mentions={**_collected("informal_mentions", 730, 0.2),
                                            "carried_from": "2026-12-20"})
    metrics = {"dimensions": {"impact": {"sub_results": citation},
                              "ecosystem": {"sub_results": {}}, "quality": {"sub_results": {}}}}
    data = DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]
    assert ("Informal Mentions:</strong> 730 (last collected 2026-12-20; unavailable this run)</p>"
            in data)
    assert "Formal Citations:</strong> 16</p>" in data


class TestEarlierDays:
    PACKAGE = {"name": "HDF5", "repo_url": "https://github.com/HDFGroup/hdf5"}

    def _orchestrator(self, tmp_path, days=7):
        from orchestrator import MetricsOrchestrator
        orchestrator = MetricsOrchestrator("config/orchestrator.yaml")
        orchestrator.carry_forward_days = days
        orchestrator.output_path = tmp_path / "data" / "20261222"
        return orchestrator

    def _write(self, tmp_path, day, content):
        path = tmp_path / "data" / day / "hdf5-metrics" / "metrics.json"
        path.parent.mkdir(parents=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def _subs(self, mentions):
        return {"metrics": {"impact": {"citation": {"sub_metrics": {
            "informal_mentions": {"raw_value": mentions}}}}}}

    def test_reads_the_days_in_the_window_newest_first(self, tmp_path):
        self._write(tmp_path, "20261222", self._subs(1))   # an earlier run today
        self._write(tmp_path, "20261220", self._subs(2))
        self._write(tmp_path, "20261215", self._subs(3))   # the last day of the window
        self._write(tmp_path, "20261214", self._subs(4))   # outside it
        self._write(tmp_path, "20261219", "not json")
        self._write(tmp_path, "20261218", {"metrics": {"impact": {}}})
        self._write(tmp_path, "20261217", [])
        earlier = self._orchestrator(tmp_path)._earlier_citations(self.PACKAGE)
        assert [(day, subs["informal_mentions"]["raw_value"]) for day, subs in earlier] == [
            ("2026-12-22", 1), ("2026-12-20", 2), ("2026-12-15", 3)]

    def test_off_or_not_writing_to_a_day(self, tmp_path):
        self._write(tmp_path, "20261221", self._subs(2))
        assert self._orchestrator(tmp_path, days=0)._earlier_citations(self.PACKAGE) == []
        orchestrator = self._orchestrator(tmp_path)
        orchestrator.output_path = tmp_path / "output"
        assert orchestrator._earlier_citations(self.PACKAGE) == []
        orchestrator.output_path = None
        assert orchestrator._earlier_citations(self.PACKAGE) == []

    @pytest.mark.parametrize("value", [-1, "7", 1.5, True])
    def test_a_bad_setting_stops_the_run(self, tmp_path, value):
        from orchestrator import MetricsOrchestrator
        config = tmp_path / "orchestrator.yaml"
        config.write_text(open("config/orchestrator.yaml").read().replace(
            "max_age_days: 30 ", f"max_age_days: {json.dumps(value)} "))
        with pytest.raises(ValueError, match="carry_forward.max_age_days"):
            MetricsOrchestrator(str(config))


def test_collection_carries_a_gap_into_the_overall_score(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, patch
    from orchestrator import MetricsOrchestrator

    o = MetricsOrchestrator("config/orchestrator.yaml")
    o.output_path = tmp_path / "data" / "20261222"
    earlier = tmp_path / "data" / "20261220" / "hdf5-metrics" / "metrics.json"
    earlier.parent.mkdir(parents=True)
    earlier.write_text(json.dumps({"metrics": {"impact": {"citation": _citation()}}}))
    citation = _citation(informal_mentions=_gap(0.2))
    impact = {"dimension": "impact", "score": citation["score"], "max_score": 100.0,
              "sub_results": citation, "score_components": {"citation": citation["score"]}}
    other = {"dimension": "x", "score": 50.0, "max_score": 100.0, "score_components": {"c": 50.0},
             "sub_results": {}}
    with patch.object(o, "_update_repo_info", new=AsyncMock(return_value=(True, ""))), \
         patch.object(o.dependency_collector, "collect", new=AsyncMock(return_value={})), \
         patch.object(o.dimensions["impact"], "collect", new=AsyncMock(return_value=impact)), \
         patch.object(o.dimensions["ecosystem"], "collect", new=AsyncMock(return_value=other)), \
         patch.object(o.dimensions["quality"], "collect", new=AsyncMock(return_value=other)):
        metrics = asyncio.run(o.collect_all_metrics(
            {"name": "HDF5", "repo_url": "https://github.com/HDFGroup/hdf5"}))
    result = metrics["dimensions"]["impact"]
    assert result["sub_results"]["sub_metrics"]["informal_mentions"]["carried_from"] == "2026-12-20"
    assert result["score"] == _citation()["score"]
    weights = o._metric_weights()
    assert metrics["overall_score"] == round(
        (_citation()["score"] * weights["impact"] + 50 * (weights["ecosystem"] + weights["quality"]))
        / sum(weights.values()))
