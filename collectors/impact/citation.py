"""
Citation Metric Collector for CASS Framework

Collects and aggregates citation-related metrics from multiple academic sources.
"""

import asyncio
import httpx
import logging
import re
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import quote
import yaml

from collectors.common import RepoTree
from integrations.datacite import DataCiteClient
from integrations.openalex import OpenAlexClient
from integrations.semantic_scholar import SemanticScholarClient, names
from integrations.software_heritage import SoftwareHeritageClient
from integrations.zenodo import ZenodoClient
from forge.base import COLLECTION_GAP, RetryingTransport
from forge.interface import Forge


# Root citation files that carry BibTeX or prose instead of CFF. SUNDIALS
# has no CITATION.cff; its CITATIONS.md lists four papers' DOIs in BibTeX.
_BIBTEX_CITATION_FILES = ["CITATIONS.md", "CITATION.md", "CITATION.bib", "CITATIONS.bib", "CITATION"]
_DOI_IN_TEXT = re.compile(r"10\.\d{4,9}/[^\s{}\"'<>()\[\],;]+")
# A Zenodo DOI, as in a README's DOI badge (".../10.5281/zenodo.123.svg").
_ZENODO_DOI = re.compile(r"10\.5281/zenodo\.\d+", re.IGNORECASE)
_README = r"^readme(\.(md|markdown|rst|txt))?$"
# A README heading that introduces how to cite the software.
_CITE_HEADING = re.compile(r"\bcit(e|es|ing|ation|ations)\b", re.IGNORECASE)
_MAX_DECLARED_DOIS = 10

# A name is ambiguous -- a common word, a place, another field's acronym
# ("caffeine", "dakota", "zfp") -- when, of at least AMBIGUOUS_MIN_MATCHES
# papers naming it, fewer than AMBIGUOUS_SOFTWARE_SHARE also use a word
# about software. Its count is then mostly unrelated papers, so Informal
# Mentions isn't scored unless the package sets `mention_context`. Measured
# in OpenAlex on 18 names: ambiguous names 6-30% (StFT, also "STFT", 30%),
# distinctive names 46% and up (gasnet 46%, mfem 53%, HDF5 75%, petsc 95%).
AMBIGUOUS_SOFTWARE_SHARE = 0.40
AMBIGUOUS_MIN_MATCHES = OpenAlexClient.MENTION_SHARE_MIN


