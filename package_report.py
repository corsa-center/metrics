"""Per-package, human-readable report of how each metric was calculated.

The dashboard shows each CASS section as a block of rows; this renders the
same rows for one package as a single standalone HTML page (issue #80), and
adds what the dashboard leaves implicit:

  - the threshold each row was judged against, next to the row
  - which rows show text set by configuration rather than a measurement
  - how the dimension and overall scores were computed, and from what
  - what each row found and where it looked, for collectors that record
    it (issue #99), and a link to how each section is measured
  - what a maintainer can do about each row that isn't met
    (config/recommendations.yaml)
  - the package's scores over time, when earlier days' results are at
    hand (tools/score_history.py)

Rows, values and marks are built from the dashboard's own per-section
HTML, not from the raw collector output, so the report can never say
something different from what the dashboard shows. Evidence is the one
exception: it is supplementary, never a verdict, and comes from the
"evidence" a collector puts beside a sub-score. The dashboard HTML is
parsed back to plain text and everything is re-escaped here, so nothing
collected (commit messages, file names, README text) is ever emitted as
markup.
"""

import html
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from collectors.common import _THRESHOLDS_PATH, get_section_thresholds
from formatters.dashboard import SECTIONS
from formatters.dashboard.common import REPORTED_CLASS
from formatters.dashboard.explanations import explanation

DIMENSIONS = [
    ("impact", "Impact"),
    ("ecosystem", "Ecosystem"),
    ("quality", "Quality"),
]

# Sub-collector keys (dimension score components, and config `collectors:`
# keys) as readers know them: the CASS section each one feeds.
COLLECTOR_LABELS = {
    "governance": "Governance documents (4.2.1)",
    "community_health": "Governance documents (4.2.1)",
    "chaoss_activity": "CHAOSS health score (4.2.1)",
    "openssf_scorecard": "OpenSSF Scorecard (4.2.1)",
    "licensing": "Licensing (4.2.2)",
    "fair_licensing": "FAIR licensing (4.2.2)",
    "maintenance": "Active maintenance (4.2.3)",
    "active_maintenance": "Active maintenance (4.2.3)",
    "engagement": "Engagement (4.2.4)",
    "outreach": "Outreach (4.2.5)",
    "welcomeness": "Welcomeness (4.2.6)",
    "collaboration": "Collaboration (4.2.7)",
    "funding": "Financial sustainability (4.2.8)",
    "openssf_badge": "OpenSSF Best Practices badge (4.3.2)",
    "reliability": "Reliability (4.3.1)",
    "static_analysis": "Static analysis (4.3.1)",
    "test_coverage": "Test coverage (4.3.1)",
    "ci_cd": "CI/CD (4.3.2)",
    "dev_tooling": "Development tooling (4.3.2)",
    "reproducibility": "Reproducibility (4.3.3)",
    "usability": "Usability (4.3.4)",
    "accessibility": "Accessibility (4.3.5)",
    "deployment_environments": "Deployment environments (4.3.5)",
    "maintainability": "Maintainability (4.3.6)",
    "supply_chain": "Supply chain integrity (4.3.8)",
}

# Where each section's method is written down: what is checked, where, and
# what passes. Section headings there are "### 4.2.8 Financial Sustainability".
METRICS_CATALOG = Path(__file__).parent / "docs" / "METRICS_CATALOG.md"
METRICS_CATALOG_URL = "https://github.com/corsa-center/metrics/blob/main/docs/METRICS_CATALOG.md"
REPOSITORY_URL = "https://github.com/corsa-center/metrics"
# The score history's series, in the chart's fixed colour order.
HISTORY_SERIES = (("overall", "Overall"), ("impact", "Impact"),
                  ("ecosystem", "Ecosystem"), ("quality", "Quality"))
# Metrics nothing collects yet (as opposed to one with no data this run), by path.
_UNIMPLEMENTED_SECTIONS = {sec.path for sec in SECTIONS if sec.build is None}

RECOMMENDATIONS = Path(__file__).parent / "config" / "recommendations.yaml"
# Order of the report's "What to improve" groups, and their headings.
RECOMMENDATION_KINDS = {
    "quick": "Quick fixes: a file to add or a setting to change",
    "ongoing": "Practices that take longer to show",
    "context": "Mostly circumstance, for information",
}

_CATALOG_HEADING = re.compile(r"^### (\d+\.\d+\.\d+) (.+?)\s*$", re.M)

# Rows whose dashboard label differs from their thresholds.yaml key.
THRESHOLD_ROW_ALIASES = {
    ("ecosystem/governance", "OpenSSF Badge Integration"): "OpenSSF Scorecard",
}

# Rows are usually one <p> per line, but some builders put a row and its
# detail on the same line, so paragraphs are matched rather than lines.
_PARAGRAPH = re.compile(r'<p(?: class="([^"]*)")?[^>]*>(.*?)</p>', re.S)
# What the dashboard appends to a project-reported row; the report says it
# with the row's badge instead.
_REPORTED_NOTE = "(reported by the project)"
_LABEL = re.compile(r'\s*<strong>([^<]+):</strong>\s*(.*)', re.S)
_LINK = re.compile(r'<a href="([^"]*)">(.*?)</a>', re.S)
_TAG = re.compile(r'<[^>]+>')
_MARKS = ("✓", "✗")
# Values that say a row wasn't measured, rather than giving a measurement.
_NOT_MEASURED = ("Unavailable", "Not yet implemented", "Not applicable", "Not measurable",
                 "Not measured", "Not collected", "N/A")

