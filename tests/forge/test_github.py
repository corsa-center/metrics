"""Unit tests for GitHubForge's file/JSON fetch helpers.

With retries owned by RetryingTransport (see tests/forge/test_base.py),
these only need to prove _check_file_exists/_github_get interpret a single
response correctly.
"""

import asyncio
import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock

from forge.base import COLLECTION_GAP
from forge.github import GitHubForge, _is_bot_login


@pytest.fixture
def forge():
    return GitHubForge()


class TestIsBotLogin:
    def test_github_actions(self):
        assert _is_bot_login("github-actions[bot]") is True

    def test_renovate(self):
        assert _is_bot_login("renovate-bot") is True

    def test_human(self):
        assert _is_bot_login("octocat") is False


def _resp(status_code, json_body=None, headers=None, text=""):
    r = MagicMock(spec=httpx.Response)
    r.status_code = status_code
    r.json.return_value = json_body
    r.headers = httpx.Headers(headers or {})
    r.text = text
    r.aread = AsyncMock()
    return r


class TestExtractRef:
    def test_https_url(self, forge):
        assert forge.extract_ref("https://github.com/owner/repo") == "owner/repo"

    def test_git_suffix_stripped(self, forge):
        assert forge.extract_ref("https://github.com/owner/repo.git") == "owner/repo"

    def test_trailing_slash_stripped(self, forge):
        assert forge.extract_ref("https://github.com/owner/repo/") == "owner/repo"

    def test_trailing_path_stripped(self, forge):
        assert forge.extract_ref("https://github.com/owner/repo/a/b/c") == "owner/repo"

    def test_non_github_url_is_none(self, forge):
        assert forge.extract_ref("https://gitlab.com/owner/repo") is None

    def test_git_protocol_url(self, forge):
        assert forge.extract_ref("git://github.com/owner/repo") == "owner/repo"

    def test_ssh_protocol_url(self, forge):
        assert forge.extract_ref("ssh://git@github.com/owner/repo") == "owner/repo"

    def test_ssh_protocol_url_with_git_suffix(self, forge):
        assert forge.extract_ref("ssh://git@github.com/owner/repo.git") == "owner/repo"

    def test_scp_syntax_with_trailing_path(self, forge):
        assert forge.extract_ref("git@github.com:owner/repo/tree/main") == "owner/repo"

    def test_dot_git_only_stripped_as_suffix(self, forge):
        assert forge.extract_ref("https://github.com/owner/my.github.io") == "owner/my.github.io"

    def test_non_github_host_containing_github_com_is_none(self, forge):
        assert forge.extract_ref("https://gitlab.com/owner/repo/github.com/a/b/c") is None

    def test_scheme_does_not_defeat_host_anchor(self, forge):
        assert forge.extract_ref("https://evil.com/github.com/owner/repo") is None

    def test_github_host_containing_github_com(self, forge):
        assert forge.extract_ref("https://github.com/owner/repo/github.com/a/b") == "owner/repo"


class TestCheckFileExists:
    def _client(self, status_code, json_body=None):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(status_code, json_body))
        return client

    def test_file_found(self, forge):
        client = self._client(200, {"html_url": "https://github.com/o/r/blob/main/x"})
        result = asyncio.run(forge._check_file_exists(client, "o", "r", "x"))
        assert result == "https://github.com/o/r/blob/main/x"

    def test_directory_found(self, forge):
        client = self._client(200, [{"name": "a"}, {"name": "b"}])
        result = asyncio.run(forge._check_file_exists(client, "o", "r", "dir"))
        assert result == "https://github.com/o/r/tree/HEAD/dir"

    def test_not_found(self, forge):
        client = self._client(404)
        result = asyncio.run(forge._check_file_exists(client, "o", "r", "x"))
        assert result is None

    def test_final_failure_after_transport_retries_is_a_gap_not_a_negative(self, forge):
        # By the time this code sees the response, the transport has already
        # retried and given up. A 403 here is unknown, not "confirmed
        # absent" -- must not collapse into the same None a real 404 returns.
        client = self._client(403)
        result = asyncio.run(forge._check_file_exists(client, "o", "r", "x"))
        assert result is COLLECTION_GAP
        assert not result  # still falsy, so `if not result:` callers are unaffected

    def test_network_exception_is_a_gap_not_a_negative(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=httpx.ConnectError("boom"))
        result = asyncio.run(forge._check_file_exists(client, "o", "r", "x"))
        assert result is COLLECTION_GAP


