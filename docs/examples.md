# Examples

Explore real-world Resource Flow recipes and execution plans.

---

## 1. Tomato Pasta Recipe

### DSL Script (`examples/05_tomato_pasta.rf`)

```text
make_sauce [time: 15 min]: 
    250 g tomatoes * [cost: 3.00], 25 g onions * [cost: 0.50], 10 ml oil * [cost: 0.02] 
    -> 250 g tomato_sauce;

boil_pasta [time: 10 min]: 
    250 g dry_pasta * [cost: 1.50], 1000 ml water *
    -> 350 g cooked_pasta;

combine [time: 5 min]: 
    700 g cooked_pasta, 500 g tomato_sauce 
    -> 1100 g tomato_pasta;

make 1100 g tomato_pasta;
```

### Execution Flowchart (Mermaid)

```mermaid
graph TD
    make_sauce["make_sauce (x2.00)\nTime: 30.00 min"]
    boil_pasta["boil_pasta (x2.00)\nTime: 20.00 min"]
    combine["combine (x1.00)\nTime: 5.00 min"]
    basic_dry_pasta["dry_pasta* (500.00 g, Cost: 3.00)"]
    basic_oil["oil* (20.00 ml, Cost: 0.04)"]
    basic_onions["onions* (50.00 g, Cost: 1.00)"]
    basic_tomatoes["tomatoes* (500.00 g, Cost: 6.00)"]
    basic_water["water* (2000.00 ml)"]
    Query["Query: 1100.00 g tomato_pasta"]
    basic_oil -->|"20.00 ml"| make_sauce
    basic_tomatoes -->|"500.00 g"| make_sauce
    basic_onions -->|"50.00 g"| make_sauce
    basic_water -->|"2000.00 ml"| boil_pasta
    basic_dry_pasta -->|"500.00 g"| boil_pasta
    make_sauce -->|"500.00 g tomato_sauce"| combine
    boil_pasta -->|"700.00 g cooked_pasta"| combine
    combine -->|"1100.00 g tomato_pasta"| Query
    Metrics["Metrics Summary\nResource Cost: 10.04\nProcess Cost: 0.00\nTotal Cost: 10.04\nTotal Time: 55.00 min"]
```

---

## 2. Custom Batch Costs Example

```text
buy_carrots: 300 g carrots * [cost: 20.00] -> 300 g raw_carrots;
prep_soup: 300 g raw_carrots, 500 ml water * [cost: 2.00] -> 800 ml carrot_soup;

make 1600 ml carrot_soup;
```

In this example, requesting `1600 ml carrot_soup` doubles the process scale ($s=2$), scaling total basic inputs to `600 g carrots` (Cost: $40.00) and `1000 ml water` (Cost: $4.00) for a total calculated cost of $44.00.

---

## 3. Cinnamon Buns (Variations)

### DSL Script (`examples/13_cinnamon_buns.rf`)

One wildcard input, `?filling`, matches every `butter_filling`: a bought cinnamon, a bought cardamom and a home-made brown-butter filling. `intersect organic;` makes a bun organic only if every input is.

