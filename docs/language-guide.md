# Language guide

A step-by-step tutorial that teaches the Resource Flow DSL by building progressively more complex recipes. Each step introduces one new concept and includes a runnable `.rf` example.

---

## Step 1. Basics

A Resource Flow script defines processes that convert input resources into output resources. Let's start with a simple tea recipe:

```text
boil_water: 500 ml water * -> 500 ml boiled_water;
steep_tea: 500 ml boiled_water, 5 g tea_leaves * -> 500 ml brewed_tea;
add_honey: 500 ml brewed_tea, 10 g honey * -> 500 ml sweet_tea;

make 500 ml sweet_tea;
```

Save this as `tea.rf` and run it:

```bash
rflow tea.rf
```

Here's what happened:

- **Process declarations go before `make`.** The label (`boil_water`, `steep_tea`, `add_honey`) is followed by a colon, then `inputs -> outputs`, terminated with `;`.
- **Basic resources use an asterisk `*`.** This marks a raw material that is supplied externally. `water`, `tea_leaves`, and `honey` are basic resources because they aren't produced by any other process.
- **The `make` statement tells the solver what end product you want.** The solver walks backwards through the process graph to compute the exact inputs needed.

---

## Step 2. Units and automatic scaling

Resource Flow supports standard units and converts between them automatically. Here are the supported unit families:

| Dimension | Supported Units |
| :--- | :--- |
| **Mass** | `mg`, `g`, `kg` |
| **Volume** | `ml`, `l` |
| **Count / Discrete** | `piece` |

If you omit the unit (e.g. `1 carrots`), it automatically defaults to `piece`.

What happens if you request more than a single batch? Take the tea recipe from Step 1 and change the query:

```text
boil_water: 500 ml water * -> 500 ml boiled_water;
steep_tea: 500 ml boiled_water, 5 g tea_leaves * -> 500 ml brewed_tea;
add_honey: 500 ml brewed_tea, 10 g honey * -> 500 ml sweet_tea;

make 1 l sweet_tea;
```

The solver converts `1 l` to `1000 ml` and determines it needs to run every process twice (scale factor = 2). All inputs scale linearly:

- `1000 ml water` (was 500)
- `10 g tea_leaves` (was 5)
- `20 g honey` (was 10)

Incompatible conversions, like mixing mass (`g`) and volume (`ml`) for the same resource, produce an error.

---

## Step 3. Tags and constraints

Tags label resources with properties. The solver uses tags to choose the right process path. Here's a stir-fry recipe where vegetables arrive frozen and must be thawed before cooking:

```text
thaw: 300 g vegetables * [frozen] -> 300 g vegetables [!frozen];
chop: 300 g vegetables [!frozen] -> 280 g vegetables [chopped];
stir_fry: 280 g vegetables [chopped], 15 ml oil * -> 280 g stir_fry [!chopped];

make 280 g stir_fry;
```

- **Flag tags like `[frozen]` and `[chopped]` track resource state.** The solver treats `vegetables [frozen]` and `vegetables [chopped]` as distinct resources.
- **Requirements are checked against the real tags of a resource.** `chop` asks for `vegetables [!frozen]`, so the vegetables must not be frozen. The solver routes them through `thaw` first.
- **Tags propagate from inputs to outputs.** By default an output carries every flag tag of its inputs (a union), plus the tags written on it. Frozen vegetables would stay frozen after `chop` if nothing removed the tag.
- **Negation removes a tag.** `thaw` writes `[!frozen]` on its output to say the result is no longer frozen. `stir_fry` does the same with `[!chopped]`. Use this to model state changes like defrosting, curing, or fermenting.

### Intersect tags

Some properties only hold if every input has them. A loaf is organic only when the flour *and* the butter are organic, but a single hazelnut makes it `contains_nuts`. Declare the first kind with `intersect`:

```text
intersect organic;

def 500 g flour [organic];
def 100 g hazelnuts [organic, contains_nuts];
def 200 g butter;

nut_dough: 500 g flour, 100 g hazelnuts -> 600 g nut_dough;
butter_dough: 500 g flour, 200 g butter -> 700 g butter_dough;

make 600 g nut_dough [organic, contains_nuts];
make 700 g butter_dough [!organic];
```

