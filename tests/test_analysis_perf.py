"""Ticket 16-12, T-018: ``validate`` stays fast on the shipped examples."""

import os
import time
from pathlib import Path

import pytest

from resource_flow.analysis import validate

EXAMPLES = sorted((Path(__file__).parent.parent / "examples").glob("*.rf"))
BUDGET_SECONDS = 0.4 if os.environ.get("CI") else 0.2


@pytest.fixture(scope="module", autouse=True)
def warm_up():
    """Compile the grammar once, as a long-running server has."""
    validate("def 1 x;\n", "warm.rf")


def _timed(text: str, path: str) -> float:
    started = time.perf_counter()
    validate(text, path)
    return time.perf_counter() - started


@pytest.mark.slow
@pytest.mark.parametrize("example", EXAMPLES, ids=lambda path: f"T-018-{path.stem}")
def test_t018_validate_is_fast_when_warm(example):
    text = example.read_text(encoding="utf-8")
    validate(text, str(example))  # this file's own first call
    # Best of five, so that another process taking the CPU for a moment can't fail the test.
    best = min(_timed(text, str(example)) for _ in range(5))
    assert best < BUDGET_SECONDS


def test_t018_there_are_examples_to_measure():
    assert EXAMPLES
