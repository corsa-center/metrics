"""Dashboard sections for the Impact dimension (CASS report 4.1)."""

from typing import List, Optional

from formatters.dashboard.common import Context, citation_repo_stats


def _count(sub_metric: dict) -> str:
    """An input's count, saying so when this run couldn't collect it and
    the count is an earlier day's (citation.carry_forward)."""
    text = f'{sub_metric["raw_value"]:,}'
    if sub_metric.get("carried_from"):
        text += f' (last collected {sub_metric["carried_from"]}; unavailable this run)'
    return text


def _doi_tracking_rows(impact_sub: dict) -> List[str]:
    """Improved DOI Tracking's rows beside DOI Resolutions: the Software
    Heritage copy and the software's own DOI. Unmarked and unscored. No row
    for metrics collected before them."""
    rows = []
    archive = impact_sub.get("software_heritage")
    if archive:
        text = {"archived": f'Archived (latest copy {archive.get("date")})',
                "not_archived": "Not archived"}.get(archive.get("status"), "Unavailable this run")
        rows.append(f'<p><strong>Software Heritage Archive:</strong> {text}</p>')
    software = impact_sub.get("software_doi")
    if software:
        text = {"none": "None found"}.get(software.get("status"), "Unavailable this run")
        if software.get("status") == "found":
            details = [software.get("publisher"),
                       f'version {software["version"]}' if software.get("version") else None]
            details = ", ".join(d for d in details if d)
            text = software["doi"] + (f" ({details})" if details else "")
        rows.append(f'<p><strong>Software DOI:</strong> {text}</p>')
    return rows


def format_citation_and_adoption(ctx: Context) -> Optional[str]:
    eco = ctx.eco
    impact_sub = ctx.impact_sub
    # --- 4.1.1 Software Citation and Adoption ---
    sub_metrics = impact_sub.get("sub_metrics", {})
    if sub_metrics:
        citation_lines = []
        # Shown at 0 too: the report's evidence under it says which DOIs
        # were looked up, or that none was declared -- the line a team
        # with no citations most needs.
        formal = sub_metrics.get("formal_citations", {})
        if formal.get("not_collected"):
            citation_lines.append('<p><strong>Formal Citations:</strong> Unavailable this run</p>')
        elif formal.get("raw_value") is not None:
            citation_lines.append(
                f'<p><strong>Formal Citations:</strong> {_count(formal)}</p>'
            )
        informal = sub_metrics.get("informal_mentions", {})
        if informal.get("not_measurable") == "ambiguous_name":
            citation_lines.append(
                '<p><strong>Informal Mentions:</strong> Not measurable: the name matches '
                'mostly papers about something else</p>')
        elif informal.get("not_measurable") == "too_common":
            citation_lines.append(
                '<p><strong>Informal Mentions:</strong> Not measurable: over 10,000 papers '
                'contain the name, too many to count</p>')
        elif informal.get("not_collected"):
            citation_lines.append('<p><strong>Informal Mentions:</strong> Unavailable this run</p>')
        elif (informal.get("raw_value") or 0) > 0:
            citation_lines.append(
                f'<p><strong>Informal Mentions:</strong> {_count(informal)}</p>'
            )
        # The score's Dependent Packages input is the Reverse-Dependency
        # Analysis row's dependent-package count below, so it has no row of
        # its own. No DOI or no Zenodo record (no_record) isn't a failed
        # lookup, so it isn't shown as one.
        dois = sub_metrics.get("doi_resolutions", {})
        if dois.get("no_record"):
            pass
        elif dois.get("not_collected"):
            citation_lines.append('<p><strong>DOI Resolutions:</strong> Unavailable this run</p>')
        elif (dois.get("raw_value") or 0) > 0:
            citation_lines.append(
                f'<p><strong>DOI Resolutions:</strong> {_count(dois)}</p>'
            )
        citation_lines.extend(_doi_tracking_rows(impact_sub))
        repo_stats = citation_repo_stats(impact_sub)
        if repo_stats.get("stars", 0) > 0 or repo_stats.get("forks", 0) > 0:
            platform = repo_stats.get("platform") or "GitHub"
            citation_lines.append(
                f'<p><strong>{platform} Stars:</strong> {repo_stats.get("stars", 0):,}</p>'
            )
            citation_lines.append(
                f'<p><strong>{platform} Forks:</strong> {repo_stats.get("forks", 0):,}</p>'
            )
        # Reverse-Dependency Analysis and Package-Manager Download Telemetry
        # (new measurement methods, PDF §4.1.1) — sourced from the same
        # ecosyste.ms data collaboration.py already collects for §4.2.7,
        # not re-fetched here. The dependent-package count is the score's
        # Dependent Packages input; downloads are evidence only.
        collab = eco.get("collaboration", {})
        registries = collab.get("registries", [])
        if registries:
            max_packages = max((r["dependent_packages"] for r in registries), default=0)
            # ecosyste.ms's dependent_repos is 0 for nearly every package, so
            # a repository count is shown only when one was found (in a
            # registry or 4.2.7's dependency audit), not as a dead "0".
            max_repos = max(max((r["dependent_repos"] for r in registries), default=0),
                            (collab.get("source_dependents") or {}).get("count") or 0)
            repos = f', {max_repos:,} dependent repositories' if max_repos else ''
            citation_lines.append(
                f'<p><strong>Reverse-Dependency Analysis:</strong> '
                f'{max_packages:,} dependent packages{repos}</p>'
            )
        downloads = collab.get("package_downloads", {})
        if downloads.get("total", 0) > 0:
            # Named by package: two conda packages ("hdf5", "hdf5-static")
            # read as "conda …, conda …" otherwise.
            by_registry = ", ".join(
                f'{d["name"]} ({d["ecosystem"]}) {d["downloads"]:,} ({d.get("period") or "n/a"})'
                for d in downloads.get("by_registry", [])
            )
            citation_lines.append(
                f'<p><strong>Package-Manager Downloads:</strong> {downloads["total"]:,}</p>'
            )
            if by_registry:
                citation_lines.append(f'<p class="sub-detail">{by_registry}</p>')
        score = impact_sub.get("score", 0)
        citation_lines.append(f'<p><strong>Citation Score:</strong> {score:.1f}/100</p>')
        section_411_data = "\n".join(citation_lines) if citation_lines else None
    else:
        section_411_data = None
    return section_411_data


