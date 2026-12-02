"""Ticket 16-13: completion items. ``T-nnn`` are the test plan rows; ``|`` marks the cursor.

The plan writes goal brackets after ``make`` (``make 1 b [|``). The grammar, and the
cursor scanner of ticket 07, put them in front: ``[|] make 1 b``. These tests do the same.
"""

from pathlib import Path

from typing import get_args

import pytest

import resource_flow.analysis as analysis
from resource_flow.analysis.completion import complete_at
from resource_flow.analysis.prepare import prepare
from resource_flow.analysis.types import CompletionKind, Position
from resource_flow.parser import UNIT_NAMES

FIXTURES = Path(__file__).parent / "fixtures" / "lsp" / "completion"
# A path that need not exist; ``./shops/lidl`` is next to it on disk.
ENTRY = str(FIXTURES / "main.rf")

# Program F of the test plan.
F = """\
use ./shops/lidl;
let veggies = 300 g carrots;
mod kitchen { mod oven { } chop: 1 carrots -> 1 chopped; }
intersect vegan;
convert 1 € = 7.48 DKK;
bake: 1 carrots -> 1 bread with knife;
"""


def items_at(marked: str, path: str = ENTRY, files=None, program: str = F):
    """Complete at the ``|`` of ``program + marked``."""
    source = program + marked
    offset = source.index("|")
    source = source.replace("|", "", 1)
    prep = prepare(source, path, files, cursor_offset=offset)
    return source, complete_at(prep, offset)


def labels(items, kind=None) -> set[str]:
    return {i.label for i in items if kind is None or i.kind == kind}


def only(items, label: str, kind: str | None = None):
    found = [i for i in items if i.label == label and (kind is None or i.kind == kind)]
    assert len(found) == 1, found
    return found[0]


def test_t001_top_level_keywords():
    _, items = items_at("|", program="")
    assert [i.label for i in items] == "def let mod use make convert intersect propagation".split()
    assert {i.kind for i in items} == {"keyword"}


def test_t002_module_keywords():
    _, items = items_at("mod m { | }", program="")
    assert [i.label for i in items] == "def let mod use convert intersect".split()


def test_t003_use_lists_directory_and_in_file_modules(tmp_path):
    (tmp_path / "lidl.rf").write_text("def 1 a;\n", encoding="utf-8")
    (tmp_path / "aldi.rf").write_text("def 1 b;\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")
    (tmp_path / "shops").mkdir()
    (tmp_path / ".hidden").mkdir()
    _, items = items_at("use |", path=str(tmp_path / "main.rf"), program="mod local { }\n")
    assert labels(items) == {"lidl", "aldi", "./shops/", "../", "local"}
    assert {i.kind for i in items} == {"module"}
    assert only(items, "lidl").detail == "module · lidl.rf"


def test_t003_typed_directory_is_listed_in_full(tmp_path):
    (tmp_path / "shops").mkdir()
    (tmp_path / "shops" / "lidl.rf").write_text("def 1 a;\n", encoding="utf-8")
    (tmp_path / "shops" / "inner").mkdir()
    source, items = items_at("use ./shops/|", path=str(tmp_path / "main.rf"), program="")
    assert labels(items) == {"./shops/lidl", "./shops/inner/"}
    assert items[0].replace_range.start.character == len("use ")


def test_t003_own_file_is_not_offered(tmp_path):
    (tmp_path / "main.rf").write_text("", encoding="utf-8")
    (tmp_path / "other.rf").write_text("", encoding="utf-8")
    _, items = items_at("use |", path=str(tmp_path / "main.rf"), program="")
    assert "main" not in labels(items)
    assert "other" in labels(items)


def test_t004_overlay_files_are_importable(tmp_path):
    new = tmp_path / "new.rf"
    assert not new.exists()
    _, items = items_at("use |", path=str(tmp_path / "main.rf"), files={str(new): "def 1 a;\n"}, program="")
    assert "new" in labels(items, "module")


