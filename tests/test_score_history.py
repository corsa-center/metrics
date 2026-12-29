"""Tests for score history (tools/score_history.py), how report.html shows
it, and how the orchestrator records the version that collected a day
(issue #149)."""

import json
import re
from pathlib import Path

import pytest

from orchestrator import MetricsOrchestrator, collector_version
from package_report import render_package_report
from tests.test_package_report import _metrics
from tools.score_history import is_date_dir, load_history, package_history, since_day, snapshot, with_day


V = "f" * 40


def _metrics_json(overall=70, impact=50.0, ecosystem=80.0, quality=75.0, governance="3/5", version=V):
    data = {
        "formatted": {
            "ecosystem": {"governance": {
                "path": "ecosystem/governance", "number": "4.2.1",
                "data": f"<p><strong>Enhanced Document Detection:</strong> 2/3 ✓</p>\n"
                        f"<p><strong>Score:</strong> {governance}</p>"}},
            "impact": {"field_research": {"path": "impact/field_research", "number": "4.1.2", "data": None}},
        },
        "metrics": {"overall_score": overall, "impact": {"score": impact},
                    "ecosystem": {"score": ecosystem}, "quality": {"score": quality}},
    }
    if version:
        data["collector_version"] = version
    return data


def _write(data_dir, day, repo, data):
    path = data_dir / day / f"{repo}-metrics" / "metrics.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


class TestSnapshot:
    def test_scores_sections_and_version(self):
        snap = snapshot("20261221", _metrics_json(version="abc1234def"))
        assert snap == {
            "date": "2026-12-21", "overall": 70, "impact": 50.0, "ecosystem": 80.0,
            "quality": 75.0, "sections": {"4.2.1": [3, 5]}, "version": "abc1234def",
        }

    def test_a_section_with_nothing_judged_is_left_out(self):
        assert snapshot("20261221", _metrics_json(governance="0/0"))["sections"] == {}


class TestHistory:
    def test_one_package_oldest_first_until_a_day(self, tmp_path):
        for day, overall in (("20261201", 60), ("20261202", 65), ("20261203", 70)):
            _write(tmp_path, day, "repo", _metrics_json(overall=overall))
        _write(tmp_path, "20261202", "other", _metrics_json())
        (tmp_path / "notes").mkdir()
        history = package_history(tmp_path, "repo", until="20261202")
        assert [(s["date"], s["overall"]) for s in history] == [("2026-12-01", 60), ("2026-12-02", 65)]

    def test_days_counts_back_from_until(self, tmp_path):
        for day in ("20251101", "20261101", "20261201"):
            _write(tmp_path, day, "repo", _metrics_json())
        assert [s["date"] for s in package_history(tmp_path, "repo", until="20261201")] == [
            "2026-11-01", "2026-12-01"]

    def test_unreadable_files_are_skipped(self, tmp_path, capsys):
        _write(tmp_path, "20261201", "repo", "{not json")
        _write(tmp_path, "20261202", "repo", _metrics_json())
        assert [s["date"] for s in package_history(tmp_path, "repo")] == ["2026-12-02"]
        assert "skipping unreadable" in capsys.readouterr().err

    def test_every_package(self, tmp_path):
        _write(tmp_path, "20261201", "a", _metrics_json())
        _write(tmp_path, "20261202", "a", _metrics_json())
        _write(tmp_path, "20261202", "b", _metrics_json())
        assert {k: len(v) for k, v in load_history(tmp_path).items()} == {"a": 2, "b": 1}

    def test_days_without_a_version_are_left_out(self, tmp_path):
        # Files from before collector_version was recorded can't be traced
        # to the checks that scored them.
        _write(tmp_path, "20261201", "repo", _metrics_json(version=None))
        _write(tmp_path, "20261202", "repo", _metrics_json())
        assert [s["date"] for s in package_history(tmp_path, "repo")] == ["2026-12-02"]
        assert {k: len(v) for k, v in load_history(tmp_path).items()} == {"repo": 1}

    def test_since_restarts_the_history(self, tmp_path):
        for day in ("20261201", "20261202", "20261203"):
            _write(tmp_path, day, "repo", _metrics_json())
        assert [s["date"] for s in package_history(tmp_path, "repo", since="2026-12-02")] == [
            "2026-12-02", "2026-12-03"]
        assert list(load_history(tmp_path, since="20261203")) == ["repo"]

    @pytest.mark.parametrize("value,day", [(None, None), ("", None), ("2027-01-15", "20270115"),
                                           ("20270115", "20270115"), (" 2027-01-15 ", "20270115"),
                                           (20270115, "20270115")])
    def test_since_day(self, value, day):
        assert since_day(value) == day

    @pytest.mark.parametrize("value", [None, 0, "0", "", " "])
    def test_no_start_date(self, value):
        assert since_day(value) is None

    def test_since_day_takes_a_yaml_date(self):
        import datetime
        assert since_day(datetime.date(2027, 1, 15)) == "20270115"

    @pytest.mark.parametrize("value", ["next week", "2027-1-5", "2027-13-01", "202701150"])
    def test_since_day_rejects_a_non_date(self, value):
        # "2027-1-5" passed strptime as "202715", which sorted after every
        # day and emptied the history.
        with pytest.raises(ValueError):
            since_day(value)

    @pytest.mark.parametrize("data", ["null", "[]", '{"collector_version": 7}',
                                      json.dumps({"collector_version": V, "metrics": {"impact": 3}}),
                                      json.dumps({"collector_version": V, "formatted": {"impact": 3}})])
    def test_malformed_files_are_skipped(self, tmp_path, data):
        _write(tmp_path, "20261201", "repo", data)
        _write(tmp_path, "20261202", "repo", _metrics_json())
        assert [s["date"] for s in package_history(tmp_path, "repo")] == ["2026-12-02"]

    def test_date_dirs(self, tmp_path):
        assert is_date_dir(tmp_path / "20261221")
        assert not is_date_dir(tmp_path / "output")


