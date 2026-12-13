# Example: a self-repairing three-memory subsystem

This tutorial builds the design in
[`flow/multimem/mbist/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/multimem/mbist):
three OpenRAM sky130 SRAM macros on one bus, each inside an autoMBIST wrapper
with a march-C BIST and on-chip self-repair. It goes from the three configs to
the files a physical-design team needs to harden the subsystem.

You will:

1. write one config per memory;
2. generate the three wrappers;
3. simulate each wrapper against its macro's simulation model;
4. check that self-repair repairs an injected defect;
5. simulate the assembled subsystem;
6. optionally add JTAG/IJTAG test access;
7. prepare the macros and the LibreLane configuration for hardening.

Steps 1 to 6 need only the dev shell from {doc}`installation`. Step 7 needs
OpenRAM, LibreLane and the sky130 PDK.

## The design

| Slot | Macro | Words x bits | Words per row | Wrapper | Adapter (`memory_name`) |
|---|---|---|---|---|---|
| `u0` | `sky130_sram_32b256w` | 256 x 32 | 4 | `selfrepair_a` | `sram_wrap_a` |
| `u1` | `sky130_sram_32b512w` | 512 x 32 | 4 | `selfrepair_b` | `sram_wrap_b` |
| `u2` | `sky130_sram_8b1024w` | 1024 x 8 | 16 | `selfrepair_c` | `sram_wrap_c` |

Each macro is compiled by OpenRAM with one spare row and one spare column. The
spare row is addressable above the logical address space, which is what
on-chip row repair uses. The spare column is present but unused here.

```{mermaid}
flowchart LR
  bus["functional bus<br/>mem_sel, addr, wdata"] --> u0 & u1 & u2
  start["self_repair_start<br/>(broadcast)"] --> u0 & u1 & u2
  subgraph u0["selfrepair_a"]
    c0["march-C + analyzer<br/>+ sequencer + row remap"] --> a0["sram_wrap_a"] --> m0["sky130_sram_32b256w"]
  end
  subgraph u1["selfrepair_b"]
    c1["march-C + analyzer<br/>+ sequencer + row remap"] --> a1["sram_wrap_b"] --> m1["sky130_sram_32b512w"]
  end
  subgraph u2["selfrepair_c"]
    c2["march-C + analyzer<br/>+ sequencer + row remap"] --> a2["sram_wrap_c"] --> m2["sky130_sram_8b1024w"]
  end
```

The files in the repository:

| File | Role |
|---|---|
| `flow/multimem/sky130_sram_*.v` | OpenRAM's behavioral models of the three macros (simulation view) |
| `flow/multimem/sky130_srams_bb.v` | Port-only blackboxes of the macros (synthesis view) |
| `flow/multimem/mbist/sram_wrap_{a,b,c}.sv` | Adapters: present each macro with the plain interface the wrapper expects |
| `flow/multimem/mbist/mem_subsystem_mbist.sv` | The top: instantiates `selfrepair_a/b/c` and aggregates their status |
| `flow/multimem/mbist/harden.yml` | The `autombist harden` config for the top |

The adapters exist because the wrapper drives a memory with exactly the pins
in `ports:`, at `data_width` bits. The 32-bit macros have a 33-bit data bus
(the spare column bit) and a `wmask0` byte mask; the adapter pads the spare bit
on write, drops it on read, ties `spare_wen0` low and drives `wmask0` all ones.
Because the wrapper instantiates `memory_name`, each config names the adapter,
not the macro.

## Step 1: write the configs

Start from the checkout, inside the dev shell, and work in a new directory:

```bash
cd autoMBIST
nix develop
export AUTOMBIST=$PWD
mkdir -p ~/mem-subsystem && cd ~/mem-subsystem
```

The config for slot `u0`:

```bash
cat > a.yml <<'YAML'
memory_name: sram_wrap_a
wrapper_module_name: selfrepair_a
addr_width: 8
data_width: 32
we_active_low: true
read_latency: 0
ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}
redundancy: {num_spare_rows: 1, num_spare_cols: 0, words_per_row: 4, onchip_selfrepair: true}
YAML
```

| Key | Value | Why |
|---|---|---|
| `memory_name` | `sram_wrap_a` | The module the wrapper instantiates: the adapter |
| `wrapper_module_name` | `selfrepair_a` | The name `mem_subsystem_mbist.sv` instantiates |
| `addr_width`, `data_width` | 8, 32 | The logical memory: 256 words of 32 bits, without spares |
| `we_active_low` | `true` | OpenRAM's write enable `web0` is active low |
| `read_latency` | `0` | OpenRAM macros present `dout` in the same cycle and let it decay soon after (see {doc}`configuring`) |
| `ports` | `clk0` ... `csb0` | The macro's pin names for each role |
| `num_spare_rows` | 1 | The macro's spare row |
| `num_spare_cols` | 0 | The spare column is not used by on-chip row repair |
| `words_per_row` | 4 | The macro's column-mux factor, so a spare replaces a whole physical row |
| `onchip_selfrepair` | `true` | Generate the analyzer and self-repair sequencer |

`read_latency: 0` is required for OpenRAM macros. The default of 1 makes the
controller sample read data a cycle late, and a defect-free macro fails the
BIST. Step 3 shows the failure. {doc}`configuring` explains how to choose the
value for other memories.

`words_per_row` is the macro's column-mux factor: OpenRAM stores 4 (or 16)
consecutive addresses on one physical row. `ram-synth` prints it for each macro
it builds (step 7). With the right value, a spare row replaces every word of a
faulty physical row. {doc}`redundancy` covers spare geometry in detail.

The other two configs differ in names, widths and `words_per_row`:

```bash
cat > b.yml <<'YAML'
memory_name: sram_wrap_b
wrapper_module_name: selfrepair_b
addr_width: 9
data_width: 32
we_active_low: true
read_latency: 0
ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}
redundancy: {num_spare_rows: 1, num_spare_cols: 0, words_per_row: 4, onchip_selfrepair: true}
YAML

