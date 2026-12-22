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


class TestTitled:
    """A title-search hit is credited only when titled "<name>: ..." (a
    common-word name got 137 citations of an unrelated paper)."""

    @pytest.mark.parametrize("name,title", [
        ("Tool", "Tool: a compilation framework for lifelong program analysis & transformation"),
        ("sparse_dist", "Sparse_DIST: A scalable distributed-memory sparse direct solver"),
        ("fast-kernels", "Fast Kernels: Performance Portable Sparse/Dense Linear Algebra"),
        ("mytool", "MyTool: Asynchronous Hyperparameter Search for Deep Neural Networks"),
        ("ACRONYM", "ACRONYM: A Unified Framework for Foundation and Generative Models"),
    ])
    def test_name_colon_subtitle(self, name, title):
        assert s2.titled(name, title)

    @pytest.mark.parametrize("name,title", [
        ("ACRONYM", "ACRONYM models for developmental toxicity"),
        ("ACRONYM", "Acronym: the life of a colossus"),
        ("ACRONYM", "Acronym : the life of a colossus"),
        ("CodeTool", "CoDetool: An Intelligent Code Analyst"),
        ("Tool", "Numba: a Tool-based Python JIT compiler"),
        ("tool", None),
    ])
    def test_rejects_other_titles(self, name, title):
        assert not s2.titled(name, title)

    def test_title_search_takes_only_a_name_colon_title(self, monkeypatch):
        data = {"data": [{"title": "ACRONYM models for developmental toxicity", "citationCount": 137,
                          "paperId": "x"}]}
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=data))
        assert asyncio.run(client.get_citations(None, "ACRONYM"))["status"] == "not_found"


class TestRetries:
    """Semantic Scholar throttles with 429 and no Retry-After; a refused
    request is retried rather than reported Unavailable (without it 35/78
    packages lost formal citations, 52/78 mentions)."""

    def test_429_is_retried_until_it_succeeds(self, monkeypatch):
        replies = [httpx.Response(429), httpx.Response(503),
                   httpx.Response(200, json={"citationCount": 9, "title": "T", "paperId": "p"})]
        client, seen = _client(monkeypatch, lambda r: replies[len(seen) - 1])
        result = asyncio.run(client.get_citations("10.1/a"))
        assert (result["status"], result["citation_count"], len(seen)) == ("found", 9, 3)

    def test_mentions_survive_a_throttled_page(self, monkeypatch):
        replies = [httpx.Response(429), httpx.Response(200, json={"data": [{"title": "Tool"}]})]
        client, seen = _client(monkeypatch, lambda r: replies[len(seen) - 1])
        assert asyncio.run(client.get_mentions("Tool")) == 1

    def test_backoff_grows_and_gives_up_after_the_last_attempt(self, monkeypatch):
        waits = []

        async def record(seconds):
            waits.append(seconds)
        monkeypatch.setattr(s2, "_backoff", record)
        client, seen = _client(monkeypatch, lambda r: httpx.Response(429))
        assert asyncio.run(client.get_citations("10.1/a"))["status"] == "failed"
        assert len(seen) == s2._ATTEMPTS
        assert waits == [2, 4, 8, 16]

    def test_retry_after_is_honoured_up_to_the_cap(self, monkeypatch):
        waits = []

        async def record(seconds):
            waits.append(seconds)
        monkeypatch.setattr(s2, "_backoff", record)
        replies = [httpx.Response(429, headers={"Retry-After": "7"}),
                   httpx.Response(429, headers={"Retry-After": "3600"})]
        client, seen = _client(monkeypatch, lambda r: replies[len(seen) - 1])
        assert asyncio.run(client.get_citations("10.1/a"))["status"] == "failed"
        assert waits == [7.0] and len(seen) == 2

    def test_not_found_is_not_retried(self, monkeypatch):
        client, seen = _client(monkeypatch, lambda r: httpx.Response(404))
        assert asyncio.run(client.get_citations("10.1/a"))["status"] == "not_found"
        assert len(seen) == 1


