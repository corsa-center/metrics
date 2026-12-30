"""Unit tests for CitationMetricCollector DOI discovery (CASS Section 4.1.1)."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from formatters.dashboard import DashboardFormatter

from collectors.impact.citation import CitationMetricCollector
from tests.fakes import FakeForge


@pytest.fixture
def collector():
    c = CitationMetricCollector({"api_credentials": {}}, FakeForge())
    # 4.1.2's lookup follows every OpenAlex count; tests/test_institutions.py covers it.
    c.openalex.citing_institutions = AsyncMock(return_value={
        "institutions": [], "institutions_capped": False, "countries": [], "failed": False})
    # tests/test_doi_tracking.py covers these two.
    c.software_heritage.latest_archive = AsyncMock(return_value={"status": "not_archived"})
    c.datacite.find_software = AsyncMock(return_value={"status": "none"})
    return c


# Trimmed from AMReX's CITATION.cff: a Zenodo concept DOI for the software,
# the JOSS paper as preferred-citation, and two more papers as references.
AMREX_CFF = {
    "title": "AMReX",
    "doi": "10.5281/zenodo.2555438",
    "preferred-citation": {"type": "article", "doi": "10.21105/joss.01370"},
    "references": [
        {"type": "article", "doi": "10.1177/10943420211022811"},
        {"type": "article", "identifiers": [
            {"type": "doi", "value": "https://doi.org/10.1177/10943420241271017"},
            {"type": "url", "value": "https://example.org"},
        ]},
    ],
}


class TestDoisFromCff:
    def test_collects_software_preferred_and_reference_dois(self, collector):
        out = collector._dois_from_cff(AMREX_CFF)
        assert out["software"] == "10.5281/zenodo.2555438"
        assert out["all"] == [
            "10.5281/zenodo.2555438", "10.21105/joss.01370",
            "10.1177/10943420211022811", "10.1177/10943420241271017",
        ]

    def test_catalog_doi_comes_first_and_is_deduplicated(self, collector):
        out = collector._dois_from_cff(AMREX_CFF, "https://doi.org/10.21105/JOSS.01370")
        assert out["all"][0] == "10.21105/joss.01370"
        assert out["all"].count("10.21105/joss.01370") == 1

    def test_no_software_doi(self, collector):
        out = collector._dois_from_cff({"preferred-citation": {"doi": "10.1234/x"}})
        assert out["software"] is None
        assert out["all"] == ["10.1234/x"]

    def test_non_doi_values_are_ignored(self, collector):
        out = collector._dois_from_cff({"doi": "not a doi", "references": ["junk", None]})
        assert out == {"software": None, "all": []}


class TestFormalCitations:
    def _stub(self, collector, distinct, per_doi=0, ss=0):
        collector.openalex.citing_works = AsyncMock(return_value={
            "count": distinct, "work_ids": ["W1"] if distinct is not None else [],
            "unresolved": [], "failed": False})
        collector.openalex.get_work_citations = AsyncMock(return_value={"cited_by_count": per_doi})
        collector.openalex.title_matches = AsyncMock(return_value=[])
        collector.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": ss})

    def test_distinct_citing_works_across_declared_dois(self, collector):
        self._stub(collector, distinct=602, ss=10)
        pkg = {"name": "amrex", "dois": ["10.1/a", "10.1/b"], "doi": "10.1/a"}
        assert asyncio.run(collector._get_formal_citations(pkg)) == 602
        collector.openalex.citing_works.assert_awaited_once_with(["10.1/a", "10.1/b"], [])

    def test_falls_back_to_best_single_doi(self, collector):
        self._stub(collector, distinct=None, per_doi=120)
        pkg = {"name": "amrex", "dois": ["10.1/a", "10.1/b"]}
        assert asyncio.run(collector._get_formal_citations(pkg)) == 120

    def test_semantic_scholar_queried_by_doi_when_declared(self, collector):
        self._stub(collector, distinct=5)
        pkg = {"name": "amrex", "dois": ["10.1/a"]}
        asyncio.run(collector._get_formal_citations(pkg))
        collector.semantic_scholar.get_citations.assert_awaited_once_with("10.1/a")

    def test_no_doi_and_no_paper_titled_after_it_is_zero(self, collector):
        self._stub(collector, distinct=999, ss=7)
        assert asyncio.run(collector._get_formal_citations({"name": "pkg"})) == 0
        collector.openalex.citing_works.assert_not_awaited()
        collector.semantic_scholar.get_citations.assert_not_awaited()


class TestDeclaredDois:
    def test_reads_citation_cff(self, collector):
        import yaml
        collector.forge.files = {"CITATION.cff": yaml.safe_dump(AMREX_CFF)}
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert out["software"] == "10.5281/zenodo.2555438"

    def test_unreadable_or_missing_file(self, collector):
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert (out["software"], out["all"]) == (None, [])
        collector.forge.files = {"CITATION.cff": ": : not yaml ["}
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert (out["software"], out["all"]) == (None, [])


SUNDIALS_CITATIONS_MD = """# Citing SUNDIALS
```bibtex
@article{gardner2022sundials,
  doi       = {10.1145/3539801},
  url       = {https://doi.org/10.1145/3539801}
}
@article{hindmarsh2005sundials,
  doi       = {10.1145/1089014.1089020},
}
```
See also (https://doi.org/10.1145/3594632).
"""


class TestBibtexCitationFileFallback:
    def test_dois_from_text(self, collector):
        assert collector._dois_from_text(SUNDIALS_CITATIONS_MD) == [
            "10.1145/3539801", "10.1145/1089014.1089020", "10.1145/3594632",
        ]

    def test_used_when_there_is_no_citation_cff(self, collector):
        collector.forge.files = {"CITATIONS.md": SUNDIALS_CITATIONS_MD}
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert out["software"] is None
        assert out["all"][0] == "10.1145/3539801"

    def test_dois_from_citation_cff_and_citation_files_are_combined(self, collector):
        import yaml
        collector.forge.files = {"CITATION.cff": yaml.safe_dump(AMREX_CFF),
                                 "CITATIONS.md": SUNDIALS_CITATIONS_MD}
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert out["software"] == "10.5281/zenodo.2555438"
        assert out["all"][:4] == collector._dois_from_cff(AMREX_CFF)["all"]
        assert "10.1145/3539801" in out["all"]
        assert out["sources"]["10.1145/3539801"] == "CITATIONS.md"


class TestCitationEvidence:
    """Where Formal Citations came from (#99)."""

    def test_openalex_count_links_to_the_citing_works(self):
        from collectors.impact.citation import _citation_evidence
        declared = {"all": ["10.1/a", "10.1/b"], "sources": {"10.1/a": "CITATION.cff",
                                                             "10.1/b": "CITATION.cff"}}
        trace = {"openalex": {"count": 602, "work_ids": ["W1", "W2"], "unresolved": []},
                 "semantic_scholar": {"status": "found", "via": "doi", "citation_count": 10,
                                      "title": "AMReX", "year": 2019, "paper_id": "abc"}}
        ev = _citation_evidence(declared, trace, "amrex")
        assert ev["found"][0] == {"text": "602 distinct works citing these 2 DOIs", "path": "OpenAlex",
                                  "url": "https://openalex.org/works?filter=cites:W1|W2"}
        assert ev["found"][1]["url"] == "https://www.semanticscholar.org/paper/abc"
        assert ev["found"][1]["quote"] == "AMReX (2019)"
        assert {"text": "Formal Citations is the larger of these counts."} in ev["notes"]
        assert ev["searched"][0]["paths"][0] == {"path": "10.1/a (from CITATION.cff)",
                                                 "url": "https://doi.org/10.1/a"}

    def test_title_search_is_flagged_and_no_doi_says_where_it_looked(self):
        from collectors.impact.citation import _citation_evidence
        declared = {"all": [], "sources": {}, "looked_in": ["the catalog entry", "CITATION.cff"]}
        trace = {"semantic_scholar": {"status": "found", "via": "title", "query": "tool",
                                      "citation_count": 3, "title": "Some paper", "paper_id": "p"}}
        ev = _citation_evidence(declared, trace, "tool")
        assert "a paper titled “tool: …”, found by a title search" in ev["found"][0]["text"]
        assert any("rests partly or wholly on a title match" in n["text"] for n in ev["notes"])
        assert ev["missing"] == [{"text": "a DOI to look citations up by"}]
        assert ev["searched"] == [{"text": "DOIs looked for in",
                                   "paths": [{"path": "the catalog entry"}, {"path": "CITATION.cff"}]}]

    def test_unresolved_doi_is_named(self):
        from collectors.impact.citation import _citation_evidence
        ev = _citation_evidence({"all": ["10.1/x"], "sources": {}},
                                {"openalex": {"count": None, "work_ids": [], "unresolved": ["10.1/x"]}}, "x")
        assert ev["missing"] == [{"text": "10.1/x in OpenAlex (it has no work for this DOI)"}]


class TestFailedLookupsAreNotCollected:
    def test_every_source_failing_is_none_not_zero(self, collector):
        collector.openalex.citing_works = AsyncMock(return_value={
            "count": None, "work_ids": [], "unresolved": [], "failed": True})
        collector.openalex.get_work_citations = AsyncMock(return_value={"cited_by_count": 0, "status": "failed"})
        collector.openalex.title_matches = AsyncMock(return_value=None)
        collector.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": 0, "status": "failed"})
        assert asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]})) is None

    def test_one_source_answering_is_enough(self, collector):
        collector.openalex.citing_works = AsyncMock(return_value={
            "count": None, "work_ids": [], "unresolved": [], "failed": True})
        collector.openalex.get_work_citations = AsyncMock(return_value={"cited_by_count": 0, "status": "failed"})
        collector.openalex.title_matches = AsyncMock(return_value=None)
        collector.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": 0, "status": "not_found"})
        assert asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]})) == 0


