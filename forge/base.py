"""Platform-agnostic HTTP plumbing shared by every forge (GitHub, GitLab, ...).

Nothing in this module knows which code-hosting platform it's talking to --
that's the whole point. `RetryingTransport`'s retry policy and the
COLLECTION_GAP sentinel apply the same way regardless of which forge module
built the request.
"""

import asyncio
import re
import httpx
import logging
from typing import Dict, Optional

from collectors.rate_limit import MAX_RATE_LIMIT_WAIT, rate_limit_wait

logger = logging.getLogger(__name__)

# Normalized repository info, or None (confirmed absent) / COLLECTION_GAP.
# The dict below is the canonical key list -- keys are stable across forges,
# and each forge's repo_info() fills in from these defaults rather than
# restating them, so a new key only has to be added here. `license` is
# {spdx_id, name, key} or None. `owner_is_organization` is True when the
# repository belongs to an organization (GitHub) or a group (GitLab), False
# for a personal account, None when the forge didn't say. `has_discussions` is GitHub-only --
# GitLabForge always returns False for it, a real answer (GitLab has no
# Discussions feature), not a gap.
_DEFAULT_REPO_INFO = {
    "stars": 0,
    "forks": 0,
    "watchers": 0,
    "open_issues": 0,
    "description": None,
    "homepage": None,
    "has_wiki": False,
    "has_pages": False,
    "has_discussions": False,
    "archived": False,
    "disabled": False,
    "language": None,
    "size_kb": 0,
    "created_at": None,
    "updated_at": None,
    "pushed_at": None,
    "default_branch": "HEAD",
    "license": None,
    "topics": [],
    "owner_avatar_url": None,
    "parent": None,
    "owner_is_organization": None,
}

def get_default_repo_info() -> Dict:
    return {**_DEFAULT_REPO_INFO}


# The subset of _DEFAULT_REPO_INFO describing the repository itself rather
# than a metric. The orchestrator copies these onto the package so they
# reach the dashboard; the remaining keys are scored by collectors instead.
#
# Split by whether a falsy value carries information. For
# NULLABLE_METADATA_KEYS it doesn't -- None or "" means the repo has no
# such field, which reads the same as never having looked, and
# default_branch falls back to a placeholder "HEAD" -- so a falsy value is
# skipped and any curated catalog value survives. For
# DEFINITE_METADATA_KEYS False/0 are real answers worth recording ("not
# archived", "empty repo"), so only None is skipped.
NULLABLE_METADATA_KEYS = (
    "description",
    "homepage",
    "language",
    "created_at",
    "updated_at",
    "pushed_at",
    "default_branch",
    "license",
    "owner_avatar_url",
    "parent",
)
DEFINITE_METADATA_KEYS = ("archived", "disabled", "size_kb", "topics", "stars", "forks")

# Statuses worth retrying. 429/5xx are unambiguous; 403 is GitHub's shared
# code for both a real permission error and its *secondary* (abuse-detection)
# rate limit, so it needs the extra check below before retrying.
_RETRYABLE_STATUSES = {403, 429, 500, 502, 503}
_RETRY_ATTEMPTS = 2


class _CollectionGap:
    """Sentinel: this fetch did not succeed, and it was NOT a confirmed 404.

    A genuine "this resource doesn't exist" (trustworthy) and "we couldn't
    tell" (a rate limit, a network error, a non-retried failure, or a
    capability the platform doesn't expose) must never read identically to
    a caller -- that's how Kokkos's CHAOSS score once reached the dashboard
    as a confident "0.0/100 (critical)" instead of "we don't know." Per CASS
    §3.5, only a confirmed negative should ever render as a negative result;
    anything else should render as not collected.

    Deliberately falsy (`bool(COLLECTION_GAP) is False`), so every existing
    `if not data:` / `if data:` check keeps working exactly as before with
    zero changes -- this is opt-in. A caller that wants to report the
    distinction checks `is COLLECTION_GAP` explicitly and sets
    not_collected=True instead of a confident False/0.
    """

    def __repr__(self) -> str:
        return "<COLLECTION_GAP>"

    def __bool__(self) -> bool:
        return False


COLLECTION_GAP = _CollectionGap()

# Every collector builds its own httpx client, so this has to be module-level
# (not per-instance) to actually coalesce requests issued by different
# collector objects for the same package. One process per orchestrator run;
# successes stay for the run (at most ~1 entry per tracked package), failures
# are dropped so the next collector asks again (see _deduped).
_repo_info_cache: Dict[str, "asyncio.Future[httpx.Response]"] = {}

