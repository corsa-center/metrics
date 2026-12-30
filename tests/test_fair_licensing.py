"""Unit tests for FairLicensingCollector (CASS Section 4.2.2)."""

import asyncio
import pytest
from formatters.dashboard import DashboardFormatter
from datetime import date
from unittest.mock import AsyncMock, patch

from collectors.common import COLLECTION_GAP, RepoTree
from collectors.ecosystem.fair_licensing import (
    FairLicensingCollector, _CITATION_FIELDS, _CODEMETA_PATHS, _REVIEWED_LICENSES,
)
from tests.fakes import FakeForge
from forge.github import GitHubForge


@pytest.fixture
def collector():
    return FairLicensingCollector(GitHubForge())


HDF5_LICENSE = """Copyright Notice and License Terms for HDF5

Copyright 2006 by The HDF Group.
Copyright 1998-2006 by The Board of Trustees of the University of Illinois.
All rights reserved.

This software library and utilities is covered by the 3-clause BSD License.
"""

AMREX_LICENSE = """AMReX Copyright (c) 2024, The Regents of the University of California,
through Lawrence Berkeley National Laboratory. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

(1) Redistributions of source code must retain the above copyright notice,
this list of conditions and the following disclaimer.

(2) Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

(3) Neither the name of the copyright holder nor the names of its
contributors may be used to endorse or promote products derived from this
software without specific prior written permission.
"""