def test_t005_untitled_offers_only_in_file_modules():
    _, items = items_at("use |", path="untitled:Untitled-1", program="mod local { }\n")
    assert labels(items) == {"local"}


def test_t005_missing_directory_does_not_raise(tmp_path):
    _, items = items_at("use |", path=str(tmp_path / "gone" / "main.rf"), program="")
    assert labels(items) == {"../"}


@pytest.mark.parametrize(
    "marked, expected, excluded",
    [
        pytest.param("use kitchen::|", {"oven"}, set(), id="T-006-after-colons"),
        pytest.param("use kitchen::{chop, |", {"oven"}, {"chop"}, id="T-006-in-braces"),
        pytest.param("use kitchen::{oven, |", set(), {"oven"}, id="T-006-listed-is-excluded"),
    ],
)
def test_t006_sub_modules(marked, expected, excluded):
    _, items = items_at(marked)
    assert labels(items) == expected
    assert not labels(items) & excluded
    assert {i.kind for i in items} <= {"module"}


def test_t006_sub_modules_of_an_imported_file():
    _, items = items_at("use ./shops/lidl::|")
    fresh = only(items, "fresh")
    assert (fresh.kind, fresh.detail) == ("module", "module · shops/lidl.rf")
    assert labels(items) == {"fresh"}


def test_t006_imported_file_modules_respect_exclusions():
    _, items = items_at("use ./shops/lidl::{fresh, |")
    assert items == []


def test_t010_macros_of_an_imported_file():
    _, items = items_at("make |")
    lidlbox = only(items, "lidlbox")
    assert (lidlbox.kind, lidlbox.detail) == ("macro", "let lidlbox = 2 carrots")


def test_t007_suppliers():
    _, items = items_at("def 1 kg flour at |")
    item = only(items, "Lidl")
    assert (item.kind, item.detail) == ("supplier", "supplier · 1 defs")


def test_t008_after_a_number_units_and_resources():
    _, items = items_at("p: 300 |")
    assert labels(items, "unit") == set(UNIT_NAMES)
    assert only(items, "carrots").kind == "resource"


def test_t009_after_a_unit_only_resources():
    _, items = items_at("p: 300 g |")
    assert "carrots" in labels(items, "resource")
    assert not labels(items, "unit")


def test_t010_bare_position_resources_and_macros():
    _, items = items_at("make |")
    assert only(items, "carrots").kind == "resource"
    veggies = only(items, "veggies")
    assert (veggies.kind, veggies.detail) == ("macro", "let veggies = 300 g carrots")


def test_t011_detail_of_a_basic_def():
    _, items = items_at("make |")
    assert only(items, "carrots").detail == "basic · 300 g · cost 20 · at Lidl"


def test_t012_detail_of_a_produced_resource():
    _, items = items_at("make |")
    assert only(items, "chopped").detail == "produced by chop"
    assert only(items, "bread").detail == "produced by bake"


def test_t012_several_producers_are_listed_once_each():
    program = "a: 1 x -> 1 y;\nb: 1 x -> 1 y;\nb: 1 z -> 1 y;\n"
    _, items = items_at("make |", program=program)
    assert only(items, "y").detail == "produced by a, b"


def test_t013_wildcard_slots_of_the_same_process():
    _, items = items_at("p: 1 ?veg [v], 1 ?|\nchop2: 1 ?other [v] -> 1 x;")
    assert [(i.label, i.kind) for i in items] == [("veg", "resource")]


def test_t014_resource_tags():
    _, items = items_at("def 1 a [|")
    assert {i.kind for i in items} == {"tag"}
    assert labels(items) >= {"cost:", "time:", "discrete", "basic", "organic", "vegan"}
    assert only(items, "cost:").insert_text == "cost: "
    assert only(items, "organic").insert_text == "organic"
    assert "cost" not in labels(items)


