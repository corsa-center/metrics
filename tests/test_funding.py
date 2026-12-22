"""Unit tests for FundingCollector (CASS Sections 4.2.8 and 4.2.9)."""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, patch

from collectors.common import COLLECTION_GAP, RepoTree
from collectors.ecosystem.funding import FundingCollector
from tests.fakes import FakeForge
from forge.github import GitHubForge
from forge.gitlab import GitLabForge
from formatters.dashboard.common import sub_row


@pytest.fixture
def collector():
    return FundingCollector(GitHubForge())


class TestCompanyNormalization:
    def test_splits_multiple_employers(self, collector):
        assert collector._normalize_companies("The HDFgroup, CGNS") == [
            "The HDFgroup", "CGNS"
        ]

    def test_strips_github_handle_marker(self, collector):
        assert collector._normalize_companies("@HDFGroup") == ["HDFGroup"]

    def test_drops_non_affiliations(self, collector):
        assert collector._normalize_companies("independent") == []
        assert collector._normalize_companies("-, none, N/A") == []

    @pytest.mark.parametrize("a,b", [
        ("The HDF Group", "HDFGroup"),
        ("The HDFgroup", "hdf group"),
        ("Lawrence Livermore", "lawrence-livermore"),
    ])
    def test_spelling_variants_fold_together(self, collector, a, b):
        assert collector._canonical_org(a) == collector._canonical_org(b)

    def test_distinct_orgs_stay_distinct(self, collector):
        assert collector._canonical_org("AMD") != collector._canonical_org("CGNS")


class TestScoring:
    def _score(self, collector, files=None, grants=None, affil=None, owner_type=None):
        return collector._calculate_score(
            files or {"found": [], "platforms": []},
            grants or [],
            affil or {"organizations": [], "sampled": 0, "with_affiliation": 0},
            owner_type,
        )

    def test_funding_documentation_passes_on_file_alone(self, collector):
        s = self._score(collector, files={"found": [{"path": ".github/FUNDING.yml"}],
                                          "platforms": ["github"]})
        assert s["sub_scores"]["funding_documentation"]["passing"]

    def test_funding_documentation_passes_on_grant_alone(self, collector):
        s = self._score(collector, grants=[{"value": "DE-AC02-06CH11357", "kind": "DOE"}])
        assert s["sub_scores"]["funding_documentation"]["passing"]

    def test_no_funding_signals_fails(self, collector):
        assert not self._score(collector)["sub_scores"]["funding_documentation"]["passing"]

    def test_portfolio_counts_platforms_and_grants(self, collector):
        s = self._score(collector,
                        files={"found": [], "platforms": ["github"]},
                        grants=[{"value": "OAC-1234567", "kind": "NSF"}])
        assert "2 distinct" in s["sub_scores"]["funding_portfolio"]["value"]
        assert s["sub_scores"]["funding_portfolio"]["passing"]

    def test_acknowledgment_alone_documents_funding(self, collector):
        s = self._score(collector, grants=[{"value": "DOE", "kind": "acknowledgment"}])
        row = s["sub_scores"]["funding_documentation"]
        assert row["passing"]
        assert row["value"] == "funding acknowledged: DOE"
        assert row["detail"] is None

    def test_acknowledged_agency_already_covered_by_an_award_counts_once(self, collector):
        s = self._score(collector, grants=[
            {"value": "DE-SC0021354", "kind": "DOE award"},
            {"value": "DOE", "kind": "acknowledgment"},
        ])
        assert "1 distinct" in s["sub_scores"]["funding_portfolio"]["value"]

    def test_distinct_acknowledged_agencies_count_separately(self, collector):
        s = self._score(collector, grants=[
            {"value": "DE-SC0021354", "kind": "DOE award"},
            {"value": "NSF", "kind": "acknowledgment"},
        ])
        assert s["sub_scores"]["funding_portfolio"]["passing"]

    def test_single_source_fails_portfolio(self, collector):
        s = self._score(collector, files={"found": [], "platforms": ["github"]})
        assert not s["sub_scores"]["funding_portfolio"]["passing"]

    def test_org_ownership_counts_as_corporate_signal(self, collector):
        s = self._score(collector, owner_type="Organization")
        assert s["sub_scores"]["corporate_sponsorship"]["passing"]
        s = self._score(collector, owner_type="User")
        assert not s["sub_scores"]["corporate_sponsorship"]["passing"]

    def test_affiliation_threshold(self, collector):
        two = {"organizations": [{"name": "a", "contributors": 1},
                                 {"name": "b", "contributors": 1}],
               "sampled": 5, "with_affiliation": 2}
        assert not self._score(collector, affil=two)["sub_scores"][
            "institutional_affiliation"]["passing"]
        three = dict(two)
        three["organizations"] = two["organizations"] + [{"name": "c", "contributors": 1}]
        assert self._score(collector, affil=three)["sub_scores"][
            "institutional_affiliation"]["passing"]

    def test_nih_stays_uncollected(self, collector):
        assert self._score(collector)["sub_scores"]["nih_r50"]["not_collected"]

    def test_score_covers_only_the_four_two_eight_rows(self, collector):
        # institutional_support belongs to 4.2.9 and must not inflate 4.2.8.
        s = self._score(collector, affil={"organizations": [{"name": n, "contributors": 1}
                                                            for n in "abc"],
                                          "sampled": 3, "with_affiliation": 3})
        # nih_r50 is permanently not_collected by design (no data source
        # exists for it) and must not inflate the denominator either --
        # only 4 of the 5 financial_keys are ever actually scorable.
        assert s["max_score"] == 4
        assert s["sub_scores"]["institutional_support"]["passing"]
        assert s["score"] <= 4


