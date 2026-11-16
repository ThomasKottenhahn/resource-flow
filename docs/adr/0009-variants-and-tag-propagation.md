# 9. Variants via Pre-Solve Expansion, and Tag Propagation

Date: 2026-11-16

## Status

Accepted.

## Context

Recipes often have interchangeable ingredients that produce "the same thing in a different flavour": a chilli with kidney or black beans, buns with cinnamon or cardamom filling. Tags could approximate this (`bun [cinnamon]`), but only if every process along the way repeated the flavour tag by hand, and there was no way to list the possible flavours. Separately, process outputs carried exactly the tags written on them, so `organic` flour never made `organic` bread.

## Decision

1. **Wildcard inputs and process templates.** A process input can match by tag instead of by name, through a named slot (`200 g ?filling [butter_filling]`). Before solving, every template is expanded into one concrete process per binding. Processes downstream are expanded per input variant, so the choice cascades. The search itself is unchanged and picks between expansions like any other alternative.
2. **Variants are only wildcard bindings.** A variant is identified by the bound resource's name. A slot name means one choice per product. Ordinary tags are never expanded, which keeps the expansion bounded by what authors explicitly model.
3. **Tag propagation is on by default.** Flag tags flow from inputs to outputs, by union unless the tag is declared `intersect`, in which case all inputs must carry it. Negation on an output overrides both. `propagation off;` in the entry file restores override behaviour for ordinary tags. Variants always cascade.
4. **Generate, then validate.** Because ordinary tags are only known on an assembled DAG, the recipe solver prunes producers only by explicit negation, computes real tags bottom-up on each candidate DAG, and discards invalid ones.
5. **`--variants "<qty?> product [tags]"`** lists the variant combinations of a product, and with a quantity solves each twice (cheapest, fastest).

## Consequences

- **Breaking change**: state tags (`[frozen]`, `[chopped]`) now leak downstream unless the consuming process negates them. Examples, docs and tests are migrated with explicit negations.
- The exact solver explores more dead-end DAGs under generate-then-validate. Performance is addressed by the local search solver (ADR-0010).
- Expansions have no identity of their own in output. Plans show the source label, and the chosen resource appears among the step's inputs.
- The number of expansions grows with the product of slot options. This is accepted, because only explicitly modelled slots expand.