def _page(orchestrator, history):
    return render_package_report("repo", {"impact": {}, "ecosystem": {}, "quality": {}},
                                 _metrics(), orchestrator._metric_weights(), history=history)


@pytest.fixture
def orchestrator():
    return MetricsOrchestrator(config_path="config/orchestrator.yaml")


class TestWithDay:
    def test_leaves_out_a_day_that_does_not_count(self):
        earlier = [{"date": "2026-12-20"}]
        assert with_day(earlier, "20261221", _metrics_json(version=None)) == earlier
        assert with_day(earlier, "20261221", _metrics_json(), since="20261222") == earlier
        assert len(with_day(earlier, "20261221", _metrics_json(), since="20261221")) == 2


class TestReport:
    def test_nothing_without_history(self, orchestrator):
        assert "Over time" not in _page(orchestrator, None)

    def test_one_day_says_the_trend_comes_later(self, orchestrator):
        page = _page(orchestrator, [snapshot("20261221", _metrics_json())])
        assert "collected on two days" in page
        assert "<svg" not in page

    def test_chart_changes_and_daily_table(self, orchestrator):
        history = [
            # A day with section scores but no dimension scores: only the
            # section comparison reaches back to it.
            snapshot("20261130", {"collector_version": V, "formatted": {"ecosystem": {"governance": {
                "number": "4.2.1", "data": "<p><strong>Score:</strong> 2/5</p>"}}}}),
            snapshot("20261201", _metrics_json(overall=60, impact=40.0, version="a" * 40)),
            snapshot("20261221", _metrics_json(overall=66, impact=55.5, governance="4/5", version="b" * 40)),
        ]
        page = _page(orchestrator, history)
        assert "2026-12-01 to 2026-12-21" in page
        assert page.count('<polyline class="series"') == 4
        assert ">Overall 66</text>" in page and ">Impact 56</text>" in page
        assert "<title>2026-12-21: Overall 66, Impact 56, Ecosystem 80, Quality 75 (metrics bbbbbbb)</title>" in page
        # Dimension changes, and section changes from each section's own first day.
        assert re.search(r"<td>Overall</td>.*?<td class=\"num up\">\+6</td>", page)
        assert re.search(r"2/5 <span class=\"muted\">\(2026-11-30\)</span></td>"
                         r"<td class=\"num\">4/5</td><td class=\"num up\">\+2</td>", page)
        assert f"compare/{'a' * 40}...{'b' * 40}" in page
        assert "<details><summary>Every day's scores</summary>" in page

    def test_a_missing_day_breaks_the_line(self, orchestrator):
        history = [snapshot(day, _metrics_json(impact=impact)) for day, impact in
                   (("20261201", 50.0), ("20261202", None), ("20261203", 60.0), ("20261204", 61.0))]
        page = _page(orchestrator, history)
        # Impact: a lone point, then a line; the other three: one line each.
        assert page.count('<polyline class="series"') == 4
        assert page.count('fill="var(--s2)"') == 1

    def test_one_version_throughout_links_no_changes(self, orchestrator):
        history = [snapshot("20261201", _metrics_json()), snapshot("20261202", _metrics_json())]
        page = _page(orchestrator, history)
        assert "The framework changed" not in page
        assert "No section's score changed" in page


