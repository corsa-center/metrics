"""Unit tests for RetryingTransport and the repo-info dedup cache.

RetryingTransport is the single, shared fix for the incident where a GitHub
secondary rate limit during a large concurrent collection run was silently
treated as "no data" instead of retried -- the root cause of stars/forks/
CHAOSS/governance metrics reading as zero or "not found" for the majority
of tracked packages. Both are platform-agnostic (forge/base.py); GitHub- and
GitLab-specific fetch-helper tests live in tests/forge/test_github.py and
test_gitlab.py.
"""

import asyncio
import time

import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock

from forge import base
from forge.base import RetryingTransport, _repo_info_cache


@pytest.fixture(autouse=True)
def _clear_shared_cache():
    """The repo-info dedup cache is module-level by design (see forge/base.py)
    so it coalesces requests across different collector instances -- which
    means it persists across tests too unless cleared."""
    _repo_info_cache.clear()
    yield
    _repo_info_cache.clear()


def _resp(status_code, json_body=None, headers=None, text=""):
    r = MagicMock(spec=httpx.Response)
    r.status_code = status_code
    r.json.return_value = json_body
    # httpx.Headers is case-insensitive on lookup/`in`; a plain dict isn't,
    # which is what real GitHub responses (and RetryingTransport) rely on.
    r.headers = httpx.Headers(headers or {})
    r.text = text
    r.aread = AsyncMock()
    return r


def _request():
    return httpx.Request("GET", "https://api.github.com/repos/o/r")


