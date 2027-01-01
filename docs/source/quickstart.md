# Quickstart

This page takes one memory through both halves of autoMBIST:
generate and simulate an MBIST controller, measure fault coverage with
injected faults, add JTAG access, then grade march algorithms in the research
shell. It uses the sample project `autombist init` writes, so nothing needs
editing.

Run everything inside the dev shell from {doc}`installation`:

```bash
nix develop
```

Simulation times in the outputs below vary by machine. Paths are shown as
`/home/you/...`; the CLI prints absolute paths.

## Part 1: generate and simulate a wrapper

### 1. Create a starter project

```bash
autombist init --out mbist-demo
cd mbist-demo
```

```text
Created starter MBIST spec: /home/you/mbist-demo/mbist.yml
Created starter OpenRAM config: /home/you/mbist-demo/openram.yml
Created starter Makefile: /home/you/mbist-demo/Makefile
Created sample SRAM model: /home/you/mbist-demo/sram_1rw.v

Next steps:
  1. Replace sram_1rw.v with your memory's model, or run
     autombist init --memory <your model.v> to write mbist.yml from it
  2. Run: autombist generate mbist.yml
```

The next steps it prints are for your own memory. This page keeps the sample
files as they are.

`init` refuses to overwrite existing files (use `--force` to allow it), so give
it a new directory.

`mbist.yml` is the MBIST spec ({doc}`spec-flow`). It names one memory, its
Verilog model, and one controller that tests it with March C-:

```yaml
name: mbist_top

memories:
  sram_1rw:
    model: sram_1rw.v    # sram_1rw: rw port(s), 1024 words x 32 bits
    we_active_low: true    # CHECK: the pin name we0 doesn't say. true = writes when we0 is 0
    read_latency: 1    # CHECK: clock cycles from a read to its data (0 if the same cycle)

controllers:
  mbist_sram_1rw:
    memories: [sram_1rw]
    test: march-c
    # programmable: { fits: [march-ss] }    # load other tests after tape-out
    # repair: { num_spare_rows: 2 }          # repair with spare rows
```

autoMBIST reads the model with Yosys to find the memory's pins and size:
a 10-bit address and 32-bit data. The one value the model can't give, the
write enable's polarity, is written in and marked `CHECK`. `sram_1rw.v` is a
behavioral RAM standing in for your macro's simulation model.
{doc}`configuring` explains every key.

### 2. Generate the controller

```bash
autombist generate mbist.yml
```

```text
MBIST top mbist_top: 1 controller(s)

memory    model     controller      test
--------  --------  --------------  -------
sram_1rw  sram_1rw  mbist_sram_1rw  march-c

MBIST top:   out/mbist_top.v
JTAG spec:   out/jtag.yml
Report:      out/report.txt

Next: review jtag.yml, then run: autombist add_jtag out/jtag.yml
```

Each controller gets its own directory, `out/controllers/<controller>/`. In it,
`sram_1rw/` holds the wrapper, the `march_c/` controller RTL, a blackbox stub,
`manifest.json`, a `config.yml` snapshot and a `tb/` testbench. `out/mbist_top.v`
instantiates every controller; it is the block your design instantiates.
{doc}`reports` describes the layout.

### 3. Simulate it

```bash
autombist simulate --out out/controllers/mbist_sram_1rw
```

```text
Memory model: /home/you/mbist-demo/sram_1rw.v
autombist: simulation PASS
  memory: sram_1rw
  algo: march-c
  fault type: stuck-at
  runtime: 16.662s
  log: /home/you/mbist-demo/out/controllers/mbist_sram_1rw/sram_1rw/simulate.log
  report: /home/you/mbist-demo/out/controllers/mbist_sram_1rw/sram_1rw/reports/latest.json
  coverage: not reported by the simulator
  junit: 6 tests, 0 failures, 0 errors
```

`simulate` runs cocotb and Icarus Verilog. The first line names the memory
model it compiled: `--model PATH` if given, else `<memory_name>.v` in the
current directory (here, the sample model), else the behavioral model
`generate` wrote to `tb/`. To test your own macro, pass its simulation model
with `--model`.

No faults were injected, so there is no coverage to report. The run checks
that the BIST passes on a good memory.

The generated testbench runs the same BIST with Icarus alone, without Python or
cocotb. Give it the memory model, or nothing to use the generated one:

```bash
bash out/controllers/mbist_sram_1rw/sram_1rw/tb/run_tb.sh sram_1rw.v
```

```text
MBIST RESULT: PASS -- 25601 clk cycles
```

### 4. Inject faults and measure coverage

```bash
autombist generate mbist.yml --test --faults 50 --seed 1234
autombist simulate --out out/faults/mbist_sram_1rw
```

```text
Memory model: /home/you/mbist-demo/sram_1rw.v
autombist: simulation PASS
  memory: sram_1rw
  algo: march-c
  fault type: stuck-at
  runtime: 15.654s
  log: /home/you/mbist-demo/out/faults/mbist_sram_1rw/sram_1rw/simulate.log
  report: /home/you/mbist-demo/out/faults/mbist_sram_1rw/sram_1rw/reports/latest.json
  coverage: 50/50 (100.00%)
  injected faults: 50
  junit: 6 tests, 0 failures, 0 errors
```