cat > c.yml <<'YAML'
memory_name: sram_wrap_c
wrapper_module_name: selfrepair_c
addr_width: 10
data_width: 8
we_active_low: true
read_latency: 0
ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}
redundancy: {num_spare_rows: 1, num_spare_cols: 0, words_per_row: 16, onchip_selfrepair: true}
YAML
```

## Step 2: generate the wrappers

```bash
autombist generate --config a.yml --out gen_a --algo march-c
autombist generate --config b.yml --out gen_b --algo march-c
autombist generate --config c.yml --out gen_c --algo march-c
```

```text
Generated MBIST wrapper: /home/you/mem-subsystem/gen_a/sram_wrap_a/sram_wrap_a_mbist.v
Generated MBIST wrapper: /home/you/mem-subsystem/gen_b/sram_wrap_b/sram_wrap_b_mbist.v
Generated MBIST wrapper: /home/you/mem-subsystem/gen_c/sram_wrap_c/sram_wrap_c_mbist.v
```

Each output directory is named after `memory_name`. For slot `u0`:

```text
gen_a/sram_wrap_a/
  config.yml                       resolved config snapshot
  sram_wrap_a_mbist.v              the wrapper, module selfrepair_a
  march_c/                         march-C controller (algo, fsm, top)
  onchip_row_repair_analyzer.sv    records failing rows during the analysis pass
  onchip_selfrepair_ctrl.sv        the self-repair sequencer
  repair_remap_row.sv              steers a faulty row's addresses to the spare row
  repair_remap_col.sv, onchip_2d_repair_analyzer.sv, onchip_diagnosis_log.sv,
  sram_model*.sv                   shared library RTL, not used by this config
  sram_wrap_a_bbox.v               blackbox of the memory, for synthesis
  tb/                              standalone testbench, behavioral model, run_tb.sh
