"""Pure tag combination rules for Tag Propagation and Intersect Tags.

No I/O and no model imports. Inputs are never mutated.
"""

from __future__ import annotations

_NON_FLAG_TAGS = frozenset({"basic", "discrete"})


def is_flag_tag(tag: str) -> bool:
    """Return True if the tag is a flag that may propagate.

    Definition properties (`basic`, `discrete`) and key-value metrics
    (e.g. `co2: 5`, anything containing `:`) never propagate.
    """
    return tag not in _NON_FLAG_TAGS and ":" not in tag


def combine_output_tags(
    input_tag_sets: list[frozenset[str]],
    written: frozenset[str],
    negated: frozenset[str],
    variant_tags: frozenset[str],
    intersect_tags: frozenset[str],
    propagation: bool,
) -> frozenset[str]:
    """Compute the tag set of a process output.

    result = (union_part ∪ intersect_part ∪ written − negated) ∪ variant_tags

    - With propagation on, the union part is the union of all inputs' flag
      tags minus the intersect tags, and the intersect part is the
      intersection of all inputs' flag tags restricted to the intersect tags.
      With zero inputs both parts are empty.
    - With propagation off, both parts are empty.
    - Variant tags are never removed by `negated`, never filtered by
      `intersect_tags`, and are present whether propagation is on or off.
    """
    flag_inputs = [frozenset(t for t in tags if is_flag_tag(t)) for tags in input_tag_sets]

    union_part: frozenset[str] = frozenset()
    intersect_part: frozenset[str] = frozenset()
    if propagation and flag_inputs:
        all_tags = frozenset().union(*flag_inputs)
        common = frozenset.intersection(*flag_inputs)
        union_part = all_tags - intersect_tags
        intersect_part = common & intersect_tags

    result = (union_part | intersect_part | written) - negated
    return frozenset(result | variant_tags)
