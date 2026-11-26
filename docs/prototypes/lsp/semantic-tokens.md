# Semantic token legend (agreed)

Status: agreed in the LSP-rewrite grilling session (2026-11-25).

The server uses only standard LSP token types and modifiers, so every theme colours
them without extra configuration. The TextMate grammar stays responsible for keywords,
comments, strings and operators, and works when the server is down. Semantic tokens refine
what TextMate cannot tell apart (e.g. `min` as a unit in `5 min` vs. a goal in `[min cost]`,
a bare identifier as a macro vs. a resource).

| Construct | Example | Token type | Modifiers |
|-----------|---------|------------|-----------|
| Process label | `bake_bread:` | `function` | `declaration` |
| Resource name | `carrots`, `whole wheat flour` | `variable` | `declaration` on a `def` |
| Basic resource | `flour *`, `def 1 kg flour` | `variable` | `readonly` (+ `declaration` on a `def`) |
| Wildcard slot | `?veg` | `typeParameter` | |
| Macro | `veggies` | `macro` | `declaration` on a `let` |
| Module | `mod shop`, `use shops::lidl` | `namespace` | `declaration` on a `mod` |
| Supplier | `at Lidl` | `class` | |
| Flag tag | `[organic]`, `[!frozen]` (name only) | `decorator` | |
| Metric tag key | `[cost: 20]`, `[co2: 1 kg]` | `property` | |
| Goal keyword | `[min cost]`, `cheapest`, `any` | `keyword` | |
| Unit / currency | `300 g`, `5 min`, `4 EUR`, `€` | `type` | |
| Number | `300` | `number` | |

A multi-word resource name (`whole wheat flour`) is one token spanning all its words.
The `!` of a negated tag is left to TextMate as an operator.
