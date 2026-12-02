"""Ticket 16-14: hover and go-to-definition. ``T-nnn`` are the test plan rows."""

from pathlib import Path

import pytest

from resource_flow import analysis
from resource_flow.analysis.definition import definition_at
from resource_flow.analysis.hover import hover_at
from resource_flow.analysis.prepare import prepare
from resource_flow.analysis.types import Location, Position, Range

NAV = Path(__file__).parent / "fixtures" / "lsp" / "navigation"
SOUP = str(NAV / "soup.rf")
SOUP_TEXT = (NAV / "soup.rf").read_text(encoding="utf-8")
LIDL = str(NAV / "shops" / "lidl.rf")
ALDI = str(NAV / "shops" / "aldi.rf")


def offset_of(text: str, needle: str, nth: int = 0, end: bool = False) -> int:
    """The offset of the ``nth`` occurrence of ``needle`` (its start, or its end)."""
    at = -1
    for _ in range(nth + 1):
        at = text.index(needle, at + 1)
    return at + (len(needle) if end else 1)


def soup(**kwargs):
    return prepare(SOUP_TEXT, SOUP, **kwargs)


def places(locations: list[Location]) -> set[tuple[str, int, int, int, int]]:
    return {
        (Path(loc.path).name, loc.range.start.line, loc.range.start.character, loc.range.end.line, loc.range.end.character)
        for loc in locations
    }


CARROTS_IN_LET = offset_of(SOUP_TEXT, "300 g carrots", end=True)


def test_t001_definition_of_a_resource_is_every_def_and_producer():
    locations = definition_at(soup(), CARROTS_IN_LET)
    wash_output = SOUP_TEXT.splitlines()[6].index("1 kg carrots;") + len("1 kg ")
    assert places(locations) == {
        ("lidl.rf", 0, 10, 0, 17),
        ("aldi.rf", 0, 9, 0, 16),
        ("soup.rf", 6, wash_output, 6, wash_output + len("carrots")),
    }
    assert len(locations) == 3


def test_t002_ranges_use_the_line_index_of_the_target_file():
    # A two-unit character and a `€` stand before the def on its own line; the broken statement is excised.
    lidl = "-- prices\r\n\U0001F4B6 €; def 300 g carrots [cost: 20] at Lidl;\r\n"
    prepared = soup(files={LIDL: lidl})
    locations = definition_at(prepared, CARROTS_IN_LET)
    in_lidl = [loc for loc in locations if Path(loc.path).name == "lidl.rf"]
    assert [loc.range for loc in in_lidl] == [Range(Position(1, 16), Position(1, 23))]


def test_t003_resource_that_is_only_produced():
    offset = offset_of(SOUP_TEXT, "chopped carrots", nth=0)
    locations = definition_at(soup(), offset)
    line = SOUP_TEXT.splitlines()[10]
    start = line.index("chopped carrots")
    assert places(locations) == {("soup.rf", 10, start, 10, start + len("chopped carrots"))}


@pytest.mark.parametrize(
    "needle, nth, expected",
    [
        pytest.param("veggies", 0, ("soup.rf", 7, 4, 7, 11), id="T-004-macro"),
        pytest.param("kitchen", 0, ("soup.rf", 9, 4, 9, 11), id="T-004-module-in-use"),
        pytest.param("chop", 0, ("soup.rf", 10, 4, 10, 8), id="T-004-label-in-use"),
    ],
)
def test_t004_single_site_symbols(needle, nth, expected):
    locations = definition_at(soup(), offset_of(SOUP_TEXT, needle, nth))
    assert places(locations) == {expected}
    assert len(locations) == 1


def test_t005_supplier_is_every_def_at_it():
    locations = definition_at(soup(), offset_of(SOUP_TEXT, "Lidl"))
    assert places(locations) == {("soup.rf", 5, 9, 5, 15), ("lidl.rf", 0, 10, 0, 17)}


def test_t006_use_source_is_the_start_of_the_imported_file():
    locations = definition_at(soup(), offset_of(SOUP_TEXT, "./shops/lidl"))
    assert places(locations) == {("lidl.rf", 0, 0, 0, 0)}


@pytest.mark.parametrize(
    "needle",
    [
        pytest.param("organic", id="T-007-tag"),
        pytest.param("kg", id="T-007-unit"),
        pytest.param("make", id="T-007-keyword"),
        pytest.param("7.5", id="T-007-number"),
        pytest.param("cheapest", id="T-007-goal"),
    ],
)
def test_t007_symbols_without_a_definition(needle):
    assert definition_at(soup(), offset_of(SOUP_TEXT, needle)) == []