class TestScoringGapHandling:
    def test_no_funding_signals_under_gap_is_not_collected(self, collector):
        s = collector._calculate_score(
            {"found": [], "platforms": [], "not_collected": True}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, None,
        )
        entry = s["sub_scores"]["funding_documentation"]
        assert entry["passing"] is False
        assert entry["not_collected"] is True

    def test_found_funding_file_survives_a_grant_gap(self, collector):
        s = collector._calculate_score(
            {"found": [{"path": "FUNDING.yml"}], "platforms": ["github"]}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, None,
            grants_gap=True,
        )
        entry = s["sub_scores"]["funding_documentation"]
        assert entry["passing"] is True
        assert "not_collected" not in entry

    def test_affiliation_below_threshold_under_gap_is_not_collected(self, collector):
        s = collector._calculate_score(
            {"found": [], "platforms": []}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0, "gap": True}, None,
        )
        entry = s["sub_scores"]["institutional_affiliation"]
        assert entry["not_collected"] is True
        # 4.2.9's row shares the same gap signal.
        assert s["sub_scores"]["institutional_support"]["not_collected"] is True

    def test_affiliation_threshold_already_met_survives_a_gap(self, collector):
        orgs = [{"name": n, "contributors": 1} for n in "abc"]
        s = collector._calculate_score(
            {"found": [], "platforms": []}, [],
            {"organizations": orgs, "sampled": 3, "with_affiliation": 3, "gap": True}, None,
        )
        entry = s["sub_scores"]["institutional_affiliation"]
        assert entry["passing"] is True
        assert "not_collected" not in entry

    def test_corporate_sponsorship_under_owner_type_gap_is_not_collected(self, collector):
        s = collector._calculate_score(
            {"found": [], "platforms": []}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, None,
            owner_type_gap=True,
        )
        assert s["sub_scores"]["corporate_sponsorship"]["not_collected"] is True

    def test_org_ownership_signal_survives_a_files_gap(self, collector):
        s = collector._calculate_score(
            {"found": [], "platforms": [], "not_collected": True}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, "Organization",
        )
        entry = s["sub_scores"]["corporate_sponsorship"]
        assert entry["passing"] is True
        assert "not_collected" not in entry

    def test_everything_gapped_reports_not_collected_status(self, collector):
        s = collector._calculate_score(
            {"found": [], "platforms": [], "not_collected": True}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0, "gap": True}, None,
            grants_gap=True, owner_type_gap=True,
        )
        assert s["score"] is None
        assert s["max_score"] == 0
        assert s["status"] == "not_collected"