```

The wrapper's ports:

| Port | Direction | Use |
|---|---|---|
| `clk`, `rst_n` | in | Clock and active-low reset |
| `func_csb`, `func_addr`, `func_din`, `func_we`, `func_dout` | in/out | Functional access, through the repair remap |
| `test_mode`, `bist_start` | in | Run the BIST: set `test_mode`, raise `bist_start` and hold it |
| `bist_done`, `bist_fail` | out | `bist_done` rises when the BIST ends; `bist_fail` is valid while `bist_done` is 1; both hold while `bist_start` stays high |
| `self_repair_start` | in | Hold high until `self_repair_done` reads 1 |
| `self_repair_done`, `self_repair_fail`, `self_repair_busy` | out | Self-repair status; `done` and `fail` hold until the next start |

Self-repair runs the march once to find failing rows, assigns the spare row if
the failures fit, then runs the march again through the repaired path. It
reports `self_repair_fail` when the failures need more spares than exist or
when the verify pass fails. The repair is held in registers until reset;
{doc}`redundancy` describes how to restore a stored signature after reset.

The march-C, analyzer, sequencer and remap RTL is parameterized and identical
in the three output directories. A build includes one copy of it (from
`gen_a`) and the three wrapper files.

## Step 3: simulate each wrapper against its macro

`--model` replaces the generated behavioral model with the files you give:
here the adapter and OpenRAM's model of the macro.

```bash
M=$AUTOMBIST/flow/multimem
autombist simulate --out gen_a --model $M/mbist/sram_wrap_a.sv --model $M/sky130_sram_32b256w.v
autombist simulate --out gen_b --model $M/mbist/sram_wrap_b.sv --model $M/sky130_sram_32b512w.v
autombist simulate --out gen_c --model $M/mbist/sram_wrap_c.sv --model $M/sky130_sram_8b1024w.v
```

For slot `u0`:

```text
Memory model: /home/you/autoMBIST/flow/multimem/mbist/sram_wrap_a.sv, /home/you/autoMBIST/flow/multimem/sky130_sram_32b256w.v
autombist: simulation PASS
  memory: sram_wrap_a
  algo: march-c
  fault type: stuck-at
  runtime: 15.621s
  log: /home/you/mem-subsystem/gen_a/sram_wrap_a/simulate.log
  report: /home/you/mem-subsystem/gen_a/sram_wrap_a/reports/latest.json
  coverage: not reported by the simulator
  junit: 6 tests, 0 failures, 0 errors