class TestRepoInfoDeduping:
    """Second permanent fix, alongside the retry-volume tightening: at
    least 5 collectors independently re-fetch the same package's bare
    GET /repos/{owner}/{repo} within one run. Coalescing those into a
    single real request is free volume reduction with no staleness risk
    -- the whole point is these all want the exact same answer at
    essentially the exact same moment.
    """

    def test_concurrent_requests_for_same_url_share_one_real_fetch(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, {"stars": 5}))
        transport = RetryingTransport(wrapped)

        async def run():
            return await asyncio.gather(
                *[transport.handle_async_request(_request()) for _ in range(5)]
            )

        responses = asyncio.run(run())
        assert all(r.status_code == 200 for r in responses)
        assert wrapped.handle_async_request.call_count == 1

    def test_sequential_requests_for_same_url_also_reuse_the_cached_result(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, {"stars": 5}))
        transport = RetryingTransport(wrapped)

        asyncio.run(transport.handle_async_request(_request()))
        asyncio.run(transport.handle_async_request(_request()))
        assert wrapped.handle_async_request.call_count == 1

    def test_different_urls_are_not_conflated(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, {}))
        transport = RetryingTransport(wrapped)

        asyncio.run(transport.handle_async_request(httpx.Request("GET", "https://api.github.com/repos/a/b")))
        asyncio.run(transport.handle_async_request(httpx.Request("GET", "https://api.github.com/repos/c/d")))
        assert wrapped.handle_async_request.call_count == 2

    def test_non_repo_info_endpoints_are_not_deduped(self):
        # Issues/PRs/releases listings legitimately vary by query params and
        # aren't confirmed-safe to coalesce -- only the bare repo-info shape is.
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, []))
        transport = RetryingTransport(wrapped)

        req = httpx.Request("GET", "https://api.github.com/repos/o/r/issues")
        asyncio.run(transport.handle_async_request(req))
        asyncio.run(transport.handle_async_request(req))
        assert wrapped.handle_async_request.call_count == 2

    def test_concurrent_callers_share_one_failed_fetch(self):
        # If the one real request does exhaust its retries and fail, every
        # collector already waiting on it sees that same failure, not each
        # independently burning their own retry budget.
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            return_value=_resp(403, headers={"Retry-After": "0"})
        )
        transport = RetryingTransport(wrapped)

        async def run():
            return await asyncio.gather(
                *[transport.handle_async_request(_request()) for _ in range(3)]
            )

        responses = asyncio.run(run())
        assert all(r.status_code == 403 for r in responses)
        # _RETRY_ATTEMPTS=2 for the one real fetch, not 2 x 3 callers.
        assert wrapped.handle_async_request.call_count == 2

    def test_a_failed_fetch_is_not_cached_for_later_callers(self, monkeypatch):
        # A rate limit or server error is temporary: replaying it to every
        # later collector for the rest of the run turned one blip into a gap
        # in every repo-info metric.
        monkeypatch.setattr(base.asyncio, "sleep", AsyncMock())
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            side_effect=[_resp(503), _resp(503), _resp(200, {"stars": 5})]
        )
        transport = RetryingTransport(wrapped)

        first = asyncio.run(transport.handle_async_request(_request()))
        second = asyncio.run(transport.handle_async_request(_request()))
        third = asyncio.run(transport.handle_async_request(_request()))
        assert first.status_code == 503
        assert second.status_code == 200 and third.status_code == 200
        # 2 attempts for the failure, 1 for the success, then served cached.
        assert wrapped.handle_async_request.call_count == 3

    def test_a_404_is_not_cached_either(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(side_effect=[_resp(404), _resp(200, {})])
        transport = RetryingTransport(wrapped)

        asyncio.run(transport.handle_async_request(_request()))
        assert asyncio.run(transport.handle_async_request(_request())).status_code == 200

    def test_a_network_error_is_not_cached(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            side_effect=[httpx.ConnectError("down"), _resp(200, {})]
        )
        transport = RetryingTransport(wrapped)

        with pytest.raises(httpx.ConnectError):
            asyncio.run(transport.handle_async_request(_request()))
        assert asyncio.run(transport.handle_async_request(_request())).status_code == 200
        assert not any(f.done() and f.exception() for f in _repo_info_cache.values())

    def test_gitlab_project_info_endpoint_is_also_deduped(self):
        # _REPO_INFO_URL_RE covers GitLab's /api/v4/projects/{id} shape too,
        # so the same dedup benefit applies once GitLabForge issues requests
        # through this transport.
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, {"star_count": 5}))
        transport = RetryingTransport(wrapped)

        req = httpx.Request("GET", "https://gitlab.com/api/v4/projects/o%2Fr")
        asyncio.run(transport.handle_async_request(req))
        asyncio.run(transport.handle_async_request(req))
        assert wrapped.handle_async_request.call_count == 1