# Text with links: a list of (text, url-or-None) segments.
Segments = List[Tuple[str, Optional[str]]]


def _segments(fragment: str) -> Segments:
    """One dashboard HTML fragment as plain-text segments, links kept."""
    out: Segments = []
    pos = 0
    for m in _LINK.finditer(fragment):
        out.append((html.unescape(_TAG.sub("", fragment[pos:m.start()])), None))
        out.append((html.unescape(_TAG.sub("", m.group(2))), m.group(1) or None))
        pos = m.end()
    out.append((html.unescape(_TAG.sub("", fragment[pos:])), None))
    return [(text, url) for text, url in out if text]


def _strip_mark(segs: Segments) -> Tuple[Segments, Optional[str]]:
    """Split a trailing ✓/✗ off a row's value."""
    if segs:
        text, url = segs[-1]
        stripped = text.rstrip()
        if url is None and stripped.endswith(_MARKS):
            rest = stripped[:-1].rstrip()
            return (segs[:-1] + ([(rest, None)] if rest else [])), stripped[-1]
    return segs, None


def parse_section(section_html: Optional[str]) -> Tuple[List[Dict], Optional[str]]:
    """A section's dashboard HTML as rows, plus its "Score:" value if any.

    Each row: {label, value (segments), mark ("✓", "✗" or None), details
    (list of segments), reported}. A paragraph with no bold label is kept as
    a row with label None. A project-reported row (from the package
    config's `indicators`) is never marked, whatever its text says.
    """
    rows: List[Dict] = []
    score = None
    for css_class, body in _PARAGRAPH.findall(section_html or ""):
        if css_class == "sub-detail":
            if rows:
                rows[-1]["details"].append(_segments(body))
            continue
        reported = css_class == REPORTED_CLASS
        labelled = _LABEL.match(body)
        label = html.unescape(labelled.group(1)).strip() if labelled else None
        segments = _segments(labelled.group(2) if labelled else body)
        if reported:
            # The note is its own segment after a source link, or the end of
            # the value's text when there is no link.
            if segments and segments[-1][1] is None and segments[-1][0].rstrip().endswith(_REPORTED_NOTE):
                text = segments[-1][0].rstrip()[:-len(_REPORTED_NOTE)]
                segments = segments[:-1] + ([(text, None)] if text.strip() else [])
            if segments and segments[-1][1] is None:
                segments[-1] = (segments[-1][0].rstrip(), None)
            value, mark = segments, None
        else:
            value, mark = _strip_mark(segments)
        if label == "Score":
            score = "".join(text for text, _ in value).strip()
            continue
        rows.append({"label": label, "value": value, "mark": mark, "details": [], "reported": reported})
    return rows, score


def threshold_descriptions(path=_THRESHOLDS_PATH) -> Dict[tuple, str]:
    """Inline comments from config/thresholds.yaml, keyed (path, label[, param]).

    The comment beside a value is the only place its meaning is written
    down ("of 4 FAIR principles satisfied, minimum"), so the report reuses
    it instead of restating it. A comment-only line indented past its entry
    continues that entry's comment; block comments above a key are design
    rationale, not a description, and are skipped.
    """
    descriptions: Dict[tuple, str] = {}
    section = label = None
    last_key = None
    last_indent = -1
    for line in path.read_text().splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if not stripped:
            last_key = None
            continue
        if stripped.startswith("#"):
            if last_key is not None and indent > last_indent:
                descriptions[last_key] += " " + stripped.lstrip("#").strip()
            else:
                last_key = None
            continue
        if stripped.startswith("- "):
            last_key = None
            continue
        key, _, rest = stripped.partition(":")
        key = key.strip().strip('"')
        comment = rest.partition("#")[2].strip() if "#" in rest else ""
        if indent == 0:
            section, label, full_key = key, None, None
        elif indent == 2:
            label, full_key = key, (section, key)
        else:
            full_key = (section, label, key)
        last_key = None
        if full_key and comment:
            descriptions[full_key] = comment
            last_key, last_indent = full_key, indent
    return descriptions


def methodology_links(path: Path = METRICS_CATALOG) -> Dict[str, str]:
    """Section number -> URL of its heading in METRICS_CATALOG.md.

    Anchors follow GitHub's rule: lowercase, drop punctuation other than
    hyphens and spaces, spaces to hyphens. A missing file yields no links.
    """
    try:
        text = path.read_text()
    except OSError:
        return {}
    links: Dict[str, str] = {}
    for number, title in _CATALOG_HEADING.findall(text):
        anchor = re.sub(r"[^\w\- ]", "", f"{number} {title}".lower()).replace(" ", "-")
        links.setdefault(number, f"{METRICS_CATALOG_URL}#{anchor}")
    return links


def load_recommendations(path: Path = RECOMMENDATIONS) -> Dict[Tuple[str, str], Dict]:
    """(metric path, row label) -> {kind, text, url, guides} from
    config/recommendations.yaml. A missing file yields none."""
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except OSError:
        return {}
    recommendations: Dict[Tuple[str, str], Dict] = {}
    for metric_path, rows in data.items():
        for label, entry in (rows or {}).items():
            if entry.get("kind") not in RECOMMENDATION_KINDS:
                raise ValueError(f"{path}: {metric_path} / {label}: unknown kind {entry.get('kind')!r}")
            recommendations[(metric_path, label)] = {
                "kind": entry["kind"],
                "text": " ".join(str(entry["text"]).split()),
                "url": entry.get("url"),
                "guides": entry.get("guides"),
            }
    return recommendations


