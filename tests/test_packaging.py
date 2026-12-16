from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_metadata_and_zero_deps() -> None:
    pyproject_path = ROOT / "pyproject.toml"
    assert pyproject_path.is_file(), "pyproject.toml must exist"

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data["project"]

    assert project["name"] == "agy-usage-bar"
    assert project["version"] == "0.3.0"
    assert project["dependencies"] == []
    assert project["scripts"]["agy-usage-bar"] == "agy_usage_bar:main"

    expected_classifiers = {
        "Development Status :: 4 - Beta",
        "Environment :: Console",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Topic :: System :: Monitoring",
        "Topic :: Terminals",
    }
    assert expected_classifiers.issubset(set(project["classifiers"]))


def test_release_workflow_exists_and_has_expected_jobs() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "release.yml"
    assert workflow_path.is_file(), ".github/workflows/release.yml must exist"

    content = workflow_path.read_text(encoding="utf-8")
    for token in (
        "v*",
        "workflow_dispatch",
        "build-and-verify:",
        "github-release:",
        "pypi-publish:",
        "softprops/action-gh-release@v2",
        "pypa/gh-action-pypi-publish@release/v1",
        "SHA256SUMS.txt",
        "--list-themes",
        "ENABLE_PYPI_PUBLISH",
    ):
        assert token in content, f"Missing expected release workflow token: {token}"


def test_homebrew_formula_structure() -> None:
    formula_path = ROOT / "Formula" / "agy-usage-bar.rb"
    assert formula_path.is_file(), "Formula/agy-usage-bar.rb must exist"

    content = formula_path.read_text(encoding="utf-8")
    for token in (
        "class AgyUsageBar < Formula",
        "agy_usage_bar.py",
        "bin.install",
        'license "MIT"',
        'depends_on "python@3.11"',
        "--help",
        "--list-themes",
    ):
        assert token in content, f"Missing expected Homebrew formula token: {token}"