`--test` builds each controller a second time under `out/faults/`, with a
saboteur between the wrapper and the memory that forces 50 random stuck-at
cells; `--seed` makes the set reproducible. `--fault-type` selects
`transition-up` or `transition-down` instead. `reports/latest.json` holds the
per-fault detail (address, bit, type, detected or not), and
`reports/report.txt` the same as text. {doc}`reports` documents both. To compare
algorithms against more kinds of fault, use the research engine in Part 2.

`autombist run` does `generate` and `simulate` for every controller in one
command:

```bash
autombist run mbist.yml --test --faults 50 --seed 1234
```

### 5. Add JTAG access

```bash
autombist add_jtag out/jtag.yml
bash out/jtag/run_tb_jtag.sh sram_1rw.v
```

```text
MBIST RESULT: PASS -- read back through TDO: mbist_sram_1rw_bist_done = 1, mbist_sram_1rw_bist_fail = 0 (56 vectors)
```

`add_jtag` inserts a JTAG TAP into `out/mbist_top.v` and
writes, under `out/jtag/`, the inserted netlist, its BSDL, TCK vectors, STIL, SVF and
a testbench that runs the BIST through the TAP and checks the result at TDO.
If you use an IJTAG tool, switch `out/jtag.yml` to `access: ijtag` first: you
then get an IJTAG network with its ICL and PDL. {doc}`test-access` describes
both choices and each file.

With a real chip or an FPGA board, OpenOCD plays the SVF, `out/jtag/mbist_top_run_mbist.svf`,
through a JTAG cable and says which controller failed, if any
([how](test-access.md#svf-run-it-on-a-board)). With `first_fail: true` on a controller, it
also says which memory, address and bits ([how](test-access.md#where-a-memory-failed)).

It also writes `out/test.yml`, which says what test each controller runs.
`autombist patterns out/test.yml` makes new patterns from it later, for the same
chip ({doc}`spec-flow`).

## Part 2: grade march algorithms

The research engine grades algorithms on a fault-injectable behavioral RAM
built with Verilator. It needs no macro and no spec. This part uses the
same 10-bit by 32-bit geometry as Part 1.

### 1. Open the shell and set the memory

```bash
autombist algo
```

```text
algo> set_memory 10 32
memory set: 10x32, init=1, ports=1, words_per_row=1
```

### 2. Generate a fault list

```text
algo> gen_faults --all-types
generated 42 faults
```

One fault of each type that applies to this memory: 42 of the 43 built-in
types. Half-select disturb (`HSD`) needs `words_per_row` above 1, so it is left
out here. {doc}`algo-shell-guide` lists every type and the conditions on it.

### 3. Grade an algorithm

```text
algo> run march_c
march_c: 21/42 detected (50.00%)  build=18.67s run=0.66s
```

The first run builds the Verilator model; later runs with the same geometry
reuse it.

### 4. Compare algorithms

```text
algo> compare_algo march_c -march march_ss,march_b
```

The result is one row per fault, `D` for detected and `E` for escaped, and a
total. The last rows:

```text
| DYN_IRF00@262.5  | E       | D        | E       |
| DYN_IRF01@269.6  | E       | E        | D       |
| DYN_IRF10@276.7  | E       | E        | D       |
| DYN_IRF11@283.8  | E       | D        | E       |
| DRF@290.9        | D       | D        | D       |
| total            | 21/42   | 33/42    | 24/42   |
```

March SS detects the most here, but March B detects dynamic faults March SS
misses. {doc}`algo-shell-guide` has the full coverage table and explains each
fault type.

Type `quit` to leave the shell.

### The same run as a script

The shell reads commands from a file or stdin with `--script`, and `autombist
test` grades one algorithm in a single command:

```bash
printf 'set_memory 10 32\ngen_faults --all-types\nexport_tb bundle\nquit\n' \
  | autombist algo --script -
autombist test -aw 10 -dw 32 --algo march_c --faults bundle/faults.txt
```

```text
autombist test: march_c (10n) on 10x32 memory, init=1
  faults: 42   detected: 21   coverage: 50.00%
  build: 21.77s   run: 0.94s   sim: verilator
```

`export_tb` writes the session's fault list to `bundle/faults.txt`, with a
standalone testbench bundle. `autombist test` gives the same 21/42 as the
interactive run.

## Next steps

- {doc}`example`: three OpenRAM sky130 macros with on-chip self-repair, from
  the spec to the hardening hand-off.
- {doc}`spec-flow` and {doc}`configuring`: write a spec for your own memories.
- {doc}`redundancy`: spare rows and columns, and repair.
- {doc}`algo-shell-guide`: the fault model, the shell commands and the
  algorithm format.
- {doc}`cli-reference`: every command and option.