```

This runs the BIST from `bist_start` on a defect-free macro and checks it
passes. It is the check that `read_latency` matches the macro. With
`read_latency: 1` in `a.yml`, the same command fails:

```text
autombist: Simulation failed with exit code 2. See /home/you/mem-subsystem/gen_a/sram_wrap_a/simulate.log. A clean (fault-free) run should never fail MBIST; a mismatched read_latency is the first thing to check -- it makes the controller sample dout at the wrong moment and report failures on a perfectly good memory (see docs/source/configuring.md#read-latency).
```

The testbench in `tb/` runs the same BIST with Icarus Verilog only. It takes the
same model files as arguments:

```bash
bash gen_a/sram_wrap_a/tb/run_tb.sh $M/mbist/sram_wrap_a.sv $M/sky130_sram_32b256w.v
```

```text
MBIST RESULT: PASS -- 5121 clk cycles
```

OpenRAM's behavioral models print a line for every read and write, so this run,
and those in steps 5 and 6 that compile the same models, print tens of thousands
of lines. The result is at the end of the output.

## Step 4: check that self-repair repairs a defect

The OpenRAM models have no way to inject a defect. `yield-sweep --self-repair`
builds the same wrapper around a fault-injectable model of the memory, plants
random stuck-at cells, runs the chip's own self-repair in each trial, and
compares the result with an exact repair solver.

`yield-sweep` takes the spare budget as options, so its config has no
`redundancy:` line:

```bash
grep -v '^redundancy:' a.yml > a_sweep.yml
autombist yield-sweep --config a_sweep.yml --out sweep_a --self-repair \
    --spare-rows 1 --words-per-row 4 --faults 1..2 --trials 3
```

```text
Repair-yield sweep
Faults  Trials  Invalid  Repair rate  Exact solver  Normalized  Why not repaired
------  ------  -------  -----------  ------------  ----------  ----------------
1       3       0        100.0%       100.0%        100.0%      none
2       3       0        0.0%         0.0%          n/a         none
Observed by: the chip's own analyze pass and self-repair; spares: 1 rows, 0 columns; 4 words per row
Report: /home/you/mem-subsystem/sweep_a/yield_sweep.json
```

With one faulty cell, self-repair succeeds in every trial. Two random cells
usually fall on different physical rows, one spare row is then not enough, and
self-repair reports failure; the exact solver agrees in every trial. Each trial is a
full simulation, so this takes a few minutes. {doc}`yield-analysis` covers
sweeps, defect models and the report.

## Step 5: simulate the assembled subsystem

`mem_subsystem_mbist.sv` puts the three wrappers on one bus. `mem_sel` selects
a memory for functional access, `self_repair_start` and `bist_start` are
broadcast to all three, and the top reports `bist_done` and `self_repair_done`
when all three are done and `bist_fail` and `self_repair_fail` when any one
failed.

The repository's testbench for this top regenerates the three wrappers with the
configs above, compiles them with the adapters, the OpenRAM models and the top,
runs self-repair on all three macros together, and checks functional access
afterwards. Run it from the checkout root:

```bash
cd $AUTOMBIST
python tests/hardware/run_mem_subsystem_mbist_tb.py
cd ~/mem-subsystem
```

```text
=== mem_subsystem_mbist testbench summary: 1 tests, 0 failures, 0 errors ===
```

It writes its generated wrappers to `mem_subsystem_mbist_gen_repo/` next to the
checkout, not to your work directory.

## Step 6: add test access (optional)

`wrap-test-access` puts an IEEE 1149.1 TAP and an IEEE 1687 network in front of
the top's control and status ports, so a tester can run the BIST and
self-repair over JTAG. Give it every source of the design, with the macro
blackboxes in place of the models (`$M` is set in step 3):

```bash
autombist wrap-test-access \
  --source gen_a/sram_wrap_a/march_c/march_c_algo.sv \
  --source gen_a/sram_wrap_a/march_c/march_c_fsm.sv \
  --source gen_a/sram_wrap_a/march_c/march_c_top.sv \
  --source gen_a/sram_wrap_a/onchip_row_repair_analyzer.sv \
  --source gen_a/sram_wrap_a/onchip_selfrepair_ctrl.sv \
  --source gen_a/sram_wrap_a/repair_remap_row.sv \
  --source gen_a/sram_wrap_a/sram_wrap_a_mbist.v \
  --source gen_b/sram_wrap_b/sram_wrap_b_mbist.v \
  --source gen_c/sram_wrap_c/sram_wrap_c_mbist.v \
  --source $M/mbist/sram_wrap_a.sv \
  --source $M/mbist/sram_wrap_b.sv \
  --source $M/mbist/sram_wrap_c.sv \
  --source $M/sky130_srams_bb.v \
  --source $M/mbist/mem_subsystem_mbist.sv \
  --top mem_subsystem_mbist --onchip-selfrepair --bist-cycles 25620 --out ta
```

```text
Wrapped 8 control/status port(s) with a JTAG/IJTAG test-access network:
  chain[0] test_mode (control, width=1)
  chain[1] bist_start (control, width=1)
  chain[2] bist_done (status, width=1)
  chain[3] bist_fail (status, width=1)
  chain[4] self_repair_start (control, width=1)
  chain[5] self_repair_done (status, width=1)
  chain[6] self_repair_fail (status, width=1)
  chain[7] self_repair_busy (status, width=1)
Inserted Verilog: ta/mem_subsystem_mbist_test_access.v
Status reads:     through a two-flop TCK synchronizer per bit (they come from clk)
Control writes:   cleared by rst_n as well as TRST, so a chip reset leaves test mode
Network access:   IJTAG_ACCESS (IR 1100); EXTEST, SAMPLE and PRELOAD select BYPASS, so a board-level EXTEST does not reach it
TAP IDCODE:       0x1A5A5003 (warptap placeholder -- --idcode sets your own)
PDL (run_mbist):  ta/mem_subsystem_mbist_run_mbist.pdl
JTAG vectors:     ta/mem_subsystem_mbist_run_mbist.vec
JTAG testbench:   ta/tb_mem_subsystem_mbist_jtag.sv (run: bash ta/run_tb_jtag.sh [memory model .v])
```

`--onchip-selfrepair` adds the four self-repair ports to the network; it must
match how the wrappers were generated. `--bist-cycles` sets the run loop in the
PDL and the testbench. The three BISTs run in parallel, so the longest one
sets it: `sram_wrap_c` has 1024 addresses at 20 clock cycles each for march-C
at `read_latency: 0`, plus 3, which is 20483 cycles; 25620 adds the 25% margin
and 16 cycles autoMBIST uses for its own bound.

The JTAG testbench runs `run_mbist` over the TAP and checks the result at TDO.
Give it the three macro models:

```bash
bash ta/run_tb_jtag.sh $M/sky130_sram_32b256w.v $M/sky130_sram_32b512w.v $M/sky130_sram_8b1024w.v
```

```text
MBIST RESULT: PASS -- read back through TDO: bist_done = 1, bist_fail = 0 (178 vectors)
```

Add `--emit-icl` for the ICL and BSDL files, `--emit-stil` for a STIL pattern,
and `--idcode` for your own IDCODE. {doc}`test-access` covers every output and
option.

## Step 7: prepare the hardening hand-off

autoMBIST's output for physical design is RTL plus the macro views and a
LibreLane configuration. `autombist harden` writes that configuration with the
settings an OpenRAM macro needs; `harden --run` runs LibreLane with it.
{doc}`librelane` explains each setting.

### Build the macros

The macros' GDS and LEF are not in the repository. Build them with
`ram-synth`, which drives OpenRAM; set up OpenRAM as described in
{doc}`installation`. One config per macro, for example:

```bash
cat > macro_a.yml <<'YAML'
tech: sky130
word_size: 32
num_words: 256
num_spare_rows: 1
num_spare_cols: 1
output_name: sky130_sram_32b256w
output_root: macros
run_drc_lvs: true
YAML
```

Make `macro_b.yml` (`word_size: 32`, `num_words: 512`,
`output_name: sky130_sram_32b512w`) and `macro_c.yml` (`word_size: 8`,
`num_words: 1024`, `output_name: sky130_sram_8b1024w`) the same way. Then, in
OpenRAM's dev shell:

```bash
autombist ram-synth --config ~/mem-subsystem/macro_a.yml
```

Add `setup_sky130: true` to the first config you run to install OpenRAM's
sky130 PDK. `output_root` is relative to the config file, so each macro lands in
`~/mem-subsystem/macros/<output_name>/`. `ram-synth` prints the macro's words
per row (`Words per row: 4 (set redundancy.words_per_row: 4 for this macro)`);
it must match `words_per_row` in the macro's autoMBIST config. With
`run_drc_lvs: true` it runs OpenRAM's own DRC and LVS on the macro and fails
if either fails. Each macro takes tens of minutes, and `ram-synth` prints
nothing until it is done.

`macro_c.yml` with `run_drc_lvs: true` fails: OpenRAM's own DRC and LVS fail
on its layout of `sky130_sram_8b1024w` (see [Limits](#limits)). Build that
macro with `run_drc_lvs: false` to continue, and treat its signoff as open.

### Fix the LEF units

OpenRAM's LEF declares `DATABASE MICRONS 2000`; the sky130 flow expects 1000.
The coordinates are already on the 1 nm grid, so only the declaration changes,
and the GDS is used as is:

```bash
mkdir -p macros_1000
for m in sky130_sram_32b256w sky130_sram_32b512w sky130_sram_8b1024w; do
  cp macros/$m/$m.gds macros_1000/
  autombist fix-lef-units macros/$m/$m.lef --out macros_1000/$m.lef
done
```

Each call prints `Wrote macros_1000/<macro>.lef (DATABASE MICRONS -> 1000, ...)`.

### Write the harden config

This is `flow/multimem/mbist/harden.yml` with absolute paths to your files.
The heredoc is unquoted so the shell fills in `$AUTOMBIST` and `$PWD`:

```bash
cat > harden.yml <<YAML
design_name: mem_subsystem_mbist
verilog_files:
  - $PWD/gen_a/sram_wrap_a/march_c/march_c_algo.sv
  - $PWD/gen_a/sram_wrap_a/march_c/march_c_fsm.sv
  - $PWD/gen_a/sram_wrap_a/march_c/march_c_top.sv
  - $PWD/gen_a/sram_wrap_a/onchip_row_repair_analyzer.sv
  - $PWD/gen_a/sram_wrap_a/onchip_selfrepair_ctrl.sv
  - $PWD/gen_a/sram_wrap_a/repair_remap_row.sv
  - $PWD/gen_a/sram_wrap_a/sram_wrap_a_mbist.v
  - $PWD/gen_b/sram_wrap_b/sram_wrap_b_mbist.v
  - $PWD/gen_c/sram_wrap_c/sram_wrap_c_mbist.v
  - $AUTOMBIST/flow/multimem/mbist/sram_wrap_a.sv
  - $AUTOMBIST/flow/multimem/mbist/sram_wrap_b.sv
  - $AUTOMBIST/flow/multimem/mbist/sram_wrap_c.sv
  - $AUTOMBIST/flow/multimem/sky130_srams_bb.v
  - $AUTOMBIST/flow/multimem/mbist/mem_subsystem_mbist.sv
clock_port: clk
clock_period: 20
die_area: [0, 0, 1200, 760]
pl_target_density_pct: 28
macros:
  - {name: sky130_sram_32b256w, gds: $PWD/macros_1000/sky130_sram_32b256w.gds, lef: $PWD/macros_1000/sky130_sram_32b256w.lef, instance: u0.u_sram.u_macro, location: [55, 60]}
  - {name: sky130_sram_32b512w, gds: $PWD/macros_1000/sky130_sram_32b512w.gds, lef: $PWD/macros_1000/sky130_sram_32b512w.lef, instance: u1.u_sram.u_macro, location: [600, 60]}
  - {name: sky130_sram_8b1024w, gds: $PWD/macros_1000/sky130_sram_8b1024w.gds, lef: $PWD/macros_1000/sky130_sram_8b1024w.lef, instance: u2.u_sram.u_macro, location: [55, 420]}
YAML
```

Each macro's `instance` is its hierarchical path: wrapper instance (`u0`), the
wrapper's memory instance (`u_sram`, the adapter), the adapter's macro instance
(`u_macro`). The die is 1200 x 760 um (0.91 mm2).

### Generate and run the LibreLane config

```bash
autombist harden --config harden.yml
```

```text
Wrote LibreLane config: librelane-config.json
(config only; pass --run to invoke LibreLane)
```

Read `librelane-config.json` to check the wiring: one macro entry per
instance, one `PDN_MACRO_CONNECTIONS` rule per instance, and the hard-IP
settings `harden` adds when macros are declared. To run LibreLane on it (Nix
and the ciel sky130 PDK required):

```bash
autombist harden --config harden.yml --run
```

`--run` prints the `nix run` command it starts and exits with LibreLane's exit
code. For this design the top-level run has 0 detailed-routing violations and
is LVS clean including power. Magic and KLayout report DRC errors inside the
macros; `harden` makes those non-fatal, since the macros' internal DRC is
checked by OpenRAM, not by the integration flow.

### What to hand to physical design

| Item | Files |
|---|---|
| MBIST RTL | `gen_a/sram_wrap_a/march_c/*.sv`, `onchip_row_repair_analyzer.sv`, `onchip_selfrepair_ctrl.sv`, `repair_remap_row.sv` (one copy), the three `*_mbist.v` wrappers |
| Design RTL | The three adapters, `mem_subsystem_mbist.sv` |
| Test access (if step 6 was run) | `ta/mem_subsystem_mbist_test_access.v`, the PDL and vectors |
| Macros | `macros_1000/*.gds`, `macros_1000/*.lef`, `sky130_srams_bb.v` for synthesis |
| Integration settings | `harden.yml` and `librelane-config.json` |
| Verification | The configs (`a.yml`, `b.yml`, `c.yml`), each wrapper's `config.yml` snapshot and `tb/` |

`harden.yml` as written hardens the top without the TAP. To harden the
test-access netlist, see {doc}`test-access` and {doc}`librelane`.

## Limits

- On-chip self-repair here is row-only. The macros' spare columns are unused;
  column repair is in {doc}`redundancy`.
- `simulate` with the OpenRAM models runs the BIST on a defect-free macro. It
  does not run the self-repair sequence or inject defects; step 4 does that on
  a fault-injectable model.
- OpenRAM's behavioral models give every address its own storage, so they
  cannot show a defect that spans a physical row.
- The repair is lost at reset unless the configuration adds a reloadable
  signature (`onchip_repair_persistence`, see {doc}`redundancy`).
- `sky130_sram_8b1024w` fails OpenRAM's own DRC and LVS, in OpenRAM's layout of
  that shape; the two 32-bit macros pass. The top-level hardening result treats
  each macro as hard IP and is not affected. See
  [`flow/multimem/mbist/README.md`](https://github.com/ranaumarnadeem/autoMBIST/blob/main/flow/multimem/mbist/README.md).

## Next steps

- Tester-driven repair instead of on-chip: replace `onchip_selfrepair` with
  `repair_ports:` ({doc}`redundancy`).
- One controller for all three memories instead of three: {doc}`shared-bus`.
- Other algorithms: every `generate --algo` value supports
  `onchip_selfrepair`. `flow/newalgo/` wraps OpenRAM macros with `march-x` and
  `mats-plus`.
- [`flow/soc/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/soc)
  runs a PicoRV32 core from self-repair-wrapped memories.
