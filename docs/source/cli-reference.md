---
orphan: true
---

# CLI Reference

This page documents the **classic path**: the array-level MBIST flow built around
`generate` / `simulate` / `run`, plus the supporting `grade-controller`, the repair
yield commands `yield-sim`, `yield-sweep` and `yield-multiplier`, `safety-report`, `ram-synth`,
`init`, `smoke`, `harden`, `fix-lef-units`, `macro-signoff`, `wrap-test-access`, `doctor`, and `shell`
commands. For the functional fault-primitive engine and the interactive research
shell (`autombist test`, `autombist algo`), see
[algo-shell-guide.md](algo-shell-guide.md).

All commands are exposed under the single `autombist` entry point:

```bash
autombist --help
autombist --version
autombist COMMAND --help
```

`--version` is a top-level, eager flag (`autombist --version`) — it prints the
installed autombist version and exits before any command runs.

`-v/--verbose` and `-q/--quiet` are also top-level flags, placed before the
command name (`autombist -v run ...`, not `autombist run -v ...`):

- **`-v, --verbose`** — turn on verbose output for whichever command runs;
  ORed with that command's own `--verbose` flag (additive — an ordinary
  invocation with neither flag set keeps its existing behavior unchanged).
- **`-q, --quiet`** — suppress routine status echoes (results and errors
  still print). Mutually exclusive with `-v` — passing both exits 1.

```bash
autombist -v run --config config.yml --test
autombist -q simulate --out out
```

> **Platform note.** `autombist generate` (wrapper/RTL emission) and config parsing
> run anywhere Python 3.10+ runs. `simulate`, `run`, and `grade-controller --run`
> invoke Icarus Verilog / Cocotb / Yosys / FaultFlow and only work on Linux or WSL
> (using a venv created inside WSL/Linux), or on Apple Silicon macOS through the
> Nix dev shell; FaultFlow is tested on Linux only. Run `autombist doctor` for a quick check
> of which of these tools (plus nix/bash/magic/netgen and the warptap package) autombist can currently
> find on `PATH`.

---

## generate

Generate the MBIST wrapper, core MBIST RTL, and (optionally) fault masks for one memory.

### Syntax

```bash
autombist generate [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--config PATH` | `./config.yml` if it exists | YAML config file with memory parameters |
| `--out PATH` | `out` | Output directory where generated files will be written |
| `--test` / `--no-test` | `--no-test` | Generate fault-injection saboteur wrapper and fault masks (use with `--faults`) |
| `-r, --faults INTEGER` | `50` | Number of random faults to inject (only with `--test`) |
| `--seed INTEGER` | none | Random seed for reproducible fault injection (optional) |
| `--fault-type TEXT` | `stuck-at` | Fault model: `stuck-at` (SA0/SA1), `transition-up`, `transition-down`, or `port-coupling` (march-1r1w only; march-2rw supports stuck-at/transition only) |
| `--pulse-width-ns INTEGER` | `2` | Pulse width in clock cycles for transition faults |
| `--algo TEXT` | `march-c` | MBIST algorithm: `march-c`, `march-raw`, `march-1r1w`, `march-2rw`, `march-x`, `mats-plus`, or `checkerboard` |
| `--emit-manifest` / `--no-emit-manifest` | `--no-emit-manifest` | Also write `manifest.json`: memory instances to blackbox and MBIST logic instances to grade, for external synthesis tooling (e.g. FaultFlow) |
| `--help` | | Show this message and exit |

If `--config` is omitted, autombist looks for `config.yml` in the current working
directory and errors out if it isn't found there.

### Config-file keys

The `--config` YAML file carries the memory parameters (`memory_name`,
`wrapper_module_name`, `addr_width`, `data_width`, `we_active_low`, `ports:`, and
the optional `redundancy:`/`repair_ports:` blocks). One easy-to-miss key:

- **`read_latency`** (integer, default `1`) — how many cycles the controller
  waits after issuing a read before sampling `dout`. It **must match your memory
  model's read timing**: `1` for this project's 2-stage-registered behavioral
  fixtures, **`0` for a real OpenRAM macro** (whose `dout` decays shortly after
  each edge). A mismatch makes MBIST/self-repair report failures on a good
  memory — the usual symptom is a "phantom" unrepairable during on-chip
  self-repair against a real macro.
- **`topology`** (`dedicated` (default) or `shared-bus`) plus **`memories`**
  — switches from one controller/one memory to one controller
  time-multiplexed across N memories (a `memories: [{name: ...}, ...]`
  list). Every redundancy feature and `--test` work per memory, with
  per-memory ports named `<port>_<memory>`; two-port memories share the bus
  for the BIST, without redundancy or `--test` yet. See the shared-bus
  section of the Configuration reference below and {doc}`architecture` for
  how the sequencer works.

See the [Configuration reference](https://ranaumarnadeem.github.io/autoMBIST/configuration.html)
on the docs site for the full key-by-key reference.

### Examples

```bash
autombist generate --config config.yml
autombist generate --config my_sram.yml --out results --algo march-raw
autombist generate --config config.yml --test --faults 100 --seed 42
autombist generate  # uses ./config.yml when present
```

A concrete worked example against this repo's own sample config:

```bash
autombist generate --config config.yml --out out --test --faults 50 --seed 1234 \
  --algo march-c --fault-type stuck-at
```

### Output

Written under `out/<memory_name>/` (e.g. `out/input_demo_8x16_scn4m/`) —
except under `topology: shared-bus`, where the directory and wrapper
filename are keyed on `wrapper_module_name` instead
(`out/<wrapper_module_name>/<wrapper_module_name>_mbist.v`), since N
memories share one controller and there's no single `memory_name` to name
them after:

- `<memory_name>_mbist.v` — the main wrapper module
- `<algo>/` (e.g. `march_c/`) — RTL for the selected `--algo` **only**; the other
  algorithm families are not copied. Each contains `<algo>_algo.sv`,
  `<algo>_fsm.sv` and `<algo>_top.sv`
- `sram_model.sv` plus the shared repair/self-repair RTL — `repair_remap_row.sv`,
  `repair_remap_col.sv`, `sram_model_spares.sv`, `onchip_row_repair_analyzer.sv`,
  `onchip_2d_repair_analyzer.sv`, `onchip_selfrepair_ctrl.sv`,
  `onchip_diagnosis_log.sv`, and the multi-port models — copied on every run
  regardless of your `redundancy:` config. `copy_mbist_rtl` copies everything
  under `rtl/` except non-selected `--algo` families and the `input_demo_*`
  macros, so the 2D-repair analyzer and diagnosis logger land even on a
  plain row-only or no-redundancy config; the wrapper just leaves them
  uninstantiated unless `onchip_col_repair`/`onchip_diagnosis` are set
- `config.yml` — a snapshot of the resolved config (also used by `simulate`/`run` to
  locate the module directory when you pass a parent `--out`)
- `<memory_name>_bbox.v` — a port-only `(* blackbox *)` memory stub for
  synthesis (not written under `--test`, where the instance is the saboteur).
  It declares every parameter the wrapper may override (`ADDR_WIDTH`,
  `DATA_WIDTH`, `NUM_SPARE_ROWS`, `NUM_SPARE_COLS`) and uses the literal port
  widths the wrapper actually connects (spare-row address and spare-column
  data widths included, one declaration per physical pin across ports), so
  any downstream synthesis tooling can treat the memory as a boundary without
  re-deriving it. `grade-controller`'s bundle synthesizes with the same stub.
- `tb/tb_<wrapper>.sv`, `tb/<memory_name>_model.v` and `tb/run_tb.sh`: a
  standalone, self-checking testbench that runs the BIST from the wrapper's own
  pins, with a behavioral model of the memory generated from the config (see
  *Running the BIST testbench* below)
- With `--test`:
  - `<memory_name>_saboteur.v` — fault-injection wrapper
  - `faults/*.hex` — fault masks (e.g. `sa0_faults.hex`, `sa1_faults.hex`,
    `tf_up_faults.hex`, `tf_down_faults.hex` depending on `--fault-type`)
  - `Makefile` — local simulation Makefile consumed by `autombist simulate`
- With `--emit-manifest`:
  - `manifest.json` — a synthesis plan for external synthesis-aware tooling
    (FaultFlow), complete enough to generate its own Yosys scripts from. Every
    instance is listed with its `hierarchical_path`, `module_type`, the
    `parameters` the wrapper instantiates it with, and its `sources`.
    Memory instances are `"hierarchy_hint": "blackbox"` — read the
    `<memory_name>_bbox.v` stub with `read_verilog -lib`, never synthesize a
    memory model. Test instruments (the MBIST controller `u_algo_top`, on-chip
    self-repair, diagnosis, repair remaps) are `"separate"` — synthesize each
    standalone (`chparam` with its `parameters`), read it back as a blackbox
    stub while synthesizing the wrapper glue, then splice the block netlists
    in, so optimization never crosses an instrument boundary. Instances sharing
    `module_type` + `parameters` are one synthesized block. See the
    `wrap-test-access` section below for how `--manifest` there later patches
    in the `test_access` block once JTAG/IJTAG wrapping has run.

### Running the BIST testbench

`tb/run_tb.sh` compiles `tb/tb_<wrapper>.sv` with the generated RTL and a
model of the memory, and runs it with Icarus Verilog. No Python or cocotb is
involved. With no arguments it uses the generated model:

```bash
bash out/sram_1rw/tb/run_tb.sh
# note: no memory model given; using the generated behavioral model sram_1rw_model.v
# MBIST RESULT: PASS -- 401 clk cycles
```

To test against the macro's own simulation model (e.g. the Verilog model
OpenRAM writes with it), pass that instead; everything on the command line
replaces the generated model:

