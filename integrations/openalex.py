"""
OpenAlex API Integration

Provides access to comprehensive academic metadata from OpenAlex.
"""

import asyncio
import logging
from typing import Dict, Any, List, Optional
import httpx
from forge.base import RetryingTransport
from integrations.base import BaseAPIClient
from integrations.semantic_scholar import titled


class OpenAlexClient(BaseAPIClient):
    """
    Client for OpenAlex API

    OpenAlex is a free, open catalog of scholarly papers, authors, institutions, and more.
    API Documentation: https://docs.openalex.org/
    """

    BASE_URL = "https://api.openalex.org"

    def __init__(self, credentials: Dict[str, Any]):
        """
        Initialize OpenAlex client

        Args:
            credentials: Dict with optional 'email' for polite pool (faster rate limits)
        """
        email = credentials.get("email")
        # Polite pool gets faster rate limits
        super().__init__(api_key=None, rate_limit=10000 if email else 1000)

        self.headers = {}
        # The polite pool is chosen by a `mailto` query parameter (or one in
        # the User-Agent); a `mailto` header is ignored.
        self.params: Dict[str, str] = {"mailto": email} if email else {}
        if email:
            self.logger.info("OpenAlex client using the polite pool")

    async def get_work_citations(self, doi: str) -> Dict[str, Any]:
        """
        Get citation count and details for a work by DOI

        Args:
            doi: DOI of the work

        Returns:
            Dict with citation count and work details
        """
        await self._check_rate_limit()

        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                # OpenAlex uses DOI URLs as IDs
                doi_url = f"https://doi.org/{doi}"
                url = f"{self.BASE_URL}/works/{doi_url}"

                response = await client.get(url, headers=self.headers, params=self.params)

                if response.status_code == 200:
                    data = response.json()

                    return {
                        "cited_by_count": data.get("cited_by_count", 0),
                        "title": data.get("title"),
                        "publication_year": data.get("publication_year"),
                        "type": data.get("type"),
                        "open_access": data.get("open_access", {}).get("is_oa", False),
                        "openalex_id": data.get("id"),
                        "status": "found",
                    }
                elif response.status_code == 404:
                    self.logger.debug(f"Work not found for DOI: {doi}")
                    return {"cited_by_count": 0, "status": "not_found"}
                else:
                    self.logger.warning(f"OpenAlex API error: {response.status_code}")
                    return {"cited_by_count": 0, "status": "failed"}

        except httpx.TimeoutException:
            self.logger.error("OpenAlex API timeout")
            return {"cited_by_count": 0, "status": "failed"}
        except Exception as e:
            self.logger.error(f"Error fetching OpenAlex data: {e}")
            return {"cited_by_count": 0, "status": "failed"}

    async def count_citing_works(self, dois: List[str]) -> Optional[int]:
        return (await self.citing_works(dois))["count"]

    async def citing_works(self, dois: List[str], work_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """Number of distinct works citing any of the given DOIs.

        A project usually asks to be cited through several records (a JOSS
        paper, a later journal paper, the Zenodo software DOI), and a paper
        often cites more than one of them, so summing per-DOI counts would
        double count. OpenAlex's `cites:` filter ORs work ids and counts
        each citing work once.

        Returns {"count", "work_ids", "unresolved", "failed"}: count is None
        if no DOI resolved or a request failed, so the caller can fall back
        rather than read a failure as zero citations; work_ids are the
        OpenAlex ids queried (for a link to the citing works); unresolved
        are DOIs OpenAlex has no work for; failed, whether any request
        failed rather than came back not found. `work_ids` are OpenAlex ids
        to count citations of as well (works found by title_matches).
        """
        ids, unresolved, failed = [], [], False
        for doi in dois:
            work = await self.get_work_citations(doi)
            if work.get("openalex_id"):
                ids.append(work["openalex_id"].rsplit("/", 1)[-1])
            elif work.get("status") == "failed":
                failed = True
            else:
                unresolved.append(doi)
        ids = list(dict.fromkeys(ids + list(work_ids or [])))
        result: Dict[str, Any] = {"count": None, "work_ids": ids, "unresolved": unresolved,
                                  "failed": failed}
        if not ids:
            return result

        await self._check_rate_limit()
        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                response = await client.get(
                    f"{self.BASE_URL}/works",
                    headers=self.headers,
                    params={**self.params, "filter": f"cites:{'|'.join(ids)}", "per-page": 1},
                )
                if response.status_code == 200:
                    result["count"] = response.json().get("meta", {}).get("count")
                    return result
                self.logger.warning(f"OpenAlex cites: query failed: {response.status_code}")
        except Exception as e:
            self.logger.error(f"Error counting citing works: {e}")
        result["failed"] = True
        return result

    async def title_matches(self, name: str, limit: int = 25, keep: int = 5) -> Optional[List[Dict[str, Any]]]:
        """Works titled "<name>: ..." (see semantic_scholar.titled) among
        the top `limit` results of a search on the name, at most `keep` of
        them; None if the search failed."""
        works = await self.search_works(name, limit=limit)
        if works is None:
            return None
        return [w for w in works if titled(name, w.get("title")) and w.get("openalex_id")][:keep]

    # One page of groups: OpenAlex pages past the first only with an API key.
    GROUP_PAGE = 200

    async def citing_institutions(self, work_ids: List[str]) -> Dict[str, Any]:
        """The institutions and countries of the authors of the works citing
        any of `work_ids` (OpenAlex work ids, as citing_works returns them).

        Returns {"institutions", "institutions_capped", "countries",
        "failed"}: institutions are [{"id", "name", "works"}] and countries
        [{"code", "name", "works"}], each with the number of citing works
        that have an author there, most first. Only the first GROUP_PAGE
        institutions come back; institutions_capped says there may be more.
        failed: a request failed, so the lists are not to be read as empty.
        """
        result: Dict[str, Any] = {"institutions": [], "institutions_capped": False,
                                  "countries": [], "failed": False}
        if not work_ids:
            return result
        groups = {}
        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                for field in ("authorships.institutions.id", "authorships.countries"):
                    await self._check_rate_limit()
                    response = await client.get(
                        f"{self.BASE_URL}/works", headers=self.headers,
                        params={**self.params, "filter": f"cites:{'|'.join(work_ids)}", "group_by": field,
                                "per-page": self.GROUP_PAGE})
                    if response.status_code != 200:
                        self.logger.warning(f"OpenAlex group_by={field} failed: {response.status_code}")
                        result["failed"] = True
                        return result
                    groups[field] = [g for g in response.json().get("group_by") or []
                                     if g.get("key") and g["key"] != "unknown"]
        except Exception as e:
            self.logger.error(f"Error grouping citing works: {e!r}")
            result["failed"] = True
            return result
        institutions = groups["authorships.institutions.id"]
        result["institutions"] = [
            {"id": g["key"].rsplit("/", 1)[-1], "name": g.get("key_display_name") or g["key"],
             "works": g.get("count", 0)} for g in institutions]
        result["institutions_capped"] = len(institutions) >= self.GROUP_PAGE
        result["countries"] = [
            {"code": g["key"].rsplit("/", 1)[-1], "name": g.get("key_display_name") or g["key"],
             "works": g.get("count", 0)} for g in groups["authorships.countries"]]
        return result

    async def search_works(self, query: str, limit: int = 10) -> Optional[list]:
        """
        Search for works matching a query

        Args:
            query: Search query
            limit: Maximum number of results

        Returns:
            List of work dictionaries, or None if the search failed
        """
        await self._check_rate_limit()

        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                url = f"{self.BASE_URL}/works"
                params = {**self.params, "search": query, "per-page": limit}

                response = await client.get(url, headers=self.headers, params=params)

                if response.status_code == 200:
                    data = response.json()
                    results = data.get("results", [])

                    works = []
                    for work in results:
                        works.append(
                            {
                                "title": work.get("title"),
                                "doi": work.get("doi"),
                                "cited_by_count": work.get("cited_by_count", 0),
                                "publication_year": work.get("publication_year"),
                                "openalex_id": work.get("id"),
                            }
                        )

                    return works
                else:
                    self.logger.warning(f"Search failed: {response.status_code}")
                    return None

        except Exception as e:
            self.logger.error(f"Error searching OpenAlex: {e}")
            return None

    async def get_citations_over_time(self, doi: str) -> Dict[str, Any]:
        """
        Get citation counts by year for a work

        Args:
            doi: DOI of the work

        Returns:
            Dict with yearly citation counts
        """
        await self._check_rate_limit()

        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                doi_url = f"https://doi.org/{doi}"
                url = f"{self.BASE_URL}/works/{doi_url}"

                response = await client.get(url, headers=self.headers, params=self.params)

                if response.status_code == 200:
                    data = response.json()

                    # Get counts by year from the work
                    counts_by_year = data.get("counts_by_year", [])

                    return {
                        "total_citations": data.get("cited_by_count", 0),
                        "by_year": counts_by_year,
                    }
                else:
                    return {"total_citations": 0, "by_year": []}

        except Exception as e:
            self.logger.error(f"Error fetching citation timeline: {e}")
            return {"total_citations": 0, "by_year": []}

    async def get_software_mentions(self, software_name: str) -> Dict[str, Any]:
        """
        Find academic papers that mention a software package

        Args:
            software_name: Name of the software

        Returns:
            Dict with mention count and sample works
        """
        await self._check_rate_limit()

        try:
            # Search for works mentioning the software
            works = await self.search_works(f'"{software_name}" software', limit=100) or []

            return {
                "mention_count": len(works),
                "sample_works": works[:10],  # Return top 10
            }

        except Exception as e:
            self.logger.error(f"Error searching for software mentions: {e}")
            return {"mention_count": 0, "sample_works": []}


# Example usage
async def main():
    """Example of using OpenAlexClient"""

    logging.basicConfig(level=logging.INFO)

    # Initialize with email for polite pool access (recommended)
    client = OpenAlexClient({"email": "your-email@example.com"})

    # Test with NumPy paper
    print("Testing with NumPy paper DOI...")
    result = await client.get_work_citations("10.1038/s41586-020-2649-2")
    print(f"Citations: {result.get('cited_by_count')}")
    print(f"Title: {result.get('title')}")
    print(f"Open Access: {result.get('open_access')}")

    # Get citation timeline
    print("\nGetting citation timeline...")
    timeline = await client.get_citations_over_time("10.1038/s41586-020-2649-2")
    print(f"Total citations: {timeline.get('total_citations')}")
    print(f"Recent years: {timeline.get('by_year', [])[:3]}")

    # Search for software mentions
    print("\nSearching for NumPy mentions...")
    mentions = await client.get_software_mentions("NumPy")
    print(f"Papers mentioning NumPy: {mentions.get('mention_count')}")


if __name__ == "__main__":
    asyncio.run(main())
