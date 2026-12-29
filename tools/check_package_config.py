#!/usr/bin/env python3
"""Check metrics_packages' package files against the schema the collector reads.

    check_package_config.py [--online] [--strict] [--config-dir DIR] [FILE ...]

Run from a metrics_packages checkout. With no FILE, every file in
package_config/ (or --config-dir) is checked. --online also checks
that each checked file's repository exists and is public. Name and repo_url
uniqueness is always checked against every file in package_config/.

Problems that stop the metrics collector from using a file are errors (exit
status 1), and so are YAML anchors and aliases: the collector copies a file's
keys into its output, where an alias would be written out in full, so a few
lines of nested aliases could exhaust its memory. Keys the schema doesn't list
are warnings, or errors with --strict, which every check on GitHub uses.

On GitHub Actions each problem is also printed as an annotation on its file.

It lives here, beside the code that reads the keys, rather than in
metrics_packages (#171): metrics_packages' workflows check out this
repository and run it. catalog/catalog.py takes the schema version, the
required fields and KNOWN_KEYS from it, and drops any other key, so a
collector can't start reading a key this checker would reject. The schema
is documented in docs/PACKAGE_CONFIG.md; tests/test_check_package_config.py
keeps the two in step.

Stdlib and PyYAML only, so metrics_packages runs it without the collector's
requirements.
"""

import argparse
import base64
import binascii
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

CONFIG_DIR = Path("package_config")
SCHEMA_VERSION = 1
REQUIRED = ("name", "repo_type", "repo_url")
REPO_TYPES = ("github", "gitlab")
URL_FIELDS = ("cdash", "documentation", "homepage")
STRING_FIELDS = ("description", "default_branch", "repo_branch", "primary_language", "spack_package",
                 "pypi_package")
# Keys the collector reads or passes on to the dashboard; anything else is a
# warning, or an error with --strict. The catalog drops any other key.
KNOWN_KEYS = {
    "schema", "published", "name", "description",
    "repo_type", "repo_url", "default_branch", "repo_branch", "cdash", "documentation",
    "homepage", "primary_language", "spack_repo", "spack_package",
    "overrides", "collectors", "preview_key", "doi", "dois",
    "pypi_package", "related_repositories", "mention_context", "mention_names",
    "indicators",
}
# An owner/repo pair, as related_repositories lists them.
OWNER_REPO = re.compile(r"[\w.-]+/[\w.-]+")
INDICATOR_KEYS = {"section", "label", "value", "url"}
# A DOI, bare or as a doi.org URL: what the citation collector reads.
DOI = re.compile(r"(?:https://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+")
MAX_DOIS = 10
PREVIEW_KEY_FIELDS = {"x25519", "salt", "iterations"}
BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"


class Report:
    def __init__(self):
        self.errors = 0

    def _emit(self, level, path, message):
        # On Actions only the escaped annotation: a message's own lines,
        # printed as they are, could be read as workflow commands.
        if IN_ACTIONS:
            print(f"::{level} file={_command_escape(path, True)}::{_command_escape(message)}")
        else:
            print(f"{path}: {level}: {message}")

    def error(self, path, message):
        self.errors += 1
        self._emit("error", path, message)

    def warning(self, path, message):
        self._emit("warning", path, message)


def _command_escape(value, is_property=False):
    """value escaped for a workflow command, so a newline in it (a YAML
    error quotes the file's lines) can't start a command of its own."""
    value = str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if is_property:
        value = value.replace(":", "%3A").replace(",", "%2C")
    return value


def is_http_url(value):
    if not isinstance(value, str):
        return False
    parsed = urllib.parse.urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def repo_path(repo_url):
    """Host and owner/repo path of a repository URL, without .git or a trailing slash."""
    parsed = urllib.parse.urlparse(repo_url)
    path = re.sub(r"\.git$", "", parsed.path.strip("/"))
    return parsed.netloc.lower(), path


def normalized_repo_url(repo_url):
    host, path = repo_path(repo_url)
    return f"{host}/{path.lower()}"


def expected_file_name(repo_url):
    """<owner>_<repo>.yaml from the last two parts of the repository path."""
    _, path = repo_path(repo_url)
    parts = path.split("/")
    if len(parts) < 2:
        return None
    return f"{parts[-2]}_{parts[-1]}"


def base64url_length(value):
    """How many bytes an unpadded base64url string decodes to, or None."""
    if not isinstance(value, str) or not BASE64URL.fullmatch(value):
        return None
    try:
        return len(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
    except (binascii.Error, ValueError):
        return None


def preview_key_problem(key):
    """What's wrong with a preview_key, or None. The dashboard's add-package
    form writes it from the package's preview password; the dashboard's build
    encrypts the package's metrics to it (js/preview-key.js there)."""
    if not isinstance(key, dict) or set(key) != PREVIEW_KEY_FIELDS:
        return "preview_key must have exactly x25519, salt and iterations: copy it from the dashboard's form"
    if base64url_length(key["x25519"]) != 32:
        return "preview_key.x25519 must be a 32-byte public key in base64url"
    salt_length = base64url_length(key["salt"])
    if salt_length is None or salt_length < 16:
        return "preview_key.salt must be at least 16 bytes in base64url"
    iterations = key["iterations"]
    if isinstance(iterations, bool) or not isinstance(iterations, int) or not 100_000 <= iterations <= 10_000_000:
        return "preview_key.iterations must be a whole number from 100000 to 10000000"
    return None


def uses_aliases(text):
    """Whether the YAML has an anchor or alias. Read as parser events, so
    nothing is expanded to find out."""
    return any(
        isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None)
        for event in yaml.parse(text, Loader=yaml.SafeLoader)
    )