class TestFormalCitationsRow:
    def _data(self, formal, registries=None, downloads=None):
        metrics = {"dimensions": {
            "impact": {"sub_results": {"score": 10.0, "sub_metrics": {"formal_citations": formal}}},
            "ecosystem": {"sub_results": {"collaboration": {
                "registries": registries or [], "package_downloads": downloads or {}}}},
            "quality": {"sub_results": {}}}}
        return DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]

    def test_zero_is_shown(self):
        assert "Formal Citations:</strong> 0</p>" in self._data({"raw_value": 0})

    def test_failed_lookup_is_unavailable_this_run(self):
        assert "Formal Citations:</strong> Unavailable this run" in self._data(
            {"raw_value": None, "not_collected": True})

    def test_downloads_detail_names_each_package(self):
        data = self._data({"raw_value": 1}, downloads={"total": 3, "by_registry": [
            {"ecosystem": "conda", "name": "hdf5", "downloads": 2, "period": "total"},
            {"ecosystem": "conda", "name": "hdf5-static", "downloads": 1, "period": "total"}]})
        assert "hdf5 (conda) 2 (total), hdf5-static (conda) 1 (total)" in data

    def test_reverse_dependency_evidence_names_the_package_behind_each_figure(self):
        from collectors.ecosystem.collaboration import CollaborationCollector
        ev = CollaborationCollector._reverse_dependency_evidence([
            {"name": "hdf5", "ecosystem": "spack", "dependent_packages": 222, "dependent_repos": 0},
            {"name": "hdf5", "ecosystem": "conda", "dependent_packages": 176, "dependent_repos": 1709,
             "registry_url": "https://anaconda.org/anaconda/hdf5"}])
        assert ev["found"] == [
            {"text": "222 dependent packages", "path": "hdf5 (spack)", "url": None},
            {"text": "1,709 dependent repositories", "path": "hdf5 (conda)",
             "url": "https://anaconda.org/anaconda/hdf5"}]


