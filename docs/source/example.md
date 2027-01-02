# Example: a self-repairing three-memory subsystem

This tutorial builds an MBIST subsystem for three OpenRAM sky130 SRAM macros,
each with its own march-C controller and on-chip self-repair, and takes it
from one spec to the files a physical-design team needs to harden it. It
uses the macros' simulation models in
[`flow/multimem/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/multimem).

You will:

1. write the spec;
2. generate the controllers and the MBIST top;
3. simulate each controller against its macro's simulation model;
4. check that self-repair repairs an injected defect;
5. add JTAG/IJTAG test access and run the three BISTs through it;
6. prepare the macros and the LibreLane configuration for hardening.

Steps 1 to 5 need only the dev shell from {doc}`installation`. Step 6 needs
OpenRAM, LibreLane and the sky130 PDK.

## The design

| Memory | Macro | Words x bits | Words per row | Controller |
|---|---|---|---|---|
| `ram_a` | `sky130_sram_32b256w` | 256 x 32 | 4 | `mbist_a` |
| `ram_b` | `sky130_sram_32b512w` | 512 x 32 | 4 | `mbist_b` |
| `ram_c` | `sky130_sram_8b1024w` | 1024 x 8 | 16 | `mbist_c` |

Each macro is compiled by OpenRAM with one spare row and one spare column. The
spare row is addressable above the logical address space, which is what
on-chip row repair uses. The spare column is present but unused here.

```{mermaid}
flowchart LR
  subgraph top["mem_subsystem (MBIST top)"]
    subgraph u0["u_mbist_a"]
      c0["march-C + analyzer<br/>+ sequencer + row remap"] --> m0["sky130_sram_32b256w"]
    end
    subgraph u1["u_mbist_b"]
      c1["march-C + analyzer<br/>+ sequencer + row remap"] --> m1["sky130_sram_32b512w"]
    end
    subgraph u2["u_mbist_c"]
      c2["march-C + analyzer<br/>+ sequencer + row remap"] --> m2["sky130_sram_8b1024w"]
    end
  end
```

The macros' files in the repository:

| File | Role |
|---|---|
| `flow/multimem/sky130_sram_*.v` | OpenRAM's behavioral models of the three macros (simulation view) |
| `flow/multimem/sky130_srams_bb.v` | Port-only blackboxes of the macros (synthesis view) |

## Step 1: write the spec

Start from the checkout, inside the dev shell, and work in a new directory
with copies of the three models:

```bash
cd autoMBIST
nix develop
export AUTOMBIST=$PWD
mkdir -p ~/mem-subsystem && cd ~/mem-subsystem
cp $AUTOMBIST/flow/multimem/sky130_sram_*.v .
```

```bash
cat > mbist.yml <<'YAML'
name: mem_subsystem
memories:
  ram_a: { model: sky130_sram_32b256w.v, read_latency: 0, tie: { wmask0: all-ones } }
  ram_b: { model: sky130_sram_32b512w.v, read_latency: 0, tie: { wmask0: all-ones } }
  ram_c: { model: sky130_sram_8b1024w.v, read_latency: 0 }
controllers:
  mbist_a:
    memories: [ram_a]
    repair: { num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true }
  mbist_b:
    memories: [ram_b]
    repair: { num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true }
  mbist_c:
    memories: [ram_c]
    repair: { num_spare_rows: 1, words_per_row: 16, onchip_selfrepair: true }
YAML
```

| Key | Value | Why |
|---|---|---|
| `name` | `mem_subsystem` | The MBIST top's module name |
| `model` | the OpenRAM model | autoMBIST reads it with Yosys: the module, the pins (`clk0`, `csb0`, `web0`, `addr0`, `din0`, `dout0`, `spare_wen0`), the logical size from the header, and the write enable's polarity from `web0` |
| `read_latency` | `0` | OpenRAM macros present `dout` in the same cycle and let it decay soon after (see {doc}`configuring`) |
| `tie` | `wmask0: all-ones` | The 32-bit macros have a byte write mask. This example writes whole words; without the tie the top gets a pin for the mask ([Byte writes](configuring.md#byte-writes)). `sky130_sram_8b1024w` has no mask |
| `num_spare_rows` | 1 | The macro's spare row |
| `words_per_row` | 4 or 16 | The macro's column-mux factor, so a spare replaces a whole physical row |
| `onchip_selfrepair` | `true` | Generate the analyzer and self-repair sequencer |

The controllers have no `test:`, so each runs `march-c`, the default for a
single-port memory.

The macros' pins are wider than the logical memory: `sky130_sram_32b256w`
has a 9-bit address and 33-bit data for 256 words of 32 bits, the extra bits
reaching the spare row and column. The wrapper drives the macro's pins as
they are: the address and data zero-extend into the extra bits, `dout` is
truncated back to 32 bits, and `spare_wen0` is tied low since no spare
column is used.

`read_latency: 0` is required for OpenRAM macros. The default of 1 makes the
controller sample read data a cycle late, and a defect-free macro fails the
BIST. {doc}`configuring` explains how to choose the value for other memories.

`words_per_row` is the macro's column-mux factor: OpenRAM stores 4 (or 16)
consecutive addresses on one physical row. `ram-synth` prints it for each macro
it builds (step 6). With the right value, a spare row replaces every word of a
faulty physical row. {doc}`redundancy` covers spare geometry in detail.

## Step 2: generate

```bash
autombist generate mbist.yml
```

```text
MBIST top mem_subsystem: 3 controller(s)

memory  model                controller  test
------  -------------------  ----------  -------
ram_a   sky130_sram_32b256w  mbist_a     march-c
ram_b   sky130_sram_32b512w  mbist_b     march-c
ram_c   sky130_sram_8b1024w  mbist_c     march-c

MBIST top:   out/mem_subsystem.v
JTAG spec:   out/jtag.yml
Report:      out/report.txt

Next: review jtag.yml, then run: autombist add_jtag out/jtag.yml
```

Each controller's directory is named after the controller, and the wrapper's
directory after the macro. For `mbist_a`:

```text
out/controllers/mbist_a/sky130_sram_32b256w/
  config.yml                          resolved config snapshot
  manifest.json                       synthesis plan
  sky130_sram_32b256w_mbist.v         the wrapper, module mem_subsystem_mbist_a
  march_c/                            march-C controller (algo, fsm, top)
  onchip_row_repair_analyzer.sv       records failing rows during the analysis pass
  onchip_selfrepair_ctrl.sv           the self-repair sequencer
  repair_remap_row.sv                 steers a faulty row's addresses to the spare row
  repair_remap_col.sv, onchip_2d_repair_analyzer.sv, onchip_diagnosis_log.sv,
  sram_model*.sv                      shared library RTL, not used by this controller
  sky130_sram_32b256w_bbox.v          blackbox of the memory, for synthesis
  tb/                                 standalone testbench, behavioral model, run_tb.sh
```

`out/mem_subsystem.v` instantiates the three wrappers as `u_mbist_a`,
`u_mbist_b` and `u_mbist_c`. `clk` and `rst_n` are shared. Each controller's
test pins are `<controller>_<pin>` and each memory's functional pins
`<memory>_<pin>`:

| Pins | Direction | Use |
|---|---|---|
| `clk`, `rst_n` | in | Clock and active-low reset |
| `ram_a_csb`, `ram_a_addr`, `ram_a_din`, `ram_a_we`, `ram_a_dout`, ... | in/out | Each memory's functional access, through its repair remap |
| `mbist_a_test_mode`, `mbist_a_bist_start` | in | Run the BIST: set `test_mode`, raise `bist_start` and hold it |
| `mbist_a_bist_done`, `mbist_a_bist_fail` | out | `bist_done` rises when the BIST ends; `bist_fail` is valid while `bist_done` is 1; both hold while `bist_start` stays high |
| `mbist_a_self_repair_start` | in | Hold high until `self_repair_done` reads 1 |
| `mbist_a_self_repair_done`, `mbist_a_self_repair_fail`, `mbist_a_self_repair_busy` | out | Self-repair status; `done` and `fail` hold until the next start |

and the same for `mbist_b` and `mbist_c`.

Self-repair runs the march once to find failing rows, assigns the spare row if
the failures fit, then runs the march again through the repaired path. It
reports `self_repair_fail` when the failures need more spares than exist or
when the verify pass fails. The repair is held in registers until reset;
{doc}`redundancy` describes how to restore a stored signature after reset.

The march-C, analyzer, sequencer and remap RTL is parameterized and identical
in the three controller directories. A build includes one copy of it (from
`mbist_a`), the three wrapper files and the MBIST top.

## Step 3: simulate each controller against its macro

```bash
autombist run mbist.yml
```

`run` generates again, then simulates each controller with its memory's
`model:` from the spec, here OpenRAM's model of the macro. For `mbist_a`:

```text
Memory model: /home/you/mem-subsystem/sky130_sram_32b256w.v
autombist: simulation PASS
  memory: sky130_sram_32b256w
  algo: march-c
  fault type: stuck-at
  runtime: 6.831s
  log: /home/you/mem-subsystem/out/controllers/mbist_a/sky130_sram_32b256w/simulate.log
  report: /home/you/mem-subsystem/out/controllers/mbist_a/sky130_sram_32b256w/reports/latest.json
  coverage: not reported by the simulator
  junit: 6 tests, 0 failures, 0 errors
```

This runs the BIST from `bist_start` on a defect-free macro and checks it
passes. It is the check that `read_latency` matches the macro: with the
default `read_latency: 1`, the same run fails and the error names
`read_latency` as the first thing to check.

To simulate one controller, `autombist simulate --out
out/controllers/mbist_a --model sky130_sram_32b256w.v`. The testbench in `tb/`
runs the same BIST with Icarus Verilog only, and takes the model as its
argument:

```bash
bash out/controllers/mbist_a/sky130_sram_32b256w/tb/run_tb.sh sky130_sram_32b256w.v
```

OpenRAM's behavioral models print a line for every read and write, so this run,
and the JTAG run in step 5, print tens of thousands of lines. The result is at
the end of the output.

## Step 4: check that self-repair repairs a defect

The OpenRAM models have no way to inject a defect. `yield-sweep --self-repair`
builds the same controller around a fault-injectable model of the memory,
plants random stuck-at cells, runs the chip's own self-repair in each trial,
and compares the result with an exact repair solver. It takes the spare budget
as options; the controller's `repair:` block is not used:

```bash
autombist yield-sweep mbist.yml --controller mbist_c --out sweep_c --self-repair \
    --spare-rows 1 --words-per-row 16 --faults 1..2 --trials 3
```

```text
Repair-yield sweep
Faults  Trials  Invalid  Repair rate  Exact solver  Normalized  Why not repaired
------  ------  -------  -----------  ------------  ----------  ----------------
1       3       0        100.0%       100.0%        100.0%      none
2       3       0        0.0%         0.0%          n/a         none
Observed by: the chip's own analyze pass and self-repair; spares: 1 rows, 0 columns; 16 words per row
Report: /home/you/mem-subsystem/sweep_c/yield_sweep.json
```

With one faulty cell, self-repair succeeds in every trial. Two random cells
usually fall on different physical rows, one spare row is then not enough, and
self-repair reports failure; the exact solver agrees in every trial. Each trial is a
full simulation, so this can take a few minutes. {doc}`yield-analysis` covers
sweeps, defect models and the report.

## Step 5: add test access

`generate` proposed plain JTAG access in `out/jtag.yml`, one branch per
controller. Review it (set `idcode:` to your own, or `access: ijtag` if you use an
IJTAG tool), then insert it:

```bash
autombist add_jtag out/jtag.yml
```

`add_jtag` puts an IEEE 1149.1 TAP in front of every
controller's control and status ports, so a tester can run the BISTs and
self-repair over JTAG. It inserts into `out/mem_subsystem.v` with each macro's
blackbox stub in place of its model, so the inserted netlist keeps each memory
a test boundary.

The JTAG testbench runs the `run_mbist` procedure over the TAP: it starts the
three BISTs together, runs `clk` for the longest of them, and checks each
result at TDO. The vectors, STIL and SVF hold the same procedure. Give the
testbench the three macro models:

```bash
bash out/jtag/run_tb_jtag.sh sky130_sram_32b256w.v sky130_sram_32b512w.v sky130_sram_8b1024w.v
```

It ends with `MBIST RESULT: PASS` when every BIST passed, or names the read
that failed.

To run the controllers one after another instead, give them different
`schedule` numbers in `out/test.yml` and run `autombist patterns
out/test.yml` ({doc}`spec-flow`). {doc}`test-access` covers every output.

## Step 6: prepare the hardening hand-off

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
it must match `words_per_row` in the controller's `repair:` block. With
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

The design is the MBIST top and the generated RTL, with the macros'
blackboxes for synthesis. The heredoc is unquoted so the shell fills in
`$AUTOMBIST` and `$PWD`:

```bash
G=$PWD/out/controllers
cat > harden.yml <<YAML
design_name: mem_subsystem
verilog_files:
  - $G/mbist_a/sky130_sram_32b256w/march_c/march_c_algo.sv
  - $G/mbist_a/sky130_sram_32b256w/march_c/march_c_fsm.sv
  - $G/mbist_a/sky130_sram_32b256w/march_c/march_c_top.sv
  - $G/mbist_a/sky130_sram_32b256w/onchip_row_repair_analyzer.sv
  - $G/mbist_a/sky130_sram_32b256w/onchip_selfrepair_ctrl.sv
  - $G/mbist_a/sky130_sram_32b256w/repair_remap_row.sv
  - $G/mbist_a/sky130_sram_32b256w/sky130_sram_32b256w_mbist.v
  - $G/mbist_b/sky130_sram_32b512w/sky130_sram_32b512w_mbist.v
  - $G/mbist_c/sky130_sram_8b1024w/sky130_sram_8b1024w_mbist.v
  - $PWD/out/mem_subsystem.v
  - $AUTOMBIST/flow/multimem/sky130_srams_bb.v
clock_port: clk
clock_period: 20
die_area: [0, 0, 1200, 760]
pl_target_density_pct: 28
macros:
  - {name: sky130_sram_32b256w, gds: $PWD/macros_1000/sky130_sram_32b256w.gds, lef: $PWD/macros_1000/sky130_sram_32b256w.lef, instance: u_mbist_a.u_sram, location: [55, 60]}
  - {name: sky130_sram_32b512w, gds: $PWD/macros_1000/sky130_sram_32b512w.gds, lef: $PWD/macros_1000/sky130_sram_32b512w.lef, instance: u_mbist_b.u_sram, location: [600, 60]}
  - {name: sky130_sram_8b1024w, gds: $PWD/macros_1000/sky130_sram_8b1024w.gds, lef: $PWD/macros_1000/sky130_sram_8b1024w.lef, instance: u_mbist_c.u_sram, location: [55, 420]}
YAML
```

Each macro's `instance` is its hierarchical path: the controller's instance in
the MBIST top (`u_mbist_a`), then the wrapper's memory instance (`u_sram`).
To harden with the TAP, use `out/jtag/mem_subsystem_test_access.v` in place
of the wrapper files and the MBIST top. The die size, density and macro
locations are those of the repository's hardened version of this subsystem,
[`flow/multimem/mbist/harden.yml`](https://github.com/ranaumarnadeem/autoMBIST/blob/main/flow/multimem/mbist/harden.yml);
adjust them for your floorplan.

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
code. Magic and KLayout report DRC errors inside the macros; `harden` makes
those non-fatal, since the macros' internal DRC is checked by OpenRAM, not by
the integration flow. The repository's version of this subsystem in
`flow/multimem/mbist/` (the same three macros, each with a march-C
self-repair controller) has 0 detailed-routing violations and is LVS clean
including power.

### What to hand to physical design

| Item | Files |
|---|---|
| MBIST RTL | `out/controllers/mbist_a/.../march_c/*.sv`, `onchip_row_repair_analyzer.sv`, `onchip_selfrepair_ctrl.sv`, `repair_remap_row.sv` (one copy), the three `*_mbist.v` wrappers, `out/mem_subsystem.v` |
| Test access (if step 5 was run) | `out/jtag/mem_subsystem_test_access.v`, the BSDL, vectors, STIL and SVF (with `access: ijtag` also the ICL and PDL), and `chip.json` with `test.yml` |
| Macros | `macros_1000/*.gds`, `macros_1000/*.lef`, `sky130_srams_bb.v` for synthesis |
| Integration settings | `harden.yml` and `librelane-config.json` |
| Verification | `mbist.yml`, each controller's `config.yml` snapshot, `manifest.json` and `tb/` |

## Limits

- On-chip self-repair here is row-only. The macros' spare columns are unused;
  column repair is in {doc}`redundancy`.
- `run` with the OpenRAM models runs the BIST on a defect-free macro. It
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

- Tester-driven repair instead of on-chip: leave out `onchip_selfrepair`
  ({doc}`redundancy`).
- One controller for memories of one type instead of one each: {doc}`shared-bus`.
- Other tests: every controller `test:` supports `onchip_selfrepair`.
  `flow/newalgo/` wraps OpenRAM macros with `march-x` and `mats-plus`.
- [`flow/soc/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/soc)
  runs a PicoRV32 core from self-repair-wrapped memories.