def _score_fraction(score: Optional[str]) -> float:
    """A section's "X/Y" score as a fraction; 1.0 when it isn't one."""
    m = re.match(r"\s*(\d+)\s*/\s*(\d+)", score or "")
    return int(m.group(1)) / int(m.group(2)) if m and int(m.group(2)) else 1.0


def improvements(dimensions: List[Dict]) -> List[Dict]:
    """Every row not met that has a recommendation, grouped by kind (quick
    fixes first), and within a kind the sections meeting the fewest of
    their rows first."""
    items = []
    for dim in dimensions:
        for sec in dim["sections"]:
            for row in sec["rows"]:
                if row.get("recommendation"):
                    items.append({
                        "section": sec,
                        "row": row,
                        "kind": row["recommendation"]["kind"],
                        "fraction": _score_fraction(sec["score"]),
                    })
    kinds = list(RECOMMENDATION_KINDS)
    # sorted() is stable, so rows keep the report's order within a section.
    return sorted(items, key=lambda i: (kinds.index(i["kind"]), i["fraction"]))


def evidence_index(sub_results: Any) -> Dict[str, Dict]:
    """Row label -> the evidence a collector recorded for it.

    Collectors put an "evidence" dict beside a row's "label": on a
    sub-score (collectors/ecosystem/funding.py), or for rows the
    dashboard formatter builds itself, in a "row_evidence" block
    (collectors/ecosystem/community_health.py). These sit at different
    depths in different collectors, so every dict is searched. Labels are
    unique within a dimension, which is the scope this is called on.
    """
    index: Dict[str, Dict] = {}
    stack = [sub_results]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if (isinstance(node.get("evidence"), dict) and isinstance(node.get("label"), str)
                and "section" not in node):
            index.setdefault(node["label"], node["evidence"])
        stack.extend(v for v in node.values() if isinstance(v, dict))
    return index


def sectioned_evidence(dims: Dict) -> Dict[Tuple[str, str], Dict]:
    """(metric path, row label) -> evidence, for rows a collector in one
    dimension supplies to a section of another (collaboration's
    Installation Success Tracking, rendered in quality/usability). Such an entry names
    its metric path as "section" beside its "label", and is matched in every dimension.
    """
    index: Dict[Tuple[str, str], Dict] = {}
    stack = [dim.get("sub_results") for dim in dims.values() if isinstance(dim, dict)]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if (isinstance(node.get("evidence"), dict) and isinstance(node.get("label"), str)
                and isinstance(node.get("section"), str)):
            index.setdefault((node["section"], node["label"]), node["evidence"])
        stack.extend(v for v in node.values() if isinstance(v, dict))
    return index


def _uncovered_details(row: Dict) -> List[Segments]:
    """The row's dashboard detail lines, less any its evidence already says.

    The dashboard's detail line ("CITATION.cff", "Installation, Usage,
    Support") is often a terser form of the evidence beneath it, and the
    report showed both. A line is dropped only when every comma-separated
    part of it appears in the row's "Found" lines; one the evidence covers
    only in part ("GitHub Discussions, Wiki, Forum" with only Forum found)
    is kept.
    """
    found = _applicable((row.get("evidence") or {}).get("found"), row.get("mark") == "✓")
    if not found:
        return row["details"]
    covered = " ".join(
        str(item.get(k) or "") for item in found for k in ("text", "path", "quote")
    ).casefold()

    def redundant(detail: Segments) -> bool:
        parts = [p.strip() for p in "".join(t for t, _ in detail).split(",")]
        return all(p and p.casefold() in covered for p in parts)

    return [d for d in row["details"] if not redundant(d)]


def _fmt_value(value: Any) -> str:
    if isinstance(value, list):
        return " or ".join(str(v) for v in value)
    return str(value)


def section_thresholds(path: str, descriptions: Dict[tuple, str]) -> Dict[str, List[str]]:
    """Row label -> the thresholds it was judged against, as text lines.

    Values are the effective ones (config overrides applied); keys are the
    label the row carries on the dashboard.
    """
    result: Dict[str, List[str]] = {}
    for label, value in get_section_thresholds(path).items():
        row_label = THRESHOLD_ROW_ALIASES.get((path, label), label)
        if isinstance(value, dict):
            lines = []
            for param, param_value in value.items():
                desc = descriptions.get((path, label, param))
                lines.append(
                    f"{param.replace('_', ' ')} = {_fmt_value(param_value)}"
                    + (f" — {desc}" if desc else "")
                )
        else:
            desc = descriptions.get((path, label))
            lines = [_fmt_value(value) + (f" — {desc}" if desc else "")]
        result[row_label] = lines
    return result


def _no_threshold(row: Dict) -> bool:
    """Whether a row is a measurement with nothing to judge it against
    (4.1.1's stars, downloads, Citation Score): it has a value, no ✓/✗, no
    threshold, and wasn't set by package configuration. Other rows without
    a mark weren't judged -- unavailable, not applicable, or too little
    data for a threshold they do have."""
    if row["mark"] or row["thresholds"] or row.get("overridden") or row.get("reported"):
        return False
    value = _value_text(row)
    return bool(value) and not _not_measured(value)


def _value_text(row: Dict) -> str:
    return "".join(text for text, _ in row["value"]).strip()


def _not_measured(value: str) -> bool:
    """Whether a row's value says it wasn't measured. A value of None,
    printed as is, is a collector that returned nothing."""
    return value.startswith(_NOT_MEASURED) or value == "None"


def _fmt_time(iso: Optional[str]) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return iso or "unknown"


def _fmt_num(value: Any) -> str:
    return f"{value:.0f}" if isinstance(value, (int, float)) else "–"