def test_semantic_scholar_without_the_paper_says_so():
    from collectors.impact.citation import _citation_evidence
    ev = _citation_evidence({"all": ["10.1/a"], "sources": {}},
                            {"semantic_scholar": {"status": "not_found", "citation_count": 0}}, "x")
    assert {"text": "a paper for the first DOI in Semantic Scholar"} in ev["missing"]


class TestMentionsAndDoiResolutions:
    def test_failed_mentions_search_is_not_collected(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=None)
        assert asyncio.run(collector._get_informal_mentions({"name": "x"})) is None

    def test_failed_zenodo_lookup_is_not_collected(self, collector):
        collector.zenodo.get_doi_stats = AsyncMock(return_value={"downloads": 0, "views": 0, "status": "failed"})
        assert asyncio.run(collector._get_doi_resolutions({"doi": "10.5281/zenodo.1"})) is None

    def test_mentions_evidence_links_the_search(self):
        from collectors.impact.citation import _mentions_evidence
        ev = _mentions_evidence({"query": '"AMReX"', "count": 42})
        assert ev["found"][0]["text"] == '42 papers whose title or abstract contains "AMReX"'
        assert ev["found"][0]["url"].startswith(
            "https://openalex.org/works?filter=title_and_abstract.search.exact%3A%22AMReX%22%2Ctype")

    def test_zenodo_evidence_names_the_record_or_its_absence(self):
        from collectors.impact.citation import _zenodo_evidence
        found = _zenodo_evidence({"status": "found", "record_id": 7, "downloads": 5, "views": 9, "doi": "d"})
        assert found["found"][0]["url"] == "https://zenodo.org/records/7"
        assert _zenodo_evidence({"status": "not_found", "doi": "10.1/x"}) == {
            "missing": [{"text": "a Zenodo record for 10.1/x"}]}