class TestLicenseTextResolution:
    def test_recovers_family_the_api_could_not_name(self, collector):
        # GitHub returns NOASSERTION for HDF5 because of the extra copyright
        # notices, which would otherwise record the project as unlicensed.
        out = collector._analyze_license_text(
            {"spdx_id": "NOASSERTION", "text": HDF5_LICENSE}
        )
        assert out["resolved_from_text"] == "BSD-3-Clause"
        assert out["identified"] is True
        assert out["api_classified"] is False

    def test_api_classification_is_trusted_when_present(self, collector):
        out = collector._analyze_license_text({"spdx_id": "Apache-2.0", "text": ""})
        assert out["api_classified"] is True
        assert out["resolved_from_text"] is None

    def test_specific_family_wins_over_generic(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": None, "text": "the 3-clause BSD License applies"}
        )
        assert out["resolved_from_text"] == "BSD-3-Clause"

    def test_unrecognisable_text(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": "NOASSERTION", "text": "All rights reserved. Contact us."}
        )
        assert out["resolved_from_text"] is None
        assert out["identified"] is False

    def test_unnamed_bsd3_body_is_recognised_by_its_clauses(self, collector):
        # AMReX: verbatim BSD-3-Clause, "(1)" numbering, never says "BSD".
        out = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": AMREX_LICENSE})
        assert out["resolved_from_text"] == "BSD-3-Clause"
        assert out["resolved_via"] == "clauses"
        assert out["identified"] is True

    def test_bsd2_body_without_endorsement_clause(self, collector):
        text = AMREX_LICENSE.split("(3)")[0]
        out = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert out["resolved_from_text"] == "BSD-2-Clause"

    def test_unnamed_mit_body(self, collector):
        text = ("Permission is hereby granted, free of charge, to any person\nobtaining a copy "
                "of this software ...\nThe above copyright notice and this permission notice\n"
                "shall be included in all copies.")
        out = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert out["resolved_from_text"] == "MIT"

    def test_name_in_text_wins_over_clauses(self, collector):
        text = "Covered by the 3-clause BSD License.\n" + AMREX_LICENSE
        out = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert out["resolved_via"] == "text"

    def test_citation_declaration_is_the_last_resort(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": "NOASSERTION", "text": "All rights reserved."}, declared="BSD-3-Clause",
        )
        assert out["resolved_from_text"] == "BSD-3-Clause"
        assert out["resolved_via"] == "citation"

    def test_citation_declaration_list_and_variants(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": None, "text": ""}, declared=["LicenseRef-custom", "GPL-3.0-or-later"],
        )
        assert out["resolved_from_text"] == "GPL"

    def test_non_osi_declaration_stays_unresolved(self, collector):
        # The dashboard reads any resolved family as OSI-approved.
        out = collector._analyze_license_text(
            {"spdx_id": "NOASSERTION", "text": ""}, declared="LicenseRef-proprietary",
        )
        assert out["identified"] is False

    def test_declaration_does_not_override_api_classification(self, collector):
        out = collector._analyze_license_text({"spdx_id": "MIT", "text": ""}, declared="GPL-3.0")
        assert out["resolved_from_text"] is None
        assert out["api_classified"] is True

    def test_exception_markers(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": "Apache-2.0", "text": "Apache 2.0 with LLVM exceptions apply"}
        )
        assert "Named exception" in out["exception_markers"]

    def test_multiple_copyright_holders_flagged(self, collector):
        # Copyright lines are separated by blank lines in real licences, so
        # they are counted rather than matched as consecutive lines.
        text = HDF5_LICENSE + "\nCopyright (c) 2010 Another Holder.\n"
        out = collector._analyze_license_text({"spdx_id": None, "text": text})
        assert "Multiple copyright holders" in out["exception_markers"]

    def test_a_copyright_heading_is_not_a_holder(self, collector):
        # A "Copyright Notice and License Terms" heading made a licence's two
        # holders read as three.
        out = collector._analyze_license_text({"spdx_id": None, "text": HDF5_LICENSE})
        assert "Multiple copyright holders" not in out["exception_markers"]

    def test_single_copyright_holder_not_flagged(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": "MIT", "text": "Copyright 2026 Someone\n\nMIT License"})
        assert "Multiple copyright holders" not in out["exception_markers"]


GPL3_NOTICE = """This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.
"""

HPND_BOX_LICENSE = """*****************************************************************************
**    Copyright 1997-2019                                                   **
**  Permission to use, copy, modify, and distribute this software and its
**  documentation for any purpose and without fee is hereby granted,
**  provided that the above copyright notice appear in all copies and that
**  both that copyright notice and this permission notice appear in
**  supporting documentation, and that the name of Example University
**  not be used in advertising or publicity pertaining to distribution of
"""

APACHE_ODD_HEADER_LICENSE = """Apache Open-Source License

Version 2.0, January 2004

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION
...
   3. Grant of Patent License. Subject to the terms and conditions of
"""


class TestLicenseVariants:
    def test_gpl_or_later_wording_is_not_dual_licensing(self, collector):
        # "either version 3 of the License" is standard GPL.
        r = collector._analyze_license_text({"spdx_id": "GPL-3.0", "text": GPL3_NOTICE})
        assert "Dual licensing" not in r["exception_markers"]

    @pytest.mark.parametrize("text", [
        "Licensed under either of Apache License, Version 2.0 or MIT license at your option.",
        "This project is dual-licensed under MIT and Apache-2.0.",
        "You may use it under either the MIT License or the Apache License 2.0.",
    ])
    def test_real_dual_licensing_is_flagged(self, collector, text):
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert "Dual licensing" in r["exception_markers"]

    def test_standard_licence_bodies_carry_no_markers(self, collector):
        # GPL-3 section 7 is "Additional Terms", Apache-2.0's section 4 says
        # "additional terms", and both bodies wrap "copyright" onto new lines.
        body = ("Copyright (C) 2007 Free Software Foundation, Inc.\n\n"
                "                       TERMS AND CONDITIONS\n"
                "  7. Additional Terms.\n  \"Additional permissions\" are terms...\n"
                "copyright license to reproduce, prepare Derivative Works of,\n"
                "copyright holder, and you cure the violation\n"
                "                     END OF TERMS AND CONDITIONS\n\n"
                "    Copyright (C) <year>  <name of author>\n"
                "    the Free Software Foundation, either version 3 of the License, or\n")
        text = ("Copyright (C) 2011-2017 Example Foundation\n"
                "Copyright (C) 2023-2026 Example Laboratory\n" + body)
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert r["exception_markers"] == []

    def test_exception_after_the_standard_body_still_counts(self, collector):
        text = ("TERMS AND CONDITIONS\n4. You may add additional terms.\nEND OF TERMS AND CONDITIONS\n"
                "---- LLVM Exceptions to the Apache 2.0 License ----\n"
                "Licensed with the LLVM exception; additional terms apply.\n")
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert "Additional terms" in r["exception_markers"]
        ev = collector._exception_evidence(r, {"text": text, "file_path": "LICENSE"}, LICENSE_SRC,
                                           {}, False, {})
        assert any(f["text"] == "Additional terms" and "LLVM exception" in f["quote"]
                   for f in ev["found"])

    def test_hpnd_in_a_comment_box_is_recognised(self, collector):
        # An HPND notice inside a comment box.
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": HPND_BOX_LICENSE})
        assert (r["resolved_from_text"], r["resolved_via"]) == ("HPND", "clauses")

    def test_apache_body_under_a_nonstandard_header(self, collector):
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": APACHE_ODD_HEADER_LICENSE})
        assert r["resolved_from_text"] == "Apache-2.0"

    def test_bare_bsd_license_name_is_refined_by_its_clauses(self, collector):
        # "BSD License" plus the three BSD-3 clauses was shown as "BSD".
        text = "The BSD License\n\n" + AMREX_LICENSE
        r = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text})
        assert r["resolved_from_text"] == "BSD-3-Clause"

    def test_gitlab_key_identifies_the_license(self, collector):
        # The license row showed GitLab's BSD-3 name while this row said
        # the license could not be identified.
        data = {"spdx_id": None, "key": "bsd-3-clause",
                "name": 'BSD 3-Clause "New" or "Revised" License', "text": ""}
        r = collector._analyze_license_text(data)
        assert r["identified"] and (r["resolved_from_text"], r["resolved_via"]) == ("BSD-3-Clause", "forge")
        row = collector._calculate_score(r, {"exists": False, "present": []},
                                         collector._assess_fair(r, {}, False, False, True), None)
        exc = row["sub_scores"]["license_exception_handling"]
        assert exc["passing"] and "license detection names BSD-3-Clause" in exc["value"]
        ev = collector._exception_evidence(r, data, {}, {}, False, {})
        assert ev["found"][0]["text"] == "BSD-3-Clause named by GitHub's license detection"

    def test_gitlab_other_key_is_not_a_license(self, collector):
        r = collector._analyze_license_text({"spdx_id": None, "key": "other", "text": ""})
        assert not r["identified"]


class TestCitationMetadata:
    def test_missing_file(self, collector):
        out = collector._analyze_citation({})
        assert out["exists"] is False
        assert out["missing"] == _CITATION_FIELDS

    def test_top_level_doi(self, collector):
        out = collector._analyze_citation({"title": "x", "doi": "10.1/abc"})
        assert "doi" in out["present"]

    def test_doi_inside_identifiers(self, collector):
        out = collector._analyze_citation(
            {"title": "x", "identifiers": [{"type": "doi", "value": "10.1/abc"}]}
        )
        assert "doi" in out["present"]

    def test_non_doi_identifier_does_not_count(self, collector):
        out = collector._analyze_citation(
            {"title": "x", "identifiers": [{"type": "url", "value": "http://x"}]}
        )
        assert "doi" not in out["present"]

    def test_empty_field_is_not_present(self, collector):
        out = collector._analyze_citation({"title": "x", "version": ""})
        assert "version" not in out["present"]


