import argparse
import concurrent.futures
import importlib
import json
import math
import pkgutil
import statistics
import sys
import time
import typing
from pathlib import Path

# Add project root to sys.path if not there
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from resource_flow import validation
from resource_flow.models import AggregateGoal
from resource_flow.parser import RecipeParser
from resource_flow.solvers.base import Solver

SOLVER_ALIASES = {"exact": "RecipeSolver"}
SPEEDUP_MIN_ORACLE_SECONDS = 10.0


def discover_solvers():
    """Dynamically register and return all Solver subclasses."""
    # Ensure resource_flow.solvers is imported
    import resource_flow.solvers

    # Import all submodules in resource_flow.solvers to trigger subclass registration
    package = resource_flow.solvers
    for _, module_name, _ in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        importlib.import_module(module_name)

    return Solver.__subclasses__()


def resolve_solver_name(name: str, solvers: list[type]) -> str:
    """Map an alias or class name to the name of a discovered solver class."""
    name = SOLVER_ALIASES.get(name, name)
    if name not in {s.__name__ for s in solvers}:
        raise ValueError(f"Unknown oracle solver '{name}'")
    return name


def _solve_one(solver_cls: type, rf_path: str) -> dict[str, typing.Any]:
    """Parse, solve and validate one file. Never raises; runs inside the worker process.

    `valid` is True/False when the solver returned a plan, None when it raised.
    """
    try:
        ctx = RecipeParser().parse_file(rf_path)
        start = time.perf_counter()
        dag = solver_cls(ctx).solve()
        time_ms = (time.perf_counter() - start) * 1000
        violations = validation.validate(dag, ctx.query, ctx.intersect_tags, ctx.propagation)
        if violations:
            return {"success": False, "found": False, "valid": False, "timed_out": False,
                    "time_ms": time_ms, "error": f"{len(violations)} tag violation(s)"}
        goal = next((g for g in ctx.query.goals if isinstance(g, AggregateGoal)), None)
        op, tag = (goal.op, goal.tag) if goal else ("min", "cost")
        return {"success": True, "found": True, "valid": True, "timed_out": False,
                "time_ms": time_ms, "goal": f"{op} {tag}", "value": float(dag.calculate_metric(tag))}
    except Exception as e:
        return {"success": False, "found": False, "valid": None, "timed_out": False, "error": str(e)}


def run_with_timeout(solver_cls: type, rf_path: str, timeout: float) -> dict[str, typing.Any]:
    """Run `_solve_one` in a subprocess and kill it when it exceeds `timeout` seconds."""
    executor = concurrent.futures.ProcessPoolExecutor(max_workers=1)
    try:
        future = executor.submit(_solve_one, solver_cls, rf_path)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            for proc in list(getattr(executor, "_processes", {}).values()):
                proc.terminate()
                proc.join(5)
            return {"success": False, "found": False, "valid": None, "timed_out": True,
                    "time_ms": timeout * 1000, "error": f"timeout after {timeout}s"}
        except Exception as e:  # worker crashed or the result could not be pickled
            return {"success": False, "found": False, "valid": None, "timed_out": False,
                    "error": str(e)}
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def compute_gap(op: str, value: float, oracle: float) -> float:
    """Relative gap to the oracle; positive means worse than the oracle."""
    if oracle == 0:
        return 0.0 if value == oracle else math.inf
    diff = (value - oracle) if op == "min" else (oracle - value)
    return diff / abs(oracle)


def attach_gaps(results: dict, oracle: str) -> None:
    """Add a `gap` to every non-oracle row where it and a non-timed-out oracle both found a plan."""
    for file_results in results.values():
        o = file_results.get(oracle, {})
        if not o.get("found") or o.get("timed_out"):
            continue
        for name, row in file_results.items():
            if name != oracle and row.get("found"):
                op = row.get("goal", "min cost").split()[0]
                row["gap"] = compute_gap(op, row["value"], o["value"])


def summarize(results: dict, oracle: str) -> dict[str, dict[str, typing.Any]]:
    """Per non-oracle solver: median/max gap, find rate and median speed-up."""
    summary: dict[str, dict[str, typing.Any]] = {}
    names = {n for fr in results.values() for n in fr if n != oracle}
    for name in sorted(names):
        gaps: list[float] = []
        speedups: list[float] = []
        oracle_found = subject_found = 0
        plans = invalid = 0
        for file_results in results.values():
            o, row = file_results.get(oracle), file_results.get(name)
            if o is None or row is None:
                continue
            if row.get("valid") is not None:
                plans += 1
                invalid += row["valid"] is False
            if o.get("found"):
                oracle_found += 1
                subject_found += bool(row.get("found"))
            if "gap" in row:
                gaps.append(row["gap"])
            # Oracle timeouts count as "> 10 s" with oracle_time = timeout.
            oracle_s = o.get("time_ms", 0) / 1000
            slow = o.get("timed_out") or oracle_s > SPEEDUP_MIN_ORACLE_SECONDS
            if slow and row.get("found") and row.get("time_ms"):
                speedups.append(oracle_s / (row["time_ms"] / 1000))
        summary[name] = {
            "median_gap": statistics.median(gaps) if gaps else None,
            "max_gap": max(gaps) if gaps else None,
            "find_rate": subject_found / oracle_found if oracle_found else None,
            "median_speedup": statistics.median(speedups) if speedups else None,
            "validity": (plans - invalid) / plans if plans else None,
            "invalid_plans": invalid,
            "gap_files": len(gaps),
            "speedup_files": len(speedups),
        }
    return summary