class TestRetryingTransport:
    def test_success_passes_through(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(200, {"ok": True}))
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 200
        assert wrapped.handle_async_request.call_count == 1

    def test_404_is_not_retried(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(404))
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 404
        assert wrapped.handle_async_request.call_count == 1

    def test_secondary_rate_limit_with_retry_after_header_is_retried(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            side_effect=[_resp(403, headers={"Retry-After": "0"}), _resp(200, {"ok": True})]
        )
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 200
        assert wrapped.handle_async_request.call_count == 2

    def test_403_without_retry_after_header_is_not_retried(self):
        # An earlier version also retried on "secondary rate limit"/"abuse"
        # wording in the body. That fired often enough that retrying every
        # hit (up to 3x, across ~20 collectors x 70+ packages) pushed total
        # request volume past GitHub's 5,000/hour quota and caused a worse
        # outcome -- near-total data loss -- than the original bug. Requiring
        # Retry-After specifically is a stricter, cheaper signal on purpose.
        # A GitLab 403 (always a real permission error, never a throttle)
        # falls into this same "not retried" branch, which is correct there.
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            return_value=_resp(403, text="You have exceeded a secondary rate limit")
        )
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 403
        assert wrapped.handle_async_request.call_count == 1

    def test_plain_403_is_not_retried(self):
        # A genuine permission error -- no Retry-After, no rate-limit wording
        # -- shouldn't burn retries waiting on a throttle that isn't real.
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(403, text="Forbidden"))
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 403
        assert wrapped.handle_async_request.call_count == 1

    def test_429_is_retried_without_needing_a_message(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            side_effect=[_resp(429), _resp(200, {"ok": True})]
        )
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 200

    def test_5xx_is_retried(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            side_effect=[_resp(503), _resp(200, {"ok": True})]
        )
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 200

    def test_exhausted_quota_403_waits_for_the_reset_then_retries(self, monkeypatch):
        # A primary-quota 403 carries no Retry-After, only
        # x-ratelimit-remaining: 0 and the reset time. It used to be
        # returned at once as a gap; waiting for the reset recovers it.
        sleep = AsyncMock()
        monkeypatch.setattr(base.asyncio, "sleep", sleep)
        reset = str(int(time.time()) + 120)
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(side_effect=[
            _resp(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}),
            _resp(200, {"ok": True}),
        ])
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(
            httpx.Request("GET", "https://api.github.com/repos/o/r/issues")))
        assert response.status_code == 200
        (delay,), _ = sleep.call_args
        assert 120 <= delay <= 126

    def test_429_uses_gitlab_reset_header(self, monkeypatch):
        sleep = AsyncMock()
        monkeypatch.setattr(base.asyncio, "sleep", sleep)
        reset = str(int(time.time()) + 40)
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(side_effect=[
            _resp(429, headers={"RateLimit-Remaining": "0", "RateLimit-Reset": reset}),
            _resp(200, {}),
        ])
        transport = RetryingTransport(wrapped)
        asyncio.run(transport.handle_async_request(_request()))
        (delay,), _ = sleep.call_args
        assert 40 <= delay <= 46

    def test_a_reset_too_far_off_is_not_waited_for(self, monkeypatch):
        sleep = AsyncMock()
        monkeypatch.setattr(base.asyncio, "sleep", sleep)
        reset = str(int(time.time()) + base.MAX_RATE_LIMIT_WAIT + 600)
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(return_value=_resp(
            403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}))
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 403
        assert wrapped.handle_async_request.call_count == 1
        sleep.assert_not_called()

    def test_retries_are_bounded_then_returns_last_response(self):
        wrapped = AsyncMock()
        wrapped.handle_async_request = AsyncMock(
            return_value=_resp(403, headers={"Retry-After": "0"})
        )
        transport = RetryingTransport(wrapped)
        response = asyncio.run(transport.handle_async_request(_request()))
        assert response.status_code == 403
        assert wrapped.handle_async_request.call_count == 2


class TestReleaseNames:
    @pytest.mark.parametrize("name", [
        "vstable_2026_12_09",        # dakota's daily snapshot
        "aurora-5.0.2.20261205",     # mpich's build-stamped snapshot
        "1.0.1.post0",               # zfp's post-release alias
        "v1.3-RC2", "v5.1.0b1", "nightly-2.1",
    ])
    def test_not_releases(self, name):
        from forge.base import is_release_tag
        assert not is_release_tag(name)

    @pytest.mark.parametrize("name", [
        "upcxx-2025.10.0", "gex-2025.8.0", "v6.24.0", "2.0.2", "release-2022.05.15",
    ])
    def test_releases(self, name):
        from forge.base import is_release_tag
        assert is_release_tag(name)

    def test_release_name_needs_no_version(self):
        from forge.base import is_release_name
        assert is_release_name("Spring edition")
        assert not is_release_name("vstable_2026_12_09")


class TestAutomationAccounts:
    @pytest.mark.parametrize("name", ["claude", "Copilot", "dependabot[bot]", "lc-bot", "github-actions"])
    def test_automation(self, name):
        from forge.base import is_automation_account
        assert is_automation_account(name)

    @pytest.mark.parametrize("name", ["octocat", "claudette", "", None])
    def test_people(self, name):
        from forge.base import is_automation_account
        assert not is_automation_account(name)
