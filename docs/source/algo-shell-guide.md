# Fault-model research: `test` and `algo`

`autombist test` and `autombist algo` grade march algorithms and controller FSMs
against a functional fault model of 43 primitives (stuck-at, transition,
read/write disturb, address decoder, coupling, dynamic, retention and
half-select). They run on a fault-injectable behavioural RAM under Verilator,
not on your memory macro, and they produce no RTL for silicon.

Use them to answer questions about an algorithm or a controller: which faults
March C- misses, how a hand-written march compares with March SS, whether an
FSM implements the sequence it claims. To build MBIST RTL around a memory, use
`generate` / `simulate` / `run` instead ({doc}`quickstart`); their `--test` flag
injects structural stuck-at and transition faults into the generated wrapper.
{doc}`architecture` explains why the two engines are separate.

```{admonition} Experimental
:class: warning
The `.alg` grammar, the shell's commands and the report formats may still change.
```

## 1. Requirements and concepts

Both commands need Verilator 5.x on `PATH`. Icarus Verilog cannot run the fault
engine (it uses SystemVerilog queues, `foreach` and `final` blocks).

A campaign compiles the engine once, runs a golden pass with no fault, then one
simulation per fault record, and reports which records the algorithm detected.
Compiled engines are cached by source and toolchain, so a repeated memory and
algorithm skips the build. Per-fault simulations run in parallel, four at a time
by default; set `AUTOMBIST_FAULT_CONCURRENCY` to change that.

Built-in algorithms, available by name in both commands:

| Name | Length | Elements |
|---|---|---|
| `checkerboard` | 6n | 4 |
| `march_b` | 17n | 5 |
| `march_c` (March C-) | 10n | 6 |
| `march_c_plus` | 14n | 6 |
| `march_raw1` | 13n | 9 |
| `march_ss` | 22n | 6 |
| `march_x` | 6n | 4 |
| `march_y` | 8n | 4 |
| `mats_plus` | 5n | 3 |

