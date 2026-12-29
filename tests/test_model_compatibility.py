"""Release-specific compatibility for numeric artifacts under the frozen protocols."""

import pytest

from machinarch.learning.artifacts import compatible_dependencies, dependencies
from machinarch.neural.artifacts import neural_dependencies


@pytest.mark.parametrize("neural", [True, False])
def test_dependency_gate_only_allows_the_verified_release_pair(neural: bool) -> None:
    packages = neural_dependencies() if neural else dependencies()
    old = {**packages, "machinarch": "0.1.0"}
    current = {**packages, "machinarch": "0.2.0"}
    assert compatible_dependencies(old, old)
    assert compatible_dependencies(current, current)
    assert compatible_dependencies(old, current)
    assert not compatible_dependencies(current, old)
    assert not compatible_dependencies(old, {**current, "machinarch": "0.2.1"})
    assert not compatible_dependencies({**old, "machinarch": "0.1.1"}, current)
    for package in current.keys() - {"machinarch"}:
        assert not compatible_dependencies(old, {**current, package: "different"})
        assert not compatible_dependencies({k: v for k, v in old.items() if k != package}, current)
    assert not compatible_dependencies({**old, "unexpected": "1"}, current)


@pytest.mark.parametrize("release", ["0.1.0", "0.2.0", "1.0.0"])
def test_candidate_requires_identical_numeric_stack(release: str) -> None:
    current = {**neural_dependencies(), "machinarch": "1.1.0rc1"}
    previous = {**current, "machinarch": release}
    assert compatible_dependencies(previous, current)
    assert not compatible_dependencies({**previous, "numpy": "different"}, current)
    assert not compatible_dependencies(current, previous)
