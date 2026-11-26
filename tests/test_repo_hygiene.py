"""Ticket 16-04: repo hygiene, packaging and install docs for the LSP rewrite (ADR-0011 D12).

T-001 build artefacts are not committed, T-002 packaging ships every subpackage,
T-003 install docs match the new extension.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from setuptools import find_packages

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]
QUICKSTART = "vscode-extension/resource-flow/vsc-extension-quickstart.md"


def test_T001_build_artefacts_are_not_committed() -> None:
    result = subprocess.run(
        ["git", "ls-files", "*.vsix", QUICKSTART],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == ""


def test_T002_packaging_finds_all_subpackages() -> None:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)

    include = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    assert include == ["resource_flow*"]
    assert "resource_flow.solvers" in find_packages(where=REPO_ROOT, include=include)


@pytest.mark.parametrize(
    ("text", "present"),
    [
        ("resourceFlow.server.command", True),
        ("npx @vscode/vsce package", True),
        ("npm install -g @vscode/vsce", False),
    ],
    ids=["T-003-settings-documented", "T-003-packaging-command", "T-003-no-global-vsce"],
)
def test_T003_readme_install_docs_match_extension(text: str, present: bool) -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert (text in readme) is present