- **Undeclared tags combine by union.** `contains_nuts` reaches `nut_dough` because one input has it.
- **`intersect` tags need every input.** `organic` reaches `nut_dough` because flour and hazelnuts are both organic. `butter_dough` lacks it because the butter isn't.
- **List several tags with commas.** `intersect organic, vegan;` is fine. Repeating a declaration does no harm. You can also declare it inside a module or an imported file.

### Turning propagation off

Add `propagation off;` at the top level of the entry file to get the old behaviour back: an output carries only the tags written on it, apart from variant tags (see Step 10).

```text
propagation off;

def 300 g vegetables [frozen];
chop: 300 g vegetables -> 280 g vegetables [chopped];
```

Here `chop` outputs only `vegetables [chopped]`. With propagation on, the output would also be `[frozen]`.

- **The setting is global.** It applies to every imported file. Setting it in an imported file or a module, or setting it twice, is an error.
- **`intersect` has no effect.** With nothing propagating, there is nothing to intersect. Variants still cascade.

---

## Step 4. Cost, time, and custom tags

You can attach numeric metadata to basic resources and processes using key-value tags. Resource Flow aggregates these metrics across the entire process graph.

```text
convert 1 EUR = 1.10 USD;

chop_fruit [time: 2 min, co2: 0.1 kg, manual_labour]:
    200 g mango * [cost: 4.40 USD, co2: 0.8 kg], 150 g banana * [cost: 1.50 EUR, co2: 0.3 kg]
    -> 350 g fruit_mix;

blend_manual [time: 3 min, cost: 0, co2: 0, manual_labour]:
    350 g fruit_mix, 200 ml milk * [cost: 1.10 USD, co2: 0.5 kg]
    -> 500 ml smoothie;

blend_electric [time: 1 min, cost: 0.50 EUR, co2: 0.4 kg]:
    350 g fruit_mix, 200 ml milk * [cost: 1.10 USD, co2: 0.5 kg]
    -> 500 ml smoothie;

make 500 ml smoothie;
```

- **Mix currencies using `convert`.** Use `convert 1 EUR = 1.10 USD;` to define exchange rates. The first currency (`EUR`) becomes the base currency, and the solver automatically converts costs like `4.40 USD` into EUR.
- **Assign costs to basic resources.** `200 g mango * [cost: 4.40 USD]` sets the batch cost. The solver scales this linearly if it needs more mango.
- **Assign time to processes.** `[time: 2 min]` means chopping takes 2 minutes per batch. Time scales with the process scale factor.
- **Process execution costs work the same way.** They also scale linearly.
- **Add custom quantitative tags to any resource or process.** `[co2: 0.8 kg]` adds a numeric CO₂ metric. The solver aggregates these metrics across the graph just like cost. You can optimize for them later with `[min co2]`.
- **Add custom qualitative tags to processes.** `[manual_labour]` carries no numeric value, but the solver can count how many processes in a solution carry it. We use this in the next step.

### Global definitions (`def`)

You can define basic resources globally using the `def` keyword. These resources are automatically basic resources. You do not need an asterisk.

```text
def 300 g carrots [cost: 20, organic];
def 200 g carrots [cost: 10, frozen];

boil: 100 g carrots -> 100 g carrots [boiled];
cut: 100 g carrots [!frozen] -> 80 g carrots [organic, cut];
```

In this example, the solver has two initial sources to choose from: 300g of organic carrots and 200g of frozen carrots. If you then query for boiled carrots, the solver will explore both paths. If you query for cut carrots, the solver will only explore the path using organic carrots.

### Aliasing (`let`)

You can define aliases for multisets (groups of resources) to reuse them across multiple processes using the `let` keyword. 

```text
let standard_tools = 1 piece knife, 1 piece pan;
let veggies = 300 g carrots *, 200 g potatoes *;

chop: veggies -> 450 g chopped_veggies with standard_tools;
```

These aliases act as macros: wherever you reference the alias name, the parser substitutes it with the exact resources defined. Macros are immutable and cannot be reassigned, and they must be declared before they are used.