def _collector_label(key: str) -> str:
    return COLLECTOR_LABELS.get(key, key.replace("_", " ").capitalize())


def build_report(
    package: str,
    dashboard: Dict,
    metrics: Dict,
    weights: Dict[str, float],
    overrides: Optional[Dict[str, Dict[str, str]]] = None,
    history: Optional[List[Dict]] = None,
) -> Dict:
    """The report's content, independent of how it is rendered.

    history is the package's daily snapshots, oldest first
    (tools/score_history.py), or None when earlier days aren't at hand.
    """
    overrides = overrides or {}
    dims = metrics.get("dimensions", {})
    descriptions = threshold_descriptions()
    methodology = methodology_links()
    recommendations = load_recommendations()
    cross_section = sectioned_evidence(dims)

    dimensions = []
    for key, name in DIMENSIONS:
        dim = dims.get(key, {})
        placeholder = dim.get("metadata", {}).get("status") == "placeholder"
        evidence = evidence_index(dim.get("sub_results"))
        sections = []
        for metric, section in dashboard.get(key, {}).items():
            path = section.get("path") or f"{key}/{metric}"
            # The CASS report section, for display and the methodology
            # link; None for a metric that isn't in the report.
            number = section.get("number")
            rows, score = parse_section(section.get("data"))
            thresholds = section_thresholds(path, descriptions)
            overridden = overrides.get(path, {})
            for row in rows:
                row["explanation"] = (explanation(path, row["label"])
                                      if row["label"] and not row["reported"] else None)
                row["thresholds"] = [] if row["reported"] else thresholds.pop(row["label"], [])
                row["overridden"] = row["label"] in overridden and not row["reported"]
                # Config-set text wasn't measured, so nothing backs it.
                row["evidence"] = None if row["overridden"] or row["reported"] else (
                    cross_section.get((path, row["label"])) or evidence.get(row["label"]))
                row["details"] = _uncovered_details(row)
                row["no_threshold"] = _no_threshold(row)
                # Config-set text can carry a ✗, but there's nothing to fix;
                # nor is there when the row says it wasn't measured.
                row["recommendation"] = (
                    recommendations.get((path, row["label"]))
                    if row["mark"] == "✗" and not row["overridden"]
                    and not _not_measured(_value_text(row)) else None)
            sections.append({
                "path": path,
                "number": number,
                "title": section.get("title", ""),
                "collected": bool(section.get("data")),
                "implemented": path not in _UNIMPLEMENTED_SECTIONS,
                "score": score,
                "methodology": methodology.get(number) if number else None,
                "rows": rows,
                # Thresholds for rows this package's section didn't render.
                "other_thresholds": thresholds,
            })
        dimensions.append({
            "key": key,
            "name": name,
            "score": dim.get("score"),
            "weight": weights.get(key, 0),
            "placeholder": placeholder,
            "components": dim.get("score_components", {}),
            "sections": sections,
        })

    exclusions = dashboard.get("config_exclusions", {})
    return {
        "package": package,
        "collected": _fmt_time(metrics.get("last_updated")),
        "overall": metrics.get("overall_score"),
        "dimensions": dimensions,
        "improvements": improvements(dimensions),
        "history": history,
        "excluded": sorted({
            _collector_label(k) for keys in exclusions.values() for k in keys
        }),
    }


# --------------------------------------------------------------------------- #
# HTML                                                                        #
# --------------------------------------------------------------------------- #

_CSS = """
:root { --fg:#1f2328; --muted:#59636e; --bg:#fff; --line:#d1d9e0; --pass:#1a7f37;
        --fail:#cf222e; --note:#9a6700; --chip:#f6f8fa; --link:#0969da;
        --s1:#257de0; --s2:#f47230; --s3:#00b894; --s4:#f2a600; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#e6edf3; --muted:#9198a1; --bg:#0d1117; --line:#3d444d; --pass:#3fb950;
          --fail:#f85149; --note:#d29922; --chip:#151b23; --link:#4493f8;
          --s1:#338ced; --s2:#e76624; --s3:#00a888; --s4:#d28e05; }
}
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; }
main { max-width: 60rem; margin: 0 auto; padding: 1.5rem 1rem 4rem; }
a { color: var(--link); overflow-wrap: anywhere; }
h1 { font-size: 1.6rem; margin: 0 0 .25rem; }
h2 { font-size: 1.3rem; margin: 2.5rem 0 .5rem; padding-bottom: .3rem; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.05rem; margin: 1.75rem 0 .5rem; display:flex; gap:.75rem; align-items:baseline; flex-wrap:wrap; }
.meta, .muted { color: var(--muted); }
.box { border: 1px solid var(--line); border-radius: 6px; padding: .75rem 1rem; margin: 1rem 0; background: var(--chip); }
.box p { margin: .25rem 0; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: .3rem .5rem; border-bottom: 1px solid var(--line); vertical-align: top; }
td.num, th.num { text-align: right; white-space: nowrap; }
.score { font-size: .85rem; font-weight: 600; color: var(--muted); white-space: nowrap; }
ul.rows { list-style: none; padding: 0; margin: 0; }
ul.rows > li { display: grid; grid-template-columns: 5.5rem 1fr; gap: .5rem;
               padding: .45rem 0; border-bottom: 1px solid var(--line); }
.mark { font-size: .8rem; font-weight: 600; padding-top: .15rem; }
.pass { color: var(--pass); } .fail { color: var(--fail); } .unscored { color: var(--muted); }
.detail, .evidence, .threshold, .override, .explain { margin: .15rem 0 0; font-size: .9rem; }
.explain { color: var(--muted); }
.explain b { color: var(--fg); font-weight: 600; }
.detail, .evidence { color: var(--muted); }
.evidence b { color: var(--fg); font-weight: 600; }
h3 .how { font-size: .85rem; font-weight: 400; }
.threshold { color: var(--muted); }
.threshold b { color: var(--fg); font-weight: 600; }
.override { color: var(--note); }
.advice { margin: .15rem 0 0; font-size: .9rem; }
ul.improve { padding-left: 1.25rem; }
ul.improve li { margin: .35rem 0; }
.trend { width: 100%; height: auto; display: block; margin: .5rem 0; }
.trend text { fill: var(--muted); font-size: 11px; }
.trend text.end { fill: var(--fg); font-size: 12px; }
.trend .grid { stroke: var(--line); stroke-width: 1; }
.trend .series { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.trend .hit rect { fill: transparent; }
.trend .hit line { stroke: var(--muted); stroke-width: 1; opacity: 0; }
.trend .hit:hover line { opacity: 1; }
.legend { display: flex; gap: 1rem; flex-wrap: wrap; font-size: .9rem; margin: .5rem 0 0; }
.legend span::before { content: ""; display: inline-block; width: 14px; height: 2px;
                       margin: 0 .35rem .25rem 0; background: var(--key); }
td.up { color: var(--pass); } td.down { color: var(--fail); }
details { margin: .75rem 0; }
nav ol { columns: 2 16rem; padding-left: 1.25rem; margin: .5rem 0; }
@media (max-width: 40rem) { ul.rows > li { grid-template-columns: 1fr; gap: 0; } }
"""