def run_benchmarks(
    data_dir: Path,
    oracle: str | None = None,
    timeout: float = 300,
    solvers: list[type] | None = None,
    runner: typing.Callable[[type, str, float], dict[str, typing.Any]] = run_with_timeout,
):
    """Run all solvers against all .rf files in data_dir.

    `oracle` is a solver class name (resolve aliases with `resolve_solver_name` first);
    with it, rows also carry gaps.
    """
    solvers = solvers if solvers is not None else discover_solvers()
    if oracle and oracle not in {s.__name__ for s in solvers}:
        raise ValueError(f"Oracle '{oracle}' is not among the benchmarked solvers")
    rf_files = sorted(data_dir.glob("*.rf"))

    if not rf_files:
        print(f"No .rf files found in {data_dir}")
        return {}

    results: dict[str, dict[str, typing.Any]] = {
        rf_file.name: {s.__name__: runner(s, str(rf_file), timeout) for s in solvers}
        for rf_file in rf_files
    }
    if oracle:
        attach_gaps(results, oracle)
    return results


def _fmt(value: float | None, pattern: str = "{:.3f}") -> str:
    return "n/a" if value is None else pattern.format(value)


def print_report(results, oracle: str | None = None):
    """Print a performance report."""
    print("\n=== Benchmark Report ===")

    if not results:
        print("No results to report.")
        return

    solvers = list(list(results.values())[0].keys())

    # Header
    header = f"{'File':<30} | " + " | ".join([f"{s:<15}" for s in solvers])
    print(header)
    print("-" * len(header))

    # Rows
    for rf_name, file_results in results.items():
        row = f"{rf_name:<30} | "
        for solver_name in solvers:
            res = file_results.get(solver_name, {"success": False, "error": "Missing"})
            if res.get("timed_out"):
                row += f"{'TIMEOUT':<15} | "
            elif res["success"]:
                row += f"{res['time_ms']:<15.2f} | "
            else:
                row += f"{'FAIL':<15} | "
        print(row)

    if oracle:
        print(f"\n=== Details vs oracle {oracle} ===")
        print(f"{'File':<30} | {'Solver':<20} | {'Time ms':>10} | {'Found':<5} | {'Valid':<5} | "
              f"{'Value':>12} | {'Gap':>8}")
        for rf_name, file_results in results.items():
            for solver_name, res in file_results.items():
                time_ms = "TIMEOUT" if res.get("timed_out") else _fmt(res.get("time_ms"), "{:.2f}")
                valid = "n/a" if res.get("valid") is None else str(res["valid"])
                print(f"{rf_name:<30} | {solver_name:<20} | {time_ms:>10} | "
                      f"{str(bool(res.get('found'))):<5} | {valid:<5} | "
                      f"{_fmt(res.get('value'), '{:.4f}'):>12} | {_fmt(res.get('gap'), '{:.4f}'):>8}")

        print(f"\n=== Summary vs oracle {oracle} ===")
        for name, s in summarize(results, oracle).items():
            print(f"{name}: median gap {_fmt(s['median_gap'])}, max gap {_fmt(s['max_gap'])}, "
                  f"find rate {_fmt(s['find_rate'], '{:.2f}')}, "
                  f"validity {_fmt(s['validity'], '{:.2f}')}, "
                  f"median speed-up {_fmt(s['median_speedup'], '{:.1f}x')} "
                  f"({s['gap_files']} gap files, {s['speedup_files']} speed-up files)")


def write_json(path: Path, results: dict, oracle: str | None, timeout: float) -> None:
    """Write per-file rows and, with an oracle, the summary as JSON."""
    payload = {
        "oracle": oracle,
        "timeout": timeout,
        "files": results,
        "summary": summarize(results, oracle) if oracle else {},
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Benchmark Resource Flow solvers.")
    parser.add_argument("dir_pos", nargs="?", default=None, metavar="DIR", help="Directory containing .rf files to benchmark.")
    parser.add_argument("--dir", type=str, default=None, help="Same as DIR (kept for back compat). Default: examples.")
    parser.add_argument("--oracle", type=str, default=None, help="Solver class name or alias (exact = RecipeSolver) to compare against.")
    parser.add_argument("--timeout", type=float, default=300, help="Per-solve timeout in seconds.")
    parser.add_argument("--json-out", type=str, default=None, help="Write the results and summary as JSON to this path.")
    args = parser.parse_args()
    if args.dir_pos and args.dir and args.dir_pos != args.dir:
        parser.error("give the directory either as DIR or with --dir, not both")

    data_dir = Path(args.dir_pos or args.dir or "examples")
    if not data_dir.is_absolute():
        data_dir = project_root / data_dir

    if not data_dir.exists() or not data_dir.is_dir():
        print(f"Directory {data_dir} does not exist.")
        sys.exit(1)

    solvers = discover_solvers()
    oracle_name = None
    if args.oracle:
        try:
            oracle_name = resolve_solver_name(args.oracle, solvers)
        except ValueError as e:
            print(e)
            sys.exit(1)

    results = run_benchmarks(data_dir, oracle=oracle_name, timeout=args.timeout, solvers=solvers)
    print_report(results, oracle_name)
    if args.json_out:
        write_json(Path(args.json_out), results, oracle_name, args.timeout)


if __name__ == "__main__":
    main()