---

## Step 5. Solver goals

Solver goals let you control which path the solver picks when multiple exist. Specify goals in brackets before `make`.

```text
hand_forge [cost: 10.00, time: 5 h, manual_labour]:
    2 kg steel_ingot * [cost: 20.00], 5 kg coal * [cost: 5.00]
    -> 1 piece forged_blade;

power_hammer_forge [cost: 25.00, time: 1 h]:
    2 kg steel_ingot * [cost: 20.00], 10 kWh electricity * [cost: 3.00]
    -> 1 piece forged_blade;

quench [cost: 5.00, time: 2 h, manual_labour]:
    1 piece forged_blade, 10 l oil * [cost: 2.00]
    -> 1 piece steel_sword;

auto_quench [cost: 15.00, time: 30 min]:
    1 piece forged_blade, 10 l oil * [cost: 2.00]
    -> 1 piece steel_sword;

[min manual_labour, fastest] make 1 piece steel_sword;
[time <= 2 h] make 1 piece steel_sword;
```

The solver evaluates goals left to right:

1. `min manual_labour` eliminates `hand_forge` + `quench` because that uses two flagged processes. The solver prefers `power_hammer_forge` + a quench step, which uses at most one flagged process. This leaves two candidates.
2. `fastest` breaks the tie. `auto_quench` takes 30 minutes, beating `quench` at 2 hours.

### Built-in goal shorthands

| Goal | Meaning |
| :--- | :--- |
| `[cheapest]` | Minimize total cost (resource cost + process cost) |
| `[fastest]` | Minimize total process execution time |

### Custom goals

- **Minimize or maximize a tag metric with `min` or `max`.** `[min manual_labour]` reduces the count of processes carrying that flag. `[min co2]` minimizes the aggregate CO₂ across the graph.
- **Enforce bounds on a tag using relational constraints.** `[time <= 45 min]` only accepts solutions taking 45 minutes or less. If no solution meets the constraint, the solver reports the closest value it found.
- **Chain multiple goals.** `[cheapest, fastest]` tells the solver to evaluate left to right and use secondary goals to break ties.

---

## Step 6. Suppliers and batching

Basic resources often come from specific suppliers in fixed batch sizes. The solver can explore different suppliers and buy in discrete batches to fulfill demands. Let's expand our forging recipe:

```text
def 2 kg steel_ingot [cost: 20.00, discrete] at LocalSmith;
def 5 kg steel_ingot [cost: 45.00, discrete] at BulkSupplier;

power_hammer_forge [cost: 25.00, time: 1 h]:
    2 kg steel_ingot, 10 kWh electricity * [cost: 3.00]
    -> 1 piece forged_blade;

[cheapest] make 7 piece forged_blade;
```

- **Define suppliers with `at`.** Adding `at BulkSupplier` to a `def` groups resources by supplier. When multiple suppliers provide the same resource, the solver branches and picks the optimal one based on your goals (like `[cheapest]`).
- **Scale by whole batches with `[discrete]`.** The `[discrete]` tag tells the solver that this resource cannot be divided. If you need 14 kg of `steel_ingot` (for 7 blades), `LocalSmith` would require 7 batches (140.00 cost). `BulkSupplier` would require 3 batches of 5 kg (135.00 cost) to meet the 14 kg demand, leaving a 1 kg surplus. Because of `[cheapest]`, the solver correctly selects `BulkSupplier`.

---

## Step 7. Multiple queries

A single `.rf` file can contain multiple `make` queries. The solver evaluates each query independently and reports results for all of them:

```text
brew_espresso: 20 g coffee_beans * [cost: 0.80], 30 ml water *
    -> 30 ml espresso;
steam_milk: 200 ml milk * [cost: 0.60]
    -> 200 ml steamed_milk;
make_latte: 30 ml espresso, 200 ml steamed_milk
    -> 230 ml latte;

make 230 ml latte;
make 60 ml espresso;
```

Both queries share the same process definitions but are solved separately. The first produces a full latte (espresso + steamed milk); the second produces a double espresso. Each query gets its own execution plan with independently calculated scale factors and costs.