class TestRepoInfo:
    def _client(self, json_body):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, json_body))
        return client

    def test_normalizes_field_names(self, forge):
        client = self._client({
            "stargazers_count": 42, "forks_count": 7, "subscribers_count": 3,
            "open_issues_count": 5, "description": "desc", "homepage": " https://x ",
            "has_wiki": True, "has_pages": False, "has_discussions": True,
            "archived": False, "disabled": False, "language": "Python",
            "size": 1024, "created_at": "2020-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z", "pushed_at": "2026-01-01T00:00:00Z",
            "default_branch": "main",
            "license": {"spdx_id": "MIT", "name": "MIT License", "key": "mit"},
        })
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result["stars"] == 42
        assert result["forks"] == 7
        assert result["watchers"] == 3
        assert result["open_issues"] == 5
        assert result["homepage"] == "https://x"
        assert result["has_discussions"] is True
        assert result["license"] == {"spdx_id": "MIT", "name": "MIT License", "key": "mit"}

    def test_topics_owner_and_parent(self, forge):
        client = self._client({
            "topics": ["hdf5", "io"], "owner": {"login": "o", "avatar_url": "https://a/o.png"},
            "parent": {"full_name": "up/r"},
        })
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result["topics"] == ["hdf5", "io"]
        assert result["owner_avatar_url"] == "https://a/o.png"
        assert result["parent"] == "up/r"

    def test_not_a_fork_has_no_parent(self, forge):
        result = asyncio.run(forge.repo_info(self._client({}), "o/r"))
        assert (result["topics"], result["parent"]) == ([], None)

    def test_missing_license_is_none(self, forge):
        client = self._client({"stargazers_count": 0})
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result["license"] is None

    def test_blank_homepage_is_none(self, forge):
        client = self._client({"homepage": "   "})
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result["homepage"] is None

    def test_404_returns_none(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(404))
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result is None

    def test_gap_passes_through(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403))
        result = asyncio.run(forge.repo_info(client, "o/r"))
        assert result is COLLECTION_GAP


class TestCommits:
    def _client(self, json_body):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, json_body))
        return client

    def test_unwraps_nested_commit_shape(self, forge):
        client = self._client([{
            "sha": "abc123",
            "commit": {
                "message": "Fix the thing\n\nLonger body here.",
                "author": {"name": "Jane Doe", "date": "2026-01-01T00:00:00Z"},
                "committer": {"date": "2026-01-02T00:00:00Z"},
            },
            "author": {"login": "janedoe"},
        }])
        result = asyncio.run(forge.commits(client, "o/r"))
        assert result == [{
            "sha": "abc123",
            "message": "Fix the thing\n\nLonger body here.",
            "subject": "Fix the thing",
            "author_identity": "janedoe",
            "author_account": "janedoe",
            "date": "2026-01-01T00:00:00Z",
            "committer_date": "2026-01-02T00:00:00Z",
        }]

    def test_path_filter_is_forwarded(self, forge):
        client = self._client([])
        asyncio.run(forge.commits(client, "o/r", path="GOVERNANCE.md"))
        _, kwargs = client.get.call_args
        assert kwargs["params"]["path"] == "GOVERNANCE.md"

    def test_falls_back_to_commit_author_name_without_github_account(self, forge):
        client = self._client([{
            "sha": "abc123",
            "commit": {"message": "x", "author": {"name": "Jane Doe", "date": "d"}},
            "author": None,
        }])
        result = asyncio.run(forge.commits(client, "o/r"))
        assert result[0]["author_identity"] == "Jane Doe"

    def test_gap_passes_through(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403))
        result = asyncio.run(forge.commits(client, "o/r"))
        assert result is COLLECTION_GAP