Any other algorithm is a `.alg` file (see [section 5](#5-the-alg-file-format)).

## 2. `autombist test`: one campaign from the command line

`test` runs one campaign and prints, or writes, its coverage. Use it in scripts,
Makefiles and CI.

```bash
autombist test --addr-width INTEGER --data-width INTEGER --faults PATH [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--addr-width`, `-aw` | required | Address width in bits |
| `--data-width`, `-dw` | required | Data width in bits |
| `--faults PATH` | required | Fault-list file (see [section 4](#4-fault-lists-and-fault-types)) |
| `--algo TEXT` | `march_c` | A built-in algorithm name or a path to a `.alg` file |
| `--fsm PATH` | none | Grade a controller FSM `.sv` instead of an algorithm; takes precedence over `--algo`. Sibling `.sv`/`.v` files in its directory are added automatically |
| `--top TEXT` | the first module | With `--fsm`: the controller's module name, when the file declares several |
| `--check-sequence` | off | With `--fsm`: also check that the controller drives the exact march sequence of `--algo` (address order, ops, write data, port). Exits 1 on a mismatch |
| `--fault-types PATH` | none | JSON file with a list of custom fault-type specs, added to the built-ins (see [section 4](#custom-fault-types)) |
| `--init INTEGER` | `1` | Memory initial value, 0 or 1 |
| `--sim TEXT` | `verilator` | Simulator; only `verilator` works |
| `--verbose` | off | Print per-fault activation counts; the top-level `autombist -v` does the same |
| `--report PATH` | none | Write a per-fault coverage report |
| `--fmt TEXT` | `md` | Format of `--report`: `md`, `csv` or `json` |
| `--diagnosis PATH` | none | Write a per-cell diagnosis report ({doc}`diagnosis-reports`) |
| `--diagnosis-fmt TEXT` | `md` | Format of `--diagnosis`: `md`, `csv` or `json` |
| `--min-coverage FLOAT` | none | Exit 1 when coverage is below this percentage |
| `--json` | off | Print the full campaign result (the `--report ... --fmt json` document) to stdout instead of the summary |

Examples:

```bash
autombist test -aw 8 -dw 8 --algo march_c --faults faults.txt
autombist test -aw 8 -dw 8 --algo my_march.alg --faults faults.txt --report cov.md
autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --min-coverage 90
autombist test -aw 8 -dw 8 --algo march_c --faults faults.txt --diagnosis diag.md
autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --report c.json --fmt json
autombist test -aw 10 -dw 32 --fsm rtl/march_c/march_c_top.sv --faults faults.txt --check-sequence
```

The summary looks like this:

```text
autombist test: march_c (10n) on 8x8 memory, init=1
  faults: 41   detected: 20   coverage: 48.78%
  build: 0.00s   run: 0.37s   sim: verilator
```

Output and exit codes:

- `--report` writes one row per fault: index, type, victim and aggressor sites,
  P0/P1, detected or escaped and, for algorithm runs, the element, op and address
  that detected it. An `--fsm` run has no element or op to report.
- `--report ... --fmt json` is the input to {doc}`safety-report`.
- `--min-coverage` makes `test` a gate: below the threshold it prints the coverage
  on stderr and exits 1.
- With `--check-sequence`, a mismatch prints a `sequence: MISMATCH` block on stderr,
  even with `-q` or `--json`, and exits 1 whatever the coverage. It catches a
  controller that detects faults without implementing its algorithm, for example
  with two elements swapped. The check is only valid with `--fsm`.
- `--json` and the top-level `-q` both suppress the summary lines; errors still
  print. On a terminal a progress bar shows the per-fault loop.
- Formats are checked before the campaign runs, so a wrong `--fmt` fails at once.

## 3. `autombist algo`: the interactive research shell

`algo` opens a prompt (`algo>`) for iterative work: configure a memory, build a
fault list, run and compare algorithms, synthesize new ones, and export reports
or a standalone testbench. The nine built-in algorithms are loaded at start.

```bash
autombist algo                          # interactive prompt
autombist algo --script session.algo    # run commands from a file
printf 'set_memory 8 8\nrun march_c\nquit\n' | autombist algo --script -
```

| Option | Default | Description |
|---|---|---|
| `--script PATH` | none | Run commands from a file, or from stdin with `-`, instead of the prompt |

A script stops at its first failing command, prints the error and the line
number to stderr, and exits 1, so a CI job fails when a command does. At the
prompt an error leaves the session unchanged, and Ctrl-C interrupts the running
command without leaving the shell. `help` lists the commands and `help <command>`
prints one command's usage. Blank lines and lines starting with `#` are ignored.

This shell is separate from `autombist shell`, the Tcl shell for the
`generate`/`simulate` flow ({doc}`cli-reference`).

### A session

```text
algo> set_memory 8 8
memory set: 8x8, init=1, ports=1, words_per_row=1
algo> gen_faults
generated 42 faults
algo> run march_c
march_c: 21/42 detected (50.00%)  build=0.00s run=0.27s
algo> write_report report.md
report written: report.md
algo> compare_algo march_c -march SS,MATS
march_c: 21/42 detected (50.00%)  build=0.00s run=0.23s
march_ss: 33/42 detected (78.57%)  build=0.00s run=0.27s
mats_plus: 15/42 detected (35.71%)  build=0.00s run=0.19s

| fault            | march_c | march_ss | mats_plus |
| ---------------- | ------- | -------- | --------- |
| SA0@3.0          | D       | D        | D         |
| WDF0@31.4        | E       | D        | E         |
| CFDS@129.2       | D       | D        | E         |
| ...              |         |          |           |
| total            | 21/42   | 33/42    | 15/42     |
algo> add_fault_type {"name": "MYCLAMP", "category": "static_clamp", "effect": {"kind": "force", "value": "1"}}
fault type 'MYCLAMP' registered (static_clamp); takes effect on the next run
algo> synth mine --verify --write mine.alg
synthesized 'mine': 27n, 14 elements -- targets 38/44 registry primitives (excludes SOF, AF_NOACC, AF_ALIAS, CFDS, DRF, HSD: structurally fixed types)
  covered: 38/38 (at the synthesizer's resolved parameters)
  NOTE: parameterized types are covered at ONE resolved parameter value; a fault list using another value may escape (see resolve_params in synth_engine.py)
  .alg text written: mine.alg
mine: 51/51 detected (100.00%)  build=10.74s run=0.51s
algo> export_tb bundle
exported testbench bundle to bundle
algo> quit
```

`gen_faults` produced 42 records here: one of each of the 41 unconditional types,
plus `DRF`, because the memory is single-port. `SS` and `MATS` are aliases (see
`compare_algo` below). The matrix marks each fault `D` (detected) or `E` (escaped).
`synth` built a test from the registry, which by then held the custom `MYCLAMP`,
and `--verify` checked it against the 38 types it claims to cover.

### Command reference

Memory and session:

| Command | What it does |
|---|---|
| `set_memory <aw> <dw> [--wmasks N] [--init 0\|1] [--ports 1\|2] [--words-per-row N]` | Configure the memory under test. `run`, `compare_algo`, `gen_faults` and `synth --verify` need it. `--ports 2` selects the two-port engine (see {doc}`multi-port-guide`). `--words-per-row` sets the physical row width HSD uses, `row = addr / words_per_row`; it must divide the depth, and at 1 HSD can never fire |
| `set_shared_memory <aw> <dw> <num_memories> [--init 0\|1]` | Configure N identical memories behind one shared controller, for the `shared_*` targets of `run`. Kept apart from `set_memory`; clears the shared fault list |
| `set_sim verilator` | Select the simulator; only Verilator is accepted |
| `status` | Print the memory, simulator, registered algorithms and FSMs, fault count and the session's scratch directory |
| `list [algos\|fsms\|faults\|types]` | Print session state, everything by default. `list types` prints the 41 unconditional built-in types and any custom ones |
| `quit`, `EOF` (Ctrl-D) | Leave the shell |

Algorithms and controllers:

| Command | What it does |
|---|---|
| `add_algo <path.alg> [--name NAME]` | Register a `.alg` file; the name defaults to the file's stem. A name that is also a built-in alias then means yours, and the shell says so |
| `add_fsm <top.sv> [<dep.sv> ...] [--name NAME] [--top MODULE]` | Register a controller. It must have `clk`, `rst_n` and `bist_start` inputs, `bist_done` and `bist_fail` outputs and an `sram_*` bus; after `set_memory --ports 2` it needs both `sram_*0` and `sram_*1` buses. With one file, sibling `.sv`/`.v` files are added automatically |
| `synth <name> [--elements N] [--max-ops N] [--verify] [--write PATH]` | Synthesize a march test from the current fault-type registry (Pattern-Graph greedy walk, after Benso et al.) and register it as `<name>`. `--elements` and `--max-ops` cap its size (default 16 and 8). `--write` saves the `.alg` text. `--verify` runs a campaign against the types it claims to cover and makes that the last result |

`synth` never targets `SOF`, `AF_NOACC`, `AF_ALIAS`, `CFDS`, `DRF`, `HSD` or a
custom type written with `raw_sv`; its summary states `targets M/N`. A
parameterized type is covered at one resolved parameter value, and the shell
prints a note when that applies.

Fault lists and fault types:

| Command | What it does |
|---|---|
| `add_fault TYPE VADDR VBIT [AADDR ABIT P0 P1 [VPORT APORT]]` | Append one fault. Omitted fields are 0 |
| `load_faults <path> [--append]` | Load a fault-list file, replacing the list unless `--append` |
| `gen_faults [--intra-word] [--n N --seed S]` | Replace the list with generated faults: one of each built-in type (default), one of each of the 14 coupling types placed in the same word (`--intra-word`, needs `data_width >= 2`), or `N` random faults with a seed (`--n`, `--seed`, default seed 0). `--all-types` is accepted and is the default |
| `add_fault_type <json>` or `add_fault_type --file <path.json>` | Register a custom fault type ([section 4](#custom-fault-types)); it applies from the next run |
| `add_shared_fault TYPE VADDR VBIT MI [AADDR ABIT P0 P1]` | Append a fault to the shared-controller list. `MI` is the memory index, `0` to `num_memories - 1`, and is required |

Adding an `HSD` fault while `words_per_row` is 1 prints a warning, since it cannot
fire.

Running:

| Command | What it does |
|---|---|
| `run <target> [--verbose] [--check ALGO] [--backgrounds]` | Run a campaign and print its summary. The result becomes the last result |
| `compare_algo <name> -march NAME1,NAME2,... [--backgrounds]` | Run `<name>` and each listed algorithm on the current list and print a fault-by-fault matrix. The matrix becomes the last result |

`run`'s target is one of:

- a registered algorithm, a built-in alias or a `.alg` path;
- a registered FSM. `--check ALGO` (a name or `.alg` path) also checks the
  controller's sequence against `ALGO` and prints `sequence: OK` or `MISMATCH`.
  `--verbose` and `--backgrounds` do not apply;
- `cfid_wom` or `cfdst_wom`: the word-oriented engine for intra-word coupling
  faults, on the `set_memory` memory and list;
- `shared_matsp`, `shared_marchcm` or `shared_marchss`: the shared-controller
  engine, on the `set_shared_memory` memories and the `add_shared_fault` list.

`--backgrounds` (algorithms only) also runs the standard data backgrounds (solid
and column stripes) and merges the results: a fault counts as detected if any
background detects it. The word-oriented and shared-controller targets take
neither `--check` nor `--backgrounds`.

Algorithm names resolve in this order: the exact registered name, the name with
`-` read as `_`, then the aliases `C`, `C-`, `MARCHC` (`march_c`), `X`, `MARCHX`
(`march_x`), `SS`, `MARCHSS` (`march_ss`), `MATS`, `MATS+` (`mats_plus`), then a
path to a `.alg` file.

Writing results:

| Command | What it does |
|---|---|
| `write_report <path> [--fmt md\|csv\|json]` | Write the last `run` or `compare_algo` result |
| `write_diagnosis <path> [--fmt md\|csv\|json]` | Write the per-cell diagnosis of the last `run` ({doc}`diagnosis-reports`). Refused after `compare_algo` |
| `write_syndrome <path> [--fmt md\|csv\|json]` | Write the fault-type ambiguity report of the last `run` ({doc}`diagnosis-reports`). Refused after `compare_algo` |
| `export_tb <dir>` | Write a standalone bundle: the engine sources with `fault_ram.sv` generated from the session's registry, every registered algorithm as a numeric `.algc` file, the fault list as `faults.txt`, `bundle.env` (the session's widths, `words_per_row`, init value and engine) and `run_campaign.sh`, which runs the campaign without autoMBIST |

## 4. Fault lists and fault types

### Fault-list format

One fault per line, decimal fields, `#` comments and blank lines ignored:

```text
TYPE  VADDR VBIT  AADDR ABIT  P0 P1  [VPORT [APORT [WEIGHT]]]
```

The victim (`VADDR`, `VBIT`) is the cell whose stored or read value is wrong. The
aggressor (`AADDR`, `ABIT`) is the acting cell of a coupling fault, or the alias
target of `AF_ALIAS`. Write 0 in fields a type does not use. `VPORT` and `APORT`
(default 0) matter only on a two-port memory. `WEIGHT` is an optional finite
number kept with the record; coverage counts every record equally. Addresses and bits must
fit the memory, or the campaign is refused.

```text
SA0       10  3   0   0   0 0
CFIN      100 2   101 2   2 0
AF_ALIAS  90  0   91  0   0 0
```

`src/autombist/engine/faults.example.txt` has one record of each of the 41
unconditional types.

### Built-in fault types

The notation `<S/F/R>` is sensitizing operation / faulty cell value / faulty read
value.

| Types | Behaviour |
|---|---|
| `SA0`, `SA1` | victim bit held at 0 or 1 |
| `TF0`, `TF1` | up (`TF0`) or down (`TF1`) transition write fails |
| `WDF0`, `WDF1` | a non-transition write flips the bit |
| `RDF0`, `RDF1` | a read flips the cell and returns the flipped value |
| `DRDF0`, `DRDF1` | a read flips the cell but returns the correct value |
| `IRF0`, `IRF1` | a read returns the wrong value; the cell is unchanged |
| `SOF` | stuck-open: writes are lost, reads return the previous read's value |
| `AF_NOACC` | the address reaches no cell: writes are lost, reads return `P0` on every bit |
| `AF_ALIAS` | accesses to `VADDR` land on word `AADDR` |
| `CFIN` | an aggressor transition (`P0`: 0 up, 1 down, 2 either) inverts the victim |
| `CFID` | an aggressor transition (`P0` as above) forces the victim to `P1` |
| `CFST` | while the aggressor holds `P0`, the victim is forced to `P1` |
| `CFDS` | an aggressor operation inverts the victim (`P0`: 0 r0, 1 r1, 2 non-transition w0, 3 non-transition w1, 4 any read) |
| `CFTR0/1`, `CFWD0/1`, `CFRD0/1`, `CFIR0/1`, `CFDRD0/1` | the TF, WDF, RDF, IRF and DRDF behaviour on the victim, active only while the aggressor holds `P0` |
| `DYN_RDF`, `DYN_DRDF`, `DYN_IRF` with suffix `00`, `01`, `10`, `11` | dynamic faults: a write immediately followed by a read of the same cell; the suffix is the value before the write and the value written |
| `DRF` | data retention: the victim inverts after `P0` idle cycles since its last write. Single-port only |
| `HSD` | half-select disturb: a write to another word in the victim's physical row forces the victim toward `P0`. Needs `words_per_row > 1` |

`DRF` and `HSD` depend on the memory configuration, so `list types` and the
default `gen_faults` set leave them out unless the memory supports them
(`DRF` on a single-port memory, `HSD` with `--words-per-row` above 1). The full
semantics, including how multiple faults on one bit compose, are in
`src/autombist/engine/README.md`.

### Custom fault types

`add_fault_type` (shell) and `test --fault-types` (a JSON list of specs) add fault
types without editing SystemVerilog. A spec looks like this:

```json
{
  "name": "MYCF",
  "category": "write_effect",
  "sensitize": {"transition": "p0", "on": "aggressor"},
  "effect": {"kind": "invert"}
}
```

| Field | Values | Meaning |
|---|---|---|
| `name` | `^[A-Z][A-Z0-9_]*$` | Must differ from every registered type |
| `category` | `static_clamp`, `write_effect`, `read_effect` | What sensitizes the fault: nothing (a stored value), a write, or a read of the victim |
| `sensitize.on` | `victim`, `aggressor` | Whose access sensitizes it (default `victim`) |
| `sensitize.pre` | `0`, `1`, `p0`, `p1`, `x` | Required value of the gating bit before the operation |
| `sensitize.written` | same | Required written value (victim-gated writes) |
| `sensitize.transition` | `up`, `down`, `either`, `p0`, `x` | Aggressor transition that sensitizes an aggressor-gated write fault |
| `sensitize.agg_pre` | `0`, `1`, `p0`, `p1`, `x` | Value the aggressor must hold while the victim is accessed (two-cell faults) |
| `sensitize.prev` | `x`, `0w0`, `0w1`, `1w0`, `1w1` | The victim's immediately preceding operation, for a dynamic fault; `read_effect` only |
| `sensitize.port` | `0`, `1`, `x` | Port the sensitizing operation must use; two-port sessions only |
| `effect.kind` | `force`, `invert`, `block_write`, `corrupt_read`, `force_read` | What happens to the victim |
| `effect.value` | `0`, `1`, `p0`, `p1` | Value for every kind except `invert` |
| `effect.also_read` | `0`, `1`, `p0`, `p1` | With `force_read`: the value the read returns while the cell takes `value` |
| `effect.target` | `victim` | The only accepted value |
| `params_help` | mapping | Documentation for `P0`/`P1`; not used to generate code |
| `raw_sv` | string | A hand-written SystemVerilog arm body used instead of the DSL fields |

`p0` and `p1` take their value from the fault record's `P0` and `P1` at run time.
Every spec is validated when it is added, and these combinations are refused:

- `static_clamp` must use `force`, cannot use `written`, `transition` or `port`,
  and with `on: victim` cannot use `pre` or `agg_pre`; with `on: aggressor` it
  needs `pre` (the aggressor value that holds the clamp).
- `write_effect` with `on: victim` uses `force` or `block_write`; with
  `on: aggressor` it uses `force` or `invert`.
- `read_effect` must use `on: victim` and `corrupt_read` or `force_read`.
- `agg_pre` cannot be combined with `on: aggressor`, and `pre` and `agg_pre`
  cannot both be the same parameter.
- `prev` is for `read_effect` only, and `pre` must equal the digit `prev` wrote.
- `raw_sv` cannot be combined with `port`, `agg_pre` or `prev`.
- A non-`x` `port` is refused in a single-port session.

Address-decoder faults cannot be defined this way. The six fixed types (`SOF`,
`AF_NOACC`, `AF_ALIAS`, `CFDS`, `DRF`, `HSD`) are part of every generated engine
and cannot be redefined.

```text
algo> add_fault_type {"name": "MYCLAMP", "category": "static_clamp", "effect": {"kind": "force", "value": "1"}}
fault type 'MYCLAMP' registered (static_clamp); takes effect on the next run
```

A registered type is used like a built-in in `add_fault`, fault-list files and
reports. The schema and the variables available to `raw_sv` are documented in the
module docstrings of `src/autombist/fault_primitives.py` and
`src/autombist/fault_ram_gen.py`.

## 5. The `.alg` file format

A `.alg` file has one march element per line:

```text
DIR OP [OP ...]
```

- `DIR` is `up`, `down` or `either`.
- `OP` is `r0`, `r1` (read, expect 0 or 1), `w0`, `w1` (write 0 or 1),
  `wc`, `wcb`, `rc`, `rcb` (write or read-and-expect the address's parity bit,
  `addr & 1`, or its complement), or `t<N>` (idle for `N` clock cycles with no
  access).

Blank lines and `#` comments are ignored. March C- is:

```text
either w0
up   r0 w1
up   r1 w0
down r0 w1
down r1 w0
either r0
```

That is 6 elements and 10 operations per address (10n). A spec has at most 16
elements of at most 8 operations each. Load one with `add_algo` in the shell or
pass its path to `test --algo`.

Wait ops (`t<N>`) exist for `DRF`. They run once per address the element visits
(`up t5` on 256 words idles 1280 cycles), take no port suffix, and do not count
toward the `n` length.

### How `either` is resolved

An `either` element takes the direction of the previous element, and `up` when it
is the first. Every consumer uses this one rule (`alg_spec.resolve_directions()`):
the fault engine, the RTL table renderer for generated controllers, the FSM
reference trace and the synthesizer. March C-'s final `either r0` therefore runs
descending. Continuing in the same direction means the address counter never
rewinds between elements.

The FSM sequence check (`--check-sequence`, `run --check`) is the exception: it
accepts either address order for an `either` element, because a hand-written
controller may choose either. A mismatch report lists the resolved direction
first.

### Port suffixes

On a two-port memory (`set_memory --ports 2`), any op except a wait can carry
`.PORT`, for example `r0.1` or `w1.0`, to issue it on port 0 or 1. An op without a
suffix uses port 0, so a single-port `.alg` file means the same thing on either
engine:

```text
either w0
up   w1.1
up   r1
```

{doc}`multi-port-guide` covers the two-port fault-list fields and cross-port
coupling.

## 6. Limits

- Verilator is the only simulator.
- An `--fsm` campaign reports detected or escaped per fault, with no element or op.
  `set_memory --words-per-row` above 1 is refused for FSM campaigns.
- `--backgrounds` is not available for FSM, word-oriented or shared-controller
  targets.
- `VPORT` is parsed but not used by the engine: victim-side checks match on
  address and bit only. `APORT` is honoured by `CFIN`, `CFID` and `CFDS`, not by
  `CFST`.
- Dynamic faults track one engine-wide last operation: any access in between, to
  any address, breaks the write-then-read adjacency. A wait op does not.
- `synth` cannot target the six fixed types or `raw_sv` types.
- Diagnosis and syndrome reports exist for single `run` results only, not for
  `compare_algo` matrices.