---

## Step 8. Tools

Some processes require equipment that isn't consumed. These non-consumable requirements are called tools.

```text
chop: 300 g vegetables * -> 280 g vegetables [chopped] with 1 knife;
peel: 200 g potatoes * -> 180 g potatoes [peeled] with 1 knife;
boil: 280 g vegetables [chopped], 180 g potatoes [peeled], 500 ml water *
    -> 900 ml soup [!chopped, !peeled];

make 900 ml soup using 1 knife;
```

- **`with` declares that a process needs a tool.** `with 1 knife` means the process requires one knife.
- **`using` declares which tools are available.** `using 1 knife` supplies one knife for the entire query.
- **Tools can be shared.** A single knife satisfies both `chop` and `peel` simultaneously because tools aren't consumed.

---

## Step 9. Modules and imports

As recipes grow, you can split them across files or group related processes into named modules.

### File imports

Suppose you have this file structure:

```text
project/
├── sauce.rf
└── pasta.rf
```

**`sauce.rf`** defines how to make tomato sauce:

```text
make_sauce [time: 15 min]:
    250 g tomatoes * [cost: 3.00], 20 ml oil * [cost: 0.50]
    -> 250 g tomato_sauce;
```

**`pasta.rf`** imports the sauce and builds a full recipe:

```text
use sauce;

boil_pasta [time: 10 min]:
    250 g dry_pasta * [cost: 1.50], 1000 ml water *
    -> 350 g cooked_pasta;

combine [time: 2 min]:
    350 g cooked_pasta, 250 g tomato_sauce
    -> 550 g tomato_pasta;

make 550 g tomato_pasta;
```

Running `rflow pasta.rf` resolves the `use "sauce";` import, finds `sauce.rf` in the same directory, and brings its processes into scope.

### Selective imports

You can import specific items from a module, including processes, global definitions (`def`), and macros (`let`):

```text
use sauce::make_sauce, sauce::standard_tools;
use kitchen::chop, boil;
```

### Inline modules

You can also group processes inside a single file using `mod`:

```text
mod sauces [vegan] {
    def 250 g tomatoes;
    make_sauce: 250 g tomatoes -> 250 g tomato_sauce;
    
    def 50 g cheese [!vegan];
    make_cheese_sauce: 250 g tomatoes, 50 g cheese -> 300 g cheese_sauce [!vegan];
}

use sauces;

boil_pasta: 250 g dry_pasta *, 1000 ml water * -> 350 g cooked_pasta;
combine: 350 g cooked_pasta, 250 g tomato_sauce -> 550 g pasta;

make 550 g pasta;
```

### How modules work

- **Every `.rf` file is implicitly a module named after its filename.** For example, `sauce.rf` becomes the `sauce` module.
- **File module merging.** If you declare a module inside a file with the exact same name (e.g. `mod sauce [vegan] at Market { ... }` inside `sauce.rf`), the tags and supplier attributes will automatically apply to the entire file's implicit module.
- **Inheritance and Tag Negation.** Resources inside a module inherit the module's tags (e.g. `tomato_sauce` inherits `[vegan]`). You can cancel an inherited tag on a specific resource by negating it: `def 50 g cheese [!vegan];`.
- **Relative imports.** You can import files from subdirectories using relative paths, like `use ./kitchen/sauce;`.
- **Global imports.** The `use` statement imports not only processes, but also macros (`let`) and resource definitions (`def`).
- **Imports are transitive.** If module A imports module B, any file importing A also gets B's processes, macros, and defs.

---

## Step 10. Variations

Many recipes have interchangeable ingredients: chilli with kidney or black beans, buns with cinnamon or cardamom filling. Instead of writing one process per flavour, write one process with a **wildcard input**.

```text
def 1 kg bun_dough [cost: 3.00 €];
def 50 g classic_cinnamon [butter_filling, cinnamon, cost: 1.00 €];
def 50 g cardamom [butter_filling, cardamom, cost: 1.60 €];

fill [time: 10 min]: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake [time: 40 min]: 1000 g dough [filled] -> 10 bun;

[cheapest] make 10 bun;
```