MYTOOL_README = """# Why MyTool?
## Example 3
   Refer to the original article: https://doi.org/10.1016/j.advwatres.2022.104180

# Reference:
1. Doe, J. et al. "MyTool: A software for forward and inverse uncertainty quantification." SoftwareX 31 (2025): 102232. (https://doi-org.example.org/10.1016/j.softx.2025.102232)
3. Doe, J. et al. A novel conditional generative model. Journal of Hydrology (https://doi.org/10.1016/j.jhydrol.2024.132323)
"""

PROFILER_README = """# Profiler
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.4466219.svg)](https://doi.org/10.5281/zenodo.4466219)

## Introduction
Built on another toolkit (doi: 10.1177/1094342006064482).

## Citations

For citing, please use:

Roe R. et al. "Performance analysis and data reduction". IJHPCA. doi: 10.1177/10943420251316253

## Releases
See doi 10.9999/not-a-citation.
"""


class TestDoiDiscovery:
    """DOIs a project declares anywhere it may (a lower-case citation.cff,
    a README line naming the package, a README citation section, and the
    catalog's list were all missed)."""

    def test_citation_cff_in_any_casing(self, collector):
        collector.forge.files = {"citation.cff": "doi: 10.1145/3732775.3733572\n"}
        out = asyncio.run(collector._declared_dois({"repo_url": "https://github.com/o/r"}))
        assert out["all"] == ["10.1145/3732775.3733572"]
        assert out["sources"]["10.1145/3732775.3733572"] == "citation.cff"

    def test_readme_line_naming_the_package(self, collector):
        assert collector._dois_from_readme(MYTOOL_README, "MyTool") == ["10.1016/j.softx.2025.102232"]

    def test_readme_citation_section_and_zenodo_badge(self, collector):
        assert collector._dois_from_readme(PROFILER_README, "Profiler") == [
            "10.5281/zenodo.4466219", "10.1177/10943420251316253"]

    def test_rst_citation_heading(self, collector):
        readme = "Citing\n======\n\nPlease cite doi:10.1234/x.\n\nUsage\n-----\nSee 10.1234/y.\n"
        assert collector._dois_from_readme(readme, "pkg") == ["10.1234/x"]

    def test_readme_is_read_and_zenodo_doi_is_the_software_doi(self, collector):
        collector.forge.files = {"README.md": PROFILER_README}
        out = asyncio.run(collector._declared_dois({"name": "Profiler", "repo_url": "https://github.com/o/r"}))
        assert out["software"] == "10.5281/zenodo.4466219"
        assert out["sources"]["10.1177/10943420251316253"] == "README.md"

    def test_catalog_doi_and_dois_come_first(self, collector):
        import yaml
        collector.forge.files = {"CITATION.cff": yaml.safe_dump(AMREX_CFF)}
        out = asyncio.run(collector._declared_dois({
            "repo_url": "https://github.com/o/r", "doi": "10.9999/sw",
            "dois": ["https://doi.org/10.1109/CONF.2004.1234567", "junk"]}))
        assert out["all"][:2] == ["10.9999/sw", "10.1109/conf.2004.1234567"]
        assert out["software"] == "10.9999/sw"
        assert "10.21105/joss.01370" in out["all"]