class TestRepoTree:
    def test_filters_to_blobs_and_carries_truncated_flag(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, {
            "tree": [
                {"path": "src/a.c", "type": "blob", "size": 100},
                {"path": "src", "type": "tree"},
            ],
            "truncated": True,
        }))
        result = asyncio.run(forge.repo_tree(client, "o/r"))
        assert result == {"files": [{"path": "src/a.c", "size": 100}], "truncated": True}

    def test_gap_passes_through(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403))
        result = asyncio.run(forge.repo_tree(client, "o/r"))
        assert result is COLLECTION_GAP


class TestDirListing:
    def test_filters_to_matching_shape(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, [
            {"name": "a.md", "path": "docs/a.md", "html_url": "http://x", "size": 5, "type": "file"},
            {"name": "sub", "path": "docs/sub", "type": "dir"},
        ]))
        result = asyncio.run(forge.dir_listing(client, "o/r", "docs"))
        assert result == [
            {"name": "a.md", "path": "docs/a.md", "html_url": "http://x", "size": 5, "type": "file"},
            {"name": "sub", "path": "docs/sub", "html_url": "", "size": 0, "type": "dir"},
        ]

    def test_a_single_file_path_is_an_empty_listing_not_a_crash(self, forge):
        # The Contents API returns a dict, not a list, when path names a file.
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, {"name": "README.md", "type": "file"}))
        result = asyncio.run(forge.dir_listing(client, "o/r", "README.md"))
        assert result == []

    def test_gap_passes_through(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403))
        result = asyncio.run(forge.dir_listing(client, "o/r", "docs"))
        assert result is COLLECTION_GAP


class TestCommunityProfile:
    def test_returns_data(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, {"health_percentage": 80}))
        result = asyncio.run(forge.community_profile(client, "o/r"))
        assert result == {"health_percentage": 80}

    def test_404_is_empty_dict_not_none(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(404))
        result = asyncio.run(forge.community_profile(client, "o/r"))
        assert result == {}

    def test_gap_passes_through(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403))
        result = asyncio.run(forge.community_profile(client, "o/r"))
        assert result is COLLECTION_GAP


class TestParseLinkHeader:
    def test_picks_requested_rel(self, forge):
        header = (
            '<https://api.github.com/repositories/1/commits?per_page=1&page=2>; rel="next", '
            '<https://api.github.com/repositories/1/commits?per_page=1&page=9000>; rel="last"'
        )
        assert forge._parse_link_header(header, "last").endswith("page=9000")
        assert forge._parse_link_header(header, "next").endswith("page=2")

    def test_missing_header_returns_none(self, forge):
        assert forge._parse_link_header(None, "last") is None
        assert forge._parse_link_header("", "last") is None


