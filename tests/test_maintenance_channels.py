"""Unit tests for the 4.2.3 additions to ActiveMaintenanceCollector."""

import pytest

from collectors.ecosystem.active_maintenance import ActiveMaintenanceCollector
from tests.fakes import FakeForge


@pytest.fixture
def collector():
    return ActiveMaintenanceCollector(FakeForge())


def _weeks(prior, recent):
    """104 weeks: 52 of `prior` commits each, then 52 of `recent`."""
    return [{"c": prior}] * 52 + [{"c": recent}] * 52


class TestAbandonment:
    def test_departed_contributor_counted(self, collector):
        stats = [{"weeks": _weeks(3, 0)}, {"weeks": _weeks(3, 3)}]
        out = collector._analyze_abandonment(stats)
        assert out["previously_active"] == 2
        assert out["departed"] == 1
        assert out["departure_rate"] == 0.5

    def test_newcomers_do_not_count_as_previously_active(self, collector):
        # No commits in the earlier window: they cannot have departed.
        assert collector._analyze_abandonment([{"weeks": _weeks(0, 5)}])["measurable"] is False

    def test_short_history_is_skipped(self, collector):
        assert collector._analyze_abandonment(
            [{"weeks": [{"c": 1}] * 30}])["measurable"] is False

    def test_no_stats(self, collector):
        out = collector._analyze_abandonment([])
        assert out["measurable"] is False
        assert out["departure_rate"] is None

    def test_full_departure(self, collector):
        assert collector._analyze_abandonment([{"weeks": _weeks(2, 0)}])["departure_rate"] == 1.0


class TestChannels:
    def test_repo_flags(self, collector):
        out = collector._analyze_channels(
            {"has_discussions": True, "has_wiki": True}, "", wiki_has_content=True)
        assert out["found"] == ["GitHub Discussions", "Wiki"]

    def test_empty_wiki_is_not_a_channel(self, collector):
        # has_wiki is on by default for every repository, pages or not.
        out = collector._analyze_channels({"has_wiki": True}, "", wiki_has_content=False)
        assert "Wiki" not in out["found"]

    def test_issue_tracker_used_by_community_counts(self, collector):
        out = collector._analyze_channels({"has_issues": True}, "", community_issues=12)
        assert "GitHub Issues" in out["found"]
        assert out["community_issues_last_year"] == 12

    @pytest.mark.parametrize("repo_info,count", [
        ({"has_issues": True}, 2),      # too little outside traffic
        ({"has_issues": True}, None),   # couldn't be measured
        ({"has_issues": False}, 50),    # tracker disabled
    ])
    def test_issue_tracker_not_counted(self, collector, repo_info, count):
        out = collector._analyze_channels(repo_info, "", community_issues=count)
        assert "GitHub Issues" not in out["found"]

    @pytest.mark.parametrize("text,label", [
        ("Join our mailing list at groups.google.com/g/x", "Mailing list"),
        ("Chat with us on https://slack.com/x", "Chat (Slack/Discord/Matrix)"),
        ("Ask on our forum", "Forum"),
        ("File a ticket in Jira", "Help desk"),
    ])
    def test_readme_channels(self, collector, text, label):
        assert label in collector._analyze_channels({}, text)["found"]

    def test_plain_readme_finds_nothing(self, collector):
        assert collector._analyze_channels({}, "A fast I/O library.")["count"] == 0

    def test_count_matches_found(self, collector):
        out = collector._analyze_channels({"has_discussions": True},
                                          "our mailing list and forum")
        assert out["count"] == len(out["found"]) == 3


class TestCountCommunityIssues:
    def _run(self, pages):
        import asyncio
        from tests.fakes import FakeForge
        forge = FakeForge(recent_issue_pages=pages)
        return asyncio.run(ActiveMaintenanceCollector(forge)._count_community_issues(None, "o/r")), forge

    @staticmethod
    def _page(outside, inside):
        return [{"is_outsider": True}] * outside + [{"is_outsider": False}] * inside

    def test_counts_only_outside_authors(self):
        count, _ = self._run([self._page(3, 2)])
        assert count == 3

    def test_failure_is_none_not_zero(self):
        assert self._run([None])[0] is None


