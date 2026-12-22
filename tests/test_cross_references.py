"""4.2.7 Cross-project Reference Detection: other repositories referring to
a project's recent issues and pull requests (Forge.cross_references), with
forks, the project's own organization and packaging repositories set apart."""

import asyncio

import httpx

from collectors.ecosystem.collaboration import CollaborationCollector
from forge.base import COLLECTION_GAP
from forge.interface import Forge
from formatters.dashboard.common import sub_row
from tests.fakes import FakeForge

CREDS = {"github": {"token": "t"}, "gitlab": {"gitlab.com": {"token": "t"}}}


def _run(forge, ref, handler):
    requests = []

    async def go():
        transport = httpx.MockTransport(lambda r: requests.append(r) or handler(r))
        async with httpx.AsyncClient(transport=transport) as client:
            return await forge.cross_references(client, ref)
    return asyncio.run(go()), requests


def _event(repo, url, cross=True, fork=False, parent=None):
    return {"isCrossRepository": cross, "source": {"__typename": "Issue", "url": url, "repository": {
        "nameWithOwner": repo, "isFork": fork, "parent": {"nameWithOwner": parent} if parent else None}}}


class TestGitHub:
    def test_reads_cross_repository_events(self):
        forge = Forge.for_repo("github", "https://github.com/o/r", CREDS)
        body = {"data": {"repository": {
            "issues": {"nodes": [
                {"timelineItems": {"nodes": [
                    _event("a/x", "https://github.com/a/x/issues/1"),
                    _event("o/r", "https://github.com/o/r/pull/2", cross=False),
                    _event("me/r", "https://github.com/me/r/pull/3", fork=True, parent="O/R"),
                    {}]}},
                None]},
            "pullRequests": {"nodes": [{"timelineItems": {"nodes": [
                _event("b/y", "https://github.com/b/y/pull/4", fork=True, parent="b/z")]}}]}}}}
        out, requests = _run(forge, "o/r", lambda r: httpx.Response(200, json=body))
        assert out == {"sampled": 3, "references": [
            {"repository": "a/x", "url": "https://github.com/a/x/issues/1", "fork": False},
            {"repository": "me/r", "url": "https://github.com/me/r/pull/3", "fork": True},
            {"repository": "b/y", "url": "https://github.com/b/y/pull/4", "fork": False}]}
        assert len(requests) == 1

    def test_a_failed_query_is_a_gap(self):
        forge = Forge.for_repo("github", "https://github.com/o/r", CREDS)
        out, _ = _run(forge, "o/r", lambda r: httpx.Response(502))
        assert out is COLLECTION_GAP

    def test_no_token_is_a_gap(self):
        forge = Forge.for_repo("github", "https://github.com/o/r", {})
        out, requests = _run(forge, "o/r", lambda r: httpx.Response(200, json={}))
        assert out is COLLECTION_GAP and requests == []


class TestGitLab:
    def _handler(self, notes_status=200):
        def handler(request):
            path = request.url.path
            raw = request.url.raw_path.decode()
            if raw.endswith("/projects/other%2Fproj"):
                return httpx.Response(200, json={"forked_from_project": None})
            if raw.endswith("/projects/team%2Ftool"):
                return httpx.Response(200, json={"forked_from_project": {"path_with_namespace": "G/R"}})
            if path.endswith("/issues"):
                return httpx.Response(200, json=[{"iid": 7}])
            if path.endswith("/merge_requests"):
                return httpx.Response(200, json=[{"iid": 3}])
            if path.endswith("/issues/7/notes"):
                return httpx.Response(notes_status, json=[
                    {"system": True, "body": "mentioned in issue other/proj#12"},
                    {"system": True, "body": "mentioned in issue #5"},
                    {"system": False, "body": "mentioned in issue fake/one#1"},
                    {"system": True, "body": "mentioned in commit grp/sub/lib@abc123"}])
            return httpx.Response(200, json=[
                {"system": True, "body": "mentioned in merge request team/tool!9"},
                {"system": True, "body": "mentioned in issue g/r#2"}])
        return handler

    def test_reads_mentions_from_other_projects(self):
        forge = Forge.for_repo("gitlab", "https://gitlab.com/g/r", CREDS)
        out, _ = _run(forge, "g/r", self._handler())
        # The commit mention is left out; team/tool is a fork of g/r.
        assert out == {"sampled": 2, "references": [
            {"repository": "other/proj", "fork": False, "url": "https://gitlab.com/other/proj/-/issues/12"},
            {"repository": "team/tool", "fork": True,
             "url": "https://gitlab.com/team/tool/-/merge_requests/9"}]}

    def test_a_failed_fork_lookup_leaves_fork_unknown(self):
        forge = Forge.for_repo("gitlab", "https://gitlab.com/g/r", CREDS)
        base = self._handler()

        def handler(request):
            if request.url.raw_path.decode().endswith("/projects/other%2Fproj"):
                return httpx.Response(500)
            return base(request)
        out, _ = _run(forge, "g/r", handler)
        assert out["references"][0] == {"repository": "other/proj", "fork": None,
                                        "url": "https://gitlab.com/other/proj/-/issues/12"}

    def test_a_failed_notes_request_is_a_gap(self):
        forge = Forge.for_repo("gitlab", "https://gitlab.com/g/r", CREDS)
        out, _ = _run(forge, "g/r", self._handler(notes_status=500))
        assert out is COLLECTION_GAP

    def test_without_a_token_nothing_is_asked(self):
        forge = Forge.for_repo("gitlab", "https://gitlab.com/g/r", {})
        out, requests = _run(forge, "g/r", self._handler())
        assert out is COLLECTION_GAP and requests == []


