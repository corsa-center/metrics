"""How each dashboard row is measured, from config/explanations.yaml: shown
on each row of report.html and, through metrics.json, in the dashboard's
row tooltips."""

import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, Optional

import yaml

EXPLANATIONS_PATH = Path(__file__).resolve().parents[2] / "config" / "explanations.yaml"

# "GitHub Stars" and "GitLab Stars" are one row, keyed "Stars".
_FORGE_PREFIX = re.compile(r"^(?:GitHub|GitLab) ")
_ROW_LABEL = re.compile(r'<p(?! class)[^>]*><strong>(?!Score:)([^<]+):</strong>')


@lru_cache(maxsize=None)
def load_explanations(path: Path = EXPLANATIONS_PATH) -> Dict[str, Dict[str, str]]:
    """{metric path: {row label: explanation}}."""
    data = yaml.safe_load(Path(path).read_text()) or {}
    return {section: {label: " ".join(str(text).split()) for label, text in (rows or {}).items()}
            for section, rows in data.items()}


def explanation(path: str, label: str) -> Optional[str]:
    """How the row `label` of metric `path` is measured, or None."""
    rows = load_explanations().get(path, {})
    return rows.get(label) or rows.get(_FORGE_PREFIX.sub("", label))


def section_explanations(path: str, section_html: Optional[str], labels: Iterable[str] = ()) -> Dict[str, str]:
    """{label: explanation} for the rows `section_html` renders, or, when it
    renders none, for `labels` (a stub section's sub-metrics)."""
    rendered = _ROW_LABEL.findall(section_html or "") or list(labels)
    found = {label: explanation(path, label) for label in rendered}
    return {label: text for label, text in found.items() if text}