class TestCountCommunityIssuesPaging:
    """Maintainer-filed tickets can fill the newest 100 issues (AMReX: 98 of
    100) while the year holds plenty from outside -- keep paging."""

    _page = staticmethod(TestCountCommunityIssues._page)

    def _run(self, pages):
        return TestCountCommunityIssues._run(self, pages)

    def test_pages_past_a_maintainer_filled_first_page(self):
        count, _ = self._run([self._page(2, 98), self._page(10, 90)])
        assert count == 12

    def test_stops_once_the_threshold_is_met(self):
        count, _ = self._run([self._page(6, 94), self._page(50, 50)])
        assert count == 6

    def test_stops_on_a_short_page(self):
        count, _ = self._run([self._page(1, 30), self._page(50, 50)])
        assert count == 1

    def test_later_page_failure_keeps_the_lower_bound(self):
        count, _ = self._run([self._page(2, 98), None])
        assert count == 2


class TestRelatedRepositories:
    def test_contributor_who_moved_repos_is_not_departed(self, collector):
        weeks_old = [{"w": i, "c": 1 if i < 52 else 0} for i in range(104)]
        weeks_new = [{"w": i, "c": 1 if i >= 52 else 0} for i in range(104)]
        main = [{"author": {"login": "Alice"}, "weeks": weeks_old}]
        companion = [{"author": {"login": "alice"}, "weeks": weeks_new}]
        alone = collector._analyze_abandonment(main)
        merged = collector._analyze_abandonment(collector._merge_contributor_stats([main, companion]))
        assert alone["departed"] == 1
        assert merged["departed"] == 0 and merged["previously_active"] == 1

    def test_related_repositories_are_read_from_catalog_entry(self):
        import asyncio
        from tests.fakes import FakeForge
        calls = []
        forge = FakeForge()

        async def stats(client, ref):
            calls.append(ref)
            return []
        forge.contributor_weekly_stats = stats
        asyncio.run(ActiveMaintenanceCollector(forge).collect({
            "name": "spack", "repo_url": "https://github.com/spack/spack",
            "related_repositories": ["spack/spack-packages"]}))
        assert calls == ["o/r", "spack/spack-packages"]


class TestVersionTagsAsReleases:
    def _run(self, releases, graphql):
        import asyncio

        class Resp:
            def __init__(self, status, data):
                self.status_code, self._data = status, data

            def json(self):
                return self._data

        class Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, headers=None, params=None):
                return Resp(200, releases)

            async def post(self, url, headers=None, json=None):
                return Resp(200, graphql)

        from forge.github import GitHubForge
        c = ActiveMaintenanceCollector(GitHubForge("token"))
        return asyncio.run(c._get_releases(Client(), "o/r"))

    @staticmethod
    def _tags(*items):
        return {"data": {"repository": {"refs": {"nodes": [
            {"name": n, "target": {"__typename": "Commit", "committedDate": d}} for n, d in items]}}}}

    def test_tag_only_versions_count(self):
        rel = self._run([], self._tags(("v5.0.11", "2026-08-26T00:00:00Z"),
                                       ("v5.0.11rc1", "2026-08-01T00:00:00Z"),
                                       ("v5.0.10", "2026-02-01T00:00:00Z")))
        assert [r["tag_name"] for r in rel] == ["v5.0.11", "v5.0.10"]

    def test_tags_already_released_are_not_doubled(self):
        rel = self._run([{"tag_name": "v2.0", "published_at": "2026-05-01T00:00:00Z"}],
                        self._tags(("v2.0", "2026-04-30T00:00:00Z"), ("v1.9", "2025-12-01T00:00:00Z")))
        assert [r["tag_name"] for r in rel] == ["v2.0", "v1.9"]

    def test_annotated_tag_uses_its_own_date(self):
        g = {"data": {"repository": {"refs": {"nodes": [{"name": "v1.0", "target": {
            "__typename": "Tag", "tagger": {"date": "2026-01-02T00:00:00Z"},
            "target": {"committedDate": "2025-06-01T00:00:00Z"}}}]}}}}
        assert self._run([], g)[0]["published_at"] == "2026-01-02T00:00:00Z"

    def test_compatibility_snapshots_are_not_releases(self):
        rel = self._run([], self._tags(("compass-2026-03-21", "2026-03-21T00:00:00Z"),
                                       ("release-2022.05.15", "2022-05-15T00:00:00Z")))
        assert [r["tag_name"] for r in rel] == ["release-2022.05.15"]