def _citation_evidence(declared: Dict[str, Any], trace: Dict[str, Any],
                       name: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Where the Formal Citations figure came from: each source's count with
    a link to the citing works or matched paper, the DOIs looked up and
    where each was declared, or where a DOI was looked for."""
    found, missing, notes, searched = [], [], [], []
    titled = trace.get("title_matches") or []
    openalex = trace.get("openalex") or {}
    if openalex.get("count") is not None and openalex.get("work_ids"):
        ids = openalex["work_ids"]
        n_declared = len(ids) - len(titled)
        if not titled:
            what = "this DOI" if len(ids) == 1 else f"these {len(ids)} DOIs"
        else:
            what = " and ".join(
                ([f"{n_declared} declared DOI{'s' if n_declared != 1 else ''}"] if n_declared else [])
                + [f"{len(titled)} paper{'s' if len(titled) != 1 else ''} found by title"])
        found.append({
            "text": f"{openalex['count']:,} distinct works citing {what}",
            "path": "OpenAlex", "url": "https://openalex.org/works?filter=cites:" + "|".join(ids),
        })
    for work in titled:
        found.append({"text": "Paper matched by its title, not declared by the project",
                      "path": "OpenAlex", "url": work.get("openalex_id"),
                      "quote": f"{work.get('title')}"
                               + (f" ({work['publication_year']})" if work.get("publication_year") else "")})
    for doi in openalex.get("unresolved") or []:
        missing.append({"text": f"{doi} in OpenAlex (it has no work for this DOI)"})

    s2 = trace.get("semantic_scholar") or {}
    on_title = bool(titled)
    if s2.get("status") == "found":
        paper = f"{s2.get('title') or 'untitled'}" + (f" ({s2['year']})" if s2.get("year") else "")
        url = (f"https://www.semanticscholar.org/paper/{s2['paper_id']}"
               if s2.get("paper_id") else None)
        if s2.get("via") == "title":
            on_title = True
            found.append({"text": f"{s2.get('citation_count', 0):,} citations of a paper titled "
                                  f"“{s2.get('query') or name}: …”, found by a title search",
                          "path": "Semantic Scholar", "url": url, "quote": paper})
        else:
            found.append({"text": f"{s2.get('citation_count', 0):,} citations of the paper",
                          "path": "Semantic Scholar", "url": url, "quote": paper})
    elif s2.get("status") == "not_found":
        missing.append({"text": "a paper for "
                                + ("the first DOI" if declared.get("all") else f"“{name}”")
                                + " in Semantic Scholar"})
    if on_title:
        notes.append({"text": f"This count rests partly or wholly on a title match: a paper titled "
                              f"“{name}: …” that the project doesn't declare, which can be an "
                              "unrelated paper. Declaring the papers to credit (CITATION.cff, or "
                              "`dois` in the catalog entry) makes the count exact."})
    counted_by = {f["path"] for f in found
                  if not f["text"].startswith("Paper matched by its title")}
    if len(counted_by) > 1:
        notes.append({"text": "Formal Citations is the larger of these counts."})

    dois = declared.get("all") or []
    sources = declared.get("sources") or {}
    if dois:
        searched.append({"text": "DOIs looked up", "paths": [
            {"path": f"{d} (from {sources.get(d, 'the catalog entry')})", "url": f"https://doi.org/{d}"}
            for d in dois]})
    elif declared.get("looked_in"):
        missing.append({"text": "a DOI to look citations up by"})
        searched.append({"text": "DOIs looked for in",
                         "paths": [{"path": p} for p in declared["looked_in"]]})
    return {"found": found, "missing": missing, "notes": notes, "searched": searched}


INSTITUTION_EVIDENCE = 10


def _institutions_evidence(trace: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Where the Comprehensive Institutional Tracking row came from: the
    citing works it grouped, and the institutions with the most of them."""
    found, missing, notes = [], [], []
    openalex = trace.get("openalex") or {}
    grouped = trace.get("institutions") or {}
    ids = openalex.get("work_ids") or []
    if grouped and not grouped.get("failed") and openalex.get("count"):
        found.append({
            "text": f"Authors' institutions on the {openalex['count']:,} works citing "
                    + ("this paper" if len(ids) == 1 else f"these {len(ids)} papers"),
            "path": "OpenAlex", "url": "https://openalex.org/works?filter=cites:" + "|".join(ids)})
        # The institutions with the most citing works, each linked.
        found.extend({"text": "", "path": f"{i['name']} ({i['works']:,} citing works)",
                      "url": f"https://openalex.org/{i['id']}"}
                     for i in grouped.get("institutions", [])[:INSTITUTION_EVIDENCE])
        notes.append({"text": "A work counts for every institution and country of its authors, "
                              "as OpenAlex records them."})
        if grouped.get("institutions_capped"):
            notes.append({"text": "OpenAlex returns the first 200 institutions without an API key; "
                                  "there may be more."})
    elif not ids:
        missing.append({"text": "a paper OpenAlex has a work for, to find the citing works by: "
                                "a declared DOI, or a paper titled \"<name>: ...\" "
                                "(see Formal Citations)"})
    return {"found": found, "missing": missing, "notes": notes}


_CONTEXT_NOTE = {"text": "Set mention_context in the package's metrics_packages config to "
                         "words that appear beside the name in papers about the software "
                         "(a lab, a method, a field); only papers that also contain one are "
                         "then counted. If papers call the software something else, set "
                         "mention_names to what they call it."}


def _mention_query(mentions: Dict[str, Any]) -> str:
    context = mentions.get("context") or []
    return mentions["query"] + (f" and one of {', '.join(context)}" if context else "")


def _mentions_evidence(mentions: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """The search behind Informal Mentions: what was counted, with the query
    and the most-cited matches so a reader can check them, or why a name
    too ambiguous to count wasn't."""
    if not mentions:
        return {}
    search = {"path": "OpenAlex", "url": "https://openalex.org/works?filter=" + quote(
        OpenAlexClient.mention_filter(mentions.get("names") or mentions["query"], mentions.get("context") or []))}
    if mentions.get("too_common"):
        return {"missing": [{"text": "a count of papers about the software: "
                                     f"{mentions['total']:,} papers contain {mentions['query']}, too many "
                                     "for most to be about the software", **search}],
                "notes": [_CONTEXT_NOTE]}
    examples = [{"path": e["title"] + (f" ({e['year']})" if e.get("year") else ""), "url": e.get("url")}
                for e in mentions.get("examples") or [] if e.get("title")]
    if mentions.get("ambiguous"):
        share = mentions.get("software_share") or 0
        return {
            "missing": [{"text": "a count of papers about the software: of the "
                                 f"{mentions['count']:,} papers whose title or abstract contains "
                                 f"{mentions['query']}, only {share:.0%} mention software, so most "
                                 "are about something else", **search}],
            "notes": [_CONTEXT_NOTE],
            "searched": [{"text": "Most-cited papers naming it", "paths": examples}] if examples else [],
        }
    return {
        "found": [{"text": f"{mentions['count']:,} papers whose title or abstract contains "
                           f"{_mention_query(mentions)}", **search}],
        "notes": [{"text": "A paper can name the software without using it."}],
        "searched": [{"text": "Most-cited of them", "paths": examples}] if examples else [],
    }


def _zenodo_evidence(zenodo: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """The Zenodo record DOI Resolutions came from, or that there was none."""
    if not zenodo:
        return {}
    if zenodo.get("status") == "found" and zenodo.get("record_id"):
        return {"found": [{"text": f"{zenodo.get('downloads', 0):,} downloads and "
                                   f"{zenodo.get('views', 0):,} views",
                           "path": f"Zenodo record {zenodo['record_id']}",
                           "url": f"https://zenodo.org/records/{zenodo['record_id']}"}]}
    if zenodo.get("doi"):
        return {"missing": [{"text": f"a Zenodo record for {zenodo['doi']}"}]}
    return {}


def _archive_evidence(archive: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """The Software Heritage copy, or how to have one made."""
    if archive.get("status") == "archived":
        return {"found": [{"text": f"Latest copy {archive['date']}", "path": "Software Heritage archive",
                           "url": "https://archive.softwareheritage.org/browse/origin/directory/"
                                  f"?origin_url={quote(archive['url'], safe='')}"}]}
    if archive.get("status") == "not_archived":
        return {"missing": [{"text": "a copy in the Software Heritage archive"}],
                "notes": [{"text": "Anyone can ask for one at https://archive.softwareheritage.org/save/"}]}
    return {}


def _software_doi_evidence(software: Dict[str, Any], dois: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """The software's DOI record, or the declared DOIs that aren't one."""
    if software.get("status") == "found":
        return {"found": [{"text": f"Registered as software by {software.get('publisher') or 'its publisher'}",
                           "path": software["doi"], "url": f"https://doi.org/{software['doi']}"}]}
    if software.get("status") == "none":
        return {"missing": [{"text": "a declared DOI that DataCite has registered as software"}],
                **({"searched": [{"text": "Declared DOIs", "paths": [
                    {"path": d, "url": f"https://doi.org/{d}"} for d in dois]}]} if dois else {})}
    return {}


def _weighted_score(sub_metrics: Dict[str, Dict[str, Any]]) -> float:
    """The Citation Score: the weighted mean of the inputs that were
    measured, on the scale of the full weights. An input not collected is
    left out and the remaining weights rescaled, the convention the other
    dimensions follow."""
    measured = [m for m in sub_metrics.values() if m.get("normalized_score") is not None]
    weight = sum(m["weight"] for m in measured)
    if not weight:
        return 0.0
    full = sum(m["weight"] for m in sub_metrics.values())
    return round(sum(m["normalized_score"] * m["weight"] for m in measured) / weight * full, 2)


def credit_dependents(citation: Dict[str, Any], collaboration: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`citation` (a CitationMetricCollector result) with Dependent Packages
    taken from 4.2.7's registry data -- the largest dependent-package count
    across the registries the package is in (ecosyste.ms, and Spack's own
    count), the figure 4.1.1's Reverse-Dependency Analysis row shows -- and
    the score recomputed. Unchanged when 4.2.7 has no result (turned off or
    failed), so the input stays not collected.

    Collaboration runs in the Ecosystem dimension, concurrently with this
    one, so the orchestrator applies this once both have finished."""
    registries = collaboration.get("registries") if isinstance(collaboration, dict) else None
    subs = citation.get("sub_metrics") if isinstance(citation, dict) else None
    if not isinstance(registries, list) or not isinstance(subs, dict) or "dependent_packages" not in subs:
        return citation
    count = max((r.get("dependent_packages") or 0 for r in registries if isinstance(r, dict)), default=0)
    # A registry lookup that failed may have held the dependents: 4.2.7 then
    # marks its dependency row not collected, and a zero here isn't a real one.
    lookup_gap = ((collaboration.get("overall_score") or {}).get("sub_scores") or {}) \
        .get("advanced_dependency_analysis", {}).get("not_collected")
    if not count and lookup_gap:
        return citation
    subs = {**subs, "dependent_packages": {
        "raw_value": count,
        "normalized_score": CitationMetricCollector._normalize_dependents(count),
        "weight": subs["dependent_packages"].get("weight", 0),
    }}
    return {**citation, "sub_metrics": subs, "score": _weighted_score(subs)}


# The inputs whose lookups fail from one day to the next (rate limits,
# server errors). Dependent Packages isn't carried: its row, 4.1.1's
# Reverse-Dependency Analysis, comes from 4.2.7, which would still show
# the gap.
CARRIED_INPUTS = ("formal_citations", "informal_mentions", "doi_resolutions")


def carry_forward(citation: Dict[str, Any],
                  earlier: List[Tuple[str, Dict[str, Any]]]) -> Dict[str, Any]:
    """`citation` with each input that wasn't collected this run taken from
    the most recent earlier day that collected it, marked `carried_from`
    with that day, and the score recomputed. Without this, one failed
    lookup moved the score for a day although nothing about the project had
    changed (#155).

    earlier: (YYYY-MM-DD, that day's citation sub_metrics) pairs, newest
    first, for the days to look back over. A value that was itself carried
    isn't carried again, so none is older than those days. An input that
    doesn't apply (no Zenodo record, an ambiguous name) isn't a gap and
    isn't filled."""
    subs = citation.get("sub_metrics") if isinstance(citation, dict) else None
    if not isinstance(subs, dict):
        return citation
    normalize = {
        "formal_citations": CitationMetricCollector._normalize_citations,
        "informal_mentions": CitationMetricCollector._normalize_mentions,
        "doi_resolutions": CitationMetricCollector._normalize_dois,
    }
    carried = {}
    for name in CARRIED_INPUTS:
        today = subs.get(name)
        if not isinstance(today, dict) or not today.get("not_collected") or today.get("no_record"):
            continue
        for day, day_subs in earlier:
            then = (day_subs or {}).get(name) if isinstance(day_subs, dict) else None
            if not isinstance(then, dict) or any(
                    then.get(k) for k in ("not_collected", "not_measurable", "no_record", "carried_from")):
                continue
            value = then.get("raw_value")
            if isinstance(value, bool) or not isinstance(value, int):
                continue
            # Scaled and weighted as today, in case either has changed since.
            carried[name] = {"raw_value": value, "normalized_score": normalize[name](value),
                             "weight": today.get("weight", 0), "carried_from": day}
            break
    if not carried:
        return citation
    subs = {**subs, **carried}
    return {**citation, "sub_metrics": subs, "score": _weighted_score(subs)}


class CitationMetricCollector:
    """
    Collects citation metrics from academic sources

    Sub-metrics:
    - Formal citations (OpenAlex and Semantic Scholar citing works)
    - Informal mentions (OpenAlex papers whose title or abstract
      names the software)
    - Dependent packages (registry dependents, from 4.2.7's data; see
      credit_dependents)
    - DOI resolutions (Zenodo downloads and views)
    """

    def __init__(self, config: Dict[str, Any], forge: Forge):
        """
        Initialize citation collector

        Args:
            config: Configuration dict with API credentials and weights
            forge: Forge for this package's host (see forge/interface.py)
        """
        self.config = config
        self.forge = forge
        self.logger = logging.getLogger(self.__class__.__name__)

        # Initialize API clients
        credentials = config.get("api_credentials", {})

        self.semantic_scholar = SemanticScholarClient(
            credentials.get("semantic_scholar") or {}
        )
        self.openalex = OpenAlexClient(credentials.get("openalex") or {})
        self.zenodo = ZenodoClient(credentials.get("zenodo") or {})
        self.datacite = DataCiteClient()
        self.software_heritage = SoftwareHeritageClient()

        # Get metric weights from config
        weights = (
            config.get("metric_weights", {})
            .get("impact_metrics", {})
            .get("citation", {})
        )
        self.sub_metric_weights = weights.get(
            "sub_metrics",
            {
                "formal_citations": 0.4,
                "informal_mentions": 0.2,
                "dependent_packages": 0.3,
                "doi_resolutions": 0.1,
            },
        )

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        """
        Collect all citation metrics for a package

        Args:
            package: Dict with package metadata including 'name', 'repo_url',
                and optionally the catalog's 'doi' and 'dois'

        Returns:
            Dict with citation metrics and sub-scores. Dependent Packages
            is not_collected here: it comes from 4.2.7's registry data,
            added by credit_dependents once the Ecosystem dimension has run.
        """
        self.logger.info(f"Collecting citation metrics for {package.get('name')}")

        # The catalog rarely carries a DOI, so without this every lookup fell
        # back to a title search on the bare package name -- a package could
        # score 0 formal citations while its JOSS paper has 500+ in OpenAlex.
        declared = await self._declared_dois(package)
        package = {**package, "dois": declared["all"], "doi": declared["software"]}
        # What the lookups found, for the report's evidence.
        citation_trace: Dict[str, Any] = {}

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            results = await asyncio.gather(
                self._get_formal_citations(package, citation_trace),
                self._get_informal_mentions(package, citation_trace),
                self._get_doi_resolutions(package, citation_trace),
                self._get_repo_stats(client, package),
                self._get_archive(client, package),
                self.datacite.find_software(
                    list(dict.fromkeys(d for d in [package["doi"], *package["dois"]] if d))),
                return_exceptions=True,
            )

        # None: every source failed -- not collected, rather than a
        # confident zero.
        formal_citations = results[0] if not isinstance(results[0], Exception) else None
        informal_mentions = results[1] if not isinstance(results[1], Exception) else None
        doi_resolutions = results[2] if not isinstance(results[2], Exception) else None
        repo_stats = results[3] if not isinstance(results[3], Exception) else {"stars": 0, "forks": 0}

        archive = results[4] if not isinstance(results[4], Exception) else {"status": "failed"}
        software_doi = results[5] if not isinstance(results[5], Exception) else {"status": "failed"}

        for metric, result in zip(["formal_citations", "informal_mentions", "doi_resolutions",
                                   "repo_stats", "software_heritage", "software_doi"], results):
            if isinstance(result, Exception):
                self.logger.error(f"Error collecting {metric}: {result}")

        weights = self.sub_metric_weights

        def sub_metric(name: str, value: Optional[int], normalize) -> Dict[str, Any]:
            return {"raw_value": value,
                    "normalized_score": None if value is None else normalize(value),
                    "weight": weights.get(name, 0),
                    **({"not_collected": True} if value is None else {})}

        sub_metrics = {
            "formal_citations": sub_metric("formal_citations", formal_citations,
                                           self._normalize_citations),
            "informal_mentions": sub_metric("informal_mentions", informal_mentions,
                                            self._normalize_mentions),
            "dependent_packages": sub_metric("dependent_packages", None, self._normalize_dependents),
            "doi_resolutions": sub_metric("doi_resolutions", doi_resolutions, self._normalize_dois),
        }
        # Ambiguous: searched, but the count would be mostly unrelated
        # papers. Left out of the score like a gap, but every day, so it
        # doesn't make the score swing.
        # Too common: more papers name it than can be read. Likewise.
        mentions_trace = citation_trace.get("mentions") or {}
        for flag, reason in (("ambiguous", "ambiguous_name"), ("too_common", "too_common")):
            if mentions_trace.get(flag):
                sub_metrics["informal_mentions"].pop("not_collected", None)
                sub_metrics["informal_mentions"]["not_measurable"] = reason
        # No DOI, or one with no Zenodo record: nothing to measure, so the
        # input is left out of the score like a gap, but isn't shown as one.
        if (citation_trace.get("zenodo") or {}).get("status") in ("no_doi", "not_found"):
            sub_metrics["doi_resolutions"]["no_record"] = True

        return {
            "metric_name": "citation",
            "score": _weighted_score(sub_metrics),
            "sub_metrics": sub_metrics,
            # Unweighted evidence — stars/forks on the project's forge, shown
            # in reports but not part of the weighted score above. `platform`
            # labels them ("GitHub Stars", "GitLab Stars").
            "repo_stats": {
                "stars": repo_stats.get("stars", 0),
                "forks": repo_stats.get("forks", 0),
                "platform": self.forge.display_name,
            },
            # The dashboard formatter builds 4.1.1's rows itself, so their evidence
            # is keyed by row label here.
            "row_evidence": {
                "formal_citations": {
                    "label": "Formal Citations",
                    "evidence": _citation_evidence(declared, citation_trace, package.get("name")),
                },
                "informal_mentions": {
                    "label": "Informal Mentions",
                    "evidence": _mentions_evidence(citation_trace.get("mentions")),
                },
                "doi_resolutions": {
                    "label": "DOI Resolutions",
                    "evidence": _zenodo_evidence(citation_trace.get("zenodo")),
                },
                "software_heritage": {
                    "label": "Software Heritage Archive",
                    "evidence": _archive_evidence(archive),
                },
                "software_doi": {
                    "label": "Software DOI",
                    "evidence": _software_doi_evidence(software_doi, package["dois"]),
                },
                "institutional_tracking": {
                    "label": "Comprehensive Institutional Tracking",
                    "evidence": _institutions_evidence(citation_trace),
                },
            },
            # Unweighted: whether the source is archived, and whether the
            # software itself has a DOI.
            "software_heritage": archive,
            "software_doi": software_doi,
            # 4.1.2 Comprehensive Institutional Tracking: where the works
            # citing the project's papers come from (OpenAlex's
            # citing_institutions; "failed" when a lookup failed), or None
            # when there was no paper OpenAlex has a work for.
            "citing_institutions": citation_trace.get("institutions"),
            "metadata": {
                "timestamp": asyncio.get_event_loop().time(),
                "package_name": package.get("name"),
                "sources_checked": ["semantic_scholar", "openalex", "zenodo", "datacite",
                                    "software_heritage", "github"],
            },
        }

    async def _declared_dois(self, package: Dict[str, Any]) -> Dict[str, Any]:
        """DOIs the project asks to be cited by, from every place it may
        declare them: the catalog entry's `doi` and `dois`, CITATION.cff
        (any casing; its own DOI, preferred-citation and references), a
        BibTeX/Markdown citation file at the root, and the README (DOIs in a
        section headed "Citation", "Citing", "How to cite" ..., on a line
        naming the package, or a Zenodo DOI badge).

        Returns {"software": the software record's own DOI or None, "all":
        every distinct DOI, "sources": where each was found, "looked_in":
        the places read}.
        """
        result: Dict[str, Any] = {"software": None, "all": [], "sources": {},
                                  "looked_in": ["the catalog entry"]}

        def add(dois: List[Optional[str]], source: str) -> None:
            for d in dois:
                if d and d not in result["sources"] and len(result["all"]) < _MAX_DECLARED_DOIS:
                    result["all"].append(d)
                    result["sources"][d] = source

        catalog_dois = package.get("dois")
        catalog = [self._normalize_doi(package.get("doi"))] + [
            self._normalize_doi(d) for d in (catalog_dois if isinstance(catalog_dois, list) else [])]
        add(catalog, "the catalog entry")
        software = catalog[0]

        ref = self.forge.extract_ref(package.get("repo_url") or "")
        if ref:
            # Raw reads, not the REST API: no rate-limit quota spent on files
            # most repositories don't have. The tree (shared with the other
            # collectors) finds them in any casing, such as a lower-case
            # citation.cff.
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True,
                                         transport=RetryingTransport()) as client:
                tree = await RepoTree.fetch(client, self.forge, ref)

                def at_root(pattern: str, literal: str) -> Optional[str]:
                    if tree is COLLECTION_GAP:
                        return literal
                    hits = tree.find(pattern)
                    return hits[0] if hits else None

                # raw_text reads None for a missing file and a failed read
                # alike; "looked_in" says where the reads went, not that each
                # file is confirmed absent.
                path = at_root(r"^citation\.cff$", "CITATION.cff")
                result["looked_in"].append(path or "CITATION.cff")
                text = await self.forge.raw_text(client, ref, path) if path else None
                try:
                    cff = yaml.safe_load(text) if text else None
                except Exception as e:
                    self.logger.debug(f"Could not parse {path}: {e}")
                    cff = None
                if isinstance(cff, dict):
                    from_cff = self._dois_from_cff(cff)
                    software = software or from_cff["software"]
                    add(from_cff["all"], path)

                for name in _BIBTEX_CITATION_FILES:
                    path = at_root(rf"^{re.escape(name)}$", name)
                    if not path:
                        continue
                    result["looked_in"].append(path)
                    # These cite papers, not the software record itself, so
                    # none of them is taken as the software DOI.
                    add(self._dois_from_text(await self.forge.raw_text(client, ref, path) or ""), path)

                path = at_root(_README, "README.md")
                if path:
                    result["looked_in"].append(path)
                    readme = await self.forge.raw_text(client, ref, path) or ""
                    add(self._dois_from_readme(readme, package.get("name") or ""), path)

        # The Zenodo record DOI Resolutions reads: the declared software DOI,
        # else any Zenodo DOI the project gives (a README badge, say).
        result["software"] = software or next(
            (d for d in result["all"] if _ZENODO_DOI.fullmatch(d)), None)
        return result

    @classmethod
    def _dois_from_readme(cls, text: str, name: str) -> List[str]:
        """DOIs a README gives for citing the software: every DOI in a
        section whose heading is about citing it, any DOI on a line that
        names the package, and Zenodo DOIs (badges). Other DOIs -- papers
        the README refers to for background or applications -- are not the
        project's own."""
        found: List[str] = []
        lines = text.splitlines()
        citing = False
        for i, line in enumerate(lines):
            heading = re.match(r"\s*#{1,6}\s+(.*)|\s*\*\*([^*]+)\*\*\s*:?\s*$", line)
            underline = (i + 1 < len(lines) and line.strip()
                         and re.fullmatch(r"\s*([=\-~^\"'`*+#])\1{2,}\s*", lines[i + 1]))
            if heading or underline:
                title = (heading.group(1) or heading.group(2)) if heading else line
                citing = bool(_CITE_HEADING.search(title))
                continue
            if citing or (name and names(name, line)):
                found += cls._dois_from_text(line)
            found += [m.lower() for m in _ZENODO_DOI.findall(line)]
        return list(dict.fromkeys(found))[:_MAX_DECLARED_DOIS]

    @classmethod
    def _dois_from_text(cls, text: str) -> List[str]:
        found = [cls._normalize_doi(m) for m in _DOI_IN_TEXT.findall(text)]
        return list(dict.fromkeys(d for d in found if d))[:_MAX_DECLARED_DOIS]

    @staticmethod
    def _normalize_doi(value: Any) -> Optional[str]:
        if not isinstance(value, str):
            return None
        m = re.search(r"10\.\d{4,9}/\S+", value)
        if not m:
            return None
        return re.sub(r"\.(svg|png)$", "", m.group(0).rstrip(".,;").lower())

    @classmethod
    def _dois_from_cff(cls, cff: Dict[str, Any], catalog_doi: Optional[str] = None) -> Dict[str, Any]:
        def record_dois(rec: Any) -> List[str]:
            if not isinstance(rec, dict):
                return []
            found = [rec.get("doi")] + [
                i.get("value") for i in rec.get("identifiers") or []
                if isinstance(i, dict) and i.get("type") == "doi"
            ]
            return [d for d in (cls._normalize_doi(f) for f in found) if d]

        own = record_dois(cff)
        cited = own + record_dois(cff.get("preferred-citation"))
        for ref in cff.get("references") or []:
            cited += record_dois(ref)
        catalog = cls._normalize_doi(catalog_doi)
        if catalog:
            cited.insert(0, catalog)
        return {"software": own[0] if own else None, "all": list(dict.fromkeys(cited))}

    async def _get_formal_citations(
        self, package: Dict[str, Any], trace: Optional[Dict[str, Any]] = None
    ) -> Optional[int]:
        """Formal academic citations: the larger of OpenAlex's distinct citing
        works and Semantic Scholar's count, or None if every lookup failed
        (not collected, rather than zero). `trace`, if given, records what
        each source returned, for the report (see _citation_evidence).

        OpenAlex counts works citing any declared DOI or any paper titled
        "<name>: ..." (see semantic_scholar.titled); Semantic Scholar is
        asked about the first DOI -- the form most
        software papers take, and how the papers a project never declared
        are found (a conference paper or book chapter about the tool)."""
        trace = {} if trace is None else trace
        doi = package.get("doi")
        dois = package.get("dois") or ([doi] if doi else [])
        name = package.get("name")

        if not dois and not name:
            self.logger.warning("No DOI or name provided for citation lookup")
            return 0

        citations: List[int] = []
        answered = False

        titled: List[Dict[str, Any]] = []
        if name:
            try:
                matches = await self.openalex.title_matches(name)
                if matches is not None:
                    answered = True
                    # A declared paper is already counted by its DOI.
                    titled = [w for w in matches
                              if self._normalize_doi(w.get("doi")) not in dois]
            except Exception as e:
                self.logger.warning(f"OpenAlex title search failed: {e}")
        trace["title_matches"] = titled

        if dois or titled:
            # OpenAlex first (often more comprehensive): distinct works
            # citing any of them, or the best single DOI if the combined
            # query can't be made.
            # 4.1.2 Comprehensive Institutional Tracking groups the citing
            # works by their authors' institutions; a failed lookup leaves
            # this, and no work OpenAlex knows leaves nothing.
            trace["institutions"] = {"failed": True}
            try:
                works = await self.openalex.citing_works(
                    dois, [w["openalex_id"].rsplit("/", 1)[-1] for w in titled])
                trace["openalex"] = works
                if works["count"] is None and not works["failed"]:
                    del trace["institutions"]
                if works["count"] is not None:
                    citations.append(works["count"])
                    answered = True
                    trace["institutions"] = await self.openalex.citing_institutions(
                        works["work_ids"] if works["count"] else [])
                else:
                    trace["title_matches"] = []
                    for d in dois:
                        openalex_data = await self.openalex.get_work_citations(d)
                        if openalex_data.get("status") != "failed":
                            answered = True
                            citations.append(openalex_data.get("cited_by_count", 0))
            except Exception as e:
                self.logger.warning(f"OpenAlex lookup failed: {e}")

        # Semantic Scholar by DOI only. Its title search, a second title
        # source, credited a package with an unrelated "<name>: ..." paper
        # that OpenAlex's search didn't rank; one title source is easier to
        # check and costs a throttled request less per package.
        if dois:
            try:
                ss_data = await self.semantic_scholar.get_citations(dois[0])
                trace["semantic_scholar"] = ss_data
                if ss_data.get("status") != "failed":
                    answered = True
                    citations.append(ss_data.get("citation_count", 0))
            except Exception as e:
                self.logger.warning(f"Semantic Scholar lookup failed: {e}")

        if not answered:
            return None
        # The maximum count found (most authoritative source)
        return max(citations) if citations else 0

    async def _get_informal_mentions(
        self, package: Dict[str, Any], trace: Optional[Dict[str, Any]] = None
    ) -> Optional[int]:
        """Papers in OpenAlex whose title or abstract names the
        software, by its name or the package's `mention_names` if it sets
        them (and, if the package sets `mention_context`, one of those
        terms), or None if the search failed or the name is too common or
        too ambiguous to count -- `trace["mentions"]`'s "too_common" and
        "ambiguous" tell those apart."""
        def terms(key: str) -> List[str]:
            value = package.get(key) or []
            return [t.strip() for t in ([value] if isinstance(value, str) else value)
                    if isinstance(t, str) and t.strip()]

        names = terms("mention_names") or terms("name")
        if not names:
            return 0
        name = " or ".join(names)
        query = " or ".join(f'"{n}"' for n in names)
        context = terms("mention_context")
        try:
            found = await self.openalex.find_mentions(names, context)
        except Exception as e:
            self.logger.warning(f"Error fetching informal mentions: {e}")
            found = None
        if found is None:
            return None
        if found.get("too_common"):
            if trace is not None:
                trace["mentions"] = {"query": query, "names": names, "context": context, **found,
                                     "ambiguous": False}
            return None
        ambiguous = (not context and found["count"] >= AMBIGUOUS_MIN_MATCHES
                     and (found["software_share"] or 0) < AMBIGUOUS_SOFTWARE_SHARE)
        if trace is not None:
            trace["mentions"] = {"query": query, "names": names, "context": context, **found,
                                 "ambiguous": ambiguous}
        if ambiguous:
            self.logger.info(
                f"Informal Mentions not scored for '{name}': {found['count']} papers name it, "
                f"{found['software_share']:.0%} about software")
            return None
        return found["count"]

    async def _get_repo_stats(
        self, client: httpx.AsyncClient, package: Dict[str, Any]
    ) -> Dict[str, int]:
        """Get stars and forks counts (unweighted evidence, not scored)"""
        ref = self.forge.extract_ref(package.get("repo_url", ""))
        if not ref:
            return {"stars": 0, "forks": 0}

        stats = await self.forge.repo_info(client, ref)
        if not stats or stats is COLLECTION_GAP:
            return {"stars": 0, "forks": 0}
        return {"stars": stats.get("stars", 0), "forks": stats.get("forks", 0)}

    async def _get_archive(self, client: httpx.AsyncClient, package: Dict[str, Any]) -> Dict[str, Any]:
        """The repository's latest copy in the Software Heritage archive
        (see SoftwareHeritageClient.latest_archive)."""
        url = re.sub(r"(\.git)?/*$", "", package.get("repo_url") or "")
        ref = self.forge.extract_ref(url)
        if not ref:
            return {"status": "failed"}
        # The archive tells apart the capitalizations a forge treats as one:
        # as the catalog spells it, as the forge does now, and in lower case.
        urls = [url]
        info = await self.forge.repo_info(client, ref)
        name = info.get("full_name") if isinstance(info, dict) else None
        if name and url.endswith(ref):
            urls.append(url[:-len(ref)] + name)
        urls.append(url.lower())
        return await self.software_heritage.latest_archive(list(dict.fromkeys(urls)))

    async def _get_doi_resolutions(
        self, package: Dict[str, Any], trace: Optional[Dict[str, Any]] = None
    ) -> Optional[int]:
        """Downloads plus views of the software's Zenodo record, or None
        when there is nothing to measure (no software DOI, or no Zenodo
        record for it; trace["zenodo"]["status"] says which) or the lookup
        failed. Most projects have no Zenodo record, and scoring that as 0
        cost them 10% of the Citation Score for a channel they don't use."""
        trace = {} if trace is None else trace
        # The software DOI, then any Zenodo DOI the project declares: a
        # CITATION.cff's own DOI is often its paper's, with the
        # Zenodo record only in a README badge.
        candidates = list(dict.fromkeys(
            [package.get("doi")] + [d for d in package.get("dois") or [] if _ZENODO_DOI.fullmatch(d)]))
        candidates = [d for d in candidates if d][:3]

        if not candidates:
            trace["zenodo"] = {"status": "no_doi"}
            return None

        for doi in candidates:
            try:
                stats = await self.zenodo.get_doi_stats(doi)
            except Exception as e:
                self.logger.warning(f"Error fetching DOI stats: {e}")
                return None
            if stats.get("status") == "failed":
                return None
            trace["zenodo"] = {**stats, "doi": doi}
            if stats.get("status") == "found":
                # Combine views and downloads
                return stats.get("downloads", 0) + stats.get("views", 0)
        trace["zenodo"]["doi"] = candidates[0]
        return None

    # Normalization functions (0-100 scale)

    @staticmethod
    def _normalize_citations(count: int) -> float:
        """
        Normalize citation count to 0-100 scale

        Scale:
        - 0 citations = 0
        - 10 citations = 50
        - 100+ citations = 100
        """
        if count <= 0:
            return 0.0

        # Logarithmic scale for citations
        import math

        normalized = min(100, (math.log10(count + 1) / math.log10(101)) * 100)
        return round(normalized, 2)

    @staticmethod
    def _normalize_mentions(count: int) -> float:
        """
        Normalize informal mention count to 0-100 scale

        Scale:
        - 0 mentions = 0
        - 5 mentions = 10
        - 50+ mentions = 100 (linear, 2 points per mention)
        """
        if count <= 0:
            return 0.0

        normalized = min(100, (count / 50) * 100)
        return round(normalized, 2)

    @staticmethod
    def _normalize_dependents(count: int) -> float:
        """
        Normalize dependent package count to 0-100 scale

        Scale:
        - 0 dependents = 0
        - 10 dependents = 50
        - 100+ dependents = 100
        """
        if count <= 0:
            return 0.0

        import math

        normalized = min(100, (math.log10(count + 1) / math.log10(101)) * 100)
        return round(normalized, 2)

    @staticmethod
    def _normalize_dois(count: int) -> float:
        """
        Normalize DOI resolution count to 0-100 scale

        Scale:
        - 0 resolutions = 0
        - 100 resolutions = 67
        - 1000+ resolutions = 100 (logarithmic)
        """
        if count <= 0:
            return 0.0

        import math

        normalized = min(100, (math.log10(count + 1) / math.log10(1001)) * 100)
        return round(normalized, 2)


# Example usage
async def main():
    """Example of using CitationMetricCollector"""

    # Setup logging
    logging.basicConfig(level=logging.INFO)

    # Configuration
    config = {
        "api_credentials": {
            "github": {"token": "your_github_token_here"},  # Replace with real token
            "semantic_scholar": {},
            "openalex": {},
            "zenodo": {},
        },
        "metric_weights": {
            "impact_metrics": {
                "citation": {
                    "sub_metrics": {
                        "formal_citations": 0.4,
                        "informal_mentions": 0.2,
                        "dependent_packages": 0.3,
                        "doi_resolutions": 0.1,
                    }
                }
            }
        },
    }

    # Example package
    package = {
        "name": "numpy",
        "doi": "10.1038/s41586-020-2649-2",  # NumPy's Nature paper
        "repo_url": "https://github.com/numpy/numpy",
    }

    # Collect metrics
    forge = Forge.for_repo("github", package["repo_url"], config["api_credentials"])
    collector = CitationMetricCollector(config, forge)
    results = await collector.collect(package)

    # Display results
    import json

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