# The bare repo-info endpoint, no query string -- confirmed independently
# re-fetched for the same package by at least 5 collectors, each treating it
# as if no one else wanted the same thing. Deliberately narrow: only this
# exact shape is cached, not e.g. issues/PRs/releases listings, whose
# results legitimately vary by query params and where staleness risk is
# less obviously nil. GitHub's repo-info shape today; GitLab's
# `/projects/{id}` (no further path segments) matches too once GitLabForge
# starts issuing requests through this transport.
_REPO_INFO_URL_RE = re.compile(
    r"^https://api\.github\.com/repos/[^/]+/[^/]+$"
    r"|^https://[^/]+/api/v4/projects/[^/]+$"
)


def _clear_repo_info_cache() -> None:
    """Test-only: module-level cache state must not leak between tests."""
    _repo_info_cache.clear()


class RetryingTransport(httpx.AsyncBaseTransport):
    """A single, shared retry policy for every forge's httpx client.

    Wraps the default transport so 403/429/5xx get retried with
    Retry-After-aware backoff, transparently to whatever code issued the
    request -- no caller needs its own retry loop or even to know this
    exists. This replaced three independent, slightly different hand-rolled
    retry loops after the same bug -- a GitHub secondary rate limit during
    this pipeline's concurrent per-package collection silently read as "no
    data" instead of being retried -- turned up in three places.

    A plain permission 403 (private repo, bad token) is NOT retried: only a
    403 carrying a Retry-After header, or an exhausted quota's
    x-ratelimit-reset (see collectors.rate_limit.rate_limit_wait), is treated
    as the throttle it actually is. A reset further off than
    MAX_RATE_LIMIT_WAIT is not waited for. This is deliberately narrower than message-sniffing for "secondary
    rate limit"/"abuse" text: a first version did that too, and multiplying
    every throttled call across ~20 collectors x 70+ packages up to 3x each
    pushed total request volume for a full run past GitHub's 5,000/hour
    authenticated quota, which produced a *worse* outcome (near-total data
    loss once the primary quota was exhausted) than the original bug.
    GitHub's own docs recommend keying off Retry-After specifically; requiring
    it here is a stricter, cheaper signal that retries less often, on purpose.
    GitLab's 403 has no equivalent secondary-throttle meaning (a GitLab 403
    is always a real permission error), so this carve-out is a no-op there --
    a GitLab 403 simply never carries Retry-After and falls through to the
    "not retried" branch below, which is the correct behavior for it too.
    Returns the final response either way (success, or the last failure once
    retries are exhausted) so a caller's existing
    `if response.status_code != 200` check keeps working completely
    unchanged.
    """

    def __init__(self, wrapped: Optional[httpx.AsyncBaseTransport] = None):
        self._wrapped = wrapped or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and _REPO_INFO_URL_RE.match(str(request.url)):
            return await self._deduped(request)
        return await self._request_with_retry(request)

    async def _deduped(self, request: httpx.Request) -> httpx.Response:
        """Coalesce concurrent/repeated fetches of the same repo-info URL.

        Collectors within one package's collection window fire together via
        asyncio.gather, so a plain "check cache, else fetch" dict would still
        miss on every one of them -- none has finished by the time the next
        one checks. Storing the in-flight Future itself (not just its
        eventual result) means every caller for the same URL awaits the one
        real request in progress instead of starting their own.
        """
        key = str(request.url)
        future = _repo_info_cache.get(key)
        if future is None:
            future = asyncio.ensure_future(self._request_with_retry(request))
            _repo_info_cache[key] = future
        try:
            response = await future
        except BaseException:
            self._forget(key, future)
            raise
        # Only a success is kept. A rate limit, server error or network
        # failure would otherwise be replayed to every later collector for
        # the rest of the run; callers already awaiting this future still
        # share its result, so a burst is still one request.
        if response.status_code != 200:
            self._forget(key, future)
        return response

    @staticmethod
    def _forget(key: str, future: "asyncio.Future[httpx.Response]") -> None:
        """Drop `future` from the cache, unless a retry has already replaced it."""
        if _repo_info_cache.get(key) is future:
            del _repo_info_cache[key]

    async def _request_with_retry(self, request: httpx.Request) -> httpx.Response:
        response: Optional[httpx.Response] = None
        for attempt in range(_RETRY_ATTEMPTS):
            response = await self._wrapped.handle_async_request(request)
            if response.status_code not in _RETRYABLE_STATUSES:
                await response.aread()
                return response

            wait = rate_limit_wait(response)
            if response.status_code == 403 and wait is None:
                await response.aread()
                # COLLECTION-GAP: grep-able tag so "why is this metric
                # empty" can be answered from orchestrator.log instead of
                # reproducing the collector locally by hand, which is how
                # every gap in the 2026-09-16 incident actually got
                # diagnosed. Not a 404 (that's a trustworthy "confirmed
                # absent", not a gap) -- this is specifically a 403 with
                # neither Retry-After nor an exhausted quota's reset time,
                # i.e. a permission error, which retrying wouldn't fix.
                logger.warning(
                    f"COLLECTION-GAP url={request.url} status=403 "
                    f"reason=not_retried_no_retry_after"
                )
                return response

            if wait is not None and wait > MAX_RATE_LIMIT_WAIT:
                await response.aread()
                logger.warning(
                    f"COLLECTION-GAP url={request.url} status={response.status_code} "
                    f"reason=rate_limit_reset_too_far wait_s={wait:.0f}"
                )
                return response

            if attempt < _RETRY_ATTEMPTS - 1:
                await response.aread()
                delay = wait if wait is not None else min(30, 3 * (2 ** attempt))
                logger.debug(
                    f"HTTP {response.status_code} from {request.url}, retrying in {delay:.0f}s"
                )
                await asyncio.sleep(delay)
            else:
                await response.aread()
                logger.warning(
                    f"COLLECTION-GAP url={request.url} status={response.status_code} "
                    f"reason=retries_exhausted attempts={_RETRY_ATTEMPTS}"
                )
        return response

    async def aclose(self) -> None:
        await self._wrapped.aclose()


