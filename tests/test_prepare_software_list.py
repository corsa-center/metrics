"""Unit tests for MetricsOrchestrator.prepare_software_list's group slicing.

The round-robin group split exists because a full-portfolio run's GitHub
API request volume is already close to the hourly quota before any
retries -- see the config/orchestrator.yaml rate_limiting comments and the
1e6c834/ccc561d commits. Splitting the catalog into N slices and running
one per scheduled invocation caps what any single run attempts.
"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from catalog.catalog import Catalog
from orchestrator import MetricsOrchestrator


def _catalog(names):
    return {
        name: {"name": name, "repo_url": f"https://github.com/org/{name}"}
        for name in names
    }


@pytest.fixture
def orch():
    o = MetricsOrchestrator(config_path="config/orchestrator.yaml")
    return o


async def _prepare(orch, catalog, **kwargs):
    orch.catalog = Catalog()
    orch.catalog.load = AsyncMock(return_value=catalog)
    result = await orch.prepare_software_list(**kwargs)
    return set(result[1])


class TestNoGrouping:
    def test_group_count_absent_returns_everything(self, orch):
        result = asyncio.run(_prepare(orch, _catalog(["a", "b", "c"])))
        assert len(result) == 3

    def test_group_count_of_one_returns_everything(self, orch):
        result = asyncio.run(_prepare(orch, _catalog(["a", "b", "c"]), group=0, group_count=1))
        assert len(result) == 3


class TestGrouping:
    def test_splits_into_equal_ish_slices(self, orch):
        catalog = _catalog([f"pkg{i}" for i in range(10)])
        group0 = asyncio.run(_prepare(orch, catalog, group=0, group_count=2))
        group1 = asyncio.run(_prepare(orch, catalog, group=1, group_count=2))
        assert len(group0) == 5
        assert len(group1) == 5

    def test_groups_are_disjoint_and_cover_everything(self, orch):
        catalog = _catalog([f"pkg{i}" for i in range(11)])  # odd count
        group0 = asyncio.run(_prepare(orch, catalog, group=0, group_count=2))
        group1 = asyncio.run(_prepare(orch, catalog, group=1, group_count=2))
        # names0 = {p["name"] for p in group0}
        # names1 = {p["name"] for p in group1}
        assert group0.isdisjoint(group1)
        assert group0 | group1 == {f"pkg{i}" for i in range(11)}

    def test_slicing_is_stable_regardless_of_catalog_order(self, orch):
        names = [f"pkg{i}" for i in range(10)]
        forward = asyncio.run(_prepare(orch, _catalog(names), group=0, group_count=2))
        backward = asyncio.run(_prepare(orch, _catalog(list(reversed(names))), group=0, group_count=2))
        assert forward == backward

    def test_filter_software_bypasses_grouping(self, orch):
        # Targeting one package by name should never depend on which
        # group it happens to fall in.
        catalog = _catalog(["kokkos", "hdf5"])
        result = asyncio.run(_prepare(
            orch, catalog, filter_software="kokkos", group=1, group_count=2
        ))
        assert len(result) == 1
        assert "kokkos" in result


class TestProcessedPackagesFilter:
    def test_processed_packages_filter(self, orch):
        catalog = _catalog([f"pkg{i}" for i in range(11)])
        result = asyncio.run(_prepare(orch, catalog, processed_packages={'pkg4': 4, 'pkg5': 5, 'pkg6': 6}))
        assert len(result) == 8

    def test_max_packages_limits_processed_packages_filter(self, orch):
        catalog = _catalog([f"pkg{i}" for i in range(11)])
        result = asyncio.run(_prepare(orch, catalog, max_packages=3, processed_packages={'pkg4': 4, 'pkg5': 5, 'pkg6': 6}))
        assert len(result) == 3


class TestMaxPackages:
    def test_none_keeps_everything(self, orch):
        result = asyncio.run(_prepare(orch, _catalog(["a", "b", "c"]), max_packages=None))
        assert len(result) == 3

    def test_a_limit_truncates(self, orch):
        result = asyncio.run(_prepare(orch, _catalog(["a", "b", "c"]), max_packages=2))
        assert len(result) == 2

    def test_zero_means_none_not_unlimited(self, orch):
        result = asyncio.run(_prepare(orch, _catalog(["a", "b", "c"]), max_packages=0))
        assert result == set()


class TestSingleRepo:
    """--repo/--repo-type/--name scan one repository without a catalog, so
    an individual maintainer can run this against their own project."""

    def test_builds_a_one_entry_catalog_without_the_catalog_url(self, orch):
        async def go():
            # Patched to blow up: the catalog must not be fetched at all.
            orch.catalog = Catalog()
            orch.catalog.load = AsyncMock(side_effect=AssertionError)
            return await orch.prepare_software_list(
                repo="https://github.com/HDFGroup/hdf5", repo_type="github", name="HDF5"
            )

        catalog, software_list = asyncio.run(go())
        assert software_list == ["HDF5"]
        assert catalog == {"HDF5": {
            "name": "HDF5",
            "repo_url": "https://github.com/HDFGroup/hdf5",
            "repo_type": "github",
        }}

    def test_a_repo_without_a_name_is_rejected(self, orch):
        # The name keys both the catalog and the metrics output, so a None
        # would otherwise travel all the way to a `None-metrics/` directory.
        with pytest.raises(ValueError, match="name is required"):
            asyncio.run(orch.prepare_software_list(
                repo="https://github.com/HDFGroup/hdf5", repo_type="github"
            ))


class TestCatalogFetchFailure:
    def test_unreachable_catalog_raises_instead_of_returning_empty(self, orch):
        # An empty dict made a scheduled run report success with 0 packages.
        orch.catalog = Catalog()
        orch.catalog._fetch_catalog_files = AsyncMock(return_value=None)
        orch.catalog.catalog_url = "https://github.com/HDFGroup/hdf5"
        with pytest.raises(RuntimeError, match="software catalog"):
            asyncio.run(orch.prepare_software_list())


class TestLeastRecent:
    """The scheduled collection takes a batch a day, so the order decides
    which packages are refreshed and which wait."""

    @staticmethod
    def _collect(data, day, name, **metadata):
        path = data / day / f"{name}-metrics"
        path.mkdir(parents=True)
        (path / "metrics.json").write_text(json.dumps({"metadata": metadata}))

    @staticmethod
    def _order(orch, catalog, **kwargs):
        orch.catalog = Catalog()
        orch.catalog.load = AsyncMock(return_value=catalog)
        return asyncio.run(orch.prepare_software_list(least_recent=True, **kwargs))[1]

    def test_never_collected_first_then_oldest(self, orch, tmp_path):
        orch.output_path = tmp_path / "20261229"
        self._collect(tmp_path, "20261227", "a")
        self._collect(tmp_path, "20261220", "b")
        self._collect(tmp_path, "20261228", "b")
        self._collect(tmp_path, "20261225", "c")
        assert self._order(orch, _catalog(["a", "b", "c", "new"])) == ["new", "c", "a", "b"]
        assert self._order(orch, _catalog(["a", "b", "c", "new"]), max_packages=2) == ["new", "c"]

    @pytest.mark.parametrize("before, now", [
        ({"published": True}, {"published": False}),
        ({}, {"published": False}),
        ({"published": False}, {}),
        ({"published": False}, {"published": False, "preview_key": {"x25519": "k"}}),
        ({"published": False, "preview_key": {"x25519": "k"}},
         {"published": False, "preview_key": {"x25519": "new"}}),
    ])
    def test_a_changed_publish_setting_goes_first(self, orch, tmp_path, before, now):
        orch.output_path = tmp_path / "20261229"
        self._collect(tmp_path, "20261220", "old")
        self._collect(tmp_path, "20261228", "changed", **before)
        catalog = _catalog(["old", "changed"])
        catalog["changed"].update(now)
        assert self._order(orch, catalog) == ["changed", "old"]

    def test_an_unset_published_is_the_same_as_true(self, orch, tmp_path):
        orch.output_path = tmp_path / "20261229"
        self._collect(tmp_path, "20261220", "old")
        self._collect(tmp_path, "20261228", "same", published=True)
        assert self._order(orch, _catalog(["old", "same"])) == ["old", "same"]

    @pytest.mark.parametrize("text", ["not json", "[]", '{"metadata": null}'])
    def test_an_unreadable_file_goes_first(self, orch, tmp_path, text):
        orch.output_path = tmp_path / "20261229"
        self._collect(tmp_path, "20261220", "old")
        self._collect(tmp_path, "20261228", "bad")
        (tmp_path / "20261228" / "bad-metrics" / "metrics.json").write_text(text)
        assert self._order(orch, _catalog(["old", "bad"])) == ["bad", "old"]

    def test_without_earlier_days_the_order_is_by_name(self, orch, tmp_path):
        orch.output_path = tmp_path / "missing" / "20261229"
        assert self._order(orch, _catalog(["b", "a"])) == ["a", "b"]

    def test_batches_cover_the_catalog_before_repeating(self, orch, tmp_path):
        catalog = _catalog([f"pkg{i:02}" for i in range(78)])
        seen = []
        for day in ("20261229", "20261230", "20261231", "20270101"):
            orch.output_path = tmp_path / day
            batch = self._order(orch, catalog, max_packages=20)
            for name in batch:
                self._collect(tmp_path, day, name)
            seen += batch
        assert set(seen[:78]) == set(catalog)
        assert seen[78:] == ["pkg00", "pkg01"]