def _h(segs: Segments) -> str:
    """Segments as HTML. Only http(s) URLs become links, so no collected
    link can carry a javascript: or data: URL."""
    return "".join(
        f'<a href="{html.escape(url)}">{html.escape(text)}</a>' if _is_web_url(url) else html.escape(text)
        for text, url in segs
    )


def _anchor(path: str) -> str:
    """A metric's id in the report: its path with "/" as "-"
    (ecosystem/licensing -> #ecosystem-licensing)."""
    return path.replace("/", "-")


def _row_anchor(path: str, label: str) -> str:
    """A row's id in the report: its metric's anchor and its label, slugged
    (#quality-reliability-enhanced-security-analysis)."""
    return f"{_anchor(path)}-" + re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def _heading(sec: Dict) -> str:
    """A metric's title, after its CASS report section number if it has one."""
    return f'{sec["number"]} {sec["title"]}' if sec.get("number") else sec["title"]


def render_html(report: Dict) -> str:
    esc = html.escape
    out = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(report['package'])} — Metrics Report</title>",
        f"<style>{_CSS}</style></head><body><main>",
        f"<h1>Sustainability metrics report: {esc(report['package'])}</h1>",
        f'<p class="meta">Collected {esc(report["collected"])}</p>',
        '<div class="box">',
        "<p><b>How to read this report.</b> Each row is one sub-metric from the CASS "
        "Sustainability Metrics Report, exactly as the dashboard shows it. "
        '<span class="pass">✓ met</span> and <span class="fail">✗ not met</span> compare '
        "the measured value with the threshold listed under it. "
        '<span class="unscored">∞</span> rows are measurements with no threshold, reported '
        "for information. "
        '<span class="unscored">Not scored</span> rows were reported but not judged — not '
        "yet implemented, unavailable this run, not applicable, or too little data. Neither "
        "counts toward the section score, which is ✓ rows out of ✓ and ✗ rows. "
        '<span class="unscored">Project-reported</span> rows are indicators the project '
        "added itself, such as a scaling study or a list of users, with a link to its "
        "source; they are shown, not scored. Grey lines under a row are "
        "the evidence it was based on; where a collector records it, they also say "
        "what was <b>found</b> and where, and <b>where it looked</b>. Each section's "
        "<i>How this is measured</i> link explains what is checked and what passes.</p>",
        "</div>",
    ]

    # Scores and how they combine.
    out.append("<h2>Scores</h2>")
    out.append(
        "<p>A dimension score is the average of the percentage each of its collectors "
        "reports, not a count of the ✓ rows below. The overall score is the weighted "
        "sum of the three dimension scores.</p>"
    )
    out.append('<table><thead><tr><th>Dimension</th><th class="num">Score</th>'
               '<th class="num">Weight</th><th>Averaged over</th></tr></thead><tbody>')
    for dim in report["dimensions"]:
        if dim["placeholder"]:
            score, basis = "0", "Not yet measured — counted as 0 in the overall score"
        else:
            score = _fmt_num(dim["score"])
            basis = "; ".join(
                f"{esc(_collector_label(k))} {_fmt_num(v)}" for k, v in dim["components"].items()
            ) or "No collector returned a score"
        out.append(
            f'<tr><td>{esc(dim["name"])}</td><td class="num">{score}</td>'
            f'<td class="num">{dim["weight"]:.2f}</td><td>{basis}</td></tr>'
        )
    out.append(
        f'<tr><td><b>Overall</b></td><td class="num"><b>{_fmt_num(report["overall"])}</b></td>'
        "<td></td><td></td></tr></tbody></table>"
    )
    if report["excluded"]:
        out.append(
            '<p class="override">Turned off by this package\'s configuration, so not '
            "collected: " + esc(", ".join(report["excluded"])) + "</p>"
        )

    out.extend(_render_improvements(report.get("improvements") or []))
    out.extend(_render_history(report))

    # Contents.
    out.append("<nav><h2>Sections</h2><ol>")
    for dim in report["dimensions"]:
        for sec in dim["sections"]:
            score = f' <span class="muted">({esc(sec["score"])})</span>' if sec["score"] else ""
            out.append(
                f'<li><a href="#{_anchor(sec["path"])}">{esc(_heading(sec))}</a>{score}</li>'
            )
    out.append("</ol></nav>")

    for dim in report["dimensions"]:
        out.append(f'<h2>{esc(dim["name"])} dimension</h2>')
        for sec in dim["sections"]:
            score = f'<span class="score">Score {esc(sec["score"])}</span>' if sec["score"] else ""
            how = (f'<a class="how" href="{esc(sec["methodology"])}">How this is measured</a>'
                   if sec["methodology"] else "")
            out.append(
                f'<h3 id="{_anchor(sec["path"])}">{esc(_heading(sec))}{score}{how}</h3>'
            )
            if not sec["collected"]:
                out.append('<p class="muted">Unavailable this run.</p>' if sec.get("implemented", True)
                           else '<p class="muted">Not yet implemented.</p>')
            else:
                out.append('<ul class="rows">')
                for row in sec["rows"]:
                    out.append(_render_row(row, sec["path"]))
                out.append("</ul>")
            if sec["other_thresholds"]:
                out.append('<p class="threshold">Other thresholds in this section, for '
                           "rows not shown above:</p>")
                for label, lines in sec["other_thresholds"].items():
                    out.append(
                        f'<p class="threshold"><b>{esc(label)}:</b> {esc("; ".join(lines))}</p>'
                    )
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"


