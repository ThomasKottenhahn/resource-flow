#!/usr/bin/env python3
import argparse
import random
import os
from dataclasses import dataclass, field

NUM_FLAGS = 4  # flag tags flag_0 .. flag_3 sprinkled on slot option defs; --intersect-ratio picks the intersect share
WILDCARD_PREFIX = "?"  # a Process input named "?slot_i" is a wildcard slot input


@dataclass
class SlotOption:
    name: str
    cost: float
    flags: list[str] = field(default_factory=list)

    def render(self, tag: str) -> str:
        tags = [tag, *self.flags, f"cost: {self.cost}"]
        return f"def 1 piece {self.name} [{', '.join(tags)}];"


@dataclass
class Slot:
    name: str  # slot_i
    options: list[SlotOption] = field(default_factory=list)

    @property
    def tag(self) -> str:
        return f"{self.name}_tag"

@dataclass
class Process:
    name: str
    inputs: list[tuple[float, str, float]] = field(default_factory=list) # (qty, name, base_cost)
    outputs: list[tuple[float, str]] = field(default_factory=list) # (qty, name)
    tags: dict[str, float] = field(default_factory=dict)

    def render(self) -> str:
        tag_list = []
        for k, v in self.tags.items():
            if k in ["cost", "time"]:
                tag_list.append(f"{k}: {v}")
            else:
                tag_list.append(f"{k}")
                
        process_str = f"{self.name} [{', '.join(tag_list)}]:\n"
        
        if self.inputs:
            input_strs = []
            for qty, name, base_cost in self.inputs:
                if name.startswith(WILDCARD_PREFIX):
                    input_strs.append(f"{qty} piece {name} [{name[1:]}_tag]")
                elif base_cost > 0:
                    input_strs.append(f"{qty} piece {name} * [cost: {base_cost}]")
                else:
                    input_strs.append(f"{qty} piece {name}")
            process_str += f"    {', '.join(input_strs)}\n"
            
        output_strs = [f"{qty} piece {name}" for qty, name in self.outputs]
        process_str += f"    -> {', '.join(output_strs)};"
        return process_str

def generate_dag(nodes_count, density):
    possible_edges = [(src_node, dst_node) for src_node in range(nodes_count) for dst_node in range(src_node + 1, nodes_count)]
    
    num_edges = int(len(possible_edges) * density)
    selected_edges = random.sample(possible_edges, num_edges)
    
    outputs_by_node = {node: [] for node in range(nodes_count)}
    inputs_by_node = {node: [] for node in range(nodes_count)}
    
    for (src_node, dst_node) in selected_edges:
        res_name = f"res_{src_node}_{dst_node}"
        outputs_by_node[src_node].append(res_name)
        inputs_by_node[dst_node].append(res_name)
        
    processes = []
    all_resources = []
    
    for node in range(nodes_count):
        cost = random.randint(1, 100)
        time = random.randint(1, 100)
        
        inputs = inputs_by_node[node]
        input_tuples = []
        for res in inputs:
            qty = float(random.randint(1, 10))
            input_tuples.append((qty, res, 0.0))
            all_resources.append(res)
            
        if not input_tuples:
            qty = float(random.randint(1, 10))
            base_cost = float(random.randint(1, 10))
            base_res = f"base_{node}"
            input_tuples.append((qty, base_res, base_cost))
            all_resources.append(base_res)
            
        outputs = outputs_by_node[node]
        output_tuples = []
        for res in outputs:
            qty = float(random.randint(1, 10))
            output_tuples.append((qty, res))
            all_resources.append(res)
            
        if not output_tuples:
            qty = float(random.randint(1, 10))
            res_name = f"final_{node}"
            output_tuples.append((qty, res_name))
            all_resources.append(res_name)
            
        tags = {"cost": float(cost), "time": float(time)}
        for tag_name in ["tagA", "tagB", "tagC"]:
            if random.random() > 0.5:
                tags[tag_name] = 1.0
                
        process = Process(name=f"process_{node}", inputs=input_tuples, outputs=output_tuples, tags=tags)
        processes.append(process)
        
    # Unique resources
    all_resources = list(dict.fromkeys(all_resources))
        
    return processes, all_resources

