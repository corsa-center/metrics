"""Unit tests for OutreachCollector (CASS Section 4.2.5)."""

import asyncio
import pytest
from formatters.dashboard import DashboardFormatter
from unittest.mock import AsyncMock, patch

from collectors.common import COLLECTION_GAP, RepoTree
from collectors.ecosystem.outreach import OutreachCollector, _ONBOARDING_LABELS
from tests.fakes import FakeForge


@pytest.fixture
def collector():
    return OutreachCollector(FakeForge())


class TestContributorGrowth:
    def test_new_contributor_is_one_with_no_prior_history(self, collector):
        # alice has 3 all-time and 3 recent → entirely new.
        # bob has 50 all-time but only 2 recent → an existing contributor.
        contributors = [{"identity": "alice", "commit_count": 3},
                        {"identity": "bob", "commit_count": 50}]
        recent = {"alice": 3, "bob": 2}
        g = collector._analyze_contributor_growth(contributors, recent)
        assert g["new_contributors"] == 1

    def test_retention_counts_newcomers_who_came_back(self, collector):
        contributors = [{"identity": "a", "commit_count": 1},
                        {"identity": "b", "commit_count": 4},
                        {"identity": "c", "commit_count": 1}]
        recent = {"a": 1, "b": 4, "c": 1}
        g = collector._analyze_contributor_growth(contributors, recent)
        assert g["new_contributors"] == 3
        assert g["retained_new_contributors"] == 1   # only b has >= 2
        assert g["retention_rate"] == pytest.approx(33.3)

    def test_retention_is_none_without_newcomers(self, collector):
        contributors = [{"identity": "bob", "commit_count": 50}]
        g = collector._analyze_contributor_growth(contributors, {"bob": 2})
        assert g["new_contributors"] == 0
        assert g["retention_rate"] is None

    def test_lifecycle_buckets(self, collector):
        contributors = [
            {"identity": "one", "commit_count": 1},
            {"identity": "two", "commit_count": 4},
            {"identity": "three", "commit_count": 5},
            {"identity": "four", "commit_count": 900},
        ]
        g = collector._analyze_contributor_growth(contributors, {})
        assert g["lifecycle"] == {"one_time": 1, "casual": 1, "repeat": 2}

    def test_no_contributors(self, collector):
        g = collector._analyze_contributor_growth([], {})
        assert g["total_contributors"] == 0
        assert g["retention_rate"] is None

    def test_recent_author_absent_from_contributors_is_ignored(self, collector):
        # /contributors is capped at 5 pages; an author beyond it must not be
        # miscounted as new just because their total is unknown.
        g = collector._analyze_contributor_growth(
            [{"identity": "known", "commit_count": 10}], {"unknown": 3}
        )
        assert g["new_contributors"] == 0