class TestPlatformLabels:
    def test_gitlab_tracker_is_labelled_gitlab(self):
        from tests.fakes import gitlab_fake
        out = ActiveMaintenanceCollector(gitlab_fake())._analyze_channels(
            {"has_issues": True}, "", community_issues=100)
        assert "GitLab Issues" in out["found"]
        assert not any("GitHub" in c for c in out["found"])


def _ago(days):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestReleases:
    def _releases(self, release_list, tags=()):
        import asyncio
        forge = FakeForge(release_list=release_list, version_tag_list=list(tags))
        c = ActiveMaintenanceCollector(forge)
        return c._analyze_releases(asyncio.run(c._get_releases(None, "o/r")))

    def test_back_filled_history_is_dated_by_its_commits(self):
        # upcxx published its whole release history as Release objects in
        # one afternoon; created_at is each tagged commit's date.
        out = self._releases([
            {"tag_name": "upcxx-2025.10.0", "published_at": _ago(250), "created_at": _ago(410)},
            {"tag_name": "upcxx-2023.3.0", "published_at": _ago(249), "created_at": _ago(1360)},
            {"tag_name": "upcxx-2022.9.0", "published_at": _ago(249), "created_at": _ago(1540)},
        ])
        assert out["latest_release"] == "upcxx-2025.10.0"
        assert out["releases_last_year"] == 0
        assert out["days_since_latest_release"] == 410

    def test_prereleases_and_snapshots_are_not_counted(self):
        out = self._releases([
            {"tag_name": "vstable_2026_12_09", "published_at": _ago(5), "prerelease": True},
            {"tag_name": "aurora-5.0.2.20261205", "published_at": _ago(12)},
            {"tag_name": "v5.1.0b1", "published_at": _ago(30), "prerelease": True},
            {"tag_name": "v5.0.2", "published_at": _ago(80)},
            {"tag_name": "v5.0.1rc3", "published_at": _ago(250)},
            {"tag_name": "draft", "published_at": None, "draft": True},
        ], tags=[{"tag_name": "1.0.1.post0", "published_at": _ago(45), "from_tag": True}])
        assert out["latest_release"] == "v5.0.2"
        assert out["releases_last_year"] == 1

    def test_reads_past_the_first_page_within_a_year(self):
        out = self._releases([{"tag_name": f"2.0.{n}", "published_at": _ago(1 + n)} for n in range(150)])
        assert out["releases_last_year"] == 150


