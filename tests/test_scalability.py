"""4.3.7 Scalability Assessment: whether the Spack recipe builds the package
to run across nodes. Shown unscored: a dependency is capability, not
measured scaling."""

from formatters.dashboard import DashboardFormatter
from formatters.dashboard.common import rescore_section
from formatters.dashboard.quality import PERFORMANCE_SUBMETRICS, scalability_row


def _dep(variants=(), versions=("all",)):
    return {"versions": list(versions), "variants": list(variants), "dep_flags": ["build", "link"],
            "platform": "all", "target": "all"}


def _spack(name="pkg", **deps):
    return {"name": name, "dependencies": {"languages": ["c"], "cmake": _dep(), **deps}, "dependents": {}}


_GAP = object()


def _format(spack, overrides=None):
    dependency_info = {} if spack is _GAP else {"spack": spack}
    metrics = {"dimensions": {}, "dependency_info": dependency_info}
    return DashboardFormatter().format(metrics, overrides or {})["quality"]["performance"]["data"]


def _value(row):
    return row.split("\n")[0].removeprefix("<p><strong>Scalability Assessment:</strong> ").removesuffix("</p>")


class TestScalabilityRow:
    def test_required_mpi(self):
        assert _value(scalability_row(_spack(mpi=_dep()))) == "Uses MPI (required)"

    def test_optional_mpi_names_the_variant(self):
        assert _value(scalability_row(_spack(mpi=_dep(["+mpi"])))) == "Uses MPI (when built with +mpi)"

    def test_mpi_for_some_versions_only(self):
        row = scalability_row(_spack(mpi=_dep(["conduit=mpi"], ["<25.6.0"]), gasnet=_dep(versions=["25.09.0>"])))
        assert _value(row) == ("Uses MPI (when built with conduit=mpi, some versions only); "
                               "GASNet (some versions only)")

    def test_other_runtimes_count(self):
        assert _value(scalability_row(_spack(gasnet=_dep()))) == "Uses GASNet (required)"

    def test_an_mpi_implementation_has_no_mpi_dependency(self):
        assert _value(scalability_row(_spack("openmpi", hwloc=_dep()))) == "Is an MPI implementation"

    def test_no_runtime(self):
        row = scalability_row(_spack(kokkos=_dep()))
        assert _value(row) == "No MPI or other runtime for running across nodes in the Spack recipe"
        assert "doesn't rule out scaling" in row

    def test_says_capability_not_measured_scaling(self):
        assert "not how well it scales" in scalability_row(_spack(mpi=_dep()))

    def test_no_recipe(self):
        assert _value(scalability_row(None)) == "Not measured: Spack has no recipe for this repository"

    def test_never_marked(self):
        for spack in (_spack(mpi=_dep()), _spack(), _spack("mpich"), None):
            row = scalability_row(spack)
            assert "✓" not in row and "✗" not in row


class TestPerformanceSection:
    def test_every_submetric_has_a_row(self):
        html = _format(_spack(mpi=_dep(["+mpi"])))
        for label in PERFORMANCE_SUBMETRICS:
            assert f"<strong>{label}:</strong>" in html
        assert html.count("Not yet implemented") == len(PERFORMANCE_SUBMETRICS) - 1

    def test_unscored(self):
        html = _format(_spack(mpi=_dep()))
        assert "<strong>Score:</strong> Not collected" in html
        assert rescore_section(html) == html

    def test_overrides_still_apply(self):
        html = _format(_spack(mpi=_dep()), {"quality/performance": {
            "Performance Portability Assessment": "N/A"}})
        assert "<strong>Performance Portability Assessment:</strong> N/A" in html
        assert "Uses MPI (required)" in html

    def test_an_override_replaces_the_measured_row(self):
        html = _format(_spack(mpi=_dep()), {"quality/performance": {
            "Scalability Assessment": "Weak scaling to 8,192 nodes on Frontier"}})
        assert "<strong>Scalability Assessment:</strong> Weak scaling to 8,192 nodes on Frontier" in html
        assert "Uses MPI" not in html
        assert "From the Spack recipe" not in html

    def test_without_a_recipe_the_row_says_so(self):
        html = _format(None)
        assert "Spack has no recipe for this repository" in html
        assert "<strong>Score:</strong> Not collected" in html

    def test_a_spack_gap_leaves_the_section_a_stub(self):
        assert _format(_GAP) is None
        html = _format(_GAP, {"quality/performance": {"Scalability Assessment": "N/A"}})
        assert "<strong>Scalability Assessment:</strong> N/A" in html

    def test_recipe_values_are_escaped(self):
        html = _format(_spack(mpi=_dep(["<b>x</b>"])))
        assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html
