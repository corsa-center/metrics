"""GitLab-flavored forge: implements the same semantic interface as
forge/github.py's GitHubForge, against GitLab's REST API v4.

Every method here exists because a migrated collector calls it through
`self.forge`; see forge/github.py's module docstring and each method's own
docstring there for what the normalized shape means and why. This module
adds GitLab-specific notes only where GitLab's data model genuinely differs
from GitHub's -- see especially:

  - `issues`/`pull_requests`: GitLab has no `author_association`, so
    `is_outsider` is computed from a cached project-members lookup instead.
  - `commit_participation`/`contributor_weekly_stats`: GitHub's two stats
    endpoints have no GitLab equivalent; both are derived here from the
    last two years of commits, paged until the window is covered.
  - `ci_workflows`/`ci_workflow_runs`: GitLab has no per-named-workflow-file
    breakdown the way GitHub Actions does (a GitLab pipeline isn't
    attributed to one of several workflow files) -- `ci_workflows` always
    returns [], a real answer, not a gap.
  - `deployment_succeeded`: GitLab's deployment list already includes each
    deployment's outcome inline, unlike GitHub's separate statuses_url
    follow-up -- deployments() smuggles the status string through that same
    field name so no second request is needed.
  - `count_issues`: GitLab's issues API ANDs the labels in one request,
    so each label is listed separately and the issue numbers unioned (an
    issue with two matching labels counts once). GitLab has no "Bug"-style
    issue types (its types are issue/incident/test case/task), so a count
    by issue type is a confirmed 0, which lets callers fall back to labels.
  - `issues_closed_between`: the API can't filter by close date; closed
    issues updated since the window opened are paged and filtered by
    closed_at, giving up (None) past a page cap.
  - `pages_url`: best-effort gitlab.io URL pattern, correct for gitlab.com,
    unverified for self-hosted instances (which often serve Pages from a
    separately configured wildcard domain this forge has no way to know).
  - `contributors`: GitLab counts only the newest 2,000 non-merge commits
    (see CONTRIBUTOR_COMMIT_WINDOW), not the whole history.
  - `repo_tree`: GitLab's tree API carries no blob sizes, so every size is
    None (unknown), never 0.
  - Anonymous requests: gitlab.com and gitlab.kitware.com answer 401 for
    issue notes and project members without a token. Those reads are gaps
    (issue_comments returns COLLECTION_GAP, is_outsider is None), not "no
    comments" and "nobody is a member".
"""

import asyncio
import base64
import httpx
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from forge.base import COLLECTION_GAP, is_release_tag, get_default_repo_info
from forge.interface import Forge

logger = logging.getLogger(__name__)

# The tree feeds RepoTree, which most file checks now go through, so a
# truncated tree turns into false "absent" results. ParaView's tree is ~12k
# entries (120 pages); this covers 30k. RepoTree.fetch caches the result
# per package, so the cost is paid once, not once per collector.
_MAX_TREE_PAGES = 300
# Paging cap for counting issues by listing them (count_issues with labels,
# issues_closed_between): 2,000 issues per query.
_MAX_ISSUE_COUNT_PAGES = 20
# Commit history behind commit_participation/contributor_weekly_stats: the
# last 104 weeks, paged until the window is covered. The busiest GitLab
# project in the portfolio has ~14,000 commits in two years (140 pages); the
# cap only guards against runaway paging, and hitting it is reported.
_HISTORY_WEEKS = 104
_MAX_HISTORY_PAGES = 400
_HISTORY_PAGE_BATCH = 5
# Project members, for is_outsider (Kitware's groups run to hundreds).
_MAX_MEMBER_PAGES = 20

# GitLab's license.key comes from the same licensee detector GitHub uses, so
# its keys map onto the spdx_id GitHub would report for the same license.
# A key not listed here keeps spdx_id None, so callers fall back to reading
# the license text rather than trusting a guessed id.
_LICENSE_KEY_TO_SPDX = {
    "0bsd": "0BSD", "afl-3.0": "AFL-3.0", "agpl-3.0": "AGPL-3.0",
    "apache-2.0": "Apache-2.0", "artistic-2.0": "Artistic-2.0",
    "blueoak-1.0.0": "BlueOak-1.0.0", "bsd-2-clause": "BSD-2-Clause",
    "bsd-2-clause-patent": "BSD-2-Clause-Patent", "bsd-3-clause": "BSD-3-Clause",
    "bsd-3-clause-clear": "BSD-3-Clause-Clear", "bsd-4-clause": "BSD-4-Clause",
    "bsl-1.0": "BSL-1.0", "cc-by-4.0": "CC-BY-4.0", "cc-by-sa-4.0": "CC-BY-SA-4.0",
    "cc0-1.0": "CC0-1.0", "cecill-2.1": "CECILL-2.1", "ecl-2.0": "ECL-2.0",
    "epl-1.0": "EPL-1.0", "epl-2.0": "EPL-2.0", "eupl-1.1": "EUPL-1.1",
    "eupl-1.2": "EUPL-1.2", "gpl-2.0": "GPL-2.0", "gpl-3.0": "GPL-3.0",
    "isc": "ISC", "lgpl-2.1": "LGPL-2.1", "lgpl-3.0": "LGPL-3.0",
    "lppl-1.3c": "LPPL-1.3c", "mit": "MIT", "mit-0": "MIT-0", "mpl-2.0": "MPL-2.0",
    "ms-pl": "MS-PL", "ms-rl": "MS-RL", "mulanpsl-2.0": "MulanPSL-2.0",
    "ncsa": "NCSA", "odbl-1.0": "ODbL-1.0", "ofl-1.1": "OFL-1.1",
    "osl-3.0": "OSL-3.0", "postgresql": "PostgreSQL", "unlicense": "Unlicense",
    "upl-1.0": "UPL-1.0", "vim": "Vim", "wtfpl": "WTFPL", "zlib": "Zlib",
    "other": "NOASSERTION",
}


def _spdx_from_key(key: Optional[str]) -> Optional[str]:
    return _LICENSE_KEY_TO_SPDX.get((key or "").lower())