class TestFindFundingFiles:
    """_find_funding_files now takes a RepoTree (or COLLECTION_GAP) directly
    -- see METRIC_BLIND_SPOTS.md class F1.
    """

    def test_gapped_tree_is_not_collected(self, collector):
        result = asyncio.run(collector._find_funding_files(None, "o/r", COLLECTION_GAP))
        assert result["found"] == []
        assert result["not_collected"] is True

    def test_found_file_is_not_marked_not_collected(self, collector):
        tree = RepoTree(FakeForge(), "o/r", [".github/FUNDING.yml"], truncated=False)

        async def fake_platforms(client, ref, path):
            return [], False

        async def go():
            with patch.object(collector, "_read_funding_platforms", side_effect=fake_platforms):
                return await collector._find_funding_files(None, "o/r", tree)

        result = asyncio.run(go())
        assert len(result["found"]) == 1
        assert "not_collected" not in result

    def test_confirmed_absence_is_not_collected_free(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        result = asyncio.run(collector._find_funding_files(None, "o/r", tree))
        assert result["found"] == []
        assert "not_collected" not in result


class TestGetOwnerTypeGapHandling:
    def test_gap_is_tracked(self, collector):
        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=COLLECTION_GAP)):
                return await collector._get_owner_type(None, "o/r")

        owner_type, saw_gap = asyncio.run(go())
        assert owner_type is None
        assert saw_gap is True

    @pytest.mark.parametrize("account, expected", [("User", "User"), ("Organization", "Organization")])
    def test_github_owner_type(self, collector, account, expected):
        async def go():
            with patch.object(collector.forge, "_github_get",
                              new=AsyncMock(return_value={"owner": {"type": account}})):
                return await collector._get_owner_type(None, "o/r")

        assert asyncio.run(go()) == (expected, False)

    @pytest.mark.parametrize("kind, expected", [("group", "Organization"), ("user", "User")])
    def test_gitlab_group_is_an_organization(self, kind, expected):
        forge = GitLabForge()
        project = {"namespace": {"kind": kind, "path": "petsc"}}

        async def go():
            with patch.object(forge, "_gitlab_get", new=AsyncMock(return_value=project)):
                return await FundingCollector(forge)._get_owner_type(None, "petsc/petsc")

        assert asyncio.run(go()) == (expected, False)

    def test_an_owner_the_forge_does_not_describe_is_unknown(self, collector):
        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value={"owner": {}})):
                return await collector._get_owner_type(None, "o/r")

        assert asyncio.run(go()) == (None, False)


class TestGitLabAffiliation:
    def test_affiliation_rows_are_not_measured_on_gitlab(self):
        collector = FundingCollector(GitLabForge())
        affiliations = asyncio.run(collector._get_affiliations(None, "petsc/petsc"))
        assert affiliations["unmeasured"] is True
        sub = collector._calculate_score({"found": [], "platforms": []}, [], affiliations, "Organization")
        for key in ("institutional_affiliation", "institutional_support"):
            row = sub["sub_scores"][key]
            assert row["unmeasured"] and row["not_collected"]
            assert row["value"].startswith("Not measured: GitLab")
        # Left out of the score: corporate sponsorship (the group) passes, and
        # funding documentation and the portfolio fail.
        assert (sub["score"], sub["max_score"]) == (1, 3)

    def test_unmeasured_row_renders_without_a_mark(self):
        collector = FundingCollector(GitLabForge())
        affiliations = asyncio.run(collector._get_affiliations(None, "petsc/petsc"))
        sub = collector._calculate_score({"found": [], "platforms": []}, [], affiliations, None)
        row = sub_row(sub["sub_scores"], "institutional_support")
        assert row.startswith("<p><strong>Institutional Support Tracking:</strong> Not measured: GitLab")
        assert "✗" not in row and "✓" not in row


class TestFundingJson:
    def _platforms(self, collector, text):
        async def go():
            with patch.object(collector.forge, "file_content", new=AsyncMock(return_value=text)):
                return await collector._read_funding_platforms(None, "o/r", "funding.json")
        return asyncio.run(go())

    def test_channels_are_the_platforms_not_the_top_level_keys(self, collector):
        text = json.dumps({
            "version": "v1.0.0",
            "entity": {"type": "organisation", "name": "Example"},
            "projects": [{"guid": "example"}],
            "funding": {"channels": [
                {"guid": "opencollective", "type": "payment-provider"},
                {"guid": "bank-transfer", "type": "bank"},
            ]},
        })
        assert self._platforms(collector, text) == (["opencollective", "bank-transfer"], False)

    @pytest.mark.parametrize("data", [{"version": "v1.0.0"}, {"funding": []}, {"funding": {"channels": "x"}}])
    def test_no_channels_means_no_platforms(self, collector, data):
        assert self._platforms(collector, json.dumps(data)) == ([], False)

    def test_funding_yml_keys_are_still_platforms(self, collector):
        async def go():
            with patch.object(collector.forge, "file_content",
                              new=AsyncMock(return_value="github: [me]\nko_fi: \"\"\n")):
                return await collector._read_funding_platforms(None, "o/r", ".github/FUNDING.yml")
        assert asyncio.run(go()) == (["github"], False)