class TestScoring:
    def _score(self, collector, growth=None, issues=None, onboarding=None):
        return collector._calculate_score(
            growth or {}, issues or {}, onboarding or {"found": []}
        )

    def test_three_submetrics_stay_uncollected(self, collector):
        growth = {"new_contributors": 5, "retention_rate": 40.0}
        sub = self._score(collector, growth)["sub_scores"]
        uncollected = [k for k, v in sub.items() if v.get("not_collected")]
        assert len(uncollected) == 3
        # The 3 permanently-uncollected submetrics must not inflate the
        # denominator -- only the 5 actually-measured ones are scorable.
        assert self._score(collector, growth)["max_score"] == 5

    def test_retention_threshold(self, collector):
        assert self._score(collector, {"retention_rate": 50, "new_contributors": 4})["sub_scores"][
            "contributor_retention"]["passing"]
        assert not self._score(collector, {"retention_rate": 49, "new_contributors": 4})["sub_scores"][
            "contributor_retention"]["passing"]

    def test_retention_of_too_few_newcomers_is_unmarked(self, collector):
        for growth in ({"new_contributors": 0, "retention_rate": None},
                       {"new_contributors": 2, "retention_rate": 0.0}):
            s = self._score(collector, growth)
            assert s["sub_scores"]["contributor_retention"]["insufficient_sample"]
            assert s["max_score"] == 4

    def test_truncated_contributor_list_is_not_measurable(self, collector):
        contributors = [{"identity": f"core{i}", "commit_count": 500} for i in range(20)]
        recent = {**{f"core{i}": 50 for i in range(20)}, **{f"new{i}": 1 for i in range(30)}}
        growth = collector._analyze_contributor_growth(contributors, recent)
        assert growth["contributor_list_truncated"]
        sub = self._score(collector, growth)["sub_scores"]
        for key in ("new_contributor_tracking", "contributor_retention", "contributor_lifecycle"):
            assert sub[key].get("unmeasured"), key
            assert "Not measurable" in sub[key]["value"]

    def test_one_or_two_unlisted_authors_is_not_truncation(self, collector):
        # The contributor list lags new commits slightly; that isn't truncation.
        contributors = [{"identity": f"c{i}", "commit_count": 5} for i in range(10)]
        recent = {**{f"c{i}": 5 for i in range(10)}, "brand_new": 1}
        assert not collector._analyze_contributor_growth(contributors, recent)["contributor_list_truncated"]

    def test_capped_commit_window_leaves_new_contributors_unmeasured(self, collector):
        growth = {"new_contributors": 0, "retention_rate": None, "commit_window_truncated": True}
        sub = self._score(collector, growth)["sub_scores"]
        assert sub["new_contributor_tracking"].get("unmeasured")
        assert not sub["contributor_lifecycle"].get("unmeasured")

    def test_good_first_issue_needs_open_ones(self, collector):
        # Closed-only history doesn't help a newcomer arriving today.
        s = self._score(collector, issues={"total": 5, "open": 0, "closed": 5})
        assert not s["sub_scores"]["good_first_issue"]["passing"]
        s = self._score(collector, issues={"total": 5, "open": 2, "closed": 3})
        assert s["sub_scores"]["good_first_issue"]["passing"]
    def test_onboarding_threshold(self, collector):
        assert not self._score(collector, onboarding={"found": ["a", "b"]})[
            "sub_scores"]["onboarding_infrastructure"]["passing"]
        assert self._score(collector, onboarding={"found": ["a", "b", "c"]})[
            "sub_scores"]["onboarding_infrastructure"]["passing"]



class TestNewcomerLabelQuery:
    def test_counts_ask_for_any_of_the_labels(self, collector):
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS
        asyncio.run(collector._get_newcomer_issues(None, "o/r"))
        filters = [c[1] for c in collector.forge.calls if c[0] == "count_issues"]
        assert sorted(f["state"] for f in filters) == ["closed", "open"]
        assert all(f["labels"] == _NEWCOMER_LABELS for f in filters)

    def test_repository_labels_in_their_own_naming_are_used(self, collector):
        labels = [{"name": n} for n in ["bug", "is:good-first-issue", "is:help-wanted",
                                          "difficulty: easy", "easy-to-review-ish", "reg:helper-scripts"]]
        collector.forge.label_list = labels
        got = asyncio.run(collector._newcomer_labels(None, "o/r"))
        assert got == (["is:good-first-issue", "difficulty: easy"], "repository")

    def test_no_matching_labels_falls_back_to_common_names(self, collector):
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS
        collector.forge.label_list = [{"name": "bug"}]
        assert asyncio.run(collector._newcomer_labels(None, "o/r")) == (_NEWCOMER_LABELS, "default")
        collector.forge.gaps = {"labels"}
        assert asyncio.run(collector._newcomer_labels(None, "o/r")) == (_NEWCOMER_LABELS, "unreadable")



class TestEmptyResult:
    def test_invalid_url(self, collector):
        import asyncio
        r = asyncio.run(collector.collect({"name": "x", "repo_url": "not-a-url"}))
        assert r["overall_score"]["score"] == 0
        assert r["overall_score"]["max_score"] == 5


