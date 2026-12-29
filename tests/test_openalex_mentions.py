"""Informal Mentions: OpenAlex's count of the papers naming the software."""

import asyncio

import httpx
import pytest

from integrations import openalex
from integrations.openalex import OpenAlexClient

TYPES = ",type:article|preprint|book-chapter|dissertation|review|report"


def _client(monkeypatch, *replies, credentials=None):
    """A client given `replies` in turn; returns it and the requests made."""
    seen = []

    def handler(request):
        seen.append(request)
        reply = replies[len(seen) - 1]
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    real = httpx.AsyncClient
    monkeypatch.setattr(openalex.httpx, "AsyncClient",
                        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(handler)}))
    return OpenAlexClient(credentials or {}), seen


def _works(count, *results):
    return {"meta": {"count": count}, "results": list(results)}


def _find(client, *args):
    return asyncio.run(client.find_mentions(*args))


class TestFilter:
    def test_the_name_as_an_exact_phrase_in_papers(self):
        assert OpenAlexClient.mention_filter("CORSA Metrics") == (
            'title_and_abstract.search.exact:"CORSA Metrics"' + TYPES)

    def test_context_is_part_of_the_search(self):
        assert OpenAlexClient.mention_filter("dakota", ["Sandia", " ", "uncertainty quantification"]) == (
            'title_and_abstract.search.exact:"dakota" AND ("Sandia" OR "uncertainty quantification")' + TYPES)

    def test_any_of_several_names(self):
        assert OpenAlexClient.mention_filter(["TAU", " ", "Tuning and Analysis Utilities"], ["HPC"]) == (
            'title_and_abstract.search.exact:("TAU" OR "Tuning and Analysis Utilities") AND ("HPC")' + TYPES)
        assert OpenAlexClient.mention_filter(["HDF5"]) == OpenAlexClient.mention_filter("HDF5")

    def test_characters_that_would_change_the_query_are_dropped(self):
        assert OpenAlexClient.mention_filter('a"b', ['x|y" OR "z']) == (
            'title_and_abstract.search.exact:"a b" AND ("x y OR z")' + TYPES)


class TestFindMentions:
    def test_count_share_and_most_cited_examples(self, monkeypatch):
        client, seen = _client(monkeypatch, _works(938, {
            "id": "https://openalex.org/W1", "title": "Using HDF5", "publication_year": 2011}), _works(469))
        assert _find(client, "HDF5") == {
            "count": 938, "software_share": 0.5,
            "examples": [{"title": "Using HDF5", "year": 2011, "url": "https://openalex.org/W1"}]}
        assert seen[0].url.params["sort"] == "cited_by_count:desc"
        first, second = (r.url.params["filter"] for r in seen)
        assert second.startswith(first + ",title_and_abstract.search:(") and '"software" OR ' in second

    def test_context_needs_no_share_and_has_no_cap(self, monkeypatch):
        client, seen = _client(monkeypatch, _works(12000))
        found = _find(client, "visit", ["VTK"])
        assert (found["count"], found["software_share"], len(seen)) == (12000, None, 1)

    def test_too_common_is_its_own_result_not_a_failure(self, monkeypatch):
        # The same every run, so the collector doesn't count it as a gap.
        client, seen = _client(monkeypatch, _works(433736))
        assert _find(client, "visit") == {
            "count": None, "too_common": True, "total": 433736, "software_share": None, "examples": []}
        assert len(seen) == 1

    @pytest.mark.parametrize("count,requests", [(0, 1), (19, 1), (20, 2), (10000, 2)])
    def test_the_share_is_asked_for_only_when_it_is_used(self, monkeypatch, count, requests):
        client, seen = _client(monkeypatch, _works(count), _works(1))
        assert _find(client, "x")["count"] == count
        assert len(seen) == requests

    @pytest.mark.parametrize("replies", [
        (httpx.Response(500, text="down"),),
        (_works(50), httpx.Response(429, json={"error": "Rate limit exceeded"})),
        (httpx.Response(200, text="not json"),),
        ({"unexpected": 1},),
    ])
    def test_a_failure_is_none_not_zero(self, monkeypatch, replies):
        client, _ = _client(monkeypatch, *replies)
        assert _find(client, "HDF5") is None

    def test_the_failure_log_has_the_status_and_body(self, monkeypatch, caplog):
        client, _ = _client(monkeypatch, httpx.Response(429, json={"error": "Rate limit exceeded"}))
        _find(client, "HDF5")
        assert "Mention search for 'HDF5' failed: 429" in caplog.text and "Rate limit exceeded" in caplog.text

    def test_an_empty_name_is_not_searched(self, monkeypatch):
        client, seen = _client(monkeypatch)
        assert _find(client, ' " ')["count"] == 0 and not seen


def test_the_key_is_sent_in_a_header_and_never_in_the_url(monkeypatch):
    client, seen = _client(monkeypatch, _works(3), credentials={"api_key": "sekrit", "email": "a@b.c"})
    _find(client, "x")
    assert seen[0].headers["Authorization"] == "Bearer sekrit"
    assert "sekrit" not in str(seen[0].url)


def test_no_key_sends_no_authorization(monkeypatch):
    client, seen = _client(monkeypatch, _works(3))
    _find(client, "x")
    assert "Authorization" not in seen[0].headers
