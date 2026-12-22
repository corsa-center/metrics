"""Unit tests for the 4.2.1 additions to CommunityHealthCollector."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from collectors.common import get_threshold
from tests.fakes import FakeForge
from collectors.ecosystem.community_health import CommunityHealthCollector


@pytest.fixture
def collector():
    # None: every test here either calls pure computation methods, or
    # patches the forge-touching method it exercises directly.
    return CommunityHealthCollector(None)


def _entry(name, path=None):
    return {"name": name, "path": path or name, "type": "file",
            "html_url": f"https://github.com/x/y/blob/HEAD/{path or name}", "size": 100}


class TestCaseInsensitiveDetection:
    def test_title_case_filename_is_found(self, collector):
        # ADIOS2 names its guide Contributing.md; the Contents API is
        # case-sensitive, so an enumerated pattern list missed it entirely.
        index = {"contributing.md": _entry("Contributing.md")}
        out = collector._match_pattern(index, collector.CONTRIBUTING_PATTERNS, "o/r")
        assert out["exists"] is True
        assert out["file_path"] == "Contributing.md"

    @pytest.mark.parametrize("path", ["CONTRIBUTING.markdown", "docs/contributing.markdown",
                                      ".github/CONTRIBUTING.rst", "docs/CONTRIBUTING.txt",
                                      ".github/CODE_OF_CONDUCT"])
    def test_every_extension_github_recognises(self, collector, path):
        # aml has CONTRIBUTING.markdown at its root and showed "Not found".
        index = {path.lower(): _entry(path.rsplit("/", 1)[-1], path)}
        patterns = collector.COC_PATTERNS if "CONDUCT" in path else collector.CONTRIBUTING_PATTERNS
        assert collector._match_pattern(index, patterns, "o/r")["file_path"] == path

    def test_screaming_case_still_found(self, collector):
        index = {"contributing.md": _entry("CONTRIBUTING.md")}
        assert collector._match_pattern(index, collector.CONTRIBUTING_PATTERNS, "o/r")["exists"]

    def test_nested_path_found(self, collector):
        index = {".github/code_of_conduct.md":
                 _entry("CODE_OF_CONDUCT.md", ".github/CODE_OF_CONDUCT.md")}
        assert collector._match_pattern(index, collector.COC_PATTERNS, "o/r")["exists"]

    def test_absent_document(self, collector):
        out = collector._match_pattern({}, collector.GOVERNANCE_PATTERNS, "o/r")
        assert out["exists"] is False
        assert out["file_path"] is None

    def test_first_matching_pattern_wins(self, collector):
        index = {"governance.md": _entry("GOVERNANCE.md"),
                 "docs/governance.md": _entry("governance.md", "docs/governance.md")}
        out = collector._match_pattern(index, collector.GOVERNANCE_PATTERNS, "o/r")
        assert out["file_path"] == "GOVERNANCE.md"

    def test_match_records_which_repo_it_came_from(self, collector):
        index = {"governance.md": _entry("GOVERNANCE.md")}
        out = collector._match_pattern(index, collector.GOVERNANCE_PATTERNS, "kokkos/governance")
        assert out["repository"] == "kokkos/governance"

    def test_negative_result_under_gap_is_not_collected_not_confirmed_absent(self, collector):
        out = collector._match_pattern({}, collector.GOVERNANCE_PATTERNS, "o/r", has_gap=True)
        assert out["exists"] is False
        assert out["not_collected"] is True

    def test_positive_result_under_gap_is_still_trustworthy(self, collector):
        # Found it despite has_gap=True: one of the underlying listings
        # succeeded and had it, so this is real regardless of the other one.
        index = {"governance.md": _entry("GOVERNANCE.md")}
        out = collector._match_pattern(index, collector.GOVERNANCE_PATTERNS, "o/r", has_gap=True)
        assert out["exists"] is True
        assert "not_collected" not in out

    def test_negative_result_without_gap_is_a_confirmed_absence(self, collector):
        out = collector._match_pattern({}, collector.GOVERNANCE_PATTERNS, "o/r", has_gap=False)
        assert out["exists"] is False
        assert "not_collected" not in out

    def test_rst_governance_doc_is_found(self, collector):
        # github.com/AMReX-Codes/amrex documents governance at GOVERNANCE.rst
        # (root of the repo) rather than .md -- an .md/.txt-only pattern
        # list read this as "no governance doc" even though one exists.
        index = {"governance.rst": _entry("GOVERNANCE.rst")}
        out = collector._match_pattern(index, collector.GOVERNANCE_PATTERNS, "AMReX-Codes", "amrex")
        assert out["exists"] is True
        assert out["file_path"] == "GOVERNANCE.rst"


class TestKeywordGroups:
    def _groups(self, collector, text):
        corpus = text.lower()
        return [g for g, terms in collector.GOVERNANCE_KEYWORDS.items()
                if any(t in corpus for t in terms)]

    def test_decision_process(self, collector):
        assert "Decision process" in self._groups(
            collector, "Changes are approved by consensus of the maintainers.")

    def test_roles(self, collector):
        assert "Defined roles" in self._groups(
            collector, "The technical committee reviews all proposals.")

    def test_membership_lifecycle(self, collector):
        assert "Membership lifecycle" in self._groups(
            collector, "Nomination of new committers happens quarterly.")

    def test_conflict_resolution(self, collector):
        assert "Conflict resolution" in self._groups(
            collector, "Disputes are escalated to the steering group.")

    def test_bare_document_matches_nothing(self, collector):
        assert self._groups(collector, "Thanks for your interest in the project.") == []


class TestStaleness:
    def test_three_year_boundary(self, collector):
        assert get_threshold("ecosystem/governance", "Governance Effectiveness Assessment", "stale_days") == 1095


def _found(path):
    return {"exists": True, "file_path": path, "url": f"https://github.com/x/y/blob/HEAD/{path}",
            "size": 10, "content_preview": "", "repository": "x/y"}


def _not_found():
    return {"exists": False, "file_path": None, "url": None, "repository": None}


class TestFallbackRepos:
    """Kokkos is the confirmed real case: kokkos/kokkos has no GOVERNANCE.md
    and no link anywhere to kokkos/governance (checked live via GitHub code
    search), but kokkos/governance itself has GOVERNANCE.md,
    code-of-conduct.md, and a technical charter.
    """

    def test_nothing_missing_skips_fallback_entirely(self, collector):
        coc, gov, contrib = _found("CODE_OF_CONDUCT.md"), _found("GOVERNANCE.md"), _found("CONTRIBUTING.md")
        with patch.object(collector, "_build_file_index", new=AsyncMock()) as mock_index:
            result = asyncio.run(collector._check_fallback_repos(None, "o", coc, gov, contrib))
        mock_index.assert_not_called()
        assert result == (coc, gov, contrib)

    def test_missing_governance_found_in_first_fallback(self, collector):
        coc, contrib = _found("CODE_OF_CONDUCT.md"), _found("CONTRIBUTING.md")
        gov = _not_found()

        async def fake_index(client, ref):
            if ref == "kokkos/governance":
                return {"governance.md": {"path": "GOVERNANCE.md", "html_url": "http://x", "size": 1}}, False
            return {}, False

        with patch.object(collector, "_build_file_index", side_effect=fake_index):
            result_coc, result_gov, result_contrib = asyncio.run(
                collector._check_fallback_repos(None, "kokkos", coc, gov, contrib)
            )
        assert result_gov["exists"] is True
        assert result_gov["repository"] == "kokkos/governance"
        # Untouched entries pass through unchanged.
        assert result_coc is coc
        assert result_contrib is contrib

    def test_falls_through_to_second_fallback_repo(self, collector):
        gov = _not_found()
        calls = []

        async def fake_index(client, ref):
            calls.append(ref)
            if ref == "o/.github":
                return {"governance.md": {"path": "GOVERNANCE.md", "html_url": "http://x", "size": 1}}, False
            return {}, False

        with patch.object(collector, "_build_file_index", side_effect=fake_index):
            _, result_gov, _ = asyncio.run(
                collector._check_fallback_repos(None, "o", _not_found(), gov, _not_found())
            )
        assert calls == ["o/governance", "o/.github"]
        assert result_gov["exists"] is True
        assert result_gov["repository"] == "o/.github"

    def test_stops_once_everything_is_found(self, collector):
        calls = []

        async def fake_index(client, ref):
            calls.append(ref)
            return {
                "governance.md": {"path": "GOVERNANCE.md", "html_url": "http://x", "size": 1},
                "code_of_conduct.md": {"path": "CODE_OF_CONDUCT.md", "html_url": "http://y", "size": 1},
            }, False

        with patch.object(collector, "_build_file_index", side_effect=fake_index):
            asyncio.run(
                collector._check_fallback_repos(None, "o", _not_found(), _not_found(), _found("CONTRIBUTING.md"))
            )
        assert calls == ["o/governance"]  # never needed to try .github

    def test_nonexistent_fallback_repo_does_not_crash(self, collector):
        with patch.object(collector, "_build_file_index", new=AsyncMock(return_value=({}, False))):
            result = asyncio.run(
                collector._check_fallback_repos(None, "o", _not_found(), _not_found(), _not_found())
            )
        assert all(r["exists"] is False for r in result)

    def test_gapped_fallback_repo_reports_not_collected_not_a_confident_absence(self, collector):
        # Both fallback repos gap entirely (e.g. rate-limited) -- the result
        # must not read as a confirmed "no governance", since we never
        # actually got to look.
        with patch.object(collector, "_build_file_index", new=AsyncMock(return_value=({}, True))):
            _, result_gov, _ = asyncio.run(
                collector._check_fallback_repos(None, "o", _not_found(), _not_found(), _not_found())
            )
        assert result_gov["exists"] is False
        assert result_gov["not_collected"] is True


class TestCalculateScore:
    def test_not_collected_excluded_from_denominator_not_scored_as_failure(self, collector):
        result = collector._calculate_score(
            _found("CODE_OF_CONDUCT.md"),
            {"exists": False, "not_collected": True},
            _found("CONTRIBUTING.md"),
        )
        # If the gap silently counted as a failure this would be 2/3, 67%.
        assert result["score"] == 2
        assert result["max_score"] == 2
        assert result["percentage"] == 100.0
        assert "Governance: ? (not collected)" in result["details"]

    def test_all_not_collected_reports_no_percentage(self, collector):
        gap = {"exists": False, "not_collected": True}
        result = collector._calculate_score(gap, gap, gap)
        assert result["max_score"] == 0
        assert result["percentage"] is None

    def test_fully_collected_matches_prior_behavior(self, collector):
        result = collector._calculate_score(
            _found("x"), {"exists": False}, _found("y")
        )
        assert result["score"] == 2
        assert result["max_score"] == 3
        assert result["percentage"] == pytest.approx(66.67)


class TestDeeperLookup:
    def _run(self, collector, paths, readme=None):
        from collectors.common import RepoTree
        forge = FakeForge(readme_text=readme)
        collector.forge = forge
        tree = RepoTree(forge, "o/r", paths, False)
        missing = {"exists": False, "file_path": None, "url": None, "repository": None}
        with patch.object(RepoTree, "fetch", new=AsyncMock(return_value=tree)):
            return asyncio.run(collector._check_deeper(None, "o/r", dict(missing), dict(missing), dict(missing)))

    def test_contributing_guide_in_a_nested_docs_tree(self, collector):
        coc, gov, contrib = self._run(collector, ["src/docs/sphinx/developer_docs/Contributing.rst"])
        assert contrib["exists"] and contrib["file_path"] == "src/docs/sphinx/developer_docs/Contributing.rst"
        assert not coc["exists"] and not gov["exists"]

    @pytest.mark.parametrize("path", [
        "third_party/zlib/docs/CONTRIBUTING.md", "packages/kokkos/docs/CONTRIBUTING.md"])
    def test_bundled_projects_docs_do_not_count(self, collector, path):
        _, _, contrib = self._run(collector, [path])
        assert not contrib["exists"]

    def test_readme_section_with_a_process_counts(self, collector):
        md = "# X\n## Contributing\nPlease fork the repository, use a feature branch and open a pull request.\n## License\n"
        _, _, contrib = self._run(collector, ["README.md"], md)
        assert contrib["exists"] and contrib["source"] == "README section"
        assert "pull request" in contrib["section_text"] and "License" not in contrib["section_text"]

    def test_readme_wishlist_does_not_count(self, collector):
        md = "## Contributing\nWe welcome contributions! Areas for enhancement:\n- New group actions\n- Performance\n"
        _, _, contrib = self._run(collector, ["README.md"], md)
        assert not contrib["exists"]

    def test_keywords_read_only_the_section(self, collector):
        doc = {"exists": True, "file_path": "README.md", "repository": "o/r",
               "section_text": "open a pull request; maintainers review it"}
        with patch.object(collector, "_get_file_text", new=AsyncMock(return_value="steering committee vote")) as get:
            result = asyncio.run(collector._analyze_governance_keywords(None, [doc]))
            get.assert_not_called()
        assert result["documents_read"] == 1


class TestWhereItLooked:
    """Each stage of the search records where a missing document was looked
    for, so the report can say (#99)."""

    def test_primary_miss_records_the_repo(self, collector):
        out = collector._match_pattern({}, collector.GOVERNANCE_PATTERNS, "o/r")
        assert out["looked_in_repos"] == ["o/r"]

    def test_gapped_miss_claims_no_search(self, collector):
        out = collector._match_pattern({}, collector.GOVERNANCE_PATTERNS, "o/r", has_gap=True)
        assert "looked_in_repos" not in out

    def test_fallback_repos_are_added_whether_or_not_they_exist(self, collector):
        index = {"governance.md": _entry("GOVERNANCE.md")}

        async def fake_index(client, ref):
            # o/governance exists with only a governance doc; o/.github doesn't exist.
            return (index, False) if ref == "o/governance" else ({}, False)

        primary = collector._match_pattern({}, collector.COC_PATTERNS, "o/r")
        with patch.object(collector, "_build_file_index", new=fake_index):
            coc, gov, _ = asyncio.run(collector._check_fallback_repos(
                None, "o", primary, _not_found(), _found("CONTRIBUTING.md")))
        assert coc["looked_in_repos"] == ["o/r", "o/governance", "o/.github"]
        assert gov["exists"] and gov["repository"] == "o/governance"

    def test_deeper_lookup_records_the_doc_tree_and_readme(self, collector):
        coc, _, contrib = TestDeeperLookup()._run(collector, ["src/main.c"], "# X\n")
        assert coc["searched_doc_tree"] and contrib["searched_doc_tree"]
        assert contrib["searched_readme"] and "searched_readme" not in coc

    def test_keyword_analysis_keeps_matched_terms_and_documents(self, collector):
        doc = _found("GOVERNANCE.md")
        with patch.object(collector, "_get_file_text",
                          new=AsyncMock(return_value="Decided by consensus or a vote of maintainers")):
            result = asyncio.run(collector._analyze_governance_keywords(None, [doc]))
        assert result["terms_found"] == {
            "Decision process": ["consensus", "vote"], "Defined roles": ["maintainer"]}
        assert result["documents"] == [
            {"path": "GOVERNANCE.md", "url": doc["url"], "repository": "x/y"}]

    def test_effectiveness_names_the_codeowners_file_and_freshest_doc(self, collector):
        collector.forge = FakeForge()
        docs = [_found("GOVERNANCE.md"), _found("CONTRIBUTING.md")]

        async def exists(client, ref, path):
            return {"exists": path == ".github/CODEOWNERS", "url": f"https://x/{path}"}

        async def age(client, ref, path):
            return {"GOVERNANCE.md": 400, "CONTRIBUTING.md": 12}[path]

        with patch.object(collector, "_check_file_exists", new=exists), \
             patch.object(collector, "_days_since_last_change", new=age):
            eff = asyncio.run(collector._assess_effectiveness(None, "x/y", docs))
        assert eff["codeowners"] == {"path": ".github/CODEOWNERS", "url": "https://x/.github/CODEOWNERS"}
        assert eff["days_since_governance_update"] == 12
        assert eff["freshest_document"]["path"] == "CONTRIBUTING.md"
        assert ".github/CODEOWNERS" in eff["codeowners_paths_checked"]


class TestRowEvidence:
    def _evidence(self, collector, coc=None, gov=None, contrib=None, keywords=None, eff=None):
        def here(path):
            return {**_found(path), "repository": "o/r"}
        rows = collector._row_evidence(
            "o/r", coc or here("CODE_OF_CONDUCT.md"), gov or here("GOVERNANCE.md"),
            contrib or here("CONTRIBUTING.md"), keywords or {}, eff or {},
        )
        return {row["label"]: row["evidence"] for row in rows.values()}

    def test_missing_document_says_what_was_tried_and_where(self, collector):
        missing = {**_not_found(), "looked_in_repos": ["o/r", "o/governance", "o/.github"],
                   "searched_doc_tree": True, "searched_readme": True}
        ev = self._evidence(collector, contrib=missing)["Enhanced Document Detection"]
        assert ev["missing"] == [{"text": "Contributing Guidelines"}]
        names, elsewhere = ev["searched"]
        assert names["text"] == ("Contributing Guidelines file names tried in o/r at the root, "
                                 ".github/ and docs/ (any capitalization)")
        assert {"path": "CONTRIBUTING[.md|.markdown|.rst|.txt]"} in names["paths"]
        assert [p["path"] for p in elsewhere["paths"]] == [
            "the o/governance repository", "the o/.github repository",
            "anywhere in the documentation tree (docs/, doc/)",
            "a Contributing section in the README",
        ]

    def test_not_collected_document_claims_nothing(self, collector):
        gapped = {**_not_found(), "not_collected": True}
        ev = self._evidence(collector, gov=gapped)["Enhanced Document Detection"]
        assert ev == {"found": [], "missing": [], "searched": []}

    def test_found_documents_only_repeat_what_the_dashboard_link_doesnt_say(self, collector):
        # Same-repo files are already linked on the dashboard row.
        from_fallback = {**_found("GOVERNANCE.md"), "repository": "o/governance"}
        readme = {**_found("README"), "repository": "o/r", "source": "README section"}
        ev = self._evidence(collector, gov=from_fallback, contrib=readme)["Enhanced Document Detection"]
        assert [(f["text"], f["path"]) for f in ev["found"]] == [
            ("Governance", "o/governance/GOVERNANCE.md"),
            ("Contributing Guidelines as a Contributing section", "README"),
        ]

    def test_keywords_list_matched_and_missing_concepts(self, collector):
        ev = self._evidence(collector, keywords={
            "terms_found": {"Decision process": ["consensus"]},
            "documents": [{"path": "GOVERNANCE.md", "url": "u", "repository": "o/governance"}],
        })["Governance Keyword Analysis"]
        assert ev["found"] == [{"text": "Decision process (matched: consensus)"}]
        assert [m["text"].split(" (")[0] for m in ev["missing"]] == [
            "Defined roles", "Membership lifecycle", "Conflict resolution"]
        assert "nomination" in ev["missing"][1]["text"]
        assert ev["searched"][0]["paths"] == [{"path": "o/governance/GOVERNANCE.md", "url": "u"}]

    def test_effectiveness_without_codeowners_lists_where_it_looked(self, collector):
        ev = self._evidence(collector, eff={
            "codeowners": None, "codeowners_paths_checked": ["CODEOWNERS", ".github/CODEOWNERS"],
            "days_since_governance_update": 12,
            "freshest_document": {"path": "GOVERNANCE.md", "url": "u", "repository": "o/governance"},
        })["Governance Effectiveness Assessment"]
        assert ev["missing"] == [{"text": "CODEOWNERS"}]
        assert ev["searched"][0]["paths"] == [{"path": "CODEOWNERS"}, {"path": ".github/CODEOWNERS"}]
        assert ev["found"] == [{"text": "most recent change 12 days ago",
                                "path": "o/governance/GOVERNANCE.md", "url": "u"}]


class TestEffectivenessRowNamesWhyItFails:
    def _row(self, effectiveness):
        from formatters.dashboard import DashboardFormatter
        metrics = {"overall_score": 0, "last_updated": None, "dimensions": {
            "impact": {"sub_results": {}}, "quality": {"sub_results": {}},
            "ecosystem": {"sub_results": {"governance": {"effectiveness": effectiveness}}}}}
        html = str(DashboardFormatter().format(metrics, {}))
        return html.split("Governance Effectiveness Assessment:</strong>")[1].split("</p>")[0]

    def test_codeowners_without_documents_says_what_is_missing(self):
        # pumi-pic read "CODEOWNERS defined ✗".
        row = self._row({"has_codeowners": True, "days_since_governance_update": None,
                         "maintained": False})
        assert row.strip() == "CODEOWNERS defined; no governance or contributing document to date ✗"

    def test_maintained_documents_unchanged(self):
        row = self._row({"has_codeowners": True, "days_since_governance_update": 40,
                         "maintained": True})
        assert row.strip() == "CODEOWNERS defined; docs updated 40 days ago ✓"

    def test_documents_whose_age_is_unknown_say_so(self):
        row = self._row({"has_codeowners": True, "days_since_governance_update": None,
                         "maintained": False, "documents_found": 1})
        assert row.strip() == "CODEOWNERS defined; last document change unknown ✗"