def add_slots(processes: list[Process], num_slots: int, num_options: int) -> list[Slot]:
    """Replace `num_slots` edge inputs of non-source processes with wildcard slots.

    Each slot gets `num_options` option defs carrying random flag tags; option 0 is the one the solvable query assumes.
    """
    candidates = [(pi, ii) for pi, p in enumerate(processes)
                  for ii, (_, name, _) in enumerate(p.inputs) if name.startswith("res_")]
    if num_slots > len(candidates):
        raise ValueError(f"--slots {num_slots} exceeds the {len(candidates)} wildcard-able inputs of this graph")
    slots = []
    for i, (pi, ii) in enumerate(random.sample(candidates, num_slots)):
        slot = Slot(name=f"slot_{i}")
        qty, _, base_cost = processes[pi].inputs[ii]
        processes[pi].inputs[ii] = (qty, WILDCARD_PREFIX + slot.name, base_cost)
        for j in range(num_options):
            flags = [f"flag_{k}" for k in range(NUM_FLAGS) if random.random() < 0.5]
            slot.options.append(SlotOption(name=f"{slot.name}_opt_{j}", cost=float(random.randint(1, 10)), flags=flags))
        slots.append(slot)
    return slots


def generate_solvable_query(processes: list[Process], all_resources: list[str], num_to_query: int,
                            slots: list[Slot] | None = None):
    chosen_resources = random.sample(all_resources, num_to_query)
    
    demands = {res: float(random.randint(1, 100)) for res in chosen_resources}
    
    required_resources = dict(demands)
    process_scales = {}
    # a wildcard input is satisfied by option 0 of its slot
    option_zero = {WILDCARD_PREFIX + sl.name: sl.options[0] for sl in slots or []}
    
    for i in range(len(processes) - 1, -1, -1):
        proc = processes[i]
        
        needed_scale = 0.0
        for qty, res_name in proc.outputs:
            req = required_resources.get(res_name, 0.0)
            if req > 0:
                needed_scale = max(needed_scale, req / qty)
                
        if needed_scale > 0:
            process_scales[proc.name] = needed_scale
            for qty, res_name, base_cost in proc.inputs:
                if res_name in option_zero:
                    res_name = option_zero[res_name].name
                required_resources[res_name] = required_resources.get(res_name, 0.0) + qty * needed_scale

    totals = {"cost": 0.0, "time": 0.0, "tagA": 0.0, "tagB": 0.0, "tagC": 0.0}
    
    for proc_name, scale in process_scales.items():
        proc = next(p for p in processes if p.name == proc_name)
        totals["cost"] += scale * proc.tags.get("cost", 0.0)
        totals["time"] += scale * proc.tags.get("time", 0.0)
        for t in ["tagA", "tagB", "tagC"]:
            if t in proc.tags:
                totals[t] += 1.0
                
        for qty, res_name, base_cost in proc.inputs:
            if base_cost > 0:
                totals["cost"] += scale * base_cost
            if res_name in option_zero:
                totals["cost"] += scale * qty * option_zero[res_name].cost

    return demands, totals, process_scales


def reachable_flags(processes: list[Process], process_scales: dict[str, float], slots: list[Slot],
                    intersect: frozenset[str], resource: str) -> set[str]:
    """Flag tags that `resource` carries when every slot on the computed path is bound to option 0.

    Mirrors the propagation rule: union flags flow from any input, intersect flags only if all inputs carry them.
    """
    producers = {res: p for p in processes if p.name in process_scales for _, res in p.outputs}
    option_flags = {sl.options[0].name: set(sl.options[0].flags) for sl in slots}
    option_zero = {WILDCARD_PREFIX + sl.name: sl.options[0].name for sl in slots}
    memo: dict[str, set[str]] = {}

    def flags_of(res: str) -> set[str]:
        if res in memo:
            return memo[res]
        if res in option_flags:
            result = set(option_flags[res])
        elif res in producers:
            input_flags = [flags_of(option_zero.get(name, name)) for _, name, _ in producers[res].inputs]
            union = set().union(*input_flags) - intersect
            common = set.intersection(*input_flags) & intersect if input_flags else set()
            result = union | common
        else:
            result = set()
        memo[res] = result
        return result

    return flags_of(resource)

