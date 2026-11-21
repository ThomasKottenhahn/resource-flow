"""Ticket 15-12: docs and new examples for propagation, intersect and variations.

T-001 (every doc snippet parses and solves) is `tests/test_doc_examples.py` itself. The test here
only pins that the Variations step actually contributes snippets to it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from resource_flow.cli import main
from resource_flow.parser import RecipeParser
from resource_flow.solvers import RecipeSolver

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
EXAMPLES = ROOT / "examples"
PROTOTYPES = DOCS / "prototypes" / "variations"
LANGUAGE_GUIDE = (DOCS / "language-guide.md").read_text(encoding="utf-8")

EXAMPLE_FILES = [
    ("13_cinnamon_buns.rf", "bakery.rf"),
    ("14_chilli.rf", "chilli.rf"),
]


def run_cli(capsys, *argv: str) -> str:
    with patch("sys.argv", ["rflow", *argv]):
        main()
    return capsys.readouterr().out


def strip_to_definitions(text: str) -> list[str]:
    """Process and def lines only: no comments, blank lines or make statements."""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("--") or "make " in line:
            continue
        lines.append(re.sub(r"\s+", " ", line))
    return lines


def test_t001_variations_step_has_solvable_snippets() -> None:
    step = LANGUAGE_GUIDE.split("## Step 10. Variations", 1)[1]
    snippets = re.findall(r"^```text\s*\n(.*?)^```", step, re.MULTILINE | re.DOTALL)
    rf_snippets = [s for s in snippets if "->" in s]
    assert len(rf_snippets) >= 4
    assert any("?" in s for s in rf_snippets)


@pytest.mark.parametrize("name", [e[0] for e in EXAMPLE_FILES], ids=["T-002-13", "T-002-14"])
def test_t002_examples_solve(name: str) -> None:
    ctx = RecipeParser().parse_file(str(EXAMPLES / name))
    assert ctx.query.query
    RecipeSolver(ctx).solve()


def test_t002_buns_pick_brown_butter_at_golden_cost(capsys) -> None:
    plan = json.loads(run_cli(capsys, str(EXAMPLES / "13_cinnamon_buns.rf"), "--json"))
    names = {inp["name"] for step in plan["plan"] for inp in step["inputs"]}
    assert "brown_butter_cinnamon" in names
    assert "classic_cinnamon" not in names
    assert plan["metrics"]["total_cost"] == 8.38


@pytest.mark.parametrize("example, prototype", EXAMPLE_FILES, ids=["T-003-13", "T-003-14"])
def test_t003_examples_match_prototypes(example: str, prototype: str) -> None:
    ours = strip_to_definitions((EXAMPLES / example).read_text(encoding="utf-8"))
    theirs = strip_to_definitions((PROTOTYPES / prototype).read_text(encoding="utf-8"))
    assert ours == theirs


def test_t004_chilli_variants_match_prototype_json(capsys) -> None:
    out = run_cli(capsys, str(EXAMPLES / "14_chilli.rf"), "--variants", "2600 g chilli", "--json")
    expected = json.loads((PROTOTYPES / "chilli-variants.json").read_text(encoding="utf-8"))
    expected = {k: v for k, v in expected.items() if not k.startswith("_")}
    assert json.loads(out) == expected


def test_t005_cli_flags_are_documented() -> None:
    cli_source = (ROOT / "resource_flow" / "cli.py").read_text(encoding="utf-8")
    flags = set(re.findall(r'"(--[a-z][a-z-]*)"', cli_source)) - {"--solver"}
    assert {"--variants", "--json", "--time-unit", "--output"} <= flags
    reference = (DOCS / "cli-reference.md").read_text(encoding="utf-8")
    missing = sorted(f for f in flags if f not in reference)
    assert not missing


def test_t006_stale_frozen_prose_removed() -> None:
    assert "strips the `[frozen]` tag" not in LANGUAGE_GUIDE
    assert "[!frozen]" in LANGUAGE_GUIDE


@pytest.mark.parametrize(
    "needle",
    ["intersect", "propagation off", "?filling", "--variants"],
    ids=["T-007-intersect", "T-007-propagation", "T-007-slot", "T-007-variants"],
)
def test_t007_language_guide_covers_concept(needle: str) -> None:
    assert needle in LANGUAGE_GUIDE


@pytest.mark.skipif(shutil.which("mkdocs") is None, reason="mkdocs not installed")
def test_t008_site_builds_strict(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-d", str(tmp_path / "site")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