def _advice(rec: Dict) -> str:
    """A recommendation's text, and its links when it has them."""
    links = [(rec.get(key), text) for key, text in (("url", "How"), ("guides", "Guides"))]
    more = "".join(f' <a href="{html.escape(url)}">{text}</a>'
                   for url, text in links if _is_web_url(url))
    return html.escape(rec["text"]) + more


def _render_improvements(items: List[Dict]) -> List[str]:
    """The "What to improve" section: each row not met, with its advice."""
    if not items:
        return []
    esc = html.escape
    out = [
        "<h2>What to improve</h2>",
        "<p>Rows below their threshold, with what would meet it. Each links to the row "
        "and its evidence further down. Within each group, the sections meeting the "
        "fewest of their rows come first.</p>",
    ]
    kind = None
    for item in items:
        if item["kind"] != kind:
            if kind is not None:
                out.append("</ul>")
            kind = item["kind"]
            out.append(f"<h3>{esc(RECOMMENDATION_KINDS[kind])}</h3>")
            out.append('<ul class="improve">')
        sec, row = item["section"], item["row"]
        out.append(
            f'<li><a href="#{_row_anchor(sec["path"], row["label"])}">'
            f'{esc(row["label"])}</a> <span class="muted">({esc(_heading(sec))})</span>: '
            f'{_advice(row["recommendation"])}</li>'
        )
    out.append("</ul>")
    return out


def _render_row(row: Dict, path: str = "") -> str:
    esc = html.escape
    mark = row["mark"]
    if mark == "✓":
        badge = '<span class="mark pass">✓ met</span>'
    elif mark == "✗":
        badge = '<span class="mark fail">✗ not met</span>'
    elif row.get("reported"):
        badge = ('<span class="mark unscored" title="Reported by the project in its package '
                 'configuration; not measured, and not scored">Project-reported</span>')
    elif row.get("no_threshold"):
        badge = ('<span class="mark unscored" title="No threshold: reported for information, '
                 'not judged">∞</span>')
    else:
        badge = '<span class="mark unscored">Not scored</span>'
    label = f'<b>{esc(row["label"])}:</b> ' if row["label"] else ""
    anchor = f' id="{_row_anchor(path, row["label"])}"' if path and row["label"] else ""
    parts = [f"<li{anchor}>{badge}<div>{label}{_h(row['value'])}"]
    if row["overridden"]:
        parts.append(
            '<div class="override">Text set by package configuration, not measured.</div>'
        )
    if row.get("reported"):
        parts.append(
            '<div class="override">Reported by the project in its package configuration; '
            "the framework hasn't measured or checked it.</div>"
        )
    for detail in row["details"]:
        parts.append(f'<div class="detail">{_h(detail)}</div>')
    if row.get("explanation"):
        parts.append(f'<div class="explain"><b>How it\'s measured:</b> {esc(row["explanation"])}</div>')
    parts.extend(_render_evidence(row.get("evidence") or {}, met=row["mark"] == "✓"))
    for i, line in enumerate(row["thresholds"]):
        prefix = "<b>Threshold:</b> " if i == 0 else ""
        parts.append(f'<div class="threshold">{prefix}{esc(line)}</div>')
    if row.get("recommendation"):
        parts.append(f'<div class="advice"><b>To improve:</b> {_advice(row["recommendation"])}</div>')
    parts.append("</div></li>")
    return "".join(parts)


def _path_link(item: Dict) -> str:
    path, url = item.get("path") or "", item.get("url")
    return _h([(path, url if _is_web_url(url) else None)])


def _is_web_url(url: Any) -> bool:
    return isinstance(url, str) and url.startswith(("https://", "http://"))


def _applicable(items: Optional[List[Dict]], met: bool) -> List[Dict]:
    """Evidence items to show: an item marked "unless_met" explains a
    shortfall the row may have made up some other way, so it is dropped
    from a ✓ row."""
    return [item for item in items or [] if not (met and item.get("unless_met"))]


