"""
Shared rate limiting for the GitHub APIs.

Two distinct limits matter, and neither is the 5,000/hour core budget that
usually gets attention:

  - The **search** API allows 30 requests per minute, authenticated. The
    outreach and reliability collectors are search-based, so a 67-package run
    issues several hundred search calls and will sit on that ceiling.
  - GitHub's **secondary** limits react to concurrency rather than volume, and
    answer 403 (not 429) when several requests for the same repository land at
    once.

A failed check is indistinguishable from a negative result — a rate-limited
file probe looks exactly like "file absent" — so throttling is a correctness
concern, not just a politeness one.
"""

import asyncio
import logging
import time
from email.utils import parsedate_to_datetime
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# Search allows 30/min. 20 was too conservative once it became a process-wide
# serialization point: at ~12 searches per package a 67-package run spent about
# 40 minutes purely waiting on this limiter, and the job neared its 120-minute
# timeout. Collectors now issue ~4 searches per package, so 25 leaves headroom
# for clock skew and retries without the queue dominating the run.
_SEARCH_PER_MINUTE = 25


class _MinuteLimiter:
    """Allows at most `limit` acquisitions in any rolling 60-second window,
    spaced at least 60/limit seconds apart.

    The spacing matters as much as the count: a full minute's allowance
    released at once trips GitHub's secondary rate limit (403) even though
    the per-minute total is within bounds, and after search_get's retries
    that becomes a silently missing result.
    """

    def __init__(self, limit: int):
        self._limit = limit
        self._interval = 60 / limit
        self._times: list = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self._times = [t for t in self._times if now - t < 60]
                if self._times and now - self._times[-1] < self._interval:
                    await asyncio.sleep(self._interval - (now - self._times[-1]))
                    continue
                if len(self._times) < self._limit:
                    self._times.append(now)
                    return
                wait = 60 - (now - self._times[0]) + 0.1
                logger.debug(f"Search rate limit reached, waiting {wait:.1f}s")
                await asyncio.sleep(wait)


# Longest wait for a rate limit to reset before giving up on the request.
# The primary quota is hourly; waiting out most of it beats reporting every
# remaining metric as a gap.
MAX_RATE_LIMIT_WAIT = 20 * 60

# Margin past the advertised reset time, for clock skew between us and the
# API server.
_RESET_MARGIN_SECONDS = 5


def rate_limit_wait(response) -> Optional[float]:
    """Seconds until the API accepts requests again, if `response` is a rate
    limit; None for any other response.

    Reads, in order: Retry-After (seconds or an HTTP date), then an exhausted
    quota's reset time -- GitHub's x-ratelimit-reset or GitLab's
    ratelimit-reset, both epoch seconds, sent with remaining == 0. A 403
    with none of these is a permission error, not a rate limit.
    """
    if response.status_code not in (403, 429):
        return None
    headers = httpx.Headers(response.headers)

    retry_after = (headers.get("retry-after") or "").strip()
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                when = parsedate_to_datetime(retry_after).timestamp()
                return max(0.0, when - time.time())
            except (TypeError, ValueError):
                pass

    for prefix in ("x-ratelimit-", "ratelimit-"):
        if headers.get(prefix + "remaining") == "0":
            reset = headers.get(prefix + "reset") or ""
            if reset.isdigit():
                return max(0.0, int(reset) - time.time()) + _RESET_MARGIN_SECONDS
    return None


# One limiter per process, shared by every collector that searches.
search_limiter = _MinuteLimiter(_SEARCH_PER_MINUTE)


async def search_get(
    client: httpx.AsyncClient, url: str, headers: dict, attempts: int = 3
) -> Optional[httpx.Response]:
    """GET a search URL under the shared throttle, retrying on rate limits.

    Waits as long as the rate-limit headers say (see rate_limit_wait), up to
    MAX_RATE_LIMIT_WAIT, and treats a bare 403 as a secondary rate limit
    rather than a permanent failure -- that is how GitHub signals "too
    fast", and giving up on it silently produces a wrong answer.
    """
    for attempt in range(attempts):
        await search_limiter.acquire()
        try:
            resp = await client.get(url, headers=headers)
        except Exception as e:
            logger.debug(f"Search request error: {e}")
            if attempt == attempts - 1:
                return None
            await asyncio.sleep(2 ** attempt)
            continue

        if resp.status_code == 200:
            return resp
        if resp.status_code in (403, 429) and attempt < attempts - 1:
            wait = rate_limit_wait(resp)
            if wait is not None and wait > MAX_RATE_LIMIT_WAIT:
                logger.warning(
                    f"Search rate limit resets in {wait / 60:.0f} min; not waiting"
                )
                return None
            delay = wait if wait is not None else min(60, 5 * (2 ** attempt))
            logger.debug(f"Search {resp.status_code}, backing off {delay:.0f}s")
            await asyncio.sleep(delay)
            continue
        return None
    return None