def test_api_key_is_sent_on_every_request(monkeypatch):
    seen = []
    real = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": []})
    monkeypatch.setattr(s2.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    client = SemanticScholarClient({"api_key": "k"})
    asyncio.run(client.get_citations("10.1/a", "Tool"))
    asyncio.run(client.get_mentions("Tool"))
    assert seen and all(r.headers.get("x-api-key") == "k" for r in seen)


class TestCommonWordNames:
    """A name that's an ordinary word matches thousands of unrelated papers
    (5,178 for one); that count isn't credited."""

    def test_more_papers_than_the_pages_hold_is_not_collected(self, monkeypatch):
        client, seen = _client(monkeypatch, lambda r: httpx.Response(200, json={
            "total": 250000, "data": [{"title": "ACRONYM"}] * 1000, "token": "t"}))
        assert asyncio.run(client.get_mentions("ACRONYM")) is None
        assert len(seen) == 1

    def test_running_out_of_pages_is_not_collected(self, monkeypatch):
        client, seen = _client(monkeypatch, lambda r: httpx.Response(200, json={
            "data": [{"title": "ACRONYM"}], "token": "t"}))
        assert asyncio.run(client.get_mentions("ACRONYM")) is None
        assert len(seen) == SemanticScholarClient.MENTION_PAGES

    def test_too_common_is_its_own_result_not_a_failure(self, monkeypatch):
        # The same every run, so the collector doesn't count it as a gap.
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json={
            "total": 250000, "data": [], "token": "t"}))
        assert asyncio.run(client.find_mentions("ACRONYM")) == {
            "count": None, "too_common": True, "total": 250000, "software_share": None, "examples": []}

    def test_too_common_without_a_total(self, monkeypatch):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json={
            "data": [{"title": "ACRONYM"}], "token": "t"}))
        assert asyncio.run(client.find_mentions("ACRONYM"))["total"] is None

    def test_a_failed_search_is_still_none(self, monkeypatch):
        async def no_wait(_):
            pass
        monkeypatch.setattr(s2, "_backoff", no_wait)
        client, _ = _client(monkeypatch, lambda r: httpx.Response(429))
        assert asyncio.run(client.find_mentions("ACRONYM")) is None


class TestFailureLog:
    """The 429s carry no Retry-After; the body is the only hint which limit was hit."""

    @pytest.fixture(autouse=True)
    def _no_wait(self, monkeypatch):
        async def no_wait(_):
            pass
        monkeypatch.setattr(s2, "_backoff", no_wait)

    def test_mention_search_logs_status_and_body(self, monkeypatch, caplog):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(
            429, json={"message": "Too Many Requests.", "code": "429"}))
        asyncio.run(client.find_mentions("HDF5"))
        assert "Mention search for 'HDF5' failed: 429" in caplog.text
        assert "Too Many Requests." in caplog.text

    def test_citation_lookups_log_status_and_body(self, monkeypatch, caplog):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(503, text="  upstream\n down " + "x" * 500))
        assert asyncio.run(client.get_citations("10.1/a", "Tool"))["status"] == "failed"
        assert "DOI lookup failed for 10.1/a: 503 'upstream down xxx" in caplog.text
        assert "title search failed for 'Tool': 503" in caplog.text
        assert "x" * 300 not in caplog.text  # cut short

    def test_empty_body_is_just_the_status(self):
        assert s2._failure(httpx.Response(429)) == "429"


class TestFindMentions:
    def _papers(self):
        return {"total": 4, "data": [
            {"paperId": "a", "title": "Dakota: an optimization toolkit", "abstract": "Sandia software.",
             "citationCount": 50, "year": 2010},
            {"paperId": "b", "title": "Climate of North Dakota", "abstract": "Rainfall.", "citationCount": 900},
            {"paperId": "c", "title": "UQ with Dakota", "abstract": "uncertainty quantification at Sandia",
             "citationCount": 5},
            {"paperId": "d", "title": "Nothing here", "abstract": None, "citationCount": 1000},
        ]}

    def test_share_about_software_and_most_cited_examples(self, monkeypatch):
        monkeypatch.setattr(SemanticScholarClient, "MENTION_EXAMPLES", 2)
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=self._papers()))
        found = asyncio.run(client.find_mentions("Dakota"))
        assert found["count"] == 3
        assert found["software_share"] == pytest.approx(1 / 3)  # only the toolkit paper names software
        assert [e["title"] for e in found["examples"]] == ["Climate of North Dakota", "Dakota: an optimization toolkit"]
        assert found["examples"][1] == {"title": "Dakota: an optimization toolkit", "year": 2010,
                                        "url": "https://www.semanticscholar.org/paper/a"}

    def test_context_keeps_only_papers_with_a_term(self, monkeypatch):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json=self._papers()))
        found = asyncio.run(client.find_mentions("Dakota", ["Sandia", "  "]))
        assert found["count"] == 2
        assert {e["title"] for e in found["examples"]} == {"Dakota: an optimization toolkit", "UQ with Dakota"}

    def test_pages_are_added_up(self, monkeypatch):
        pages = [{**self._papers(), "token": "t"}, self._papers()]
        client, seen = _client(monkeypatch, lambda r: httpx.Response(200, json=pages[len(seen) - 1]))
        found = asyncio.run(client.find_mentions("Dakota"))
        assert (len(seen), found["count"]) == (2, 6)

    def test_no_matches(self, monkeypatch):
        client, _ = _client(monkeypatch, lambda r: httpx.Response(200, json={"data": []}))
        assert asyncio.run(client.find_mentions("Dakota")) == {
            "count": 0, "software_share": None, "examples": []}
