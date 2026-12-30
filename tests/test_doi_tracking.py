"""4.1.1's Software Heritage Archive and Software DOI rows."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from collectors.impact.citation import (
    CitationMetricCollector, _archive_evidence, _software_doi_evidence)
from formatters.dashboard import DashboardFormatter
from integrations import datacite, software_heritage
from integrations.datacite import DataCiteClient
from integrations.software_heritage import SoftwareHeritageClient
from tests.fakes import FakeForge

VISIT = {"date": "2026-12-27T19:22:34.886000+00:00", "status": "full", "type": "git"}


def _serve(monkeypatch, module, handler):
    """The requests module's client makes, answered by handler."""
    requests = []
    real = httpx.AsyncClient

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda r: requests.append(r) or handler(r))
        return real(**kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", client)
    return requests


class TestSoftwareHeritage:
    def _latest(self, monkeypatch, handler, urls=("https://github.com/O/R", "https://github.com/o/r")):
        requests = _serve(monkeypatch, software_heritage, handler)
        return asyncio.run(SoftwareHeritageClient().latest_archive(list(urls))), requests

    def test_archived(self, monkeypatch):
        out, requests = self._latest(monkeypatch, lambda r: httpx.Response(200, json=VISIT))
        assert out == {"status": "archived", "url": "https://github.com/O/R", "date": "2026-12-27"}
        assert len(requests) == 1
        assert requests[0].url.path == "/api/1/origin/https://github.com/O/R/visit/latest/"
        assert dict(requests[0].url.params) == {"visit_type": "git", "require_snapshot": "true"}

    def test_the_next_spelling_is_tried(self, monkeypatch):
        out, _ = self._latest(monkeypatch, lambda r: httpx.Response(200, json=VISIT)
                              if "/o/r/" in r.url.path else httpx.Response(404))
        assert out["url"] == "https://github.com/o/r"

    def test_not_archived(self, monkeypatch):
        out, requests = self._latest(monkeypatch, lambda r: httpx.Response(404))
        assert out == {"status": "not_archived"} and len(requests) == 2

    def test_a_failed_lookup_is_not_an_absence(self, monkeypatch):
        out, _ = self._latest(monkeypatch, lambda r: httpx.Response(429 if "/O/R/" in r.url.path else 404))
        assert out == {"status": "failed"}

    @pytest.mark.parametrize("body", [{}, {"date": None}])
    def test_an_unexpected_answer_is_failed(self, monkeypatch, body):
        assert self._latest(monkeypatch, lambda r: httpx.Response(200, json=body))[0] == {"status": "failed"}


def _record(kind, **attributes):
    return httpx.Response(200, json={"data": {"attributes": {
        "types": {"resourceTypeGeneral": kind}, **attributes}}})


class TestDataCite:
    def _find(self, monkeypatch, handler, dois=("10.1/paper", "10.5281/zenodo.1")):
        requests = _serve(monkeypatch, datacite, handler)
        return asyncio.run(DataCiteClient().find_software(list(dois))), requests

    def test_the_first_software_record(self, monkeypatch):
        out, _ = self._find(monkeypatch, lambda r: _record("Software", publisher="Zenodo", version="26.12")
                            if "zenodo" in r.url.path else httpx.Response(404))
        assert out == {"status": "found", "doi": "10.5281/zenodo.1", "publisher": "Zenodo", "version": "26.12"}

    def test_a_paper_or_dataset_is_not_software(self, monkeypatch):
        out, _ = self._find(monkeypatch, lambda r: _record("Dataset") if "zenodo" in r.url.path else _record("Text"))
        assert out == {"status": "none"}

    def test_a_failed_lookup_is_not_an_absence(self, monkeypatch):
        out, _ = self._find(monkeypatch, lambda r: httpx.Response(500 if "zenodo" in r.url.path else 404))
        assert out == {"status": "failed"}

    def test_software_is_found_despite_another_dois_failure(self, monkeypatch):
        out, _ = self._find(monkeypatch, lambda r: _record("Software") if "zenodo" in r.url.path
                            else httpx.Response(500))
        assert out["status"] == "found" and out["publisher"] is None

    def test_no_dois_makes_no_request(self, monkeypatch):
        out, requests = self._find(monkeypatch, lambda r: _record("Software"), dois=())
        assert out == {"status": "none"} and requests == []


@pytest.fixture
def collector():
    c = CitationMetricCollector({"api_credentials": {}}, FakeForge())
    c.software_heritage.latest_archive = AsyncMock(return_value={"status": "not_archived"})
    return c


class TestRepositoryAddresses:
    def _urls(self, collector, repo_url, info):
        collector.forge.repo_info_data = info
        asyncio.run(collector._get_archive(None, {"repo_url": repo_url}))
        return collector.software_heritage.latest_archive.await_args.args[0]

    def test_the_forges_spelling_and_lower_case_are_tried(self, collector):
        collector.forge.ref = "Org/Repo"
        assert self._urls(collector, "https://github.com/Org/Repo.git", {"full_name": "ORG/Repo"}) == [
            "https://github.com/Org/Repo", "https://github.com/ORG/Repo", "https://github.com/org/repo"]

    @pytest.mark.parametrize("info", [None, {}, {"full_name": "o/r"}])
    def test_one_spelling_is_tried_once(self, collector, info):
        assert self._urls(collector, "https://github.com/o/r/", info) == ["https://github.com/o/r"]


def _section(**results):
    metrics = {"dimensions": {
        "impact": {"sub_results": {"score": 10.0, "sub_metrics": {"formal_citations": {"raw_value": 1}}, **results}},
        "ecosystem": {"sub_results": {}}, "quality": {"sub_results": {}}}}
    return DashboardFormatter().format(metrics, {})["impact"]["citation_and_adoption"]["data"]


class TestRows:
    @pytest.mark.parametrize("archive, text", [
        ({"status": "archived", "url": "u", "date": "2026-12-27"}, "Archived (latest copy 2026-12-27)"),
        ({"status": "not_archived"}, "Not archived"),
        ({"status": "failed"}, "Unavailable this run")])
    def test_archive(self, archive, text):
        assert f"Software Heritage Archive:</strong> {text}</p>" in _section(software_heritage=archive)

    @pytest.mark.parametrize("software, text", [
        ({"status": "found", "doi": "10.1/x", "publisher": "Zenodo", "version": "2"}, "10.1/x (Zenodo, version 2)"),
        ({"status": "found", "doi": "10.1/x", "publisher": None, "version": None}, "10.1/x"),
        ({"status": "found", "doi": "10.1/x", "publisher": "<b>A&B", "version": None}, "10.1/x (&lt;b&gt;A&amp;B)"),
        ({"status": "none"}, "None found"),
        ({"status": "failed"}, "Unavailable this run")])
    def test_software_doi(self, software, text):
        assert f"Software DOI:</strong> {text}</p>" in _section(software_doi=software)

    def test_collect_reports_both_with_evidence(self, collector):
        collector.datacite.find_software = AsyncMock(return_value={"status": "none"})
        for name in ("_get_formal_citations", "_get_informal_mentions", "_get_doi_resolutions"):
            setattr(collector, name, AsyncMock(return_value=None))
        result = asyncio.run(collector.collect({
            "name": "p", "repo_url": "https://github.com/o/r", "doi": "10.1234/a", "dois": ["10.1234/b"]}))
        assert result["software_heritage"] == {"status": "not_archived"}
        assert result["software_doi"] == {"status": "none"}
        collector.datacite.find_software.assert_awaited_once_with(["10.1234/a", "10.1234/b"])
        assert result["row_evidence"]["software_heritage"]["evidence"]["missing"]
        assert result["row_evidence"]["software_doi"]["evidence"]["missing"]
        # Neither is an input to the Citation Score.
        assert set(result["sub_metrics"]) == {
            "formal_citations", "informal_mentions", "dependent_packages", "doi_resolutions"}

    def test_metrics_collected_before_the_rows_have_neither(self):
        assert "Software " not in _section()


class TestEvidence:
    def test_archive(self):
        found = _archive_evidence({"status": "archived", "url": "https://github.com/o/r", "date": "2026-12-27"})
        assert found["found"][0]["url"].endswith("?origin_url=https%3A%2F%2Fgithub.com%2Fo%2Fr")
        assert "missing" in _archive_evidence({"status": "not_archived"})
        assert _archive_evidence({"status": "failed"}) == {}

    def test_software_doi(self):
        found = _software_doi_evidence({"status": "found", "doi": "10.1/x", "publisher": "Zenodo"}, [])
        assert found["found"][0]["url"] == "https://doi.org/10.1/x"
        none = _software_doi_evidence({"status": "none"}, ["10.1/paper"])
        assert none["searched"][0]["paths"][0]["path"] == "10.1/paper"
        assert "searched" not in _software_doi_evidence({"status": "none"}, [])
        assert _software_doi_evidence({"status": "failed"}, ["10.1/x"]) == {}
