"""Collected text reaches the dashboard's HTML escaped (the dashboard sets
each section as innerHTML), and the report links only to http(s) URLs."""

from formatters.dashboard import DashboardFormatter
from package_report import _h, _segments

PAYLOAD = '<svg/onload=alert(1)>'


def _format(dims, overrides=None):
    return DashboardFormatter().format({"dimensions": dims}, overrides or {})


def _sections(result):
    return [section["data"] or "" for dim in ("impact", "ecosystem", "quality")
            for section in result[dim].values()]


def test_a_release_tag_name_is_escaped():
    # Git allows this tag name; it reached the SBOM row as markup.
    dims = {"quality": {"sub_results": {"supply_chain": {
        "sub_metrics": {"sbom_detection": {
            "label": "SBOM Detection", "passing": True,
            "value": f"Published with release v1{PAYLOAD}: sbom.spdx.json",
            "detail": ["https://example.invalid/sbom.spdx.json"],
        }},
        "overall_score": {"score": 1, "max_score": 1},
    }}}}
    html = "\n".join(_sections(_format(dims)))
    assert "v1&lt;svg/onload=alert(1)&gt;" in html
    assert "<svg" not in html


def test_a_file_path_cannot_break_out_of_its_link():
    path = f'docs/x/CONTRIBUTING"><img src=x onerror=alert(1)>.md'
    dims = {"ecosystem": {"sub_results": {"governance": {
        "contributing_guidelines": {"exists": True, "file_path": path,
                                    "url": f"https://github.com/o/r/blob/main/{path}"},
        "overall_score": {"score": 1, "max_score": 3},
    }}}}
    html = "\n".join(_sections(_format(dims)))
    assert "<img" not in html
    assert '&quot;&gt;&lt;img src=x onerror=alert(1)&gt;.md">' in html


def test_dict_keys_are_escaped():
    dims = {"quality": {"sub_results": {"supply_chain": {
        "sub_metrics": {"sbom_detection": {"label": f"SBOM{PAYLOAD}", "passing": False, "value": "x"}},
        "overall_score": {"score": 0, "max_score": 1},
    }}}}
    assert "<svg" not in "\n".join(_sections(_format(dims)))


def test_overrides_are_escaped_and_still_applied():
    overrides = {"quality/performance": {"Scalability Assessment": f"N/A {PAYLOAD}"},
                 "quality/supply_chain": {"SBOM Detection": f"Handled upstream {PAYLOAD}"}}
    dims = {"quality": {"sub_results": {"supply_chain": {
        "sub_metrics": {"sbom_detection": {"label": "SBOM Detection", "passing": False, "value": "No SBOM found"}},
        "overall_score": {"score": 0, "max_score": 1},
    }}}}
    result = _format(dims, overrides)
    stub = result["quality"]["performance"]["data"]
    applied = result["quality"]["supply_chain"]["data"]
    assert "<strong>Scalability Assessment:</strong> N/A &lt;svg/onload=alert(1)&gt;" in stub
    assert "<strong>SBOM Detection:</strong> Handled upstream &lt;svg/onload=alert(1)&gt;" in applied
    assert "No SBOM found" not in applied


def test_the_raw_results_are_not_changed():
    value = f"Published with release v1{PAYLOAD}: sbom.spdx.json"
    dims = {"quality": {"sub_results": {"supply_chain": {
        "sub_metrics": {"sbom_detection": {"label": "SBOM Detection", "passing": True, "value": value}},
    }}}}
    _format(dims)
    assert dims["quality"]["sub_results"]["supply_chain"]["sub_metrics"]["sbom_detection"]["value"] == value


def test_the_report_links_only_to_web_urls():
    fragment = ('<a href="javascript:alert(1)">x</a> <a href="data:text/html,hi">y</a> '
                '<a href="https://github.com/o/r">z</a>')
    out = _h(_segments(fragment))
    assert "javascript:" not in out and "data:" not in out
    assert out == 'x y <a href="https://github.com/o/r">z</a>'
