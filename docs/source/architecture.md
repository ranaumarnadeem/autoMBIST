# Architecture

This page maps the code: the two subsystems behind the `autombist` command, the
generation pipeline, how simulation runs, the fault-model engine, and the rules
that hold across both. For how to change the code, see {doc}`development` and
{doc}`extending`.

## Two subsystems

autoMBIST is two tools that share a Python package, a CLI and the names of
march algorithms and fault types. They share no runtime state.

| | Insertion path | Algo engine |
|---|---|---|
| Commands | `generate`, `simulate`, `run`, `add_jtag`, `patterns`, `grade-controller`, `yield-sweep` | `test`, `algo` (`safety-report` reads its reports; `yield-sim` runs the repair solver alone) |
| Simulator | Icarus Verilog, driven by cocotb | Verilator 5 (`--binary`) |
| Subject under test | Your memory module, instantiated by a generated wrapper | `fault_ram.sv`, a parameterized fault-injectable RAM model |
| Fault model | Saboteur faults: stuck-at, transition up/down, port coupling | 43 functional fault primitives |
| Answers | Does the generated MBIST around this memory work, and what does it cost? | How many faults of a given model does this algorithm or controller detect? |
| Report | `reporting.py`, JSON schema `1.2.0` | `algo_reporting.py`, JSON schema `1.0.0` |

The insertion path produces the RTL you hand to physical design. The algo
engine is for choosing or designing an algorithm before that, against a fault
model no single macro exhibits.

## Module map

