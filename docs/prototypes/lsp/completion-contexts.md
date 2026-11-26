# Completion contexts (draft)

Status: draft, under discussion in the LSP-rewrite grilling session (2026-11-24).

`|` marks the cursor. The context is found by scanning tokens backward from the cursor
inside the current statement (see ADR-0011). Symbols come from parsing the file with the
statement under the cursor cut out, plus everything its imports export.

| # | Context | Example | Offered (kind) |
|---|---------|---------|----------------|
| 1 | Start of a statement (top level) | `\|` | `def let mod use make convert intersect propagation` (keyword) |
| 2 | Start of a statement inside `mod { }` | `mod shop { \| }` | as 1, minus `make` and `propagation` (keyword) |
| 3 | After `use` | `use \|` | modules declared in this file, sibling `.rf` file stems, `./` and `../` sub-directories (module) |
| 4 | After `use x::` | `use kitchen::\|` | sub-modules of `x`, also inside `{ a, \| }` (module) |
| 5 | After `at` | `def 1 kg flour at \|` | suppliers seen anywhere in the program (supplier) |
| 6 | After a number in a resource slot | `chop: 300 \|` | units (unit), resource names (resource) |
| 7 | After a unit | `chop: 300 g \|` | resource names (resource) |
| 8 | Bare item in a multiset | `make \|`, `a: x, \| -> y` | resource names, macros (`let`) (resource, macro) |
| 9 | After `?` | `a: 1 ?\|` | wildcard slot names already used in this process (resource) |
| 10 | Inside `[ ]` on a resource, `def` or process header | `def 1 kg flour [\|]` | `cost: time: discrete basic` and every flag/metric tag seen in the program, `!` + those (tag) |
| 11 | Inside `[ ]` on a `make` | `make 1 bread [\|]` | `min max cheapest fastest any`, metric tags for relational goals (keyword, tag) |
| 12 | After `min` / `max` in tags | `make 1 bread [min \|]` | `cost time` and custom numeric tags (tag) |
| 13 | After `kv_tag:` number | `[cost: 4 \|]` | currencies `€ $ £` and every currency named in `convert`, units for `time:` (currency, unit) |
| 14 | After `with` / `using` | `bake: dough -> bread with \|` | tools used anywhere in the program, resource names (resource) |
| 15 | After `propagation` | `propagation \|` | `on off` (keyword) |
| 16 | After `intersect` / its commas | `intersect organic, \|` | flag tags seen in the program, excluding ones already listed (tag) |
| 17 | After `convert <n>` or `= <n>` | `convert 1 \|` | currencies (currency) |
| 18 | Inside a `--` comment or a string | `-- todo \|` | nothing |
| 19 | Process label position | `\|: a -> b` | nothing (labels are new names) |

## Item `detail` text

| Kind | Example detail |
|------|----------------|
| resource (basic def) | `basic · 300 g · cost 20 · at Lidl` |
| resource (produced) | `produced by chop, roast` |
| macro | `let veggies = 300 g carrots, 1 onion` |
| module | `module · shops/lidl.rf` |
| supplier | `supplier · 12 defs` |
| tag | `metric` / `flag` / `intersect flag` |