```bash
bash out/sram_1rw/tb/run_tb.sh path/to/sram_1rw.v
```

`tb/<memory_name>_model.v` is derived from the config, with the same ports,
names and widths as the blackbox stub the wrapper is synthesized against
(spare-row addresses, spare-column lanes gated by `spare_wen`, every port of a
1R1W or 2RW memory, one instance per memory of a shared-bus controller). It is
idealized: fault-free, no timing checks, contents power up unknown. It follows
`read_latency`: `0` registers the inputs on the rising edge and does the write
and read on the falling edge, as OpenRAM's own models do; `1` or more registers the
address and presents `dout` one clock later and holds it. In a multi-port model,
a read of the address another port writes in the same cycle returns X: a
compiled macro does not define it, and the two-port algorithms never do it.
A passing run shows the generated RTL and a model built to its configuration
agree; it says nothing about the macro, whose own model you should still run.

The testbench resets the design with `test_mode=1`, sets `bist_start=1` and
holds it (the controller keeps its result only while start stays high, just
as a JTAG data-register write holds it), waits for `bist_done`, then checks
`bist_fail`. Every other input is held idle. It prints one `MBIST RESULT:`
line — `PASS` with the BIST's length in clk cycles, or `FAIL`/`TIMEOUT` —
and exits non-zero on anything but a pass. Sources are found relative to the
script, so the output directory can be moved. `IVERILOG`, `VVP` and `BUILD`
override the tools and build directory; `MBIST_MAX_CYCLES` overrides the
timeout.

The timeout is autoMBIST's bound on the BIST's length: per address, a fixed
number of cycles plus one `read_latency` per read, for every address of every
memory a shared controller tests (spare rows aren't in the BIST's address
space), plus a 25% margin. The per-algorithm figures are measured against
the generated RTL rather than taken from the algorithms' textbook lengths; the
model runs at most two cycles long and never short, which
`tests/integration/test_testbench_e2e.py` keeps checking for every algorithm.
`wrap-test-access` uses the same bound for its PDL's run loop.

For a `--test` build the script also compiles the fault-injection saboteur,
which wraps the memory model rather than replacing it, so a `FAIL` there is
the BIST catching the injected faults.

---

## simulate

Run MBIST simulation with Cocotb + Icarus Verilog against a previously generated
output directory.

### Syntax

```bash
autombist simulate [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--out PATH` | `out` | Output directory containing generated autombist output |
| `--verbose` | off | Print full simulator console output and detailed logs |
| `--min-coverage FLOAT` | none | Fail (exit 1) if array fault coverage is below this percent |
| `--json` | off | Print the structured report as JSON to stdout instead of the human summary |
| `--model PATH` | see below | The memory's simulation model; repeat it for a model in several files |

The memory under test is `--model` if given. Without it, `simulate` uses
`<memory_name>.v` in the current directory (where `autombist init` puts the
sample model you replace with your macro's own), and otherwise the behavioral
model `generate` derived from the config, `out/<memory_name>/tb/<memory_name>_model.v`.
The summary's first line names the model it compiled.

`--json` prints the same `reports/latest.json` document (see schema below) as
one JSON document to stdout; `--verbose`'s raw simulator output (and any other
status lines) is redirected to stderr instead, so stdout stays a single
parseable document.

On an interactive terminal (and unless `NO_COLOR` is set), `simulate` shows a
spinner while the underlying cocotb/Icarus subprocess runs; it degrades to a
no-op on a non-TTY or scripted invocation.

`--out` may point either directly at a module directory (one containing
`*_mbist.v` plus a `config.yml` or fault `Makefile`) or at a parent directory —
autombist searches immediate subdirectories and auto-resolves to the single
matching module directory, erroring if none or multiple are found.

If the module directory contains a generated fault `Makefile` (from
`generate --test`), `simulate` runs the fault-simulation path; otherwise it runs
the clean-simulation path.

### Examples

```bash
autombist simulate --out out
autombist simulate --out out --verbose
autombist simulate --out out/input_demo_8x16_scn4m
autombist simulate --out out --model path/to/sram_1rw.v
autombist simulate --out out --json | jq .fault_metrics
```

### Output

- `out/<memory_name>/simulate.log` — full simulator output
- `out/<memory_name>/reports/latest.json` — structured JSON report (see schema below)
- `out/<memory_name>/reports/report.txt` — plain-text human report
- Terminal summary with coverage metrics

Exits with code 1 (after printing the error in red) if the underlying simulation
fails, or if `--min-coverage` is set and the reported array fault coverage falls
below the threshold.

---

## run

Convenience command: `generate` immediately followed by `simulate` (and optionally
`grade-controller`) in one invocation.

### Syntax