class TestOrchestrator:
    def test_version_is_this_checkout(self):
        version = collector_version()
        assert version is None or re.fullmatch(r"[0-9a-f]{40}", version)

    def test_metrics_json_records_the_version(self, orchestrator, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.collector_version", lambda: "c" * 40)
        orchestrator.write_metrics(tmp_path, {"repo": {}}, {"repo": _metrics()})
        data = json.loads((tmp_path / "repo-metrics" / "metrics.json").read_text())
        assert data["collector_version"] == "c" * 40
        # Not a data/YYYYMMDD directory: no earlier days to show.
        assert "Over time" not in (tmp_path / "repo-metrics" / "report.html").read_text()

    def test_report_in_a_day_directory_shows_earlier_days(self, orchestrator, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.collector_version", lambda: V)
        _write(tmp_path, "20261219", "repo", _metrics_json(overall=40, version=None))
        _write(tmp_path, "20261220", "repo", _metrics_json(overall=50))
        today = tmp_path / "20261221"
        orchestrator.write_metrics(today, {"repo": {}}, {"repo": _metrics()})
        page = (today / "repo-metrics" / "report.html").read_text()
        assert "<h2>Over time</h2>" in page
        # The day without a version isn't part of it.
        assert "2026-12-20 to 2026-12-21" in page

    def test_metrics_json_holds_the_history_with_today(self, orchestrator, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.collector_version", lambda: V)
        _write(tmp_path, "20261220", "repo", _metrics_json(overall=50))
        today = tmp_path / "20261221"
        # A rerun replaces the day's first result instead of adding to it.
        _write(tmp_path, "20261221", "repo", _metrics_json(overall=1))
        orchestrator.write_metrics(today, {"repo": {}}, {"repo": _metrics()})
        data = json.loads((today / "repo-metrics" / "metrics.json").read_text())
        assert data["history"][0] == {
            "date": "2026-12-20", "overall": 50, "impact": 50.0, "ecosystem": 80.0, "quality": 75.0}
        assert [d["date"] for d in data["history"]] == ["2026-12-20", "2026-12-21"]
        assert data["history"][1]["overall"] == data["metrics"]["overall_score"]

    def test_no_history_outside_a_day_directory(self, orchestrator, tmp_path):
        orchestrator.write_metrics(tmp_path / "output", {"repo": {}}, {"repo": _metrics()})
        data = json.loads((tmp_path / "output" / "repo-metrics" / "metrics.json").read_text())
        assert "history" not in data and isinstance(data["improvements"], list)

    def test_the_configured_start_date_restarts_the_history(self, orchestrator, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.collector_version", lambda: V)
        _write(tmp_path, "20261220", "repo", _metrics_json(overall=50))
        orchestrator.history_since = "20261221"
        today = tmp_path / "20261221"
        orchestrator.write_metrics(today, {"repo": {}}, {"repo": _metrics()})
        assert "collected on two days since the history started" in (
            today / "repo-metrics" / "report.html").read_text()

    def test_a_failed_report_fails_its_package_alone(self, orchestrator, tmp_path, monkeypatch):
        monkeypatch.setattr("orchestrator.collector_version", lambda: V)
        calls = []

        def history(data_dir, repo, **kwargs):
            calls.append(repo)
            if repo == "a":
                raise RuntimeError("boom")
            return []
        monkeypatch.setattr("orchestrator.package_history", history)
        today = tmp_path / "20261221"
        with pytest.raises(RuntimeError, match="Dashboard output failed for: a"):
            orchestrator.write_metrics(today, {"a": {}, "b": {}}, {"a": _metrics(), "b": _metrics()})
        assert calls == ["a", "b"]
        assert (today / "b-metrics" / "report.html").exists()
        assert not (today / "a-metrics" / "report.html").exists()
        # It loses the report and what comes from it, not its metrics.
        data = json.loads((today / "a-metrics" / "metrics.json").read_text())
        assert data["metrics"] and "history" not in data and "improvements" not in data

    def test_a_start_date_that_is_not_a_date_stops_the_run(self, tmp_path):
        config = Path("config/orchestrator.yaml").read_text()
        assert "  since: 0 " in config
        path = tmp_path / "orchestrator.yaml"
        path.write_text(config.replace("  since: 0 ", '  since: "next week"'))
        with pytest.raises(ValueError, match="score_history.since .* is not a date: 'next week'"):
            MetricsOrchestrator(config_path=str(path))

    def test_the_shipped_config_has_no_start_date(self, orchestrator):
        assert orchestrator.history_since is None