class TestFirstCommitDate:
    def test_single_page_uses_the_commit_in_hand(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(
            200, [{"commit": {"committer": {"date": "1997-07-30T21:17:56Z"}}}],
            headers={},
        ))
        result = asyncio.run(forge.first_commit_date(client, "o/r"))
        assert result == "1997-07-30T21:17:56Z"

    def test_multi_page_follows_the_last_link(self, forge):
        first_page = _resp(200, [{"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}],
                            headers={"Link": '<https://api.github.com/repos/o/r/commits?per_page=1&page=9000>; rel="last"'})
        last_page = _resp(200, [{"commit": {"committer": {"date": "1997-07-30T21:17:56Z"}}}])
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[first_page, last_page])
        result = asyncio.run(forge.first_commit_date(client, "o/r"))
        assert result == "1997-07-30T21:17:56Z"

    def test_gap_on_first_page(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(403, headers={}))
        result = asyncio.run(forge.first_commit_date(client, "o/r"))
        assert result is COLLECTION_GAP

    def test_404_is_none(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(404, headers={}))
        result = asyncio.run(forge.first_commit_date(client, "o/r"))
        assert result is None


class TestGithubGet:
    def test_success_returns_json(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, {"stargazers_count": 42}))
        result = asyncio.run(forge._github_get(client, "https://api.github.com/repos/o/r"))
        assert result == {"stargazers_count": 42}

    def test_404_returns_none(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(404))
        result = asyncio.run(forge._github_get(client, "https://api.github.com/repos/o/r"))
        assert result is None

    def test_params_forwarded(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, []))
        asyncio.run(
            forge._github_get(
                client, "https://api.github.com/repos/o/r/issues", params={"state": "open"}
            )
        )
        _, kwargs = client.get.call_args
        assert kwargs["params"] == {"state": "open"}

    def test_network_exception_is_a_gap_not_a_negative(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=httpx.ConnectError("boom"))
        result = asyncio.run(forge._github_get(client, "https://api.github.com/repos/o/r"))
        assert result is COLLECTION_GAP


class TestNewSemanticMethods:
    def test_urls(self, forge):
        assert forge.web_url("o/r", "a.md") == "https://github.com/o/r/blob/HEAD/a.md"
        assert forge.web_url("o/r", "docs", "tree") == "https://github.com/o/r/tree/HEAD/docs"
        assert forge.raw_url("o/r", "a.md") == "https://raw.githubusercontent.com/o/r/HEAD/a.md"

    def test_ci_config_files_lists_yaml_workflows(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, [
            {"name": "ci.yml", "path": ".github/workflows/ci.yml", "html_url": "u", "type": "file"},
            {"name": "README.md", "path": ".github/workflows/README.md", "html_url": "v", "type": "file"},
        ]))
        files = asyncio.run(forge.ci_config_files(client, "o/r"))
        assert files == [{"name": "ci.yml", "path": ".github/workflows/ci.yml", "html_url": "u", "primary": False}]

    def test_version_tags_need_a_token(self, forge):
        assert asyncio.run(forge.version_tags(AsyncMock(), "o/r")) == []

    def test_version_tags_filter_and_date(self):
        forge = GitHubForge("tok")
        client = AsyncMock()
        client.post = AsyncMock(return_value=_resp(200, {"data": {"repository": {"refs": {"nodes": [
            {"name": "v2.0", "target": {"__typename": "Commit", "committedDate": "2026-01-01T00:00:00Z"}},
            {"name": "v2.0rc1", "target": {"__typename": "Commit", "committedDate": "2025-12-01T00:00:00Z"}},
        ]}}}}))
        tags = asyncio.run(forge.version_tags(client, "o/r"))
        assert tags == [{"tag_name": "v2.0", "published_at": "2026-01-01T00:00:00Z", "from_tag": True}]

    def test_recent_issues_searches_issues_only(self, forge, monkeypatch):
        import forge.github as gh
        seen = {}

        async def fake_search_get(client, url, headers):
            seen["url"] = url
            return _resp(200, {"items": [{"number": 1, "author_association": "NONE"}]})
        monkeypatch.setattr(gh, "search_get", fake_search_get)
        items = asyncio.run(forge.recent_issues(AsyncMock(), "o/r", "2025-10-01", page=2))
        assert items[0]["is_outsider"] is True
        assert "is%3Aissue" in seen["url"] and "page=2" in seen["url"]

    def test_issue_windows(self, forge, monkeypatch):
        import forge.github as gh

        async def fake_search_get(client, url, headers):
            if "closed%3A" in url:
                return _resp(200, {"total_count": 7, "items": []})
            return _resp(200, {"total_count": 9, "items": [{"number": 3, "author_association": "MEMBER"}]})
        monkeypatch.setattr(gh, "search_get", fake_search_get)
        opened = asyncio.run(forge.issues_opened_between(AsyncMock(), "o/r", "2025-01-01", "2025-12-31"))
        assert opened["total_count"] == 9 and opened["items"][0]["is_outsider"] is False
        assert asyncio.run(forge.issues_closed_between(AsyncMock(), "o/r", "2025-01-01", "2025-12-31")) == 7

    def test_search_failure_is_unknown(self, forge, monkeypatch):
        import forge.github as gh

        async def fake_search_get(client, url, headers):
            return None
        monkeypatch.setattr(gh, "search_get", fake_search_get)
        assert asyncio.run(forge.recent_issues(AsyncMock(), "o/r", "2025-10-01")) is None
        assert asyncio.run(forge.issues_closed_between(AsyncMock(), "o/r", "a", "b")) is None

    def test_labels(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, [{"name": "bug", "color": "f00"}]))
        assert asyncio.run(forge.labels(client, "o/r")) == [{"name": "bug"}]

    def test_ci_workflows_carry_path_and_state(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, {"workflows": [
            {"id": 1, "name": "CodeQL", "path": "dynamic/github-code-scanning/codeql",
             "state": "active", "html_url": "h"}]}))
        wf = asyncio.run(forge.ci_workflows(client, "o/r"))
        assert wf == [{"id": 1, "name": "CodeQL", "path": "dynamic/github-code-scanning/codeql",
                       "state": "active", "html_url": "h"}]