class TestContributors:
    def test_bots_are_excluded_and_unlinked_authors_counted(self, collector):
        out = collector._analyze_contributors([
            {"identity": "alice", "commit_count": 50},
            {"identity": "claude", "commit_count": 40},
            {"identity": "lc-bot", "commit_count": 30},
            {"identity": "ci[bot]", "commit_count": 30, "is_bot": True},
            {"identity": None, "name": "Bob", "email": "bob@x.org", "commit_count": 45, "anonymous": True},
            {"identity": None, "name": "Carol", "email": "carol@x.org", "commit_count": 5, "anonymous": True},
        ])
        assert out["total_contributors"] == 3
        assert out["bus_factor"] == 2
        assert out["automation_accounts_excluded"] == 3
        assert out["unlinked_authors"] == 2

    def test_abandonment_ignores_bots(self, collector):
        stats = [{"author": {"login": "dependabot[bot]"}, "weeks": _weeks(1, 0)},
                 {"author": {"login": "alice"}, "weeks": _weeks(1, 1)}]
        out = collector._analyze_abandonment(stats)
        assert out["previously_active"] == 1 and out["departed"] == 0

    def test_missing_statistics_are_a_gap_not_a_young_project(self, collector):
        assert collector._analyze_abandonment([])["reason"] == "unavailable"
        assert collector._analyze_abandonment(
            [{"author": {"login": "a"}, "weeks": _weeks(0, 1)}])["reason"] == "short_history"


class TestMostActiveBranch:
    def _measure(self, branches, dates, default_total):
        import asyncio
        forge = FakeForge()

        async def activity(client, ref, since):
            return {"default_branch": "main", "branches": branches}

        async def commit_dates(client, ref, branch, since, limit=1000):
            return dates
        forge.branch_activity, forge.branch_commit_dates = activity, commit_dates
        c = ActiveMaintenanceCollector(forge)
        base = c._analyze_commits({"participation": {"all": [0] * 51 + [default_total]},
                                   "last_commit": {"committer_date": _ago(150)}})
        return asyncio.run(c._measure_most_active_branch(None, "o/r", base))

    def test_gitflow_develop_is_measured(self):
        out = self._measure(
            [{"name": "main", "commits_since": 2}, {"name": "develop", "commits_since": 30}],
            [_ago(d) for d in range(1, 300, 10)], default_total=2)
        assert out["branch"] == "develop" and out["default_branch"] == "main"
        assert out["total_commits_52w"] == 30 and out["default_branch_commits_52w"] == 2
        assert out["days_since_last_commit"] == 1
        assert out["recent_trend"] != "inactive"

    def test_inactive_default_branch_with_an_active_feature_branch(self):
        # torchbraid: nothing on master for a year, 11 commits on cmake-version.
        out = self._measure([{"name": "cmake-version", "commits_since": 11}],
                            [_ago(d) for d in (48, 60, 70, 90, 100, 120, 130, 150, 160, 170, 180)],
                            default_total=0)
        assert out["branch"] == "cmake-version" and out["total_commits_52w"] == 11

    def test_feature_branch_cut_from_the_default_is_not_switched_to(self):
        out = self._measure([{"name": "users/x/fix", "commits_since": 120}], [_ago(1)], default_total=100)
        assert "branch" not in out and out["default_branch"] == "main"
        assert out["total_commits_52w"] == 100

    def test_gap_leaves_the_default_branch_figures(self):
        import asyncio
        c = ActiveMaintenanceCollector(FakeForge())
        base = {"total_commits_52w": 7}
        assert asyncio.run(c._measure_most_active_branch(None, "o/r", base)) == {"total_commits_52w": 7}


class TestProjectOwnedChannels:
    @pytest.mark.parametrize("ref,readme", [
        ("BerkeleyLab/caffeine", "[MPI]: https://www.mpi-forum.org"),
        ("BerkeleyLab/StFT", "Paper: https://openreview.net/forum?id=abc123"),
        ("CHIP-SPV/chipStar", "discussed [here](https://discourse.llvm.org/t/add-gcc-install-dir/65091/14)."),
    ])
    def test_someone_elses_forum_is_not_the_projects(self, ref, readme):
        out = ActiveMaintenanceCollector(FakeForge())._analyze_channels({}, readme, ref=ref)
        assert "Forum" not in out["found"]

    @pytest.mark.parametrize("ref,readme", [
        ("HDFGroup/hdf5", "Ask on https://forum.hdfgroup.org/c/hdf5"),
        ("llvm/llvm-project", "Discuss at https://discourse.llvm.org/"),
        ("o/r", "Questions? Post on our user forum."),
    ])
    def test_the_projects_own_forum_counts(self, ref, readme):
        out = ActiveMaintenanceCollector(FakeForge())._analyze_channels({}, readme, ref=ref)
        assert "Forum" in out["found"]

    def test_chat_invite_counts_without_the_project_name(self):
        out = ActiveMaintenanceCollector(FakeForge())._analyze_channels(
            {}, "Join us: https://discord.gg/Xy7aB", ref="o/r")
        assert "Chat (Slack/Discord/Matrix)" in out["found"]


