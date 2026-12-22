"""
Semantic Scholar API Integration

Provides access to academic citation data from Semantic Scholar's API.
"""

import asyncio
import logging
import re
from typing import Dict, Any, List, Optional, Sequence
import httpx
from collectors.rate_limit import _MinuteLimiter, rate_limit_wait
from integrations.base import BaseAPIClient

# Semantic Scholar answers 429 with no Retry-After when it is busy -- the
# shared unauthenticated pool almost always, and a key past 1 request a
# second. Without a retry a full run lost formal citations for 35 of 78
# packages and mentions for 52. Requests are paced process-wide (a run's
# packages share the key's budget) and a refused one is retried with
# exponential backoff, or after Retry-After when one is sent.
_RETRY_STATUSES = {429, 500, 502, 503, 504}
_ATTEMPTS = 5
# The longest wait before a retry; a longer Retry-After is not waited for.
_MAX_BACKOFF_SECONDS = 60
_keyed_limiter = _MinuteLimiter(50)
_shared_limiter = _MinuteLimiter(20)


async def _backoff(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _failure(response: httpx.Response) -> str:
    """A failed response's status and the start of its body, for the log:
    Semantic Scholar's 429s carry no Retry-After, and the body is the only
    hint of which limit was hit."""
    body = " ".join((response.text or "").split())[:200]
    return f"{response.status_code} {body!r}" if body else str(response.status_code)


def names(name: str, text: Optional[str]) -> bool:
    """Whether `text` contains `name` as a whole phrase, case ignored, with
    any run of spaces, hyphens or underscores between its words. Semantic
    Scholar's searches rank by relevance, so a hit is only a candidate."""
    words = re.split(r"[\s\-_]+", name.strip())
    if not text or not any(words):
        return False
    phrase = r"[\s\-_]+".join(re.escape(w) for w in words if w)
    return re.search(rf"(?<!\w){phrase}(?!\w)", text, re.IGNORECASE) is not None


def titled(name: str, title: Optional[str]) -> bool:
    """Whether `title` is a paper about the software, in the "<name>:
    <subtitle>" form software papers take ("Tool: A Compilation Framework
    ..."). A title that merely contains the name isn't enough: a package
    named for a common word was credited with 137 citations of an
    unrelated paper that way. Case is ignored only for an all-lower-case
    name, so "ACRONYM" doesn't match "Acronym: ..." while a catalog name
    "mytool" still matches "MyTool: ..."."""
    words = [w for w in re.split(r"[\s\-_]+", name.strip()) if w]
    if not title or not words:
        return False
    phrase = r"[\s\-_]+".join(re.escape(w) for w in words)
    flags = 0 if any(c.isupper() for c in name) else re.IGNORECASE
    return re.match(rf"\s*{phrase}:\s", title, flags) is not None


# Words that say a paper is about software. Used only to judge whether a
# name is ambiguous (see CitationMetricCollector._get_informal_mentions),
# not to filter what is counted.
SOFTWARE_WORDS = re.compile(
    r"\b(software|open[- ]source|library|libraries|toolkit|framework|package|solvers?|API|"
    r"implementation|implemented|GPUs?|CUDA|parallel|HPC|high[- ]performance computing|"
    r"exascale|supercomput\w*|MPI|compiler|source code|codebase)\b",
    re.IGNORECASE,
)


class SemanticScholarClient(BaseAPIClient):
    """
    Client for Semantic Scholar Academic Graph API

    API Documentation: https://api.semanticscholar.org/api-docs/
    """

    BASE_URL = "https://api.semanticscholar.org/graph/v1"
    # Top title-search results checked for one whose title names the package.
    TITLE_CANDIDATES = 10
    # Bulk-search pages (up to 1,000 papers each) read for mentions.
    MENTION_PAGES = 10
    MENTION_PAGE_SIZE = 1000
    # Most-cited matching papers kept as examples for the report.
    MENTION_EXAMPLES = 5

    def __init__(self, credentials: Dict[str, Any]):
        """
        Initialize Semantic Scholar client

        Args:
            credentials: Dict with optional 'api_key' for higher rate limits
        """
        api_key = credentials.get("api_key")
        # Free tier: 100 requests/5min, with key: 5000 requests/5min
        rate_limit = 5000 if api_key else 100
        super().__init__(api_key, rate_limit=rate_limit)

        self.headers = {}
        if api_key:
            self.headers["x-api-key"] = api_key
        self._limiter = _keyed_limiter if api_key else _shared_limiter
        if not api_key:
            self.logger.info("No Semantic Scholar API key; using the shared, heavily throttled pool")

    async def _get(self, client: httpx.AsyncClient, url: str, params: Dict[str, Any]) -> httpx.Response:
        """GET under the shared pace, retrying a throttled or failed request
        (see _RETRY_STATUSES). Returns the last response; a network error on
        the last attempt is raised."""
        for attempt in range(_ATTEMPTS):
            await self._limiter.acquire()
            try:
                response = await client.get(url, headers=self.headers, params=params)
            except httpx.TransportError:
                if attempt == _ATTEMPTS - 1:
                    raise
                await _backoff(2 ** (attempt + 1))
                continue
            if response.status_code not in _RETRY_STATUSES or attempt == _ATTEMPTS - 1:
                return response
            wait = rate_limit_wait(response)
            if wait is not None and wait > _MAX_BACKOFF_SECONDS:
                self.logger.warning(f"Semantic Scholar asks to wait {wait:.0f}s; not waiting")
                return response
            delay = wait if wait is not None else 2 ** (attempt + 1)
            self.logger.debug(f"Semantic Scholar {response.status_code}, retrying in {delay:.0f}s")
            await _backoff(delay)
        return response

    async def get_citations(
        self, doi: Optional[str] = None, title: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get citation count for a paper by DOI or title

        Args:
            doi: DOI of the paper
            title: Title of the paper (used if DOI not available)

        Returns:
            Dict with citation_count and paper details
        """
        await self._check_rate_limit()

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                # Whether any request failed rather than came back not found:
                # "status" lets a caller tell no citations from no answer.
                failed = False
                # Search by DOI first (more accurate)
                if doi:
                    url = f"{self.BASE_URL}/paper/DOI:{doi}"
                    params = {"fields": "citationCount,title,year,authors"}

                    response = await self._get(client, url, params)

                    if response.status_code == 200:
                        data = response.json()
                        return {
                            "citation_count": data.get("citationCount", 0),
                            "title": data.get("title"),
                            "year": data.get("year"),
                            "paper_id": data.get("paperId"),
                            "via": "doi", "status": "found",
                        }
                    elif response.status_code == 404:
                        self.logger.debug(f"Paper not found for DOI: {doi}")
                    else:
                        failed = True
                        self.logger.warning(
                            f"Semantic Scholar DOI lookup failed for {doi}: {_failure(response)}"
                        )

                # Fallback to title search: the first of the top results
                # titled "<name>: ..." (see `titled`), since relevance
                # search returns a top hit for any query.
                if title:
                    search_url = f"{self.BASE_URL}/paper/search"
                    params = {
                        "query": title,
                        "fields": "citationCount,title,year",
                        "limit": self.TITLE_CANDIDATES,
                    }

                    response = await self._get(client, search_url, params)

                    if response.status_code == 200:
                        data = response.json()
                        papers = [p for p in data.get("data") or []
                                  if titled(title, p.get("title"))]

                        if papers:
                            paper = papers[0]
                            return {
                                "citation_count": paper.get("citationCount", 0),
                                "title": paper.get("title"),
                                "year": paper.get("year"),
                                "paper_id": paper.get("paperId"),
                                "via": "title", "query": title, "status": "found",
                            }
                    else:
                        failed = True
                        self.logger.warning(
                            f"Semantic Scholar title search failed for '{title}': {_failure(response)}")

                return {"citation_count": 0, "status": "failed" if failed else "not_found"}

        except httpx.TimeoutException:
            self.logger.error("Semantic Scholar API timeout")
            return {"citation_count": 0, "status": "failed"}
        except Exception as e:
            self.logger.error(f"Error fetching Semantic Scholar data: {e}")
            return {"citation_count": 0, "status": "failed"}

    async def get_mentions(self, title: str, include_informal: bool = False) -> Optional[int]:
        """Count papers whose title or abstract names the software, or None
        if the search failed or the name is too common to count. See
        find_mentions."""
        found = await self.find_mentions(title)
        return None if found is None else found["count"]

    async def find_mentions(self, name: str, context: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
        """
        Papers whose title or abstract names the software.

        Uses the bulk search, which supports exact-phrase queries, then keeps
        only papers whose title or abstract contains the name as a whole
        phrase (see `names`) and, when `context` is given, also one of its
        terms. Reads at most MENTION_PAGES pages; a name matched by more
        papers than that is too common to count.

        Returns None if the search failed. A name too common to count gives
        {"count": None, "too_common": True, "total": the papers matching it
        (None when Semantic Scholar didn't say), "software_share": None,
        "examples": []}; this happens on every run, so it isn't a gap. Else:
            count: papers kept
            software_share: share of them that also use a word from
                SOFTWARE_WORDS (None when none were kept)
            examples: the MENTION_EXAMPLES most-cited, as {title, url, year}
        """
        phrase = name.replace('"', " ").strip()
        if not phrase:
            return {"count": 0, "software_share": None, "examples": []}
        context = [t for t in context if isinstance(t, str) and t.strip()]
        search_url = f"{self.BASE_URL}/paper/search/bulk"
        params = {"query": f'"{phrase}"', "fields": "title,abstract,citationCount,year"}
        count = software = 0
        kept: List[Dict[str, Any]] = []

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                for _ in range(self.MENTION_PAGES):
                    await self._check_rate_limit()
                    response = await self._get(client, search_url, params)
                    if response.status_code != 200:
                        # None, not 0: no answer isn't "no mentions".
                        self.logger.warning(f"Mention search for '{name}' failed: {_failure(response)}")
                        return None
                    data = response.json()
                    total = data.get("total")
                    if isinstance(total, bool) or not isinstance(total, int):
                        total = None
                    if total is not None and total > self.MENTION_PAGES * self.MENTION_PAGE_SIZE:
                        break
                    for paper in data.get("data") or []:
                        text = f"{paper.get('title') or ''}\n{paper.get('abstract') or ''}"
                        if not (names(phrase, paper.get("title")) or names(phrase, paper.get("abstract"))):
                            continue
                        if context and not any(names(term, text) for term in context):
                            continue
                        count += 1
                        software += bool(SOFTWARE_WORDS.search(text))
                        kept.append(paper)
                    # Only the most cited are kept, so memory stays small.
                    kept = sorted(kept, key=lambda p: p.get("citationCount") or 0,
                                  reverse=True)[:self.MENTION_EXAMPLES]
                    token = data.get("token")
                    if not token:
                        self.logger.info(f"Found {count} papers mentioning '{name}'")
                        return {
                            "count": count,
                            "software_share": software / count if count else None,
                            "examples": [
                                {"title": p.get("title") or "", "year": p.get("year"),
                                 "url": (f"https://www.semanticscholar.org/paper/{p['paperId']}"
                                         if p.get("paperId") else None)}
                                for p in kept
                            ],
                        }
                    params = {**params, "token": token}
                # More papers than MENTION_PAGES pages hold: a name that
                # common is an ordinary word (5,000+ "mentions"), so the
                # count can't tell the software from the word. Not a partial
                # count that tops the scale, and not a gap: the same every run.
                self.logger.info(f"Too many papers mention '{name}' to count; not measurable")
                return {"count": None, "too_common": True, "total": total,
                        "software_share": None, "examples": []}

        except Exception as e:
            self.logger.error(f"Error searching for mentions: {e}")
            return None

    async def get_paper_details(self, paper_id: str) -> Dict[str, Any]:
        """
        Get detailed information about a paper

        Args:
            paper_id: Semantic Scholar paper ID

        Returns:
            Dict with paper details
        """
        await self._check_rate_limit()

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                url = f"{self.BASE_URL}/paper/{paper_id}"
                params = {
                    "fields": "citationCount,influentialCitationCount,title,year,authors,venue,publicationTypes"
                }

                response = await self._get(client, url, params)

                if response.status_code == 200:
                    return response.json()
                else:
                    return {}

        except Exception as e:
            self.logger.error(f"Error fetching paper details: {e}")
            return {}


# Example usage
async def main():
    """Example of using SemanticScholarClient"""

    logging.basicConfig(level=logging.INFO)

    # Initialize without API key (rate limited)
    client = SemanticScholarClient({})

    # Test with NumPy paper
    print("Testing with NumPy paper DOI...")
    result = await client.get_citations(doi="10.1038/s41586-020-2649-2")
    print(f"Citations: {result.get('citation_count')}")
    print(f"Title: {result.get('title')}")

    # Test mentions
    print("\nSearching for papers mentioning NumPy...")
    mentions = await client.get_mentions("NumPy")
    print(f"Papers mentioning NumPy: {mentions}")


if __name__ == "__main__":
    asyncio.run(main())
