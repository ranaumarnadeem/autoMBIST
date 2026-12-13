# Quickstart

This page takes one memory through both halves of autoMBIST:
generate and simulate an MBIST wrapper, measure fault coverage with
injected faults, then grade march algorithms in the research shell. It uses the
sample project `autombist init` writes, so nothing needs editing.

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
Created starter MBIST config: /home/you/mbist-demo/config.yml
Created starter OpenRAM config: /home/you/mbist-demo/openram.yml
Created starter Makefile: /home/you/mbist-demo/Makefile
Created sample SRAM model: /home/you/mbist-demo/sram_1rw.v

Next steps:
  1. Edit config.yml to match your SRAM macro
  2. Replace sram_1rw.v with your OpenRAM-generated SRAM
  3. Run: autombist generate --config config.yml
```

The next steps it prints are for your own macro. This page keeps the sample
files as they are. For a design with several memories and controllers, and
JTAG access to all of them, use the spec flow ({doc}`spec-flow`); `mbist.yml`
is its starting point.

`init` refuses to overwrite existing files (use `--force` to allow it), so give
it a new directory.

`config.yml` describes a single-port memory with a 10-bit address and 32-bit
data:

```yaml
memory_name: sram_1rw
wrapper_module_name: sram_1rw_mbist
addr_width: 10
data_width: 32
we_active_low: true
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: we0
  csb: csb0
```

`memory_name` is the memory's module name and `ports` maps each role to the
memory's pin name. `sram_1rw.v` is a behavioral RAM with those pins, standing
in for your macro's simulation model. {doc}`configuring` explains every key.

### 2. Generate the wrapper

```bash
autombist generate --config config.yml --out out
```

```text
Generated MBIST wrapper: /home/you/mbist-demo/out/sram_1rw/sram_1rw_mbist.v
```

Each memory gets its own directory, `out/<memory_name>/`, holding the wrapper,
the `march_c/` controller RTL (the default `--algo`), a blackbox stub, a
`config.yml` snapshot and a `tb/` testbench. {doc}`reports` describes the
layout.

### 3. Simulate it

```bash
autombist simulate --out out/sram_1rw
```

```text
Memory model: /home/you/mbist-demo/sram_1rw.v
autombist: simulation PASS
  memory: sram_1rw
  algo: march-c
  fault type: stuck-at
  runtime: 13.528s
  log: /home/you/mbist-demo/out/sram_1rw/simulate.log
  report: /home/you/mbist-demo/out/sram_1rw/reports/latest.json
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
bash out/sram_1rw/tb/run_tb.sh sram_1rw.v
```

```text
MBIST RESULT: PASS -- 25601 clk cycles
```

### 4. Inject faults and measure coverage

```bash
autombist generate --config config.yml --out out --test --faults 50 --seed 1234
autombist simulate --out out/sram_1rw
```

```text
Generated MBIST wrapper: /home/you/mbist-demo/out/sram_1rw/sram_1rw_mbist.v
Generated fault masks in: /home/you/mbist-demo/out/sram_1rw/faults
Generated fault-sim Makefile: /home/you/mbist-demo/out/sram_1rw/Makefile
Memory model: /home/you/mbist-demo/sram_1rw.v
autombist: simulation PASS
  memory: sram_1rw
  algo: march-c
  fault type: stuck-at
  runtime: 18.440s
  log: /home/you/mbist-demo/out/sram_1rw/simulate.log
  report: /home/you/mbist-demo/out/sram_1rw/reports/latest.json
  coverage: 50/50 (100.00%)
  injected faults: 50
  junit: 6 tests, 0 failures, 0 errors
```

`--test` places a saboteur between the wrapper and the memory that forces 50
random stuck-at cells; `--seed` makes the set reproducible. `--fault-type`
selects `transition-up` or `transition-down` instead. `reports/latest.json`
holds the per-fault detail (address, bit, type, detected or not), and
`reports/report.txt` the same as text. {doc}`reports` documents both.

`autombist run` does `generate` and `simulate` in one command and takes the
options of both:

```bash
autombist run --config config.yml --out out --test --faults 50 --seed 1234
```

The `--test` injector models stuck-at and transition faults only. To compare
algorithms against the full functional fault model, use the research engine.

## Part 2: grade march algorithms

The research engine grades algorithms on a fault-injectable behavioral RAM
built with Verilator. It needs no macro and no config file. This part uses the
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
  config to the hardening hand-off.
- {doc}`configuring`: write a config for your own memory.
- {doc}`redundancy`: spare rows and columns, and repair.
- {doc}`algo-shell-guide`: the fault model, the shell commands and the
  algorithm format.
- {doc}`cli-reference`: every command and option.