# GitLab issue/MR states that read as "closed" in GitHub's two-state model
# (GitHub represents "merged" as state=closed + a populated merged_at,
# not a third state value).
_CLOSED_STATES = {"closed", "merged", "locked"}


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _iso_z(value: datetime) -> str:
    """UTC ISO-8601 with a Z suffix, the form GitLab's date filters take."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_GITLAB_CI_FILE = ".gitlab-ci.yml"

# `- local: path.yml` / `local: "/path.yml"` entries in an include: block.
_LOCAL_INCLUDE_RE = re.compile(r"""\blocal:\s*["']?([^"'\s#]+\.ya?ml)""")


class GitLabForge(Forge):
    """Provides shared GitLab API v4 utilities for ecosystem/quality collectors."""

    #: Short platform identifier some external services (Codecov) key their
    #: own URLs by. Unverified against Codecov's actual v2 API convention
    #: for GitLab specifically (their docs are clearest about "github";
    #: "gitlab" is used here as the more likely match over the terser "gl"
    #: some of their older docs use) -- test_coverage.py's Codecov call for
    #: a real GitLab package should confirm this before relying on it.
    platform = "gitlab"

    display_name = "GitLab"

    #: GitLab's contributors endpoint tallies only the newest 2,000
    #: non-merge commits on the default branch (Repository#contributors in
    #: GitLab's source), so on a busy project its counts cover months, not
    #: the whole history. See Forge.CONTRIBUTOR_COMMIT_WINDOW.
    CONTRIBUTOR_COMMIT_WINDOW = 2000

    PLATFORM_PATHS = {
        "codeowners": [".gitlab/CODEOWNERS"],
        "issue_templates": [".gitlab/issue_templates"],
        "change_request_templates": [".gitlab/merge_request_templates"],
        "dependency_automation": [".gitlab/renovate.json"],
        # GitLab SAST is enabled by an include inside .gitlab-ci.yml rather
        # than a dedicated file, so it is found by scanning CI content.
        "security_scan_workflows": [],
    }

    def __init__(self, token: Optional[str] = None, api_base: str = "https://gitlab.com/api/v4"):
        self.api_base = api_base.rstrip("/")
        #: The code-hosting website's hostname, needed by external services
        #: (OpenSSF Scorecard) that key their URLs by it. Unlike GitHub,
        #: GitLab's web and API hosts are normally the same value, so this
        #: is derived from api_base rather than hardcoded -- correct for
        #: both gitlab.com and a self-hosted instance's own domain.
        self.host = urlparse(self.api_base).netloc
        self.headers: Dict[str, str] = {"Accept": "application/json"}
        if token:
            self.headers["PRIVATE-TOKEN"] = token
        # Per-instance, per-ref cache: project membership is fetched once
        # per collect() call (one forge instance) even though issues() and
        # pull_requests() may both need it. Not shared across collectors or
        # packages -- matches the existing per-instance-only caching this
        # codebase already accepts elsewhere (only the repo-info dedup in
        # forge/base.py is deliberately module-level/cross-instance).
        self._members_cache: Dict[str, Optional[set]] = {}
        self._history_cache: Dict[str, "asyncio.Task"] = {}

    def _project_path(self, ref: str) -> str:
        """URL-encoded project ID for GitLab's API paths. `ref` may contain
        nested subgroups (e.g. "group/subgroup/project"), unlike GitHub's
        fixed two-segment owner/repo -- encoded as one path segment either
        way, per GitLab's own API convention."""
        return quote(ref, safe="")

    async def _gitlab_get(
        self, client: httpx.AsyncClient, path: str, params: Optional[dict] = None
    ):
        """GET a GitLab API path (relative to api_base) and return the
        parsed JSON body, None for a confirmed 404, or COLLECTION_GAP if we
        couldn't actually tell (rate limit, network error, other non-2xx).
        Same contract as forge/github.py's _github_get.
        """
        url = f"{self.api_base}{path}"
        try:
            response = await client.get(url, headers=self.headers, params=params)
        except Exception as e:
            logger.warning(f"COLLECTION-GAP url={url} status=exception reason={e!r}")
            return COLLECTION_GAP
        if response.status_code == 200:
            return response.json()
        if response.status_code == 404:
            return None
        return COLLECTION_GAP

    # ---------------------------------------------------------------- #
    # Semantic interface -- see forge/github.py for the contract each
    # method promises; notes here cover only GitLab-specific behavior.
    # ---------------------------------------------------------------- #

    def extract_ref(self, repo_url: str) -> Optional[str]:
        """Return the full namespace path ("group/subgroup/project") for a
        repo_url on this forge's own host, or None if it isn't one.

        Deliberately checks against self.host (the specific instance this
        forge was constructed for) rather than matching "gitlab.com"
        generically -- a self-hosted forge must not silently accept a
        gitlab.com URL, or vice versa.
        """
        if not repo_url:
            return None
        url = repo_url.rstrip("/")
        if url.endswith(".git"):
            url = url[: -len(".git")]
        for prefix in (f"https://{self.host}/", f"http://{self.host}/", f"git@{self.host}:"):
            if url.startswith(prefix):
                path = url[len(prefix):]
                return path or None
        return None

    async def repo_info(self, client: httpx.AsyncClient, ref: str):
        """Normalized repository info -- see GitHubForge.repo_info for the
        canonical key list. GitLab-specific mapping notes:

        - `watchers`: GitLab's API does not expose a subscriber/watcher
          count publicly -- always 0, a real answer, not a gap.
        - `homepage`/`language`: no equivalent field on the base project
          object -- always None.
        - `has_discussions`: GitLab has no Discussions feature -- always
          False.
        - `has_pages`: derived from pages_access_level when present.
        - `updated_at`/`pushed_at`: both map to GitLab's single
          last_activity_at -- GitLab doesn't distinguish "metadata changed"
          from "code pushed" the way GitHub does.
        - `license.spdx_id`: mapped from GitLab's license.key through
          _LICENSE_KEY_TO_SPDX; None for a key not in that table, so
          callers fall through to content-based detection instead of a
          guessed id.
        - `owner_avatar_url`: the namespace's avatar.
        - `owner_is_organization`: True when the project's namespace is a
          group, GitLab's counterpart of a GitHub organization.
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}",
            params={"license": "true", "statistics": "true"},
        )
        if data is COLLECTION_GAP or data is None:
            return data
        license_data = data.get("license") or {}
        statistics = data.get("statistics") or {}
        pages_level = data.get("pages_access_level")
        repo_info = get_default_repo_info()
        repo_info["stars"] = data.get("star_count", 0)
        repo_info["forks"] = data.get("forks_count", 0)
        repo_info["open_issues"] = data.get("open_issues_count", 0)
        repo_info["description"] = data.get("description")
        repo_info["has_wiki"] = bool(data.get("wiki_enabled"))
        repo_info["has_pages"] = pages_level not in (None, "disabled")
        repo_info["archived"] = bool(data.get("archived"))
        repo_info["size_kb"] = round(statistics.get("repository_size", 0) / 1024) if statistics else 0
        repo_info["created_at"] = data.get("created_at")
        repo_info["updated_at"] = data.get("last_activity_at")
        repo_info["pushed_at"] = data.get("last_activity_at")
        repo_info["default_branch"] = data.get("default_branch") or "HEAD"
        repo_info["license"] = {
            "spdx_id": _spdx_from_key(license_data.get("key")),
            "name": license_data.get("name"),
            "key": license_data.get("key")
        } if license_data else None
        repo_info["topics"] = data.get("topics") or data.get("tag_list") or []
        avatar = (data.get("namespace") or {}).get("avatar_url")
        if avatar and avatar.startswith("/"):
            # Uploaded avatars come back host-relative.
            avatar = f"https://{self.host}{avatar}"
        repo_info["owner_avatar_url"] = avatar
        repo_info["parent"] = (data.get("forked_from_project") or {}).get("path_with_namespace")
        repo_info["full_name"] = data.get("path_with_namespace")
        kind = (data.get("namespace") or {}).get("kind")
        if kind in ("group", "user"):
            repo_info["owner_is_organization"] = kind == "group"
        return repo_info

    async def file_metadata(self, client: httpx.AsyncClient, ref: str, path: str):
        """Like GitHubForge.file_metadata. GitLab's Files API returns
        base64 content directly (no separate download_url), so download_url
        is built from GitLab's raw-file route (/-/raw/<ref>/<path>), the
        equivalent of GitHub's raw.githubusercontent.com URL. Callers such
        as community_health fetch it directly for a content preview.
        """
        data = await self._gitlab_get(
            client,
            f"/projects/{self._project_path(ref)}/repository/files/{quote(path, safe='')}",
            params={"ref": "HEAD"},
        )
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if data is None:
            return None
        branch = data.get('ref', 'HEAD')
        html_url = f"https://{self.host}/{ref}/-/blob/{branch}/{path}"
        return {
            "html_url": html_url,
            "size": data.get("size", 0),
            "download_url": f"https://{self.host}/{ref}/-/raw/{branch}/{path}",
        }

    async def license(self, client: httpx.AsyncClient, ref: str):
        """Detected license metadata -- see GitHubForge.license.

        GitLab's license is project-level metadata (from repo_info's
        ?license=true), not tied to a specific file the way GitHub's
        License API is -- file_path/html_url/size/download_url are all
        best-effort placeholders (the LICENSE file is assumed to exist at
        the conventional path when one is detected), not confirmed via a
        real file lookup. `text` is unavailable at this layer (GitLab's
        project license field doesn't include the file's own content) --
        callers wanting the raw text need a separate file_content() call
        against a guessed path, same as licensing.py's own manual-scan
        fallback already does for GitHub.
        """
        info = await self.repo_info(client, ref)
        if info is COLLECTION_GAP or info is None:
            return info
        license_data = info.get("license")
        if not license_data or not license_data.get("key"):
            return None
        return {
            "file_path": "LICENSE",
            "html_url": f"https://{self.host}/{ref}/-/blob/HEAD/LICENSE",
            "size": 0,
            "download_url": "",
            "spdx_id": license_data.get("spdx_id"),
            "key": license_data.get("key", "unknown"),
            "name": license_data.get("name", "Unknown"),
            "text": "",
        }

    async def file_content(self, client: httpx.AsyncClient, ref: str, path: str):
        """Decoded text content of an arbitrary file -- see GitHubForge.file_content."""
        data = await self._gitlab_get(
            client,
            f"/projects/{self._project_path(ref)}/repository/files/{quote(path, safe='')}",
            params={"ref": "HEAD"},
        )
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if data is None:
            return None
        content = data.get("content", "")
        encoding = data.get("encoding", "base64")
        if encoding == "base64":
            return base64.b64decode(content).decode("utf-8", "replace")
        return content

    async def readme(self, client: httpx.AsyncClient, ref: str):
        """Decoded README text -- see GitHubForge.readme.

        GitLab has no dedicated "readme" endpoint that resolves the
        filename variant the way GitHub's does -- README.md is tried
        first (the overwhelming convention), falling back to a project-info
        lookup's `readme_url` if present.
        """
        text = await self.file_content(client, ref, "README.md")
        if text is not None and text is not COLLECTION_GAP:
            return text
        if text is COLLECTION_GAP:
            return COLLECTION_GAP
        info = await self._gitlab_get(client, f"/projects/{self._project_path(ref)}")
        if info is COLLECTION_GAP:
            return COLLECTION_GAP
        readme_url = (info or {}).get("readme_url")
        if not readme_url:
            return None
        filename = readme_url.rsplit("/", 1)[-1]
        if filename == "README.md":
            return None  # already confirmed absent above
        return await self.file_content(client, ref, filename)

    async def releases(
        self, client: httpx.AsyncClient, ref: str, *, per_page: int = 30, page: int = 1
    ):
        """List releases -- see GitHubForge.releases.

        GitLab's Releases API already spells `tag_name`/`released_at` (not
        `published_at`) -- `published_at` is added as an alias here so
        every caller that reads GitHub's field name keeps working
        unchanged, same normalize-once principle as everywhere else.

        `assets` is reshaped too: GitLab returns a dict
        ({count, sources, links}) where GitHub returns a list of uploaded
        files. Only `links` (attached release files) correspond to GitHub's
        assets -- `sources` are the auto-generated source archives, which
        GitHub's assets list also omits -- so each link becomes a
        {name, browser_download_url} item.
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/releases",
            params={"per_page": per_page, "page": page},
        )
        if data is COLLECTION_GAP or data is None:
            return data
        for r in data:
            r.setdefault("published_at", r.get("released_at"))
            r["assets"] = self._normalize_release_assets(r.get("assets"))
        return data

    @staticmethod
    def _normalize_release_assets(assets: Any) -> List[Dict[str, Any]]:
        """Map GitLab's release `assets` dict onto GitHub's list shape."""
        if isinstance(assets, list):
            return assets
        if not isinstance(assets, dict):
            return []
        return [
            {
                "name": link.get("name"),
                "browser_download_url": link.get("direct_asset_url") or link.get("url", ""),
            }
            for link in assets.get("links") or []
            if isinstance(link, dict)
        ]

    async def tags(
        self, client: httpx.AsyncClient, ref: str, *, per_page: int = 30, page: int = 1
    ):
        """List tags -- see GitHubForge.tags. GitLab's Tags API already
        spells `name` the same way."""
        return await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/tags",
            params={"per_page": per_page, "page": page},
        )

    async def commits(
        self, client: httpx.AsyncClient, ref: str, *,
        per_page: int = 100, page: int = 1,
        since: Optional[str] = None, until: Optional[str] = None,
        path: Optional[str] = None,
    ):
        """List commits -- see GitHubForge.commits for the normalized shape.

        GitLab's commit object is already flat (author_name/author_email/
        authored_date/committer_name/committed_date at the top level, no
        nesting) -- `author_identity` uses author_name since GitLab commits
        carry no GitHub-account-style login the way a GitHub commit's
        top-level `author.login` sometimes does.
        """
        params: Dict[str, Any] = {"per_page": per_page, "page": page}
        if since:
            params["since"] = since
        if until:
            params["until"] = until
        if path:
            params["path"] = path
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/commits", params=params
        )
        if data is COLLECTION_GAP or data is None:
            return data
        out = []
        for c in data:
            message = c.get("message") or c.get("title") or ""
            out.append({
                "sha": c.get("id"),
                "message": message,
                "subject": c.get("title") or message.split("\n")[0],
                "author_identity": c.get("author_name"),
                # contributors() groups by author name too, so the name is
                # the key that matches its `identity`.
                "author_account": c.get("author_name"),
                "date": c.get("authored_date"),
                "committer_date": c.get("committed_date"),
            })
        return out

    async def _commit_history(self, client: httpx.AsyncClient, ref: str):
        """Commits from the last _HISTORY_WEEKS weeks as (commits, complete),
        or COLLECTION_GAP if none could be read. Shared by
        commit_participation and contributor_weekly_stats, which
        active_maintenance runs side by side, so the window is paged once.

        `complete` is False when paging stopped before the window's start
        (the page cap, or a failed later page): the commits are then the
        newest part of the window only.
        """
        loop = asyncio.get_running_loop()
        cached = self._history_cache.get(ref)
        if cached is None or cached.get_loop() is not loop:
            cached = loop.create_task(self._fetch_commit_history(client, ref))
            self._history_cache[ref] = cached
        return await asyncio.shield(cached)

    async def _fetch_commit_history(self, client: httpx.AsyncClient, ref: str):
        since = (datetime.now(timezone.utc) - timedelta(weeks=_HISTORY_WEEKS)).isoformat()
        commits: List[Dict[str, Any]] = []
        for first in range(1, _MAX_HISTORY_PAGES + 1, _HISTORY_PAGE_BATCH):
            pages = range(first, min(first + _HISTORY_PAGE_BATCH, _MAX_HISTORY_PAGES + 1))
            batches = await asyncio.gather(*[
                self.commits(client, ref, since=since, per_page=100, page=p) for p in pages
            ])
            for batch in batches:
                if batch is COLLECTION_GAP or batch is None:
                    if not commits:
                        return COLLECTION_GAP
                    logger.warning(f"Commit history for {ref} stopped at a failed page; partial")
                    return commits, False
                commits.extend(batch)
                if len(batch) < 100:
                    return commits, True
        logger.warning(f"Commit history for {ref} exceeds {_MAX_HISTORY_PAGES * 100} commits "
                       f"in {_HISTORY_WEEKS} weeks; only the newest are counted")
        return commits, False

    async def dir_listing(self, client: httpx.AsyncClient, ref: str, path: str = ""):
        """Entries directly in a directory -- see GitHubForge.dir_listing.

        GitLab's repository tree API paginates rather than returning
        everything for a directory in one call the way GitHub's Contents
        API does; one page of 100 is used since every current caller
        (community_health.py's doc-directory listings, reliability.py's
        flag-file directories) only scans conventional, small directories.
        `html_url` is constructed rather than returned by the API.
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/tree",
            params={"path": path, "per_page": 100},
        )
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if not isinstance(data, list):
            return []
        return [
            {
                "name": e["name"],
                "path": e.get("path", e["name"]),
                "html_url": f"https://{self.host}/{ref}/-/blob/HEAD/{e.get('path', e['name'])}",
                "size": 0,  # GitLab's tree API doesn't include blob size
                "type": "file" if e.get("type") == "blob" else "dir",
            }
            for e in data
        ]

    async def ci_config_files(self, client: httpx.AsyncClient, ref: str):
        """.gitlab-ci.yml plus the local files it includes (see Forge).

        Large projects split CI across included files -- ParaView keeps its
        OS-specific jobs in .gitlab/os-linux.yml etc. -- so a scan of the root
        file alone misses most of it. Only `local:` includes are followed, one
        level deep; wildcard includes are skipped.
        """
        root = await self.file_content(client, ref, _GITLAB_CI_FILE)
        if root is COLLECTION_GAP:
            return COLLECTION_GAP
        if root is None:
            return []

        def entry(path: str, primary: bool) -> Dict[str, Any]:
            return {
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "html_url": f"https://{self.host}/{ref}/-/blob/HEAD/{path}",
                "primary": primary,
            }

        files = [entry(_GITLAB_CI_FILE, True)]
        seen = {_GITLAB_CI_FILE}
        for match in _LOCAL_INCLUDE_RE.finditer(root):
            path = match.group(1).lstrip("/")
            if "*" in path or path in seen:
                continue
            seen.add(path)
            files.append(entry(path, False))
        return files

    async def contributors(
        self, client: httpx.AsyncClient, ref: str, *, per_page: int = 100, page: int = 1
    ):
        """List contributors -- see GitHubForge.contributors.

        GitLab aggregates by commit author name/email, with no user
        identity at all (unlike GitHub, which at least sometimes resolves
        a real account) -- `identity` here is a free-text name, an even
        weaker grouping key than GitHub's already-opaque one. Callers must
        not assume it's a real, stable account identifier on either forge.
        Counts cover the newest CONTRIBUTOR_COMMIT_WINDOW commits only.
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/contributors",
            params={"per_page": per_page, "page": page},
        )
        if data is COLLECTION_GAP or data is None:
            return data
        return [
            {"identity": c.get("name"), "commit_count": c.get("commits", 0)}
            for c in data
        ]

    async def first_commit_date(self, client: httpx.AsyncClient, ref: str):
        """ISO date of the repository's oldest commit -- see
        GitHubForge.first_commit_date.

        GitLab's commits API has no oldest-first order (it ignores `sort`)
        and sends no X-Total/last-page headers, so the date is found by
        bisecting `until`: `until=D&per_page=1` is non-empty exactly when a
        commit is dated at or before D. About 16 one-commit requests narrow
        the oldest commit to a day; that day's commits are then listed and
        the earliest taken. Dates are committer dates, like GitHub's.
        """
        path = f"/projects/{self._project_path(ref)}/repository/commits"

        async def newest(**window):
            params = {"per_page": 1}
            params.update({k: _iso_z(v) for k, v in window.items()})
            return await self._gitlab_get(client, path, params=params)

        data = await newest()
        if data is COLLECTION_GAP or not data:
            return data if data is COLLECTION_GAP else None
        hi = _parse_iso(data[0].get("committed_date"))
        if hi is None:
            return COLLECTION_GAP
        # Invariant: some commit is dated <= hi; none is dated <= lo.
        lo = datetime(1970, 1, 1, tzinfo=timezone.utc)
        precision = timedelta(days=1)
        while True:
            if hi - lo <= precision:
                span = await self._gitlab_get(
                    client, path, params={"since": _iso_z(lo), "until": _iso_z(hi), "per_page": 100})
                if span is COLLECTION_GAP:
                    return COLLECTION_GAP
                dates = [d for d in (_parse_iso(c.get("committed_date")) for c in span or []) if d]
                # A full page could hide older commits (a history import
                # stamping hundreds of commits in one day): narrow further.
                if len(span or []) < 100 or precision <= timedelta(minutes=1):
                    return _iso_z(min(dates)) if dates else _iso_z(hi)
                precision = timedelta(minutes=1)
                continue
            mid = lo + (hi - lo) / 2
            data = await newest(until=mid)
            if data is COLLECTION_GAP:
                return COLLECTION_GAP
            if data:
                found = _parse_iso(data[0].get("committed_date"))
                hi = min(found, mid) if found else mid
            else:
                lo = mid

    async def commit_participation(self, client: httpx.AsyncClient, ref: str):
        """Weekly commit counts for the last 52 weeks -- see
        GitHubForge.commit_participation.

        Derived from the paged commit history (see _commit_history), so the
        counts cover the whole year however busy the project is. If paging
        stopped short of the year, `truncated` is True and the counts are a
        lower bound. "owner" (the repo-owner-authored subset GitHub's
        endpoint separates out) has no clean GitLab signal and is always
        empty -- every current caller (active_maintenance.py) only reads
        "all".
        """
        history = await self._commit_history(client, ref)
        if history is COLLECTION_GAP or not history[0]:
            return {}
        commits, complete = history
        now = datetime.now(timezone.utc)
        buckets = [0] * 52
        oldest = None
        for c in commits:
            date = _parse_iso(c.get("committer_date") or c.get("date"))
            if not date:
                continue
            oldest = date if oldest is None else min(oldest, date)
            weeks_ago = int((now - date).days / 7)
            if 0 <= weeks_ago < 52:
                buckets[51 - weeks_ago] += 1
        result: Dict[str, Any] = {"all": buckets, "owner": []}
        if not complete and (oldest is None or (now - oldest).days < 52 * 7):
            result["truncated"] = True
        return result

    async def contributor_weekly_stats(self, client: httpx.AsyncClient, ref: str):
        """Per-contributor weekly commit history for the last two years --
        see GitHubForge.contributor_weekly_stats.

        Derived from the paged commit history (see _commit_history), grouped
        by author_identity (a free-text name -- see contributors()'s caveat)
        into 104 weekly buckets, matching the shape active_maintenance.py's
        abandonment analysis reads ({"weeks": [{"c": count}, ...]} per
        contributor). [] when the history didn't reach back two years:
        the earlier year would be undercounted, and that analysis compares
        the two years.
        """
        history = await self._commit_history(client, ref)
        if history is COLLECTION_GAP or not history[0]:
            return []
        commits, complete = history
        if not complete:
            return []
        now = datetime.now(timezone.utc)
        by_author: Dict[str, List[int]] = {}
        for c in commits:
            identity = c.get("author_identity")
            date = _parse_iso(c.get("committer_date") or c.get("date"))
            if not identity or not date:
                continue
            weeks_ago = int((now - date).days / 7)
            if 0 <= weeks_ago < 104:
                by_author.setdefault(identity, [0] * 104)[103 - weeks_ago] += 1
        return [{"author": {"login": ident}, "weeks": [{"c": n} for n in weeks]}
                for ident, weeks in by_author.items()]

    async def ci_runs(
        self, client: httpx.AsyncClient, ref: str, *,
        branch: Optional[str] = None, status: Optional[str] = None,
        per_page: int = 100, page: int = 1,
    ):
        """CI runs (GitLab pipelines) -- see GitHubForge.ci_runs.

        GitHub Actions' status vocabulary ("failure") is translated to
        GitLab's ("failed") for the `status` filter; GitLab's own status
        already doubles as GitHub's status+conclusion combined (a
        terminal "success"/"failed" rather than "completed" + a separate
        conclusion), so both output keys are set to the same value.
        """
        params: Dict[str, Any] = {"per_page": per_page, "page": page}
        if branch:
            params["ref"] = branch
        if status:
            params["status"] = {"failure": "failed"}.get(status, status)
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/pipelines", params=params
        )
        if data is COLLECTION_GAP or data is None:
            return data
        return [
            {
                "status": p.get("status"),
                "conclusion": p.get("status"),
                "created_at": p.get("created_at"),
                "updated_at": p.get("updated_at"),
            }
            for p in data
        ]

    async def ci_workflows(self, client: httpx.AsyncClient, ref: str):
        """No GitLab equivalent -- see module docstring. Always [], a real
        answer (not a gap): GitLab pipelines aren't attributed to named
        workflow files the way GitHub Actions runs are."""
        return []

    async def ci_workflow_runs(
        self, client: httpx.AsyncClient, ref: str, workflow_id: Any, *, per_page: int = 100
    ):
        """No GitLab equivalent -- see ci_workflows(). Never actually
        called in practice since ci_workflows() always returns []."""
        return []

    async def deployments(
        self, client: httpx.AsyncClient, ref: str, *, per_page: int = 100, page: int = 1
    ):
        """Deployments -- see GitHubForge.deployments.

        GitLab's deployment list already includes each deployment's own
        outcome inline (unlike GitHub, which needs a separate statuses_url
        follow-up) -- that status string is smuggled through the
        statuses_url field so deployment_succeeded() below can answer
        without a second request.
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/deployments",
            params={"per_page": per_page, "page": page, "order_by": "created_at", "sort": "desc"},
        )
        if data is COLLECTION_GAP or data is None:
            return data
        return [{"created_at": d.get("created_at"), "statuses_url": d.get("status")} for d in data]

    async def deployment_succeeded(self, client: httpx.AsyncClient, statuses_url: str) -> bool:
        """Whether a deployment succeeded -- see GitHubForge.deployment_succeeded.

        `statuses_url` here is actually the GitLab deployment's own status
        string (see deployments() above), not a URL -- no HTTP request is
        made at all.
        """
        return statuses_url == "success"

    async def pr_reviews(
        self, client: httpx.AsyncClient, ref: str, number: int, *, per_page: int = 1
    ):
        """Reviews on a merge request -- see GitHubForge.pr_reviews.

        GitLab's review model is approvals, not a list of discrete review
        events -- the approvals endpoint returns one object per MR, not a
        list. Normalized to a list of its approved_by entries so
        `bool(reviews)` (the only thing any current caller checks) still
        means the same thing: "has at least one approval."
        """
        data = await self._gitlab_get(
            client,
            f"/projects/{self._project_path(ref)}/merge_requests/{number}/approvals",
        )
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if data is None:
            return None
        return data.get("approved_by", []) or []

    async def _issue_iids(self, client: httpx.AsyncClient, ref: str, params: Dict[str, Any]):
        """iids of every issue matching params, or None past the page cap or
        on any failure (a partial set would undercount)."""
        iids: set = set()
        for page in range(1, _MAX_ISSUE_COUNT_PAGES + 1):
            data = await self._gitlab_get(
                client, f"/projects/{self._project_path(ref)}/issues",
                params={**params, "per_page": 100, "page": page},
            )
            if not isinstance(data, list):
                return None
            iids.update(i.get("iid") for i in data)
            if len(data) < 100:
                return iids
        logger.warning(f"Issue count for {ref} exceeds {_MAX_ISSUE_COUNT_PAGES * 100}; not collected")
        return None

    async def count_issues(
        self, client: httpx.AsyncClient, ref: str, *,
        state: Optional[str] = None,
        labels: Optional[List[str]] = None,
        issue_types: Optional[List[str]] = None,
        created_after: Optional[str] = None,
        created_before: Optional[str] = None,
    ) -> Optional[int]:
        """See Forge.count_issues and the module docstring."""
        if issue_types:
            return 0
        params: Dict[str, Any] = {}
        if state:
            params["state"] = {"open": "opened"}.get(state, state)
        if created_after:
            params["created_after"] = f"{created_after}T00:00:00Z"
        if created_before:
            params["created_before"] = f"{created_before}T23:59:59Z"
        if not labels:
            # One request; the total is in the X-Total header (omitted by
            # GitLab for very large result sets, then counted by paging).
            url = f"{self.api_base}/projects/{self._project_path(ref)}/issues"
            try:
                resp = await client.get(url, headers=self.headers, params={**params, "per_page": 1})
            except Exception as e:
                logger.warning(f"COLLECTION-GAP url={url} status=exception reason={e!r}")
                return None
            if resp.status_code != 200:
                return None
            if resp.headers.get("X-Total"):
                return int(resp.headers["X-Total"])
            iids = await self._issue_iids(client, ref, params)
            return None if iids is None else len(iids)
        union: set = set()
        for label in labels:
            iids = await self._issue_iids(client, ref, {**params, "labels": label})
            if iids is None:
                return None
            union |= iids
        return len(union)

    async def user(self, client: httpx.AsyncClient, login: str):
        """GitLab user profile -- see GitHubForge.user.

        `company`: GitLab's user object has no equivalent field -- always
        absent from the returned dict, so callers' `.get("company")` reads
        None, a real "unknown" rather than a fabricated employer.
        `type`: GitLab has no per-account User/Organization distinction
        (that's expressed at the namespace/group level instead) -- always
        absent, same reasoning.

        GitLab's Users API is list-based (`/users?username=X`), unlike
        GitHub's single-resource `/users/{login}` -- the first (and only
        expected) match is returned to preserve the single-object contract.
        """
        data = await self._gitlab_get(client, "/users", params={"username": login})
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if not data:
            return None
        return data[0]

    async def community_profile(self, client: httpx.AsyncClient, ref: str):
        """No GitLab equivalent -- see GitHubForge.community_profile.
        Always {}, a real answer, not a gap."""
        return {}

    async def repo_tree(self, client: httpx.AsyncClient, ref: str):
        """Whole file layout -- see GitHubForge.repo_tree.

        GitLab's tree API paginates rather than returning everything (with
        a truncation flag) in one call -- paged up to _MAX_TREE_PAGES
        pages of 100 here; `truncated` is set when that cap is hit, same
        meaning as GitHub's own truncation flag (ratios computed from the
        result should be treated as approximate). Every `size` is None:
        GitLab's tree API doesn't report blob sizes, and fetching each
        file's metadata would cost one request per file.
        """
        files: List[Dict[str, Any]] = []
        truncated = False
        for page in range(1, _MAX_TREE_PAGES + 1):
            data = await self._gitlab_get(
                client, f"/projects/{self._project_path(ref)}/repository/tree",
                params={"recursive": "true", "per_page": 100, "page": page},
            )
            if data is COLLECTION_GAP:
                return COLLECTION_GAP if not files else {"files": files, "truncated": True}
            if not data:
                break
            # The tree API carries no blob sizes: None is "unknown", not 0.
            files.extend(
                {"path": e["path"], "size": None}
                for e in data if e.get("type") == "blob"
            )
            if len(data) < 100:
                break
        else:
            truncated = True
        return {"files": files, "truncated": truncated}

    async def languages(self, client: httpx.AsyncClient, ref: str):
        """Language -> relative size -- see GitHubForge.languages.
        GitLab's /languages endpoint already returns this shape directly
        (percentages, not byte counts -- see GitHubForge's caveat)."""
        return await self._gitlab_get(client, f"/projects/{self._project_path(ref)}/languages")

    async def _total(self, client: httpx.AsyncClient, path: str, params: Dict[str, Any]) -> Optional[int]:
        """X-Total of a list endpoint, or None when GitLab omits it (very
        large result sets) or the request fails."""
        url = f"{self.api_base}{path}"
        try:
            resp = await client.get(url, headers=self.headers, params={**params, "per_page": 1})
        except Exception as e:
            logger.warning(f"COLLECTION-GAP url={url} status=exception reason={e!r}")
            return None
        if resp.status_code != 200 or not resp.headers.get("X-Total"):
            return None
        return int(resp.headers["X-Total"])

    async def activity_counts(self, client: httpx.AsyncClient, ref: str):
        """See Forge.activity_counts. GitLab has no mentionable-users
        equivalent, so that is always None."""
        project_path = f"/projects/{self._project_path(ref)}"
        stats = await self._gitlab_get(client, f"{project_path}/issues_statistics")
        if stats is COLLECTION_GAP or stats is None:
            return stats
        counts = (stats.get("statistics") or {}).get("counts") or {}
        mr_path = f"{project_path}/merge_requests"
        mr_open, mr_closed, mr_merged = await asyncio.gather(
            self._total(client, mr_path, {"state": "opened"}),
            self._total(client, mr_path, {"state": "closed"}),
            self._total(client, mr_path, {"state": "merged"}),
        )
        return {
            "pull_requests": {"open": mr_open, "closed": mr_closed, "merged": mr_merged},
            "issues": {"open": counts.get("opened"), "closed": counts.get("closed")},
            "mentionable_users": None,
        }

    async def dependency_graph(self, client: httpx.AsyncClient, ref: str):
        """See Forge.dependency_graph. GitLab's dependency list is an
        Ultimate-tier security feature with no public equivalent -- always
        None."""
        return None

    def raw_url(self, ref: str, path: str) -> str:
        return f"https://{self.host}/{ref}/-/raw/HEAD/{path}"

    def web_url(self, ref: str, path: str, kind: str = "blob") -> str:
        return f"https://{self.host}/{ref}/-/{kind}/HEAD/{path}"

    async def version_tags(self, client: httpx.AsyncClient, ref: str) -> List[Dict[str, Any]]:
        """See Forge.version_tags. GitLab's Tags API lists tags with dates
        directly (annotated-tag `created_at`, else the commit's date), so no
        token is needed, unlike GitHub's GraphQL route."""
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/tags",
            params={"order_by": "updated", "sort": "desc", "per_page": 50},
        )
        if not isinstance(data, list):
            return []
        tags = []
        for t in data:
            name = t.get("name", "")
            if not is_release_tag(name):
                continue
            commit = t.get("commit") or {}
            date = t.get("created_at") or commit.get("committed_date") or commit.get("created_at")
            if date:
                tags.append({"tag_name": name, "published_at": date, "from_tag": True})
        return tags

    async def wiki_has_content(self, client: httpx.AsyncClient, ref: str) -> bool:
        """See Forge.wiki_has_content. The wikis endpoint lists pages; it
        403s/404s when the wiki feature is disabled."""
        data = await self._gitlab_get(client, f"/projects/{self._project_path(ref)}/wikis")
        return isinstance(data, list) and len(data) > 0

    def pages_url(self, ref: str) -> str:
        """Best-effort Pages URL -- see module docstring's caveat about
        self-hosted instances. GitLab's documented pattern for a
        top-level-group project is https://{group}.gitlab.io/{project}/;
        for a nested subgroup, the subgroup path is appended."""
        parts = ref.split("/")
        group, rest = parts[0], parts[1:]
        rest_path = "/".join(rest)
        return f"https://{group}.gitlab.io/{rest_path}/" if rest_path else f"https://{group}.gitlab.io/"

    async def file_exists(self, client: httpx.AsyncClient, ref: str, path: str):
        """Same contract as GitHubForge.file_exists, including directories.

        GitLab's Files API 404s for a directory, where GitHub's Contents API
        returns a listing. So a 404 falls back to the tree API, which lists a
        real directory and 404s for a missing path. Without this, checks like
        "tests/" or ".gitlab/issue_templates" were always confirmed absent.
        """
        data = await self.file_metadata(client, ref, path)
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if data is not None:
            return data["html_url"]
        tree = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/repository/tree",
            params={"path": path, "per_page": 1},
        )
        if tree is COLLECTION_GAP:
            return COLLECTION_GAP
        if isinstance(tree, list) and tree:
            return f"https://{self.host}/{ref}/-/tree/HEAD/{path}"
        return None

    def get_timestamp(self) -> str:
        """Return current UTC timestamp in ISO format."""
        return datetime.now(timezone.utc).isoformat()

    async def _project_members(self, client: httpx.AsyncClient, ref: str) -> Optional[set]:
        """Usernames with membership on this project (including inherited
        group membership), cached per forge instance, or None if the list
        couldn't be read. Used to compute is_outsider for issues()/
        pull_requests() -- GitLab has no author_association field, so this
        is the closest available signal for "part of the project" vs. an
        outside contributor.

        gitlab.com and gitlab.kitware.com answer 401 to this without a
        token. Treating that as "no members" made every author an outsider
        ("100% of issues from outside the maintainer group"), so a failed
        read leaves is_outsider None (unknown) instead.
        """
        if ref in self._members_cache:
            return self._members_cache[ref]
        members: Optional[set] = set()
        for page in range(1, _MAX_MEMBER_PAGES + 1):
            data = await self._gitlab_get(
                client, f"/projects/{self._project_path(ref)}/members/all",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(data, list):
                members = None
                break
            members.update(m["username"] for m in data if m.get("username"))
            if len(data) < 100:
                break
        self._members_cache[ref] = members
        return members

    def _normalize_issue_like(self, item: Dict[str, Any], members: Optional[set]) -> Dict[str, Any]:
        """Reshape a raw GitLab issue or merge request into the same keys
        GitHubForge's items carry: number (from iid), state ("open"/
        "closed", collapsing GitLab's "merged"/"locked" into "closed" the
        way GitHub represents a merged PR as closed+merged_at), comments
        (from user_notes_count), user.login (from author.username),
        is_outsider (None when the member list couldn't be read).
        """
        author = item.get("author") or {}
        username = author.get("username")
        raw_state = item.get("state")
        return {
            **item,
            "number": item.get("iid"),
            "state": "closed" if raw_state in _CLOSED_STATES else "open",
            "comments": item.get("user_notes_count", 0),
            "user": {"login": username},
            "is_outsider": None if members is None else (username not in members if username else True),
        }

    async def issues(
        self, client: httpx.AsyncClient, ref: str, *,
        state: str = "all", per_page: int = 100, page: int = 1,
        sort: Optional[str] = None, direction: Optional[str] = None,
    ):
        """List issues -- see GitHubForge.issues."""
        params: Dict[str, Any] = {
            "state": {"open": "opened"}.get(state, state),
            "per_page": per_page, "page": page,
        }
        if sort:
            params["order_by"] = {"updated": "updated_at", "created": "created_at"}.get(sort, sort)
        if direction:
            params["sort"] = direction
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/issues", params=params
        )
        if data is COLLECTION_GAP or data is None:
            return data
        members = await self._project_members(client, ref)
        return [self._normalize_issue_like(i, members) for i in data]

    async def issues_opened_between(
        self, client: httpx.AsyncClient, ref: str, start: str, end: str, *, per_page: int = 100
    ) -> Optional[Dict[str, Any]]:
        """See Forge.issues_opened_between. The total comes from GitLab's
        X-Total header, which GitLab omits for very large result sets; the
        answer is then unknown (None) rather than a page-sized undercount."""
        url = f"{self.api_base}/projects/{self._project_path(ref)}/issues"
        params = {
            "created_after": f"{start}T00:00:00Z", "created_before": f"{end}T23:59:59Z",
            "order_by": "created_at", "sort": "desc", "per_page": per_page,
        }
        try:
            resp = await client.get(url, headers=self.headers, params=params)
        except Exception as e:
            logger.warning(f"COLLECTION-GAP url={url} status=exception reason={e!r}")
            return None
        if resp.status_code != 200 or not resp.headers.get("X-Total"):
            return None
        members = await self._project_members(client, ref)
        return {
            "total_count": int(resp.headers["X-Total"]),
            "items": [self._normalize_issue_like(i, members) for i in resp.json()],
        }

    async def issues_closed_between(
        self, client: httpx.AsyncClient, ref: str, start: str, end: str
    ) -> Optional[int]:
        """See Forge.issues_closed_between. GitLab can't filter by close
        date, but an issue closed in the window was updated at or after it
        opened, so closed issues updated since `start` are paged (newest
        update first) and counted by closed_at. None past the page cap,
        rather than an undercount."""
        lo, hi = f"{start}T00:00:00", f"{end}T23:59:59"
        count = 0
        for page in range(1, _MAX_ISSUE_COUNT_PAGES + 1):
            data = await self._gitlab_get(
                client, f"/projects/{self._project_path(ref)}/issues",
                params={"state": "closed", "updated_after": f"{start}T00:00:00Z",
                        "order_by": "updated_at", "sort": "desc",
                        "per_page": 100, "page": page},
            )
            if not isinstance(data, list):
                return None
            count += sum(1 for i in data if lo <= (i.get("closed_at") or "")[:19] <= hi)
            if len(data) < 100:
                return count
        logger.warning(f"Closed-issue count for {ref} exceeds the page cap; not collected")
        return None

    async def labels(
        self, client: httpx.AsyncClient, ref: str, *, page: int = 1, per_page: int = 100
    ):
        """See Forge.labels. Includes labels inherited from parent groups."""
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/labels",
            params={"per_page": per_page, "page": page, "include_ancestor_groups": "true"},
        )
        if data is COLLECTION_GAP or data is None:
            return data
        return [{"name": l.get("name", "")} for l in data if isinstance(l, dict)]

    async def recent_issues(
        self, client: httpx.AsyncClient, ref: str, since: str, *, page: int = 1, per_page: int = 100
    ):
        """See Forge.recent_issues. GitLab's issues endpoint never returns
        merge requests and filters by creation date server-side."""
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/issues",
            params={"created_after": f"{since}T00:00:00Z", "order_by": "created_at",
                    "sort": "desc", "per_page": per_page, "page": page},
        )
        if not isinstance(data, list):
            return None
        members = await self._project_members(client, ref)
        return [self._normalize_issue_like(i, members) for i in data]

    # "mentioned in issue group/project#12" (or merge request !3, commit
    # @sha); a mention from the same project carries no path.
    _MENTIONED_IN = re.compile(
        r"mentioned in (?:issue|merge request) ([\w.-]+(?:/[\w.-]+)+)([#!])(\w+)")

    # Items whose notes cross_references reads, at most: one request each.
    _CROSS_REFERENCE_SAMPLE = 25

    async def cross_references(self, client: httpx.AsyncClient, ref: str, *, sample: int = 50):
        """See Forge.cross_references. GitLab records a mention from
        another project as a system note ("mentioned in issue
        group/project#12") on the issue or merge request, and has no
        cross-project event listing, so each item's notes are read: two
        listings and one request per item, so at most
        _CROSS_REFERENCE_SAMPLE of each, plus one per referring project to
        ask whether it is a fork of this one (`fork` is None when that
        couldn't be read). "mentioned in commit" notes aren't counted:
        GitLab writes one when a contributor pushes a commit naming an
        issue to their own fork, and GitHub's count leaves commits out too.
        GitLab serves notes only with a token, so without one this is a
        gap."""
        if "PRIVATE-TOKEN" not in self.headers:
            # GitLab serves notes only to an authenticated request (401).
            logger.warning("COLLECTION-GAP cross_references: GitLab notes need a token")
            return COLLECTION_GAP
        project = self._project_path(ref)
        sample = min(sample, self._CROSS_REFERENCE_SAMPLE)
        listings = await asyncio.gather(*(
            self._gitlab_get(client, f"/projects/{project}/{kind}",
                             params={"order_by": "updated_at", "sort": "desc", "per_page": sample})
            for kind in ("issues", "merge_requests")))
        if any(not isinstance(listing, list) for listing in listings):
            return COLLECTION_GAP
        items = [(kind, item["iid"]) for kind, listing in zip(("issues", "merge_requests"), listings)
                 for item in listing if isinstance(item, dict) and item.get("iid") is not None]
        # One at a time: fifty at once would meet the rate limit.
        notes = []
        for kind, iid in items:
            item_notes = await self._gitlab_get(client, f"/projects/{project}/{kind}/{iid}/notes",
                                                params={"per_page": 100, "sort": "asc"})
            if not isinstance(item_notes, list):
                return COLLECTION_GAP
            notes.append(item_notes)
        kinds = {"#": "issues", "!": "merge_requests"}
        mentions = []
        for item_notes in notes:
            for note in item_notes:
                if not note.get("system"):
                    continue
                for path, sigil, target in self._MENTIONED_IN.findall(note.get("body") or ""):
                    if path.lower() != ref.lower():
                        mentions.append((path, f"https://{self.host}/{path}/-/{kinds[sigil]}/{target}"))
        forks = {}
        for path in dict.fromkeys(path.lower() for path, _ in mentions):
            info = await self._gitlab_get(client, f"/projects/{self._project_path(path)}")
            parent = (info.get("forked_from_project") or {}) if isinstance(info, dict) else None
            forks[path] = (None if parent is None
                           else (parent.get("path_with_namespace") or "").lower() == ref.lower())
        references = [{"repository": path, "fork": forks[path.lower()], "url": url}
                      for path, url in mentions]
        return {"sampled": len(items), "references": references}

    async def pull_requests(
        self, client: httpx.AsyncClient, ref: str, *,
        state: str = "all", per_page: int = 100, page: int = 1,
        sort: Optional[str] = None, direction: Optional[str] = None,
    ):
        """List merge requests -- see GitHubForge.pull_requests.

        GitHub's "closed" includes merged pull requests; GitLab's "closed"
        means closed without merging, and "merged" is a separate state. So
        state="closed" asks for every state and keeps the finished ones
        (merged, closed, locked) -- otherwise merge rate, review coverage
        and cycle time would see no merged requests at all. A page can then
        hold fewer than per_page items.
        """
        api_state = {"open": "opened", "closed": "all"}.get(state, state)
        params: Dict[str, Any] = {"state": api_state, "per_page": per_page, "page": page}
        if sort:
            params["order_by"] = {"updated": "updated_at", "created": "created_at"}.get(sort, sort)
        if direction:
            params["sort"] = direction
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/merge_requests", params=params
        )
        if data is COLLECTION_GAP or data is None:
            return data
        members = await self._project_members(client, ref)
        items = [self._normalize_issue_like(pr, members) for pr in data]
        if state == "closed":
            items = [pr for pr in items if pr["state"] == "closed"]
        return items

    async def issue_comments(
        self, client: httpx.AsyncClient, ref: str, number: int, *, per_page: int = 10
    ):
        """Normalized comments on an issue -- see GitHubForge.issue_comments.

        GitLab calls these "notes"; system-generated notes (label changes,
        status transitions) are excluded so only real human/bot comments
        are considered, matching what GitHub's comments endpoint already
        returns natively (it has no system-note concept mixed in).

        COLLECTION_GAP when the notes couldn't be read: gitlab.com and
        gitlab.kitware.com answer 401 to this without a token, and an empty
        list there read as "no response to any issue".
        """
        data = await self._gitlab_get(
            client, f"/projects/{self._project_path(ref)}/issues/{number}/notes",
            params={"per_page": per_page, "sort": "asc", "order_by": "created_at"},
        )
        if data is COLLECTION_GAP:
            return COLLECTION_GAP
        if data is None:
            return []
        out = []
        for c in data:
            if c.get("system"):
                continue
            author = c.get("author") or {}
            username = author.get("username", "")
            out.append({
                "author": username,
                "created_at": c.get("created_at"),
                "is_bot": bool(author.get("bot")) or username.endswith("-bot"),
            })
        return out
