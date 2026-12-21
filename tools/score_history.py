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
Each day records `version`, the commit of this repository that collected
it (files written before it was recorded have none), so the two can be
told apart.

Stdlib only, so it runs without the collector's requirements.

Usage:
    python tools/score_history.py --data-dir metrics_data/data \
        --output scoreHistory.json
"""

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

_DATE_DIR = re.compile(r"^\d{8}$")
_SECTION_SCORE = re.compile(r"<strong>Score:</strong>\s*(\d+)\s*/\s*(\d+)")
DIMENSIONS = ("impact", "ecosystem", "quality")


def is_date_dir(path: Path) -> bool:
    """Whether path is one of metrics_data's data/YYYYMMDD directories."""
    return bool(_DATE_DIR.match(path.name))


def snapshot(day: str, metrics: Dict) -> Dict:
    """One day's scores from one metrics.json.

    sections maps each CASS section number ("4.2.1") to [rows met, rows
    judged], for the sections that showed a score that day. Sections are
    keyed by number because files written before 2026-11-10 have it and no
    metric path: they kept each section under its number in a top-level
    impact/ecosystem/quality block, and had no overall or dimension scores.
    """
    raw = metrics.get("metrics") or {}
    if "formatted" in metrics:
        formatted = [
            (section.get("number"), section)
            for by_key in metrics["formatted"].values() for section in (by_key or {}).values()
            if isinstance(section, dict)
        ]
    else:
        formatted = [
            (number, section)
            for dimension in DIMENSIONS for number, section in (metrics.get(dimension) or {}).items()
            if isinstance(section, dict)
        ]
    sections: Dict[str, List[int]] = {}
    for number, section in formatted:
        m = _SECTION_SCORE.search(section.get("data") or "")
        if number and m and int(m.group(2)):
            sections[number] = [int(m.group(1)), int(m.group(2))]
    return {
        "date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
        "overall": raw.get("overall_score"),
        **{dimension: (raw.get(dimension) or {}).get("score") for dimension in DIMENSIONS},
        "sections": sections,
        "version": metrics.get("collector_version"),
    }


def _read(metrics_file: Path) -> Optional[Dict]:
    try:
        return json.loads(metrics_file.read_text())
    except (OSError, ValueError) as e:
        print(f"Warning: skipping unreadable {metrics_file}: {e}", file=sys.stderr)
        return None


def _date_dirs(data_dir: Path, days: Optional[int], until: Optional[str]) -> List[Path]:
    """data_dir's YYYYMMDD directories, oldest first: up to `until`
    (YYYYMMDD) when given, and within `days` days of it."""
    dirs = sorted(d for d in data_dir.iterdir() if d.is_dir() and is_date_dir(d))
    if until:
        dirs = [d for d in dirs if d.name <= until]
    if days is not None and dirs:
        last = datetime.strptime(until or dirs[-1].name, "%Y%m%d").date()
        cutoff = (last - timedelta(days=days)).strftime("%Y%m%d")
        dirs = [d for d in dirs if d.name >= cutoff]
    return dirs


def package_history(data_dir: Path, repo: str, days: Optional[int] = 365,
                    until: Optional[str] = None) -> List[Dict]:
    """One package's snapshots, oldest first. repo is the name its
    <repo>-metrics directory carries."""
    history = []
    for day_dir in _date_dirs(data_dir, days, until):
        metrics_file = day_dir / f"{repo}-metrics" / "metrics.json"
        if metrics_file.is_file():
            metrics = _read(metrics_file)
            if metrics is not None:
                history.append(snapshot(day_dir.name, metrics))
    return history


def load_history(data_dir: Path, days: Optional[int] = None) -> Dict[str, List[Dict]]:
    """Every package's snapshots, oldest first, keyed by repository name."""
    history: Dict[str, List[Dict]] = {}
    for day_dir in _date_dirs(data_dir, days, None):
        for metrics_file in sorted(day_dir.glob("*-metrics/metrics.json")):
            metrics = _read(metrics_file)
            if metrics is not None:
                repo = metrics_file.parent.name[:-len("-metrics")]
                history.setdefault(repo, []).append(snapshot(day_dir.name, metrics))
    return history


def to_date(snap: Dict) -> date:
    return date.fromisoformat(snap["date"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1].strip())
    parser.add_argument("--data-dir", type=Path, required=True,
                        help="metrics_data's data/ directory (holds the YYYYMMDD directories)")
    parser.add_argument("--output", type=Path, required=True, help="JSON file to write")
    parser.add_argument("--days", type=int, default=None,
                        help="only the last N days before the newest directory (default: all)")
    args = parser.parse_args()
    if not args.data_dir.is_dir():
        parser.error(f"{args.data_dir} is not a directory")
    history = load_history(args.data_dir, args.days)
    args.output.write_text(json.dumps(history, indent=1, sort_keys=True))
    print(f"Wrote {sum(map(len, history.values()))} snapshots of {len(history)} packages to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
