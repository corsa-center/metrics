"""
OpenAlex API Integration

Provides access to comprehensive academic metadata from OpenAlex.
"""

import asyncio
import logging
import re
from typing import Dict, Any, List, Optional, Sequence, Union
import httpx
from collectors.rate_limit import _MinuteLimiter
from forge.base import RetryingTransport
from integrations.base import BaseAPIClient
from integrations.semantic_scholar import _failure, titled

# The kinds of work Informal Mentions counts: papers, not the datasets and
# software records OpenAlex also lists.
_PAPER_TYPES = "article|preprint|book-chapter|dissertation|review|report"
# Words that say a paper is about software. Used only to judge whether a name
# is ambiguous (see CitationMetricCollector._get_informal_mentions), not to
# filter what is counted. OpenAlex also matches their other forms (libraries,
# parallelism).
_SOFTWARE_WORDS = (
    "software", "open source", "library", "toolkit", "framework", "package", "solver", "API",
    "implementation", "GPU", "CUDA", "parallel", "HPC", "high performance computing", "exascale",
    "supercomputer", "MPI", "compiler", "codebase",
)
# OpenAlex allows one search a second with more than 5 boolean operators.
_mention_limiter = _MinuteLimiter(50)


def _any_of(terms: Sequence[str]) -> str:
    return "(" + " OR ".join(f'"{t}"' for t in terms) + ")"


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
            credentials: Dict with optional 'api_key' (free; ten times the
                daily request budget of requests without one) and 'email'
        """
        email = credentials.get("email")
        api_key = credentials.get("api_key")
        super().__init__(api_key=api_key, rate_limit=10000 if api_key or email else 1000)

        # In a header, not the api_key parameter, which would put it in the
        # request URLs httpx logs.
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        if not api_key:
            self.logger.info("No OpenAlex API key; using the small daily budget shared by this network")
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

    # Papers a name may match before it is too common to be the software's.
    MENTION_CAP = 10_000
    # Papers it must match before the software share is worth a request.
    MENTION_SHARE_MIN = 20
    # Most-cited matching papers kept as examples for the report.
    MENTION_EXAMPLES = 5

    @staticmethod
    def mention_filter(name: Union[str, Sequence[str]], context: Sequence[str] = ()) -> str:
        """The works filter for papers whose title or abstract contains the
        name (any of them, for a list), and one of the `context` terms when
        there are any. "exact" is
        the phrase as written in any case, without other forms of its words
        ("visit" isn't "visiting"); a hyphen or underscore matches a space."""
        def clean(text: str) -> str:
            return " ".join(re.sub(r'["|\\]', " ", text).split())
        names = [n for n in map(clean, [name] if isinstance(name, str) else name) if n]
        query = _any_of(names) if len(names) > 1 else f'"{"".join(names)}"'
        terms = [t for t in map(clean, context) if t]
        if terms:
            query += f" AND {_any_of(terms)}"
        return f"title_and_abstract.search.exact:{query},type:{_PAPER_TYPES}"

    async def find_mentions(self, name: Union[str, Sequence[str]],
                            context: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
        """
        Papers whose title or abstract names the software (see mention_filter).

        OpenAlex counts them, so this is one request however many there are,
        and a second for the software share when that is needed.

        Returns None if a search failed. Without `context`, a name in more
        than MENTION_CAP papers gives {"count": None, "too_common": True,
        "total": the papers, "software_share": None, "examples": []}; this
        happens on every run, so it isn't a gap. Else:
            count: papers found
            software_share: share of them that also use one of
                _SOFTWARE_WORDS (None with `context`, or for fewer than
                MENTION_SHARE_MIN papers)
            examples: the MENTION_EXAMPLES most-cited, as {title, url, year}
        """
        if not "".join(name).replace('"', " ").strip():
            return {"count": 0, "software_share": None, "examples": []}
        context = [t for t in context if isinstance(t, str) and t.strip()]
        works = self.mention_filter(name, context)
        try:
            async with httpx.AsyncClient(timeout=30.0, transport=RetryingTransport()) as client:
                async def search(filter_: str, **params: Any) -> Optional[Dict[str, Any]]:
                    await self._check_rate_limit()
                    await _mention_limiter.acquire()
                    response = await client.get(f"{self.BASE_URL}/works", headers=self.headers,
                                                params={**self.params, "filter": filter_, **params})
                    if response.status_code != 200:
                        # None, not 0: no answer isn't "no mentions".
                        self.logger.warning(f"Mention search for '{name}' failed: {_failure(response)}")
                        return None
                    return response.json()

                found = await search(works, sort="cited_by_count:desc", select="id,title,publication_year",
                                     **{"per-page": self.MENTION_EXAMPLES})
                if found is None:
                    return None
                count = found["meta"]["count"]
                if count > self.MENTION_CAP and not context:
                    self.logger.info(f"Too many papers mention '{name}' to count; not measurable")
                    return {"count": None, "too_common": True, "total": count,
                            "software_share": None, "examples": []}
                share = None
                if count >= self.MENTION_SHARE_MIN and not context:
                    software = await search(
                        f"{works},title_and_abstract.search:{_any_of(_SOFTWARE_WORDS)}",
                        select="id", **{"per-page": 1})
                    if software is None:
                        return None
                    share = software["meta"]["count"] / count
        except Exception as e:
            self.logger.error(f"Error searching for mentions: {e!r}")
            return None
        self.logger.info(f"Found {count} papers mentioning '{name}'")
        return {
            "count": count,
            "software_share": share,
            "examples": [{"title": w.get("title") or "", "year": w.get("publication_year"), "url": w.get("id")}
                         for w in found.get("results") or []],
        }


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
    mentions = await client.find_mentions("NumPy")
    print(f"Papers mentioning NumPy: {mentions and mentions['count']}")


if __name__ == "__main__":
    asyncio.run(main())
