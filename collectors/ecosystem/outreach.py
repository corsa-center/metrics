"""
Outreach Collector (CASS Report Section 4.2.5)

Measures a project's ability to attract and retain new contributors.

Covers five of the report's eight sub-metrics from data GitHub returns directly:

  - New Contributor Tracking          : authors whose entire history is recent
  - Contributor Retention Analysis    : share of those who came back
  - Contributor Lifecycle Mapping     : one-time / casual / repeat buckets
  - Good First Issue Effectiveness    : newcomer-labelled issue availability
  - Onboarding Infrastructure Assessment : onboarding docs and templates

The remaining three (Contribution Type Diversity, External Event Participation,
Training Material Integration) need data that is not in the repository — event
programmes, course syllabi, non-code contribution records — and stay uncollected.
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import httpx

from collectors.common import COLLECTION_GAP, RepoTree, RetryingTransport, get_threshold
from forge.base import is_automation_account
from forge.interface import Forge
from collectors.ecosystem.community_health import _DEEP_DOC_PATTERNS, readme_contributing_section
from collectors.common import readme_source
from collectors.quality.usability import readme_mentions

logger = logging.getLogger(__name__)

# Labels projects conventionally use to flag newcomer-friendly work. "help
# wanted" and "up for grabs" aren't among them: they ask for any help, often
# with hard problems, and counting them made ginkgo's 4 good first issues 19.
_NEWCOMER_LABELS = ["good first issue", "good-first-issue", "newcomer"]
# Projects name these labels their own way ("is:good-first-issue",
# "difficulty: easy", "beginner-friendly"), so the repository's labels are
# read and every one matching this is queried.
_NEWCOMER_LABEL_PATTERN = re.compile(
    r"good[\s:_-]*first|newcomer|beginner|first[\s_-]*timer"
    r"|starter"
    r"|^(?:[\w ]+[:/]\s*)?easy(?:[\s_-]*(?:fix|pick|issue|task))?$",
    re.I,
)
_MAX_LABEL_PAGES = 3

# Onboarding resources matched against a RepoTree (case-insensitive, whole
# tree) rather than probed one literal path at a time.
_ONBOARDING_LABELS = [
    "Contributing guide", "Issue templates", "Pull request template",
    "Getting-started guide",
]
_CONTRIBUTING_PATHS = [
    "CONTRIBUTING.md", "CONTRIBUTING.rst", "CONTRIBUTING",
    ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md",
]
# Platform-neutral template locations; each forge adds its own
# (.github/ISSUE_TEMPLATE vs .gitlab/issue_templates) via platform_paths().
_PR_TEMPLATE_PATHS = ["PULL_REQUEST_TEMPLATE.md"]
# A getting-started guide, under whatever name and location it actually has --
# six enumerated spellings missed 16 of 65 portfolio repos, AMReX's
# Docs/sphinx_documentation/source/GettingStarted.rst among them
# (corsa-center/metrics#49). Matched anywhere under a doc-shaped directory
# rather than at a handful of exact paths.
_GETTING_STARTED_PATTERN = (
    r"(^|/)(docs?|documentation)/.*(getting[-_]?started|quick[-_ ]?start|tutorial)"
    r"|^(getting[-_]?started|quick[-_]?start|tutorials?)(/|\.|$)"
)
# README sections that stand in for a separate getting-started document.
_README_GETTING_STARTED = r"(?:getting started|quick ?start|tutorial)"

# The regex searches above, in words, for the report's "looked for" lines.
_SEARCH_DESCRIPTIONS = {
    "Contributing guide": [
        "a contributing guide anywhere under docs/ or doc/ (at the top level, or in src/ "
        "or source/)",
    ],
    "Getting-started guide": [
        "a getting-started, quick-start or tutorial file anywhere under docs/, doc/ "
        "or documentation/",
        "a top-level getting-started, quick-start or tutorial file or directory",
    ],
}
_README_SECTIONS = {
    "Contributing guide": "a Contributing section describing how to contribute",
    "Getting-started guide": "a Getting started, Quick start or Tutorial section",
}

# Window for "new" contributors and recent commit activity.
_RECENT_DAYS = 365

# Pagination caps, mirroring active_maintenance.py's bounded approach.
_MAX_CONTRIBUTOR_PAGES = 5
_MAX_COMMIT_PAGES = 10


class OutreachCollector:
    """Collects contributor-growth metrics (Section 4.2.5)."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        ref = self.forge.extract_ref(package.get("repo_url", ""))
        if not ref:
            logger.error(f"Could not extract a repo reference from {package.get('repo_url')}")
            return self._empty_result(repo_name)

        logger.info(f"Collecting outreach metrics for {repo_name}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            results = await asyncio.gather(
                self._get_contributors(client, ref),
                self._get_recent_commit_authors(client, ref),
                self._get_newcomer_issues(client, ref),
                RepoTree.fetch(client, self.forge, ref),
                return_exceptions=True,
            )

        if isinstance(results[0], Exception):
            logger.warning(f"COLLECTION-GAP category=contributors reason=exception:{results[0]!r}")
            contributors, contributors_gap = [], True
        else:
            contributors, contributors_gap = results[0]

        if isinstance(results[1], Exception):
            logger.warning(f"COLLECTION-GAP category=recent_commits reason=exception:{results[1]!r}")
            recent_commits, commits_gap, commits_truncated = {}, True, False
        else:
            recent_commits, commits_gap, commits_truncated = results[1]

        if isinstance(results[2], Exception):
            logger.warning(f"COLLECTION-GAP category=newcomer_issues reason=exception:{results[2]!r}")
            newcomer_issues = {"labels_queried": _NEWCOMER_LABELS, "open": 0,
                               "closed": 0, "total": 0, "not_collected": True}
        else:
            newcomer_issues = results[2]

        tree = COLLECTION_GAP if isinstance(results[3], Exception) else results[3]
        if isinstance(results[3], Exception):
            logger.warning(f"COLLECTION-GAP category=onboarding reason=exception:{results[3]!r}")
        onboarding = self._check_onboarding(tree)
        if onboarding["missing"]:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                readme = await self.forge.readme(client, ref)
            if isinstance(readme, str):
                # Recorded even when nothing in it counts, so the report can
                # say the README was searched.
                onboarding["readme"] = readme_source(tree)
            if readme:
                self._credit_readme(onboarding, readme)

        growth = self._analyze_contributor_growth(contributors, recent_commits, commits_truncated)

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "contributor_growth": growth,
            "newcomer_issues": newcomer_issues,
            "onboarding": onboarding,
            "overall_score": self._calculate_score(
                growth, newcomer_issues, onboarding, contributors_gap, commits_gap
            ),
        }

    # ------------------------------------------------------------------ fetch

    async def _get_contributors(self, client: httpx.AsyncClient, ref: str) -> tuple:
        """All-time contributors with their total contribution counts.

        Returns (contributors, saw_gap). A gap partway through pagination
        still returns whatever pages were fetched before it, but saw_gap
        tells the caller the list may be incomplete.
        """
        contributors: List[Dict] = []
        saw_gap = False
        for page in range(1, _MAX_CONTRIBUTOR_PAGES + 1):
            batch = await self.forge.contributors(client, ref, per_page=100, page=page)
            if batch is COLLECTION_GAP:
                saw_gap = True
                break
            if not batch:
                break
            contributors.extend(batch)
            if len(batch) < 100:
                break
        return contributors, saw_gap

    async def _get_recent_commit_authors(self, client: httpx.AsyncClient, ref: str) -> tuple:
        """Commit counts per author over the recent window.

        Returns (counts, saw_gap, truncated); truncated means the page cap
        ended the walk before the window did.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=_RECENT_DAYS)).isoformat()
        counts: Dict[str, int] = {}
        saw_gap = truncated = False
        for page in range(1, _MAX_COMMIT_PAGES + 1):
            batch = await self.forge.commits(client, ref, since=since, per_page=100, page=page)
            if batch is COLLECTION_GAP:
                saw_gap = True
                break
            if not batch:
                break
            for commit in batch:
                # Only commits attributable to a contributor-list entry: a
                # commit with no linked account (author_account None) can
                # never appear there, and counting it by display name made
                # every such author read as "beyond the contributor list".
                identity = commit.get("author_account")
                if identity and not is_automation_account(identity):
                    counts[identity] = counts.get(identity, 0) + 1
            if len(batch) < 100:
                break
            if page == _MAX_COMMIT_PAGES:
                truncated = True
        return counts, saw_gap, truncated

    async def _get_newcomer_issues(self, client: httpx.AsyncClient, ref: str) -> Dict[str, Any]:
        """Open and closed counts for each newcomer-friendly label.

        Uses issue search rather than paginating issues, so all labels cost
        two requests and return an exact total instead of a page count.
        """
        queried, source = await self._newcomer_labels(client, ref)

        async def count(state: str) -> tuple:
            total = await self.forge.count_issues(client, ref, state=state, labels=queried)
            if total is None:
                return 0, True
            return total, False

        (open_count, open_gap), (closed_count, closed_gap) = await asyncio.gather(
            count("open"), count("closed"),
        )
        result = {
            "labels_queried": queried,
            "labels_source": source,
            "open": open_count,
            "closed": closed_count,
            "total": open_count + closed_count,
        }
        # Only the open count drives good_first_issue's passing check below;
        # a gap on the closed-state search alone doesn't make an already
        # confirmed nonzero open count untrustworthy.
        if open_gap and open_count == 0:
            result["not_collected"] = True
        return result

    async def _newcomer_labels(self, client: httpx.AsyncClient, ref: str) -> tuple:
        """The repository's own newcomer-style labels, or the common names
        when it has none or its labels can't be read.

        Returns (labels, source); source is "repository", "default" (none of
        its labels match) or "unreadable", so the report can tell a project
        it has no such label only when that was checked.
        """
        names: List[str] = []
        for page in range(1, _MAX_LABEL_PAGES + 1):
            batch = await self.forge.labels(client, ref, page=page, per_page=100)
            if batch is COLLECTION_GAP:
                return list(_NEWCOMER_LABELS), "unreadable"
            names += [l.get("name", "") for l in batch or []]
            if not batch or len(batch) < 100:
                break
        own = [n for n in names if _NEWCOMER_LABEL_PATTERN.search(n) and "," not in n]
        return (own, "repository") if own else (list(_NEWCOMER_LABELS), "default")

    def _candidates(self, label: str) -> List[str]:
        """The literal paths an onboarding resource is matched at (any
        capitalization); the getting-started guide has none, only a regex."""
        return {
            "Contributing guide": _CONTRIBUTING_PATHS,
            "Issue templates": self.forge.platform_paths("issue_templates"),
            "Pull request template":
                _PR_TEMPLATE_PATHS + self.forge.platform_paths("change_request_templates"),
        }.get(label, [])

    def _check_onboarding(self, tree) -> Dict[str, Any]:
        """Which onboarding resources the repository provides, resolved
        against a RepoTree instead of probed one literal path at a time --
        see corsa-center/metrics#49 and METRIC_BLIND_SPOTS.md class F2.
        """
        if tree is COLLECTION_GAP:
            return {
                "found": [], "missing": [], "not_collected": list(_ONBOARDING_LABELS),
                "details": {label: {"not_collected": True} for label in _ONBOARDING_LABELS},
            }

        # match() matches files and directories alike, so a template
        # directory (.github/ISSUE_TEMPLATE, .gitlab/issue_templates) counts.
        paths = {
            "Contributing guide": tree.match(self._candidates("Contributing guide"))
                                  or tree.find_owned(_DEEP_DOC_PATTERNS["contributing_guidelines"]),
            "Issue templates": tree.match(self._candidates("Issue templates")),
            "Pull request template": tree.match(self._candidates("Pull request template")),
            "Getting-started guide": next(iter(tree.find(_GETTING_STARTED_PATTERN)), None),
        }
        found = [label for label in _ONBOARDING_LABELS if paths[label]]
        missing = [label for label in _ONBOARDING_LABELS if not paths[label]]
        # The path is kept so the report can name the file, which the
        # dashboard row (resource names only) doesn't.
        details = {
            label: ({"exists": True, "url": tree.match_url([paths[label]]), "path": paths[label]}
                    if paths[label] else {"exists": False})
            for label in _ONBOARDING_LABELS
        }
        return {"found": found, "missing": missing, "not_collected": [], "details": details}

    @staticmethod
    def _credit_readme(onboarding: Dict[str, Any], text: str) -> None:
        """Count README sections that do the job of a missing contributing
        or getting-started document."""
        covered = {
            "Contributing guide": readme_contributing_section(text) is not None,
            "Getting-started guide": readme_mentions(text, _README_GETTING_STARTED),
        }
        for label, ok in covered.items():
            if ok and label in onboarding["missing"]:
                onboarding["details"][label] = {"exists": True, "source": "README section"}
        onboarding["found"] = [l for l in _ONBOARDING_LABELS if onboarding["details"][l].get("exists")]
        onboarding["missing"] = [l for l in _ONBOARDING_LABELS
                                 if l not in onboarding["found"] and l not in onboarding["not_collected"]]

    # ---------------------------------------------------------------- analyze

    def _analyze_contributor_growth(
        self, contributors: List[Dict], recent_counts: Dict[str, int],
        window_truncated: bool = False,
    ) -> Dict[str, Any]:
        """Derive newcomer, retention and lifecycle figures.

        A contributor is treated as *new* when their all-time contribution count
        is fully accounted for by commits inside the recent window — i.e. they
        have no history before it. This avoids a second pass over the whole
        commit log to find each author's first commit, at the cost of missing
        anyone whose recent commits exceed the pagination cap.

        That only works when both lists are whole. GitHub's contributor list
        links just the first 500 author emails to accounts, so in a large
        project the newest contributors are simply absent from it; and a
        recent-commit walk cut off by the page cap covers only part of the
        year. Either way the figures would read as "no newcomers", so they
        are flagged as not measurable instead.
        """
        if not contributors:
            return {
                "total_contributors": 0,
                "new_contributors": 0,
                "retained_new_contributors": 0,
                "retention_rate": None,
                "lifecycle": {"one_time": 0, "casual": 0, "repeat": 0},
                "contributor_list_truncated": False,
                "unlisted_recent_authors": 0,
                "commit_window_truncated": window_truncated,
            }

        totals = {
            c["identity"]: c.get("commit_count", 0)
            for c in contributors
            if c.get("identity") and not c.get("is_bot") and not is_automation_account(c["identity"])
        }

        unlisted = [login for login in recent_counts if login not in totals]
        list_truncated = len(unlisted) > max(2, len(recent_counts) // 10)

        new_contributors = [
            login
            for login, recent in recent_counts.items()
            if login in totals and totals[login] <= recent
        ]
        retained_min_commits = get_threshold("ecosystem/outreach", "Contributor Retention Analysis", "retained_min_commits")
        retained = [
            login for login in new_contributors
            if recent_counts[login] >= retained_min_commits
        ]
        retention_rate = (
            round(len(retained) / len(new_contributors) * 100, 1)
            if new_contributors
            else None
        )

        casual_max_commits = get_threshold("ecosystem/outreach", "Contributor Lifecycle Mapping", "casual_max_commits")
        lifecycle = {"one_time": 0, "casual": 0, "repeat": 0}
        for count in totals.values():
            if count <= 1:
                lifecycle["one_time"] += 1
            elif count <= casual_max_commits:
                lifecycle["casual"] += 1
            else:
                lifecycle["repeat"] += 1

        return {
            "total_contributors": len(totals),
            "new_contributors": len(new_contributors),
            "retained_new_contributors": len(retained),
            "retention_rate": retention_rate,
            "lifecycle": lifecycle,
            "contributor_list_truncated": list_truncated,
            "unlisted_recent_authors": len(unlisted),
            "commit_window_truncated": window_truncated,
        }

    def _calculate_score(
        self, growth: Dict, newcomer_issues: Dict, onboarding: Dict,
        contributors_gap: bool = False, commits_gap: bool = False,
    ) -> Dict[str, Any]:
        """Score the five collected sub-metrics; three remain uncollected."""
        sub: Dict[str, Dict[str, Any]] = {}

        new_count = growth.get("new_contributors", 0)
        new_passing = new_count > 0
        new_entry: Dict[str, Any] = {
            "label": "New Contributor Tracking",
            "value": f"{new_count} in last {_RECENT_DAYS // 365} year"
                     + ("s" if _RECENT_DAYS // 365 != 1 else ""),
            "passing": new_passing,
        }
        list_truncated = growth.get("contributor_list_truncated", False)
        incomplete = list_truncated or growth.get("commit_window_truncated", False)
        if list_truncated:
            why = (f"not measurable: {growth.get('unlisted_recent_authors', 0)} recent authors "
                   "are beyond the forge's contributor list")
        else:
            why = (f"not measurable: the last {_MAX_COMMIT_PAGES * 100} commits "
                   f"don't reach back {_RECENT_DAYS} days")
        if not new_passing and (contributors_gap or commits_gap):
            new_entry["not_collected"] = True
        elif not new_passing and incomplete:
            new_entry.update(value=why[0].upper() + why[1:], unmeasured=True)
        sub["new_contributor_tracking"] = new_entry

        rate = growth.get("retention_rate")
        retention_passing = rate is not None and rate >= get_threshold("ecosystem/outreach", "Contributor Retention Analysis", "min_retention_rate_pct")
        retention_entry: Dict[str, Any] = {
            "label": "Contributor Retention Analysis",
            "value": f"{rate}% of new contributors returned" if rate is not None
                     else "No new contributors to measure",
            "passing": retention_passing,
        }
        min_new = get_threshold("ecosystem/outreach", "Contributor Retention Analysis", "min_new_contributors")
        if not retention_passing and (contributors_gap or commits_gap):
            retention_entry["not_collected"] = True
        elif incomplete:
            retention_entry.update(value=why[0].upper() + why[1:], unmeasured=True, passing=False)
        elif new_count < min_new:
            # Retention of one or two newcomers says nothing either way.
            retention_entry.update(
                value=f"{new_count} new contributor(s) in the last year; too few to judge retention"
                      if new_count else "No new contributors to measure",
                insufficient_sample=True, passing=False)
        sub["contributor_retention"] = retention_entry

        lifecycle = growth.get("lifecycle", {})
        repeat = lifecycle.get("repeat", 0)
        lifecycle_passing = repeat >= get_threshold("ecosystem/outreach", "Contributor Lifecycle Mapping", "min_repeat_contributors")
        lifecycle_entry: Dict[str, Any] = {
            "label": "Contributor Lifecycle Mapping",
            "value": f"{lifecycle.get('one_time', 0)} one-time / "
                     f"{lifecycle.get('casual', 0)} casual / {repeat} repeat",
            "passing": lifecycle_passing,
        }
        if not lifecycle_passing and contributors_gap:
            lifecycle_entry["not_collected"] = True
        elif list_truncated:
            # The missing tail of the list is exactly the one-time and casual
            # contributors, so the split can't be read from what's there.
            lifecycle_entry.update(
                value=f"Not measurable: {growth.get('unlisted_recent_authors', 0)} recent authors "
                      "are beyond the forge's contributor list",
                unmeasured=True, passing=False)
        sub["contributor_lifecycle"] = lifecycle_entry

        gfi_total = newcomer_issues.get("total", 0)
        gfi_open = newcomer_issues.get("open", 0)
        gfi_passing = gfi_open > 0
        gfi_entry: Dict[str, Any] = {
            "label": "Good First Issue Effectiveness",
            "value": f"{gfi_open} open, {newcomer_issues.get('closed', 0)} closed"
                     if gfi_total else "No newcomer-labelled issues",
            "passing": gfi_passing,
        }
        if not gfi_passing and newcomer_issues.get("not_collected"):
            gfi_entry["not_collected"] = True
        gfi_entry["evidence"] = self._newcomer_label_evidence(newcomer_issues)
        sub["good_first_issue"] = gfi_entry

        found = onboarding.get("found", [])
        onboarding_passing = len(found) >= get_threshold("ecosystem/outreach", "Onboarding Infrastructure Assessment")
        onboarding_entry: Dict[str, Any] = {
            "label": "Onboarding Infrastructure Assessment",
            "value": f"{len(found)}/{len(_ONBOARDING_LABELS)} resources",
            "detail": ", ".join(found) if found else None,
            "passing": onboarding_passing,
        }
        if not onboarding_passing and onboarding.get("not_collected"):
            onboarding_entry["not_collected"] = True
        onboarding_entry["evidence"] = self._onboarding_evidence(onboarding)
        sub["onboarding_infrastructure"] = onboarding_entry

        for key, label in [
            ("contribution_type_diversity", "Contribution Type Diversity"),
            ("external_event_participation", "External Event Participation"),
            ("training_material_integration", "Training Material Integration"),
        ]:
            sub[key] = {"label": label, "value": None, "passing": False,
                        "not_collected": True, "not_implemented": True}

        scorable = {k: v for k, v in sub.items()
                    if not (v.get("not_collected") or v.get("unmeasured") or v.get("insufficient_sample"))}
        score = sum(1 for s in scorable.values() if s.get("passing"))
        max_score = len(scorable)
        if not max_score:
            return {
                "score": None, "max_score": 0, "percentage": None,
                "status": "not_collected", "sub_scores": sub,
            }
        return {
            "score": score,
            "max_score": max_score,
            "percentage": round(score / max_score * 100, 2),
            "sub_scores": sub,
        }

    @staticmethod
    def _newcomer_label_evidence(issues: Dict[str, Any]) -> Dict[str, Any]:
        """Which labels the newcomer-issue counts used, and whether they
        were the repository's own, for the report."""
        source = issues.get("labels_source")
        if issues.get("not_collected") or not source:
            return {}
        labels = issues.get("labels_queried", [])
        if source == "repository":
            return {"found": [{"text": "Newcomer labels in the repository: " + ", ".join(labels)}]}
        evidence: Dict[str, Any] = {"searched": [{
            "text": "Issues counted with the common newcomer labels instead"
                    if source == "default" else
                    "Issues counted with the common newcomer labels (the repository's "
                    "own labels couldn't be read)",
            "paths": [{"path": label} for label in labels],
        }]}
        if source == "default":
            evidence["missing"] = [{"text": "a newcomer label among the repository's own labels "
                                            "(such as good first issue, beginner, starter or "
                                            "easy, in any spelling)"}]
        return evidence

    def _onboarding_evidence(self, onboarding: Dict[str, Any]) -> Dict[str, Any]:
        """Each onboarding resource's file, or where it was looked for.

        Resources whose lookup gapped are in neither "found" nor "missing",
        so nothing is claimed for them.
        """
        details = onboarding.get("details", {})
        readme = onboarding.get("readme")
        found, missing, searched = [], [], []
        for label in _ONBOARDING_LABELS:
            info = details.get(label, {})
            if info.get("exists"):
                if info.get("source") == "README section" and readme:
                    found.append({"text": f"{label} as a README section", **readme})
                elif info.get("path"):
                    found.append({"text": label, "path": info["path"], "url": info.get("url")})
                continue
            if label not in onboarding.get("missing", []):
                continue
            missing.append({"text": label})
            # Matching is case-insensitive, so spellings differing only in
            # case are one place.
            unique: Dict[str, str] = {}
            for path in self._candidates(label):
                unique.setdefault(path.lower(), path)
            places = list(unique.values()) + _SEARCH_DESCRIPTIONS.get(label, [])
            if readme and label in _README_SECTIONS:
                places.append(f"{_README_SECTIONS[label]} in {readme['path']}")
            searched.append({"text": f"{label} looked for (paths in any capitalization)",
                             "paths": [{"path": p} for p in places]})
        return {"found": found, "missing": missing, "searched": searched}

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "contributor_growth": {},
            "newcomer_issues": {},
            "onboarding": {"found": [], "missing": [], "not_collected": [], "details": {}},
            "overall_score": {"score": 0, "max_score": 5, "percentage": 0, "sub_scores": {}},
        }
