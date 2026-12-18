"""
Active Maintenance Metrics Collector (CASS Report Section 4.2.3)

Measures project activity levels, maintenance status, and indicators
of project abandonment or transition to maintenance-only mode.

Key metrics:
- Commit activity pattern (frequency, recency, gaps)
- Release pattern (frequency, recency, versioning)
- Maintenance mode indicators (archived, seeking maintainer)
- Contributor concentration (bus factor risk)
"""

import asyncio
import httpx
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, List

from collectors.common import (
    RetryingTransport, get_threshold, is_outside_author, maintainer_identities, readme_channels,
)
from forge.base import is_automation_account, is_release_name
from forge.interface import Forge

logger = logging.getLogger(__name__)


# Pages (100 issues or pull requests each) read while counting community use
# of the tracker.
_COMMUNITY_ISSUE_PAGES = 5
# Pages of 100 releases read while they still reach into the past year.
_MAX_RELEASE_PAGES = 5
# Commits read from a non-default branch to rebuild its weekly activity.
_BRANCH_COMMIT_LIMIT = 1000
# Another branch is measured instead of the default one when it has more
# than this many times the default branch's commits over the year, so a
# gitflow project's develop is measured but a feature branch cut from the
# default branch isn't.
_BRANCH_ACTIVITY_FACTOR = 2


def maintenance_warnings(indicators: Dict[str, Any]) -> List[str]:
    """Signs a project is archived, winding down or untouched: the archive
    flag, maintenance keywords in its description, and a year without a
    push to any branch. One list, so 4.2.3's Maintenance Mode Indicator
    Detection and 4.2.10's Maintenance Mode Detection give the same verdict
    on the same evidence."""
    warnings = []
    if indicators.get("archived"):
        warnings.append("repository archived")
    warnings.extend(indicators.get("maintenance_signals") or [])
    days = indicators.get("days_since_last_push")
    if days is not None and days > get_threshold(
            "ecosystem/project_longevity", "Maintenance Mode Detection", "max_days_since_push"):
        warnings.append(f"no push in {days} days")
    return warnings


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _release_date(release: Dict[str, Any]) -> Optional[datetime]:
    """When a version came out. GitHub's release `created_at` is the date of
    the tagged commit, so for a release object published years after its
    tag (upcxx and gasnet back-filled their whole history in 2026) the
    earlier of the two dates is the real one."""
    dates = [d for d in (_parse_date(release.get("published_at")),
                         _parse_date(release.get("created_at"))) if d]
    return min(dates) if dates else None


def _is_real_release(release: Dict[str, Any]) -> bool:
    """Not a draft, a pre-release, a dated snapshot or a post-release alias."""
    return not (release.get("draft") or release.get("prerelease")
                or release.get("upcoming_release")
                or not is_release_name(release.get("tag_name") or ""))

# The pass/fail thresholds for this collector's data (departure rate,
# channel count, release cadence, etc.) live in config/thresholds.yaml under
# ecosystem/active_maintenance and are applied in the dashboard formatter (formatters/dashboard/),
# not here -- this collector only gathers the underlying numbers.