class TestTitleMatchedPapers:
    def _stub(self, collector, titled, count=6155):
        collector.openalex.title_matches = AsyncMock(return_value=titled)
        collector.openalex.citing_works = AsyncMock(side_effect=lambda dois, ids: {
            "count": count, "work_ids": ["W0"] * len(dois) + ids, "unresolved": [], "failed": False})
        collector.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": 0,
                                                                           "status": "failed"})

    TOOL = {"openalex_id": "https://openalex.org/W1", "doi": "https://doi.org/10.1109/conf.2004.1234567",
            "title": "Tool: a compilation framework", "publication_year": 2004}

    def test_paper_titled_after_the_package_is_counted_without_a_doi(self, collector):
        self._stub(collector, [self.TOOL])
        trace = {}
        assert asyncio.run(collector._get_formal_citations({"name": "Tool", "dois": []}, trace)) == 6155
        collector.openalex.citing_works.assert_awaited_once_with([], ["W1"])
        ev = _citation_evidence_for(trace, "Tool")
        assert ev["found"][0]["text"] == "6,155 distinct works citing 1 paper found by title"
        assert any("rests partly or wholly on a title match" in n["text"] for n in ev["notes"])

    def test_title_match_is_added_to_declared_dois(self, collector):
        self._stub(collector, [self.TOOL], count=190)
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "Tool", "dois": ["10.1/joss"]}, trace))
        collector.openalex.citing_works.assert_awaited_once_with(["10.1/joss"], ["W1"])
        assert _citation_evidence_for(trace, "Tool")["found"][0]["text"] == (
            "190 distinct works citing 1 declared DOI and 1 paper found by title")

    def test_declared_paper_is_not_counted_twice(self, collector):
        self._stub(collector, [self.TOOL])
        trace = {}
        asyncio.run(collector._get_formal_citations(
            {"name": "Tool", "dois": ["10.1109/conf.2004.1234567"]}, trace))
        collector.openalex.citing_works.assert_awaited_once_with(["10.1109/conf.2004.1234567"], [])
        assert trace["title_matches"] == []

    def test_openalex_title_matches_filter_on_name_colon(self):
        from integrations.openalex import OpenAlexClient
        client = OpenAlexClient({})
        client.search_works = AsyncMock(return_value=[
            {"title": "ACRONYM models for developmental toxicity", "openalex_id": "W1"},
            {"title": "Acronym : the life of a colossus", "openalex_id": "W2"},
            {"title": "ACRONYM: A Unified Framework", "openalex_id": "W3"}])
        assert [w["openalex_id"] for w in asyncio.run(client.title_matches("ACRONYM"))] == ["W3"]
        client.search_works = AsyncMock(return_value=None)
        assert asyncio.run(client.title_matches("ACRONYM")) is None


def _citation_evidence_for(trace, name):
    from collectors.impact.citation import _citation_evidence
    return _citation_evidence({"all": [], "sources": {}}, trace, name)


def _collect(collector, zenodo=None, mentions=None):
    """collect() with every source stubbed."""
    collector.openalex.title_matches = AsyncMock(return_value=[])
    collector.openalex.citing_works = AsyncMock(return_value={
        "count": 50, "work_ids": ["W1"], "unresolved": [], "failed": False})
    collector.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": 0,
                                                                       "status": "not_found"})
    collector.openalex.find_mentions = AsyncMock(
        return_value=mentions or {"count": 10, "software_share": 0.9, "examples": []})
    collector.zenodo.get_doi_stats = AsyncMock(return_value=zenodo or {"status": "not_found"})
    collector.forge.repo_info_data = {"stars": 5, "forks": 900}
    return asyncio.run(collector.collect({"name": "p", "repo_url": "https://github.com/o/r",
                                          "doi": "10.5281/zenodo.1"}))