class TestScoringGapHandling:
    def _score(self, collector, growth=None, issues=None, onboarding=None,
               contributors_gap=False, commits_gap=False):
        return collector._calculate_score(
            growth or {}, issues or {}, onboarding or {"found": []},
            contributors_gap, commits_gap,
        )

    def test_no_new_contributors_under_gap_is_not_collected(self, collector):
        s = self._score(collector, contributors_gap=True)
        entry = s["sub_scores"]["new_contributor_tracking"]
        assert entry["passing"] is False
        assert entry["not_collected"] is True

    def test_new_contributors_found_survives_a_gap(self, collector):
        s = self._score(collector, growth={"new_contributors": 2}, contributors_gap=True)
        entry = s["sub_scores"]["new_contributor_tracking"]
        assert entry["passing"] is True
        assert "not_collected" not in entry

    def test_retention_under_commits_gap_is_not_collected(self, collector):
        s = self._score(collector, commits_gap=True)
        assert s["sub_scores"]["contributor_retention"]["not_collected"] is True

    def test_lifecycle_ignores_commits_gap(self, collector):
        # Lifecycle buckets are derived only from the contributors list, not
        # recent commits, so a commits-only gap doesn't taint it.
        s = self._score(collector, commits_gap=True)
        assert "not_collected" not in s["sub_scores"]["contributor_lifecycle"]

    def test_lifecycle_under_contributors_gap_is_not_collected(self, collector):
        s = self._score(collector, contributors_gap=True)
        assert s["sub_scores"]["contributor_lifecycle"]["not_collected"] is True

    def test_good_first_issue_under_gap_is_not_collected(self, collector):
        s = self._score(collector, issues={"total": 0, "open": 0, "closed": 0, "not_collected": True})
        assert s["sub_scores"]["good_first_issue"]["not_collected"] is True

    def test_onboarding_under_gap_is_not_collected(self, collector):
        s = self._score(collector, onboarding={"found": [], "not_collected": ["Issue templates"]})
        assert s["sub_scores"]["onboarding_infrastructure"]["not_collected"] is True

    def test_everything_gapped_reports_not_collected_status(self, collector):
        s = self._score(
            collector,
            issues={"total": 0, "open": 0, "closed": 0, "not_collected": True},
            onboarding={"found": [], "not_collected": list(_ONBOARDING_LABELS)},
            contributors_gap=True, commits_gap=True,
        )
        assert s["score"] is None
        assert s["max_score"] == 0
        assert s["status"] == "not_collected"


class TestGetContributorsGapHandling:
    def test_gap_on_first_page_reports_gap_with_partial_results(self, collector):
        collector.forge.gaps = {"contributors"}
        contributors, saw_gap = asyncio.run(collector._get_contributors(None, "o/r"))
        assert contributors == []
        assert saw_gap is True

    def test_gap_after_a_successful_first_page_keeps_what_was_fetched(self, collector):
        async def contributors(client, ref, *, per_page=100, page=1):
            if page == 1:
                return [{"identity": f"u{i}", "commit_count": 5} for i in range(100)]
            return COLLECTION_GAP
        collector.forge.contributors = contributors

        contributors_out, saw_gap = asyncio.run(collector._get_contributors(None, "o/r"))
        assert len(contributors_out) == 100
        assert saw_gap is True

    def test_clean_exhaustion_is_not_a_gap(self, collector):
        contributors, saw_gap = asyncio.run(collector._get_contributors(None, "o/r"))
        assert contributors == []
        assert saw_gap is False


class TestRecentCommitWindow:
    def _walk(self, collector, total_commits):
        collector.forge.commit_list = [{"author_identity": "a", "author_account": "a"}] * total_commits
        return asyncio.run(collector._get_recent_commit_authors(None, "o/r"))

    def test_hitting_the_page_cap_is_truncation(self, collector):
        from collectors.ecosystem.outreach import _MAX_COMMIT_PAGES
        counts, gap, truncated = self._walk(collector, _MAX_COMMIT_PAGES * 100 + 1)
        assert truncated and not gap

    def test_reaching_the_end_is_not_truncation(self, collector):
        _, _, truncated = self._walk(collector, 150)
        assert not truncated