- **A wildcard input starts with `?`.** `?filling [butter_filling]` matches any resource carrying `butter_filling`. Its name, `filling`, is the **variant slot**: it names what varies. A wildcard needs at least one required tag, so it can't match everything. Wildcards are only allowed in process inputs.
- **Each match is a variant.** Here `classic_cinnamon` and `cardamom` are both variants of `bun`. The solver treats `fill` as a template and expands it into one process per variant.
- **Bought and home-made both count.** A wildcard binds `def` resources and process outputs alike. A filling you make yourself is a variant just like a bought one.
- **Variants cascade.** `bake` doesn't mention fillings, yet `make 10 bun [cardamom]` works, because the chosen filling flows into `dough` and `bun` as a tag.
- **Plans show the template name.** The plan says `fill`, and the chosen filling appears as an input.

### Coarse tag filters

Other tags on a variant act as a filter. Both fillings above match `butter_filling`, but only one has `cinnamon`:

```text
def 1 kg bun_dough [cost: 3.00 €];
def 50 g classic_cinnamon [butter_filling, cinnamon, cost: 1.00 €];
def 50 g cardamom [butter_filling, cardamom, cost: 1.60 €];

fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake: 1000 g dough [filled] -> 10 bun;

[cheapest] make 10 bun [cinnamon];
```

`make 10 bun [cinnamon]` lets the solver pick the cheapest cinnamon filling. Pass a specific filling name as a tag instead (`[classic_cinnamon]`) to pin one variant. Tags that only arrive through propagation, such as `organic`, work too: the solver binds a variant, computes the real tags and discards plans that don't satisfy the query.

### Slot consistency

Use the same slot name twice on one path and both mean the same choice. Different names are independent slots:

```text
def 400 g kidney_beans [beans, cost: 0.89 €];
def 400 g black_beans [beans, cost: 1.29 €];
def 100 g jalapeno [chili_pepper, cost: 1.20 €];
def 100 g chipotle [chili_pepper, smoked, cost: 2.50 €];
def 300 g tomatoes [cost: 0.80 €];

salsa: 10 g ?pepper [chili_pepper], 300 g tomatoes -> 310 g salsa;
cook: 20 g ?pepper [chili_pepper], 400 g ?beans [beans], 310 g salsa -> 730 g chilli;

make 730 g chilli;
```

- **One slot name is one ingredient.** The pepper in `salsa` and the pepper in `cook` always bind to the same resource.
- **Two slot names give a combination.** `?beans` and `?pepper` multiply: 2 beans x 2 peppers = 4 variants of `chilli`.
- **Alternative templates can share a slot.** If `fill` and `fill_quick` both use `?filling`, they share one choice.

### Nested slots

A variant can itself depend on a slot. If the filling is made by a process with a wildcard, that slot only exists for that variant:

```text
def 1 kg brown_sugar [sugar];
def 1 kg white_sugar [sugar];
def 250 g butter;
def 50 g classic_cinnamon [butter_filling, cinnamon];
def 1 kg bun_dough;

caramelise: 20 g ?sugar [sugar], 30 g butter -> 50 g caramel_filling [butter_filling];
fill: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];
bake: 1000 g dough [filled] -> 10 bun;

make 10 bun;
```

`sugar` only matters when `filling` is `caramel_filling`. Combinations that don't need it simply leave it out.

### Listing variants with `--variants`

`rflow file.rf --variants "<product>"` lists the variant combinations of a product instead of solving the file's `make` statements:

```bash
rflow examples/13_cinnamon_buns.rf --variants "bun"
rflow examples/13_cinnamon_buns.rf --variants "10 bun [organic]"
```

- **Without a quantity**, it lists every combination that can be made.
- **With a quantity**, it also reports cost and time of the cheapest and the fastest plan for each combination.
- **Tags filter the list.** `[organic]` keeps only combinations that can meet the tags.
- **`--json` gives a machine-readable list**, useful for building a flavour picker. See the [CLI reference](cli-reference.md#listing-variants).

The [examples page](examples.md) shows two complete recipes to try this on: `examples/13_cinnamon_buns.rf` and `examples/14_chilli.rf`.
