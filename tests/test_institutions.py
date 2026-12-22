"""4.1.2 Comprehensive Institutional Tracking: the institutions and
countries of the authors of the works citing a project, from OpenAlex."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from collectors.impact.citation import CitationMetricCollector, _institutions_evidence
from formatters.dashboard import DashboardFormatter
from integrations import openalex
from integrations.openalex import OpenAlexClient
from tests.fakes import FakeForge


def _groups(*names, prefix="https://openalex.org/I"):
    return {"meta": {"groups_count": len(names)}, "group_by": [
        {"key": f"{prefix}{n}", "key_display_name": f"Inst {n}", "count": 100 - n} for n in names]}


def _client(monkeypatch, handler):
    requests = []
    real = httpx.AsyncClient

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda r: requests.append(r) or handler(r))
        return real(**kwargs)

    monkeypatch.setattr(openalex.httpx, "AsyncClient", client)
    return OpenAlexClient({}), requests


class TestCitingInstitutions:
    def test_groups_by_institution_and_country(self, monkeypatch):
        def handler(request):
            if request.url.params["group_by"] == "authorships.countries":
                return httpx.Response(200, json={"group_by": [
                    {"key": "https://openalex.org/countries/US", "key_display_name": "United States", "count": 9},
                    {"key": "unknown", "key_display_name": "unknown", "count": 3}]})
            return httpx.Response(200, json=_groups(1, 2))
        client, requests = _client(monkeypatch, handler)
        out = asyncio.run(client.citing_institutions(["W1", "W2"]))
        assert out == {
            "institutions": [{"id": "I1", "name": "Inst 1", "works": 99}, {"id": "I2", "name": "Inst 2", "works": 98}],
            "institutions_capped": False,
            "countries": [{"code": "US", "name": "United States", "works": 9}],
            "failed": False}
        assert {r.url.params["filter"] for r in requests} == {"cites:W1|W2"}

    def test_a_full_page_may_have_more(self, monkeypatch):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=_groups(*range(200))))
        assert asyncio.run(client.citing_institutions(["W1"]))["institutions_capped"] is True

    @pytest.mark.parametrize("response", [httpx.Response(429), httpx.Response(500)])
    def test_a_failed_request_is_failed_not_empty(self, monkeypatch, response):
        client, _ = _client(monkeypatch, lambda r: response)
        out = asyncio.run(client.citing_institutions(["W1"]))
        assert out["failed"] is True and out["institutions"] == []

    def test_no_works_makes_no_request(self, monkeypatch):
        client, requests = _client(monkeypatch, lambda r: httpx.Response(200, json=_groups(1)))
        assert asyncio.run(client.citing_institutions([]))["institutions"] == []
        assert requests == []


GROUPED = {"institutions": [{"id": "I1", "name": "Oak Ridge National Laboratory", "works": 92},
                            {"id": "I2", "name": "Sandia National Laboratories", "works": 78}],
           "institutions_capped": False,
           "countries": [{"code": "US", "name": "United States", "works": 150}], "failed": False}


@pytest.fixture
def collector():
    c = CitationMetricCollector({"api_credentials": {}}, FakeForge())
    c.openalex.citing_institutions = AsyncMock(return_value=GROUPED)
    c.openalex.title_matches = AsyncMock(return_value=[])
    c.openalex.get_work_citations = AsyncMock(return_value={"cited_by_count": 0, "status": "failed"})
    c.semantic_scholar.get_citations = AsyncMock(return_value={"citation_count": 5, "status": "found"})
    return c


def _works(count, ids=("W1",), failed=False):
    return AsyncMock(return_value={"count": count, "work_ids": list(ids), "unresolved": [], "failed": failed})


class TestCollector:
    def test_groups_the_citing_works(self, collector):
        collector.openalex.citing_works = _works(170, ["W1", "W2"])
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]}, trace))
        collector.openalex.citing_institutions.assert_awaited_once_with(["W1", "W2"])
        assert trace["institutions"] == GROUPED

    def test_no_citing_works_makes_no_lookup(self, collector):
        collector.openalex.citing_works = _works(0)
        collector.openalex.citing_institutions = OpenAlexClient({}).citing_institutions
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]}, trace))
        assert trace["institutions"]["institutions"] == [] and not trace["institutions"]["failed"]

    def test_a_failed_count_is_failed(self, collector):
        collector.openalex.citing_works = _works(None, [], failed=True)
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]}, trace))
        assert trace["institutions"] == {"failed": True}

    def test_an_exception_is_failed(self, collector):
        collector.openalex.citing_works = AsyncMock(side_effect=RuntimeError("boom"))
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]}, trace))
        assert trace["institutions"] == {"failed": True}

    def test_no_doi_openalex_knows_leaves_nothing(self, collector):
        collector.openalex.citing_works = _works(None, [])
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x", "dois": ["10.1/a"]}, trace))
        assert "institutions" not in trace

    def test_a_titled_paper_is_grouped_too(self, collector):
        collector.openalex.title_matches = AsyncMock(return_value=[
            {"openalex_id": "https://openalex.org/W9", "doi": None, "title": "x: a tool"}])
        collector.openalex.citing_works = _works(40, ["W9"])
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x"}, trace))
        collector.openalex.citing_institutions.assert_awaited_once_with(["W9"])

    def test_no_doi_leaves_nothing(self, collector):
        trace = {}
        asyncio.run(collector._get_formal_citations({"name": "x"}, trace))
        assert "institutions" not in trace


class TestEvidence:
    def test_links_the_citing_works_and_top_institutions(self):
        ev = _institutions_evidence({"openalex": {"count": 170, "work_ids": ["W1", "W2"]},
                                     "institutions": GROUPED})
        assert ev["found"][0]["url"] == "https://openalex.org/works?filter=cites:W1|W2"
        assert ev["found"][1] == {"text": "", "path": "Oak Ridge National Laboratory (92 citing works)",
                                  "url": "https://openalex.org/I1"}
        assert not any("200" in n["text"] for n in ev["notes"])

    def test_capped_says_there_may_be_more(self):
        ev = _institutions_evidence({"openalex": {"count": 9000, "work_ids": ["W1"]},
                                     "institutions": {**GROUPED, "institutions_capped": True}})
        assert any("first 200" in n["text"] for n in ev["notes"])

    def test_no_doi(self):
        ev = _institutions_evidence({})
        assert "a paper OpenAlex has a work for" in ev["missing"][0]["text"]


def _section(citing_institutions="absent", formal=None):
    sub = {"score": 10.0, "sub_metrics": {"formal_citations": formal or {"raw_value": 170}}}
    if citing_institutions != "absent":
        sub["citing_institutions"] = citing_institutions
    metrics = {"dimensions": {"impact": {"sub_results": sub}}}
    return DashboardFormatter().format(metrics, {})["impact"]["field_research"]["data"]


def _row(html):
    line = next(l for l in html.split("\n") if "Comprehensive Institutional Tracking:" in l)
    return line.split("</strong> ", 1)[1].removesuffix("</p>")


class TestRow:
    def test_counts_and_top_institutions(self):
        html = _section(GROUPED)
        assert _row(html) == "2 institutions in 1 country"
        assert "Most citing works: Oak Ridge National Laboratory (92), Sandia National Laboratories (78)" in html

    def test_capped(self):
        many = {**GROUPED, "institutions": GROUPED["institutions"] * 100, "institutions_capped": True,
                "countries": GROUPED["countries"] * 3}
        assert _row(_section(many)) == "200+ institutions in 3 countries"

    def test_no_doi(self):
        assert _row(_section(None)).startswith("Not measured: needs a paper OpenAlex has a work for")

    def test_failed(self):
        assert _row(_section({"failed": True})) == "Unavailable this run"

    def test_no_citing_works(self):
        empty = {"institutions": [], "institutions_capped": False, "countries": [], "failed": False}
        assert _row(_section(empty)) == "No citing works with a known institution in OpenAlex"

    def test_unscored_and_other_rows_stubbed(self):
        html = _section(GROUPED)
        assert "✓" not in html and "✗" not in html
        assert "<strong>Score:</strong> Not collected" in html
        assert html.count("Not yet implemented") == 2

    def test_results_without_the_key_leave_the_stub(self):
        assert _section() is None

    def test_institution_names_are_escaped(self):
        evil = {**GROUPED, "institutions": [{"id": "I1", "name": "<b>x</b>", "works": 1}]}
        html = _section(evil)
        assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html