class TestFairPrinciples:
    def _assess(self, collector, **kw):
        base = dict(
            exceptions={"identified": True},
            metadata={"exists": True, "present": ["doi"]},
            has_codemeta=False, has_zenodo=False, releases=True,
        )
        base.update(kw)
        return collector._assess_fair(**base)

    def test_all_four(self, collector):
        assert self._assess(collector)["count"] == 4

    def test_findable_needs_a_persistent_identifier(self, collector):
        out = self._assess(collector, metadata={"exists": True, "present": ["title"]})
        assert "Findable" not in out["satisfied"]

    def test_zenodo_file_also_makes_it_findable(self, collector):
        out = self._assess(
            collector, metadata={"exists": True, "present": []}, has_zenodo=True)
        assert "Findable" in out["satisfied"]

    def test_reusable_needs_releases(self, collector):
        assert "Reusable" not in self._assess(collector, releases=False)["satisfied"]

    def test_unidentified_licence_breaks_two_principles(self, collector):
        out = self._assess(collector, exceptions={"identified": False})
        assert "Accessible" not in out["satisfied"]
        assert "Reusable" not in out["satisfied"]


class TestScoring:
    def test_thresholds(self, collector):
        exceptions = {"identified": True, "api_classified": True,
                      "api_spdx": "MIT", "exception_markers": []}
        metadata = {"exists": True, "present": ["title", "authors", "doi", "version"]}
        fair = {"count": 3, "satisfied": ["Findable", "Accessible", "Reusable"]}
        s = collector._calculate_score(exceptions, metadata, fair)
        assert s["score"] == 3 and s["max_score"] == 3

    def test_metadata_below_threshold_fails(self, collector):
        s = collector._calculate_score(
            {"identified": True, "api_classified": True, "api_spdx": "MIT",
             "exception_markers": []},
            {"exists": True, "present": ["title", "authors", "doi"]},
            {"count": 4, "satisfied": []},
        )
        assert not s["sub_scores"]["fair_metadata"]["passing"]


class TestOrGapAndAndGap:
    def test_or_any_confirmed_true_wins(self, collector):
        assert collector._or_gap((True, False), (False, True)) == (True, False)

    def test_or_no_true_but_an_uncertain_operand_is_uncertain(self, collector):
        assert collector._or_gap((False, False), (False, True)) == (False, True)

    def test_or_all_confirmed_false_is_confirmed_false(self, collector):
        assert collector._or_gap((False, False), (False, False)) == (False, False)

    def test_and_any_confirmed_false_wins_even_with_an_uncertain_operand(self, collector):
        assert collector._and_gap((False, False), (True, True)) == (False, False)

    def test_and_no_false_but_an_uncertain_operand_is_uncertain(self, collector):
        assert collector._and_gap((True, False), (True, True)) == (False, True)

    def test_and_all_confirmed_true_is_confirmed_true(self, collector):
        assert collector._and_gap((True, False), (True, False)) == (True, False)


class TestAssessFairGapHandling:
    def _assess(self, collector, **kw):
        base = dict(
            exceptions={"identified": True},
            metadata={"exists": True, "present": ["doi"]},
            has_codemeta=False, has_zenodo=False, releases=True,
        )
        base.update(kw)
        return collector._assess_fair(**base)

    def test_findable_uncertain_when_zenodo_gapped_and_no_doi(self, collector):
        out = self._assess(
            collector, metadata={"exists": True, "present": []},
            has_zenodo=False, zenodo_gap=True,
        )
        assert out["principles"]["Findable"] is False
        assert out["principle_gaps"]["Findable"] is True

    def test_findable_confirmed_false_survives_a_zenodo_gap_if_not_actually_gapped(self, collector):
        # has_zenodo confirmed False (zenodo_gap=False) and no doi -- a real negative.
        out = self._assess(collector, metadata={"exists": True, "present": []})
        assert out["principles"]["Findable"] is False
        assert out["principle_gaps"]["Findable"] is False

    def test_accessible_uncertain_when_license_gapped(self, collector):
        out = self._assess(
            collector, exceptions={"identified": False, "not_collected": True},
        )
        assert out["principles"]["Accessible"] is False
        assert out["principle_gaps"]["Accessible"] is True

    def test_reusable_confirmed_false_when_license_confirmed_unidentified_even_if_releases_gapped(self, collector):
        # AND with a confirmed-False operand (identified) can't become True
        # no matter what the other (releases) turns out to be.
        out = self._assess(
            collector, exceptions={"identified": False},
            releases=False, releases_gap=True,
        )
        assert out["principles"]["Reusable"] is False
        assert out["principle_gaps"]["Reusable"] is False

    def test_reusable_uncertain_when_releases_gapped_and_license_identified(self, collector):
        out = self._assess(
            collector, exceptions={"identified": True},
            releases=False, releases_gap=True,
        )
        assert out["principles"]["Reusable"] is False
        assert out["principle_gaps"]["Reusable"] is True

    def test_interoperable_uncertain_when_codemeta_gapped_and_no_citation(self, collector):
        out = self._assess(
            collector, metadata={"exists": False, "present": [], "not_collected": True},
            has_codemeta=False, codemeta_gap=True,
        )
        assert out["principles"]["Interoperable"] is False
        assert out["principle_gaps"]["Interoperable"] is True