# A tag naming a version (v5.0.11, name-7-2-0, checkpoint.1.14.0), and the
# pre-release suffixes that shouldn't count as a release on their own.
_VERSION_TAG = re.compile(r"\d+[._-]\d+")
# "<consumer>-YYYY-MM-DD" marks a snapshot known to work with another project
# (e.g. "downstream-2026-03-21", a daily "vstable_2026_12_09"), not a
# release; so does a build-date stamp on a version
# ("machine-5.0.2.20261205") and a nightly/snapshot name.
_SNAPSHOT_TAG = re.compile(
    r"^(?!release)[a-z][\w.]*[-_]\d{4}([-_])\d{2}\1\d{2}$"
    r"|[._-](?:19|20)\d{6}$"
    r"|(?<![a-z])(?:nightly|snapshot)(?![a-z])", re.I)
_PRE_RELEASE_TAG = re.compile(
    r"(?<![a-z])(?:rc|alpha|beta|pre|dev)(?:[._-]?\d+)?(?![a-z])|\d(?:a|b)\d+", re.I)
# A PEP 440 post-release ("1.0.1.post0") re-tags an existing version, often
# only to republish a package, so it isn't a new release.
_POST_RELEASE_TAG = re.compile(r"(?:[._-]|\d)post\d*$", re.I)


def is_release_name(name: str) -> bool:
    """Whether a release or tag name isn't a pre-release, a snapshot or a
    post-release alias. Unlike is_release_tag it doesn't require a version
    number, for release objects a project named its own way."""
    return not (_PRE_RELEASE_TAG.search(name) or _SNAPSHOT_TAG.search(name)
                or _POST_RELEASE_TAG.search(name))


def is_release_tag(name: str) -> bool:
    """Whether a tag name marks a real release: a version number that isn't
    a pre-release, a dated snapshot or a post-release alias. Shared by every
    forge's version_tags() so GitHub and GitLab count releases the same way."""
    return bool(_VERSION_TAG.search(name) and is_release_name(name))


# Accounts that commit or open issues on a project's behalf without being a
# person: CI and dependency bots, and AI assistants credited as co-authors.
_AUTOMATION_NAMES = {
    "claude", "copilot", "copilot-swe-agent", "github-actions", "dependabot",
    "renovate", "pre-commit-ci", "web-flow", "codex", "devin-ai-integration",
    "allcontributors",
}


def is_automation_account(name: Optional[str]) -> bool:
    """Whether a login or author name belongs to a bot or an AI assistant
    rather than a person, so it isn't counted as a contributor."""
    n = (name or "").strip().lower()
    return bool(n) and (n in _AUTOMATION_NAMES or n.endswith("[bot]")
                        or n.endswith("-bot") or n.endswith("_bot"))