```text
-- Cinnamon buns: one wildcard input, two variants from a `def` and one from a process.
-- Try:  rflow examples/13_cinnamon_buns.rf --variants "10 bun [organic]"

-- `organic` only reaches an output if EVERY input is organic.
intersect organic;

def 1 kg flour [organic, cost: 2.40 €] at Biomarkt;
def 1 kg flour [cost: 0.90 €] at Lidl;
def 250 g butter [organic, cost: 3.00 €, discrete] at Biomarkt;
def 250 g butter [cost: 2.00 €, discrete] at Lidl;

-- Fillings bought as they are. Each carries the coarse tag `butter_filling`.
def 50 g classic_cinnamon [butter_filling, cinnamon, organic, cost: 1.00 €] at Biomarkt;
def 50 g cardamom [butter_filling, cardamom, cost: 1.60 €] at Lidl;
def 100 g cinnamon_sugar [organic, cost: 0.80 €] at Biomarkt;

knead [time: 20 min]: 600 g flour, 200 g butter -> 800 g bun_dough;

-- A filling made in-house is a variant just like a bought one.
-- It is organic only when it uses the organic butter, because `organic` is an intersect tag.
brown_butter [time: 15 min]: 30 g butter, 20 g cinnamon_sugar -> 50 g brown_butter_cinnamon [butter_filling, cinnamon];

-- `?filling` is a wildcard input: it matches every resource tagged `butter_filling`.
-- Its name, `filling`, is the variant slot.
-- The chosen filling cascades to every downstream product (dough, bun).
fill [time: 10 min]: 200 g ?filling [butter_filling], 800 g bun_dough -> 1000 g dough [filled];

-- Two bake processes: cheap and slow versus fast and expensive.
bake_oven [time: 40 min, cost: 0.30 €]: 1000 g dough [filled] -> 10 bun;
bake_convection [time: 25 min, cost: 0.90 €]: 1000 g dough [filled] -> 10 bun;

-- Cardamom is ruled out: its filling is not organic, so no bun made with it is.
[cheapest] make 10 bun [organic];
```

```bash
rflow examples/13_cinnamon_buns.rf --variants "10 bun [organic]"
```

```text
bun (10 piece) [organic] — slots: filling
filling=brown_butter_cinnamon  cheapest: 8.38 € / 130 min  fastest: 8.98 € / 115 min
filling=classic_cinnamon  cheapest: 8.74 € / 70 min  fastest: 9.34 € / 55 min
```

Cardamom is missing because its filling isn't organic. Running the file without `--variants` solves its own query, `[cheapest] make 10 bun [organic];`, and picks the brown-butter filling at 8.38 €.

---

## 4. Chilli (Two Slots)

### DSL Script (`examples/14_chilli.rf`)

Two wildcard inputs with independent slots, `?beans` and `?pepper`, give 2 x 2 = 4 variants.

```text
-- Chilli: two independent slots in one template (beans and pepper).
-- Try:  rflow examples/14_chilli.rf --variants "2600 g chilli"

def 400 g kidney_beans [beans, cost: 0.89 €] at Lidl;
def 400 g black_beans [beans, cost: 1.29 €] at Lidl;
def 100 g jalapeno [chili_pepper, cost: 1.20 €] at Lidl;
def 100 g chipotle [chili_pepper, smoked, cost: 2.50 €] at Lidl;
def 500 g minced_beef [cost: 4.50 €] at Lidl;
def 400 g tomatoes [cost: 0.80 €] at Lidl;

let base = 500 g minced_beef, 400 g tomatoes;

-- `?beans` and `?pepper` fill two separate variant slots, so 2 beans x 2 peppers = 4 variants.
-- Both processes name the same slots, so they share one choice per slot.
simmer [time: 90 min, cost: 0.40 €]:        400 g ?beans [beans], 20 g ?pepper [chili_pepper], base -> 1300 g chilli;
pressure_cook [time: 30 min, cost: 0.70 €]: 400 g ?beans [beans], 20 g ?pepper [chili_pepper], base -> 1300 g chilli;

[cheapest] make 2600 g chilli;
```

```bash
rflow examples/14_chilli.rf --variants "2600 g chilli"
```

```text
chilli (2600 g) — slots: beans, pepper
beans=black_beans, pepper=chipotle  cheapest: 14.98 € / 180 min  fastest: 15.58 € / 60 min
beans=black_beans, pepper=jalapeno  cheapest: 14.46 € / 180 min  fastest: 15.06 € / 60 min
beans=kidney_beans, pepper=chipotle  cheapest: 14.18 € / 180 min  fastest: 14.78 € / 60 min
beans=kidney_beans, pepper=jalapeno  cheapest: 13.66 € / 180 min  fastest: 14.26 € / 60 min
```