class TestScoringGapHandling:
    def test_below_threshold_fair_score_under_gap_is_not_collected(self, collector):
        fair = {
            "count": 1, "satisfied": ["Accessible"],
            "principle_gaps": {"Findable": True, "Accessible": False,
                               "Interoperable": False, "Reusable": False},
        }
        s = collector._calculate_score(
            {"identified": True}, {"exists": False, "present": []}, fair,
        )
        entry = s["sub_scores"]["fair4rs_assessment"]
        assert entry["passing"] is False
        assert entry["not_collected"] is True

    def test_threshold_already_met_survives_gapped_principles(self, collector):
        fair = {
            "count": 3, "satisfied": ["Accessible", "Interoperable", "Reusable"],
            "principle_gaps": {"Findable": True, "Accessible": False,
                               "Interoperable": False, "Reusable": False},
        }
        s = collector._calculate_score(
            {"identified": True}, {"exists": True, "present": ["doi"]}, fair,
        )
        entry = s["sub_scores"]["fair4rs_assessment"]
        assert entry["passing"] is True
        assert "not_collected" not in entry

    def test_unidentified_license_under_gap_is_not_collected(self, collector):
        s = collector._calculate_score(
            {"identified": False, "not_collected": True, "exception_markers": []},
            {"exists": False, "present": []},
            {"count": 0, "satisfied": [], "principle_gaps": {}},
        )
        assert s["sub_scores"]["license_exception_handling"]["not_collected"] is True

    def test_metadata_below_threshold_under_gap_is_not_collected(self, collector):
        s = collector._calculate_score(
            {"identified": True, "api_classified": True, "api_spdx": "MIT",
             "exception_markers": []},
            {"exists": False, "present": [], "not_collected": True},
            {"count": 4, "satisfied": [], "principle_gaps": {}},
        )
        assert s["sub_scores"]["fair_metadata"]["not_collected"] is True

    def test_everything_gapped_reports_not_collected_status(self, collector):
        s = collector._calculate_score(
            {"identified": False, "not_collected": True, "exception_markers": []},
            {"exists": False, "present": [], "not_collected": True},
            {"count": 0, "satisfied": [],
             "principle_gaps": {"Findable": True, "Accessible": True,
                                "Interoperable": True, "Reusable": True}},
        )
        assert s["score"] is None
        assert s["max_score"] == 0
        assert s["status"] == "not_collected"


class TestFetchGapHandling:
    def test_get_license_gap_is_tracked(self, collector):
        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=COLLECTION_GAP)):
                return await collector._get_license(None, "o/r")

        data, saw_gap = asyncio.run(go())
        assert saw_gap is True

    def test_get_citation_gapped_tree_is_tracked(self, collector):
        citation, saw_gap = asyncio.run(collector._get_citation(None, "o/r", COLLECTION_GAP))
        assert citation == {}
        assert saw_gap is True

    def test_get_citation_resolves_case_insensitively(self, collector):
        # Lab-Notebooks/CodeScribe ships citation.cff, not CITATION.cff.
        tree = RepoTree(FakeForge(), "o/r", ["citation.cff"], truncated=False)
        data = {"content": "dGl0bGU6IEZvbw=="}  # base64 "title: Foo"

        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=data)):
                return await collector._get_citation(None, "o/r", tree)

        citation, saw_gap = asyncio.run(go())
        assert citation == {"title": "Foo"}
        assert saw_gap is False

    def test_get_citation_confirmed_absent_is_not_a_gap(self, collector):
        tree = RepoTree(FakeForge(), "o/r", ["README.md"], truncated=False)
        citation, saw_gap = asyncio.run(collector._get_citation(None, "o/r", tree))
        assert citation == {}
        assert saw_gap is False

    def test_any_exists_gapped_tree_is_tracked(self, collector):
        found, saw_gap = collector._any_exists(COLLECTION_GAP, _CODEMETA_PATHS)
        assert found is False
        assert saw_gap is True

    def test_any_exists_found_does_not_need_gap_flag(self, collector):
        tree = RepoTree(FakeForge(), "o/r", _CODEMETA_PATHS, truncated=False)
        found, saw_gap = collector._any_exists(tree, _CODEMETA_PATHS)
        assert found is True
        assert saw_gap is False

    def test_has_releases_gap_is_tracked(self, collector):
        async def go():
            with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=COLLECTION_GAP)):
                return await collector._has_releases(None, "o/r")

        has_releases, saw_gap = asyncio.run(go())
        assert has_releases is False
        assert saw_gap is True


class TestReleasesFromTags:
    def _run(self, collector, releases, tags):
        async def get(client, url, params=None):
            return releases if url.endswith("/releases") else tags
        collector.forge._github_get = get
        return asyncio.run(collector._has_releases(None, "o/r"))

    def test_version_tags_count_without_release_objects(self, collector):
        assert self._run(collector, [], [{"name": "v9.17.2"}]) == (True, False)

    def test_non_version_tags_do_not(self, collector):
        assert self._run(collector, [], [{"name": "stable"}, {"name": "paper-submission"}]) == (False, False)

    def test_tags_gap_is_tracked(self, collector):
        assert self._run(collector, [], COLLECTION_GAP) == (False, True)


class TestBareBsd3:
    def test_open_source_license_bsd_3(self, collector):
        out = collector._analyze_license_text(
            {"spdx_id": "NOASSERTION", "text": "Copyright 2020 UT-Battelle\nOPEN SOURCE LICENSE BSD-3\n"})
        assert out["resolved_from_text"] == "BSD-3-Clause"

    def test_freebsd_is_not_bsd_3(self, collector):
        out = collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": "Tested on FreeBSD 3.2"})
        assert out["resolved_from_text"] is None