class TestCountIssues:
    def _query(self, forge, monkeypatch, **filters):
        import forge.github as gh
        from urllib.parse import unquote
        seen = {}

        async def fake_search_get(client, url, headers):
            seen["url"] = unquote(url)
            return _resp(200, {"total_count": 12})
        monkeypatch.setattr(gh, "search_get", fake_search_get)
        n = asyncio.run(forge.count_issues(AsyncMock(), "o/r", **filters))
        return n, seen["url"]

    def test_labels_state_and_dates(self, forge, monkeypatch):
        n, url = self._query(forge, monkeypatch, state="open", labels=["good first issue", "help-wanted"],
                             created_after="2025-01-01", created_before="2025-12-31")
        assert n == 12
        assert ('repo:o/r is:issue state:open label:"good first issue",help-wanted '
                'created:2025-01-01..2025-12-31') in url

    def test_issue_types(self, forge, monkeypatch):
        _, url = self._query(forge, monkeypatch, issue_types=["Bug", "Defect"])
        assert "type:Bug,Defect" in url

    def test_search_failure_is_unknown(self, forge, monkeypatch):
        import forge.github as gh

        async def fake_search_get(client, url, headers):
            return None
        monkeypatch.setattr(gh, "search_get", fake_search_get)
        assert asyncio.run(forge.count_issues(AsyncMock(), "o/r", labels=["bug"])) is None


class TestCommitAccount:
    def test_author_account_is_the_login_or_none(self, forge):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_resp(200, [
            {"sha": "1", "author": {"login": "octo"}, "commit": {"message": "m", "author": {"name": "Octo Cat"}}},
            {"sha": "2", "author": None, "commit": {"message": "m", "author": {"name": "No Account"}}},
        ]))
        commits = asyncio.run(forge.commits(client, "o/r"))
        assert [c["author_account"] for c in commits] == ["octo", None]
        assert [c["author_identity"] for c in commits] == ["octo", "No Account"]


_COUNTS = {
    "prOpen": {"totalCount": 1}, "prClosed": {"totalCount": 2}, "prMerged": {"totalCount": 3},
    "issuesOpen": {"totalCount": 4}, "issuesClosed": {"totalCount": 5},
    "mentionableUsers": {"totalCount": 6},
}