class TestGetAffiliationsGapHandling:
    def test_contributors_listing_gap_is_tracked(self, collector):
        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=COLLECTION_GAP)):
                return await collector._get_affiliations(None, "o/r")

        result = asyncio.run(go())
        assert result["gap"] is True
        assert result["sampled"] == 0

    def test_per_contributor_gap_excludes_from_sample(self, collector):
        contributors = [{"login": "alice"}, {"login": "bob"}]

        async def fake_github_get(client, url, params=None):
            if url.endswith("/contributors"):
                return contributors
            if url.endswith("/users/alice"):
                return {"company": "HDF Group"}
            if url.endswith("/users/bob"):
                return COLLECTION_GAP
            return None

        async def go():
            with patch.object(collector.forge, "_github_get", side_effect=fake_github_get):
                return await collector._get_affiliations(None, "o/r")

        result = asyncio.run(go())
        assert result["sampled"] == 1
        assert result["with_affiliation"] == 1
        assert result["gap"] is True


class TestGrantPatterns:
    @pytest.mark.parametrize("text,expected", [
        ("Supported by DE-AC02-06CH11357", True),
        ("under NSF OAC-1836650", True),
        ("award R01GM123456 funded", True),
        ("DOE award DE-SC0021354", True),
        ("DOE awards DE-AC52-07NA27344 and DE-SC-0021354.", True),
        ("see version 1.14.3 and issue 12345", False),
        ("no funding here", False),
    ])
    def test_patterns(self, text, expected):
        import re
        from collectors.ecosystem.funding import _GRANT_PATTERNS
        hit = any(re.search(p, text, re.IGNORECASE) for p, _ in _GRANT_PATTERNS)
        assert hit is expected


class TestFindGrantReferences:
    def _grants(self, collector, readme):
        import base64
        from unittest.mock import AsyncMock, MagicMock, patch
        data = {"content": base64.b64encode(readme.encode()).decode()}

        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=data)):
                return await collector._find_grant_references(MagicMock(), "o/r")
        grants, gap, _ = asyncio.run(go())
        return [g["value"] for g in grants]

    def test_hyphenated_doe_award_counted_separately_from_contract(self, collector):
        readme = "under DOE awards DE-AC52-07NA27344 and DE-SC-0021354."
        assert self._grants(collector, readme) == ["DE-AC52-07NA27344", "DE-SC-0021354"]

    def test_same_award_written_two_ways_counts_once(self, collector):
        readme = "Supported by DE-SC0021354. See also award DE-SC-0021354."
        assert len(self._grants(collector, readme)) == 1


class TestAcknowledgedAgencies:
    @pytest.mark.parametrize("text,expected", [
        # AMReX's NOTICE: "U.S." must not end the sentence early.
        ("This Software was developed under funding from the U.S. Department\nof Energy.", ["DOE"]),
        ("This work was supported by the National Science Foundation and NASA.", ["NSF", "NASA"]),
        ("Funded in part by the Exascale Computing Project (17-SC-20-SC).", ["DOE"]),
        # Named, but not as a funder.
        ("AMReX is deployed on DOE HPC systems.", []),
        ("AMReX supports several Exascale Computing Project applications.", []),
        ("Funding for travel is available. Later, unrelated: see the NSF site.", []),
    ])
    def test_agencies(self, collector, text, expected):
        assert collector._acknowledged_agencies(text) == expected


