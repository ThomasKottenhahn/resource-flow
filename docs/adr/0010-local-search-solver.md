# 10. Heuristic Local Search Solver Behind a Flag

Date: 2026-11-16

## Status

Accepted.

## Context

The exact `RecipeSolver` enumerates candidate topologies, which grows exponentially on complex graphs. Generate-then-validate for propagated tags (ADR-0009) makes this worse. Cost and time are generally monotonic in quantity, so solving intermediate resources in isolation is a good estimate of their contribution. ADR-0008 removed an earlier local search because it was non-deterministic and belonged to a scheduler, not to the planner.

## Decision

1. Add `LocalSearchSolver`, implementing the existing `Solver` interface, selected with `--solver local`. `RecipeSolver` remains the default and the reference oracle.
2. **Heuristic but always valid**: the result may be sub-optimal but must pass the same full validation as the exact solver.
3. **Phase 1, greedy and lazy**: top-down from the query, posing a memoized sub-query for each ingredient that a chosen process needs.
4. **Phase 2, hill-climbing** on the whole DAG with producer, supplier and slot-variant swaps, scored by the full goal cascade. It stops at a local optimum or after 10,000 evaluations.
5. **Deterministic**: ties are broken by name. When it fails, it says "no solution found by local search" rather than "no solution exists".

## Acceptance

- 100% validity on all examples and generated benchmarks.
- Same goal value as the exact solver on every example.
- On generated graphs where the exact solver finishes: median gap ≤ 5%, worst ≤ 20%, and a valid plan in ≥ 95% of cases where exact finds one.
- ≥ 10× faster where the exact solver needs > 10 s.
- The benchmark generator gains wildcard slots and tags (including `intersect`). The benchmark script reports gap and find rate.

## Consequences

- Two solvers must stay behaviourally aligned. The shared DAG validator is the seam that keeps them honest.
- Changing the default solver is deferred until benchmarks justify it.