class TestGraphQL:
    def test_activity_counts_need_a_token(self, forge):
        assert asyncio.run(forge.activity_counts(AsyncMock(), "o/r")) is COLLECTION_GAP

    def test_activity_counts(self):
        forge = GitHubForge("tok")
        client = AsyncMock()
        client.post = AsyncMock(return_value=_resp(200, {"data": {"repository": _COUNTS}}))
        assert asyncio.run(forge.activity_counts(client, "o/r")) == {
            "pull_requests": {"open": 1, "closed": 2, "merged": 3},
            "issues": {"open": 4, "closed": 5},
            "mentionable_users": 6,
        }

    def test_not_found_is_none(self):
        forge = GitHubForge("tok")
        client = AsyncMock()
        client.post = AsyncMock(return_value=_resp(200, {
            "data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}))
        assert asyncio.run(forge.activity_counts(client, "o/r")) is None

    def test_other_errors_and_statuses_are_gaps(self):
        forge = GitHubForge("tok")
        client = AsyncMock()
        client.post = AsyncMock(return_value=_resp(200, {"errors": [{"type": "RATE_LIMITED"}]}))
        assert asyncio.run(forge.activity_counts(client, "o/r")) is COLLECTION_GAP
        client.post = AsyncMock(return_value=_resp(502))
        assert asyncio.run(forge.activity_counts(client, "o/r")) is COLLECTION_GAP
        client.post = AsyncMock(side_effect=httpx.ConnectError("down"))
        assert asyncio.run(forge.activity_counts(client, "o/r")) is COLLECTION_GAP

    def test_a_body_that_is_not_json_is_retried(self, monkeypatch):
        import forge.github as gh
        monkeypatch.setattr(gh, "_GRAPHQL_RETRY_DELAY", 0)
        forge = GitHubForge("tok")
        empty = _resp(200)
        empty.json.side_effect = ValueError("Expecting value")
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[empty, _resp(200, {"data": {"repository": _COUNTS}})])
        assert asyncio.run(forge.activity_counts(client, "o/r"))["mentionable_users"] == 6
        client.post = AsyncMock(return_value=empty)
        assert asyncio.run(forge.activity_counts(client, "o/r")) is COLLECTION_GAP

    def test_dependency_graph_pages_through_manifests(self):
        forge = GitHubForge("tok")
        lang = {"nodes": [{"name": "C", "color": "#555555"}]}

        def page(nodes, more, cursor=None):
            return _resp(200, {"data": {"repository": {"languages": lang, "dependencyGraphManifests": {
                "nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}})
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[page([{"m": 1}], True, "c1"), page([{"m": 2}], False)])
        result = asyncio.run(forge.dependency_graph(client, "o/r"))
        assert result == {"languages": lang, "dependencyGraphManifests": {"nodes": [{"m": 1}, {"m": 2}]}}
        second = client.post.call_args_list[1]
        assert second.kwargs["json"]["variables"]["c"] == "c1"
        assert "hawkgirl" in second.kwargs["headers"]["Accept"]

    def test_dependency_graph_gap_mid_pagination_is_a_gap(self):
        forge = GitHubForge("tok")
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[
            _resp(200, {"data": {"repository": {"dependencyGraphManifests": {
                "nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}}),
            _resp(502),
        ])
        assert asyncio.run(forge.dependency_graph(client, "o/r")) is COLLECTION_GAP

    def test_dependency_graph_describes_the_repositories_it_points_at(self, monkeypatch):
        import forge.github as gh
        monkeypatch.setattr(gh, "_REPOSITORY_BATCH", 2)
        forge = GitHubForge("tok")

        def dep(ref):
            return {"packageName": ref, "packageManager": "PIP", "repository": {"nameWithOwner": ref} if ref else None}
        manifests = [
            {"dependencies": {"nodes": [dep("a/one"), dep("b/two"), dep(None)]}},
            {"dependencies": {"nodes": [dep("a/one"), dep("c/gone")]}},
        ]
        graph = _resp(200, {"data": {"repository": {"languages": {"nodes": []}, "dependencyGraphManifests": {
            "nodes": manifests, "pageInfo": {"hasNextPage": False}}}}})
        one = {"nameWithOwner": "a/one", "name": "one", "languages": {"nodes": [{"name": "C", "color": "#555555"}]},
               "owner": {"login": "a", "isVerified": True}}
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[
            graph,
            # a/one and b/two: b/two's batch half answered, c/gone is gone.
            _resp(200, {"data": {"r0": one, "r1": None}, "errors": [{"type": "NOT_FOUND", "path": ["r1"]}]}),
            _resp(200, {"data": {"r0": None}, "errors": [{"type": "NOT_FOUND", "path": ["r0"]}]}),
        ])
        result = asyncio.run(forge.dependency_graph(client, "o/r"))
        assert result["repositories"] == {"a/one": one}
        assert result["dependencyGraphManifests"] == {"nodes": manifests}
        batches = [c.kwargs["json"]["query"] for c in client.post.call_args_list[1:]]
        assert 'owner:"a",name:"one"' in batches[0] and 'owner:"b",name:"two"' in batches[0]
        assert 'owner:"c",name:"gone"' in batches[1]

    def test_dependency_repositories_batch_gap_is_left_out(self):
        forge = GitHubForge("tok")
        graph = _resp(200, {"data": {"repository": {"dependencyGraphManifests": {
            "nodes": [{"dependencies": {"nodes": [{"repository": {"nameWithOwner": "a/one"}}]}}],
            "pageInfo": {"hasNextPage": False}}}}})
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[graph, _resp(502)])
        result = asyncio.run(forge.dependency_graph(client, "o/r"))
        assert result["repositories"] == {}
        assert len(result["dependencyGraphManifests"]["nodes"]) == 1

    def test_server_side_timeout_is_retried(self, monkeypatch):
        import forge.github as gh
        monkeypatch.setattr(gh, "_GRAPHQL_RETRY_DELAY", 0)
        forge = GitHubForge("tok")
        timeout = _resp(200, {"errors": [{"message": "Something went wrong while executing your query"}]})
        client = AsyncMock()
        client.post = AsyncMock(side_effect=[timeout, _resp(200, {"data": {"repository": _COUNTS}})])
        assert asyncio.run(forge.activity_counts(client, "o/r"))["mentionable_users"] == 6
        client.post = AsyncMock(return_value=timeout)
        assert asyncio.run(forge.activity_counts(client, "o/r")) is COLLECTION_GAP
        assert client.post.call_count == gh._GRAPHQL_ATTEMPTS


class TestContributorsWithAnonymous:
    def test_unlinked_authors_are_kept(self, forge):
        forge._github_get = AsyncMock(return_value=[
            {"login": "alice", "type": "User", "contributions": 10},
            {"login": "ci-runner[bot]", "type": "Bot", "contributions": 4},
            {"type": "Anonymous", "name": "Bob", "email": "bob@example.org", "contributions": 7},
        ])
        out = asyncio.run(forge.contributors_with_anonymous(None, "o/r"))
        assert forge._github_get.await_args.kwargs["params"]["anon"] == 1
        assert out[0] == {"identity": "alice", "commit_count": 10, "is_bot": False}
        assert out[1]["is_bot"] is True
        assert out[2] == {"identity": None, "name": "Bob", "email": "bob@example.org",
                          "commit_count": 7, "anonymous": True}

    def test_refused_anon_list_falls_back_to_linked_contributors(self, forge):
        forge._github_get = AsyncMock(side_effect=[COLLECTION_GAP, [{"login": "alice", "contributions": 3}]])
        out = asyncio.run(forge.contributors_with_anonymous(None, "o/r"))
        assert out == [{"identity": "alice", "commit_count": 3, "is_bot": False}]
        assert "anon" not in forge._github_get.await_args.kwargs["params"]


class TestBranchActivity:
    def test_newest_branches_and_development_names_are_counted(self, forge):
        tips = {"repository": {"defaultBranchRef": {"name": "main"}, "refs": {"nodes": [
            {"name": "old", "target": {"committedDate": "2020-01-01T00:00:00Z"}},
            {"name": "develop", "target": {"committedDate": "2026-12-01T00:00:00Z"}},
            {"name": "main", "target": {"committedDate": "2026-07-01T00:00:00Z"}},
        ]}}}
        counts = {"repository": {
            "b0": {"name": "develop", "target": {"committedDate": "2026-12-01T00:00:00Z",
                                                 "history": {"totalCount": 764}}},
            "b1": {"name": "main", "target": {"committedDate": "2026-07-01T00:00:00Z",
                                              "history": {"totalCount": 202}}},
            "b2": None,
        }}
        forge._graphql = AsyncMock(side_effect=[tips, counts])
        out = asyncio.run(forge.branch_activity(None, "o/r", "2025-12-18T00:00:00Z"))
        query = forge._graphql.await_args_list[1].args[1]
        # Newest first, then the default branch, each queried once.
        assert query.index('"refs/heads/develop"') < query.index('"refs/heads/main"')
        assert query.count('"refs/heads/main"') == 1
        assert out == {"default_branch": "main", "branches": [
            {"name": "develop", "last_commit_date": "2026-12-01T00:00:00Z", "commits_since": 764},
            {"name": "main", "last_commit_date": "2026-07-01T00:00:00Z", "commits_since": 202}]}

    def test_gap(self, forge):
        forge._graphql = AsyncMock(return_value=COLLECTION_GAP)
        assert asyncio.run(forge.branch_activity(None, "o/r", "2025-12-18T00:00:00Z")) is COLLECTION_GAP

    def test_commit_dates_page_through_history(self, forge):
        def page(dates, more):
            return {"repository": {"ref": {"target": {"history": {
                "pageInfo": {"hasNextPage": more, "endCursor": "c"},
                "nodes": [{"committedDate": d} for d in dates]}}}}}
        forge._graphql = AsyncMock(side_effect=[page(["2026-12-02", "2026-12-01"], True), page(["2026-11-01"], False)])
        out = asyncio.run(forge.branch_commit_dates(None, "o/r", "develop", "2025-12-18T00:00:00Z"))
        assert out == ["2026-12-02", "2026-12-01", "2026-11-01"]


class TestStatsRetry:
    def test_keeps_waiting_while_github_computes(self, forge, monkeypatch):
        import forge.github as gh
        monkeypatch.setattr(gh, "_STATS_RETRY_DELAY", 0)
        client = MagicMock()
        client.get = AsyncMock(side_effect=[_resp(202), _resp(202), _resp(200, {"all": [1] * 52})])
        assert asyncio.run(forge.commit_participation(client, "o/r")) == {"all": [1] * 52}

    def test_gives_up_after_the_last_attempt(self, forge, monkeypatch):
        import forge.github as gh
        monkeypatch.setattr(gh, "_STATS_RETRY_DELAY", 0)
        client = MagicMock()
        client.get = AsyncMock(return_value=_resp(202))
        assert asyncio.run(forge.contributor_weekly_stats(client, "o/r")) == []
        assert client.get.await_count == gh._STATS_ATTEMPTS


class TestVersionTagsPaging:
    def _page(self, dates, more):
        return _resp(200, {"data": {"repository": {"refs": {
            "pageInfo": {"hasNextPage": more, "endCursor": "c"},
            "nodes": [{"name": f"v1.{i}.{n}", "target": {"__typename": "Commit", "committedDate": d}}
                      for n, (i, d) in enumerate(dates)]}}}})

    def test_pages_while_tags_are_within_a_year(self):
        from datetime import datetime, timedelta, timezone
        recent = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        old = (datetime.now(timezone.utc) - timedelta(days=500)).isoformat()
        forge = GitHubForge("token")
        client = MagicMock()
        client.post = AsyncMock(side_effect=[
            self._page([(0, recent)] * 100, True), self._page([(1, recent), (1, old)], True),
            self._page([(2, old)], False)])
        tags = asyncio.run(forge.version_tags(client, "o/r"))
        # The second page reached past a year, so a third isn't read.
        assert client.post.await_count == 2
        assert len(tags) == 102
