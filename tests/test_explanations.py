"""config/explanations.yaml: how each dashboard row is measured. Every row
needs one, and every entry must name a row the code renders."""

import re
from pathlib import Path

from formatters.dashboard import SECTIONS, SECTIONS_BY_PATH, DashboardFormatter
from formatters.dashboard.explanations import explanation, load_explanations
from package_report import render_package_report
from tests.test_package_report import _metrics

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "\n".join(p.read_text() for d in ("formatters", "collectors") for p in (ROOT / d).rglob("*.py"))


def test_every_cass_sub_metric_has_one():
    missing = [(s.path, label) for s in SECTIONS for label in s.submetrics if not explanation(s.path, label)]
    assert not missing


def test_every_entry_names_a_row():
    unknown = []
    for path, rows in load_explanations().items():
        assert path in SECTIONS_BY_PATH, path
        for label, text in rows.items():
            assert text.strip(), (path, label)
            # A label a builder renders itself (4.1.1's Formal Citations)
            # appears in the code that renders it.
            if label not in SECTIONS_BY_PATH[path].submetrics and label not in SOURCE:
                unknown.append((path, label))
    assert not unknown


def _citation_metrics():
    """Metrics whose 4.1.1 renders every row it can: the section that names
    its rows itself rather than after the report's sub-metrics."""
    formal = {"raw_value": 170}
    return {"dimensions": {
        "impact": {"sub_results": {
            "score": 52.0,
            "sub_metrics": {"formal_citations": formal, "informal_mentions": {"raw_value": 12},
                            "doi_resolutions": {"raw_value": 40}},
            "software_heritage": {"status": "not_archived"}, "software_doi": {"status": "none"},
            "repo_stats": {"stars": 10, "forks": 3, "platform": "GitLab"}}},
        "ecosystem": {"sub_results": {"collaboration": {
            "registries": [{"name": "x", "ecosystem": "spack", "dependent_packages": 5, "dependent_repos": 1}],
            "package_downloads": {"total": 9, "by_registry": [
                {"name": "x", "ecosystem": "pypi", "downloads": 9, "period": "last-month"}]}}}},
        "quality": {"sub_results": {}}}}


def test_every_row_4_1_1_renders_has_one():
    section = DashboardFormatter().format(_citation_metrics(), {})["impact"]["citation_and_adoption"]
    labels = re.findall(r'<p(?! class)[^>]*><strong>(?!Score:)([^<]+):</strong>', section["data"])
    assert len(labels) == 10
    assert set(section["explanations"]) == set(labels)


def test_the_openssf_rows_4_2_1_renders_have_one():
    for label in ("OpenSSF Scorecard", "OpenSSF Best Practices Badge"):
        assert explanation("ecosystem/governance", label)


def test_forge_named_rows_share_one():
    path = "impact/citation_and_adoption"
    assert explanation(path, "GitHub Stars") == explanation(path, "GitLab Stars") == explanation(path, "Stars")


def test_folded_to_one_line():
    text = explanation("ecosystem/licensing", "Automated FAIR4RS Assessment")
    assert "\n" not in text and "  " not in text


def test_formatter_writes_them_for_rendered_rows_and_stubs():
    dashboard = DashboardFormatter().format(_metrics(), {"quality/performance": {"Scalability Assessment": "N/A"}})
    governance = dashboard["ecosystem"]["governance"]
    assert set(governance["explanations"]) <= {
        *SECTIONS_BY_PATH["ecosystem/governance"].submetrics, "OpenSSF Scorecard", "OpenSSF Best Practices Badge"}
    stub = dashboard["quality"]["performance"]
    assert set(stub["explanations"]) == set(SECTIONS_BY_PATH["quality/performance"].submetrics)
    empty = dashboard["impact"]["field_research"]
    assert empty["data"] is None
    assert set(empty["explanations"]) == set(SECTIONS_BY_PATH["impact/field_research"].submetrics)


def test_report_shows_them():
    metrics = _citation_metrics()
    dashboard = DashboardFormatter().format(metrics, {})
    page = render_package_report("owner/repo", dashboard, metrics,
                                 {"impact": 0.33, "ecosystem": 0.34, "quality": 0.33})
    assert "<b>How it's measured:</b> The larger of two counts" in page