def test_t014_tag_details():
    _, items = items_at("def 1 a [|")
    details = {i.label: i.detail for i in items}
    assert details["cost:"] == "metric"
    assert details["organic"] == "flag"
    assert details["vegan"] == "intersect flag"
    _, negated = items_at("def 1 a [!|")
    assert {i.label: i.detail for i in negated}["!vegan"] == "intersect flag"


def test_t014_custom_metrics_come_with_a_colon():
    _, items = items_at("def 1 a [|", program=F + "def 1 x [co2: 1 kg];\n")
    assert only(items, "co2:").insert_text == "co2: "


@pytest.mark.parametrize(
    "marked, absent",
    [
        pytest.param("def 1 a [organic, |", "organic", id="T-015-flag"),
        pytest.param("def 1 a [cost: 4, |", "cost:", id="T-015-metric"),
        pytest.param("def 1 a [|, organic]", "organic", id="T-015-listed-after-cursor"),
    ],
)
def test_t015_listed_tags_are_excluded(marked, absent):
    _, items = items_at(marked)
    assert absent not in labels(items)
    assert "vegan" in labels(items)


def test_t016_negated_flags_only():
    source, items = items_at("def 1 a [!|")
    assert labels(items) >= {"!organic", "!vegan"}
    assert not any(i.label.endswith(":") or not i.label.startswith("!") for i in items)
    assert items[0].replace_range.start.character == source.splitlines()[-1].index("!")


def test_t016_negation_excludes_listed():
    _, items = items_at("def 1 a [organic, !|")
    assert "!organic" not in labels(items)
    assert "!vegan" in labels(items)


def test_t017_goal_keywords_and_metrics():
    _, items = items_at("[|] make 1 b")
    assert [i.label for i in items if i.kind == "keyword"] == ["min", "max", "cheapest", "fastest", "any"]
    assert labels(items, "tag") == {"cost", "time"}


def test_t018_only_metrics_after_min():
    _, items = items_at("[min |] make 1 b", program=F + "def 1 x [co2: 1 kg];\n")
    assert labels(items) == {"cost", "time", "co2"}
    assert {i.kind for i in items} == {"tag"}


@pytest.mark.parametrize(
    "marked, expected",
    [
        pytest.param("def 1 a [cost: 4 |", {"€", "$", "£", "DKK"}, id="T-019-cost"),
        pytest.param("p [time: 5 |]: 1 a -> 1 b;", {"s", "min", "h"}, id="T-019-time"),
        pytest.param("def 1 a [co2: 5 |", set(UNIT_NAMES), id="T-019-custom"),
    ],
)
def test_t019_value_units(marked, expected):
    _, items = items_at(marked)
    assert labels(items) == expected


def test_t020_tools_and_resources():
    _, items = items_at("bake2: 1 a -> 1 b with |")
    assert only(items, "knife").detail == "tool"
    assert "carrots" in labels(items)


@pytest.mark.parametrize(
    "marked, expected",
    [
        pytest.param("propagation |", {"on", "off"}, id="T-021-propagation"),
        pytest.param("intersect vegan, |", {"basic", "discrete", "organic"}, id="T-021-intersect"),
        pytest.param("convert 1 |", {"€", "$", "£", "DKK"}, id="T-021-convert"),
    ],
)
def test_t021_small_contexts(marked, expected):
    _, items = items_at(marked)
    assert labels(items) == expected


@pytest.mark.parametrize(
    "marked",
    [
        pytest.param("-- |", id="T-022-comment"),
        pytest.param("bak|: 1 a -> 1 b;", id="T-022-label"),
        pytest.param('use "./sh|', id="T-022-string"),
    ],
)
def test_t022_nothing_to_complete(marked):
    _, items = items_at(marked)
    assert items == []


def test_t023_replace_range_covers_the_partial_word():
    source, items = items_at("p: 300 g carr|")
    item = only(items, "carrots")
    line = source.count("\n")
    assert item.replace_range.start.line == line == item.replace_range.end.line
    last = source.splitlines()[-1]
    assert (item.replace_range.start.character, item.replace_range.end.character) == (
        last.index("carr"),
        len(last),
    )