def _render_evidence(evidence: Dict, met: bool = False) -> List[str]:
    """A row's evidence as lines: each thing found and where, each thing
    looked for and not found, then each place looked. Every value is collected text, so all of it is escaped."""
    esc = html.escape
    lines = []
    for item in _applicable(evidence.get("found"), met):
        text = esc(item.get("text") or "")
        where = _path_link(item) if item.get("path") else ""
        if text and where:
            body = f"{text} in {where}"
        else:
            body = text or where
        if item.get("quote"):
            body += f": “{esc(item['quote'])}”"
        lines.append(f'<div class="evidence"><b>Found:</b> {body}</div>')
    for item in _applicable(evidence.get("missing"), met):
        lines.append(f'<div class="evidence"><b>Not found:</b> {esc(item.get("text") or "")}</div>')
    for item in _applicable(evidence.get("notes"), met):
        lines.append(f'<div class="evidence">{esc(item.get("text") or "")}</div>')
    for item in _applicable(evidence.get("searched"), met):
        paths = ", ".join(_path_link(p) for p in item.get("paths") or [] if p.get("path"))
        lines.append(
            f'<div class="evidence"><b>{esc(item.get("text") or "Searched")}:</b> '
            f'{paths or "none present"}</div>'
        )
    return lines


def _num(value: Any) -> Optional[float]:
    return value if isinstance(value, (int, float)) else None


def _change_cell(first: Optional[float], last: Optional[float]) -> str:
    if first is None or last is None:
        return '<td class="num">–</td>'
    delta = round(last - first)
    cls = " up" if delta > 0 else " down" if delta < 0 else ""
    return f'<td class="num{cls}">{delta:+d}</td>' if delta else '<td class="num">0</td>'


def _short(version: Optional[str]) -> str:
    return version[:7] if version else "not recorded"