class ActiveMaintenanceCollector:
    """Collects active maintenance metrics from a project's code-hosting forge."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        """Collect active maintenance metrics for a package."""
        repo_name = package.get("name", "Unknown")
        repo_url = package.get("repo_url", "")

        logger.info(f"Collecting active maintenance metrics for {repo_name}")

        ref = self.forge.extract_ref(repo_url)
        if not ref:
            logger.error(f"Could not extract a repo reference from {repo_url}")
            return self._empty_result(repo_name)

        # Companion repositories a project's work also lives in (declared in
        # its metrics_data catalog entry), so moving part of a project to
        # another repository isn't read as its contributors abandoning it.
        # They are assumed to be on the same forge as the main repository.
        related = [r for r in package.get("related_repositories") or []
                   if isinstance(r, str) and r.count("/") >= 1]

        async with httpx.AsyncClient(timeout=60.0, transport=RetryingTransport()) as client:
            # Collect all data concurrently
            (
                repo_info,
                commit_activity,
                releases,
                contributors,
                first_commit_date,
                contributor_stats,
                readme_text,
                wiki_has_content,
            ) = await asyncio.gather(
                self._get_repo_info(client, ref),
                self._get_commit_activity(client, ref),
                self._get_releases(client, ref),
                self._get_contributors(client, ref),
                self.forge.first_commit_date(client, ref),
                self.forge.contributor_weekly_stats(client, ref),
                self._get_readme(client, ref),
                self.forge.wiki_has_content(client, ref),
                return_exceptions=True,
            )
            if isinstance(commit_activity, Exception):
                logger.error(f"Commit activity fetch failed: {commit_activity}")
                commit_activity = {}
            # The tracker's outside users are judged against the main
            # committers, and a busier non-default branch replaces the
            # default branch's activity, so these follow the first round.
            community_issues, commit_analysis, *extra = await asyncio.gather(
                self._count_community_issues(
                    client, ref,
                    maintainer_identities(contributors if isinstance(contributors, list) else [])),
                self._measure_most_active_branch(client, ref, self._analyze_commits(commit_activity)),
                *[self.forge.contributor_weekly_stats(client, r) for r in related],
                return_exceptions=True,
            )
            if isinstance(community_issues, Exception):
                community_issues = None
            if isinstance(commit_analysis, Exception):
                logger.warning(f"Branch activity check failed for {ref}: {commit_analysis!r}")
                commit_analysis = self._analyze_commits(commit_activity)

        # Handle exceptions
        if isinstance(repo_info, Exception):
            logger.error(f"Repo info fetch failed: {repo_info}")
            repo_info = {}
        if isinstance(releases, Exception):
            logger.error(f"Releases fetch failed: {releases}")
            releases = []
        if isinstance(contributors, Exception):
            logger.error(f"Contributors fetch failed: {contributors}")
            contributors = []
        if isinstance(first_commit_date, Exception):
            logger.error(f"First commit fetch failed: {first_commit_date}")
            first_commit_date = None
        if isinstance(contributor_stats, Exception):
            logger.error(f"Contributor stats fetch failed: {contributor_stats}")
            contributor_stats = []
        if isinstance(readme_text, Exception):
            logger.error(f"README fetch failed: {readme_text}")
            readme_text = ""
        if isinstance(wiki_has_content, Exception):
            wiki_has_content = False

        # Analyze
        maintenance_indicators = self._analyze_maintenance_indicators(repo_info, first_commit_date)
        release_analysis = self._analyze_releases(releases)
        contributor_analysis = self._analyze_contributors(contributors)
        if related:
            contributor_stats = self._merge_contributor_stats(
                [contributor_stats] + [e for e in extra if isinstance(e, list)])
        abandonment = self._analyze_abandonment(contributor_stats)
        if related:
            abandonment["repositories"] = [ref] + related
        channels = self._analyze_channels(repo_info, readme_text, wiki_has_content, community_issues,
                                          ref=ref, name=repo_name)

        # Calculate score
        score = self._calculate_score(
            maintenance_indicators, commit_analysis, release_analysis, contributor_analysis
        )

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "maintenance_indicators": maintenance_indicators,
            "commit_activity": commit_analysis,
            "release_activity": release_analysis,
            "contributor_activity": contributor_analysis,
            "abandonment": abandonment,
            "channels": channels,
            "score": score,
        }

    async def _count_community_issues(
        self, client: httpx.AsyncClient, ref: str, maintainers: Optional[set] = None,
    ) -> Optional[int]:
        """How many issues and pull requests opened in the last 365 days came
        from outside the maintainer group (see is_outside_author), counted
        until the threshold is reached. None on failure.

        The same outsider test and the same kinds of item as 4.2.4's
        Community Participation Assessment, so a tracker that section shows
        the community using isn't called unused here (superlu: 4 outside
        issues and 19 outside pull requests in a year).

        Issues come from forge.recent_issues() rather than issues(), which
        on GitHub also returns pull requests -- on a busy repository the
        newest 100 items are mostly PRs. Pages past the newest 100 (up to
        _COMMUNITY_ISSUE_PAGES): a project whose maintainers file their own
        tickets can bury its community issues -- AMReX's newest 100 were 98
        maintainer-filed, while the full year held 51 from outside.
        """
        maintainers = maintainers or set()
        since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d")
        enough = get_threshold(
            "ecosystem/active_maintenance", "Multi-Channel Communication Activity", "min_community_issues")
        outside = 0
        try:
            for page in range(1, _COMMUNITY_ISSUE_PAGES + 1):
                items = await self.forge.recent_issues(client, ref, since, page=page)
                if items is None:
                    # A later page failing still leaves a real lower bound.
                    if page == 1:
                        return None
                    break
                if any("is_outsider" in i and i["is_outsider"] is None for i in items):
                    # Membership unreadable (GitLab without a token): who is
                    # an outsider is unknown, not "everyone".
                    return None
                outside += sum(1 for i in items if is_outside_author(i, maintainers))
                if outside >= enough or len(items) < 100:
                    break
            for page in range(1, _COMMUNITY_ISSUE_PAGES + 1):
                if outside >= enough:
                    break
                prs = await self.forge.pull_requests(
                    client, ref, state="all", per_page=100, page=page, sort="created", direction="desc")
                if not isinstance(prs, list):
                    break
                recent = [p for p in prs if (p.get("created_at") or "") >= since]
                if any("is_outsider" in p and p["is_outsider"] is None for p in recent):
                    return None
                outside += sum(1 for p in recent if is_outside_author(p, maintainers))
                if len(recent) < len(prs) or len(prs) < 100:
                    break
        except Exception as e:
            logger.debug(f"Could not count community issues for {ref}: {e}")
            return outside or None
        return outside

    async def _get_readme(self, client: httpx.AsyncClient, ref: str) -> str:
        """README text, used to find community channels linked from it."""
        text = await self.forge.readme(client, ref)
        return text or ""

    @staticmethod
    def _merge_contributor_stats(stat_lists: List[List[Dict]]) -> List[Dict]:
        """Combine /stats/contributors results from several repositories into
        one per-contributor weekly series over the union of their weeks."""
        weeks: set = set()
        by_login: Dict[str, Dict[int, int]] = {}
        for stats in stat_lists:
            for entry in stats or []:
                login = ((entry.get("author") or {}).get("login") or "").lower()
                if not login:
                    continue
                series = by_login.setdefault(login, {})
                for w in entry.get("weeks") or []:
                    weeks.add(w.get("w"))
                    series[w.get("w")] = series.get(w.get("w"), 0) + w.get("c", 0)
        ordered = sorted(w for w in weeks if w is not None)
        return [{"author": {"login": login},
                 "weeks": [{"w": w, "c": series.get(w, 0)} for w in ordered]}
                for login, series in by_login.items()]

    def _analyze_abandonment(self, stats: List[Dict]) -> Dict:
        """Contributors who were active last year but have since gone quiet.

        Compares the two most recent 52-week windows per contributor. Someone
        who committed in the earlier window and not the later one has stopped;
        a high share of those is the abandonment signal the report asks for.
        """
        if not stats:
            # The statistics weren't returned (GitHub computes them on
            # demand) -- not the same as a project too young to judge.
            return {"measurable": False, "previously_active": 0,
                    "departed": 0, "departure_rate": None, "reason": "unavailable"}

        previously_active, departed = 0, 0
        for contributor in stats:
            if is_automation_account((contributor.get("author") or {}).get("login")):
                continue
            weeks = contributor.get("weeks") or []
            if len(weeks) < 104:
                continue
            prior = sum(w.get("c", 0) for w in weeks[-104:-52])
            recent = sum(w.get("c", 0) for w in weeks[-52:])
            if prior > 0:
                previously_active += 1
                if recent == 0:
                    departed += 1

        if previously_active == 0:
            return {"measurable": False, "previously_active": 0,
                    "departed": 0, "departure_rate": None, "reason": "short_history"}

        return {
            "measurable": True,
            "previously_active": previously_active,
            "departed": departed,
            "departure_rate": round(departed / previously_active, 3),
        }

    def _analyze_channels(
        self, repo_info: Dict, readme: str,
        wiki_has_content: bool = False, community_issues: Optional[int] = None,
        ref: str = "", name: Optional[str] = None,
    ) -> Dict:
        """Community channels the project runs. The issue tracker counts only
        when people outside the maintainer group actually use it -- every
        repository has one, so its mere presence says nothing. A README
        link counts only when it is the project's own (see readme_channels)."""
        found = []
        platform = self.forge.display_name
        if repo_info.get("has_discussions"):
            found.append(f"{platform} Discussions")
        if repo_info.get("has_wiki") and wiki_has_content:
            found.append("Wiki")
        min_issues = get_threshold(
            "ecosystem/active_maintenance", "Multi-Channel Communication Activity", "min_community_issues")
        if (repo_info.get("has_issues", True) and community_issues is not None
                and community_issues >= min_issues):
            found.append(f"{platform} Issues")

        found += list(readme_channels(readme, ref, name)) if readme else []
        return {"found": found, "count": len(found), "community_issues_last_year": community_issues}

    async def _get_repo_info(self, client: httpx.AsyncClient, ref: str) -> Dict:
        """Get basic repository info (archived status, description, pushed_at)."""
        data = await self.forge.repo_info(client, ref)
        return data if data else {}

    async def _get_commit_activity(self, client: httpx.AsyncClient, ref: str) -> Dict:
        """Get commit activity stats: 52-week participation plus the most recent commit."""
        participation = await self.forge.commit_participation(client, ref)
        commits = await self.forge.commits(client, ref, per_page=1)
        last_commit = commits[0] if commits else {}
        return {"participation": participation, "last_commit": last_commit}

    async def _measure_most_active_branch(
        self, client: httpx.AsyncClient, ref: str, analysis: Dict,
    ) -> Dict:
        """The commit analysis of the repository's most active branch, when
        that isn't the default one. libensemble's default branch only takes
        releases while develop had 764 commits in the year; torchbraid's
        work went to a feature branch. Measured on the default branch alone
        both read as declining or inactive."""
        since_dt = datetime.now(timezone.utc) - timedelta(weeks=52)
        since = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        info = await self.forge.branch_activity(client, ref, since)
        if not isinstance(info, dict):
            return analysis
        default = info.get("default_branch")
        analysis["default_branch"] = default
        base = analysis.get("total_commits_52w", 0)
        others = [b for b in info.get("branches") or [] if b.get("name") != default]
        best = max(others, key=lambda b: b.get("commits_since", 0), default=None)
        if not best or best.get("commits_since", 0) <= _BRANCH_ACTIVITY_FACTOR * base:
            return analysis
        dates = await self.forge.branch_commit_dates(
            client, ref, best["name"], since, limit=_BRANCH_COMMIT_LIMIT)
        parsed = [d for d in (_parse_date(x) for x in dates or []) if d] if isinstance(dates, list) else []
        if not parsed:
            return analysis
        now = datetime.now(timezone.utc)
        weeks = [0] * 52
        for d in parsed:
            back = (now - d).days // 7
            if 0 <= back < 52:
                weeks[51 - back] += 1
        last = max(parsed)
        measured = self._analyze_commits({
            "participation": {"all": weeks},
            "last_commit": {"committer_date": last.isoformat()},
        })
        # The history count is exact; the weekly series stops at the limit.
        measured["total_commits_52w"] = max(best.get("commits_since", 0), sum(weeks))
        measured.update(branch=best["name"], default_branch=default,
                        default_branch_commits_52w=base)
        return measured

    async def _get_releases(self, client: httpx.AsyncClient, ref: str) -> List[Dict]:
        """Real releases, newest first, each with its `release_date` (see
        _release_date): release objects plus version tags that have no
        release object, since many projects publish versions only as tags.

        Release objects are read until they reach back a year, so a project
        releasing often isn't cut off at one page. Drafts, pre-releases,
        dated snapshots and post-release aliases are dropped: they made
        mpich's 11 releases a year 3, and dakota's daily snapshots 51.
        """
        year_ago = datetime.now(timezone.utc) - timedelta(days=365)
        releases: List[Dict] = []
        for page in range(1, _MAX_RELEASE_PAGES + 1):
            batch = await self.forge.releases(client, ref, per_page=100, page=page)
            if not isinstance(batch, list) or not batch:
                break
            releases += batch
            dates = [d for d in (_release_date(r) for r in batch) if d]
            if len(batch) < 100 or not dates or min(dates) < year_ago:
                break
        named = {r.get("tag_name") for r in releases}
        real = [dict(r) for r in releases if _is_real_release(r)]
        real += [dict(t) for t in await self.forge.version_tags(client, ref)
                 if t["tag_name"] not in named and _is_real_release(t)]
        for r in real:
            date = _release_date(r)
            r["release_date"] = date.isoformat() if date else None
        return sorted(real, key=lambda r: _release_date(r) or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)

    async def _get_contributors(self, client: httpx.AsyncClient, ref: str) -> List[Dict]:
        """Get contributors, paginated, including commit authors not linked
        to an account (see Forge.contributors_with_anonymous).

        Bounded to 5 pages (500 contributors) to cap worst-case API calls —
        far more than the portfolio's projects have, but avoids unbounded
        pagination for an unusually large repository.
        """
        contributors: List[Dict] = []
        max_pages = 5
        for page in range(1, max_pages + 1):
            batch = await self.forge.contributors_with_anonymous(client, ref, per_page=100, page=page)
            if not batch:
                break
            contributors.extend(batch)
            if len(batch) < 100:
                break
        return contributors

    def _analyze_maintenance_indicators(
        self, repo_info: Dict, first_commit_date: Optional[str] = None
    ) -> Dict:
        """Check for maintenance mode indicators."""
        archived = repo_info.get("archived", False)
        description = (repo_info.get("description") or "").lower()
        pushed_at = repo_info.get("pushed_at")
        created_at = repo_info.get("created_at")

        # Check description for maintenance signals
        maintenance_keywords = [
            "unmaintained", "archived", "deprecated", "no longer maintained",
            "seeking maintainer", "looking for maintainer", "maintenance mode",
            "end of life", "eol", "abandoned",
        ]
        maintenance_signals = [kw for kw in maintenance_keywords if kw in description]

        # Days since last push
        days_since_push = None
        if pushed_at:
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            days_since_push = (datetime.now(timezone.utc) - pushed_dt).days

        # Two different ages, deliberately reported separately.
        #
        #   repo_age_years    — since the GitHub repository was created. Understates
        #                       projects that migrated from another VCS: HDF5's repo
        #                       dates to 2020, the software to the 1990s.
        #   history_age_years — since the oldest commit. Captures imported history,
        #                       but a repo created empty can have its first commit
        #                       land *after* creation (zfp, by a day), and a
        #                       history rewrite resets it.
        #
        # project_age_years takes the longer of the two as the best available
        # estimate, and both source dates are kept so the figure can be checked.
        now = datetime.now(timezone.utc)

        def _years_since(date_str: Optional[str]) -> Optional[float]:
            if not date_str:
                return None
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            return round((now - dt).days / 365.25, 1)

        repo_age_years = _years_since(created_at)
        history_age_years = _years_since(first_commit_date)
        known_ages = [a for a in (repo_age_years, history_age_years) if a is not None]
        project_age_years = max(known_ages) if known_ages else None

        return {
            "archived": archived,
            "maintenance_signals": maintenance_signals,
            "days_since_last_push": days_since_push,
            "created_at": created_at,
            "first_commit_date": first_commit_date,
            "repo_age_years": repo_age_years,
            "history_age_years": history_age_years,
            "project_age_years": project_age_years,
        }

    def _analyze_commits(self, commit_data: Dict) -> Dict:
        """Analyze commit activity patterns."""
        participation = commit_data.get("participation", {})
        last_commit = commit_data.get("last_commit", {})

        # Weekly commit counts for last 52 weeks
        all_weeks = participation.get("all", [])

        if not all_weeks:
            return {
                "total_commits_52w": 0,
                "avg_commits_per_week": 0.0,
                "active_weeks_52w": 0,
                "last_commit_date": None,
                "days_since_last_commit": None,
                "recent_trend": "unknown",
            }

        total_52w = sum(all_weeks)
        active_weeks = sum(1 for w in all_weeks if w > 0)
        # GitLab pages commits to build these counts; if paging stopped short
        # of the year, they are lower bounds and the report says so.
        truncated = bool(participation.get("truncated"))
        avg_per_week = total_52w / len(all_weeks) if all_weeks else 0

        # Trend: compare last 13 weeks vs previous 13 weeks
        if len(all_weeks) >= 26:
            recent_13 = sum(all_weeks[-13:])
            prev_13 = sum(all_weeks[-26:-13])
            if prev_13 > 0:
                trend_ratio = recent_13 / prev_13
                if trend_ratio > 1.2:
                    trend = "increasing"
                elif trend_ratio < 0.5:
                    trend = "declining"
                else:
                    trend = "stable"
            elif recent_13 > 0:
                trend = "increasing"
            else:
                trend = "inactive"
        else:
            trend = "unknown"

        # Last commit date
        last_date = None
        days_since = None
        if last_commit.get("committer_date"):
            last_date = last_commit["committer_date"]
            last_dt = datetime.fromisoformat(last_date.replace("Z", "+00:00"))
            days_since = (datetime.now(timezone.utc) - last_dt).days

        return {
            "total_commits_52w": total_52w,
            "avg_commits_per_week": round(avg_per_week, 1),
            "active_weeks_52w": active_weeks,
            "last_commit_date": last_date,
            "days_since_last_commit": days_since,
            "recent_trend": trend,
            **({"truncated": True} if truncated else {}),
        }

    def _analyze_releases(self, releases: List[Dict]) -> Dict:
        """Analyze release patterns over real releases (see _get_releases),
        dated by when each version came out (see _release_date)."""
        if not releases:
            return {
                "total_releases": 0,
                "latest_release": None,
                "days_since_latest_release": None,
                "releases_last_year": 0,
                "uses_semver": False,
            }

        latest = releases[0]
        latest_dt = _parse_date(latest.get("release_date")) or _release_date(latest)
        latest_date = latest_dt.isoformat() if latest_dt else None
        days_since_latest = (datetime.now(timezone.utc) - latest_dt).days if latest_dt else None

        # Count releases in last year
        one_year_ago = datetime.now(timezone.utc) - timedelta(days=365)
        releases_last_year = 0
        for r in releases:
            pub_dt = _parse_date(r.get("release_date")) or _release_date(r)
            if pub_dt and pub_dt >= one_year_ago:
                releases_last_year += 1

        # Check semver pattern
        semver_pattern = re.compile(r"v?\d+\.\d+(\.\d+)?")
        uses_semver = any(
            semver_pattern.match(r.get("tag_name", "")) for r in releases[:5]
        )

        return {
            "total_releases": len(releases),
            "latest_release": latest.get("tag_name"),
            "latest_release_date": latest_date,
            "days_since_latest_release": days_since_latest,
            "releases_last_year": releases_last_year,
            "uses_semver": uses_semver,
        }

    def _analyze_contributors(self, contributors: List[Dict]) -> Dict:
        """Analyze contributor concentration (bus factor) among people:
        bots and AI assistants credited as authors are left out, and commit
        authors without a linked account are counted, grouped by email."""
        raw_contributors = contributors
        bots = 0
        people: Dict[str, int] = {}
        for c in contributors or []:
            key = c.get("identity") or c.get("email") or c.get("name")
            if not key:
                continue
            if c.get("is_bot") or is_automation_account(c.get("identity") or c.get("name")):
                bots += 1
                continue
            key = key.lower()
            people[key] = people.get(key, 0) + c.get("commit_count", 0)
        anonymous = sum(1 for c in contributors or [] if c.get("anonymous"))
        contributors = [{"commit_count": n} for n in people.values()]
        result = self._bus_factor(contributors)
        result.update(automation_accounts_excluded=bots, unlinked_authors=anonymous)
        # A forge that tallies only its newest N commits (GitLab: 2,000) gives
        # a recent window, not the history; label it once the window is full.
        # Bot commits are part of that window too, so they count toward it.
        window = getattr(self.forge, "CONTRIBUTOR_COMMIT_WINDOW", None)
        tallied = sum(c.get("commit_count", 0) for c in raw_contributors or [])
        if isinstance(window, int) and tallied >= window:
            result["commit_window"] = window
        return result

    @staticmethod
    def _bus_factor(contributors: List[Dict]) -> Dict:
        if not contributors:
            return {
                "total_contributors": 0,
                "top_contributor_pct": 0,
                "bus_factor": 0,
            }

        total_contribs = sum(c.get("commit_count", 0) for c in contributors)
        if total_contribs == 0:
            return {
                "total_contributors": len(contributors),
                "top_contributor_pct": 0,
                "bus_factor": 0,
            }

        # Bus factor: minimum contributors needed for >50% of commits
        sorted_contribs = sorted(
            contributors, key=lambda c: c.get("commit_count", 0), reverse=True
        )
        cumulative = 0
        bus_factor = 0
        for c in sorted_contribs:
            cumulative += c.get("commit_count", 0)
            bus_factor += 1
            if cumulative > total_contribs * 0.5:
                break

        top_pct = round(
            sorted_contribs[0].get("commit_count", 0) / total_contribs * 100, 1
        )

        return {
            "total_contributors": len(contributors),
            "top_contributor_pct": top_pct,
            "bus_factor": bus_factor,
        }

    def _calculate_score(
        self, indicators: Dict, commits: Dict, releases: Dict, contributors: Dict
    ) -> Dict:
        """Calculate active maintenance score."""
        score = 0
        max_score = 5
        details = []

        # 1. Not archived, no maintenance signals, pushed to within a year
        warnings = maintenance_warnings(indicators)
        if not warnings:
            score += 1
            details.append("No maintenance-mode warnings: \u2713")
        else:
            details.append(f"Maintenance-mode warnings ({', '.join(warnings)}): \u2717")

        # 2. Recent commit activity (within 90 days)
        days = commits.get("days_since_last_commit")
        if days is not None and days <= 90:
            score += 1
            details.append(f"Recent commits ({days} days ago): \u2713")
        elif days is not None:
            details.append(f"Last commit {days} days ago: \u2717")
        else:
            details.append("Commit activity: unknown")

        # 3. Sustained activity (>= 26 active weeks in last year)
        active_weeks = commits.get("active_weeks_52w", 0)
        if active_weeks >= 26:
            score += 1
            details.append(f"Sustained activity ({active_weeks}/52 active weeks): \u2713")
        else:
            details.append(f"Activity level ({active_weeks}/52 active weeks): \u2717")

        # 4. Release activity (at least 1 release in last year)
        releases_ly = releases.get("releases_last_year", 0)
        if releases_ly >= 1:
            score += 1
            details.append(f"Recent releases ({releases_ly} in last year): \u2713")
        else:
            details.append("No releases in last year: \u2717")

        # 5. Bus factor >= 3 (not overly dependent on one person)
        bus = contributors.get("bus_factor", 0)
        if bus >= 3:
            score += 1
            details.append(f"Healthy bus factor ({bus} contributors for 50% of work): \u2713")
        else:
            details.append(f"Bus factor risk ({bus} contributor(s) for 50% of work): \u2717")

        return {
            "score": score,
            "max_score": max_score,
            "percentage": round((score / max_score) * 100, 2),
            "details": details,
        }

    def _empty_result(self, repo_name: str) -> Dict:
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "maintenance_indicators": {},
            "commit_activity": {},
            "release_activity": {},
            "contributor_activity": {},
            "score": {"score": 0, "max_score": 5, "percentage": 0, "details": []},
        }
