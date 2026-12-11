"""Semantic Scholar searches count only papers that name the package."""

import asyncio

import httpx
import pytest

import integrations.semantic_scholar as s2
from integrations.semantic_scholar import SemanticScholarClient, names


def _client(monkeypatch, handler):
    """A client whose requests go to `handler`; returns it and the requests made."""
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(s2.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(record), **kw))
    return SemanticScholarClient({}), seen


class TestNames:
    @pytest.mark.parametrize("name,text", [
        ("AMReX", "AMReX: a framework for block-structured AMR"),
        ("AMReX", "Using amrex for combustion"),
        ("CORSA Metrics Dashboard", "the corsa-metrics dashboard"),
    ])
    def test_whole_phrase_any_case_or_separator(self, name, text):
        assert names(name, text)

    @pytest.mark.parametrize("name,text", [
        ("CORSA Metrics Dashboard", "A metrics dashboard for software quality"),
        ("AMReX", "AMReXX is something else"),
        ("HDF5", None),
    ])
    def test_rejects_partial_or_missing(self, name, text):
        assert not names(name, text)


class TestMentions:
    def test_unrelated_relevance_hits_count_zero(self, monkeypatch):
        papers = [{"title": "Software metrics dashboards", "abstract": "A dashboard of metrics."}] * 50
        client, seen = _client(monkeypatch, lambda r: httpx.Response(200, json={"total": 50, "data": papers}))
        assert asyncio.run(client.get_mentions("CORSA Metrics Dashboard")) == 0
        assert seen[0].url.path.endswith("/paper/search/bulk")
        assert seen[0].url.params["query"] == '"CORSA Metrics Dashboard"'

    def test_counts_title_or_abstract_matches_across_pages(self, monkeypatch):
        pages = [
            {"data": [{"title": "AMReX paper", "abstract": None},
                      {"title": "Other", "abstract": "built on amrex"},
                      {"title": "Other", "abstract": "nothing"}], "token": "t1"},
            {"data": [{"title": "More AMReX", "abstract": ""}]},
        ]
        client, seen = _client(monkeypatch, lambda r: httpx.Response(200, json=pages[len(seen) - 1]))
        assert asyncio.run(client.get_mentions("AMReX")) == 3
        assert seen[1].url.params["token"] == "t1"

    def test_failed_search_is_none(self, monkeypatch):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(429))
        assert asyncio.run(client.get_mentions("AMReX")) is None


class TestTitleSearch:
    def test_top_hit_that_does_not_name_the_package_is_not_found(self, monkeypatch):
        data = {"data": [{"title": "Dashboards for metrics", "citationCount": 900, "paperId": "x"}]}
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=data))
        result = asyncio.run(client.get_citations(None, "CORSA Metrics Dashboard"))
        assert result == {"citation_count": 0, "status": "not_found"}

    def test_first_hit_that_names_the_package_is_used(self, monkeypatch):
        data = {"data": [{"title": "Unrelated", "citationCount": 900, "paperId": "x"},
                         {"title": "AMReX: block-structured AMR", "citationCount": 12, "paperId": "y"}]}
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=data))
        result = asyncio.run(client.get_citations(None, "AMReX"))
        assert (result["status"], result["citation_count"], result["paper_id"]) == ("found", 12, "y")
