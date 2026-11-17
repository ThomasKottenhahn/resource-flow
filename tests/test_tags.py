import pytest

from resource_flow.tags import combine_output_tags, is_flag_tag


def tagset(*tags: str) -> frozenset[str]:
    return frozenset(tags)


# --- is_flag_tag -----------------------------------------------------------

@pytest.mark.parametrize(
    "tag, expected",
    [
        pytest.param("organic", True, id="T-001-organic"),
        pytest.param("contains_nuts", True, id="T-001-contains_nuts"),
        pytest.param("basic", False, id="T-002-basic"),
        pytest.param("discrete", False, id="T-002-discrete"),
        pytest.param("co2: 5", False, id="T-003-co2"),
        pytest.param("cost: 2.0", False, id="T-003-cost"),
    ],
)
def test_is_flag_tag(tag, expected):
    assert is_flag_tag(tag) is expected


# --- combine_output_tags ---------------------------------------------------

@pytest.mark.parametrize(
    "inputs, written, negated, variant_tags, intersect_tags, propagation, expected",
    [
        pytest.param(
            [tagset("organic", "co2: 5", "discrete"), tagset("cinnamon")],
            tagset(), tagset(), tagset(), tagset(), True,
            tagset("organic", "cinnamon"),
            id="T-004-union-filters-non-flags",
        ),
        pytest.param(
            [tagset("organic"), tagset("organic", "x")],
            tagset(), tagset(), tagset(), tagset("organic"), True,
            tagset("organic", "x"),
            id="T-005-intersect-kept-when-all-inputs-carry",
        ),
        pytest.param(
            [tagset("organic"), tagset("contains_nuts")],
            tagset(), tagset(), tagset(), tagset("organic"), True,
            tagset("contains_nuts"),
            id="T-006-intersect-and-union-per-tag",
        ),
        pytest.param(
            [],
            tagset("filled"), tagset(), tagset("cardamom"), tagset(), True,
            tagset("filled", "cardamom"),
            id="T-007-zero-inputs-nothing-propagates",
        ),
        pytest.param(
            [tagset("organic")],
            tagset(), tagset(), tagset(), tagset("organic"), True,
            tagset("organic"),
            id="T-008-single-input-intersect-equals-input",
        ),
        pytest.param(
            [tagset("frozen", "organic")],
            tagset(), tagset("frozen"), tagset(), tagset(), True,
            tagset("organic"),
            id="T-009-negation-removes-propagated-tag",
        ),
        pytest.param(
            [tagset("a"), tagset("a")],
            tagset("b"), tagset("a", "b"), tagset(), tagset("a"), True,
            tagset(),
            id="T-010-negation-beats-union-intersect-and-written",
        ),
        pytest.param(
            [tagset()],
            tagset(), tagset("classic_cinnamon"), tagset("classic_cinnamon"), tagset("classic_cinnamon"), False,
            tagset("classic_cinnamon"),
            id="T-011-variants-cascade-ignore-negation-and-intersect",
        ),
        pytest.param(
            [tagset("x"), tagset()],
            tagset(), tagset(), tagset("classic_cinnamon"), tagset("classic_cinnamon"), True,
            tagset("x", "classic_cinnamon"),
            id="T-011-variants-not-filtered-by-intersect-with-propagation-on",
        ),
        pytest.param(
            [tagset("organic"), tagset("frozen")],
            tagset("peeled"), tagset(), tagset(), tagset(), False,
            tagset("peeled"),
            id="T-012-propagation-off-written-only",
        ),
    ],
)
def test_combine_output_tags(
    inputs, written, negated, variant_tags, intersect_tags, propagation, expected
):
    result = combine_output_tags(
        inputs,
        written=written,
        negated=negated,
        variant_tags=variant_tags,
        intersect_tags=intersect_tags,
        propagation=propagation,
    )
    assert result == expected
