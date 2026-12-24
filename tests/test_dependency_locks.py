"""Dependency declarations and environment locks must stay aligned."""

from __future__ import annotations

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def _load_pyproject() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def _load_lock(name: str) -> tuple[list[str], dict[str, Requirement]]:
    includes: list[str] = []
    requirements: dict[str, Requirement] = {}
    for raw_line in (ROOT / name).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            includes.append(line[3:].strip())
            continue
        requirement = Requirement(line)
        key = canonicalize_name(requirement.name)
        assert key not in requirements, f"{name} contains duplicate {key}"
        requirements[key] = requirement
    return includes, requirements


def _assert_declared_pins(
    declared: list[str],
    locked: dict[str, Requirement],
) -> None:
    for text in declared:
        expected = Requirement(text)
        key = canonicalize_name(expected.name)
        assert key in locked, f"missing locked dependency: {expected}"
        actual = locked[key]
        assert actual.specifier == expected.specifier, (
            f"lock mismatch for {expected.name}: "
            f"declared {expected.specifier}, locked {actual.specifier}"
        )


def test_locks_are_exact_and_leaf_profiles_include_runtime():
    for name in (
        "requirements.lock",
        "requirements-dev.lock",
        "requirements-package.lock",
    ):
        includes, requirements = _load_lock(name)
        assert requirements, f"{name} has no pinned requirements"
        assert all(
            any(spec.operator == "==" for spec in requirement.specifier)
            for requirement in requirements.values()
        ), f"{name} contains a non-exact requirement"
        if name != "requirements.lock":
            assert includes == ["requirements.lock"]


def test_direct_dependencies_match_their_locks():
    project = _load_pyproject()
    _, runtime = _load_lock("requirements.lock")
    _, development = _load_lock("requirements-dev.lock")
    _, packaging = _load_lock("requirements-package.lock")

    _assert_declared_pins(project["project"]["dependencies"], runtime)
    _assert_declared_pins(
        project["project"]["optional-dependencies"]["dev"],
        development,
    )
    _assert_declared_pins(
        project["project"]["optional-dependencies"]["package"],
        packaging,
    )
    _assert_declared_pins(project["build-system"]["requires"], packaging)


def test_development_and_packaging_tools_remain_distinct():
    project = _load_pyproject()
    development_tools = {
        canonicalize_name(Requirement(item).name)
        for item in project["project"]["optional-dependencies"]["dev"]
    }
    packaging_tools = {
        canonicalize_name(Requirement(item).name)
        for item in project["project"]["optional-dependencies"]["package"]
    }
    assert development_tools.isdisjoint(packaging_tools)

    _, development = _load_lock("requirements-dev.lock")
    _, packaging = _load_lock("requirements-package.lock")
    assert all(name not in development for name in packaging_tools)
    assert all(name not in packaging for name in development_tools)


def test_supported_python_and_platform_markers_are_preserved():
    _, runtime = _load_lock("requirements.lock")
    _, development = _load_lock("requirements-dev.lock")
    _, packaging = _load_lock("requirements-package.lock")

    assert str(runtime["tomli"].marker) == 'python_version < "3.11"'
    assert str(development["exceptiongroup"].marker) == 'python_version < "3.11"'
    assert str(development["colorama"].marker) == 'sys_platform == "win32"'
    assert str(packaging["pefile"].marker) == 'sys_platform == "win32"'
    assert str(packaging["pywin32-ctypes"].marker) == 'sys_platform == "win32"'

    assert runtime["tomli"].marker.evaluate({"python_version": "3.10"})
    assert not runtime["tomli"].marker.evaluate({"python_version": "3.11"})
    assert development["exceptiongroup"].marker.evaluate(
        {"python_version": "3.10"}
    )
    assert not development["exceptiongroup"].marker.evaluate(
        {"python_version": "3.11"}
    )
    assert development["colorama"].marker.evaluate({"sys_platform": "win32"})
    assert not development["colorama"].marker.evaluate(
        {"sys_platform": "linux"}
    )