| Concern | Modules |
|---|---|
| CLI | `cli.py` (Typer app, one function per command), `main.py` (entry point; turns uncaught OS errors into one `autombist:` line), `cli_render.py`, `tcl_shell.py` (`autombist shell`) |
| Spec flow | `spec.py` (reads and checks `mbist.yml`, turns each controller into a config dict; `init --memory` and `convert` text), `macro_reader.py` (reads a memory's Verilog model with Yosys), `spec_flow.py` (`generate`: every controller, the MBIST top, `jtag.yml`, `build.json`, `report.txt`), `jtag_flow.py` (`add_jtag`, `patterns`, `chip.json`, `test.yml`) |
| Config and generation | `generator.py` (config loading, validation, rendering, RTL copy), `yaml_io.py`, `templates/wrapper_template.j2`, `templates/saboteur_template.j2`, `fault_gen.py` (saboteur fault masks) |
| Controller RTL | `rtl/<algo>/`, `sp_controller_gen.py` (renders the single-port FSM and top), `algo_rtl_gen.py` (renders an algorithm table from a `.alg` spec) |
| Programmable controller | `rtl/march_prog/`, `rtl/march_prog_2p/` (controllers that read their program from pins), `pmbist.py` (the program encoding, its reference model and cycle count; imports `alg_spec` only) |
| In-field test | `rtl/march_field.sv` (the test that keeps the memory's contents), `in_field.py` (its patterns and cycle counts; standard library only) |
| Generated testbench | `testbench.py` (`tb/`, BIST length model), `memory_model.py` (behavioral memory for `tb/`) |
| Simulation and reports | `runner.py` (drives `tests/hardware/Makefile`), `reporting.py`, `bira_input.py` (fail bitmap for repair analysis) |
| Synthesis plan | `manifest.py` (`manifest.json`, memory blackbox stub) |
| Clocks | `clocks.py` (which clock each controller runs on; the reset, status and JTAG control synchronizers; standard library only), `constraints.py` (the clocks as an `.sdc`; standard library only) |
| Test access | `testaccess.py` (JTAG/IJTAG insertion through warptap), `jtag_bist.py` (PDL, vectors, JTAG testbench, STIL, SVF), `first_fail.py` (what the bits of the first-failure register are, in the SVF and in what a player printed; standard library only), `apb.py` (the APB register map, block and C header; standard library only), `power_on.py` (the power-on self-test block; standard library only), `repair_store.py` (the repair store block; standard library only) |
| Controller grading | `faultflow_flow.py` (FaultFlow bundle for `grade-controller`) |
| Physical design | `signoff.py` (`harden`, `fix-lef-units`, `macro-signoff`), `openram_flow.py` (`ram-synth`, `init`) |
| Algo engine | `alg_spec.py`, `algos/*.alg`, `fault_primitives.py`, `fault_ram_gen.py`, `algo_engine.py`, `algo_shell.py`, `algo_reporting.py`, `synth_engine.py`, `fsm_harness.py`, `seq_check.py`, `word_oriented.py`, `engine/` |
| Repair, yield, safety | `repair/` (BIRA and BISR), `yieldsim/`, `yield_sweep.py` (the RTL trials), `yield_flow.py` (what the yield commands do, for the CLI and the Tcl shell), `safety/` |

`repair/`, `yieldsim/` and `safety/` are pure packages: each imports only the
standard library and the sibling packages it declares (`yieldsim` may import
`repair`; the other two import nothing from autoMBIST). Data crosses the
boundary as plain dataclasses and dicts.
`tests/software/test_repair_package_boundary.py` enforces this with an import
allow-list.

## Generation pipeline

```{mermaid}
flowchart LR
    S[mbist.yml] --> P["spec.load_spec + controller_builds"]
    P --> A["one config per controller"]
    A --> B["generator.load_config"]
    B --> C["generate_from_config"]
    C --> D["wrapper_template.j2"]
    D --> E["STEM_mbist.v"]
    C -.->|--test| F["saboteur_template.j2 + fault_gen.py"]
    F -.-> G["MEMORY_saboteur.v, faults/, Makefile"]
    C --> H["copy_mbist_rtl: rtl/ALGO/ + repair RTL"]
    C --> I["manifest.render_memory_stub: MEMORY_bbox.v"]
    C --> J["testbench.write_bist_testbench: tb/"]
    C --> K["config.yml snapshot"]
```

`generate` (and the first half of `run`) calls `spec_flow.generate_spec`.
`spec.load_spec` reads `mbist.yml`, reads each memory's model with Yosys
(`macro_reader.py`), and checks every key. `spec.controller_builds` turns each
controller into the config dict the generator takes: the memory's pins and
widths, `topology: shared-bus` and `memories` when the controller tests several
memories, `redundancy` from `repair:` (with the tester-driven `repair_ports`
worked out from the spares), and `programmable`. Each config is written as
`controllers/<controller>/spec_config.yml` and passed to
`generator.generate_from_config`:

1. `load_config` reads the config with a loader that rejects duplicate keys,
   validates every key, and normalizes `ports:` (the flat single-port form or a
   named port map) into `normalized_ports`, one entry per port with a type
   (`rw`, `r` or `w`). Redundancy, shared-bus and `repair_ports:` blocks are
   validated here. Every rule is in {doc}`configuration`.
2. `generate_from_config` checks what depends on the run's options: the port
   shape against the controller's test, `--fault-type port-coupling` against
   the port shape, and the combinations it refuses (redundancy with `--test`,
   and on-chip repair options with an algorithm that does not support them).
3. With `--test`, a second build under `faults/<controller>/`: `fault_gen.py`
   writes random fault masks under `faults/`, and the saboteur template renders
   `<memory_name>_saboteur.v`, a stand-in for the memory that applies them,
   plus a `Makefile` for the fault simulation.
4. It writes the resolved configuration back as `config.yml` in the output
   directory. The snapshot records the run's `algo`, `fault_type` and fault
   options; `simulate`, `add_jtag` and `patterns` read it, and `convert`
   turns it back into a spec.
5. It renders `wrapper_template.j2` into `<stem>_mbist.v`. The stem is
   `memory_name` for a dedicated wrapper and `wrapper_module_name` under
   `topology: shared-bus`; the output directory has the same name.
6. `copy_mbist_rtl` copies the RTL the controller needs: its algorithm's
   directory (`march_prog/` or `march_prog_2p/` for a programmable controller),
   the shared repair modules, and `march_field.sv` when `in_field` is on.
7. Without `--test`, it writes `<memory_name>_bbox.v`, a port-only blackbox of
   the memory for synthesis.
8. `testbench.write_bist_testbench` writes `tb/`: a self-checking testbench, a
   behavioral memory model and `run_tb.sh`. The testbench's timeout comes from
   `testbench.bist_cycle_bound`, an upper bound on the per-algorithm cycle
   model `testbench.bist_cycles`.

`generate_spec` then writes each controller's `manifest.json` through
`manifest.py`: every instance, its parameters and sources, and whether a
synthesis flow should blackbox it (memories) or synthesize it on its own (test
instruments). The file format is in {doc}`reports`. It reads each generated
wrapper's ports with Yosys and writes the MBIST top (`render_top`, one instance
`u_<controller>` per controller), `jtag.yml` (only if none exists),
`build.json` and `report.txt`. When the spec asks for them, it also writes
`<name>_apb.v` and `.h`, `<name>_post.v` and `<name>_store.v`. With `clocks:`, the
top gets a reset release and synchronizers for each clock, and `<name>_store.v` the
link to a self-repair controller on another clock. When each clock has a period,
`constraints.py` renders `<name>.sdc`, and `add_jtag` one with TCK. For a programmable controller, `report.txt`
gives its Yosys cell count next to the same controller built fixed.

### The wrapper template

`wrapper_template.j2` is one template with two bodies, chosen by port count:

- the single-port body (`normalized_ports|length == 1`), for `march-c`,
  `march-raw`, `march-c-plus`, `march-ss`, `march-x`, `mats-plus` and
  `checkerboard`;
- the multi-port body, for `march-1r1w` and `march-2rw`, with per-port remaps
  where repair needs them.

Both bodies instantiate the algorithm's top module as `u_algo_top` and put a
`test_mode` mux between the functional ports and the controller. Code both
bodies need is in macros at the top of the file: `selfrepair_instances()` (the
on-chip analyzer, diagnosis log and self-repair controller),
`shb_state_decls()` and `shb_sequencer_ff()` (the shared-bus sequencer), the
`shb_selfrepair_*` macros (per-memory self-repair under shared-bus) and
`shb_two_port_remaps()` (a two-port memory's remaps under shared-bus). The
`has_*` flags at the top of the file derive every feature gate from the
configuration once.

### Controller RTL

Each fixed algorithm is a directory under `rtl/` with three modules:

| File | Role |
|---|---|
| `<algo>_algo.sv` | Combinational table: `(phase, op_step)` to direction, read or write, expected and write data, last step |
| `<algo>_fsm.sv` | Walks the table over every address; issues memory operations, compares reads, streams `fail_valid`, `fail_addr`, `fail_bitmask` |
| `<algo>_top.sv` | Renames the FSM's memory bus to OpenRAM-style pins |

For the single-port algorithms, `_fsm.sv` and `_top.sv` are rendered by
`sp_controller_gen.py` from `templates/sp_controller_fsm.sv.j2` and
`templates/sp_controller_top.sv.j2`, reading the phase count, phase directions
and use of `addr_lsb` from the table. The rendered files are checked in. The
tables of `march_ss` and `march_c_plus` are themselves rendered from their
`.alg` files by `algo_rtl_gen.py`. The
two-port controllers (`march_1r1w`, `march_2rw`) are hand-written.

The programmable controllers (`march_prog/`, `march_prog_2p/`) have no table: they
read the program from pins. `rtl/march_field.sv` is the in-field test.

The repair modules in `rtl/` are shared by every algorithm:
`repair_remap_row.sv`, `repair_remap_col.sv`, `onchip_row_repair_analyzer.sv`,
`onchip_2d_repair_analyzer.sv`, `onchip_selfrepair_ctrl.sv` and
`onchip_diagnosis_log.sv`. How they are configured and driven is in
{doc}`redundancy`.

### Shared-bus sequencer

Under `topology: shared-bus` the wrapper instantiates the memory once per entry
in `memories:` and one algorithm controller for all of them. A sequencer
between the controller and the memories runs the controller over one memory at
a time; the controller is the same module a dedicated wrapper uses.

```systemverilog
typedef enum logic [1:0] {SHB_IDLE, SHB_RUN, SHB_ADVANCE, SHB_DONE} shb_state_t;
```

- `SHB_RUN` holds the controller's start high while memory `mem_sel_q` runs.
- On the controller's done, `SHB_ADVANCE` drops start for one cycle, which
  returns the controller's FSM to idle, then `SHB_RUN` starts it on the next
  memory.
- `SHB_DONE` holds the aggregate result after the last memory.

In test mode every memory sees the controller's address, data and write enable,
and only memory `mem_sel_q` is enabled. Outside test mode each memory is
connected to its own functional port set (`func_*_<name>`).

With on-chip self-repair, the same four states run one repair sequence
(analyze, decide, verify) per memory instead of one BIST pass. A generate loop
gives each memory its own analyzer, self-repair controller, remaps and, when
configured, diagnosis log; each reads the controller's per-pass done and fail,
so each memory's repair state is separate. The topology is described for users
in {doc}`shared-bus`.

## Simulation

`simulate` (and the second half of `run`) calls `runner.run_simulation`:

1. It reads the output directory's `config.yml` snapshot.
2. It runs `make -C tests/hardware sim` with `SIM=icarus`, the wrapper as
   toplevel, and the snapshot's geometry and algorithm. `tests/hardware/` ships
   inside the package, so this works from an installed copy too. A `--test`
   build adds the saboteur and its fault masks.
3. cocotb runs `tests/hardware/test_mbist.py` against the wrapper and writes
   JUnit XML.
4. `reporting.py` parses the simulator output and the XML into
   `reports/latest.json`, `reports/results.json` and `reports/report.txt`:
   pass or fail, fault coverage under `--test`, per-fault details and the fail
   bitmap.

The memory model is `--model`, else `./<memory_name>.v`, else the behavioral
model in `tb/`. `run` passes each memory's `model:` from the spec as
`--model`. The report format is in {doc}`reports`.

`grade-controller` (and `run --faultflow`) write a FaultFlow bundle
(`faultflow_flow.py`) that synthesizes each test instrument from the manifest
and runs scan ATPG on the controller logic, with the memory blackboxed.

## Test access

`add_jtag` (`jtag_flow.py`) reads `jtag.yml` and the `build.json` it names.
For each branch it collects its controllers' control and status ports from
their `config.yml` snapshots (`testaccess.controller_ports`, prefixed
`<controller>_` as on the MBIST top), then calls warptap through
`testaccess.py` to insert an IEEE 1149.1 TAP. With `access: ijtag` an IEEE 1687
network sits behind it: one SIB per branch, and inside it one SIB and one TDR per
port. warptap runs Yosys and Icarus. `jtag_bist.py` writes the `run_mbist` procedure once as data and
derives the PDL, the TCK vectors, the JTAG testbench, the STIL pattern and the SVF from the same
operation list, one schedule group after another. The SVF starts with scans of its own that close
the network and clear the controls. The pins of a `first_fail` register become one
instrument (`testaccess.jtag_ports`), so that one read shows all of it. `add_jtag` records the
SHA-256 of the netlist, ICL and BSDL in `chip.json`; `patterns` rebuilds the
network from the same build, refuses if a hash differs, and renders new
patterns from `test.yml`. With `access: jtag`, `jtag_flow.split_registers` puts the ports in
data registers, each behind an instruction of its own, `jtag_bist.tdr_ops` turns
the same steps into scans of them, and there is no ICL or PDL. `add_jtag` also defines
`AUTOMBIST_JTAG` in its copy of the MBIST top, which turns on the synchronizers
for the control pins. Files and options are in {doc}`test-access`.

## Algo engine

```{mermaid}
flowchart LR
    A[".alg file"] --> C["march_engine.sv / march_engine_mp.sv"]
    B["fault list"] --> C
    D["fault_primitives.py registry"] --> E["fault_ram_gen.py"]
    E --> F["fault_ram.sv"]
    C --> G["Verilator"]
    F --> G
    G --> H["algo_engine.py"]
    H --> I["CampaignResult"]
    I --> J["algo_reporting.py"]
```

- `alg_spec.py` parses the `.alg` text format into an `AlgSpec` and finds the
  built-ins in `algos/`.
- `fault_primitives.py` describes a fault as `(category, sensitize, effect)`.
  37 of the 43 built-in types are entries in `default_registry()`. Six
  (`SOF`, `AF_NOACC`, `AF_ALIAS`, `CFDS`, `DRF`, `HSD`) do not fit the DSL and
  are fixed code in the template (`FIXED_TYPE_NAMES`). `add_fault_type` in the
  shell registers a new type from the DSL.
- `fault_ram_gen.py` renders a registry into `fault_ram.sv` through
  `templates/fault_ram_template.sv.j2`. The single-port campaign uses the
  checked-in `engine/fault_ram.sv` unless a custom registry is given; the
  two-port campaign renders one.
- `algo_engine.py` compiles the model with either the march engine (algorithm
  front, driven by a `.alg` spec) or a generated harness around your
  controller FSM (FSM front, `fsm_harness.py`), runs one golden pass and one
  pass per fault, and parses each run's `RESULT DETECTED` or
  `RESULT ESCAPED` line. Builds are cached by content hash under
  `AUTOMBIST_ENGINE_CACHE` (default: `autombist-engine-cache` in the OS temp
  directory; `0` disables it). Fault runs execute `AUTOMBIST_FAULT_CONCURRENCY`
  at a time (default 4).
- `synth_engine.py` builds a march test from a target fault set.
- `algo_shell.py` is the interactive shell (`autombist algo`); `autombist test`
  runs one campaign from the command line.
- `algo_reporting.py` writes campaign, comparison-matrix and diagnosis reports
  in Markdown, CSV or JSON.

`src/autombist/engine/README.md` is the engine's reference: the fault-list
grammar, the semantics of every primitive, multi-port syntax and the
shared-controller runner. The user guide is {doc}`algo-shell-guide`.

## Why two engines

1. The simulators differ for structural reasons. `fault_ram.sv` uses
   SystemVerilog queues, `foreach` and `final`, which Icarus does not support.
   The insertion path's saboteur and wrapper are plain synthesizable Verilog
   that cocotb and Icarus run per configuration.
2. The subjects differ. The insertion path always wraps a specific memory with
   its pin names and read latency. `fault_ram.sv` exists to expose a defined
   fault surface and models no particular macro.
3. The questions differ. One checks the RTL you will tape out; the other grades
   an algorithm in principle, and is re-run whenever the algorithm changes.

`tests/integration/test_cross_engine_parity.py` runs the same stuck-at fault
through both engines under March C- and requires the same verdict.

## The multi-port rule

A two-port memory model has one storage array and one fault-record set, read
and written by both ports. Two single-port cores, one per port, would build and
simulate, but a cross-port coupling fault (a write on port 1 disturbing a read
on port 0) can only be observed when both ports resolve against the same state.

- In `fault_ram_template.sv.j2` the array `mem` is declared once,
  unconditionally. With `num_ports=2` the module gains a second port bus and
  each fault record gains victim-port and aggressor-port fields, but both buses
  index the same `mem` and the same fault queue.
- `engine/openram_shim_mp.sv` instantiates exactly one two-port `fault_ram`.
- The insertion path's two-port wrapper and saboteur instantiate the memory
  once and connect every port in `ports:` to that instance (one instance per
  memory under shared-bus). The saboteur's masks are indexed by address in one
  array, whichever port accesses them.

Keep this when adding a port shape: one storage and fault-state array, one
signal bus per port.

## OpenRAM

[OpenRAM](https://github.com/VLSIDA/OpenRAM) is the memory compiler the
project is built around. `ram-synth` runs it from an `openram.yml`, and `init`
writes a starter project.

- Insertion path: the wrapper instantiates your memory by the pin names in
  `ports:`, so an OpenRAM macro needs no
  adapter. The write mask is the `wmask` role; `tie:` drives other extra pins.
- Algo engine: `fault_ram.sv` has its own pin names and a bit-level write mask.
  `engine/openram_shim.sv` and `engine/openram_shim_mp.sv` put an OpenRAM pin
  interface in front of it, expanding OpenRAM's per-byte write mask, so one
  testbench can run against the OpenRAM model and against the fault model.