class TestAcknowledgmentFiles:
    def test_notice_file_is_read_alongside_the_readme(self, collector):
        import base64
        from unittest.mock import MagicMock
        from collectors.common import RepoTree

        def enc(t):
            return {"content": base64.b64encode(t.encode()).decode()}

        responses = {
            "/readme": enc("AMReX is deployed on DOE HPC systems."),
            "/contents/NOTICE": enc("developed under funding from the U.S. Department of Energy"),
        }

        async def fake_get(client, url, params=None):
            for key, value in responses.items():
                if url.endswith(key):
                    return value
            return None

        collector.forge._github_get = fake_get
        tree = RepoTree(FakeForge(), "o/r", ["NOTICE", "docs/NOTICE"], truncated=False)
        grants, gap, _ = asyncio.run(collector._find_grant_references(MagicMock(), "o/r", tree))
        assert [(g["value"], g["kind"], g["source"]) for g in grants] == [("DOE", "acknowledgment", "NOTICE")]
        assert gap is False

    def test_docs_landing_and_acknowledgment_pages_are_read(self, collector):
        import base64
        from unittest.mock import MagicMock
        from collectors.common import RepoTree

        def enc(t):
            return {"content": base64.b64encode(t.encode()).decode()}

        read = []

        async def fake_get(client, url, params=None):
            read.append(url.rsplit("/contents/", 1)[-1])
            if url.endswith("docs/source/index.rst"):
                return enc("Funded by the Exascale Computing Project, U.S. Department of Energy")
            if url.endswith("docs/acknowledgements.rst"):
                return enc("Acknowledgements\n================\n\nNational Science Foundation\n")
            return None

        collector.forge._github_get = fake_get
        tree = RepoTree(FakeForge(), "o/r", [
            "docs/source/index.rst", "docs/acknowledgements.rst",
            "docs/_build/html/_sources/index.rst", "third_party/lib/docs/index.rst",
        ], truncated=False)
        grants, _, _ = asyncio.run(collector._find_grant_references(MagicMock(), "o/r", tree))
        assert {g["value"] for g in grants} == {"DOE", "NSF"}
        assert not any("_build" in p or "third_party" in p for p in read)

    def test_gapped_tree_is_a_gap(self, collector):
        from unittest.mock import MagicMock
        from collectors.common import COLLECTION_GAP

        async def fake_get(client, url, params=None):
            return None

        collector.forge._github_get = fake_get
        _, gap, _ = asyncio.run(collector._find_grant_references(MagicMock(), "o/r", COLLECTION_GAP))
        assert gap is True


class TestInternationalAwards:
    """Formats taken from real project READMEs (see #76)."""

    def _kinds(self, text):
        import re
        from collectors.ecosystem.funding import _GRANT_PATTERNS
        return [k for p, k in _GRANT_PATTERNS if re.findall(p, text, flags=re.IGNORECASE)]

    @pytest.mark.parametrize("text,kind", [
        ("under grant agreement No 101095998", "EU grant"),
        ("Grant Agreement n° 732287", "EU grant"),
        ("EPSRC grant EP/Y022904/1", "UKRI award"),
        ("JSPS KAKENHI Grant Number JP18H04091", "JSPS KAKENHI grant"),
        ("KAKENHI Grant Numbers 16H06302 and 17H04687", "JSPS KAKENHI grant"),
        ("JST CREST Grant Number JPMJCR18A6", "JST grant"),
        ("Australian Research Council (DP130100364)", "ARC grant"),
        ("ANR project ANR-21-CE38-0017", "ANR award"),
        ("NSERC Discovery Grant RGPIN-2018-06153", "NSERC award"),
        ("DFG under Germany's Excellence Strategy - EXC 2064/1", "DFG grant"),
        ("funded by the DFG - project number 390727645", "DFG grant"),
        ("Wellcome Trust grant 206298/Z/17/Z", "Wellcome grant"),
        ("National Natural Science Foundation of China (No. 62272231)", "NSFC grant"),
        ("Swiss National Science Foundation grant 200021_172763", "SNSF grant"),
        ("NSF grant DMR-1847172", "NSF award"),
        ("NIH grants R01-HG006139 and U19-AI135995", "NIH award"),
        ("AFRL contract FA8650-18-C-7809", "DoD contract"),
        ("contract DE-NA0003525", "NNSA contract"),
    ])
    def test_award_formats(self, text, kind):
        assert kind in self._kinds(text)

    @pytest.mark.parametrize("text", [
        "Tested for 2020 and 2021 releases", "See issue 12345 and version 1.14.3",
        "SPP 1234 words", "Contributions are wellcome!", "exc 2064 in lower case",
    ])
    def test_non_awards(self, text):
        assert self._kinds(text) == []

    def test_funders_listed_under_an_acknowledgments_heading(self):
        from collectors.ecosystem.funding import FundingCollector
        md = "## Acknowledgements\n- [NSERC](https://nserc.ca)\n- Agence Nationale de la Recherche\n## License\nNSF\n"
        assert set(FundingCollector._acknowledged_agencies(md)) == {"NSERC", "ANR"}

    def test_funder_name_outside_funding_context_is_not_counted(self):
        from collectors.ecosystem.funding import FundingCollector
        assert FundingCollector._acknowledged_agencies("Runs on EuroHPC's LUMI machine.") == []

    def test_underlined_acknowledgments_heading_is_a_section(self):
        rst = "Acknowledgments\n---------------\n\n* Department of Defense\n* NASA\n\nLicense\n-------\n\nNSF\n"
        assert set(FundingCollector._acknowledged_agencies(rst)) == {"NASA", "DoD"}


