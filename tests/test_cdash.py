"""Tests for collectors/cdash.py (issue #123)."""

import asyncio
import json

import httpx
import pytest

from collectors import cdash

URL = "https://my.cdash.org/index.php?project=HDF5"


def _builds(*file_counts):
    return {"data": {"project": {"builds": {"edges": [
        {"node": {"files": {"edges": [{"node": {"id": str(i)}} for i in range(n)]}}}
        for n in file_counts
    ]}}}}


def _run(monkeypatch, handler, url=URL):
    """clang_tidy_metrics(url) with every request answered by handler."""
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    real = httpx.AsyncClient

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(record)
        return real(**kwargs)

    monkeypatch.setattr(cdash.httpx, "AsyncClient", client)
    return asyncio.run(cdash.clang_tidy_metrics(url)), requests


def test_a_build_with_a_file_means_yes(monkeypatch):
    result, requests = _run(monkeypatch, lambda r: httpx.Response(200, json=_builds(0, 2, 0)))
    assert result is True
    assert str(requests[0].url) == "https://my.cdash.org/graphql"
    query = json.loads(requests[0].content)["query"]
    assert 'project(name: "HDF5")' in query
    assert "first: 200" in query and "orderBy" in query


def test_no_build_with_a_file_means_no(monkeypatch):
    result, _ = _run(monkeypatch, lambda r: httpx.Response(200, json=_builds(0, 0)))
    assert result is False


def test_older_cdash_is_retried_without_order_by(monkeypatch):
    def handler(request):
        if "orderBy" in json.loads(request.content)["query"]:
            return httpx.Response(200, json={"errors": [{"message": "Unknown argument orderBy"}]})
        return httpx.Response(200, json=_builds(1))
    result, requests = _run(monkeypatch, handler)
    assert result is True
    assert len(requests) == 2


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(404),
    lambda r: httpx.Response(200, text="<html>"),
    lambda r: httpx.Response(200, json={"data": {"project": None}}),
    lambda r: httpx.Response(200, json={"errors": [{"message": "x"}]}),
])
def test_anything_else_is_unknown(monkeypatch, handler):
    result, _ = _run(monkeypatch, handler)
    assert result is None


def test_unreachable_is_unknown(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("refused")
    result, _ = _run(monkeypatch, handler)
    assert result is None


def test_url_without_a_project_is_unknown_and_not_queried(monkeypatch):
    result, requests = _run(monkeypatch, lambda r: httpx.Response(200, json=_builds(1)),
                            url="https://my.cdash.org/index.php")
    assert result is None
    assert requests == []
