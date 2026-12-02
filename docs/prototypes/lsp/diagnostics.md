# Diagnostic catalog (draft)

Status: agreed (section B) / draft (spans), under discussion in the LSP-rewrite grilling session (2026-11-25).

Every diagnostic has a stable `code` (see "Diagnostic Code" in CONTEXT.md) and a span.
The span column says what the squiggle covers.

## A. Existing checks (parity with `rflow`, severity error)

| Code | Today's message | Span |
|------|-----------------|------|
| `syntax-error` | Lark `UnexpectedInput` first line | the unexpected token (or end of file) |
| `macro-redefined` | Macro 'x' is already defined. | the second `let` name |
| `macro-undefined` | Macro 'x' is used before declaration or not defined. | the reference |
| `macro-cycle` | Cyclic macro definition detected: a -> b -> a | each `let` name in the cycle |
| `wildcard-outside-inputs` | wildcards are only allowed in process inputs | `?slot` |
| `wildcard-basic` | wildcard ?x cannot be basic | `?slot ... *` |
| `wildcard-no-tags` | wildcard ?x needs at least one required tag | `?slot` |
| `wildcard-no-match` | ?x [tags] matches no resource | `?slot [tags]` |
| `output-tag-contradiction` | output 'x' both sets and negates 't' | the negated tag |
| `cost-on-produced` | Non-basic resource 'x' cannot have a cost in a transition. | `cost:` tag |
| `time-on-resource` | Resources cannot have a time tag | `time:` tag |
| `intersect-metric` | intersect: 't' is a metric, not a flag tag | the tag in `intersect` |
| `intersect-property` | intersect: 't' is a definition property, not a flag tag | the tag in `intersect` |
| `propagation-not-entry` | propagation may only be set in the entry file | the `propagation` statement |
| `propagation-duplicate` | propagation is already set | the second statement |
| `unit-incompatible` | Cannot convert unit 'g' to 'ml' | the quantity that fails |
| `currency-no-convert` | Multiple currencies used but no convert statements provided. | each foreign-currency cost |
| `currency-missing-rate` | Missing conversion for currency 'X' to base currency 'Y'. | each cost in `X` |
| `import-not-found` | [Errno 2] No such file or directory: ... | the import source in `use` |

### Syntax error wording (agreed)

Terminal names are mapped to their source text, including anonymous tokens (`::`, `->`). Terminals without a single source text are described without backticks (a name, a number, a unit, …). Whitespace and comment terminals (`SPACE`, `WS`) are dropped. The CLI and the editor show the same text.

| Input | Message | Squiggle |
|-------|---------|----------|
| `chop: 300 g carrots -> 280 g chopped` ⏎ `make 1 chopped;` | Missing `;` after this statement | zero-width, at end of `chopped` (line 1) |
| `def 300 g carrots [cost 20;` | Expected one of `,` `:` `]` `<=` …; found `20` | `20` |
| `mod kitchen {` with no `}` before end of file | Unclosed `{` for module `kitchen` | the `{` |
| stray `}` | Unexpected `}` | the `}` |

Rules, in order:

1. An unmatched brace anywhere in the file is reported first ("Unclosed `{`" or "Unexpected `}`").
2. If `;` is among the expected tokens and the unexpected token starts a new line, the message is "Missing `;` after this statement" and the squiggle goes at the end of the previous token. The same applies when a name followed by a space has absorbed the first word of the next line, and that word is a statement keyword or is followed by `:` or `[`.
3. Otherwise the message is "Expected one of …; found `<token>`" (or "found end of file"). The squiggle covers the rest of the token at the error position, or is zero-width at end of file. If nothing is expected, the message is "Unexpected `<token>`".

The expected list shows at most 6 items, then "…". Relational operators are grouped as `<=`, followed by "…" when it ends the list.

## B. New static checks (agreed for v1)

| Code | Example | Severity | Scope |
|------|---------|----------|-------|
| `label-duplicate` | `a: x -> y;` twice in one module | error (CLI too) | per module |
| `resource-no-source` | `make 1 bread;` with no process producing `bread` and no `def` | error (CLI too) | only resources reachable backwards from the entry file's `make` statements, in the merged program. Files without `make` never report it. |
| `import-has-errors` | `use ./shops/lidl;` where `lidl.rf` has errors | error | one per `use`, on the import source span: "./shops/lidl.rf has 2 errors" (the source as written, plus `.rf`), with `relatedInformation` linking each error in the imported file. The importer's other checks still run on whatever parsed in the imported file. |
| `macro-unused` | `let veggies = ...;` never referenced | warning (editor only) | only in files that contain a `make`; macros in library files are assumed exported |
| `import-unused` | `use ./shops/aldi;` contributes nothing referenced | hint, rendered faded (editor only) | per `use` statement |

In the editor, the document being validated is treated as the entry file.

Solver results ("no solution", relational goals unmet) are **not** diagnostics: the language
server never runs the solver.