# --- 4.1.2 Field Research Impact (PDF §4.1.2 — 3 sub-metrics) ---
FIELD_RESEARCH_SUBMETRICS = (
    "AI-Enhanced Publication Analysis", "Comprehensive Institutional Tracking",
    "Impact Narrative Extraction",
)
_TOP_INSTITUTIONS = 3


def institutions_row(impact_sub: dict) -> str:
    """The Comprehensive Institutional Tracking row: how many institutions
    and countries the works citing the project come from. Unmarked: a
    count of reach, with no threshold to judge it by."""
    label = "Comprehensive Institutional Tracking"
    grouped = impact_sub.get("citing_institutions")
    if grouped is None:
        return (f'<p><strong>{label}:</strong> Not measured: needs a paper OpenAlex has a work for '
                '(see Formal Citations)</p>')
    if grouped.get("failed"):
        return f'<p><strong>{label}:</strong> Unavailable this run</p>'
    institutions = grouped.get("institutions") or []
    if not institutions:
        return f'<p><strong>{label}:</strong> No citing works with a known institution in OpenAlex</p>'
    countries = len(grouped.get("countries") or [])
    shown = f"{len(institutions):,}{'+' if grouped.get('institutions_capped') else ''}"
    top = ", ".join(f"{i['name']} ({i['works']:,})" for i in institutions[:_TOP_INSTITUTIONS])
    return (f'<p><strong>{label}:</strong> {shown} institutions in {countries:,} '
            f'countr{"y" if countries == 1 else "ies"}</p>\n'
            f'<p class="sub-detail">Most citing works: {top}. From the authors of the works '
            'citing the project\'s papers, in OpenAlex.</p>')


def format_field_research(ctx: Context) -> Optional[str]:
    """4.1.2: Comprehensive Institutional Tracking from the citation
    collector, and "Not yet implemented" for the rest. None when the
    citation collector didn't run or predates the row. Nothing here is
    scored yet."""
    impact_sub = ctx.impact_sub
    if "citing_institutions" not in impact_sub:
        return None
    lines = [institutions_row(impact_sub) if label == "Comprehensive Institutional Tracking"
             else f'<p><strong>{label}:</strong> Not yet implemented</p>'
             for label in FIELD_RESEARCH_SUBMETRICS]
    lines.append('<p><strong>Score:</strong> Not collected</p>')
    return "\n".join(lines)