class TestBibtexCitation:
    PAPER = """
```bibtex
@article{gardner2022sundials,
  title   = {Enabling new flexibility in the {SUNDIALS} suite},
  author  = {Gardner, David J and Reynolds, Daniel R},
  journal = {ACM TOMS},
  doi     = {10.1145/3539801}
}
```
"""

    def test_paper_entries_give_title_authors_doi(self, collector):
        result = collector._analyze_bibtex(self.PAPER, "github.com/llnl/sundials")
        assert result["present"] == ["title", "authors", "doi"]

    def test_software_entry_can_carry_version_and_repository(self, collector):
        text = """@software{pkg,
  title = {Pkg}, author = {A. Person},
  version = {7.4.0},
  url = {https://github.com/LLNL/sundials},
  doi = {10.5281/zenodo.1}
}"""
        result = collector._analyze_bibtex(text, "github.com/llnl/sundials")
        assert result["present"] == ["title", "authors", "version", "repository-code", "doi"]

    def test_url_to_another_site_is_not_repository_code(self, collector):
        text = "@article{x,\n  url = {https://doi.org/10.1/abc}\n}"
        assert "repository-code" not in collector._analyze_bibtex(text, "github.com/o/r")["present"]

    def _score(self, collector, bibtex):
        metadata = {"exists": False, "present": [], "missing": []}
        fair = {"principles": {}, "principle_gaps": {}, "count": 0}
        return collector._calculate_score({}, metadata, fair, bibtex)["sub_scores"]["fair_metadata"]

    def test_bibtex_fields_are_reported_and_scored(self, collector):
        row = self._score(collector, {"path": "CITATIONS.md", "present": ["title", "authors", "doi"]})
        assert row["value"] == "3/6 citation fields present (BibTeX in CITATIONS.md; no CITATION.cff)"
        assert row["passing"] is False

    def test_no_bibtex_keeps_existing_message(self, collector):
        assert self._score(collector, None)["value"] == "No CITATION.cff found"

    def test_bibtex_does_not_feed_fair4rs(self, collector):
        # A paper DOI identifies the paper, not the software.
        metadata = collector._analyze_citation({})
        fair = collector._assess_fair({"identified": True}, metadata, False, False, True)
        assert fair["principles"]["Findable"] is False
        assert fair["principles"]["Interoperable"] is False

    def test_booktitle_is_not_title(self, collector):
        text = "@inproceedings{x,\n  booktitle = {Proc. SC}\n}"
        assert collector._analyze_bibtex(text, "github.com/o/r")["present"] == []


class TestReadmeBibtex:
    def _run(self, collector, readme, citation_files=()):
        import base64
        from unittest.mock import AsyncMock, patch
        tree = RepoTree(FakeForge(), "o/r", ["README.md", *citation_files], truncated=False)
        data = {"content": base64.b64encode(readme.encode()).decode(), "path": "README.md"}
        with patch.object(collector.forge, "_github_get", new=AsyncMock(return_value=data)):
            return asyncio.run(collector._get_bibtex_citation(None, "o/r", tree))

    def test_bibtex_under_citation_heading_is_read(self, collector):
        md = ("# Pkg\n## Citation\nPlease cite:\n```bibtex\n@software{pkg2026,\n"
              "  title={Pkg}, author={A and B}, year={2026}\n}\n```\n## Authors\n- A\n")
        result = self._run(collector, md)
        assert result["path"] == "README citation section"
        assert result["present"] == ["title", "authors"]

    def test_bibtex_elsewhere_in_readme_is_not(self, collector):
        md = "# Pkg\n## Related work\n@article{x,\n  title={Other}\n}\n"
        assert self._run(collector, md) is None


LICENSE_SRC = {"path": "LICENSE", "url": "https://x/LICENSE"}
CFF_SRC = {"path": "CITATION.cff", "url": "https://x/CITATION.cff"}


class TestExceptionEvidence:
    """What License Exception Handling shows in the report (#99)."""

    def _evidence(self, collector, text="", spdx="NOASSERTION", citation=None,
                  citation_gap=False, citation_src=CFF_SRC, license_gap=False, detected=True):
        data = {"spdx_id": spdx, "text": text}
        if detected:
            data.update(file_path="LICENSE", url="https://x/LICENSE")
        exceptions = collector._analyze_license_text(
            data, license_gap, declared=(citation or {}).get("license"))
        return collector._exception_evidence(
            exceptions, data, LICENSE_SRC if text else {}, citation or {}, citation_gap,
            citation_src if citation else {})

    def test_license_named_in_text_is_quoted(self, collector):
        ev = self._evidence(collector, HDF5_LICENSE)
        assert ev["found"][0] == {
            "text": "BSD-3-Clause named", **LICENSE_SRC,
            "quote": "This software library and utilities is covered by the 3-clause BSD License."}
        assert len(ev["found"]) == 1

    def test_reproduced_clauses_quote_the_distinguishing_one(self, collector):
        quote = self._evidence(collector, AMREX_LICENSE)["found"][0]["quote"]
        assert quote.startswith("Neither the name of the copyright holder")
        assert quote.endswith("may be used to endorse or promote products derived")

    def test_citation_declaration_names_the_file(self, collector):
        ev = self._evidence(collector, "", spdx=None, citation={"license": ["BSD-3-Clause", "MIT"]})
        assert ev["found"] == [{"text": "License declaration", **CFF_SRC,
                                "quote": "license: BSD-3-Clause, MIT"}]

    def test_exception_marker_is_quoted_from_its_line(self, collector):
        text = "Licensed under the GPL\nGPL-2.0 with the Classpath exception, see below.\n"
        ev = self._evidence(collector, text, spdx="GPL-2.0")
        assert ev["found"] == [
            {"text": "License text", **LICENSE_SRC},
            {"text": "Named exception", **LICENSE_SRC,
             "quote": "GPL-2.0 with the Classpath exception, see below."},
        ]

    def test_unidentified_license_lists_what_each_method_looked_for(self, collector):
        ev = self._evidence(collector, "Some custom terms.")
        assert [m["text"] for m in ev["missing"]] == [
            "a license name in LICENSE (looked for: BSD-3-Clause, BSD-2-Clause, Apache-2.0, "
            "MIT, LGPL, GPL, MPL-2.0, BSD)",
            "the standard clauses of BSD-3-Clause, BSD-2-Clause, MIT, ISC, HPND or Apache-2.0 in LICENSE",
            "the full text of a reviewed license in LICENSE",
            "an OSI-approved SPDX license id declared in CITATION.cff (there is no CITATION.cff)",
        ]

    def test_no_detected_license_and_citation_reasons(self, collector):
        ev = self._evidence(collector, spdx=None, detected=False, citation={"title": "X"})
        assert [m["text"] for m in ev["missing"]] == [
            "license text from GitHub's license detection (it detected no license)",
            "an OSI-approved SPDX license id declared in CITATION.cff "
            "(CITATION.cff has no license field)",
        ]
        ev = self._evidence(collector, spdx=None, detected=False, citation={"license": "Foo-1"})
        assert "declares “Foo-1”, which isn't one this check accepts" in ev["missing"][-1]["text"]

    def test_gaps_claim_no_search(self, collector):
        assert self._evidence(collector, spdx=None, detected=False, license_gap=True)["missing"] == []
        ev = self._evidence(collector, spdx=None, detected=False, citation_gap=True)
        assert [m["text"] for m in ev["missing"]] == [
            "license text from GitHub's license detection (it detected no license)"]