class TestCommunityTrackerUse:
    def _count(self, issues, prs, maintainers=None):
        import asyncio
        forge = FakeForge(recent_issue_pages=[issues], pr_list=prs)
        return asyncio.run(ActiveMaintenanceCollector(forge)._count_community_issues(
            None, "o/r", maintainers or set()))

    def test_outside_pull_requests_count_too(self):
        # superlu: 4 outside issues and 19 outside pull requests in a year.
        issues = [{"is_outsider": True, "user": {"login": f"u{n}"}} for n in range(4)]
        prs = [{"is_outsider": True, "user": {"login": f"p{n}"}, "created_at": _ago(n + 1)} for n in range(19)]
        assert self._count(issues, prs) >= 5

    def test_main_committers_and_bots_are_not_outsiders(self):
        issues = [{"is_outsider": True, "user": {"login": "Lead"}},
                  {"is_outsider": True, "user": {"login": "dependabot[bot]"}}]
        prs = [{"is_outsider": True, "user": {"login": "lead"}, "created_at": _ago(3)}]
        assert self._count(issues, prs, {"lead"}) == 0

    def test_old_pull_requests_are_not_counted(self):
        prs = [{"is_outsider": True, "user": {"login": "x"}, "created_at": _ago(400)}]
        assert self._count([], prs) == 0


class TestMaintenanceWarnings:
    def test_stale_push_fails_the_collector_score_too(self, collector):
        from collectors.ecosystem.active_maintenance import maintenance_warnings
        indicators = {"archived": False, "maintenance_signals": [], "days_since_last_push": 477}
        assert maintenance_warnings(indicators) == ["no push in 477 days"]
        score = collector._calculate_score(indicators, {}, {}, {})
        assert "no push in 477 days" in score["details"][0]


class TestCountCommunityIssuesUnknownMembership:
    def test_unknown_membership_is_unknown_not_everyone(self):
        # GitLab without a token can't read members: is_outsider is None.
        count, _ = TestCountCommunityIssues._run(self, [[{"is_outsider": None}] * 5])
        assert count is None


class TestContributorWindow:
    def _analyze(self, window, counts):
        from tests.fakes import FakeForge
        forge = FakeForge(CONTRIBUTOR_COMMIT_WINDOW=window)
        return ActiveMaintenanceCollector(forge)._analyze_contributors(
            [{"identity": str(n), "commit_count": c} for n, c in enumerate(counts)])

    def test_full_window_is_labelled(self):
        # GitLab's contributors endpoint counts the newest 2,000 commits only.
        assert self._analyze(2000, [1500, 500])["commit_window"] == 2000

    def test_history_shorter_than_window_is_whole_history(self):
        assert "commit_window" not in self._analyze(2000, [300, 200])

    def test_forge_without_window(self):
        assert "commit_window" not in self._analyze(None, [1500, 500])


class TestTruncatedParticipation:
    def test_truncated_flag_passes_through(self, collector):
        result = collector._analyze_commits({"participation": {"all": [1] * 52, "truncated": True}})
        assert result["truncated"] is True
        assert result["total_commits_52w"] == 52

    def test_complete_participation_has_no_flag(self, collector):
        assert "truncated" not in collector._analyze_commits({"participation": {"all": [1] * 52}})
