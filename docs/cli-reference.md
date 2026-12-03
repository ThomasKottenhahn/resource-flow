# CLI Reference

Resource Flow provides the command-line utility `rflow` for parsing, solving, and generating reports from `.rf` files.

---

## Usage Syntax

```bash
rflow <file_path> [-o <output>] [--json] [--time-unit s|min|h] [--variants "<arg>"] [--solver exact|local]
```

### Options

| Option | Short | Description |
| :--- | :--- | :--- |
| `--output` | `-o` | Optional output directory or filename prefix. Exports `plan.txt` and `flow.mermaid` (or `plan.json` with `--json`, `variants.txt` / `variants.json` with `--variants`). |
| `--json` | | Print or export the result as machine-readable JSON instead of text and Mermaid. |
| `--time-unit` | | Time unit for the execution metrics: `s`, `min` (default) or `h`. |
| `--variants` | | List the variants of a product instead of solving the file's `make` statements. See [Listing variants](#listing-variants). |
| `--solver` | | `exact` (default) or `local`. Picks the solver for the plan and for `--variants`. See [Choosing a solver](#choosing-a-solver). |
| `--help` | `-h` | Show help message and exit. |

### Language server

```bash
rflow lsp [--stdio]
```

Starts the language server, speaking LSP over stdin and stdout. The VS Code extension runs this command (see the `resourceFlow.server.command` setting). `--stdio` is accepted and ignored, because stdio is the only transport. The command must be exactly `rflow lsp` or `rflow lsp --stdio`, so a recipe file named `lsp` is passed as `rflow ./lsp`.

---

## Examples

### Terminal Execution

Print execution summary to stdout:

```bash
rflow examples/05_tomato_pasta.rf
```

### Export Execution Plan & Mermaid Graph

Save execution plan and graph visualization:

```bash
rflow examples/05_tomato_pasta.rf -o ./build
```

Generated files:
- **`./build/plan.txt`**: Detailed process execution schedule, scaled input quantities, and aggregated costs.
- **`./build/flow.mermaid`**: Mermaid TD flowchart string.

### Choosing a solver

```bash
rflow examples/13_cinnamon_buns.rf --solver local
rflow examples/13_cinnamon_buns.rf --variants "10 bun [organic]" --solver local
```

- **`exact`** (the default) searches every candidate plan and returns the best one for the goals. Its run time can grow exponentially on large recipe graphs.
- **`local`** is a faster heuristic. It builds a plan greedily, solving each ingredient as its own small query, then improves the whole plan by swapping one producer, supplier or variant at a time. It stops when no swap helps, or after 10,000 tried plans, with a warning on stderr.
- **`local` is heuristic but always valid.** Its plan meets every tag requirement, relational goal and tool limit, but it may cost more or take longer than the `exact` optimum.
- **When `local` finds no valid plan**, it fails with `No solution found by local search; try --solver exact`. A plan may still exist: a heuristic can't prove there is none, so run `--solver exact` to check.
- Any other value is rejected with a usage error (exit code 2).

### Listing variants

List the variant combinations of a product, for recipes that use wildcard inputs (see [Variations](language-guide.md#step-10-variations)):

```bash
rflow examples/13_cinnamon_buns.rf --variants "bun"
rflow examples/13_cinnamon_buns.rf --variants "10 bun [organic]"
```

The argument has the form `"[QUANTITY [UNIT]] PRODUCT [TAG, !TAG, ...]"`.

- **Without a quantity**, each combination that can be made is listed.
- **With a quantity**, each combination also gets the cost and time of its cheapest and its fastest plan.
- **Tags** filter the list to combinations that can meet them. Only flag tags and negated tags (`!tag`) are allowed here, not goals or `key: value` tags.
- **The file's `make` statements are ignored**, and so are tool limits: every process is available.
- **Entries are sorted alphabetically** by variant name, one slot after another.

Text output (`--time-unit` applies):

```text
bun (10 piece) [organic] — slots: filling
filling=brown_butter_cinnamon  cheapest: 8.38 € / 130 min  fastest: 8.98 € / 115 min
filling=classic_cinnamon  cheapest: 8.74 € / 70 min  fastest: 9.34 € / 55 min
```

If no combination fits, the output is `no variants of bun satisfy [organic]`.

With `--json`, the output looks like this. Without a quantity, the `quantity`, `cheapest` and `fastest` keys are left out:

```json
{
  "product": "bun",
  "quantity": { "value": 10, "unit": "piece" },
  "tags": ["organic"],
  "currency": "€",
  "time_unit": "min",
  "slots": ["filling"],
  "variants": [
    {
      "choices": { "filling": { "variant": "brown_butter_cinnamon", "tags": ["butter_filling", "cinnamon"] } },
      "cheapest": { "cost": 8.38, "time": 130 },
      "fastest": { "cost": 8.98, "time": 115 }
    },
    {
      "choices": { "filling": { "variant": "classic_cinnamon", "tags": ["butter_filling", "cinnamon", "organic"] } },
      "cheapest": { "cost": 8.74, "time": 70 },
      "fastest": { "cost": 9.34, "time": 55 }
    }
  ]
}
```

- **`tags` on a choice are the guaranteed tags**, the ones written on that resource. Tags that arrive through propagation, like `organic` on a home-made filling, are requested with the tag filter instead.
- **`-o` writes a file.** With a directory (`-o ./build/`), the file is `variants.json` or `variants.txt` inside it. With a prefix (`-o ./build/buns`), it is `buns_variants.json` or `buns_variants.txt`.

Exit codes:

- **`0`** on success, including an empty `variants` list.
- **`1`** on any error, with a message on stderr. Examples are an unknown product (`'bunn' is not produced or defined anywhere`), a quantity of zero, or a goal inside the argument.