class TestFairEvidence:
    def _evidence(self, collector, exceptions=None, metadata=None, has_codemeta=False,
                  has_zenodo=False, releases=True, releases_gap=False, tree_gap=False):
        exceptions = exceptions or {"identified": True, "api_classified": True, "api_spdx": "MIT"}
        metadata = metadata or {"exists": True, "present": ["doi"]}
        fair = collector._assess_fair(exceptions, metadata, has_codemeta, has_zenodo, releases,
                                      releases_gap=releases_gap)
        return collector._fair_evidence(
            fair, exceptions, metadata, releases, releases_gap, tree_gap, CFF_SRC,
            {"path": "codemeta.json"} if has_codemeta else {},
            {"path": ".zenodo.json"} if has_zenodo else {}, LICENSE_SRC)

    def test_satisfied_principles_name_their_sources(self, collector):
        ev = self._evidence(collector, has_codemeta=True)
        assert [(f["text"], f.get("path")) for f in ev["found"]] == [
            ("DOI (Findable)", "CITATION.cff"),
            ("MIT license (Accessible)", "LICENSE"),
            ("Citation metadata (Interoperable)", "CITATION.cff"),
            ("CodeMeta metadata (Interoperable)", "codemeta.json"),
            ("A release or version tag, with the license (Reusable)", None),
        ]
        assert ev["missing"] == [] and ev["searched"] == []

    def test_failed_principles_say_what_would_satisfy_them(self, collector):
        ev = self._evidence(collector, exceptions={"identified": False},
                            metadata={"exists": False, "present": []}, releases=False)
        assert [m["text"] for m in ev["missing"]] == [
            "Findable: a DOI in CITATION.cff, or a .zenodo.json file",
            "Accessible: a license that can be identified (see License Exception Handling)",
            "Interoperable: CITATION.cff or codemeta.json",
            "Reusable: a license that can be identified and a release, or a version tag "
            "like 1.2 among the 20 most recent tags",
        ]
        assert [p["path"] for p in ev["searched"][0]["paths"]] == [
            "CITATION.cff", "codemeta.json", ".zenodo.json", "zenodo.json"]

    def test_gapped_inputs_claim_no_search(self, collector):
        ev = self._evidence(collector, exceptions={"identified": False},
                            metadata={"exists": False, "present": [], "not_collected": True},
                            releases=False, releases_gap=True, tree_gap=True)
        # Findable and Interoperable are uncertain; Reusable fails on the license alone.
        assert [m["text"] for m in ev["missing"]] == [
            "Accessible: a license that can be identified (see License Exception Handling)",
            "Reusable: a license that can be identified",
        ]
        assert ev["searched"] == []


class TestMetadataEvidence:
    def _evidence(self, collector, citation, citation_gap=False, citation_src=CFF_SRC,
                  bibtex=None, bibtex_read=None):
        metadata = collector._analyze_citation(citation, citation_gap)
        return collector._metadata_evidence(
            metadata, citation, citation_gap, citation_src, bibtex, bibtex_read)

    def test_citation_file_and_its_missing_fields(self, collector):
        ev = self._evidence(collector, {"title": "X", "authors": ["a"], "version": "1"})
        assert ev["found"] == [{"text": "Citation metadata", **CFF_SRC}]
        assert [m["text"] for m in ev["missing"]] == [
            "license in CITATION.cff", "repository-code in CITATION.cff",
            "doi (top level, or an identifiers entry of type doi) in CITATION.cff"]

    def test_bibtex_instead_of_citation_file(self, collector):
        bibtex = {"path": "CITATION.bib", "url": "https://x/CITATION.bib",
                  "present": ["title"], "missing": ["authors", "doi"]}
        ev = self._evidence(collector, {}, citation_src={}, bibtex=bibtex)
        assert ev["found"] == [{"text": "BibTeX entry", "path": "CITATION.bib",
                                "url": "https://x/CITATION.bib"}]
        assert [m["text"] for m in ev["missing"]] == [
            "CITATION.cff (looked for at the repository root, any capitalization)",
            "authors in the BibTeX", "doi in the BibTeX"]

    def test_nothing_found_lists_where_bibtex_was_looked_for(self, collector):
        read = [{"path": "CITATION.bib", "url": "u"}, {"path": "README (under a heading)"}]
        ev = self._evidence(collector, {}, citation_src={}, bibtex_read=read)
        assert ev["searched"] == [{"text": "BibTeX looked for in", "paths": read}]

    def test_unparseable_citation_file_is_not_called_missing(self, collector):
        ev = self._evidence(collector, {})
        assert ev["missing"] == [{"text": "readable citation metadata "
                                          "(CITATION.cff could not be read or parsed)"}]

    def test_gapped_citation_claims_nothing(self, collector):
        ev = self._evidence(collector, {}, citation_gap=True, citation_src={}, bibtex_read=[])
        assert ev == {"found": [], "missing": [], "searched": []}

    def test_bibtex_search_records_what_it_read(self):
        forge = FakeForge(files={"CITATION.bib": "no entries", "README.md": "# X\n"},
                          readme_text="# X\n")
        collector = FairLicensingCollector(forge)
        tree = RepoTree(forge, "o/r", ["CITATION.bib", "README.md"], truncated=False)
        read = []
        assert asyncio.run(collector._get_bibtex_citation(None, "o/r", tree, read=read)) is None
        assert [r["path"] for r in read] == [
            "CITATION.bib", "README (under a Citation, Citing or How to cite heading)"]


