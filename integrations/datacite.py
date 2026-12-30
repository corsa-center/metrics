"""
DataCite API Integration

What a DOI is registered as. DataCite registers the DOIs of Zenodo, the
national laboratories (DOE CODE, OSTI) and other repositories; most
publishers' DOIs are with Crossref instead.
API Documentation: https://support.datacite.org/docs/api
"""

import asyncio
from typing import Any, Dict, List

import httpx

from forge.base import RetryingTransport
from integrations.base import BaseAPIClient


class DataCiteClient(BaseAPIClient):
    """Client for DataCite's REST API (public, no key needed)."""

    BASE_URL = "https://api.datacite.org"

    def __init__(self):
        super().__init__(rate_limit=1000)

    async def find_software(self, dois: List[str]) -> Dict[str, Any]:
        """The first of dois that is registered as software.

        Returns {"status": "found", "doi", "publisher", "version"}
        (either of the last two may be None), {"status": "none"}, or
        {"status": "failed"} when one couldn't be looked up and none of
        the others is software."""
        # A request each, all at once: one takes from half a second to ten,
        # and a single query for several takes longer still.
        async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
            records = await asyncio.gather(*(self._record(client, doi) for doi in dois))
        for doi, record in zip(dois, records):
            if record and (record.get("types") or {}).get("resourceTypeGeneral") == "Software":
                return {"status": "found", "doi": doi, "publisher": record.get("publisher"),
                        "version": record.get("version")}
        return {"status": "failed" if None in records else "none"}

    async def _record(self, client: httpx.AsyncClient, doi: str) -> Any:
        """The DOI's attributes, {} when it isn't DataCite's, or None when
        the lookup failed."""
        try:
            await self._check_rate_limit()
            response = await client.get(f"{self.BASE_URL}/dois/{doi}")
            if response.status_code == 404:
                return {}
            if response.status_code == 200:
                return response.json()["data"]["attributes"]
            self.logger.warning(f"DataCite API error: {response.status_code}")
        except Exception as e:
            self.logger.warning(f"Error fetching the DataCite record for {doi}: {e!r}")
        return None