class TestEvidence:
    """Where each finding came from and where the collector looked (#99)."""

    def _find(self, collector, files, tree_paths):
        import base64
        from unittest.mock import MagicMock

        async def fake_get(client, url, params=None):
            for key, text in files.items():
                if url.endswith(key):
                    return {"content": base64.b64encode(text.encode()).decode()}
            return None

        collector.forge._github_get = fake_get
        tree = RepoTree(FakeForge(), "o/r", tree_paths, truncated=False)
        return asyncio.run(collector._find_grant_references(MagicMock(), "o/r", tree))

    def test_each_finding_keeps_its_file_and_every_file_read_is_listed(self, collector):
        grants, _, read = self._find(collector, {
            "/readme": "Supported by award DE-SC0021354.",
            "/contents/NOTICE": "developed under funding from the U.S. Department of Energy",
        }, ["README.md", "NOTICE", "src/main.c"])
        assert [(g["value"], g["source"]) for g in grants] == [
            ("DE-SC0021354", "README.md"), ("DOE", "NOTICE"),
        ]
        assert all(g["url"] for g in grants)
        assert [r["path"] for r in read] == ["README.md", "NOTICE"]

    def test_acknowledgment_carries_the_text_that_named_the_funder(self, collector):
        grants, _, _ = self._find(collector, {
            "/readme": "# Acknowledgments\n\nThis work was supported by the National Science Foundation.\n",
        }, ["README.md"])
        assert grants[0]["value"] == "NSF"
        assert "National Science Foundation" in grants[0]["excerpt"]

    def test_bare_funder_list_is_quoted_under_its_heading(self):
        mentions = FundingCollector._agency_mentions(
            "## Acknowledgments\n\n- National Science Foundation\n- NASA\n")
        assert mentions == [
            ("NSF", "Acknowledgments: National Science Foundation"),
            ("NASA", "Acknowledgments: NASA"),
        ]

    @pytest.mark.parametrize("readme", [
        "# HDF5\n\n## Acknowledgments\n\nThis work was supported by the U.S. Department of Energy.\n",
        "HDF5\n====\n\nAcknowledgments\n---------------\n\nThis work was supported by the U.S. Department of Energy.\n",
    ])
    def test_heading_after_other_content_still_prefixes_the_quote(self, readme):
        (agency, excerpt), = FundingCollector._agency_mentions(readme)
        assert (agency, excerpt) == (
            "DOE", "Acknowledgments: This work was supported by the U.S. Department of Energy.")

    def test_long_line_is_cut_around_the_funder(self):
        text = "x" * 500 + " funded by the National Science Foundation " + "y" * 500
        (_, excerpt), = FundingCollector._agency_mentions(text)
        assert "National Science Foundation" in excerpt
        assert len(excerpt) < 300

    def test_readme_without_a_tree_is_still_named(self, collector):
        import base64
        from unittest.mock import MagicMock
        data = {"content": base64.b64encode(b"Funded by NASA.").decode()}

        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=data)):
                return await collector._find_grant_references(MagicMock(), "o/r")
        grants, _, read = asyncio.run(go())
        assert grants[0]["source"] == "README" and grants[0]["url"] is None
        assert read == [{"path": "README", "url": None}]

    def test_root_readme_preferred_over_docs_readme(self, collector):
        _, _, read = self._find(collector, {"/readme": "text"}, ["docs/README.md", "README.rst"])
        assert read[0]["path"] == "README.rst"

    def test_documentation_row_says_where_it_looked_when_nothing_found(self, collector):
        read = [{"path": "README.md", "url": "https://x/README.md"}]
        sub = collector._calculate_score(
            {"found": [], "platforms": []}, [],
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, None,
            grants_read=read,
        )["sub_scores"]
        evidence = sub["funding_documentation"]["evidence"]
        assert evidence["found"] == []
        searched = {s["text"]: s["paths"] for s in evidence["searched"]}
        assert searched["Files searched for award numbers and funder acknowledgments"] == read
        assert {p["path"] for p in searched["Funding files looked for"]} >= {"FUNDING.yml", "funding.json"}

    def test_portfolio_lists_only_the_sources_it_counted(self, collector):
        grants = [
            {"value": "DE-SC0021354", "kind": "DOE award", "source": "README.md", "url": None},
            {"value": "DOE", "kind": "acknowledgment", "excerpt": "funded by DOE",
             "source": "NOTICE", "url": None},
            {"value": "NSF", "kind": "acknowledgment", "excerpt": "funded by NSF",
             "source": "NOTICE", "url": None},
        ]
        sub = collector._calculate_score(
            {"found": [], "platforms": ["github"]}, grants,
            {"organizations": [], "sampled": 0, "with_affiliation": 0}, None,
        )["sub_scores"]
        assert sub["funding_portfolio"]["value"] == "3 distinct funding source(s)"
        found = [f["text"] for f in sub["funding_portfolio"]["evidence"]["found"]]
        # DOE's acknowledgment is already covered by its award.
        assert found == ["github (funding platform)", "DE-SC0021354 (DOE award)", "NSF named as a funder"]