def load(path, report):
    try:
        text = path.read_text(encoding="utf-8")
        if uses_aliases(text):
            report.error(path, "must not use YAML anchors or aliases (&name, *name): write each value out")
            return None
        data = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        report.error(path, f"could not read it as YAML: {e}")
        return None
    if not isinstance(data, dict):
        report.error(path, "must be a YAML mapping of keys to values")
        return None
    return data


def read_quietly(path):
    """A file's mapping, or {} if it can't be read: for comparing against."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def check_fields(path, data, report, strict=False):
    if data.get("schema") != SCHEMA_VERSION:
        report.error(path, f"schema must be {SCHEMA_VERSION}, not {data.get('schema')!r}")

    for key in REQUIRED:
        if not isinstance(data.get(key), str) or not data[key].strip():
            report.error(path, f"{key} is required and must be a string")

    if isinstance(data.get("repo_type"), str) and data["repo_type"].strip().lower() not in REPO_TYPES:
        report.error(path, f"repo_type must be one of {', '.join(REPO_TYPES)}, not {data['repo_type']!r}")

    repo_url = data.get("repo_url")
    if isinstance(repo_url, str) and repo_url.strip():
        if not repo_url.startswith("https://"):
            report.error(path, "repo_url must start with https://")
        else:
            host, rpath = repo_path(repo_url)
            if host == "github.com" and len(rpath.split("/")) != 2:
                report.error(path, "a GitHub repo_url must be https://github.com/<owner>/<repo>")
            if data.get("repo_type") == "github" and host != "github.com":
                report.error(path, "repo_type is github but repo_url isn't on github.com")
            if data.get("repo_type") == "gitlab" and host == "github.com":
                report.error(path, "repo_type is gitlab but repo_url is on github.com")
            expected = expected_file_name(repo_url)
            if expected and path.stem != expected:
                report.warning(path, f"name the file {expected}{path.suffix}, after the repository's owner and name")

    published = data.get("published", True)
    if not isinstance(published, bool):
        report.error(path, f"published must be true or false, not {published!r}")

    if "preview_key" in data:
        problem = preview_key_problem(data["preview_key"])
        if problem:
            report.error(path, problem)
        elif published:
            report.warning(path, "preview_key is only used while published is false")

    for key in URL_FIELDS:
        if key in data and not is_http_url(data[key]):
            report.error(path, f"{key} must be a URL starting with https://")

    for key in STRING_FIELDS:
        if key in data and not isinstance(data[key], str):
            report.error(path, f"{key} must be a string")

    if "doi" in data and not (isinstance(data["doi"], str) and DOI.fullmatch(data["doi"].strip())):
        report.error(path, "doi must be a DOI (10.xxxx/...) or a https://doi.org/ URL")

    if "dois" in data:
        dois = data["dois"]
        if not isinstance(dois, list) or not dois or not all(
            isinstance(d, str) and DOI.fullmatch(d.strip()) for d in dois
        ):
            report.error(path, "dois must be a list of DOIs (10.xxxx/...) or https://doi.org/ URLs")
        elif len(dois) > MAX_DOIS:
            report.error(path, f"dois lists {len(dois)} DOIs; the collector uses at most {MAX_DOIS}")

    if "spack_repo" in data:
        repos = data["spack_repo"] if isinstance(data["spack_repo"], list) else [data["spack_repo"]]
        if not repos or not all(isinstance(r, str) and r.strip() for r in repos):
            report.error(path, "spack_repo must be a git URL or a list of them")

    if "overrides" in data:
        overrides = data["overrides"]
        if not isinstance(overrides, dict) or not all(
            isinstance(labels, dict) and all(isinstance(v, str) for v in labels.values())
            for labels in overrides.values()
        ):
            report.error(path, 'overrides must map metric paths to {sub-metric label: "N/A" or a string}')

    for key, what in (("mention_context", "terms"), ("mention_names", "names")):
        terms = data.get(key)
        if key in data and (not isinstance(terms, list) or not terms or not all(
            isinstance(t, str) and t.strip() for t in terms
        )):
            report.error(path, f"{key} must be a list of {what} (strings)")

    if "related_repositories" in data:
        related = data["related_repositories"]
        if not isinstance(related, list) or not all(
            isinstance(r, str) and OWNER_REPO.fullmatch(r.strip()) for r in related
        ):
            report.error(path, "related_repositories must be a list of owner/repo entries")

    if "indicators" in data:
        for problem in indicator_problems(data["indicators"]):
            report.error(path, problem)

    if "collectors" in data and not isinstance(data["collectors"], dict):
        report.error(path, "collectors must be a mapping")

    not_strings = [key for key in data if not isinstance(key, str)]
    if not_strings:
        report.error(path, f"keys must be strings, not {', '.join(repr(k) for k in not_strings)}")

    unknown = sorted(repr(key) for key in data if isinstance(key, str) and key not in KNOWN_KEYS)
    if unknown and strict:
        report.error(path, f"key(s) not in the schema: {', '.join(unknown)}")
    elif unknown:
        report.warning(path, f"key(s) not in the schema, so a misspelling would be ignored: {', '.join(unknown)}")


def indicator_problems(indicators):
    """What's wrong with an indicators list, as the collector reads it: each
    entry a mapping with a metric path as section, a label and a value, and
    optionally an http(s) url."""
    if not isinstance(indicators, list) or not indicators:
        return ["indicators must be a list of {section, label, value, url} entries"]
    problems = []
    for i, entry in enumerate(indicators):
        if not isinstance(entry, dict):
            problems.append(f"indicators[{i}] must be a mapping")
            continue
        extra = sorted(repr(k) for k in entry if k not in INDICATOR_KEYS)
        if extra:
            problems.append(f"indicators[{i}] has key(s) not in the schema: {', '.join(extra)}")
        section, label, value, url = (entry.get(k) for k in ("section", "label", "value", "url"))
        if not (isinstance(section, str) and re.fullmatch(r"[a-z_]+/[a-z_]+", section.strip())):
            problems.append(f"indicators[{i}].section must be a metric path, such as quality/performance")
        if not (isinstance(label, str) and label.strip()):
            problems.append(f"indicators[{i}].label is required and must be a string")
        if isinstance(value, bool) or not (isinstance(value, (str, int, float)) and str(value).strip()):
            problems.append(f"indicators[{i}].value is required and must be a string or a number")
        if url is not None and not (isinstance(url, str) and url.lower().startswith(("https://", "http://"))):
            problems.append(f"indicators[{i}].url must be an http(s) link")
    return problems


def http_get_json(url, headers):
    request = urllib.request.Request(url, headers={"User-Agent": "metrics-packages-check", **headers})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def check_repository(path, data, report):
    """The repository must exist and be public, or there's nothing to collect."""
    repo_url, repo_type = data.get("repo_url"), data.get("repo_type")
    if not isinstance(repo_url, str) or repo_type not in REPO_TYPES:
        return
    host, rpath = repo_path(repo_url)
    if repo_type == "github":
        url = f"https://api.github.com/repos/{rpath}"
        headers = {"Accept": "application/vnd.github+json"}
        if os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    else:
        url = f"https://{host}/api/v4/projects/{urllib.parse.quote(rpath, safe='')}"
        headers = {}
    try:
        info = http_get_json(url, headers)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            report.error(path, f"{repo_url} doesn't exist or isn't public")
        else:
            report.error(path, f"couldn't look up {repo_url}: HTTP {e.code}")
        return
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        report.error(path, f"couldn't look up {repo_url}: {e}")
        return
    if info.get("private") or info.get("visibility", "public") != "public":
        report.error(path, f"{repo_url} isn't public")
    if info.get("archived"):
        report.warning(path, f"{repo_url} is archived")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--online", action="store_true", help="also check that each repository exists and is public")
    parser.add_argument("--strict", action="store_true", help="make keys the schema doesn't list errors, not warnings")
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR,
                        help=f"the directory of package files (default: {CONFIG_DIR})")
    args = parser.parse_args(argv)
    config_dir = args.config_dir

    report = Report()
    all_files = sorted(p for p in config_dir.iterdir() if p.is_file())
    to_check = args.files or all_files
    checked = {}

    for path in to_check:
        if path.parent.resolve() != config_dir.resolve() or path.suffix not in (".yaml", ".yml"):
            report.error(path, f"package files go in {config_dir}/ and end in .yaml")
            continue
        data = load(path, report)
        if data is None:
            continue
        checked[path] = data
        check_fields(path, data, report, args.strict)
        if args.online:
            check_repository(path, data, report)

    # Uniqueness against every file: the collector skips a second package with
    # the same name, and two files for one repository would collect it twice.
    everything = {p: read_quietly(p) for p in all_files}
    for path, data in checked.items():
        for other, other_data in everything.items():
            if other.resolve() == path.resolve():
                continue
            if isinstance(data.get("name"), str) and data["name"] == other_data.get("name"):
                report.error(path, f"name {data['name']!r} is already used by {other}")
            if (
                isinstance(data.get("repo_url"), str)
                and isinstance(other_data.get("repo_url"), str)
                and normalized_repo_url(data["repo_url"]) == normalized_repo_url(other_data["repo_url"])
            ):
                report.error(path, f"{other} already lists {data['repo_url']}")

    count = len(to_check)
    print(f"Checked {count} file{'s' if count != 1 else ''}: {report.errors} error{'s' if report.errors != 1 else ''}")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