```bash
autombist run [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--config PATH` | `./config.yml` if it exists | YAML config file with memory parameters |
| `--out PATH` | `out` | Output directory for all generated files and results |
| `--test` / `--no-test` | `--no-test` | Generate and run fault injection simulation |
| `-r, --faults INTEGER` | `50` | Number of faults to inject |
| `--seed INTEGER` | none | Random seed for reproducible fault injection |
| `--fault-type TEXT` | `stuck-at` | Fault model: `stuck-at`, `transition-up`, `transition-down`, or `port-coupling` (march-1r1w only; march-2rw supports stuck-at/transition only) |
| `--pulse-width-ns INTEGER` | `2` | Pulse width in clock cycles for transition faults |
| `--algo TEXT` | `march-c` | MBIST algorithm: `march-c`, `march-raw`, `march-1r1w`, `march-2rw`, `march-x`, `mats-plus`, or `checkerboard` |
| `--verbose` | off | Print full simulator console output and detailed logs |
| `--faultflow` / `--no-faultflow` | `--no-faultflow` | After sim, grade the MBIST controller logic with FaultFlow (Linux/WSL) |
| `--faultflow-repo PATH` | none (env var `FAULTFLOW_HOME`) | FaultFlow repo path (or set `FAULTFLOW_HOME`) |
| `--cell-lib TEXT` | `sky130` | FaultFlow standard-cell library: `sky130` or `osu035` |
| `--scan-chains INTEGER` | `1` | Scan chains for controller grading |
| `--min-coverage FLOAT` | none | Fail (exit 1) if array fault coverage is below this percent |
| `--json` | off | Print the structured report as JSON to stdout instead of the human summary |
| `--emit-manifest` / `--no-emit-manifest` | `--no-emit-manifest` | Also write `manifest.json` (see `generate`'s own flag above) |
| `--model PATH` | see `simulate` | The memory's simulation model; repeat it for a model in several files |

`--json` behaves the same as on `simulate`: the structured report goes to
stdout as one JSON document, and verbose/status output is redirected to
stderr so it doesn't interleave. Note that with `--faultflow` the JSON is
printed by the `simulate` stage *before* controller grading runs, so it
won't include `controller_grading` — that block is merged into
`reports/latest.json` on disk afterward (read the file, or use
`grade-controller`/`autombist shell`, if you need it in the same JSON blob).

When `--faultflow` is set, `run` internally calls the same controller-grading flow
as `grade-controller`, fixed at `--threshold 90.0` and `--max-rounds 20`. With
`--test --faultflow`, the report carries both numbers: the array coverage from
fault injection and the controller coverage, graded on the clean collar (see
`grade-controller`).

### Examples

```bash
autombist run --config config.yml --test
autombist run --config config.yml --test --faults 200 --algo march-raw --seed 999
autombist run --config config.yml --test --fault-type transition-up --verbose
autombist run  # uses ./config.yml when present
autombist run --config config.yml --json | jq .fault_metrics
```

### Output

- `out/<memory_name>/` — all generated wrapper and RTL files (same as `generate`)
- `out/<memory_name>/reports/latest.json` — simulation results
- `out/<memory_name>/reports/report.txt` — plain-text human report
- `out/<memory_name>/simulate.log` — simulator output
- If `--faultflow` is set: a `faultflow/` bundle under the module directory, and
  `controller_grading` merged into `reports/latest.json` (see schema below)
- If `--emit-manifest` is set: `manifest.json` (same as `generate`'s own flag)

---

## grade-controller

Grade the MBIST **controller logic** (not the memory array) with FaultFlow's scan
stuck-at ATPG, with the memory macro blackboxed.

### Syntax

```bash
autombist grade-controller [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--out PATH` | `out` | Output directory containing a generated MBIST wrapper (a `--test` build is graded as its clean collar, see below) |
| `--faultflow-repo PATH` | none (env var `FAULTFLOW_HOME`) | FaultFlow repo path (or set `FAULTFLOW_HOME`) |
| `--cell-lib TEXT` | `sky130` | FaultFlow standard-cell library: `sky130` or `osu035` |
| `--scan-chains INTEGER` | `1` | Number of scan chains for controller grading |
| `--threshold FLOAT` | `90.0` | Target coverage percent for ATPG |
| `--max-rounds INTEGER` | `20` | Maximum progressive ATPG rounds |
| `--run` / `--no-run` | `--run` | Run the bundle (needs Yosys + FaultFlow); `--no-run` only emits it |

Like `simulate`, `--out` accepts either a module directory directly or a parent
directory to auto-resolve.

This command always emits a self-contained, re-runnable bundle under
`out/<memory_name>/faultflow/`: a `manifest.json` (the same synthesis plan
`generate --emit-manifest` writes, with absolute source paths), `options.ofs`
(the grading options above) and `run_faultflow.sh`. Unless `--no-run` is given,
it then runs the bundle:

1. FaultFlow's autoMBIST integration synthesizes the design from the manifest:
   every test instrument on its own, so Yosys can't optimize it into the glue,
   with the memory kept a blackbox, then splices the blocks into one netlist.
2. The script checks every memory instance survived synthesis.
3. FaultFlow inserts scan, runs `scan-check`, and runs scan stuck-at ATPG. The
   memory's outputs are unknown (X) during a scan test, so a fault testable only
   by driving or observing the memory is reported as *blackbox-unresolved* and
   still counts against coverage.
4. Controller structural coverage is reported and merged into the module's
   latest simulation report.

Everything a run writes stays inside the bundle (`synth/`, `run/`); nothing is
written into the FaultFlow checkout. The module directory's own `manifest.json`
is never touched.

A `--test` build has the fault-injection saboteur in place of the memory. The
bundle then regenerates the clean collar from the build's config snapshot (same
algorithm, real memory stub) into `faultflow/clean/` and grades that: the
controller RTL is identical, and the clean collar is what goes on silicon. That
is what makes `run --test --faultflow` report array coverage and controller
coverage side by side.

Requires (Linux/WSL only): Yosys, and a built FaultFlow with its autoMBIST
integration (`faultflow/integrations/autombist.py`) at `--faultflow-repo` (or
`$FAULTFLOW_HOME`). FaultFlow is invoked from its own venv.

### Examples

```bash
autombist grade-controller --out out --faultflow-repo ~/faultflow
autombist grade-controller --out out --no-run     # just emit the bundle
```

### Output

- `out/<memory_name>/faultflow/` — the re-runnable bundle (`manifest.json`,
  `options.ofs`, `run_faultflow.sh`, `README.txt`; plus `clean/` for a `--test`
  build)
- With `--run` (default): FaultFlow's synthesis under `faultflow/synth/`, its
  working directory (campaign database, `output/<top>/coverage.rpt`) under
  `faultflow/run/`, a `run.log`; `controller_grading` merged into
  `out/<memory_name>/reports/latest.json` and a CONTROLLER LOGIC section in
  `report.txt`; and a terminal line reporting
  `detected/denominator (coverage%), blackbox-unresolved=N`
- With `--no-run`: only the bundle is emitted; the terminal prints the bundle path
  and the exact command to run it manually on Linux/WSL
  (`FAULTFLOW_HOME=<path> bash <bundle>/run_faultflow.sh`)

---

## yield-sim

Repair-rate sweep on the fail bitmap alone, no RTL: each trial draws k random
defects, unions their cells, and asks the exact repair solver whether each bank's
spares cover them. Fast enough for 100,000 trials per point. What it measures,
the defect models and their calibration: [Repair Yield Analysis](yield-analysis.md).

### Syntax

```bash
autombist yield-sim --array ROWSxCOLS --spare-rows N --faults K [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--array ROWSxCOLS` | required | Base array per bank, in cells (rows are words and columns bits at one word per row) |
| `--banks N` | 1 | Banks side by side, each with its own spares; a memory is repaired only if every bank is |
| `--spare-rows N` / `--spare-cols N` | required / 0 | Spares per bank |
| `--words-per-row N` | 1 | Words on each physical row, the macro's column mux (`ram-synth` prints it): each row holds N words with their bits interleaved, a spare row replaces a physical row and a spare column one physical column |
| `--defects PRESET` | `singles` | `singles`, `ohler-d1`..`d3`, `itc2020-1020`/`1050`/`3020`/`3050` |
| `--itc-reading NAME` | `each-memory` | How an `itc2020` preset reads the paper's two open points |
| `--faults K` | required | Defect count to sweep; repeatable, and a value may be a range (`1..15`). For `itc2020` presets k is faulty cells per bank |
| `--trials N` | 1000 | Trials per defect count |
| `--expose-spares` | off | Defects can also land in the spares; the solver then works around faulty spares |
| `--min-spares` | off | Also find each repaired trial's minimum spare count, for the rate of overused spares |
| `--classes` | off | Classify each fail bitmap into shapes and report the classes, merge rate and match against the injected defects |
| `--seed N` | 0 | Base seed; each trial's seed is a hash of (seed, k, trial) |
| `--trial-detail` | `failures` | Per-trial records kept: `none`, `failures` or `all` |
| `--confidence P` | 0.95 | Confidence of each point's Wilson interval |
| `--out DIR` | `out` | Where `yield_sim.json` goes |
| `--json` | off | Print the report as JSON instead of a table |

### Examples

```bash
autombist yield-sim --array 1024x1024 --spare-rows 5 --spare-cols 5 --defects ohler-d2 --faults 1..15
autombist yield-sim --array 512x256 --banks 2 --spare-rows 3 --spare-cols 3 --defects itc2020-3050 --faults 8..12 --itc-reading each-bank
autombist yield-sim --array 256x64 --spare-rows 2 --spare-cols 2 --defects ohler-d2 --faults 1..8 --expose-spares --min-spares
autombist yield-sim --array 64x128 --words-per-row 4 --spare-rows 1 --defects ohler-d2 --faults 1..4
```

---

## yield-sweep

Monte Carlo repair-yield sweep on the generated RTL. The wrapper is generated and
compiled once; each trial rewrites the fault masks, simulates, and observes the
failures through the functional port or the march's own fail log. A trial counts
as repaired only when the repair computed from the observed cells also covers
every injected cell. With `--self-repair` each trial runs the chip's own on-chip
self-repair instead and compares it with the exact solver. Requires Icarus
Verilog and cocotb; each trial is a real simulation.

### Syntax

```bash
autombist yield-sweep --config config.yml --spare-rows N --faults K [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--config PATH` | `./config.yml` | Memory config; must not declare `redundancy:` (the spares are the options below) |
| `--spare-rows N` / `--spare-cols N` | required / 0 | Spare budget |
| `--faults K` | required | Fault count to sweep; repeatable, ranges allowed (`1..8`) |
| `--trials N` | 10 | Trials per fault count |
| `--algo NAME` | `march-c` | Algorithm compiled in; with `--observe march` or `--self-repair` it is also what observes the failures |
| `--observe` | `functional` | `functional` (read every word back through the functional port) or `march` (the algorithm's own per-read fail log) |
| `--fault-type` | `stuck-at` | `stuck-at`, or `transition-up`/`transition-down` with `--observe march` |
| `--defects PRESET` | none | Inject k defects from a preset (as in `yield-sim`), each stuck at 0 or 1, instead of k random cells |
| `--self-repair` | off | Build with on-chip self-repair over the spare budget on a fault-injectable model; compare the chip with the exact solver |
| `--expose-spares` | off | With `--self-repair`: defects can land in the spare rows and columns |
| `--diagnosis-entries N` | 0 | With `--self-repair`: also build the diagnosis log and count its overflows |
| `--spare-retry` | off | With `--self-repair`: build with `redundancy.onchip_spare_retry`, so a faulty spare the verify pass catches is retired and the repair retried |
| `--analyzer` | `greedy` | With `--self-repair` and spare columns: the on-chip 2D analyzer, `greedy` (one pass) or `deferred` (two passes, `redundancy.onchip_analyzer: deferred`) |
| `--words-per-row N` | 1 | Words on each physical row, the macro's column mux (`ram-synth` prints it): a `--defects` preset lands on the physical array, a spare row replaces a physical row and a spare column one physical column, and `--self-repair` builds with `redundancy.words_per_row` |
| `--trial-detail` | `all` | Per-trial records kept: `all`, `failures` or `none` |
| `--seed N` | 0 | Base seed (trial seed = seed + k x trials + i, as before) |
| `--out DIR` | `out` | Where the build and `yield_sweep.json` go |
| `--json` | off | Print the report as JSON instead of a table |

### Examples

```bash
autombist yield-sweep --config config.yml --faults 1..8 --trials 20 --spare-rows 2
autombist yield-sweep --config config.yml --faults 1..4 --spare-rows 1 --observe march --fault-type transition-up --algo march-raw
autombist yield-sweep --config config.yml --faults 1..6 --spare-rows 2 --spare-cols 1 --self-repair --expose-spares --defects ohler-d2
autombist yield-sweep --config config.yml --faults 1..4 --spare-rows 1 --words-per-row 4 --self-repair --defects ohler-d2
```

### Output

A table per fault count: trials, invalid trials, repair rate, and either the
repair rate from the injected cells and the escape trials, or (with
`--self-repair`) the exact solver's rate, the normalized repair rate and the
reasons trials were not repaired. `out/yield_sweep.json` (schema 1.1) holds
everything, per trial.

---

## yield-multiplier

Yield with redundancy and the yield multiplier from a `yield_sweep.json` or
`yield_sim.json`: Y_red = sum over k of P(k) R(k), M = Y_red / Y0, for each
assumed initial yield (or mean defect count) and clustering. The figures depend
on those assumptions and are not calibrated to silicon.

### Syntax

```bash
autombist yield-multiplier --report PATH [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--report PATH` | required | The sweep report; it needs every fault count from 1 to its largest |
| `--y0 VALUES` | 0.9,0.7,0.5,0.3,0.1 | Assumed yield without redundancy; repeatable or comma-separated |
| `--lam VALUES` | none | Assumed mean defect count instead of `--y0`; `itc2020` is 2.006 |
| `--alpha VALUES` | poisson,2,0.5 | Clustering: `poisson`, a positive number (smaller clusters more), or `itc2020` (0.6212) |
| `--area-ratio R` | the report's | Physical over base area when defects reached the spares |
| `--confidence P` | 0.95 | Confidence of the band (Bonferroni over the per-point Wilson intervals) |
| `--out DIR` | `out` | Where `yield_multiplier.json` goes |
| `--json` | off | Print the report as JSON instead of a table |

### Examples

```bash
autombist yield-multiplier --report out/yield_sweep.json
autombist yield-multiplier --report out/yield_sim.json --lam itc2020 --alpha itc2020 --json
```

---

## safety-report

Measured fault coverage per class from a campaign, as evidence for a safety
analysis. The coverage a campaign reports counts fault records equally, while
diagnostic coverage (DC) is weighted by failure rate, so a DC figure appears only
when you give failure rates. The fault classes come from the memory-test
literature, not ISO 26262-5 Annex D. The report prints no rating and makes no
ASIL claim. For how to use it, see
[Using the Safety Report in an FMEDA](safety-report.md).

### Syntax

```bash
autombist safety-report --campaign PATH [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--campaign PATH` | required | Campaign report in JSON, from `autombist test --report x.json --fmt json` |
| `--failure-rates PATH` | none | YAML or JSON mapping of fault class to failure rate; without it there is no DC figure |
| `--out DIR` | `safety` | Where `safety_report.json` and `safety_report.md` go |

The classes are `stuck_at`, `stuck_open`, `transition`, `addressing`, `coupling`,
`read_write`, `dynamic`, `retention` and `half_select`. Only the ratios of the
rates matter, so any unit works:

- Every class the campaign measured needs a rate. Give 0 to leave one out of DC.
- A rate given for a class the campaign did not measure counts as undetected.
- A user-defined fault type has no class. It is listed as unmapped and counts in
  the unweighted coverage only.

A campaign whose golden run was not clean, or whose controller failed
`--check-sequence`, is refused. Percentages are rounded down, so a figure just
under full never prints as 100.00%.

### Examples

```bash
autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --report campaign.json --fmt json
autombist safety-report --campaign campaign.json
autombist safety-report --campaign campaign.json --failure-rates rates.yml --out safety
```

### Output

`safety_report.md` and `safety_report.json` give coverage per class, with a class
the campaign has no records for shown as not measured. They also record what the
figures depend on (algorithm, memory, tool versions, and the fault list's size and
SHA-256, which ignores the order of the list) and what the report does not cover.

---

## wrap-test-access

Wrap a generated design's control/status ports with an IEEE 1149.1 (JTAG/TAP) +
IEEE 1687 (IJTAG/ICL) test-access network, via the external
[warptap](https://github.com/ranaumarnadeem/warptap) package.

### Syntax

```bash
autombist wrap-test-access [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--source PATH` | none (repeatable; required unless `--manifest`) | A source file the design needs — generated wrapper(s), shared algorithm/repair RTL, macro models or blackbox stubs |
| `--top TEXT` | none (required unless `--manifest`) | Top module name to insert the test-access network into |
| `--out PATH` | `<manifest dir>/test-access` with `--manifest`, else `out/test-access` | Output directory for the inserted Verilog (and `--emit-icl`'s ICL and BSDL files) |
| `--onchip-selfrepair` | off | Also wrap `self_repair_start`/`done`/`fail`/`busy`. Omit when passing `--config` |
| `--onchip-repair-persistence` | off | Also wrap `repair_load`/`repair_load_done`. Omit when passing `--config` |
| `--onchip-diagnosis` | off | Also wrap `diag_overflow`. Omit when passing `--config` |
| `--config PATH` | none | Path to the `config.yml` snapshot `generate` wrote alongside these sources — derives the three flags above PLUS the wide-port geometry needed to also wrap `diag_valid`/`diag_addr`/`fuse_row_repair_en`/`fuse_faulty_row_addr`/any `repair_ports:`. Without it, only the always-1-bit ports are wrapped. Errors if combined with any of the three flags above (ambiguous — pick one source) |
| `--emit-icl` | off | Also emit an ICL description of the inserted network and the BSDL its `AccessLink` points at (see *The ICL, the BSDL and the TAP's IDCODE* below) |
| `--tck-max-freq-mhz FLOAT` | 10 (an assumption) | The TAP's maximum TCK frequency in MHz, stated in the BSDL; the STIL's TCK period is 1 / this limit. Needs `--emit-icl` or `--emit-stil`. Nothing in the RTL says what it is, so the default is a placeholder assumption the command prints when it applies it. Set the real limit |
| `--emit-stil` | off | Also write the `run_mbist` pattern as IEEE 1450 STIL for a tester, `<out>/<top>_run_mbist.stil` (see *The run_mbist pattern as STIL* below). Needs the BIST's run length (`--config`, `--manifest` or `--bist-cycles`) and warptap 0.0.4 or later |
| `--stil-clk-period-ns FLOAT` | 100 (an assumption) | The functional clock's period in the STIL, in ns. Needs `--emit-stil`. Nothing in the RTL says what it may be; the command prints that it applied the default. Set the real one |
| `--idcode TEXT` | warptap's placeholder `0x1A5A5003` | The TAP's 32-bit IDCODE, e.g. `0x5CA1AB1F`; bit 0 must be 1, as IEEE 1149.1 requires. The default is not a registered manufacturer ID (its manufacturer field falls in an assigned JEP106 slot), so ship your own |
| `--access-instruction TEXT` | `ijtag-access` | The TAP instruction that selects the IJTAG network: `ijtag-access`, warptap's dedicated `IJTAG_ACCESS` (`IR 4'b1100`), under which EXTEST, SAMPLE and PRELOAD select BYPASS; or `extest`, the network behind EXTEST as 0.2.0 inserted it (see *Hardened for silicon* below) |
| `--manifest PATH` | none | A `generate --emit-manifest` output directory. Records every instance of the wrapped netlist in its `manifest.json`'s `test_access` block, and on its own supplies `--source` (wrapper + instrument RTL, with the memory's `<memory_name>_bbox.v` stub in place of a model), `--top`, `--config` and `--out` |
| `--bist-cycles INTEGER` | the BIST-length bound for the config | Length, in clk cycles, of the BIST run loop in the emitted PDL and JTAG testbench. Without `--config`/`--manifest` there is no config to compute it from, so the PDL and testbench are skipped unless this is given. It also covers a config whose algorithm has no known BIST length. A value shorter than the BIST's known length is taken with a warning: the pattern then reads `bist_done` before the BIST is done, and fails on a good memory |

Without `--config`: wraps exactly the always-1-bit control/status ports a
generated wrapper exposes — `test_mode`, `bist_start`, `bist_done`,
`bist_fail`, and, with the matching flags, `self_repair_start`/`done`/`fail`/
`busy`, `repair_load`/`repair_load_done`, and `diag_overflow`.

With `--config`: also wraps the wide (multi-bit) ports the geometry in that
snapshot calls for — `diag_valid`/`diag_addr` (the rest of diagnosis
readback), `fuse_row_repair_en`/`fuse_faulty_row_addr` (repair persistence
load-in), and any `repair_ports:` tester-driven passthrough pins. These are
real boundary ports on the generated wrapper, just multi-bit, and get the
same control/status treatment as any 1-bit port, at their real width.

Under `topology: shared-bus` the fuse, diagnosis and repair-pin ports are per
memory, `<port>_<memory>` (for example `diag_overflow_mem_bank0`), and are
wrapped in memory order. Give a shared-bus design `--config` or `--manifest`:
the three flags alone name the dedicated wrapper's unsuffixed ports.

The inserted module adds exactly 5 new top-level ports — the standard IEEE
1149.1 TAP interface — and keeps every original port declared alongside them,
same name and direction:

| New port | Direction | Purpose |
|---|---|---|
| `tck` | input | Test clock |
| `tms` | input | Test mode select |
| `tdi` | input | Test data in |
| `tdo` | output | Test data out |
| `trst_n` | input | Test reset, active low |

Confirmed directly against a real generated design: the wrapped module's own
port list, and independently the `--emit-icl` output's `TCKPort`/`TMSPort`/
`ScanInPort`/`ScanOutPort`/`TRSTPort` declarations, agree on these 5 names.

**Control ports (`test_mode`, `bist_start`, and — when wrapped —
`self_repair_start`, `repair_load`) become JTAG-exclusive.** Confirmed
directly in the generated netlist: the write instrument that replaces each of
these is a pure JTAG shadow register (`pin_out` changes only on an explicit
Update-DR with that segment selected, and a reset clears it) with no port at all
for an external signal to feed it. The original top-level pin is still declared, for
interface stability, but has zero fan-out anywhere in the design — after
wrapping, driving it directly does nothing; the *only* way to start BIST or
enter test mode is through the JTAG/IJTAG network. Tie these input pins off
(or leave them per your integration's convention for an unused input) in the
final chip.

Status ports (`bist_done`, `bist_fail`, and their self-repair/persistence
counterparts) are **not** affected this way: the SIB only taps them
non-destructively (a boundary-scan observe cell watching the real signal
through a TCK synchronizer), so the original output pin keeps being driven exactly as before, in parallel
with the new JTAG read path. Nothing about reading these ports functionally
changes.

One thing this command never wraps: **`fail_valid`/`fail_addr` and
`unrepairable`** — these are not ports at all on the generated wrapper; they
are internal wires, never promoted to the boundary. `self_repair_fail`
(already wrapped, above) is `unrepairable`'s externally-visible reflection.
`row_repair_en`/`faulty_row_addr`/`col_repair_en`/`faulty_bit` are the same
story specifically *under* `onchip_selfrepair` (internal wires there) — under
the tester-driven `repair_ports:` config instead (mutually exclusive with
`onchip_selfrepair`), they ARE real boundary ports, wrappable via `--config`
like any other `repair_ports:` entry.

### Hardened for silicon

Three gaps that simulation cannot show are closed by default, each with a warptap
0.0.4 option:

- **Status reads are synchronized to TCK.** `bist_done`, `bist_fail` and every
  other status come from the `clk` domain, and Capture-DR samples them on TCK.
  Each status bit is captured through a two-flop TCK synchronizer
  (`bc1_shift_only_sync`), so a capture never catches a bit mid-transition; it
  shows the status as it was two TCK edges earlier, which is why `run_mbist` reads
  only after the run loop. A multi-bit status is coherent once it has settled, as
  done, fail and a logged address do.
- **A chip reset clears the controls JTAG drives.** Every control TDR
  (`instrument_write_clr`) clears on the wrapper's `rst_n` as well as on TRST,
  through one `tck_reset_sync` that releases two TCK edges after the reset does.
  Before, only TRST cleared them, so a chip reset on a board that never pulses TRST
  left the memory in test mode with `bist_start` high, and the controller, which
  starts on the level of `bist_start`, ran the BIST again.
- **The network has its own instruction.** It sits behind warptap's
  `IJTAG_ACCESS` (`IR 4'b1100`), and EXTEST, SAMPLE and PRELOAD select BYPASS, so a
  board-level boundary-scan EXTEST no longer reaches `test_mode` or `bist_start`.
  The PDL, the vectors, the STIL, the BSDL, the ICL `AccessLink` and the manifest
  all name `IJTAG_ACCESS`.

`tests/integration/test_testaccess_hardening_e2e.py` replays each claim against the
wrapped RTL next to the same netlist wrapped without it. A chip reset after
`bist_start=1` leaves `bist_done` at 0, where the netlist without the clear runs
the BIST again. Scans under EXTEST that write `test_mode=1` and `bist_start=1`
leave the network as reset, where the netlist behind EXTEST starts the BIST. The
synchronizer is checked structurally (every status bit is a `bc1_shift_only_sync`,
no control bit is); metastability itself is not something RTL simulation can show.

**Upgrading from 0.2.0:** the default network instruction changed, so a PDL, vector
file or STIL generated by 0.2.0 loads EXTEST and no longer reaches a network wrapped
by this version. Regenerate them with the netlist, or pass `--access-instruction
extest` to keep the network behind EXTEST (the other two fixes stay on).

Requires (Linux/WSL only): warptap 0.0.4 or later (the Nix package, `nix run`, the dev shell,
`nix develop`, and so CI pin a release in `flake.lock`), plus Yosys and Icarus Verilog on PATH. warptap
shells out to both; neither is bundled. An older warptap is refused with the
version it needs. warptap 0.0.3 also fixed the network moving under **any** TAP
instruction: before it, two all-ones DR scans under IDCODE or BYPASS (a board
chain passing through) would have driven every control instrument (`test_mode`,
`bist_start`, ...) to 1. Regenerate any wrapped netlist made with an earlier warptap.

### Examples

```bash
autombist wrap-test-access \
    --source out/sram_1rw/sram_1rw_mbist.v \
    --source out/sram_1rw/march_c/march_c_algo.sv \
    --source out/sram_1rw/march_c/march_c_fsm.sv \
    --source out/sram_1rw/march_c/march_c_top.sv \
    --source out/sram_1rw/sram_model.sv \
    --top sram_1rw_mbist --emit-icl
```

With `--config` (also wraps `diag_valid`/`diag_addr`/`fuse_row_repair_en`/
`fuse_faulty_row_addr`, sized from the snapshot's own redundancy geometry):

```bash
autombist wrap-test-access \
    --source out/sram_1rw/sram_1rw_mbist.v \
    --source out/sram_1rw/march_c/march_c_algo.sv \
    --source out/sram_1rw/march_c/march_c_fsm.sv \
    --source out/sram_1rw/march_c/march_c_top.sv \
    --source out/sram_1rw/onchip_row_repair_analyzer.sv \
    --source out/sram_1rw/onchip_selfrepair_ctrl.sv \
    --source out/sram_1rw/onchip_diagnosis_log.sv \
    --source out/sram_1rw/repair_remap_row.sv \
    --source out/sram_1rw/sram_model.sv \
    --top sram_1rw_mbist --config out/sram_1rw/config.yml --emit-icl
```

From a `generate --emit-manifest` output directory alone — sources, top,
config and output location all come from it, the memory stays blackboxed, and
the wrapped netlist's instances are recorded in `manifest.json`:

```bash
autombist generate --config config.yml --emit-manifest
autombist wrap-test-access --manifest out/sram_1rw --emit-icl
```

### Output

- `<out>/<top>_test_access.v` — the inserted, synthesizable Verilog
- `<out>/<top>_test_access.icl` — with `--emit-icl`, the network's IEEE 1687 ICL
  description, including the `AccessLink` that names the TAP instruction
  selecting the network
- `<out>/<top>_test_access.bsd` — with `--emit-icl`, the BSDL that instruction is
  declared in (see below)
- What runs the BIST over JTAG (see *Running the BIST over JTAG* below):
  - `<out>/<top>_run_mbist.pdl` — the `run_mbist` IEEE 1687 PDL procedure
  - `<out>/<top>_run_mbist.vec` — that procedure retargeted to TCK-level
    vectors, with the expected TDO
  - `<out>/tb_<top>_jtag.sv` and `<out>/run_tb_jtag.sh` — a self-checking
    testbench playing the vectors against the wrapped netlist
  - `<out>/<top>_run_mbist.stil`: with `--emit-stil`, the same pattern as
    IEEE 1450 STIL for a tester
- A terminal listing of every wrapped port, in scan-chain order, with its role
  (`control` or `status`)
- With `--manifest`: that directory's `manifest.json` gets a `test_access`
  block — a synthesis plan for the wrapped netlist, built by re-reading the
  inserted Verilog through warptap's own Yosys ingest:
  - `output_verilog` — defines every module the wrapped netlist uses,
    already parameter-specialized (e.g. `\$paramod$<hash>\march_c_top`),
    except a blackboxed memory
  - `memory_blackboxed` — true when the memory's stub stood in for its model
    (the default with `--manifest` alone), so the wrapped netlist keeps it a
    test boundary
  - `instances` — every instance in the wrapped top: the TAP
    (`warptap_tap_core`, `jtag_tap`), one SIB per wrapped port
    (`warptap_sib_<port>`, `ijtag_sib`), one TDR bit per port bit
    (`warptap_sib_<port>_inst_<k>`: `instrument_write_clr` for a control port,
    `bc1_shift_only_sync` for a status port; `ijtag_tdr`), the control TDRs'
    chip-reset synchronizer (`warptap_chip_reset_sync`, `tck_reset_sync`, filed
    as `ijtag_tdr`), the MBIST blocks (under the module names that file uses, no
    `parameters` — they're baked in) and the memory. `"separate"` instances
    synthesize standalone with `hierarchy -top <module_type>` straight from
    `output_verilog`; pass module names beginning with `\` to Yosys verbatim
  - `instruments` — each wrapped port with its role, width, SIB, ordered TDR
    bits and `capture_sync` (true for every status port: captured through a TCK
    synchronizer)
  - `network_instruction`, `network_opcode` — the TAP instruction that selects
    the network (`IJTAG_ACCESS`, 12; or `EXTEST`, 0), `idcode_value` the TAP's
    IDCODE, and `chip_reset` (`{port: rst_n, active: low}`) the reset the control
    TDRs also clear on, all as integers and names FaultFlow reads them
  - `icl_path`, `bsdl_path` — the ICL and BSDL, when `--emit-icl` wrote them
  - `stil`: `{path, tck_period_ns, clk_period_ns}` when `--emit-stil` wrote it, else null
  - `tap` — what a consumer needs to reach the network without reading the
    ICL: `idcode` (and `idcode_is_placeholder`), `instruction_length`,
    `network_access_instruction` (`IJTAG_ACCESS`, or `EXTEST`) and its
    `network_access_opcode`; with the BSDL, also `bsdl_entity` and
    `tck_max_freq_hz`

  These fields are additive (manifest schema 1.1.0): a reader that doesn't know
  them can ignore them, and a block without the network fields means EXTEST. The
  command refuses to write the block if any port's SIB or TDR cells don't line up
  with its role, width and the hardening it was wrapped with.

### The ICL, the BSDL and the TAP's IDCODE

`--emit-icl` writes two files that name each other. The ICL's `AccessLink`

```
AccessLink warptap_tap Of STD_1149_1_2001 {
    BSDLEntity sram_1rw_mbist;
    IJTAG_ACCESS { ScanInterface { warptap_sib_test_mode; } }
}
```

binds the network to the TAP and names the instruction (`IJTAG_ACCESS`) that
selects it; `<top>_test_access.bsd` declares that instruction, the TAP's pins and
scan attributes, its instruction length, opcodes, capture pattern and IDCODE, and
gives EXTEST, SAMPLE and PRELOAD the BYPASS register. A retargeting tool therefore
needs no out-of-band knowledge of which instruction to load. The PDL and vectors
still load `IJTAG_ACCESS` (`IR 4'b1100`) themselves. With `--access-instruction
extest` all of these name EXTEST (`IR 4'b0000`) instead. The BSDL's opcode, the
instruction length and the IR load in the vectors are checked against each other
by `tests/integration/test_bsdl_e2e.py`, for both choices.

What the BSDL is not (the file's own `DESIGN_WARNING` states the first):

- **TAP only.** No `BOUNDARY_LENGTH` or `BOUNDARY_REGISTER`, so a boundary-scan
  tool that requires one will reject it. There is no boundary register for EXTEST
  to select (a SIB network and a boundary register never share a design in
  warptap): it selects BYPASS, or the IJTAG network with `--access-instruction extest`.
- **Parsed by UrJTAG, not by a strict boundary-scan tool.** UrJTAG 2021.03's BSDL
  parser, independent of warptap, accepts the file and reads its instruction
  length, opcodes, IDCODE and registers as the manifest states them
  (`tests/integration/test_bsdl_e2e.py`, Linux CI). It drops `IJTAG_ACCESS`: the
  file names no register for it, since the network's length depends on its SIBs,
  so board tools reach the network through the ICL and PDL. With
  `--access-instruction extest`, UrJTAG maps EXTEST, SAMPLE and PRELOAD to the
  boundary register by 1149.1's default, which the file does not declare.
- **The `AccessLink` names only the chain's first SIB** in its `ScanInterface`.
  Whether it should name every top-level SIB is an open question in warptap that
  no readable source settles; it is untested against a real retargeting tool.

The two values the RTL cannot supply are set by option and always printed:
`--tck-max-freq-mhz` (the BSDL's mandatory TCK limit; the default 10 MHz is an
assumption, and the command says so) and `--idcode` (warptap's default is a
placeholder, and the command says so). With `--idcode`, the value is baked into
the inserted TAP, stated in the BSDL and recorded in the manifest; a value that
isn't 32 bits or has bit 0 clear is refused before anything is ingested.

### Running the BIST over JTAG

`<top>_run_mbist.pdl` is the procedure a test flow retargets through the ICL
for a tester:

```
iProcsForModule sram_1rw_mbist

iProc run_mbist {} {
    iWrite warptap_instr_test_mode.DR 0b1
    iApply
    iWrite warptap_instr_bist_start.DR 0b1
    iApply
    iRunLoop 520 -sck clk
    iRead warptap_instr_bist_done.DR 0b1
    iApply
    iRead warptap_instr_bist_fail.DR 0b0
    iApply
    iWrite warptap_instr_bist_start.DR 0b0
    iApply
    iWrite warptap_instr_test_mode.DR 0b0
    iApply
}
```

It enters test mode, starts the BIST and holds the start, runs the MBIST's
functional clock `clk` for the BIST's length (`iRunLoop -sck`), reads
`bist_done=1` and `bist_fail=0` back, and returns the controller to idle. Each
instrument is addressed by its ICL register (`warptap_instr_<port>.DR`). The
network sits behind the TAP's data-register path, so `IJTAG_ACCESS` (`IR 4'b1100`
on warptap's 4-bit IR; EXTEST, `IR 4'b0000`, with `--access-instruction extest`)
is loaded first. With `--emit-icl` the ICL's `AccessLink` names that instruction
and the PDL's header points at the ICL and BSDL; a tester playing the PDL without
a retargeting tool loads the instruction itself, as the header says.

`<top>_run_mbist.vec` is that procedure retargeted here, through warptap's own
PDL interpreter over the inserted network, driven by the same steps the PDL is
rendered from so the two can't disagree. Each line is one TCK cycle
(`0 tms tdi tdo read`: `tdo` is checked when `read` is nonzero, the read it
belongs to) or a run of the functional clock with TCK stopped in
Run-Test/Idle (`1 n 0 0 0`).

`run_tb_jtag.sh` plays the vectors against the wrapped netlist and checks the
result only at TDO, as a tester would; the wrapper's pins aren't looked at and
its JTAG-only control pins are tied off. It needs a model of the memory, which
it takes from the generated `tb/<memory_name>_model.v` next to the output
directory (the `--manifest` layout), so it runs with no arguments:

```bash
bash out/sram_1rw/test-access/run_tb_jtag.sh
# MBIST RESULT: PASS -- read back through TDO: bist_done = 1, bist_fail = 0 (130 vectors)
```

Pass the macro's own model to replace it (`run_tb_jtag.sh path/to/sram_1rw.v`).
A failing read names itself, e.g. `FAIL -- TDO did not read back bist_fail = 0`
for a defective memory, or `bist_done = 1` for a run loop shorter than the
BIST. When the wrapped netlist was built from sources that include the memory
model the argument is optional too; when there is neither that nor a generated
model next to the output directory (a `--source`/`--top` run elsewhere), the
script needs the model as its argument.

Not emitted: SVF and STAPL, which can't express the functional-clock run loop.
STIL can; see below.

### The run_mbist pattern as STIL

`--emit-stil` writes `<top>_run_mbist.stil`, the pattern a tester loads, through
warptap's `to_stil`. It is built from the same op list as `<top>_run_mbist.vec`,
behind a reset lead-in:

1. `trst_n` and `rst_n` go low while TCK clocks five times with TMS=1 and `clk`
   pulses twice. The TAP, its network and the MBIST controller reset on a clock
   edge while their reset is low, so the lead-in works even where the reset pin is
   low from the start and never falls.
2. Both are released and TCK takes the TAP to Run-Test/Idle.
3. `IJTAG_ACCESS` (or EXTEST, with `--access-instruction extest`) is loaded and the
   `run_mbist` writes, run loop and reads follow, with TDO compared on the two read
   bits (`bist_done = 1`, `bist_fail = 0`). The file's header names the instruction.

Every pin of the wrapped top is declared, one STIL signal per bit of a bus
(`"func_addr[0]"`): the inputs held at the values the JTAG testbench ties them to
(the resets and the functional chip selects, `func_csb` or a shared-bus wrapper's
`func_csb_<name>`, high, the rest low), the outputs other than TDO
declared `Out` and not compared. The run loop is one `Loop N` statement. In each
TCK cycle TMS and TDI change at 0, TDO is compared at a quarter period, and TCK
rises at half and falls at three quarters; `clk` has the same shape in its own
period. The TCK period is 1 / `--tck-max-freq-mhz` (100 ns by default), so the
STIL never runs the TAP faster than the BSDL says it can go; `clk`'s is
`--stil-clk-period-ns` (100 ns by default). Both defaults are assumptions, and the
command says so when it uses them.

How it is checked (`tests/integration/test_stil_e2e.py`):

- **Replayed against the RTL.** A replay reads the STIL text itself, independently
  of warptap, and applies every drive at its time and every compare at its strobe to
  the wrapped netlist in Icarus, from the lead-in on. It passes on a good memory, on
  a 2RW memory, at `read_latency: 0`, on a self-repair network and on a shared
  controller.
- **Its compares are the vectors' compares**, bit for bit and in order.
- **Controls:** a stuck bit in the memory fails exactly the `bist_fail` compare, and
  a run loop shorter than the BIST fails the `bist_done` compare.
- **An independent parser,** Semi-ATE-STIL 0.3.2, accepts its syntax and semantics. The
  Nix dev shell pins it, so CI runs this check.

It needs warptap 0.0.4 or later: up to 0.0.3, `to_stil` compared TDO after the rising
TCK edge, so on warptap's TAP every compare checked the next bit (found by replaying
such a file against the RTL). With an older warptap, `--emit-stil` refuses rather
than write that file. The STIL has not been run on a real tester; the replay is a
simulation of what one would apply.

---

## ram-synth

Synthesize an SRAM macro through OpenRAM using a YAML config, instead of hand-writing
OpenRAM command-line arguments.

### Syntax

```bash
autombist ram-synth [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--config PATH` | `openram.yml` | OpenRAM synthesis config file |
| `--show-command` | off | Print synthesized command before execution |

### Examples

```bash
autombist ram-synth --config openram.yml
autombist ram-synth --config openram.yml --show-command
```

### Output

Runs the OpenRAM synthesis helper (under `scripts/`) with arguments built from the
config file, streaming OpenRAM's own stdout/stderr to the terminal. The generated
SRAM macro is written to the `output_root`/`output_name` location configured in the
OpenRAM config (defaults to an `input/` directory at the repo root). Exits with
OpenRAM's own return code on failure.

It then prints the macro's words per row (its column-mux factor, which OpenRAM picks
itself unless the config sets it), read from OpenRAM's `datasheet.info`. Copy it into
the generator config's `redundancy.words_per_row` so a spare row replaces a whole
physical row (see [Configuration](configuration.md)).

With `run_drc_lvs: true` in the config, OpenRAM also runs its own DRC and LVS on the
macro, and `ram-synth` exits 1 unless the macro's log shows 0 DRC errors and an LVS
match. OpenRAM itself exits 0 whatever those checks find, so its return code alone is
not a signoff answer. This is the macro signoff that counts; `macro-signoff` is only
indicative.

OpenRAM 1.2.50, the version this repo is tested with, expects to run inside its own
Nix dev shell, which provides magic, netgen, ngspice and klayout. Run `ram-synth` from
it, and set `setup_sky130: true` once to fetch the sky130 SRAM cell library OpenRAM
pins:

```bash
cd OpenRAM && nix develop
autombist ram-synth --config openram.yml
```

---

## init

Scaffold a new autombist project: starter `config.yml`, `openram.yml`, `Makefile`,
and a sample SRAM model, all in one shot.

### Syntax

```bash
autombist init [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--out PATH` | `.` | Directory where starter files will be created |
| `--force` | off | Overwrite existing files |

Without `--force`, `init` refuses to overwrite any file that already exists at the
target path (fails with exit code 1 naming the conflicting file).

### Examples

```bash
autombist init
autombist init --out my_project
autombist init --force
```

### Output

Written to `--out` (default: current directory):

- `config.yml` — starter MBIST config (`memory_name: sram_1rw`,
  `wrapper_module_name: sram_1rw_mbist`, `addr_width: 10`, `data_width: 32`,
  `we_active_low: true`, single-port `ports:` map for `clk0`/`addr0`/`din0`/`dout0`/
  `we0`/`csb0`)
- `openram.yml` — starter OpenRAM synthesis config
- `Makefile` — a project Makefile with `ram-synth`, `generate`, `simulate`, `run`,
  and `smoke` targets that shell out to the `autombist` CLI
- `sram_1rw.v` — a sample behavioral SRAM model matching the default config's ports,
  meant to be replaced with your real OpenRAM-generated macro

The command prints each created file path, followed by a short "Next steps" block
(edit `config.yml`, replace `sram_1rw.v`, run `autombist generate`).

---

## smoke

Run built-in smoke checks exercising generation (and optionally simulation) across
all supported fault modes and algorithm families, to validate an autombist
installation.

### Syntax

```bash
autombist smoke [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--run-sim` / `--no-sim` | `--run-sim` | Run cocotb/iverilog simulation smoke check |
| `--keep-artifacts` | off | Keep generated smoke workspace |
| `--out PATH` | none (temp dir) | Optional workspace path for smoke artifacts |
| `--faultflow` / `--no-faultflow` | `--no-faultflow` | Also emit + verify a FaultFlow controller-grading bundle (emit-only; no Yosys/FaultFlow needed) |

If `--out` is not given, `smoke` uses a temporary directory that is deleted on exit
unless `--keep-artifacts` is set (in which case a temp directory is created but kept,
and its path is printed).

### Examples

```bash
autombist smoke
autombist smoke --no-sim
autombist smoke --keep-artifacts --out smoke_workspace
```

### Output

`smoke` exercises, in order, and prints a `[smoke] ... : PASS` (or `FAIL`, exiting
with code 1) line for each stage:

1. Clean generation, march-c
2. Clean generation, march-raw (checks `march_raw_top` appears in the wrapper)
3. Stuck-at fault generation, march-c (checks `sa0_faults.hex`/`sa1_faults.hex`,
   the saboteur wrapper, and the fault `Makefile` all exist)
4. Transition-up fault generation, march-raw (checks `tf_up_faults.hex` and
   `tf_up_mask` in the saboteur)
5. Transition-down fault generation, march-raw (checks `tf_down_faults.hex` and
   `tf_down_mask` in the saboteur)
6. OpenRAM config parse (loads and builds command args from the starter
   `openram.yml`, no actual OpenRAM invocation)
7. If `--run-sim` (default): small fault simulations (`faults=8`, `seed=42`) for
   stuck-at/march-c, transition-up/march-raw, and transition-down/march-raw,
   confirming each `simulate` run completes
8. If `--faultflow`: emits (but does not run) a FaultFlow controller-grading
   bundle against a fake repo stub, and checks `manifest.json`, `options.ofs`,
   and `run_faultflow.sh` all exist under `faultflow/`

At the end it prints the workspace path and `[smoke] All checks passed`.

---

## harden

Emit (and optionally run) a LibreLane RTL-to-GDS config for a design plus its
OpenRAM sky130 macros, with the proven macro-integration recipe baked in:
hard-IP signoff flags (`MAGIC_DRC_USE_GDS=false`, `RUN_KLAYOUT_XOR=false`,
`ERROR_ON_MAGIC_DRC=false`, `ERROR_ON_KLAYOUT_DRC=false`), placement + PDN
halos (15 µm), and the `PDN_MACRO_CONNECTIONS` net-vs-pin format
(`<instance> VPWR VGND vccd1 vssd1`). See
[`flow/multimem/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/multimem) for the design this was proven on.

The `ERROR_ON_*_DRC` flags are set automatically whenever the harden config
declares `macros:`. OpenRAM SRAM-macro bitcell/periphery cells use GDS
layer/datatype pairs (e.g. `CFOMDROP`, `CNTMADD`) that Magic/KLayout DRC
reports as "unknown layer/datatype in boundary" — a known OpenRAM/open_pdks
integration quirk internal to the macro's own geometry (see
[librelane/librelane#519](https://github.com/librelane/librelane/issues/519)),
not a defect in the generated design. `harden` makes these counts
non-fatal by config rather than leaving it to upstream LibreLane's own
defaults; LVS and antenna checks still gate normally.

### Syntax

```bash
autombist harden [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--config PATH` | `harden.yml` | Compact harden config (design + macros); see [`flow/multimem/harden.yml`](../../flow/multimem/harden.yml) |
| `--out PATH` | `librelane-config.json` | Where to write the generated LibreLane config |
| `--pdk-root PATH` | `~/.ciel` | ciel-managed PDK root (used with `--run`) |
| `--run` | off | Actually invoke LibreLane (needs nix + PDK). Default only writes the config. |
| `--librelane-ref REF` | `github:librelane/librelane/3.0.5` | Nix flake ref for LibreLane |

The config maps a `design_name`, `verilog_files`, `clock_port`/`clock_period`,
optional `die_area`, and a list of `macros` (each `{name, gds, lef, instance,
location}`) into a full LibreLane config. Point `gds`/`lef` at the
**units-normalized** LEF (run `fix-lef-units` first; the GDS needs no change).
An optional `synth_strategy` (`"AREA 0"` to `"AREA 3"`, `"DELAY 0"` to
`"DELAY 4"`) sets LibreLane's `SYNTH_STRATEGY`; without it LibreLane's default,
`AREA 0`, applies. On-chip column repair with column muxing needs
`"DELAY 1"` to meet a 20 ns clock at the slow corner
(`flow/newalgo/harden_mp_col.yml`).

An optional `design_repair` block tunes OpenROAD's slew and capacitance
repair; each key left out keeps LibreLane's default:

| Key | Sets | Meaning |
|---|---|---|
| `slew_margin_pct` | `DESIGN_REPAIR_MAX_SLEW_PCT`, `GRT_DESIGN_REPAIR_MAX_SLEW_PCT` | Repair to this many percent under the max transition (0-99; LibreLane: 20, 10 after routing) |
| `cap_margin_pct` | `DESIGN_REPAIR_MAX_CAP_PCT`, `GRT_DESIGN_REPAIR_MAX_CAP_PCT` | The same for max capacitance |
| `max_wire_length_um` | `DESIGN_REPAIR_MAX_WIRE_LENGTH`, `GRT_DESIGN_REPAIR_MAX_WIRE_LENGTH` | Buffer wires longer than this (0: no limit) |
| `after_global_route` | `RUN_POST_GRT_DESIGN_REPAIR` | A second repair pass on global-route parasitics (LibreLane: off) |
| `exclude_cells` | `EXTRA_EXCLUDED_CELLS` | Cells or wildcards kept out of synthesis and place-and-route |

The margins and wire length apply to both repair passes. The resizer repairs
on estimated wires, which come out lighter than routed ones, and on sky130
it buffers with the `clkdlybuf4s25_1` delay cell, which the PDK does not
exclude; `harden_mp_col.yml` uses `{slew_margin_pct: 50, cap_margin_pct: 30,
max_wire_length_um: 300, after_global_route: true, exclude_cells:
["sky130_fd_sc_hd__clkdlybuf4s*"]}`, which took it from 615 max-slew
violations to 5 (`flow/newalgo/README.md`).

`--run` checks for `nix` on `PATH` before invoking LibreLane (`nix run
<ref>`); if it's missing, `harden` prints an actionable error naming the
missing tool instead of a raw subprocess traceback.

`--librelane-ref` is pinned to a tagged release by default rather than
floating on LibreLane's `main` branch — an unpinned `nix run
github:librelane/librelane` resolves to whatever `main` happens to be at
invocation time, which is a real reproducibility risk for a physical-design
recipe. Every hardened design in this repo was verified against
`3.0.5` (commit `bf87321d`); override `--librelane-ref` to try a newer
release before bumping the pinned default. This was tested against sky130A
PDK commit `8afc8346a57fe1ab7934ba5a6056ea8b43078e71` (via ciel) — a
different PDK snapshot is a second, independent source of drift this flag
doesn't cover.

```bash
autombist harden --config flow/multimem/harden.yml            # emit config only
autombist harden --config flow/multimem/harden.yml --run      # emit + run LibreLane
```

## fix-lef-units

Normalize an OpenRAM LEF's `DATABASE MICRONS` declaration to the sky130A grid
(1000). OpenRAM declares 2000 dbu even though its coordinates — and the GDS — are
already on the 1 nm grid, which LibreLane's sky130A tech rejects/mis-scales. This
is a declaration-only fix (plus a defensive snap of any ≥4-decimal coordinate);
**the GDS is left untouched.**

```bash
autombist fix-lef-units macro.lef                  # overwrite in place
autombist fix-lef-units macro.lef --out fixed.lef  # write a copy
```

| Option | Default | Description |
|---|---|---|
| `LEF` (argument) | required | The LEF file to normalize |
| `--out PATH` | none (overwrite in place) | Write the fixed LEF here instead |
| `--target-dbu INTEGER` | `1000` | The `DATABASE MICRONS` value to declare |

## macro-signoff

Run magic DRC + netgen LVS on generated OpenRAM macros — the macro-internal
signoff owed when a macro was compiled with `-n` (no inline DRC/LVS). Wraps
[`flow/multimem/signoff/run_macro_signoff.sh`](../../flow/multimem/signoff/run_macro_signoff.sh);
requires `magic`/`netgen` on `PATH` and the sky130 PDK.

Before running (but not with `--show-command`), it checks for `bash` on
`PATH` — the script itself is a bash script. If `bash` is missing, it prints
an actionable message (on Windows, use WSL/Git Bash, or pass
`--show-command` to inspect the command without running it) instead of a
raw traceback.

```bash
autombist macro-signoff                          # the multimem macro set
autombist macro-signoff sky130_sram_32b256w      # a specific macro dir
autombist macro-signoff --show-command           # print, don't run
```

| Option | Default | Description |
|---|---|---|
| `MACROS...` (arguments) | every macro in the multimem set | Macro directory names to check |
| `--script PATH` | `flow/multimem/signoff/run_macro_signoff.sh` | The signoff script to run |
| `--show-command` | off | Print the command instead of running it |

Its result is indicative only: it extracts the GDS with the standard sky130
magic setup rather than OpenRAM's own, which reports about a million spurious
DRC violations and a spurious LVS mismatch even on a macro OpenRAM's own check
passes. For a signoff answer, run `ram-synth` with `run_drc_lvs: true`; see
`run_macro_signoff.sh`'s header for the measured results.

## doctor

Report which external tools autombist can find on this system — a quick,
purely diagnostic health check to run before `simulate`/`run`/`harden`/
`macro-signoff`/`grade-controller` for the first time.

`doctor` takes no options besides `--help`. It checks `make`, `iverilog`,
cocotb (an import probe, not `PATH`), `verilator`, `yosys`, `nix`, `bash`,
`magic`, `netgen` (via `shutil.which`), tkinter/Tcl and warptap (import probes;
warptap is shown with its version, and as WARN when it is older than the
0.0.4 `--emit-stil` needs) and the
`FAULTFLOW_HOME` env var, then prints a capability table with each tool's
OK/MISSING/WARN status, which command(s) it unblocks, and where it was found (or
"not found on PATH").
Renders as a `rich` table on an interactive terminal (unless `NO_COLOR` is
set), falling back to plain fixed-width text otherwise. Purely diagnostic —
it never affects any other command's behavior and always exits 0.

```bash
autombist doctor
NO_COLOR=1 autombist doctor   # force the plain-text fallback
```

## shell

Launch an interactive Tcl shell — an EDA-native alternative to the Typer
CLI, for users who live in OpenROAD/OpenSTA/magic-style Tcl consoles. Every
registered command is a thin adapter over the exact same core function the
corresponding Typer CLI command calls (`generate_from_config`,
`run_simulation`, `build_librelane_config`, etc.), so behavior is inherited
from the CLI, not duplicated. Ten commands are registered: `generate`,
`simulate`, `run`, `test`, `harden`, `fix_lef_units`, `macro_signoff`,
`grade_controller`, `ram_synth`, `doctor` — same options and defaults as their
CLI counterparts (`-config` reads `./config.yml` when left out), but EDA
`-flag value` syntax instead of `--flag value`, except `--json` (`run`,
`simulate`, `test`): a shell command returns its result as a Tcl value instead.
`tests/software/test_cli_reference.py` checks both. `help` lists the commands.

At the interactive prompt a command can span lines: a `proc`, `if` or
`foreach` with an open brace keeps reading until it is complete, as `tclsh`
does. Ctrl-C drops a half-typed command.

### Syntax

```bash
autombist shell                    # interactive REPL
autombist shell --file script.tcl  # batch mode
```

| Option | Default | Description |
|---|---|---|
| `-f, --file PATH` | none | Run a `.tcl` script (batch mode) instead of an interactive REPL |

Without `--file`, `shell` reads a script from stdin when stdin isn't a
terminal (piping/redirecting a script in), otherwise it starts an
interactive REPL.

Requires `tkinter` (the standard library's only Tcl binding) — already
included in this repo's Nix flake; on Debian/Ubuntu install it separately
with `apt install python3-tk`. If tkinter/Tcl isn't available, `shell` alone
reports an actionable error and exits 1 — every other `autombist` command is
unaffected.

Commands return Tcl-usable values (e.g. `simulate` returns the coverage
percent as a string), so sessions script naturally, and failures raise real
Tcl errors catchable with Tcl's own `catch`:

```tcl
set cov [simulate -out out]
if {$cov < 90} { error "coverage too low" }
```

**Windows path quoting gotcha.** Tcl's `"..."` double-quotes apply backslash
substitution, so a path typed as `"C:\Users\me\config.yml"` silently loses
its backslashes. Use `{...}` brace-quoting instead, which is fully literal:

```text
generate -config {C:\Users\me\config.yml} -out out
```

A typo'd or missing required flag produces a clean error naming the flag you
actually typed, with a did-you-mean suggestion when one is close to a real
flag, rather than a raw Python traceback or a wrong-flag blame.

### Examples

```bash
autombist shell
autombist shell --file session.tcl
printf 'puts [generate -config config.yml -out out]\n' | autombist shell
```

---

## JSON report schema (`reports/latest.json` / `reports/results.json`)

Both `simulate` and `run` write the same structured report via
`build_simulation_report()` / `write_simulation_report()`
(`src/autombist/reporting.py`). Top-level keys:

| Key | Type | Description |
|---|---|---|
| `schema_version` | string | Currently `"1.2.0"` |
| `generated_at` | string | UTC ISO-8601 timestamp |
| `tool_version` | string | autombist package version |
| `status` | string | `"pass"` or `"fail"` (derived from `returncode`) |
| `returncode` | int | Simulator process return code |
| `runtime_seconds` | float | Wall-clock runtime of the simulation invocation |
| `command` | list[string] | The exact command line that was executed |
| `cwd` | string | Working directory the command ran in |
| `log_path` | string | Path to `simulate.log` |
| `report_path` | string | Path to this report (`reports/latest.json`) |
| `results_path` | string | Path to `reports/results.json` |
| `config` | object | `memory_name`, `wrapper_module_name`, `addr_width`, `data_width`, `we_active_low` |
| `simulation` | object | `use_saboteur`, `faults_requested`, `fault_seed`, `fault_type`, `pulse_width_ns`, `algo` |
| `fault_metrics` | object | `detected_faults`, `total_fault_sites`, `coverage_percent`, `injected_faults` (parsed from simulator stdout/stderr) |
| `transition_metrics` | object | Only present when `fault_type` is `transition-up`/`transition-down`: `model`, `algo`, `direction`, `blocked_write_cycles`, `read_verifications`, `detected_bit_events`, `resolved_before_read_bits`, `pending_overwrites`, `unverified_pending_writes`, `max_pending_depth`, `top_blocked_addresses`, `top_detected_addresses` |
| `fault_details` | list[object] | Per-fault-site records parsed from `FAULT_SITE {json}` lines in simulator output (sparse; empty list if the simulator emitted none) |
| `fail_bitmap` | list[object] | **Opt-in, present only after a functional fail scan** (`run_simulation(fail_scan=True)`): the observation-derived set of failing cells, each `{"addr": int, "bit": int}`, parsed from `FAIL_CELL {json}` lines. Reports every cell that read wrong through the functional port, independent of any injected fault list — the input a redundancy-analysis (BIRA) step consumes. Absent (not `[]`) on ordinary runs, so those reports stay byte-identical. |
| `fail_scan_unknown_addrs` | list[int] | **Opt-in, present with `fail_bitmap`**: the addresses whose read-back during the fail scan was X/Z, so their cells were not observed. |
| `march_fail_bitmap` | list[object] | **Opt-in, present only when the march's own fail log completed** (`run_simulation(march_log=True)`): the cells the BIST algorithm's own compares failed, as opposed to the functional scan's. |
| `march_log` | object | **Opt-in, present with `march_fail_bitmap`**: the march fail log's summary. |
| `self_repair` | object | **Present only when the run printed a self-repair result**: the on-chip self-repair outcome the testbench parsed. |
| `junit` | object | Parsed JUnit XML: `path`, `exists`, `summary` (`tests`/`failures`/`errors`/`skipped`/`time_seconds`), `tests` (list), `system_out` (list) |
| `summary` | string | Rendered human-readable multi-line summary (same text printed to the terminal) |
| `controller_grading` | object | Only present after `grade-controller`/`run --faultflow` merges it in: FaultFlow's `detected`, `denominator`, `coverage_percent` (test coverage), `fault_coverage_percent`, `redundant`, `blackbox_unresolved` (testable only through the memory, counted against coverage), `blackbox_instances`, `blackbox_output_values`, and paths to FaultFlow's `coverage_json`/`coverage_rpt` |

`reports/report.txt` is a plain-text rendering of the same report (`render_text_report()`),
intended for humans rather than tooling.