def _unit_float(text: str) -> float:
    value = float(text)
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError(f"must be between 0.0 and 1.0, got {text}")
    return value


def _int_at_least(minimum: int):
    def parse(text: str) -> int:
        value = int(text)
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be >= {minimum}, got {text}")
        return value
    return parse


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Generate synthetic benchmark DAGs.")
    parser.add_argument("--nodes", type=int, required=True, help="Number of nodes (processes) in the DAG.")
    parser.add_argument("--density", type=float, required=True, help="Edge density (0.0 to 1.0).")
    parser.add_argument("--files", type=int, required=True, help="Number of files to generate.")
    parser.add_argument("--out", type=str, required=True, help="Output directory.")
    parser.add_argument("--num_queries", type=int, default=20, help="Maximum number of queries per file to generate.")
    parser.add_argument("--seed", type=int, default=None, help="Seed for reproducible output (default: random).")
    parser.add_argument("--slots", type=_int_at_least(0), default=0, help="Number of wildcard slots to add (default 0).")
    parser.add_argument("--options", type=_int_at_least(1), default=2, help="Bindings (defs) per slot (default 2).")
    parser.add_argument("--intersect-ratio", type=_unit_float, default=0.0,
                        help=f"Share (0.0 to 1.0) of the {NUM_FLAGS} flag tags declared with `intersect` (default 0).")

    args = parser.parse_args(argv)

    if args.seed is not None:
        random.seed(args.seed)

    os.makedirs(args.out, exist_ok=True)

    processes, all_resources = generate_dag(args.nodes, args.density)
    try:
        slots = add_slots(processes, args.slots, args.options) if args.slots else []
    except ValueError as exc:
        parser.error(str(exc))

    header_parts = []
    intersect = frozenset(f"flag_{k}" for k in range(round(args.intersect_ratio * NUM_FLAGS)))
    if intersect:
        header_parts.append(f"intersect {', '.join(sorted(intersect))};")
    header_parts.extend(opt.render(slot.tag) for slot in slots for opt in slot.options)
    header_parts.extend(p.render() for p in processes)
    base_dag_str = "\n\n".join(header_parts)

    if not all_resources:
        all_resources = ["final_fallback"]

    goal_types = ["cheapest", "fastest"]

    for file_idx in range(args.files):
        file_path = os.path.join(args.out, f"benchmark_{args.nodes}_{args.density:.2f}_{file_idx+1}.rf")
        with open(file_path, "w") as f:
            f.write(base_dag_str)
            f.write("\n\n")

            if args.files > 1:
                fraction = file_idx / (args.files - 1)
                num_to_query = int(1 + fraction * (args.num_queries - 1))
            else:
                num_to_query = 1

            num_to_query = max(1, min(num_to_query, len(all_resources)))

            demands, totals, process_scales = generate_solvable_query(processes, all_resources, num_to_query, slots)

            flag_choice = None
            if slots and random.random() < 0.5:
                options = [(res, flag) for res in demands
                           for flag in sorted(reachable_flags(processes, process_scales, slots, intersect, res))]
                if options:
                    flag_choice = random.choice(options)

            demand_strs = [f"{qty} piece {res}" + (f" [{flag_choice[1]}]" if flag_choice and flag_choice[0] == res else "")
                           for res, qty in demands.items()]
            query_str = f"make {', '.join(demand_strs)};\n"

            goal = goal_types[file_idx % len(goal_types)]
            query_conditions = [goal]
            
            c_types = ["tagA", "tagB", "tagC"]
            random.shuffle(c_types)
            
            chosen_c = c_types[0]
            if totals[chosen_c] > 0:
                val = totals[chosen_c]
                query_conditions.append(f"{chosen_c} == {val:.4f}")
                
            chosen_c2 = c_types[1]
            if totals[chosen_c2] > 0:
                val = totals[chosen_c2] * 1.05
                query_conditions.append(f"{chosen_c2} <= {val:.4f}")
                
            condition_str = f"[{', '.join(query_conditions)}]"
            f.write(f"{condition_str} {query_str}")
            print(f"Generated {file_path}")

if __name__ == "__main__":
    main()