def test_t007_whitespace():
    assert definition_at(soup(), SOUP_TEXT.index("\n\n") + 1) == []


def test_t008_the_end_of_a_word_still_hits_it():
    prepared = soup()
    inside = definition_at(prepared, offset_of(SOUP_TEXT, "300 g carrots", end=False) + len("300 g "))
    assert inside
    assert definition_at(prepared, CARROTS_IN_LET) == inside


GOLDEN_CARROTS = (
    "**carrots** · basic\n"
    "\n"
    "- 300 g · cost 20 · at Lidl (`shops/lidl.rf:1`)\n"
    "- 1 kg · cost 55 · at Aldi (`shops/aldi.rf:1`)\n"
    "\n"
    "Produced by: `wash`"
)


def test_t009_resource_hover_is_the_golden_string():
    hover = hover_at(soup(), CARROTS_IN_LET)
    assert hover is not None
    assert hover.markdown == GOLDEN_CARROTS
    assert hover.range == Range(Position(7, 20), Position(7, 27))


def test_t010_hover_caps_at_ten_entries():
    source = "".join(f"def {n + 1} g bulk at S{n};\n" for n in range(12))
    prepared = prepare(source, str(NAV / "bulk.rf"))
    hover = hover_at(prepared, source.index("bulk") + 1)
    assert hover is not None
    lines = hover.markdown.splitlines()
    assert sum(line.startswith("- ") for line in lines) == 10
    assert lines[-1] == "+2 more"


def test_t010_cap_counts_defs_and_producers_together():
    source = "".join(f"def {n + 1} g bulk at S{n};\n" for n in range(9))
    source += "".join(f"p{n}: 1 in{n} -> 1 g bulk;\n" for n in range(3))
    hover = hover_at(prepare(source, str(NAV / "mixed.rf")), source.index("bulk") + 1)
    assert hover is not None
    assert sum(line.startswith("- ") for line in hover.markdown.splitlines()) == 9
    assert hover.markdown.endswith("\n\nProduced by: `p0`\n\n+2 more")


def test_t010_producers_shown_as_one_entry_are_counted_once():
    source = "".join(f"[cost: 1]: 1 in{n} -> 1 bulk;\n" for n in range(12))
    hover = hover_at(prepare(source, str(NAV / "unlabelled.rf")), source.index("bulk") + 1)
    assert hover is not None
    assert hover.markdown == "**bulk** · produced\n\nProduced by: an unlabelled process"


def test_t011_def_in_the_entry_file_has_no_location():
    hover = hover_at(soup(), offset_of(SOUP_TEXT, "onions"))
    assert hover is not None
    assert hover.markdown == "**onions** · basic\n\n- 2 kg · at Lidl"


@pytest.mark.parametrize(
    "needle, expected",
    [
        pytest.param("veggies", "**veggies** · macro\n\n```\nlet veggies = 300 g carrots\n```", id="T-012-macro"),
        pytest.param(
            "wash",
            "**wash** · process\n\n```\nwash: 1 kg dirty carrots -> 1 kg carrots\n```",
            id="T-012-label",
        ),
        pytest.param(
            "chop",
            "**chop** · process\n\n```\nchop [time: 5 min, organic]: 1 kg carrots -> 1 kg chopped carrots\n```",
            id="T-012-label-with-tags",
        ),
    ],
)
def test_t012_macro_and_label(needle, expected):
    hover = hover_at(soup(), offset_of(SOUP_TEXT, needle))
    assert hover is not None
    assert hover.markdown == expected


def test_t013_module_and_supplier():
    prepared = soup()
    module = hover_at(prepared, offset_of(SOUP_TEXT, "kitchen"))
    assert module is not None
    assert module.markdown == "**kitchen** · module\n\nfile: soup.rf\n\n1 process · 0 defs · 0 macros"
    supplier = hover_at(prepared, offset_of(SOUP_TEXT, "Lidl"))
    assert supplier is not None
    assert supplier.markdown == "**Lidl** · supplier · 2 defs"


@pytest.mark.parametrize(
    "source, needle, nth, expected",
    [
        pytest.param(SOUP_TEXT, "organic", 1, "**organic** · intersect flag", id="T-014-intersect"),
        pytest.param("def 1 a [co2: 3];\n", "co2", 0, "**co2** · metric", id="T-014-metric"),
        pytest.param("def 1 a [vegan];\n", "vegan", 0, "**vegan** · flag", id="T-014-flag"),
    ],
)
def test_t014_tags(source, needle, nth, expected):
    hover = hover_at(prepare(source, str(NAV / "tags.rf")), offset_of(source, needle, nth))
    assert hover is not None
    assert hover.markdown == expected


