---
og:description: "autoMBIST generates memory built-in self-test (MBIST), redundancy analysis (BIRA) and self-repair (BISR) RTL for OpenRAM SRAM macros, verifies it in simulation, wraps it in JTAG/IJTAG test access, and includes a march-algorithm research engine."
myst:
  html_meta:
    "description": "autoMBIST generates memory built-in self-test (MBIST), redundancy analysis (BIRA) and self-repair (BISR) RTL for OpenRAM SRAM macros, verifies it in simulation, wraps it in JTAG/IJTAG test access, and includes a march-algorithm research engine."
---

# autoMBIST

autoMBIST generates memory built-in self-test (MBIST) logic for SRAM macros. From
a YAML spec that names your memories' Verilog models and the controllers that
test them, it writes a synthesizable wrapper per controller with a march-test
controller, optional redundancy analysis and repair (BIRA/BISR), a
self-checking testbench, and an MBIST top around them. A second step inserts a
JTAG/IJTAG test-access network and writes the files a tester needs. It targets
[OpenRAM](https://github.com/VLSIDA/OpenRAM) macros and any macro with the same
pin shape; the example designs under `flow/` harden with
[LibreLane](https://librelane.org) on SkyWater sky130.

autoMBIST is Apache-2.0 licensed. Source:
[github.com/ranaumarnadeem/autoMBIST](https://github.com/ranaumarnadeem/autoMBIST).

## Two subsystems, one CLI

| | Wrapper generator | Research engine |
|---|---|---|
| Input | `mbist.yml` naming the memories and their controllers | Memory geometry, a fault list, a march algorithm |
| Commands | `generate`, `simulate`, `run`, `add_jtag`, `patterns`, `grade-controller`, `yield-sweep` | `test`, `algo`, `safety-report`, `yield-sim` |
| Output | Synthesizable RTL, testbenches, reports | Fault coverage per algorithm and fault type |
| Simulator | Icarus Verilog with cocotb | Verilator |
| Needs a macro model | Yes (or the behavioral model `generate` writes) | No |

The two are independent. Use the research engine to choose or design a march
algorithm against the functional fault model; use the generator to put an
algorithm in silicon around a memory macro. {doc}`architecture` explains how
they are built and why they are separate.

## What the generator produces

For each controller in `mbist.yml`, `autombist generate mbist.yml` writes
`out/controllers/<controller>/<memory_name>/`:

| Output | What it is |
|---|---|
| `<memory_name>_mbist.v` | The wrapper: functional port, `test_mode` mux, `bist_start`/`bist_done`/`bist_fail` |
| `<algo>/` | The march controller RTL for the controller's `test:` |
| Repair RTL | Row and column remaps, on-chip analyzers and the self-repair sequencer, when the controller has `repair:` |
| `<memory_name>_bbox.v` | A port-only blackbox of the memory, for synthesis |
| `tb/` | A self-checking Icarus testbench, a behavioral memory model and `run_tb.sh` |
| `config.yml` | A snapshot of the resolved configuration |
| `manifest.json` | Which instances to blackbox and which to grade, for downstream tools |

It also writes the MBIST top `out/<name>.v`, one instance per controller, and
`out/jtag.yml`, the proposed test-access network. With `--test` it builds each
controller again under `out/faults/` with a fault-injection saboteur, fault
masks and a Makefile, and `simulate` reports how many of the injected faults
the BIST detected. `add_jtag` inserts an IEEE 1149.1 TAP and IEEE 1687 network
into the MBIST top, with ICL, BSDL, a `run_mbist` PDL procedure, JTAG vectors,
STIL and a JTAG testbench; `patterns` writes new patterns for the same chip
after tape-out. {doc}`reports` lists every file and format.

## Supported memories and features

| Area | Supported |
|---|---|
| RTL algorithms (a controller's `test:`) | `march-c` (default), `march-raw`, `march-c-plus`, `march-ss`, `march-x`, `mats-plus`, `checkerboard`, `march-1r1w`, `march-2rw` |
| Memory ports | One read/write port; two-port 1R1W (`march-1r1w`) and 2RW (`march-2rw`) |
| Topology | One controller per memory, or one controller shared by several memories of one type |
| Repair | Spare rows and columns; tester-driven repair pins, or on-chip self-repair with no tester; column-muxed macros (`words_per_row`) |
| On-chip extras | Diagnosis log, spare retry, deferred two-pass analyzer, reloadable repair signature |
| Data backgrounds | Repeat the whole test under several data words, to find shorts between the bits of a word (`data_backgrounds:`); see {doc}`configuring` |
| In-field test | Test a memory while the chip is in use and keep its contents (`in_field:`); see {doc}`in-field` |
| Programmable MBIST | Load a march test, data background and retention pauses after tape-out (`programmable:`); see {doc}`programmable` |
| Test access | JTAG TAP + IJTAG network through [warptap](https://github.com/ranaumarnadeem/warptap) |
| Research engine | 43 built-in functional fault primitives; nine built-in march algorithms; a custom algorithm format; a march-test synthesizer |
| Analysis | Repair-yield sweeps on the bitmap or the RTL, yield with redundancy, safety-analysis coverage reports |

The march-test synthesizer builds a march test from the fault model instead of
grading one you wrote. For an 8x8 memory it produces a test of 27n in 14 elements at the default memory init value of 1,
covering all 37 targeted fault types; at init 0 it is 28n and leaves one of
them uncovered. See {doc}`algo-shell-guide`.

## Hardened examples

The repository's [`flow/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow)
directory holds designs taken through LibreLane 3.0.5 on sky130:

- [`flow/multimem/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/multimem):
  three OpenRAM sky130 macros of different sizes, each in an on-chip
  self-repair wrapper, on one bus. The top-level run has 0 detailed-routing
  violations and is LVS clean including power; the macros are treated as hard
  IP. {doc}`example` builds this design step by step.
- [`flow/newalgo/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/newalgo):
  `march-x` and `mats-plus` self-repair wrappers around OpenRAM macros.
- [`flow/soc/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/soc):
  an unmodified PicoRV32 RV32I core running a program from two self-repair
  wrapped memories. Repair runs at power-on with the CPU held in reset; the
  program's loads and stores then go through the repaired path.

The macros' own DRC/LVS is OpenRAM's responsibility and is checked separately;
see {doc}`librelane`.

## Where to go next

New users:

1. {doc}`installation`: the Nix dev shell or a manual install.
2. {doc}`quickstart`: generate, simulate and inject faults into one memory,
   then grade algorithms in the research shell.
3. {doc}`example`: a three-memory self-repairing sky130 subsystem, from
   the spec to the hardening hand-off.

Writing a spec for your own memories: {doc}`spec-flow` and {doc}`configuring`,
then {doc}`redundancy`, {doc}`multi-port-guide`, {doc}`shared-bus` and
{doc}`test-access`. Every option is in {doc}`cli-reference` and every spec
key in {doc}`configuration`.

Changing autoMBIST itself: {doc}`architecture`, {doc}`development` and
{doc}`extending`. Current limits are in {doc}`known-issues`; planned work in
{doc}`roadmap`.

## Project status

autoMBIST is a research and demonstration tool, not a replacement for a
commercial MBIST product. The generated RTL is simulated and hardened in the
examples above; it has not been taped out. Release notes are in
[CHANGELOG.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CHANGELOG.md).
To cite autoMBIST, use
[10.5281/zenodo.23453213](https://doi.org/10.5281/zenodo.23453213) (all
versions) or the DOI of a specific release.

```{toctree}
:hidden:
:caption: Getting started

installation
quickstart
example
```

```{toctree}
:hidden:
:caption: User guide

spec-flow
configuring
redundancy
multi-port-guide
shared-bus
test-access
apb-access
power-on
repair-store
in-field
programmable
algo-shell-guide
diagnosis-reports
yield-analysis
safety-report
librelane
```

```{toctree}
:hidden:
:caption: Reference

cli-reference
configuration
reports
```

```{toctree}
:hidden:
:caption: Developer guide

architecture
development
extending
known-issues
roadmap
```