class TestFundingSentenceStaysInItsParagraph:
    def test_verb_before_a_heading_does_not_reach_the_next_section(self):
        # AMReX's README: "supported" ends a feature list; DOE is named under
        # the next heading as a deployment site, not a funder.
        readme = ("- Plotfile format supported by Amrvis, VisIt, ParaView and yt\n"
                  "- Built-in profiling tools\n\n## Installation\n\n"
                  "AMReX runs on Linux, macOS and Windows, and is deployed on DOE HPC systems\n")
        assert FundingCollector._acknowledged_agencies(readme) == []

    def test_wrapped_funding_sentence_still_counts(self):
        text = "This software was developed under funding\nfrom the U.S. Department\nof Energy.\n"
        assert FundingCollector._acknowledged_agencies(text) == ["DOE"]


class TestCompanyStrings:
    """Free-text `company` values seen on the top contributors of catalog
    packages, and the organizations each should yield."""

    @pytest.mark.parametrize("raw,expected", [
        ("Kitware, Inc.", ["Kitware"]),
        ("ParaTools, Inc; St. John's University, MN; HPE; Hyperion",
         ["ParaTools", "St. John's University", "HPE", "Hyperion"]),
        ("BerkeleyLab @SourceryInstitute @Archaeologic-Inc", ["BerkeleyLab"]),
        ("ORNL @ornladios @QMCPACK", ["ORNL"]),
        ("Computational Physicist @ LLNL", ["LLNL"]),
        ("Senior R&D Engineer @ Kitware", ["Kitware"]),
        ("Qualcomm | Apple", ["Qualcomm", "Apple"]),
        ("previously HZDR", []),
        ("Ms.", []),
        ("`", []),
    ])
    def test_split(self, collector, raw, expected):
        assert collector._normalize_companies(raw) == expected

    @pytest.mark.parametrize("names", [
        ["ORNL", "Oak Ridge National Laboratory", "Oak Ridge National Lab", "UT-Battelle"],
        ["LLNL", "Lawrence Livermore National Lab", "Lawrence Livermore National Laboratory"],
        ["LBNL", "Berkeley Lab", "BerkeleyLab", "Lawrence Berkeley National Lab",
         "Lawrence  Berkeley National Laboratory"],
        ["SNL", "Sandia National Laboratories", "Sandia National Labs", "sandialabs"],
        ["Argonne", "ANL", "Argonne National Lab", "Argonne National Laboratory"],
        ["NVIDIA", "NVidia", "nvidia", "NVIDIA Corp.", "Nvidia Corporation", "NVIDIA Research"],
        ["AWS", "aws", "Amazon", "Amazon Web Services", "Amazon.com"],
        ["AMD", "amd", "Advanced Micro Devices Inc."],
        ["Meta", "Facebook"],
        ["Intel", "Intel-Corporation", "Intel Corporation"],
        ["MIT", "Massachusetts Institute of Technology",
         "Massachusetts Institute of Technology (MIT)"],
        ["RPI", "Rensselaer Polytechnic Institute"],
        ["Innovative Computing Lab", "Innovative Computing Laboratory"],
        ["The HDF Group", "The HDFgroup"],
        ["Kitware", "Kitware Inc", "Kitware, Inc."],
        ["Technical University of Munich", "Technische Universität München"],
    ])
    def test_aliases_fold_together(self, collector, names):
        assert len({collector._canonical_org(n) for n in names}) == 1

    def test_corporate_suffix_inside_a_name_is_kept(self, collector):
        assert collector._canonical_org("Simmetrix Inc") == "simmetrix"
        assert collector._canonical_org("Chicago Trading Company") == "chicagotradingcompany"