def _refs(*repos, sampled=100):
    return {"sampled": sampled, "references": [
        {"repository": r, "url": f"https://x/{r}", "fork": r.startswith("fork:")} for r in repos]}


classify = CollaborationCollector._classify_references
row = CollaborationCollector._cross_reference_row


class TestClassify:
    def test_groups(self):
        out = classify("hdfgroup/hdf5", _refs(
            "zarr-developers/numcodecs", "zarr-developers/numcodecs", "spack/spack-packages",
            "conda-forge/zfpy-feedstock", "felixonmars/archriscv-packages", "someone/awesome-hpc",
            "HDFGroup/h5py-docs", "fork:me/hdf5", "HDFGroup/hdf5"))
        assert list(out["projects"]) == ["zarr-developers/numcodecs"]
        assert list(out["packaging"]) == ["spack/spack-packages", "conda-forge/zfpy-feedstock",
                                          "felixonmars/archriscv-packages", "someone/awesome-hpc"]
        assert list(out["same_owner"]) == ["HDFGroup/h5py-docs"]
        assert list(out["forks"]) == ["fork:me/hdf5"]

    def test_gitlab_group_owner(self):
        out = classify("petsc/petsc", _refs("petsc/sub/tool", "other/x"))
        assert list(out["same_owner"]) == ["petsc/sub/tool"] and list(out["projects"]) == ["other/x"]

    def test_gap(self):
        assert classify("o/r", COLLECTION_GAP) is None


class TestRow:
    def test_meets_the_threshold(self):
        r = row(classify("o/r", _refs("a/x", "b/y", "spack/spack-packages")))
        assert r["passing"] and not r.get("not_collected")
        assert r["value"] == "2 other projects referenced its issues or pull requests"
        assert r["detail"] == ("In the 100 most recently updated issues and pull requests: a/x, b/y; "
                               "also 1 packaging repository, not counted.")
        assert [f["path"] for f in r["evidence"]["found"]] == ["a/x", "b/y"]
        assert r["evidence"]["notes"] == [
            {"text": "Not counted: spack/spack-packages (packaging or link lists)."}]

    def test_short_of_it_is_unmarked_not_a_miss(self):
        r = row(classify("o/r", _refs("a/x")))
        assert not r["passing"] and r["not_collected"] and r["unmeasured"]
        assert r["value"] == ("1 other project referenced its issues or pull requests "
                              "(a sample of recent issues can miss use)")

    def test_none(self):
        r = row(classify("o/r", _refs("fork:me/r")))
        assert r["value"].startswith("No other project referenced") and r["unmeasured"]

    def test_long_lists_are_cut_in_the_detail(self):
        r = row(classify("o/r", _refs(*(f"p{i}/x" for i in range(10)))))
        assert r["detail"].endswith("p7/x, ….") and len(r["evidence"]["found"]) == 10

    def test_nothing_to_sample(self):
        r = row(classify("o/r", _refs(sampled=0)))
        assert r["value"] == "No issues or pull requests to sample" and r["not_collected"]

    def test_gap(self):
        r = row(None)
        assert r["not_collected"] and not r.get("unmeasured")

    def test_rendered_unmarked_with_its_detail(self):
        html = sub_row({"x": row(classify("o/r", _refs("a/x")))}, "x")
        assert "✓" not in html and "✗" not in html
        assert '<p class="sub-detail">In the 100 most recently updated' in html


class TestScore:
    def _score(self, cross):
        c = CollaborationCollector(FakeForge())
        return c._calculate_score([], None, {}, classify("o/r", cross))

    def test_a_pass_counts(self):
        s = self._score(_refs("a/x", "b/y"))
        assert s["sub_scores"]["cross_project_reference"]["passing"]
        assert s["score"] == 1

    def test_a_shortfall_never_lowers_the_score(self):
        assert (self._score(_refs("a/x"))["max_score"]
                == self._score(COLLECTION_GAP)["max_score"]
                == self._score(_refs())["max_score"])