def test_t015_min_is_a_unit_in_a_tag_and_a_goal_keyword_in_a_query():
    prepared = soup()
    unit = hover_at(prepared, offset_of(SOUP_TEXT, "5 min") + len("5 "))
    assert unit is not None
    assert unit.markdown == "**min** · unit · time"
    source = "def 1 a [co2: 3];\nmake 1 a [min co2];\n"
    goal = prepare(source, str(NAV / "goal.rf"))
    assert hover_at(goal, offset_of(source, "min co2")) is None


def test_t015_currency():
    hover = hover_at(soup(), offset_of(SOUP_TEXT, "DKK"))
    assert hover is not None
    assert hover.markdown == "**DKK** · currency"


@pytest.mark.parametrize(
    "needle",
    [
        pytest.param("make", id="T-016-keyword"),
        pytest.param("7.5", id="T-016-number"),
        pytest.param("cheapest", id="T-016-goal"),
    ],
)
def test_t016_nothing_to_show(needle):
    assert hover_at(soup(), offset_of(SOUP_TEXT, needle)) is None


def test_t016_whitespace():
    assert hover_at(soup(), SOUP_TEXT.index("\n\n") + 1) is None


def test_t017_a_syntax_error_elsewhere_does_not_disable_navigation():
    broken = SOUP_TEXT.replace("convert 1 EUR = 7.5 DKK;", "convert nonsense here ;;")
    prepared = prepare(broken, SOUP)
    assert prepared.outcome.errors
    offset = offset_of(broken, "300 g carrots", end=True)
    found = definition_at(prepared, offset)
    assert len(found) == 3
    assert places(found) == places(definition_at(soup(), CARROTS_IN_LET))
    hover = hover_at(prepared, offset)
    assert hover is not None
    assert hover.markdown == GOLDEN_CARROTS


def test_t018_public_api_json():
    position = Position(7, 27)  # right after ``carrots`` in the ``let``
    hover = analysis.hover(SOUP_TEXT, SOUP, position)
    assert hover is not None
    assert hover.to_json() == {
        "range": {"start": {"line": 7, "character": 20}, "end": {"line": 7, "character": 27}},
        "markdown": GOLDEN_CARROTS,
    }

    def location(path: str, line: int, start: int) -> dict:
        end = {"line": line, "character": start + len("carrots")}
        return {"path": path, "range": {"start": {"line": line, "character": start}, "end": end}}

    found = [loc.to_json() for loc in analysis.definition(SOUP_TEXT, SOUP, position)]
    for item in found:
        item["path"] = Path(item["path"]).relative_to(NAV).as_posix()
    # Sorted by (path, start).
    assert found == [
        location("shops/aldi.rf", 0, 9),
        location("shops/lidl.rf", 0, 10),
        location("soup.rf", 6, 33),
    ]


TWO_CUTS = "mod a {\n    cut: 1 x -> 1 y;\n}\nmod b {\n    cut: 1 p -> 1 q;\n}\n"


@pytest.mark.parametrize(
    "nth, line, statement",
    [
        pytest.param(0, 1, "cut: 1 x -> 1 y", id="T-004-duplicate-label-first"),
        pytest.param(1, 4, "cut: 1 p -> 1 q", id="T-004-duplicate-label-second"),
    ],
)
def test_t004_a_duplicated_label_declaration_is_its_own_site(nth, line, statement):
    prepared = prepare(TWO_CUTS, str(NAV / "cuts.rf"))
    offset = offset_of(TWO_CUTS, "cut", nth)
    assert places(definition_at(prepared, offset)) == {("cuts.rf", line, 4, line, 7)}
    hover = hover_at(prepared, offset)
    assert hover is not None
    assert hover.markdown == f"**cut** · process\n\n```\n{statement}\n```"


@pytest.mark.parametrize(
    "source, expected",
    [
        pytest.param(
            "use ./lib;\nlet veg = 1 leek;\nsoup: veg -> 1 broth;\n",
            ("main.rf", 1, 4, 1, 7),
            id="T-004-reference-prefers-the-entry-file",
        ),
        pytest.param(
            "use ./lib;\nsoup: veg -> 1 broth;\n",
            ("lib.rf", 0, 4, 0, 7),
            id="T-004-reference-to-an-imported-macro",
        ),
    ],
)
def test_t004_macro_reference(source, expected):
    lib = {str(NAV / "lib.rf"): "let veg = 1 kale;\n"}
    prepared = prepare(source, str(NAV / "main.rf"), files=lib)
    assert places(definition_at(prepared, offset_of(source, "veg -> "))) == {expected}