class TestScoredInputs:
    def test_no_zenodo_record_is_left_out_not_zero(self, collector):
        result = _collect(collector)
        dois = result["sub_metrics"]["doi_resolutions"]
        assert dois["raw_value"] is None and dois["not_collected"] and dois["no_record"]
        formal = collector._normalize_citations(50)
        mentions = collector._normalize_mentions(10)
        assert result["score"] == round((formal * 0.4 + mentions * 0.2) / 0.6, 2)

    def test_no_doi_is_left_out(self, collector):
        trace = {}
        assert asyncio.run(collector._get_doi_resolutions({"name": "p"}, trace)) is None
        assert trace["zenodo"] == {"status": "no_doi"}

    def test_zenodo_record_is_scored(self, collector):
        result = _collect(collector, {"status": "found", "downloads": 600, "views": 400, "record_id": 1})
        assert result["sub_metrics"]["doi_resolutions"]["raw_value"] == 1000
        assert "no_record" not in result["sub_metrics"]["doi_resolutions"]

    def test_forks_are_evidence_not_dependent_packages(self, collector):
        result = _collect(collector)
        assert result["repo_stats"]["forks"] == 900
        dependents = result["sub_metrics"]["dependent_packages"]
        assert dependents["raw_value"] is None and dependents["not_collected"]

    def test_dependents_come_from_collaborations_registries(self, collector):
        from collectors.impact.citation import credit_dependents
        result = _collect(collector)
        credited = credit_dependents(result, {"registries": [
            {"ecosystem": "spack", "dependent_packages": 52, "dependent_repos": 0},
            {"ecosystem": "conda", "dependent_packages": 3, "dependent_repos": 0}]})
        dependents = credited["sub_metrics"]["dependent_packages"]
        assert dependents == {"raw_value": 52, "weight": 0.3,
                              "normalized_score": collector._normalize_dependents(52)}
        formal = collector._normalize_citations(50)
        mentions = collector._normalize_mentions(10)
        assert credited["score"] == round(
            (formal * 0.4 + mentions * 0.2 + dependents["normalized_score"] * 0.3) / 0.9, 2)

    def test_no_registry_entry_is_zero_dependents(self, collector):
        from collectors.impact.citation import credit_dependents
        credited = credit_dependents(_collect(collector), {"registries": []})
        assert credited["sub_metrics"]["dependent_packages"]["raw_value"] == 0

    def test_failed_registry_lookup_leaves_dependents_not_collected(self, collector):
        # A registry that didn't answer may have held the dependents.
        from collectors.impact.citation import credit_dependents
        result = _collect(collector)
        gap = {"registries": [], "overall_score": {"sub_scores": {
            "advanced_dependency_analysis": {"not_collected": True}}}}
        assert credit_dependents(result, gap) is result

    def test_dependents_found_despite_a_failed_lookup_still_count(self, collector):
        from collectors.impact.citation import credit_dependents
        partial = {"registries": [{"dependent_packages": 12}], "overall_score": {"sub_scores": {
            "advanced_dependency_analysis": {"not_collected": True}}}}
        credited = credit_dependents(_collect(collector), partial)
        assert credited["sub_metrics"]["dependent_packages"]["raw_value"] == 12

    def test_without_collaboration_dependents_stay_not_collected(self, collector):
        from collectors.impact.citation import credit_dependents
        result = _collect(collector)
        assert credit_dependents(result, None) is result

    def test_impact_dimension_takes_dependents_from_ecosystem(self, collector):
        from collectors.impact.dimension import ImpactDimensionCollector
        citation = _collect(collector)
        impact = {"dimension": "impact", "score": citation["score"], "sub_results": citation,
                  "score_components": {"citation": citation["score"]}}
        ecosystem = {"sub_results": {"collaboration": {"registries": [{"dependent_packages": 100}]}}}
        out = ImpactDimensionCollector({}).credit_dependents(impact, ecosystem)
        assert out["sub_results"]["sub_metrics"]["dependent_packages"]["raw_value"] == 100
        assert out["score"] == out["score_components"]["citation"] > citation["score"]
        placeholder = {"dimension": "impact", "score": 0.0}
        assert ImpactDimensionCollector({}).credit_dependents(placeholder, ecosystem) is placeholder