def _trend_svg(points: List[Dict]) -> str:
    """Overall and dimension scores, 0–100, against date: one 2px line per
    series, named at its end; hovering a day shows that day's values."""
    width, height = 720, 220
    left, right, top, bottom = 34, 116, 10, 26
    plot_w, plot_h = width - left - right, height - top - bottom
    days = [date.fromisoformat(p["date"]) for p in points]
    span = max((days[-1] - days[0]).days, 1)

    def x(day: date) -> float:
        return left + plot_w * (day - days[0]).days / span

    def y(value: float) -> float:
        return top + plot_h * (1 - max(0.0, min(100.0, value)) / 100)

    esc = html.escape
    out = [f'<svg class="trend" viewBox="0 0 {width} {height}" role="img" '
           'aria-label="Overall and dimension scores over time; the table below has the values">']
    for tick in (0, 25, 50, 75, 100):
        out.append(f'<line class="grid" x1="{left}" x2="{left + plot_w}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
                   f'<text x="{left - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{tick}</text>')
    # Date labels: the first and last day, and the first of each month
    # between them where it doesn't crowd either.
    labels = [(days[0], "start"), (days[-1], "end")]
    month = date(days[0].year + days[0].month // 12, days[0].month % 12 + 1, 1)
    while month < days[-1]:
        if x(month) - x(days[0]) > 70 and x(days[-1]) - x(month) > 70:
            labels.append((month, "middle"))
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    for day, anchor in labels:
        out.append(f'<text x="{x(day):.1f}" y="{height - 8}" text-anchor="{anchor}">{day.isoformat()}</text>')

    ends = []
    for i, (key, name) in enumerate(HISTORY_SERIES, 1):
        # A day without the score breaks the line rather than bridging it.
        segment: List[str] = []
        segments = [segment]
        for day, point in zip(days, points):
            value = _num(point.get(key))
            if value is None:
                segment = []
                segments.append(segment)
            else:
                segment.append(f"{x(day):.1f},{y(value):.1f}")
        for seg in segments:
            if len(seg) > 1:
                out.append(f'<polyline class="series" stroke="var(--s{i})" points="{" ".join(seg)}"/>')
            elif seg:
                cx, cy = seg[0].split(",")
                out.append(f'<circle cx="{cx}" cy="{cy}" r="3" fill="var(--s{i})"/>')
        last = next((_num(p.get(key)) for p in reversed(points) if _num(p.get(key)) is not None), None)
        if last is not None:
            ends.append([y(last), f"{name} {last:.0f}"])
    # Name each line at its end, nudged apart so labels don't overlap.
    ends.sort()
    for j in range(1, len(ends)):
        ends[j][0] = max(ends[j][0], ends[j - 1][0] + 13)
    for label_y, text in ends:
        out.append(f'<text class="end" x="{left + plot_w + 8}" y="{label_y + 4:.1f}">{esc(text)}</text>')

    # Hover targets: one band per day, as wide as the gap to its neighbours.
    xs = [x(day) for day in days]
    for j, (day, point) in enumerate(zip(days, points)):
        lo = left if j == 0 else (xs[j - 1] + xs[j]) / 2
        hi = left + plot_w if j == len(xs) - 1 else (xs[j] + xs[j + 1]) / 2
        values = ", ".join(
            f"{name} {_num(point.get(key)):.0f}" if _num(point.get(key)) is not None else f"{name} –"
            for key, name in HISTORY_SERIES)
        tip = f"{day.isoformat()}: {values} (metrics {_short(point.get('version'))})"
        out.append(f'<g class="hit"><rect x="{lo:.1f}" y="{top}" width="{max(hi - lo, 1):.1f}" height="{plot_h}"/>'
                   f'<line x1="{xs[j]:.1f}" x2="{xs[j]:.1f}" y1="{top}" y2="{top + plot_h}"/>'
                   f'<title>{esc(tip)}</title></g>')
    out.append("</svg>")
    return "".join(out)


def _render_history(report: Dict) -> List[str]:
    """The "Over time" section: a chart of the overall and dimension scores,
    what changed between the first day and the latest, and every day's
    values. Nothing when earlier days weren't at hand."""
    history = report.get("history")
    if history is None:
        return []
    esc = html.escape
    out = ["<h2>Over time</h2>"]
    scored = [p for p in history if any(_num(p.get(key)) is not None for key, _ in HISTORY_SERIES)]
    if len(scored) < 2:
        out.append('<p class="muted">The trend appears once this package has been '
                   "collected on two days since the history started.</p>")
        return out
    first, last = scored[0], scored[-1]
    out.append(
        f"<p>Scores on each day this package was collected, {esc(first['date'])} to "
        f"{esc(last['date'])}. A score moves when the project changes, and also when "
        "one of the framework's checks changes; each day records the version of the "
        "framework that collected it.</p>"
    )
    out.append('<div class="legend">' + "".join(
        f'<span style="--key:var(--s{i})">{esc(name)}</span>'
        for i, (_, name) in enumerate(HISTORY_SERIES, 1)) + "</div>")
    out.append(_trend_svg(scored))

    out.append('<table><thead><tr><th>Score</th>'
               f'<th class="num">{esc(first["date"])}</th><th class="num">{esc(last["date"])}</th>'
               '<th class="num">Change</th></tr></thead><tbody>')
    for key, name in HISTORY_SERIES:
        a, b = _num(first.get(key)), _num(last.get(key))
        out.append(f'<tr><td>{esc(name)}</td><td class="num">{_fmt_num(a)}</td>'
                   f'<td class="num">{_fmt_num(b)}</td>{_change_cell(a, b)}</tr>')
    out.append("</tbody></table>")

    # A section can be missing on some days, so each is compared from its
    # own first day.
    titles = {sec.number: f"{sec.number} {sec.title}" for sec in SECTIONS if sec.number}
    changed = []
    for number, heading in titles.items():
        days = [(p["date"], p["sections"][number]) for p in history if number in (p.get("sections") or {})]
        if len(days) > 1 and days[0][1] != days[-1][1]:
            changed.append((heading, days[0], days[-1]))
    if changed:
        out.append("<p>Sections whose score changed (rows met of rows judged):</p>")
        out.append('<table><thead><tr><th>Section</th><th class="num">Was</th>'
                   '<th class="num">Now</th><th class="num">Change in rows met</th></tr></thead><tbody>')
        for heading, (day_a, (met_a, of_a)), (_, (met_b, of_b)) in changed:
            out.append(f'<tr><td>{esc(heading)}</td><td class="num">{met_a}/{of_a} '
                       f'<span class="muted">({esc(day_a)})</span></td>'
                       f'<td class="num">{met_b}/{of_b}</td>{_change_cell(met_a, met_b)}</tr>')
        out.append("</tbody></table>")
    else:
        out.append("<p>No section's score changed over this period.</p>")

    a, b = first.get("version"), last.get("version")
    if a and b and a != b:
        out.append(f'<p>The framework changed over this period: <a href="{REPOSITORY_URL}/compare/'
                   f'{esc(a)}...{esc(b)}">what changed between {esc(a[:7])} and {esc(b[:7])}</a>.</p>')

    out.append("<details><summary>Every day's scores</summary><table><thead><tr><th>Date</th>"
               + "".join(f'<th class="num">{esc(name)}</th>' for _, name in HISTORY_SERIES)
               + "<th>Framework version</th></tr></thead><tbody>")
    for point in reversed(scored):
        out.append(f"<tr><td>{esc(point['date'])}</td>"
                   + "".join(f'<td class="num">{_fmt_num(point.get(key))}</td>' for key, _ in HISTORY_SERIES)
                   + f"<td>{esc(_short(point.get('version')))}</td></tr>")
    out.append("</tbody></table></details>")
    return out


def dashboard_extras(report: Dict) -> Dict:
    """What the dashboard shows from the report, for metrics.json: `history`,
    the scores on each day that has any (left out when earlier days weren't at
    hand), and `improvements`, the rows not met with their advice, in the
    report's order. `anchor` is the row's place in report.html."""
    extras: Dict[str, Any] = {"improvements": [{
        "section": item["section"]["number"],
        "path": item["section"]["path"],
        "label": item["row"]["label"],
        "anchor": _row_anchor(item["section"]["path"], item["row"]["label"]),
        **item["row"]["recommendation"],
    } for item in report["improvements"]]}
    if report["history"] is not None:
        days = [{"date": p["date"], **{key: _num(p.get(key)) for key, _ in HISTORY_SERIES}}
                for p in report["history"]]
        extras["history"] = [d for d in days if any(d[key] is not None for key, _ in HISTORY_SERIES)]
    return extras


def render_package_report(
    package: str,
    dashboard: Dict,
    metrics: Dict,
    weights: Dict[str, float],
    overrides: Optional[Dict[str, Dict[str, str]]] = None,
    history: Optional[List[Dict]] = None,
) -> str:
    """The full HTML report for one package.

    Args:
        package: the name of the package
        dashboard: the package's DashboardFormatter output
        metrics: the package's collect_all_metrics output
        weights: dimension -> weight used for the overall score
        overrides: metric path -> {label: text} rows whose text came from config
        history: the package's daily scores, oldest first (tools/score_history.py)
    """
    return render_html(build_report(package, dashboard, metrics, weights, overrides, history))