class TestCollectEvidence:
    def _collect(self, forge):
        collector = FairLicensingCollector(forge)
        return asyncio.run(collector.collect({"name": "x", "repo_url": "https://github.com/o/r"}))

    def test_every_row_carries_evidence(self):
        forge = FakeForge(
            license_data={"file_path": "LICENSE", "html_url": "https://github.com/o/r/blob/HEAD/LICENSE",
                          "spdx_id": "NOASSERTION", "name": "Other", "text": HDF5_LICENSE},
            files={"LICENSE": HDF5_LICENSE, "citation.cff": "title: X\nauthors: [a]\n"})
        sub = self._collect(forge)["overall_score"]["sub_scores"]
        assert all("evidence" in row for row in sub.values())
        assert sub["fair_metadata"]["evidence"]["found"] == [{
            "text": "Citation metadata", "path": "citation.cff",
            "url": "https://github.com/o/r/blob/HEAD/citation.cff"}]
        assert sub["license_exception_handling"]["evidence"]["found"][0]["path"] == "LICENSE"

    def test_report_shows_the_evidence_under_each_row(self):
        from orchestrator import MetricsOrchestrator
        from package_report import render_package_report
        from collectors.ecosystem.licensing import LicensingCollector

        text = HDF5_LICENSE + "\nSubject to additional terms below.\n"
        forge = FakeForge(
            license_data={"file_path": "LICENSE", "html_url": "https://github.com/o/r/blob/HEAD/LICENSE",
                          "size": 1, "download_url": "https://raw/LICENSE", "key": "other",
                          "spdx_id": "NOASSERTION", "name": "Other", "text": text},
            files={"LICENSE": text, "CITATION.cff": "title: X\nauthors: [a]\n"})
        package = {"name": "x", "repo_url": "https://github.com/o/r"}
        sub_results = {
            "licensing": asyncio.run(LicensingCollector(forge).collect(package)),
            "fair_licensing": asyncio.run(FairLicensingCollector(forge).collect(package)),
        }
        metrics = {
            "overall_score": 27, "last_updated": "2026-09-30T02:25:04+00:00",
            "dimensions": {
                "impact": {"score": 0.0, "metadata": {"status": "placeholder"}},
                "ecosystem": {"score": 80.0, "sub_results": sub_results},
                "quality": {"score": 0.0, "sub_results": {}},
            },
        }
        orchestrator = MetricsOrchestrator(config_path="config/orchestrator.yaml")
        dashboard = DashboardFormatter().format(metrics, {})
        page = render_package_report("o/r", dashboard, metrics, orchestrator._metric_weights())

        def row(label):
            text = page[page.index(f"<b>{label}:</b>"):]
            return text[:text.index("</li>")]

        exceptions = row("License Exception Handling")
        assert ("<b>Found:</b> BSD-3-Clause named in "
                '<a href="https://github.com/o/r/blob/HEAD/LICENSE">LICENSE</a>: '
                "“This software library and utilities is covered by the 3-clause BSD License.”"
                ) in exceptions
        assert "<b>Found:</b> Additional terms in" in exceptions
        fair = row("Automated FAIR4RS Assessment")
        assert "<b>Not found:</b> Findable: a DOI in CITATION.cff, or a .zenodo.json file" in fair
        assert "<b>Metadata files looked for at the repository root (any capitalization):</b>" in fair
        assert "<b>Not found:</b> version in CITATION.cff" in row("FAIR Metadata Assessment")
        assert "reported NOASSERTION" in row("Enhanced License Detection")


def _reviewed(name):
    return next(e for _, e in _REVIEWED_LICENSES if e["name"].startswith(name))


REVIEWED = _reviewed("UT-Battelle")
DARSHAN_LICENSE = _reviewed("MPICH2")["text"].format(
    years="+ 2015", holder="University of Chicago",
    authors="Mathematics and Computer Science Division\nArgonne National Laboratory, Argonne IL 60439")
PNETCDF_LICENSE = _reviewed("NetCDF")["text"].format(
    holder="Northwestern University and Argonne National Laboratory")