class TestGetNewcomerIssuesGapHandling:
    def test_open_search_failure_with_zero_is_not_collected(self, collector):
        collector.forge.issue_count = lambda **f: None if f["state"] == "open" else 3
        result = asyncio.run(collector._get_newcomer_issues(None, "o/r"))
        assert result["not_collected"] is True

    def test_open_confirmed_nonzero_survives_a_closed_gap(self, collector):
        collector.forge.issue_count = lambda **f: 4 if f["state"] == "open" else None
        result = asyncio.run(collector._get_newcomer_issues(None, "o/r"))
        assert result["open"] == 4
        assert "not_collected" not in result


class TestCheckOnboarding:
    """_check_onboarding now takes a RepoTree (or COLLECTION_GAP) directly --
    see corsa-center/metrics#49 and METRIC_BLIND_SPOTS.md class F2.
    """

    def test_gap_tree_reports_all_labels_not_collected(self, collector):
        result = collector._check_onboarding(COLLECTION_GAP)
        assert result["found"] == []
        assert set(result["not_collected"]) == set(_ONBOARDING_LABELS)

    def test_contributing_guide_found(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["CONTRIBUTING.md"], truncated=False)
        result = collector._check_onboarding(tree)
        assert "Contributing guide" in result["found"]

    def test_issue_template_directory_counts(self, collector):
        tree = RepoTree(FakeForge(), "o/r", [".github/ISSUE_TEMPLATE/bug_report.md"], truncated=False)
        result = collector._check_onboarding(tree)
        assert "Issue templates" in result["found"]

    def test_getting_started_guide_found_at_an_unenumerated_path(self, collector):
        # AMReX-Codes/amrex's actual location -- none of the six literal
        # paths this check used to enumerate would have matched it.
        tree = RepoTree(
            FakeForge(), "o/r",
            ["Docs/sphinx_documentation/source/GettingStarted.rst"],
            truncated=False,
        )
        result = collector._check_onboarding(tree)
        assert "Getting-started guide" in result["found"]

    def test_missing_resources_are_confirmed_absent_not_gapped(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        result = collector._check_onboarding(tree)
        assert result["found"] == []
        assert set(result["missing"]) == set(_ONBOARDING_LABELS)
        assert result["not_collected"] == []

    def test_contributing_guide_in_nested_docs_tree(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["src/docs/sphinx/developer/contributing.rst"], truncated=False)
        assert "Contributing guide" in collector._check_onboarding(tree)["found"]

    def test_bundled_subproject_contributing_guide_not_counted(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["packages/lib/docs/CONTRIBUTING.md"], truncated=False)
        assert "Contributing guide" in collector._check_onboarding(tree)["missing"]

    def test_top_level_tutorial_directory_counts(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["tutorial/00_hello/main.cc"], truncated=False)
        assert "Getting-started guide" in collector._check_onboarding(tree)["found"]


class TestReadmeOnboarding:
    def _missing_all(self, collector):
        return collector._check_onboarding(RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False))

    def test_readme_getting_started_section_counts(self, collector):
        onboarding = self._missing_all(collector)
        collector._credit_readme(onboarding, "# Proj\n\n## Installing / Getting started\n\nmake\n")
        assert onboarding["found"] == ["Getting-started guide"]
        assert "Getting-started guide" not in onboarding["missing"]

    def test_readme_contributing_section_needs_a_process(self, collector):
        onboarding = self._missing_all(collector)
        collector._credit_readme(onboarding, "## Contributing\n\nWe welcome contributions!\n")
        assert "Contributing guide" in onboarding["missing"]
        collector._credit_readme(onboarding, "## Contributing\n\nFork the repo and open a pull request.\n")
        assert "Contributing guide" in onboarding["found"]

    def test_readme_is_fetched_only_when_something_is_missing(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["CONTRIBUTING.md", ".github/ISSUE_TEMPLATE.md",
                                   ".github/PULL_REQUEST_TEMPLATE.md", "docs/quickstart.md"],
                        truncated=False)
        with patch.object(collector, "_get_contributors", new=AsyncMock(return_value=([], False))), \
             patch.object(collector, "_get_recent_commit_authors", new=AsyncMock(return_value=({}, False, False))), \
             patch.object(collector, "_get_newcomer_issues", new=AsyncMock(return_value={"open": 0, "closed": 0, "total": 0})), \
             patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector.forge, "readme", new=AsyncMock(return_value="")) as readme:
            result = asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))
        readme.assert_not_called()
        assert len(result["onboarding"]["found"]) == 4


