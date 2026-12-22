"""Project-reported indicators: rows a package adds through its config's
`indicators:` list, shown in their section and never scored (#151)."""

import json
import logging

import pytest
from formatters.dashboard import DashboardFormatter

from orchestrator import MetricsOrchestrator
from package_report import build_report, render_package_report
from tests.test_package_report import _metrics

SCALING = {"section": "quality/performance", "label": "Scaling study",
           "value": "Weak scaling to 4,096 nodes on Frontier", "url": "https://doi.org/10.1/scale"}


@pytest.fixture
def orchestrator():
    return MetricsOrchestrator(config_path="config/orchestrator.yaml")


def _governance_metrics():
    # Enough for 4.2.1 to render rows and a score.
    return _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})


def _section(result, dimension, key):
    return result[dimension][key]["data"] or ""


class TestDashboard:
    def test_a_stub_section_renders_with_only_an_indicator(self):
        result = DashboardFormatter().format(_metrics(), {}, [SCALING])
        data = _section(result, "quality", "performance")
        assert ('<p class="reported"><strong>Scaling study:</strong> Weak scaling to 4,096 nodes on '
                'Frontier <a href="https://doi.org/10.1/scale">source</a> <em>(reported by the project)</em></p>'
                ) in data
        assert "Performance Benchmarking Integration:</strong> Not yet implemented" in data
        assert "<strong>Score:</strong> Not collected" in data

    def test_without_indicators_a_stub_stays_empty(self):
        assert DashboardFormatter().format(_metrics(), {}, [])["quality"]["performance"]["data"] is None

    def test_added_before_the_score_and_never_scored(self):
        plain = DashboardFormatter().format(_governance_metrics(), {})
        before = _section(plain, "ecosystem", "governance")
        claim = {"section": "ecosystem/governance", "label": "Steering committee",
                 "value": "Meets monthly ✓"}
        data = _section(DashboardFormatter().format(_governance_metrics(), {}, [claim]), "ecosystem", "governance")
        score_line = before[before.index("<p><strong>Score:"):]
        assert score_line in data  # the same score
        assert data.index("Steering committee") < data.index("<p><strong>Score:")

    def test_values_are_escaped(self):
        claim = {"section": "impact/field_research", "label": "Users <b>",
                 "value": "<script>x</script>", "url": 'https://x/"onmouseover="y'}
        data = _section(DashboardFormatter().format(_metrics(), {}, [claim]), "impact", "field_research")
        assert "<script>" not in data and "<b>" not in data
        assert 'href="https://x/&quot;onmouseover=&quot;y"' in data

    @pytest.mark.parametrize("entry,problem", [
        ({"section": "quality/nope", "label": "x", "value": "y"}, "unknown section"),
        ({"section": "quality/performance", "label": "", "value": "y"}, "needs a label and a value"),
        ({"section": "quality/performance", "label": "x"}, "needs a label and a value"),
        ({"section": "quality/performance", "label": "Scalability Assessment", "value": "y"},
         "use overrides to replace it"),
        ({"section": "quality/performance", "label": "x", "value": "y", "url": "javascript:alert(1)"},
         "is not an http(s) link"),
        ({"section": ["quality/performance"], "label": "x", "value": "y"}, "unknown section"),
        ({"section": {"quality": "performance"}, "label": "x", "value": "y"}, "unknown section"),
        ({"section": "quality/performance", "label": "scalability assessment", "value": "y"},
         "use overrides to replace it"),
        ({"section": "quality/performance", "label": "x", "value": True}, "needs a label and a value"),
        ({"section": "quality/performance", "label": "x", "value": " ✓ "}, "needs a label and a value"),
        ("just text", "is not a mapping"),
    ])
    def test_bad_entries_are_skipped_and_logged(self, entry, problem, caplog):
        with caplog.at_level(logging.WARNING):
            result = DashboardFormatter().format(_metrics(), {}, [entry, SCALING])
        assert problem in caplog.text
        data = _section(result, "quality", "performance")
        assert data.count('class="reported"') == 1  # SCALING still shows

    def test_marks_are_taken_out_of_values(self):
        claim = {"section": "ecosystem/governance", "label": "Steering committee",
                 "value": "Meets ✓ monthly ✗"}
        data = _section(DashboardFormatter().format(_governance_metrics(), {}, [claim]), "ecosystem", "governance")
        row = next(line for line in data.split("\n") if "Steering committee" in line)
        assert "✓" not in row and "✗" not in row and "Meets monthly" in row

    def test_an_upper_case_scheme_is_a_link(self):
        claim = {**SCALING, "url": "HTTPS://doi.org/10.1/scale"}
        data = _section(DashboardFormatter().format(_metrics(), {}, [claim]), "quality", "performance")
        assert 'href="HTTPS://doi.org/10.1/scale"' in data

    def test_not_a_list_is_ignored(self):
        assert DashboardFormatter().format(_metrics(), {}, {"oops": 1})["quality"]["performance"]["data"] is None


class TestReport:
    def _report(self, orchestrator, indicators):
        metrics = _governance_metrics()
        dashboard = DashboardFormatter().format(metrics, {}, indicators)
        return dashboard, metrics, build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())

    def test_row_is_badged_and_never_marked(self, orchestrator):
        claim = {"section": "ecosystem/governance", "label": "Steering committee",
                 "value": "Meets monthly ✓", "url": "https://x/minutes"}
        _, _, report = self._report(orchestrator, [claim])
        sec = next(s for d in report["dimensions"] for s in d["sections"] if s["number"] == "4.2.1")
        row = next(r for r in sec["rows"] if r["label"] == "Steering committee")
        assert row["reported"] and row["mark"] is None
        assert row["value"] == [("Meets monthly ", None), ("source", "https://x/minutes")]
        assert row["thresholds"] == [] and row["evidence"] is None and not row["overridden"]

    def test_without_a_link_the_note_is_still_taken_off(self, orchestrator):
        claim = {"section": "ecosystem/governance", "label": "Steering committee", "value": "Meets monthly"}
        dashboard, metrics, _ = self._report(orchestrator, [claim])
        page = render_package_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        assert "(reported by the project)" not in page and "Meets monthly" in page

    def test_page_says_who_reported_it(self, orchestrator):
        dashboard, metrics, _ = self._report(orchestrator, [SCALING])
        page = render_package_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        assert ">Project-reported</span>" in page
        assert "the framework hasn't measured or checked it" in page
        assert "(reported by the project)" not in page
        assert '<a href="https://doi.org/10.1/scale">source</a>' in page


class TestOrchestrator:
    def test_catalog_indicators_reach_metrics_json(self, orchestrator, tmp_path):
        catalog = {"repo": {"indicators": [SCALING]}}
        orchestrator.write_metrics(tmp_path, catalog, {"repo": _metrics()})
        data = json.loads((tmp_path / "repo-metrics" / "metrics.json").read_text())
        assert "Scaling study" in data["formatted"]["quality"]["performance"]["data"]
        assert "Project-reported" in (tmp_path / "repo-metrics" / "report.html").read_text()