class TestReviewedCustomLicense:
    def _analyze(self, collector, text, **kwargs):
        return collector._analyze_license_text({"spdx_id": "NOASSERTION", "text": text}, **kwargs)

    def test_reviewed_text_is_identified_but_not_as_an_osi_family(self, collector):
        out = self._analyze(collector, REVIEWED["text"])
        assert out["identified"] is True
        assert out["resolved_via"] == "reviewed"
        assert out["reviewed_license"] == REVIEWED["name"]
        assert out["resolved_from_text"] is None

    def test_wrapping_years_and_version_may_differ(self, collector):
        text = " ".join(REVIEWED["text"].split())
        text = text.replace("(c) 2023", "(c) 2023-2026").replace("version 1.0", "version 2.1.3")
        assert self._analyze(collector, text)["identified"] is True

    @pytest.mark.parametrize("change", [
        lambda t: t + "\nCommercial use requires written permission.\n",
        lambda t: "For non-commercial use only.\n" + t,
        lambda t: t.replace("free of charge, ", ""),
    ])
    def test_changed_terms_need_a_new_review(self, collector, change):
        text = change(REVIEWED["text"])
        assert text != REVIEWED["text"]
        assert self._analyze(collector, text)["identified"] is False

    def test_citation_declaration_does_not_override_the_text(self, collector):
        out = self._analyze(collector, REVIEWED["text"], declared="MIT")
        assert out["resolved_from_text"] is None and out["resolved_via"] == "reviewed"

    @pytest.mark.parametrize("text, name", [
        (DARSHAN_LICENSE, "MPICH2 license"),
        (DARSHAN_LICENSE.replace("+ 2015 University of Chicago",
                                 "1998--2020, Argonne National Laboratory"), "MPICH2 license"),
        (PNETCDF_LICENSE, "NetCDF license"),
        (PNETCDF_LICENSE.replace("Northwestern University and Argonne National Laboratory",
                                 "UCAR/Unidata"), "NetCDF license"),
    ])
    def test_names_may_differ_where_the_entry_says_so(self, collector, text, name):
        assert self._analyze(collector, text)["reviewed_license"] == name

    @pytest.mark.parametrize("text", [
        # One name must be used throughout.
        PNETCDF_LICENSE.replace("Northwestern", "Another", 1),
        # A condition where a name belongs.
        DARSHAN_LICENSE.replace("University of Chicago\n",
                                "University of Chicago, for academic use only\n", 1),
        DARSHAN_LICENSE.replace("IL 60439", "IL 60439. Commercial users pay a fee"),
        PNETCDF_LICENSE.replace("without any fee or", "for a fee or"),
    ])
    def test_a_name_cannot_carry_other_changes(self, collector, text):
        assert text not in (DARSHAN_LICENSE, PNETCDF_LICENSE)
        assert self._analyze(collector, text)["identified"] is False

    def test_entries_have_every_field(self):
        for _, entry in _REVIEWED_LICENSES:
            assert {"name", "category", "source", "reviewed_by", "reviewed_on", "text"} <= set(entry)
            assert entry["category"] in ("Permissive", "Copyleft")

    @pytest.mark.parametrize("entry", [e for _, e in _REVIEWED_LICENSES], ids=lambda e: e["name"])
    def test_a_person_has_reviewed_it(self, entry):
        """Fails until someone reads the license and records it in
        config/reviewed_licenses.yaml: don't fill these in to pass the test."""
        assert str(entry["reviewed_by"] or "").strip(), f"{entry['name']}: reviewed_by is blank"
        # Unquoted, YAML reads YYYY-MM-DD as a date.
        assert isinstance(entry["reviewed_on"], date), (
            f"{entry['name']}: reviewed_on must be a date, YYYY-MM-DD")


class TestLicensePointer:
    """A license file that only names the file holding the license."""

    def _get(self, text, **kwargs):
        forge = FakeForge(license_data={
            "file_path": "COPYING", "html_url": "https://x/blob/main/COPYING",
            "spdx_id": "NOASSERTION", "name": "Other", "text": text}, **kwargs)
        return forge, asyncio.run(FairLicensingCollector(forge)._get_license(None, "o/r"))

    def test_the_named_file_is_read(self):
        _, (data, gap) = self._get('See file "COPYRIGHT".\n', files={"COPYRIGHT": PNETCDF_LICENSE})
        assert gap is False and data["text"] == PNETCDF_LICENSE
        assert data["file_path"] == "COPYRIGHT" and data["url"] == "https://x/blob/main/COPYRIGHT"

    def test_unread_file_is_a_gap(self):
        _, (_, gap) = self._get('See file "COPYRIGHT".', gap_paths={"COPYRIGHT"})
        assert gap is True

    def test_missing_file_keeps_the_original(self):
        _, (data, gap) = self._get("Please see the LICENSE.txt file for license details.")
        assert gap is False and data["file_path"] == "COPYING"

    @pytest.mark.parametrize("text", [
        "", HDF5_LICENSE, "See the authors before any commercial use.", "See ../secret/LICENSE"])
    def test_other_text_is_not_followed(self, text):
        forge, (data, gap) = self._get(text)
        assert data["text"] == text and gap is False
        assert not [c for c in forge.calls if c[0] == "file_content"]


class TestLicensingSection:
    """The 4.2.2 rows, for licenses the forge only calls "Other"."""

    def _section(self, text, fair=True, gap=False):
        from collectors.ecosystem.licensing import LicensingCollector
        from formatters.dashboard.ecosystem import format_licensing
        from types import SimpleNamespace

        forge = FakeForge(
            license_data={"file_path": "LICENSE", "html_url": "https://x/LICENSE", "size": 1,
                          "download_url": "https://raw/LICENSE", "key": "other",
                          "spdx_id": "NOASSERTION", "name": "Other", "text": text},
            files={"LICENSE": text})
        package = {"name": "x", "repo_url": "https://github.com/o/r"}
        eco = {"licensing": asyncio.run(LicensingCollector(forge).collect(package))}
        if gap:
            forge.license = AsyncMock(return_value=COLLECTION_GAP)
        if fair:
            eco["fair_licensing"] = asyncio.run(FairLicensingCollector(forge).collect(package))
        return format_licensing(SimpleNamespace(eco=eco))

    def test_reviewed_license_passes_all_but_osi(self):
        html = self._section(REVIEWED["text"])
        assert "Enhanced License Detection:</strong> ✓" in html
        assert f"License: {REVIEWED['name']}" in html and "Category: Permissive" in html
        assert "OSI License Validation:</strong> No ✗" in html
        assert "License Exception Handling:</strong> Reported as" in html
        assert "Score:</strong> 2/5" in html

    def test_unidentified_license_fails_detection(self):
        html = self._section("Ask us before using this.")
        assert "Enhanced License Detection:</strong> ✗" in html
        assert "Score:</strong> 0/5" in html

    def test_license_named_only_in_its_text_still_passes(self):
        html = self._section(HDF5_LICENSE)
        assert "Enhanced License Detection:</strong> ✓" in html
        assert "License: BSD-3-Clause" in html

    @pytest.mark.parametrize("kwargs", [{"fair": False}, {"gap": True}])
    def test_unread_text_is_unavailable_not_failed(self, kwargs):
        html = self._section("Ask us before using this.", **kwargs)
        assert "Enhanced License Detection:</strong> Unavailable this run" in html