class TestCommitsWithoutAnAccount:
    def test_unlinked_commits_are_not_counted_as_unlisted_authors(self, collector):
        # ADIOS2 regression: commits whose author has no GitHub account were
        # counted by display name, which never matches the contributor list
        # (keyed by login), so Retention and Lifecycle read "not measurable".
        collector.forge.commit_list = (
            [{"author_identity": "alice", "author_account": "alice"}] * 3
            + [{"author_identity": f"Jane Doe {i}", "author_account": None} for i in range(6)]
        )
        counts, gap, truncated = asyncio.run(collector._get_recent_commit_authors(None, "o/r"))
        assert counts == {"alice": 3}
        growth = collector._analyze_contributor_growth(
            [{"identity": "alice", "commit_count": 40}], counts)
        assert growth["contributor_list_truncated"] is False


class TestEvidence:
    """What the report shows under the 4.2.5 rows (#99)."""

    def test_newcomer_labels_from_the_repository(self, collector):
        ev = collector._newcomer_label_evidence(
            {"labels_queried": ["is:good-first-issue", "difficulty: easy"], "labels_source": "repository"})
        assert ev == {"found": [{"text": "Newcomer labels in the repository: is:good-first-issue, difficulty: easy"}]}

    def test_no_newcomer_label_of_its_own_says_so_and_what_was_counted(self, collector):
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS
        ev = collector._newcomer_label_evidence(
            {"labels_queried": _NEWCOMER_LABELS, "labels_source": "default"})
        assert ev["missing"][0]["text"].startswith("a newcomer label among the repository's own labels")
        assert [p["path"] for p in ev["searched"][0]["paths"]] == _NEWCOMER_LABELS

    def test_unreadable_labels_claim_no_absence(self, collector):
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS
        ev = collector._newcomer_label_evidence(
            {"labels_queried": _NEWCOMER_LABELS, "labels_source": "unreadable"})
        assert "missing" not in ev
        assert "couldn't be read" in ev["searched"][0]["text"]

    def test_gapped_issue_count_claims_nothing(self, collector):
        assert collector._newcomer_label_evidence(
            {"labels_queried": ["x"], "labels_source": "repository", "not_collected": True}) == {}

    def test_newcomer_issue_search_records_the_label_source(self, collector):
        collector.forge.label_list = [{"name": "good first issue"}]
        assert asyncio.run(collector._get_newcomer_issues(None, "o/r"))["labels_source"] == "repository"

    def test_onboarding_names_files_found_and_where_others_were_looked_for(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["docs/CONTRIBUTING.md", "README.md"], truncated=False)
        onboarding = collector._check_onboarding(tree)
        assert onboarding["details"]["Contributing guide"]["path"] == "docs/CONTRIBUTING.md"
        ev = collector._onboarding_evidence(onboarding)
        assert ev["found"] == [{"text": "Contributing guide", "path": "docs/CONTRIBUTING.md",
                                "url": "https://github.com/o/r/blob/HEAD/docs/CONTRIBUTING.md"}]
        assert [m["text"] for m in ev["missing"]] == [
            "Issue templates", "Pull request template", "Getting-started guide"]
        pr = next(s for s in ev["searched"] if s["text"].startswith("Pull request template"))
        # GitHub's two spellings of the template differ only in case.
        assert [p["path"] for p in pr["paths"]] == [
            "PULL_REQUEST_TEMPLATE.md", ".github/PULL_REQUEST_TEMPLATE.md"]

    def test_readme_section_is_named_as_such_and_searched_when_read(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        with patch.object(collector, "_get_contributors", new=AsyncMock(return_value=([], False))), \
             patch.object(collector, "_get_recent_commit_authors", new=AsyncMock(return_value=({}, False, False))), \
             patch.object(collector, "_get_newcomer_issues", new=AsyncMock(return_value={"open": 0, "closed": 0, "total": 0})), \
             patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)), \
             patch.object(collector.forge, "readme", new=AsyncMock(return_value="## Quick start\n\nmake\n")):
            result = asyncio.run(collector.collect({"name": "r", "repo_url": "https://github.com/o/r"}))
        ev = result["overall_score"]["sub_scores"]["onboarding_infrastructure"]["evidence"]
        assert {"text": "Getting-started guide as a README section", "path": "README.md",
                "url": "https://github.com/o/r/blob/HEAD/README.md"} in ev["found"]
        contributing = next(s for s in ev["searched"] if s["text"].startswith("Contributing guide"))
        assert contributing["paths"][-1] == {
            "path": "a Contributing section describing how to contribute in README.md"}

    def test_gapped_tree_claims_nothing(self, collector):
        ev = collector._onboarding_evidence(collector._check_onboarding(COLLECTION_GAP))
        assert ev == {"found": [], "missing": [], "searched": []}

    def test_report_shows_it_under_the_rows(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS
        collector = OutreachCollector(FakeForge())
        onboarding = collector._check_onboarding(
            RepoTree(FakeForge(), "o/r", ["CONTRIBUTING.md"], truncated=False))
        issues = {"labels_queried": _NEWCOMER_LABELS, "labels_source": "default",
                  "open": 0, "closed": 0, "total": 0}
        outreach = {"overall_score": collector._calculate_score({}, issues, onboarding)}
        metrics = {"dimensions": {
            "impact": {"metadata": {"status": "placeholder"}},
            "ecosystem": {"sub_results": {"outreach": outreach}},
            "quality": {"sub_results": {}},
        }}
        orch = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("o/r", dashboard, metrics, orch._metric_weights())

        gfi = page.index("<b>Good First Issue Effectiveness:</b>")
        onb = page.index("<b>Onboarding Infrastructure Assessment:</b>")
        not_own = page.index("<b>Not found:</b> a newcomer label among the repository")
        assert gfi < not_own < onb
        assert ('<b>Found:</b> Contributing guide in '
                '<a href="https://github.com/o/r/blob/HEAD/CONTRIBUTING.md">CONTRIBUTING.md</a>') in page[onb:]
        assert "<b>Not found:</b> Getting-started guide" in page[onb:]


class TestNewcomerLabelsOnly:
    def test_help_wanted_is_not_a_newcomer_label(self):
        from collectors.ecosystem.outreach import _NEWCOMER_LABELS, _NEWCOMER_LABEL_PATTERN
        assert "help wanted" not in _NEWCOMER_LABELS
        for name in ["help wanted", "is:help-wanted", "up for grabs"]:
            assert not _NEWCOMER_LABEL_PATTERN.search(name)

    def test_automation_accounts_are_not_contributors(self, collector):
        growth = collector._analyze_contributor_growth(
            [{"identity": "alice", "commit_count": 9}, {"identity": "claude", "commit_count": 9},
             {"identity": "lc-bot", "commit_count": 9}, {"identity": "ci", "commit_count": 9, "is_bot": True}],
            {})
        assert growth["total_contributors"] == 1
