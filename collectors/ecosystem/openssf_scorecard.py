"""
OpenSSF Scorecard Collector (CASS Report Section 4.2 — Ecosystem)

Fetches the OpenSSF Scorecard score for a GitHub repository via the free
public API. Returns an overall score (0–10) plus per-check breakdowns.

API docs: https://api.securityscorecards.dev
"""

import httpx
import logging
from typing import Any, Dict, List, Optional

from forge.base import RetryingTransport
from forge.interface import Forge

logger = logging.getLogger(__name__)

_SCORECARD_API = "https://api.securityscorecards.dev/projects/{host}/{ref}"


class OpenSSFScorecardCollector:
    """Collects OpenSSF Scorecard metrics via the public Scorecard API."""

    def __init__(self, forge: Forge):
        self.forge = forge

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        repo_name = package.get("name", "Unknown")
        repo_url = package.get("repo_url", "")

        ref = self.forge.extract_ref(repo_url)
        if not ref:
            logger.error(f"Could not extract a repo reference from {repo_url}")
            return self._empty_result(repo_name)

        logger.info(f"Fetching OpenSSF Scorecard for {ref}")

        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            return await self._fetch_scorecard(client, repo_name, ref)

    async def _fetch_scorecard(
        self,
        client: httpx.AsyncClient,
        repo_name: str,
        ref: str,
    ) -> Dict[str, Any]:
        url = _SCORECARD_API.format(host=self.forge.host, ref=ref)
        try:
            response = await client.get(
                url,
                headers={"Accept": "application/json"},
                follow_redirects=True,
            )
            if response.status_code == 404:
                logger.info(f"No Scorecard found for {ref}")
                return self._no_scorecard_result(repo_name, ref)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            logger.warning(f"Scorecard API error for {ref}: {e}")
            return self._empty_result(repo_name)
        except Exception as e:
            logger.error(f"Scorecard fetch failed for {ref}: {e}")
            return self._empty_result(repo_name)

        score: float = data.get("score", 0.0)
        checks: List[Dict[str, Any]] = data.get("checks", [])

        check_details = {
            c["name"]: {
                "score": c.get("score", 0),
                "reason": c.get("reason", ""),
                "documentation_url": c.get("documentation", {}).get("url", ""),
            }
            for c in checks
        }

        # Scorecard uses -1 as a sentinel for "not applicable" (e.g. a check
        # that doesn't apply to this project's tooling/permissions setup) —
        # exclude those from both the passed count and the applicable total so
        # "X/Y checks passed" isn't penalized for checks that were never real
        # failures.
        na = sum(1 for c in checks if c.get("score", 0) == -1)
        applicable_total = len(checks) - na
        passed = sum(1 for c in checks if c.get("score", 0) >= 7)

        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "scorecard_exists": True,
            "score": round(score, 1),
            "max_score": 10.0,
            "percentage": round(score * 10, 1),
            "checks_total": applicable_total,
            "checks_passed": passed,
            "checks_na": na,
            "checks": check_details,
            "scorecard_url": f"https://scorecard.dev/viewer/?uri={self.forge.host}/{ref}",
        }

    def _no_scorecard_result(
        self, repo_name: str, ref: str
    ) -> Dict[str, Any]:
        return {
            "package_name": repo_name,
            "repository": ref,
            "timestamp": self.forge.get_timestamp(),
            "scorecard_exists": False,
            "score": None,
            "max_score": 10.0,
            "percentage": None,
            "checks_total": 0,
            "checks_passed": 0,
            "checks_na": 0,
            "checks": {},
            "scorecard_url": None,
            "recommendation": f"Run Scorecard via: https://scorecard.dev/viewer/?uri={self.forge.host}/{ref}",
        }

    def _empty_result(self, repo_name: str) -> Dict[str, Any]:
        # The lookup failed, so whether a Scorecard exists is unknown --
        # unlike _no_scorecard_result, where the API said there is none.
        return {
            "package_name": repo_name,
            "repository": "unknown",
            "timestamp": self.forge.get_timestamp(),
            "scorecard_exists": False,
            "not_collected": True,
            "score": None,
            "max_score": 10.0,
            "percentage": None,
            "checks_total": 0,
            "checks_passed": 0,
            "checks_na": 0,
            "checks": {},
            "scorecard_url": None,
        }