class TestAffiliationSample:
    def _affiliations(self, collector, contributors, users):
        forge = FakeForge(contributor_list=[{"identity": l, "commit_count": 1} for l in contributors],
                          users=users)
        return asyncio.run(FundingCollector(forge)._get_affiliations(None, "o/r"))

    def test_person_counts_once_per_organization(self, collector):
        result = self._affiliations(collector, ["a", "b"], {
            "a": {"company": "Lawrence Livermore National Laboratory, @LLNL"},
            "b": {"company": "Computational Physicist @ LLNL"},
        })
        assert result["organizations"] == [
            {"name": "Lawrence Livermore National Laboratory", "contributors": 2}]
        assert result["with_affiliation"] == 2

    def test_split_corporate_suffix_is_not_an_organization(self, collector):
        result = self._affiliations(collector, ["a", "b"], {
            "a": {"company": "Kitware, Inc."}, "b": {"company": "Dandy, Inc."},
        })
        assert sorted(o["name"] for o in result["organizations"]) == ["Dandy", "Kitware"]

    def test_bots_and_ai_agents_are_left_out(self, collector):
        result = self._affiliations(
            collector, ["alice", "claude", "Copilot", "lc-bot", "dependabot[bot]", "svc"], {
                "alice": {"company": "Sandia National Laboratories"},
                "claude": {"company": "@anthropics"},
                "Copilot": {"company": "@github"},
                "lc-bot": {"company": "LLNL"},
                "dependabot[bot]": {"company": "GitHub"},
                "svc": {"company": "Acme", "type": "Bot"},
            })
        assert [o["name"] for o in result["organizations"]] == ["Sandia National Laboratories"]
        assert result["sampled"] == 1

    def test_bots_do_not_shrink_the_sample(self, collector):
        from collectors.ecosystem.funding import _AFFILIATION_SAMPLE
        people = [f"p{i}" for i in range(_AFFILIATION_SAMPLE)]
        result = self._affiliations(collector, ["claude", "x-bot"] + people,
                                    {p: {"company": None} for p in people})
        assert result["sampled"] == _AFFILIATION_SAMPLE


class TestMoreFundingSources:
    def _found(self, files, readme=None):
        forge = FakeForge(files=files, readme_text=readme)
        collector = FundingCollector(forge)

        async def go():
            tree = await RepoTree.fetch(None, forge, "o/r")
            return await collector._find_grant_references(None, "o/r", tree)
        grants, _, read = asyncio.run(go())
        return grants, [r["path"] for r in read]

    def test_license_file_funding_notice_is_read(self):
        # A funding notice in license.txt, as some lab projects ship.
        grants, read = self._found({
            "license.txt": "NOTICE.  This Software was developed under funding from the U.S. "
                           "Department of\nEnergy and the U.S. Government consequently retains "
                           "certain rights.",
            "src/LICENSE": "nested copy is not read",
        })
        assert [(g["value"], g["source"]) for g in grants] == [("DOE", "license.txt")]
        assert "src/LICENSE" not in read

    def test_plain_permission_grant_in_a_license_is_not_funding(self):
        grants, _ = self._found({"LICENSE": "Permission is hereby granted, free of charge, "
                                            "to any person obtaining a copy (MIT License)."})
        assert grants == []

    def test_deep_funding_page_is_read_before_index_pages(self):
        # doc/miscellaneous/funding.md under a doc tree full of index.md.
        files = {f"doc/{d}/index.md": "x" for d in ("changes", "community", "faq", "install")}
        files["doc/index.md"] = "x"
        files["doc/miscellaneous/funding.md"] = (
            "# Funding\n\nWe thank the United States Department of Energy for providing much "
            "of the funding of the library.\n\n- NSF `Multi-Model Methods`, 1996-1998\n")
        grants, read = self._found(files)
        assert "doc/miscellaneous/funding.md" in read
        assert {g["value"] for g in grants} == {"DOE", "NSF"}

    def test_funding_program_named_without_a_funding_verb(self):
        grants, _ = self._found({}, readme=(
            "# Tool\nTool is a continuum simulator under development within two DOE SciDAC\n"
            "programs. It is a high-performance computing code."))
        assert [g["value"] for g in grants] == ["DOE"]

    def test_hyphenated_lab_contract_is_read_whole(self):
        # A README can write a lab's contract DE-AC05-76RL01830 this way.
        grants, _ = self._found({}, readme=(
            "operated for the U.S. Department of Energy (DOE) by Battelle Memorial Institute "
            "under Contract No. DE-AC05-76RL0-1830. Also DE-AC05-76RL01830."))
        assert [g["value"] for g in grants if g["kind"] != "acknowledgment"] == ["DE-AC05-76RL0-1830"]
