# CLI reference

Every `autombist` command and option. This page is a reference: each section
links to the guide page that explains the concepts.

```bash
autombist --help
autombist --version
autombist COMMAND --help
```

Top-level options go before the command name (`autombist -v run ...`, not
`autombist run -v ...`):

| Option | Meaning |
|---|---|
| `--version` | Print the installed version and exit |
| `-v`, `--verbose` | Verbose output for whichever command runs; ORed with that command's own `--verbose` |
| `-q`, `--quiet` | Suppress routine status lines; results and errors still print. Cannot be combined with `-v` (exit 1) |

The commands, by task. The main flow (see {doc}`spec-flow`):

- [`init`](#init): write a starter project, or with `--memory` an MBIST spec (`mbist.yml`) from your memories' Verilog models.
- [`generate`](#generate) `mbist.yml`: every controller in the spec, the MBIST top and `jtag.yml`.
- [`add_jtag`](#add_jtag) `jtag.yml`: JTAG or IJTAG access and everything a tester needs.
- [`patterns`](#patterns) `test.yml`: after tape-out, new tester patterns for the recorded chip.
- [`first-fail`](#first-fail): where a memory failed, from what a JTAG player printed.
- [`convert`](#convert): an old one-memory config as a spec.

Simulation and grading:

- [`simulate`](#simulate): run the cocotb/Icarus simulation of one generated controller and write the JSON report. See {doc}`reports`.
- [`run`](#run): `generate` followed by `simulate` for every controller in the spec.
- [`grade-controller`](#grade-controller): grade the MBIST controller logic with FaultFlow scan ATPG, memory blackboxed.

Redundancy and yield (see {doc}`redundancy` and {doc}`yield-analysis`):

- [`yield-sim`](#yield-sim): repair-rate sweep on fail bitmaps alone, no RTL.
- [`yield-sweep`](#yield-sweep): repair-rate sweep by fault injection on one controller's RTL.
- [`yield-multiplier`](#yield-multiplier): yield with redundancy from a sweep's repair curve.

Fault-model research (documented in {doc}`algo-shell-guide`):

- `test`: run a fault-primitive campaign for an algorithm or a controller FSM.
- `algo`: the interactive algorithm research shell.
- [`safety-report`](#safety-report): coverage per fault class from a `test` campaign. See {doc}`safety-report`.

Memory macros and physical design (see {doc}`librelane`):

- [`ram-synth`](#ram-synth): build an SRAM macro with OpenRAM from a YAML config.
- [`harden`](#harden): emit, and optionally run, a LibreLane config for a design with OpenRAM macros.
- [`fix-lef-units`](#fix-lef-units): set an OpenRAM LEF's `DATABASE MICRONS` to the sky130A grid.
- [`macro-signoff`](#macro-signoff): magic DRC and netgen LVS on OpenRAM macros (indicative only).

Project and environment:

- [`smoke`](#smoke): check an installation end to end.
- [`doctor`](#doctor): list the external tools autoMBIST can find.
- [`shell`](#shell): the Tcl shell, with the main commands as Tcl commands.

`generate` needs Yosys (it reads the memory models and the generated wrappers' ports). `simulate`, `run`, the
yield sweeps on RTL and `grade-controller --run` need Icarus Verilog and cocotb
(and Yosys and FaultFlow for grading), on Linux, WSL or macOS through the Nix
dev shell. See {doc}`installation`.

## generate

Generate every MBIST controller a spec describes, one MBIST top around them,
and the files the JTAG step reads.

```bash
autombist generate SPEC [OPTIONS]
```

`SPEC` is the `mbist.yml` you wrote (see {doc}`spec-flow` and `init`). Under
`--out` it writes:

- `controllers/<controller>/<memory>/`: the controller's wrapper, its algorithm
  and repair RTL, a blackbox stub of the memory, the `config.yml` snapshot,
  `manifest.json` (the synthesis plan external tools such as FaultFlow read, see
  {doc}`reports`) and a self-checking testbench in `tb/`.
- `<name>.v`: the MBIST top, one instance per controller. `clk` and `rst_n` are
  shared; a controller's test pins are `<controller>_<pin>` (`mbist1_bist_start`)
  and a memory's functional pins `<memory>_<pin>` (`ram0_addr`).
- `jtag.yml`: the proposed JTAG access, one branch per controller, to
  review before `add_jtag`. An existing `jtag.yml` is never overwritten.
- `<name>.sdc`: the clocks as [timing constraints](spec-flow.md#timing-constraints),
  when `clocks:` gives each one's period.
- `build.json`: the record of what was built, which `add_jtag` reads.
- `report.txt`: which memory each controller tests and with which test, and
  each programmable controller's area next to the fixed controller's.
- With `--test`: `faults/<controller>/<memory>/`, each controller again with a
  fault-injection saboteur in place of the memory, fault masks and a
  `Makefile`. Run one with `autombist simulate --out <out>/faults/<controller>`.

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `out` | Output directory |
| `--test` / `--no-test` | `--no-test` | Also build every controller for fault-injection simulation |
| `-r`, `--faults INTEGER` | `50` | Number of random faults to inject (with `--test`) |
| `--seed INTEGER` | none | Seed for the random fault list |
| `--fault-type TEXT` | `stuck-at` | `stuck-at`, `transition-up`, `transition-down`, or `port-coupling` (`march-1r1w` only; `march-2rw` takes stuck-at and transition only) |
| `--pulse-width-ns INTEGER` | `2` | Transition-fault pulse width, in clock cycles |

Each controller's test is set in the spec (`test:`): `march-c`, `march-raw`,
`march-1r1w`, `march-2rw`, `march-x`, `mats-plus`, `checkerboard`, `march-ss`
or `march-c-plus`.

```bash
autombist generate mbist.yml
autombist generate mbist.yml --out build
autombist generate mbist.yml --test --faults 100 --seed 42
```

`bash <out>/controllers/<controller>/<memory>/tb/run_tb.sh` runs a controller's
self-checking testbench with Icarus Verilog; pass your macro's own simulation
model as arguments to replace the generated behavioral model. See
{doc}`quickstart`.

## simulate

Run the cocotb + Icarus Verilog simulation of a generated directory.

```bash
autombist simulate [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `out` | A controller's directory, `<out>/controllers/<controller>` (or `<out>/faults/<controller>` for a `--test` build), or the module directory inside it. After `generate`, always give it: the default `out` is not a controller's directory |
| `--verbose` | off | Print the full simulator output |
| `--min-coverage FLOAT` | none | Exit 1 if array fault coverage is below this percent. For a `--test` build: a clean build reports no coverage and exits 1 |
| `--json` | off | Print the report as one JSON document on stdout; status and `--verbose` output go to stderr |
| `--model PATH` | `./<memory_name>.v` if present, else `tb/<memory_name>_model.v` | The memory's simulation model; repeat for a model in several files |

A directory generated with `--test` runs the fault simulation; otherwise the
clean simulation runs. The summary's first line names the memory model used.
Writes `simulate.log`, `reports/latest.json`, `reports/results.json` and
`reports/report.txt` in the module directory (see {doc}`reports`). Exits 1 if
the simulation fails or coverage is below `--min-coverage`.

```bash
autombist simulate --out out/controllers/mbist1
autombist simulate --out out/faults/mbist1
autombist simulate --out out/controllers/mbist1 --model path/to/sram_1rw.v --json | jq .fault_metrics
```

## run

`generate` followed by `simulate` for every controller in the spec, and
optionally controller grading.

```bash
autombist run SPEC [OPTIONS]
```

Each controller is simulated with its memories' models from the spec
(`model:`); a memory with no model uses the behavioral model `generate` writes.
With `--test`, the fault-injection builds are simulated instead of the clean
ones.

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `out` | Output directory |
| `--test` / `--no-test` | `--no-test` | Generate and run fault injection |
| `-r`, `--faults INTEGER` | `50` | Number of faults to inject |
| `--seed INTEGER` | none | Seed for the random fault list |
| `--fault-type TEXT` | `stuck-at` | As for `generate` |
| `--pulse-width-ns INTEGER` | `2` | Transition-fault pulse width, in clock cycles |
| `--controller TEXT` | every controller | Simulate only this controller; repeatable |
| `--verbose` | off | Print the full simulator output |
| `--faultflow` / `--no-faultflow` | `--no-faultflow` | After simulation, grade each controller with FaultFlow (threshold 90, 20 rounds) |
| `--faultflow-repo PATH` | `$FAULTFLOW_HOME` | FaultFlow checkout |
| `--cell-lib TEXT` | `sky130` | FaultFlow cell library: `sky130` or `osu035` |
| `--scan-chains INTEGER` | `1` | Scan chains for controller grading |
| `--min-coverage FLOAT` | none | Exit 1 if any controller's array fault coverage is below this percent |
| `--json` | off | Print every controller's report as one JSON object on stdout, keyed by controller |

With `--json --faultflow`, the reports are those from before grading, so they
have no `controller_grading` block; read each controller's
`reports/latest.json` afterwards for it.

```bash
autombist run mbist.yml
autombist run mbist.yml --test --faults 200 --seed 999
autombist run mbist.yml --controller mbist1 --json | jq .mbist1.fault_metrics
```

## grade-controller

Grade the MBIST controller logic (not the array) with FaultFlow scan stuck-at
ATPG, with the memory blackboxed.

```bash
autombist grade-controller [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `out` | A controller's directory, as for [`simulate`](#simulate). After `generate`, always give it |
| `--faultflow-repo PATH` | `$FAULTFLOW_HOME` | FaultFlow checkout |
| `--cell-lib TEXT` | `sky130` | `sky130` or `osu035` |
| `--scan-chains INTEGER` | `1` | Number of scan chains |
| `--threshold FLOAT` | `90.0` | Target coverage percent for ATPG |
| `--max-rounds INTEGER` | `20` | Maximum progressive ATPG rounds |
| `--run` / `--no-run` | `--run` | Run the bundle (needs Yosys and FaultFlow); `--no-run` only writes it. Both need the FaultFlow checkout |

Writes a re-runnable bundle to `<module>/faultflow/` (`manifest.json`,
`options.ofs`, `run_faultflow.sh`). FaultFlow synthesizes each test instrument
on its own with the memory as a blackbox, inserts scan and runs ATPG; faults
testable only through the memory are reported as blackbox-unresolved and count
against coverage. The result is merged into `reports/latest.json` as
`controller_grading` and into `report.txt`. A `--test` build is graded as its
clean wrapper, regenerated into `faultflow/clean/`. Linux or WSL only.

```bash
autombist grade-controller --out out/controllers/mbist1 --faultflow-repo ~/faultflow
autombist grade-controller --out out/controllers/mbist1 --faultflow-repo ~/faultflow --no-run
```

## yield-sim

Repair-rate sweep on fail bitmaps: each trial draws k defects and the exact
repair solver checks whether the spares cover them. No RTL. See
{doc}`yield-analysis`.

```bash
autombist yield-sim --array ROWSxCOLS --spare-rows N --faults K [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--array ROWSxCOLS` | required | Base array per bank, in cells |
| `--banks INTEGER` | `1` | Banks side by side, each with its own spares; a memory is repaired only if every bank is |
| `--spare-rows INTEGER` | required | Spare rows per bank |
| `--spare-cols INTEGER` | `0` | Spare columns per bank |
| `--words-per-row INTEGER` | `1` | The macro's column mux: defects land on physical cells, a spare row replaces a physical row, a spare column one physical column |
| `--expose-spares` | off | Defects can also land in the spares |
| `--min-spares` | off | Also find each repaired trial's minimum spare count (slower) |
| `--classes` | off | Classify each fail bitmap into shapes and report the classes |
| `--defects TEXT` | `singles` | `singles`, `ohler-d1`, `ohler-d2`, `ohler-d3`, `itc2020-1020`, `itc2020-1050`, `itc2020-3020`, `itc2020-3050` |
| `--itc-reading TEXT` | `each-memory` | How an `itc2020` preset is read: `each-memory`, `each-bank`, `total-memory`, `total-bank` |
| `--faults TEXT` | required | Defect count k; repeatable, and a value may be a range (`1..15`). For `itc2020` presets k is faulty cells per bank |
| `--trials INTEGER` | `1000` | Trials per defect count |
| `--seed INTEGER` | `0` | Base seed |
| `--trial-detail TEXT` | `failures` | Per-trial records kept: `none`, `failures`, `all` |
| `--confidence FLOAT` | `0.95` | Confidence of each point's Wilson interval |
| `--out PATH` | `out` | Directory for `yield_sim.json` |
| `--json` | off | Print the report as JSON |

```bash
autombist yield-sim --array 1024x1024 --spare-rows 5 --spare-cols 5 --defects ohler-d2 --faults 1..15
autombist yield-sim --array 64x128 --words-per-row 4 --spare-rows 1 --defects ohler-d2 --faults 1..4
```

## yield-sweep

Repair-rate sweep by fault injection on one controller's RTL. Each trial is a
simulation. See {doc}`yield-analysis`.

```bash
autombist yield-sweep SPEC --spare-rows N --faults K [OPTIONS]
```

The sweep uses one controller's memory and test from the spec. Its `repair:`
block is not used: the spare budget is `--spare-rows`/`--spare-cols`. A
controller that tests several memories is refused. Several trials run at once
(`AUTOMBIST_SWEEP_WORKERS` sets how many), which does not change the report.

| Option | Default | Meaning |
|---|---|---|
| `--controller TEXT` | the spec's only controller | The controller to sweep; needed when the spec has several |
| `--out PATH` | `out` | Directory for the build and `yield_sweep.json` |
| `--faults TEXT` | required | Fault count; repeatable, ranges allowed (`1..8`) |
| `--trials INTEGER` | `10` | Trials per fault count |
| `--spare-rows INTEGER` | required | Spare-row budget |
| `--spare-cols INTEGER` | `0` | Spare-column budget |
| `--algo TEXT` | the controller's test | Algorithm compiled into the wrapper |
| `--observe TEXT` | `functional` | `functional` (read every word back) or `march` (the algorithm's own fail log) |
| `--fault-type TEXT` | `stuck-at` | `stuck-at`; `transition-up`/`transition-down` with `--observe march` |
| `--defects TEXT` | none | Inject k defects from a `yield-sim` preset instead of k random cells |
| `--trial-detail TEXT` | `all` | Per-trial records kept: `all`, `failures`, `none` |
| `--self-repair` | off | Run the chip's on-chip self-repair each trial and compare it with the exact solver |
| `--expose-spares` | off | With `--self-repair`: defects can land in the spares |
| `--diagnosis-entries INTEGER` | `0` | With `--self-repair`: also build the diagnosis log with this many entries |
| `--spare-retry` | off | With `--self-repair`: build with `redundancy.onchip_spare_retry` |
| `--analyzer TEXT` | `greedy` | With `--self-repair` and spare columns: `greedy` or `deferred` |
| `--words-per-row INTEGER` | `1` | The macro's column mux, as for `yield-sim`; `--self-repair` builds with `redundancy.words_per_row` |
| `--seed INTEGER` | `0` | Base seed |
| `--json` | off | Print the report as JSON |

```bash
autombist yield-sweep mbist.yml --faults 1..8 --trials 20 --spare-rows 2
autombist yield-sweep mbist.yml --controller mbist1 --faults 1..6 --spare-rows 2 --spare-cols 1 --self-repair --expose-spares --defects ohler-d2
```

## yield-multiplier

Yield with redundancy, Y_red = sum over k of P(k) R(k), and the yield
multiplier M = Y_red / Y0, from a sweep's repair curve, for assumed defect
distributions. See {doc}`yield-analysis`.

```bash
autombist yield-multiplier --report PATH [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--report PATH` | required | `yield_sweep.json` or `yield_sim.json`, with every fault count from 1 to its largest |
| `--y0 TEXT` | `0.9,0.7,0.5,0.3,0.1` | Assumed yield without redundancy; repeatable or comma-separated |
| `--lam TEXT` | none | Assumed mean defect count instead of `--y0`; `itc2020` is 2.006 |
| `--alpha TEXT` | `poisson,2,0.5` | Clustering: `poisson`, a positive number, or `itc2020` (0.6212) |
| `--area-ratio FLOAT` | the report's, else 1.0 | Physical over base array area, when defects reached the spares |
| `--confidence FLOAT` | `0.95` | Confidence of the band on M |
| `--out PATH` | `out` | Directory for `yield_multiplier.json` |
| `--json` | off | Print the report as JSON |

```bash
autombist yield-multiplier --report out/yield_sweep.json
autombist yield-multiplier --report out/yield_sim.json --lam itc2020 --alpha itc2020
```

## safety-report

Coverage per fault class from a `test` campaign, with a diagnostic-coverage
figure when failure rates are given. See {doc}`safety-report`.

```bash
autombist safety-report --campaign PATH [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--campaign PATH` | required | Campaign report from `autombist test --report x.json --fmt json` |
| `--failure-rates PATH` | none | YAML or JSON map of fault class to failure rate; without it there is no DC figure |
| `--out PATH` | `safety` | Directory for `safety_report.json` and `safety_report.md` |

```bash
autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --report campaign.json --fmt json
autombist safety-report --campaign campaign.json --failure-rates rates.yml
```

## convert

Convert an old one-controller config, or a `config.yml` snapshot `generate`
wrote, to an MBIST spec. The controller it describes is the same hardware:
generated from the spec, its wrapper equals the old one except for the module
name, which becomes `<name>_mbist`. The memory's pins are written out, since an
old config names no model.

```bash
autombist convert CONFIG [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--algo TEXT` | the snapshot's own, else `march-c` | The controller's test |
| `--out PATH` | `mbist.yml` | The spec to write |
| `--name TEXT` | `mbist_top` | The MBIST top's module name |
| `--force` | off | Overwrite an existing spec |

```bash
autombist convert config.yml --algo march-ss
autombist generate mbist.yml
```

## add_jtag

Insert an IEEE 1149.1 TAP into the MBIST top that `generate mbist.yml` wrote (or into
your own design, see `top` below), in front of the controllers' test pins. `jtag.yml`
describes it: plain JTAG data registers or an IEEE 1687 (IJTAG) network, with one branch
per `network` entry. Writes, under `--out`: the inserted netlist, BSDL, the run
procedure as vectors, a self-checking JTAG testbench with `run_tb_jtag.sh`, STIL, and
[SVF](test-access.md#svf-run-it-on-a-board); with `access: ijtag` also the ICL and PDL;
and, when the spec gives each clock a period, the [timing
constraints](spec-flow.md#timing-constraints). Also writes `chip.json`, the record of
what was built (keep it with the tape-out data), and, next to `build.json`, a `test.yml`
that `patterns` reads. An existing `test.yml` is never overwritten.

```bash
autombist add_jtag JTAG_YML [--out PATH]
```

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `jtag/` next to `build.json` | Output directory |

`jtag.yml` keys: `build` (the `build.json` it was written for), `network`
(a list of `branch:` entries, each with an optional `controllers:` list; every
controller in exactly one branch), and optionally `access` (`jtag`: plain JTAG, an
instruction per data register, no ICL or PDL; or `ijtag`: two levels of SIBs, with
both. `generate` writes `jtag`; without the key it is `ijtag`; see
[Plain JTAG or IJTAG](test-access.md#plain-jtag-or-ijtag)),
`idcode` (a 32-bit value, or `off` for no IDCODE register),
`tck_max_freq_mhz` (default 10), `clk_period_ns` (`clk`'s period in the STIL and the SVF,
default 100, or the one in the spec's `clocks:`) and `access_instruction`
(`ijtag-access` or `extest`; `access: ijtag` only).

To insert into your own design instead of the generated MBIST top, for
example your chip top or a synthesized netlist, give `top` (its module name)
and `sources` (every file it needs, including the memories' blackbox stubs
from `controllers/`). That top must have these ports, with the MBIST top's names:
the test pins (`mbist1_bist_start`, ...), `clk`, `rst_n` and each clock from
`clocks:`. See [test access](test-access.md#the-network) for a synthesized netlist.

```bash
autombist generate mbist.yml
autombist add_jtag out/jtag.yml
bash out/jtag/run_tb_jtag.sh macros/sram_32x256.v macros/rf_2p.v
```

## patterns

Make tester patterns for a recorded chip from `test.yml`: which test each
controller runs and in which `schedule` group. Controllers with the same
number run together; lower numbers run first. A programmable controller can
run any test that fits it, with an optional `background` and `pause_cycles`;
any other controller runs only its built-in test (`default`).

`patterns` rebuilds the JTAG network from the saved build and refuses if the
netlist, ICL or BSDL differ from what `chip.json` recorded. It then writes the
PDL, vectors, JTAG testbench, STIL and SVF.

When a programmable controller loads a test, a `background` or `pause_cycles` on a chip
with an APB block, it also writes the C header `<name>_programs.h` for the CPU
({doc}`apb-access`). Otherwise it deletes one left by an earlier run.
The hardware never changes.

```bash
autombist patterns TEST_YML [--out PATH]
```

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `patterns/<file name>/` next to `test.yml` | Output directory |

```yaml
chip: jtag/chip.json
controllers:
  mbist1: { test: march-ss, schedule: 0 }
  mbist2: { test: default, schedule: 1 }
```

## first-fail

Say which memory failed, at which address and in which bits, from what a JTAG player printed
when it played the SVF. For a controller with `first_fail: true`, where the player stops at
the check of its register ({doc}`test-access`).

```bash
autombist first-fail SVF --line N --read VALUE
```

| Option | Default | Meaning |
|---|---|---|
| `--line N` | required | The line of the failed check, as the player gives it |
| `--read VALUE` | required | The value it read there, in hex |

It refuses a line that is not such a check, and a value too wide for it.

## ram-synth

Build an SRAM macro with OpenRAM from a YAML config.

```bash
autombist ram-synth [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--config PATH` | `openram.yml` | OpenRAM synthesis config |
| `--show-command` | off | Print the OpenRAM command before running it |

The config sets `tech`, `word_size`, `num_words`, the port counts
(`num_rw_ports`, `num_r_ports`, `num_w_ports`), `write_size`,
`num_spare_rows`, `num_spare_cols`, `output_root`/`output_name`, and
`run_drc_lvs`. After the build it prints the macro's words per row, which goes
into `redundancy.words_per_row`. With `run_drc_lvs: true`, it exits 1 unless
OpenRAM's log shows 0 DRC errors and an LVS match. Run it inside OpenRAM's own
`nix develop` shell. See {doc}`librelane` (macro signoff).

```bash
autombist ram-synth --config openram.yml --show-command
```

## init

Write a starter project: `mbist.yml`, `openram.yml`, a `Makefile` and a sample
memory model `sram_1rw.v`. With `--memory`, write only `mbist.yml`
for your own memories: one memory and one controller per model, the size and
pins read from the model with yosys, and every value the model can't give
(a write-enable polarity the pin name doesn't say, a pin with no MBIST role)
written in and marked `CHECK`. For a write mask it writes a comment that names the
pin the MBIST top gets, and the `tie:` line for a design that only writes whole words.

```bash
autombist init [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--out PATH` | `.` | Directory for the starter files |
| `--force` | off | Overwrite existing files; without it an existing file is an error |
| `--memory PATH` | none | A memory's Verilog model (repeatable). Writes only `mbist.yml` |
| `--name NAME` | `mbist_top` | With `--memory`: the MBIST top's module name |

```bash
autombist init --out my_project
autombist init --memory macros/sky130_sram_32b256w.v --memory macros/sky130_sram_8b1024w.v
```

## smoke

Check an installation: generation for each fault mode and several algorithms,
the OpenRAM config parser and, by default, short fault simulations. Prints one
`PASS`/`FAIL` line per stage and exits 1 on a failure.

```bash
autombist smoke [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--run-sim` / `--no-sim` | `--run-sim` | Run the cocotb/Icarus simulation checks |
| `--keep-artifacts` | off | Keep the workspace |
| `--out PATH` | a temporary directory | Workspace path |
| `--faultflow` / `--no-faultflow` | `--no-faultflow` | Also write and check a FaultFlow grading bundle (no Yosys or FaultFlow needed) |

```bash
autombist smoke --no-sim
```

## harden

Write a LibreLane config for a design with OpenRAM macros, and optionally run
LibreLane. The config file format and what the generated config sets are in
{doc}`librelane`.

```bash
autombist harden [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--config PATH` | `harden.yml` | Harden config (design and macros) |
| `--out PATH` | `librelane-config.json` | Where to write the LibreLane config |
| `--pdk-root PATH` | `~/.ciel` | ciel PDK root, used with `--run` |
| `--run` | off | Run LibreLane through `nix run` after writing the config |
| `--librelane-ref TEXT` | `github:librelane/librelane/3.0.5` | Nix flake reference for LibreLane |

```bash
autombist harden --config flow/multimem/harden.yml
autombist harden --config flow/newalgo/harden_mp_col.yml --run
```

## fix-lef-units

Set an OpenRAM LEF's `DATABASE MICRONS` to 1000, the sky130A grid, and round
coordinates finer than that grid to it. The GDS is not changed. See {doc}`librelane`.

```bash
autombist fix-lef-units LEF [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `LEF` (argument) | required | The LEF file |
| `--out PATH` | the input file | Write the result here instead of in place |
| `--target-dbu INTEGER` | `1000` | `DATABASE MICRONS` value to write |

```bash
autombist fix-lef-units macro.lef --out macro_1000.lef
```

## macro-signoff

Run magic DRC and netgen LVS on OpenRAM macros' GDS with the standard sky130
setup. The result is indicative only; the macro signoff is `ram-synth` with
`run_drc_lvs: true`. See {doc}`librelane`.

```bash
autombist macro-signoff [MACROS]... [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `MACROS` (arguments) | every macro of the `flow/multimem` set | Macro directory names to check |
| `--script PATH` | `flow/multimem/signoff/run_macro_signoff.sh` in a checkout | The signoff script |
| `--show-command` | off | Print the command instead of running it |

Needs `bash`, `magic`, `netgen` and the sky130 PDK. An installed package has no
`flow/` directory, so outside a checkout pass `--script`.

```bash
autombist macro-signoff sky130_sram_32b256w --show-command
```

## doctor

List the external tools autoMBIST uses and whether each is found: make,
iverilog, cocotb, verilator, yosys, nix, bash, magic, netgen, tkinter/Tcl,
warptap (with its version; WARN below 0.0.9) and `FAULTFLOW_HOME`. Each row
names the commands the tool is needed for. Takes no options and always exits 0.

```bash
autombist doctor
```

## shell

Start the Tcl shell. Sixteen commands are registered: `generate`, `simulate`,
`run`, `add_jtag`, `patterns`, `first_fail`, `test`, `harden`, `fix_lef_units`,
`macro_signoff`, `grade_controller`, `ram_synth`, `yield_sim`, `yield_sweep`,
`yield_multiplier` and `doctor`. They take the CLI
commands' long options, written `-flag value`, with the same defaults. There are no
short forms, `-model` and `-controller` can be given once, and there is no `-json`: a
command returns its result as a Tcl value. A command's file argument comes first
(`generate mbist.yml -out out`). `help` lists the commands.

```bash
autombist shell [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `-f`, `--file PATH` | none | Run a `.tcl` script instead of the interactive prompt |

Without `--file`, a script piped on stdin is run; otherwise the interactive
prompt starts. Needs tkinter (included in the Nix shell; `apt install
python3-tk` elsewhere). Errors are Tcl errors, catchable with `catch`. Quote
Windows paths with braces, `{C:\Users\me\mbist.yml}`, since double quotes
apply backslash substitution.

```tcl
generate mbist.yml -test
set cov [simulate -out out/faults/mbist1]
if {$cov < 90} { error "coverage too low" }
```

Only a `-test` build reports coverage. For a clean build `simulate` returns an empty
string.

The yield commands return the path of the report they write. `-faults`, `-y0`, `-lam`
and `-alpha` may be repeated or take a Tcl list:

```tcl
set sweep [yield_sweep mbist.yml -spare-rows 2 -faults {1..4 5} -trials 20]
yield_multiplier -report $sweep -y0 {0.9 0.5}
```

```bash
autombist shell --file session.tcl
```
