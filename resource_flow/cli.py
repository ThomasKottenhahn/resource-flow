import argparse
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
from .errors import RecipeError
from .models import ProgramContext
from .parser import RecipeParser
from .solvers import LocalSearchSolver, RecipeSolver, Solver
from .variants_report import build_report, render_json, render_text
from .visualization import Visualizer

SOLVERS: dict[str, type[Solver]] = {"exact": RecipeSolver, "local": LocalSearchSolver}


def _output_file(output: str, filename: str) -> Path:
    """Where `-o` sends a file: `filename` inside a directory, else `<prefix>_<filename>`."""
    output_path = Path(output)
    if output.endswith("/") or output.endswith("\\") or output_path.is_dir():
        output_path.mkdir(parents=True, exist_ok=True)
        return output_path / filename
    output_path.parent.mkdir(parents=True, exist_ok=True)
    return output_path.with_name(f"{output_path.name}_{filename}")


def _location(error: Exception) -> str | None:
    """``path:line:column`` (1-based, in code points) of an error with a span, else None."""
    if not isinstance(error, RecipeError) or error.span is None:
        return None
    try:
        # Read as the parser does (universal newlines), so the offsets match.
        text = Path(error.span.path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    line = text.count("\n", 0, error.span.start) + 1
    column = error.span.start - text.rfind("\n", 0, error.span.start)
    return f"{error.span.path}:{line}:{column}"


def _run_variants(ctx: ProgramContext, args: argparse.Namespace) -> None:
    """Variants mode: list the product's variants (and price them when a quantity is given)."""
    report = build_report(ctx, args.variants, args.time_unit, solver_cls=SOLVERS[args.solver])
    text, extension = (render_json(report), "json") if args.json else (render_text(report), "txt")
    if not args.output:
        print(text)
        return
    out_file = _output_file(args.output, f"variants.{extension}")
    out_file.write_text(text, encoding="utf-8")
    print(f"Variants saved to: {out_file}")


def main() -> None:
    """Command-line interface entry point for compiling .rf files and outputting the solved plan."""
    if sys.argv[1:] in (["lsp"], ["lsp", "--stdio"]):  # --stdio is ignored; a recipe named lsp is passed as ./lsp
        from resource_flow.lsp import main as lsp_main

        return lsp_main()
    parser = argparse.ArgumentParser(
        description="Resource Flow Compiler - compiles resource recipes and resolves DAG scales.",
        epilog="rflow lsp — start the language server (stdio)",
    )
    parser.add_argument("input", help="Path to the .rf source file to compile.")
    parser.add_argument(
        "-o",
        "--output",
        help="Optional directory path or filename prefix. If omitted, outputs print to console.",
    )
    parser.add_argument(
        "--time-unit",
        default="min",
        choices=["s", "min", "h"],
        help="Time unit for execution metrics summary (default: min).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output the execution plan and graph as a machine-readable JSON structure.",
    )
    parser.add_argument(
        "--variants",
        metavar="ARG",
        help='List the variants of a product instead of solving, e.g. "10 bun [organic]". '
        "With a quantity, also report the cost and time of the cheapest and fastest plan of each variant.",
    )
    parser.add_argument(
        "--solver",
        default="exact",
        choices=list(SOLVERS),
        help="exact (default): search every plan and return the optimum. "
        "local: faster heuristic local search; always valid, possibly not optimal.",
    )
    args = parser.parse_args()

    try:
        recipe_parser = RecipeParser()
        ctx = recipe_parser.parse_file(args.input)

        if args.variants is not None:
            _run_variants(ctx, args)
            return

        solver = SOLVERS[args.solver](ctx)
        dag = solver.solve()
        viz = Visualizer(dag, solver.final_demands, solver.final_surplus, solver.basic_resources, solver.query)
        if args.json:
            json_text = viz.generate_json(time_unit=args.time_unit)
            if args.output:
                json_file = _output_file(args.output, "plan.json")
                json_file.write_text(json_text, encoding="utf-8")
                print(f"JSON Plan saved to: {json_file}")
            else:
                print(json_text)
        else:
            mermaid_text = viz.generate_mermaid(time_unit=args.time_unit)

            if args.output:
                plan_stream = io.StringIO()
                with redirect_stdout(plan_stream):
                    viz.print_plan(time_unit=args.time_unit)
                plan_text = plan_stream.getvalue()

                plan_file = _output_file(args.output, "plan.txt")
                mermaid_file = _output_file(args.output, "flow.mermaid")

                plan_file.write_text(plan_text, encoding="utf-8")
                mermaid_file.write_text(mermaid_text, encoding="utf-8")
                print(f"Plan saved to: {plan_file}")
                print(f"Mermaid visualization saved to: {mermaid_file}")
            else:
                print("\n------------------------------------------------")
                print("Solving Recipe...")
                print("------------------------------------------------")
                viz.print_plan(time_unit=args.time_unit)
                print("Mermaid Visualization:")
                print(mermaid_text)
                print("------------------------------------------------\n")

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        location = _location(e)
        if location is not None:
            print(f"  --> {location}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
