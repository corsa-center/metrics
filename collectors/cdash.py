"""
Does a package's CDash project publish clang-tidy metrics?

The dashboard shows a "Code Complexity Metrics" link, and loads a
project's CDash builds on explore/project-metrics/, only for repositories
whose intReposInfo.json entry has clangTidyMetrics set. This answers that
question for a package with a `cdash` URL; the orchestrator records it as
metrics.json's metadata `clang_tidy_metrics`, and tools/dashboard_data.py
turns it into the flag.

Ported from the dashboard's former _explore/scripts/cdash_client.py
(corsa-center/dashboard@01dad123): a project counts as publishing them if
any of its recent builds has a file attached.
"""

import json
import logging
from typing import Optional
from urllib.parse import parse_qs, urlsplit

import httpx

from forge.base import RetryingTransport

logger = logging.getLogger(__name__)

RECENT_BUILDS = 200


def graphql_endpoint(cdash_url: str) -> str:
    parts = urlsplit(cdash_url)
    return f"{parts.scheme}://{parts.netloc}/graphql"


def project_name(cdash_url: str) -> Optional[str]:
    return parse_qs(urlsplit(cdash_url).query).get("project", [None])[0]


def builds_query(project: str, order_by: bool) -> str:
    # Older CDash instances (cdash.spack.io) reject `orderBy` on builds.
    order = ", orderBy: [{ column: SUBMISSION_TIME, order: DESC }]" if order_by else ""
    return (
        f"query {{ project(name: {json.dumps(project)}) {{ "
        f"builds(first: {RECENT_BUILDS}{order}) {{ "
        f"edges {{ node {{ files {{ edges {{ node {{ id }} }} }} }} }} }} }} }}"
    )


async def clang_tidy_metrics(cdash_url: str, timeout: float = 30.0) -> Optional[bool]:
    """True if any of the project's RECENT_BUILDS most recent builds has a
    file attached, False if none has. None when that isn't known: no
    `project` in the URL, CDash unreachable or erroring, or a project it
    doesn't recognise -- so the caller leaves the key out and an earlier
    day's answer is kept.
    """
    project = project_name(cdash_url)
    if not project:
        logger.warning(f"CDASH-GAP no ?project= in {cdash_url}")
        return None
    endpoint = graphql_endpoint(cdash_url)
    async with httpx.AsyncClient(timeout=timeout, transport=RetryingTransport()) as client:
        for order_by in (True, False):
            try:
                response = await client.post(
                    endpoint,
                    json={"query": builds_query(project, order_by)},
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError) as e:
                logger.warning(f"CDASH-GAP {endpoint} project={project}: {e!r}")
                return None
            if data.get("errors"):
                continue
            found = (data.get("data") or {}).get("project")
            if found is None:
                logger.warning(f"CDASH-GAP {endpoint} has no project {project!r}")
                return None
            edges = ((found.get("builds") or {}).get("edges")) or []
            return any(((edge.get("node") or {}).get("files") or {}).get("edges") for edge in edges)
    logger.warning(f"CDASH-GAP {endpoint} project={project}: query rejected with and without orderBy")
    return None
