#!/usr/bin/env python3
r"""
Score history (CORSA metrics framework)

Builds each package's scores over time from the daily metrics.json files
in the metrics_data repository (data/YYYYMMDD/<repo>-metrics/metrics.json):
for each day a package was collected, its overall and dimension scores,
each CASS section's "Score: X/Y", and the version of this repository that
collected it. No API calls. package_report.py draws the series in each
package's report.html; this script writes it for every package as one
JSON file.

A score can move because the project changed or because a check changed.
Only days that record `version`, the commit of this repository that
collected them, are included, so every point can be traced to the checks
that produced it; the history therefore starts when metrics.json began
recording it. A start date (`since`) can restart it later, after a change
to the checks that moved many scores at once.

Stdlib only, so it runs without the collector's requirements.

Usage:
    python tools/score_history.py --data-dir metrics_data/data \
        --output scoreHistory.json [--since 20270115]
"""

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

_DATE_DIR = re.compile(r"^\d{8}$")
_SECTION_SCORE = re.compile(r"<strong>Score:</strong>\s*(\d+)\s*/\s*(\d+)")
DIMENSIONS = ("impact", "ecosystem", "quality")


def is_date_dir(path: Path) -> bool:
    """Whether path is one of metrics_data's data/YYYYMMDD directories."""
    return bool(_DATE_DIR.match(path.name))


def since_day(value) -> Optional[str]:
    """A start date as YYYYMMDD: from a date, or a string as 2027-01-15 or
    20270115. None for none (None, 0 or empty); ValueError for anything
    else."""
    if value is None or str(value).strip() in ("", "0"):
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value).strip().replace("-", "")
    # strptime also takes single-digit fields ("2027-1-5" -> "202715"), so
    # the day is written back out rather than returned as given: as given,
    # it would compare against the YYYYMMDD directory names as text and
    # leave every day out.
    if len(text) != 8:
        raise ValueError(f"not a date: {value!r}")
    return datetime.strptime(text, "%Y%m%d").strftime("%Y%m%d")


def snapshot(day: str, metrics: Dict) -> Dict:
    """One day's scores from one metrics.json.

    sections maps each CASS section number ("4.2.1") to [rows met, rows
    judged], for the sections that showed a score that day.
    """
    raw = metrics.get("metrics") or {}
    sections: Dict[str, List[int]] = {}
    for by_key in (metrics.get("formatted") or {}).values():
        for section in (by_key or {}).values():
            if not isinstance(section, dict):
                continue
            m = _SECTION_SCORE.search(section.get("data") or "")
            if section.get("number") and m and int(m.group(2)):
                sections[section["number"]] = [int(m.group(1)), int(m.group(2))]
    return {
        "date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
        "overall": raw.get("overall_score"),
        **{dimension: (raw.get(dimension) or {}).get("score") for dimension in DIMENSIONS},
        "sections": sections,
        "version": metrics.get("collector_version"),
    }


def _snapshot_of(day_dir: Path, metrics_file: Path) -> Optional[Dict]:
    """The day's snapshot, or None for a file that can't be read or that
    doesn't record the version that collected it."""
    try:
        metrics = json.loads(metrics_file.read_text())
    except (OSError, ValueError) as e:
        print(f"Warning: skipping unreadable {metrics_file}: {e}", file=sys.stderr)
        return None
    if not isinstance(metrics, dict) or not isinstance(metrics.get("collector_version"), str) \
            or not metrics["collector_version"]:
        return None
    # A file edited by hand or cut short can hold any JSON; one bad day is
    # left out rather than stopping every package's history after it.
    try:
        return snapshot(day_dir.name, metrics)
    except Exception as e:
        print(f"Warning: skipping malformed {metrics_file}: {e!r}", file=sys.stderr)
        return None


def _date_dirs(data_dir: Path, days: Optional[int], until: Optional[str],
               since: Optional[str]) -> List[Path]:
    """data_dir's YYYYMMDD directories, oldest first: from `since` and up
    to `until` (YYYYMMDD) when given, and within `days` days of the last."""
    dirs = sorted(d for d in data_dir.iterdir() if d.is_dir() and is_date_dir(d))
    if until:
        dirs = [d for d in dirs if d.name <= until]
    if since:
        dirs = [d for d in dirs if d.name >= since]
    if days is not None and dirs:
        last = datetime.strptime(until or dirs[-1].name, "%Y%m%d").date()
        cutoff = (last - timedelta(days=days)).strftime("%Y%m%d")
        dirs = [d for d in dirs if d.name >= cutoff]
    return dirs


def package_history(data_dir: Path, repo: str, days: Optional[int] = 365,
                    until: Optional[str] = None, since=None) -> List[Dict]:
    """One package's snapshots, oldest first. repo is the name its
    <repo>-metrics directory carries."""
    history = []
    for day_dir in _date_dirs(data_dir, days, until, since_day(since)):
        metrics_file = day_dir / f"{repo}-metrics" / "metrics.json"
        if metrics_file.is_file():
            snap = _snapshot_of(day_dir, metrics_file)
            if snap is not None:
                history.append(snap)
    return history


def with_day(history: List[Dict], day: str, metrics: Dict, since=None) -> List[Dict]:
    """history, oldest first, with `day`'s snapshot taken from metrics that
    aren't written yet, in place of any from an earlier run that day. Like
    package_history, leaves the day out when it is before `since` or its
    metrics don't record the version that collected them."""
    snap = snapshot(day, metrics)
    earlier = [s for s in history if s["date"] != snap["date"]]
    start = since_day(since)
    if not metrics.get("collector_version") or (start and day < start):
        return earlier
    return earlier + [snap]


def load_history(data_dir: Path, days: Optional[int] = None, since=None) -> Dict[str, List[Dict]]:
    """Every package's snapshots, oldest first, keyed by repository name."""
    history: Dict[str, List[Dict]] = {}
    for day_dir in _date_dirs(data_dir, days, None, since_day(since)):
        for metrics_file in sorted(day_dir.glob("*-metrics/metrics.json")):
            snap = _snapshot_of(day_dir, metrics_file)
            if snap is not None:
                repo = metrics_file.parent.name[:-len("-metrics")]
                history.setdefault(repo, []).append(snap)
    return history


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1].strip())
    parser.add_argument("--data-dir", type=Path, required=True,
                        help="metrics_data's data/ directory (holds the YYYYMMDD directories)")
    parser.add_argument("--output", type=Path, required=True, help="JSON file to write")
    parser.add_argument("--days", type=int, default=None,
                        help="only the last N days before the newest directory (default: all)")
    parser.add_argument("--since", default=None,
                        help="first day to include, YYYYMMDD or YYYY-MM-DD (default: the first that records its version)")
    args = parser.parse_args()
    if not args.data_dir.is_dir():
        parser.error(f"{args.data_dir} is not a directory")
    try:
        since = since_day(args.since)
    except ValueError:
        parser.error(f"--since {args.since!r} is not a date")
    history = load_history(args.data_dir, args.days, since)
    args.output.write_text(json.dumps(history, indent=1, sort_keys=True))
    print(f"Wrote {sum(map(len, history.values()))} snapshots of {len(history)} packages to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