class TestTooCommonNames:
    """A name more papers contain than can be read is not measurable, the
    same every run: not a gap shown as "Unavailable this run"."""

    TOO_COMMON = {"count": None, "too_common": True, "total": 250000, "software_share": None,
                  "examples": []}

    def test_left_out_of_the_score_as_not_measurable(self, collector):
        result = _collect(collector, mentions=self.TOO_COMMON)
        mentions = result["sub_metrics"]["informal_mentions"]
        assert mentions["not_measurable"] == "too_common"
        assert "not_collected" not in mentions and mentions["normalized_score"] is None
        assert result["score"] == round(collector._normalize_citations(50), 2)

    def test_evidence_says_how_many_papers(self, collector):
        evidence = _collect(collector, mentions=self.TOO_COMMON)["row_evidence"]["informal_mentions"]
        missing = evidence["evidence"]["missing"][0]
        assert "250,000 papers contain \"p\"" in missing["text"]
        assert missing["url"] == "https://openalex.org/works?filter=title_and_abstract.search.exact%3A%22p%22%2Ctype%3Aarticle%7Cpreprint%7Cbook-chapter%7Cdissertation%7Creview%7Creport"
        assert "mention_context" in evidence["evidence"]["notes"][0]["text"]

    def test_row(self):
        metrics = {"dimensions": {
            "impact": {"sub_results": {"score": 10.0, "sub_metrics": {
                "formal_citations": {"raw_value": 1},
                "informal_mentions": {"raw_value": None, "normalized_score": None,
                                      "not_measurable": "too_common"}}}},
            "ecosystem": {"sub_results": {}}, "quality": {"sub_results": {}}}}
        data = DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]
        assert ("Informal Mentions:</strong> Not measurable: over 10,000 papers contain the name, "
                "too many to count</p>") in data
        assert "Unavailable this run" not in data


class TestImpactRows:
    def _data(self, sub_metrics, collaboration):
        metrics = {"dimensions": {
            "impact": {"sub_results": {"score": 10.0, "sub_metrics": sub_metrics}},
            "ecosystem": {"sub_results": {"collaboration": collaboration}},
            "quality": {"sub_results": {}}}}
        return DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]

    def test_zero_dependent_repositories_is_not_shown(self):
        data = self._data({"formal_citations": {"raw_value": 1}}, {"registries": [
            {"ecosystem": "spack", "name": "tool", "dependent_packages": 52, "dependent_repos": 0}]})
        assert "Reverse-Dependency Analysis:</strong> 52 dependent packages</p>" in data

    def test_source_dependents_are_shown(self):
        data = self._data({"formal_citations": {"raw_value": 1}}, {
            "registries": [{"ecosystem": "spack", "name": "x", "dependent_packages": 2, "dependent_repos": 0}],
            "source_dependents": {"count": 14}})
        assert "2 dependent packages, 14 dependent repositories" in data

    def test_no_zenodo_record_has_no_unavailable_row(self):
        data = self._data({"formal_citations": {"raw_value": 1}, "doi_resolutions": {
            "raw_value": None, "not_collected": True, "no_record": True}}, {})
        assert "DOI Resolutions" not in data
        data = self._data({"formal_citations": {"raw_value": 1}, "doi_resolutions": {
            "raw_value": None, "not_collected": True}}, {})
        assert "DOI Resolutions:</strong> Unavailable this run" in data


def test_zenodo_doi_from_the_readme_is_tried_after_the_software_doi(collector):
    collector.zenodo.get_doi_stats = AsyncMock(side_effect=lambda doi: (
        {"status": "found", "downloads": 3, "views": 4, "record_id": 1}
        if doi == "10.5281/zenodo.5" else {"status": "not_found"}))
    trace = {}
    pkg = {"doi": "10.1145/3732775.3733572", "dois": ["10.1145/3732775.3733572", "10.5281/zenodo.5"]}
    assert asyncio.run(collector._get_doi_resolutions(pkg, trace)) == 7
    assert trace["zenodo"]["doi"] == "10.5281/zenodo.5"


def _found(count, share, examples=()):
    return {"count": count, "software_share": share, "examples": list(examples)}


