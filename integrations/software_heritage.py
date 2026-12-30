"""
Software Heritage API Integration

Whether a repository is in the Software Heritage archive, and when it was
last copied there.
API Documentation: https://archive.softwareheritage.org/api/
"""

from typing import Any, Dict, List

import httpx

from forge.base import RetryingTransport
from integrations.base import BaseAPIClient


class SoftwareHeritageClient(BaseAPIClient):
    """Client for the Software Heritage archive (public, no key needed)."""

    BASE_URL = "https://archive.softwareheritage.org/api/1"

    def __init__(self):
        super().__init__(rate_limit=600)

    async def latest_archive(self, urls: List[str]) -> Dict[str, Any]:
        """The archive's latest copy of a repository. urls: spellings of its
        address, tried in order, since the archive matches one exactly.

        Returns {"status": "archived", "url", "date"} (YYYY-MM-DD),
        {"status": "not_archived"}, or {"status": "failed"} when an address
        couldn't be looked up and none of the others is archived."""
        failed = False
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True,
                                         transport=RetryingTransport()) as client:
                for url in urls:
                    await self._check_rate_limit()
                    # visit_type: other visits hold a single checkout, not the
                    # repository. require_snapshot: a visit can fail and hold nothing.
                    response = await client.get(
                        f"{self.BASE_URL}/origin/{url}/visit/latest/",
                        params={"visit_type": "git", "require_snapshot": "true"})
                    if response.status_code == 200:
                        return {"status": "archived", "url": url, "date": response.json()["date"][:10]}
                    if response.status_code != 404:
                        self.logger.warning(f"Software Heritage API error: {response.status_code}")
                        failed = True
        except Exception as e:
            self.logger.warning(f"Error fetching Software Heritage status: {e!r}")
            failed = True
        return {"status": "failed" if failed else "not_archived"}
