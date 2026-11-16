import pytest

from resource_flow.tags import combine_output_tags, is_flag_tag


def fs(*tags: str) -> frozenset[str]:
    return frozenset(tags)


# --- is_flag_tag -----------------------------------------------------------

@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("organic", id="T-001-organic"),
        pytest.param("contains_nuts", id="T-001-contains_nuts"),
    ],
)
def test_is_flag_tag_plain_flags_are_true(tag):
    assert is_flag_tag(tag) is True


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("basic", id="T-002-basic"),
        pytest.param("discrete", id="T-002-discrete"),
    ],
)
def test_is_flag_tag_definition_properties_are_false(tag):
    assert is_flag_tag(tag) is False


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("co2: 5", id="T-003-co2"),
        pytest.param("cost: 2.0", id="T-003-cost"),
    ],
)
def test_is_flag_tag_metrics_are_false(tag):
    assert is_flag_tag(tag) is False


# --- combine_output_tags ---------------------------------------------------

@pytest.mark.parametrize(
    "inputs, written, negated, variant_tags, intersect_tags, propagation, expected",
    [
        pytest.param(
            [fs("organic", "co2: 5", "discrete"), fs("cinnamon")],
            fs(), fs(), fs(), fs(), True,
            fs("organic", "cinnamon"),
            id="T-004-union-filters-non-flags",
        ),
        pytest.param(
            [fs("organic"), fs("organic", "x")],
            fs(), fs(), fs(), fs("organic"), True,
            fs("organic", "x"),
            id="T-005-intersect-kept-when-all-inputs-carry",
        ),
        pytest.param(
            [fs("organic"), fs("contains_nuts")],
            fs(), fs(), fs(), fs("organic"), True,
            fs("contains_nuts"),
            id="T-006-intersect-and-union-per-tag",
        ),
        pytest.param(
            [],
            fs("filled"), fs(), fs("cardamom"), fs(), True,
            fs("filled", "cardamom"),
            id="T-007-zero-inputs-nothing-propagates",
        ),
        pytest.param(
            [fs("organic")],
            fs(), fs(), fs(), fs("organic"), True,
            fs("organic"),
            id="T-008-single-input-intersect-equals-input",
        ),
        pytest.param(
            [fs("frozen", "organic")],
            fs(), fs("frozen"), fs(), fs(), True,
            fs("organic"),
            id="T-009-negation-removes-propagated-tag",
        ),
        pytest.param(
            [fs("a"), fs("a")],
            fs("b"), fs("a", "b"), fs(), fs("a"), True,
            fs(),
            id="T-010-negation-beats-union-intersect-and-written",
        ),
        pytest.param(
            [fs()],
            fs(), fs("classic_cinnamon"), fs("classic_cinnamon"), fs("classic_cinnamon"), False,
            fs("classic_cinnamon"),
            id="T-011-variants-cascade-ignore-negation-and-intersect",
        ),
        pytest.param(
            [fs("organic"), fs("frozen")],
            fs("peeled"), fs(), fs(), fs(), False,
            fs("peeled"),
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
