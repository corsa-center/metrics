"""Shared pieces of the dashboard formatter: the context every section
builder reads, the row helpers, per-package overrides, project-reported
indicators, stub sections for sub-metrics nothing collects yet, and the one
scoring rule applied to every section."""

import html
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)


def escape_data(obj):
    """A copy of collected results with every string, dict keys included,
    HTML-escaped. The section builders interpolate collected values into
    HTML, and much of it is text outside parties write (file paths, tag
    names, commit subjects, contributors' profile fields); the dashboard
    sets that HTML as innerHTML. Escaping here, before any builder runs,
    covers every builder. Fixed strings the builders compare against
    contain nothing that escaping changes."""
    if isinstance(obj, str):
        return html.escape(obj)
    if isinstance(obj, dict):
        return {escape_data(k): escape_data(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [escape_data(v) for v in obj]
    return obj


@dataclass
class Context:
    """What a section builder reads: each dimension's raw result
    (`dims`), the package's `dependency_info` (DependencyCollector's
    result: its `spack` key is left out when the Spack lookup was a gap,
    and None when Spack has no recipe for the repository), and, for
    convenience, the sub-collector results of each dimension."""
    dims: Dict
    dependency_info: Dict = field(default_factory=dict)
    eco: Dict = field(init=False)
    qual: Dict = field(init=False)
    impact_sub: Dict = field(init=False)

    def __post_init__(self):
        self.eco = self.dims.get("ecosystem", {}).get("sub_results", {})
        self.qual = self.dims.get("quality", {}).get("sub_results", {})
        self.impact_sub = self.dims.get("impact", {}).get("sub_results") or {}


def sub_row(sub: Dict, key: str) -> str:
    """Render one collector sub-score as a section row (plus any detail)."""
    info = sub.get(key, {})
    label = info.get("label", key)
    # A sub-score the collector didn't return isn't a measured fail.
    if info.get("not_applicable") or info.get("insufficient_sample") or info.get("unmeasured"):
        # Reported, but neither a pass nor a fail -- no mark.
        row = f'<p><strong>{label}:</strong> {info.get("value", "Not applicable")}</p>'
    elif info.get("not_implemented"):
        # Nothing measures it yet; "Unavailable this run" would read as a
        # transient failure.
        return f'<p><strong>{label}:</strong> Not yet implemented</p>'
    elif not info or info.get("not_collected"):
        return f'<p><strong>{label}:</strong> Unavailable this run</p>'
    else:
        mark = "✓" if info.get("passing") else "✗"
        row = f'<p><strong>{label}:</strong> {info.get("value", "N/A")} {mark}</p>'
    detail = info.get("detail")
    if detail:
        # A collector may give a list (supply chain's vulnerable
        # dependencies); a str() of it would show Python brackets.
        if isinstance(detail, (list, tuple)):
            detail = ", ".join(str(d) for d in detail)
        row += f'\n<p class="sub-detail">{detail}</p>'
    return row


def score_line(overall: Dict) -> str:
    """Render a collector's own overall_score as a 'Score: X/Y' row.

    Uses the collector's own max_score rather than a hardcoded
    constant, since a permanently-uncollected submetric (see the
    not_collected work across collectors/ecosystem/) is excluded
    from it and it can be smaller than the section's full submetric
    count. A None score (everything gapped) renders as text instead
    of "None/N".
    """
    score = overall.get("score")
    max_score = overall.get("max_score", 0)
    shown = score if score is not None else "Not collected"
    return f'<p><strong>Score:</strong> {shown}/{max_score}</p>'


_MAIN_ROW = re.compile(r'<p(?! class)[^>]*><strong>(?!Score:)[^<]+:</strong>')
_SCORE_LINE = re.compile(r'<p[^>]*><strong>Score:</strong>[^<]*</p>')


def rescore_section(html: Optional[str]) -> Optional[str]:
    """Recompute a section's "Score: X/Y" line from its rendered rows.

    X is the rows marked ✓; Y is the rows marked ✓ or ✗. A row with no
    mark -- "Unavailable this run", a gap, a config "N/A", a sample too thin
    to judge -- is neither a pass nor a fail, so it is left out of Y.
    Sections used to hard-code Y as their full row count, so 4.2.7, 4.2.9
    and 4.3.4 read 0/5, 1/5 and 2/5 for packages that passed every row
    actually measured, while 4.2.5 and 4.2.8 already excluded them.
    Numerators are unchanged: across all 70 packages the ✓ count already
    matched every section's own tally.
    """
    if not html or not _SCORE_LINE.search(html):
        return html
    rows = [l for l in html.split("\n") if _MAIN_ROW.match(l.strip())]
    filled = sum(1 for l in rows if "✓" in l)
    scored = sum(1 for l in rows if "✓" in l or "✗" in l)
    shown = f"{filled}/{scored}" if scored else "Not collected"
    return _SCORE_LINE.sub(lambda _: f'<p><strong>Score:</strong> {shown}</p>', html, count=1)


def citation_repo_stats(impact_sub: Dict) -> Dict:
    """Stars/forks from the citation collector. Results stored before the
    forge refactor carry them as "github_stats" with no platform."""
    return impact_sub.get("repo_stats") or impact_sub.get("github_stats") or {}


def apply_section_overrides(section_html: Optional[str], section_overrides: Dict[str, str]) -> Optional[str]:
    """Replace sub-metric lines in a section's HTML with config-supplied values.

    Any <p><strong>Label:</strong> ...> line whose label appears in section_overrides
    is replaced with the configured value. The Score line is then recalculated from
    the updated HTML so blade counts remain correct.
    """
    if not section_html or not section_overrides:
        return section_html

    overrides = {html.escape(label): html.escape(value) for label, value in section_overrides.items()}
    new_lines = []
    replaced = False
    for line in section_html.split('\n'):
        # A replaced row's detail lines describe the value it no longer shows.
        if replaced and line.strip().startswith('<p class="sub-detail"'):
            continue
        replaced = False
        for label, value in overrides.items():
            if re.match(rf'<p(?! class)[^>]*><strong>{re.escape(label)}:</strong>', line.strip()):
                new_lines.append(f'<p><strong>{label}:</strong> {value}</p>')
                replaced = True
                break
        if not replaced:
            new_lines.append(line)

    return rescore_section('\n'.join(new_lines))


def build_stub_section(submetrics: Sequence[str], overrides: Dict[str, str]) -> str:
    """Build a placeholder HTML block for a metric with no collector yet.

    Sub-metrics default to 'Not yet implemented' unless an override is provided.
    """
    total = len(submetrics)
    lines = []
    for sm in submetrics:
        value = html.escape(overrides.get(sm, "Not yet implemented"))
        lines.append(f"<p><strong>{html.escape(sm)}:</strong> {value}</p>")
    lines.append(f"<p><strong>Score:</strong> 0/{total}</p>")
    return "\n".join(lines)


# A project-reported row's class. rescore_section and apply_section_overrides
# only read <p> rows without a class, so such a row is never scored and never
# replaced by an override, whatever its text says.
REPORTED_CLASS = "reported"


# Pass and fail marks, taken out of project-reported values.
_MARKS = re.compile(r"\s*[✓✗✔✘]\s*")


def section_indicators(indicators: Any, labels_by_path: Dict[str, Sequence[str]]) -> Dict[str, List[Dict]]:
    """A package config's `indicators:` list, checked and grouped by metric
    path. Each entry needs `section` (a metric path in labels_by_path),
    `label` and `value`; `url`, if given, must be an http(s) link. An entry
    that fails any of that, or whose label is one of its section's own
    rows (replace those with `overrides`), is logged and dropped."""
    grouped: Dict[str, List[Dict]] = {}
    for i, entry in enumerate(indicators if isinstance(indicators, list) else []):
        if not isinstance(entry, dict):
            logger.warning(f"indicators[{i}] is not a mapping; skipped")
            continue
        path, label, value, url = (entry.get(k) for k in ("section", "label", "value", "url"))
        if isinstance(value, str):
            # A reported value can't carry a pass or fail mark: only measured
            # rows are judged.
            value = _MARKS.sub(" ", value).strip()
        problem = None
        if not isinstance(path, str) or path not in labels_by_path:
            problem = f"unknown section {path!r}"
        elif not (isinstance(label, str) and label.strip()) or not (
                isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip()):
            problem = "needs a label and a value"
        elif label.strip().casefold() in {own.casefold() for own in labels_by_path[path]}:
            problem = f"{label!r} is one of {path}'s own rows; use overrides to replace it"
        elif url is not None and not (isinstance(url, str)
                                      and url.lower().startswith(("https://", "http://"))):
            problem = f"url {url!r} is not an http(s) link"
        if problem:
            logger.warning(f"indicators[{i}]: {problem}; skipped")
            continue
        grouped.setdefault(path, []).append(
            {"label": label.strip(), "value": str(value).strip(), "url": url})
    return grouped


def indicator_row(indicator: Dict) -> str:
    """One project-reported row: the label, the value, a link to its source
    if given, and a note that it was reported rather than measured."""
    source = (f' <a href="{html.escape(indicator["url"])}">source</a>' if indicator.get("url") else "")
    return (f'<p class="{REPORTED_CLASS}"><strong>{html.escape(indicator["label"])}:</strong> '
            f'{html.escape(indicator["value"])}{source} <em>(reported by the project)</em></p>')


def apply_indicators(section_html: Optional[str], indicators: List[Dict]) -> Optional[str]:
    """A section's HTML with its project-reported rows added after its own
    rows, before the Score line. A section with no HTML -- unavailable this
    run -- stays empty."""
    if not section_html or not indicators:
        return section_html
    rows = "\n".join(indicator_row(i) for i in indicators)
    match = _SCORE_LINE.search(section_html)
    if match:
        return section_html[:match.start()] + rows + "\n" + section_html[match.start():]
    return section_html + "\n" + rows