class TestAmbiguousNames:
    """A name most of whose matches aren't about software isn't scored
    unless the package says how to tell its papers apart (#157)."""

    def test_an_ambiguous_name_is_not_scored(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=_found(5707, 0.04))
        trace = {}
        assert asyncio.run(collector._get_informal_mentions({"name": "dakota"}, trace)) is None
        assert trace["mentions"]["ambiguous"] is True

    def test_a_distinctive_name_is_counted(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=_found(439, 0.79))
        trace = {}
        assert asyncio.run(collector._get_informal_mentions({"name": "kokkos"}, trace)) == 439
        assert trace["mentions"]["ambiguous"] is False

    @pytest.mark.parametrize("share,ambiguous", [(0.30, True), (0.39, True), (0.40, False), (0.46, False)])
    def test_the_boundary_is_40_percent(self, collector, share, ambiguous):
        # StFT measured 30% (its name also matches "STFT"); gasnet 46%.
        collector.openalex.find_mentions = AsyncMock(return_value=_found(500, share))
        trace = {}
        asyncio.run(collector._get_informal_mentions({"name": "x"}, trace))
        assert trace["mentions"]["ambiguous"] is ambiguous

    def test_a_few_matches_are_too_few_to_judge(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=_found(12, 0.0))
        assert asyncio.run(collector._get_informal_mentions({"name": "ytopt"})) == 12

    def test_context_is_passed_and_always_counted(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=_found(38, 0.1))
        package = {"name": "dakota", "mention_context": ["Sandia", " ", 7, "uncertainty quantification"]}
        assert asyncio.run(collector._get_informal_mentions(package)) == 38
        collector.openalex.find_mentions.assert_awaited_once_with(
            ["dakota"], ["Sandia", "uncertainty quantification"])

    def test_a_single_context_string_is_accepted(self, collector):
        collector.openalex.find_mentions = AsyncMock(return_value=_found(5, 1.0))
        asyncio.run(collector._get_informal_mentions({"name": "legion", "mention_context": "Regent"}))
        collector.openalex.find_mentions.assert_awaited_once_with(["legion"], ["Regent"])

    def test_mention_names_replace_the_catalog_name(self, collector):
        from collectors.impact.citation import _mentions_evidence
        collector.openalex.find_mentions = AsyncMock(return_value=_found(900, 0.9))
        trace = {}
        package = {"name": "ompi", "mention_names": ["Open MPI", " ", "OpenMPI"]}
        assert asyncio.run(collector._get_informal_mentions(package, trace)) == 900
        collector.openalex.find_mentions.assert_awaited_once_with(["Open MPI", "OpenMPI"], [])
        found = _mentions_evidence(trace["mentions"])["found"][0]
        assert found["text"].endswith('contains "Open MPI" or "OpenMPI"')
        assert "%28%22Open%20MPI%22%20OR%20%22OpenMPI%22%29" in found["url"]

    def test_collect_marks_it_not_measurable_and_leaves_it_out(self, collector):
        result = _collect(collector, mentions=_found(5707, 0.04))
        informal = result["sub_metrics"]["informal_mentions"]
        assert informal["not_measurable"] == "ambiguous_name"
        assert "not_collected" not in informal and informal["normalized_score"] is None

    def test_ambiguous_evidence_says_why_and_how_to_fix_it(self):
        from collectors.impact.citation import _mentions_evidence
        ev = _mentions_evidence({"query": '"dakota"', "count": 5707, "software_share": 0.04,
                                 "ambiguous": True, "examples": [
                                     {"title": "North Dakota Climate", "year": 2019, "url": "https://s/1"}]})
        assert "only 4% mention software" in ev["missing"][0]["text"]
        assert "mention_context" in ev["notes"][0]["text"]
        assert ev["searched"][0]["paths"] == [{"path": "North Dakota Climate (2019)", "url": "https://s/1"}]

    def test_evidence_names_the_context(self):
        from collectors.impact.citation import _mentions_evidence
        ev = _mentions_evidence({"query": '"dakota"', "count": 38, "context": ["Sandia", "UQ"]})
        assert ev["found"][0]["text"] == '38 papers whose title or abstract contains "dakota" and one of Sandia, UQ'
        assert "Sandia" in ev["found"][0]["url"]  # the link runs the same search

    def test_the_row_says_not_measurable(self):
        metrics = {"dimensions": {"impact": {"sub_results": {"sub_metrics": {
            "informal_mentions": {"raw_value": None, "normalized_score": None,
                                  "not_measurable": "ambiguous_name"}}}}}}
        html = DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]
        assert "<strong>Informal Mentions:</strong> Not measurable: the name matches" in html
