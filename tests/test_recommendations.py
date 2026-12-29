"""Tests for maintainer recommendations (config/recommendations.yaml) and
how package_report.py shows them (issue #152)."""

import pytest
import yaml
from formatters.dashboard import SECTIONS, DashboardFormatter

from orchestrator import MetricsOrchestrator
from package_report import (
    RECOMMENDATIONS,
    THRESHOLD_ROW_ALIASES,
    build_report,
    dashboard_extras,
    load_recommendations,
    render_html,
    render_package_report,
)
from tests.test_package_report import _metrics
from collectors.common import _THRESHOLDS_PATH

# Rows the dashboard renders under a label that isn't one of its section's
# sub-metric names: 4.2.1's OpenSSF row, when a Scorecard or a Best
# Practices badge exists.
_RENDERED_ONLY_LABELS = set(THRESHOLD_ROW_ALIASES.values()) | {"OpenSSF Best Practices Badge"}


@pytest.fixture
def orchestrator():
    return MetricsOrchestrator(config_path="config/orchestrator.yaml")


class TestConfigFile:
    def test_every_entry_names_a_real_row(self):
        labels = {sec.path: set(sec.submetrics) | _RENDERED_ONLY_LABELS for sec in SECTIONS}
        unknown = [
            (path, label) for path, label in load_recommendations()
            if label not in labels.get(path, set())
        ]
        assert unknown == []

    def test_every_row_with_a_threshold_has_advice(self):
        recommendations = load_recommendations()
        thresholds = yaml.safe_load(_THRESHOLDS_PATH.read_text())
        missing = [
            (path, label) for path, rows in thresholds.items() for label in rows
            if (path, THRESHOLD_ROW_ALIASES.get((path, label), label)) not in recommendations
        ]
        assert missing == []

    def test_text_is_folded_to_one_line(self):
        rec = load_recommendations()[("quality/reliability", "Enhanced Security Analysis")]
        assert rec["kind"] == "quick"
        assert "\n" not in rec["text"] and "  " not in rec["text"]
        assert rec["url"].startswith("https://")

    def test_every_link_is_a_web_address(self):
        links = [
            (key, label, rec[field]) for key, rec in load_recommendations().items()
            for field, label in (("url", "url"), ("guides", "guides")) if rec[field] is not None
        ]
        assert links
        assert [link for link in links if not link[2].startswith("https://")] == []

    def test_an_unknown_kind_is_rejected(self, tmp_path):
        path = tmp_path / "recommendations.yaml"
        path.write_text("quality/reliability:\n  Test Coverage Excellence:\n    kind: soon\n    text: x\n")
        with pytest.raises(ValueError, match="unknown kind 'soon'"):
            load_recommendations(path)

    def test_a_missing_file_gives_no_advice(self, tmp_path):
        assert load_recommendations(tmp_path / "absent.yaml") == {}

    def test_the_shipped_file_exists(self):
        assert RECOMMENDATIONS.is_file()


def _governance_rows(report):
    sec = next(s for d in report["dimensions"] for s in d["sections"] if s["number"] == "4.2.1")
    return {r["label"]: r for r in sec["rows"]}


class TestReport:
    def test_only_rows_not_met_get_advice(self, orchestrator):
        metrics = _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})
        dashboard = DashboardFormatter().format(metrics, {})
        report = build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        rows = _governance_rows(report)
        assert rows["Enhanced Document Detection"]["mark"] == "✗"
        assert rows["Enhanced Document Detection"]["recommendation"]["kind"] == "quick"
        for row in rows.values():
            if row["mark"] != "✗":
                assert row["recommendation"] is None

    def test_config_set_rows_get_no_advice(self, orchestrator):
        metrics = _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})
        overrides = {"ecosystem/governance": {"Enhanced Document Detection": "Kept upstream ✗"}}
        dashboard = DashboardFormatter().format(metrics, overrides)
        report = build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights(), overrides)
        row = _governance_rows(report)["Enhanced Document Detection"]
        assert row["overridden"] and row["recommendation"] is None

    def test_quick_fixes_come_first(self, orchestrator):
        metrics = _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})
        dashboard = DashboardFormatter().format(metrics, {})
        report = build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        kinds = [item["kind"] for item in report["improvements"]]
        assert kinds
        order = ["quick", "ongoing", "context"]
        assert kinds == sorted(kinds, key=order.index)

    def test_the_dashboard_gets_the_same_list(self, orchestrator):
        metrics = _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})
        dashboard = DashboardFormatter().format(metrics, {})
        report = build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        extras = dashboard_extras(report)
        assert "history" not in extras
        assert [i["label"] for i in extras["improvements"]] == [
            i["row"]["label"] for i in report["improvements"]]
        item = next(i for i in extras["improvements"] if i["label"] == "Enhanced Document Detection")
        assert (item["section"], item["path"], item["kind"]) == ("4.2.1", "ecosystem/governance", "quick")
        assert item["text"].startswith("Add at least two of CODE_OF_CONDUCT.md")
        assert f'id="{item["anchor"]}"' in render_html(report)

    def test_page_lists_advice_and_links_to_the_row(self, orchestrator):
        metrics = _metrics(sub_results={"governance": {"overall_score": {"max_score": 3}}})
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        assert "<h2>What to improve</h2>" in page
        assert 'href="#ecosystem-governance-enhanced-document-detection"' in page
        assert 'id="ecosystem-governance-enhanced-document-detection"' in page
        assert "<b>To improve:</b> Add at least two of CODE_OF_CONDUCT.md" in page
        assert '<a href="https://www.contributor-covenant.org/">How</a>' in page
        assert ('<a href="https://github.com/corsa-center/oss-documents#codes-of-conduct">'
                "Guides</a>") in page

    def test_no_section_when_everything_is_met(self, orchestrator):
        metrics = _metrics()
        dashboard = {"impact": {}, "ecosystem": {}, "quality": {}}
        page = render_package_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        assert "What to improve" not in page

    @pytest.mark.parametrize("value", [
        "N/A", "None", "Not measured: no lockfile", "Not measurable: 4 recent authors",
        "Not collected", "Unavailable this run",
    ])
    def test_rows_not_measured_get_no_advice(self, orchestrator, value):
        metrics = _metrics()
        dashboard = {"quality": {"supply_chain": {
            "title": "Software Supply Chain Integrity", "path": "quality/supply_chain",
            "number": "4.3.8",
            "data": (f"<p><strong>SBOM Detection:</strong> {value} ✗</p>\n"
                     "<p><strong>Build Provenance:</strong> No attestation found ✗</p>"),
        }}}
        report = build_report("owner/repo", dashboard, metrics, orchestrator._metric_weights())
        sec = next(s for d in report["dimensions"] for s in d["sections"] if s["number"] == "4.3.8")
        rows = {r["label"]: r for r in sec["rows"]}
        assert rows["SBOM Detection"]["mark"] == "✗"
        assert rows["SBOM Detection"]["recommendation"] is None
        assert rows["Build Provenance"]["recommendation"]["kind"] == "quick"
        assert [i["row"]["label"] for i in report["improvements"]] == ["Build Provenance"]