@pytest.mark.parametrize(
    "marked, expected, typed",
    [
        pytest.param("def 1 a [org|", "organic", "org", id="T-023-resource-tag"),
        pytest.param("def 1 a [!org|", "!organic", "!org", id="T-023-negated-tag"),
        pytest.param("use kitchen::o|", "oven", "o", id="T-023-sub-module"),
        pytest.param("def 1 kg flour at Li|", "Lidl", "Li", id="T-023-supplier"),
        pytest.param("[min co|] make 1 b", "cost", "co", id="T-023-goal-metric"),
        pytest.param("[chea|] make 1 b", "cheapest", "chea", id="T-023-goal-keyword"),
        pytest.param("propagation o|", "on", "o", id="T-023-propagation"),
        pytest.param("convert 1 DK|", "DKK", "DK", id="T-023-currency"),
        pytest.param("p: 300 g carr|", "carrots", "carr", id="T-023-resource"),
        pytest.param("p: 1 ?v|", None, "v", id="T-023-wildcard-excludes-the-word-itself"),
    ],
)
def test_t023_partial_words_are_replaced(marked, expected, typed):
    source, items = items_at(marked)
    if expected is None:
        assert not items
        return
    item = only(items, expected)
    last = source.splitlines()[-1]
    assert item.replace_range.start.line == item.replace_range.end.line == source.count("\n")
    assert last[item.replace_range.start.character:item.replace_range.end.character] == typed


def test_t023_empty_prefix_is_an_empty_range():
    _, items = items_at("p: 300 g |")
    item = only(items, "carrots")
    assert item.replace_range.start == item.replace_range.end


def test_t024_broken_document():
    program = "def 1 a;\nmake x;\n[chea"
    broken = F + program
    # The last statement has no "]" and no ";".
    prep = prepare(broken, ENTRY, cursor_offset=len(broken))
    goals = complete_at(prep, len(broken))
    assert {"cheapest", "min", "max", "fastest", "any"} <= labels(goals, "keyword")
    assert "a" in prep.index.resources
    # In the same document, elsewhere.
    offset = broken.index("make x") + len("make ")
    elsewhere = complete_at(prepare(broken, ENTRY, cursor_offset=offset), offset)
    assert "a" in labels(elsewhere, "resource")


def test_t024_earlier_unparsable_statement_does_not_hide_symbols():
    _, items = items_at("make |", program="def 1 a;\nbogus ((;\n")
    assert "a" in labels(items, "resource")


def test_t025_resource_is_listed_once():
    program = F + "def 1 kg carrots at Aldi;\nwash: 1 dirty carrots -> 1 carrots;\n"
    _, items = items_at("make |", program=program)
    carrots = [i for i in items if i.label == "carrots" and i.kind == "resource"]
    assert len(carrots) == 1
    assert carrots[0].detail.startswith("basic · ")  # a definition wins over the producer


def test_never_offers_duplicates():
    for marked in ("make |", "p: 3 |", "def 1 a [|", "use |"):
        _, items = items_at(marked)
        keys = [(i.label, i.kind) for i in items]
        assert len(keys) == len(set(keys)), marked


def test_t026_public_api():
    source = F + "make "
    lines = source.splitlines()
    items = analysis.complete(source, ENTRY, Position(len(lines) - 1, len(lines[-1])))
    order = list(get_args(CompletionKind))
    assert items == sorted(items, key=lambda i: (order.index(i.kind), i.label))
    assert {"carrots", "veggies"} <= {i.label for i in items}
    carrots = next(i for i in items if i.label == "carrots").to_json()
    assert carrots == {
        "label": "carrots",
        "kind": "resource",
        "detail": "basic · 300 g · cost 20 · at Lidl",
        "insertText": "carrots",
        "replaceRange": {
            "start": {"line": len(lines) - 1, "character": len(lines[-1])},
            "end": {"line": len(lines) - 1, "character": len(lines[-1])},
        },
    }
