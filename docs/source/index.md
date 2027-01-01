---
og:description: "autoMBIST generates memory built-in self-test (MBIST), redundancy analysis (BIRA) and self-repair (BISR) RTL for OpenRAM SRAM macros, verifies it in simulation, wraps it in JTAG/IJTAG test access, and includes a march-algorithm research engine."
myst:
  html_meta:
    "description": "autoMBIST generates memory built-in self-test (MBIST), redundancy analysis (BIRA) and self-repair (BISR) RTL for OpenRAM SRAM macros, verifies it in simulation, wraps it in JTAG/IJTAG test access, and includes a march-algorithm research engine."
---

# autoMBIST

autoMBIST generates memory built-in self-test (MBIST) logic for SRAM macros.
You write one YAML file, `mbist.yml`, that names your memories' Verilog models
and the controllers that test them. autoMBIST writes a synthesizable wrapper for
each controller, with optional repair, a testbench, and one MBIST top around
them all. A second step adds JTAG access and writes the files a tester needs.

It is made for [OpenRAM](https://github.com/VLSIDA/OpenRAM) macros and works with
any memory that has a clock, an address, data in and out, a write enable and a
chip select. autoMBIST is Apache-2.0 licensed; the source is at
[github.com/ranaumarnadeem/autoMBIST](https://github.com/ranaumarnadeem/autoMBIST).

## Where to start

| You want to | Read |
|---|---|
| Try it | {doc}`installation`, then {doc}`quickstart` |
| See a whole design, from the spec to the hardening hand-off | {doc}`example` |
| Write a spec for your own memories | {doc}`spec-flow`, then {doc}`configuring` |
| Look up a key, an option or an output file | {doc}`configuration`, {doc}`cli-reference`, {doc}`reports` |
| Compare march algorithms | {doc}`algo-shell-guide` |
| Know what it can't do | {doc}`known-issues` |
| Change autoMBIST itself | {doc}`development`, {doc}`architecture`, {doc}`extending` |

## What it can do

| Area | Supported | Guide |
|---|---|---|
| Built-in tests (`test:`) | `march-c` (default), `march-raw`, `march-c-plus`, `march-ss`, `march-x`, `mats-plus`, `checkerboard`; `march-1r1w` and `march-2rw` for two ports | {doc}`configuring` |
| Memory ports | One read/write port, one read and one write port, or two read/write ports | {doc}`multi-port-guide` |
| Byte writes | The memory's write mask as a pin of the MBIST top | {doc}`configuring` |
| Several memories | Any number of controllers in one MBIST top; one controller can test several memories of one type in turn | {doc}`shared-bus` |
| Several clocks | Each controller on `clk` or on a clock of its own (`clocks:`) | {doc}`spec-flow` |
| Shorts between the bits of a word | The whole test repeated with several data words (`data_backgrounds:`) | {doc}`configuring` |
| Repair | Spare rows and columns, set from pins by a tester or worked out on the chip; column-muxed memories; diagnosis log, spare retry, saved repair | {doc}`redundancy` |
| JTAG | TAP with plain JTAG or an IJTAG network; BSDL, STIL for a tester and SVF for a JTAG cable, and ICL and PDL for IJTAG, through [warptap](https://github.com/ranaumarnadeem/warptap) | {doc}`test-access` |
| Tests from the chip's own CPU | An APB register block and its C header (`apb:`) | {doc}`apb-access` |
| Where a memory failed | A register with the first failing memory, address and bits (`first_fail:`), read over JTAG, APB or pins | {doc}`configuring` |
| Test at power-on | Every controller runs after reset, in groups, with a time limit (`power_on:`) | {doc}`power-on` |
| Repair kept through a reset | The repair saved to and loaded from the chip's rewritable memory (`repair_store:`) | {doc}`repair-store` |
| Test while the chip is in use | A test that keeps the memory's contents (`in_field:`), on one controller per design | {doc}`in-field` |
| New tests after tape-out | Load a march test, a data background and pauses (`programmable:`) | {doc}`programmable` |
| Algorithm research | 43 fault types, nine built-in march algorithms, your own algorithms and fault types, a march-test synthesizer | {doc}`algo-shell-guide` |
| Analysis | Fail bitmaps and diagnosis, repair yield, coverage per fault class | {doc}`diagnosis-reports`, {doc}`yield-analysis`, {doc}`safety-report` |

## Two parts, one command

The **generator** (`init`, `generate`, `simulate`, `run`, `add_jtag`,
`patterns`) reads `mbist.yml` and writes RTL, testbenches and tester files. It
simulates with Icarus Verilog and cocotb.

The **research engine** (`test`, `algo`) grades a march algorithm against a list
of faults on a memory model that can inject them. It needs a memory size, not a
macro, and runs on Verilator. Use it to choose an algorithm. Its synthesizer
builds a march test from the fault types you want covered: for an 8x8 memory,
27n in 14 elements at the default memory init value of 1, covering all 37 targeted
fault types; at init 0 it is 28n and leaves one of them uncovered.

The two don't depend on each other. {doc}`architecture` explains both.

## Hardened examples

The repository's [`flow/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow)
directory holds designs taken through [LibreLane](https://librelane.org) 3.0.5 on
SkyWater sky130:

- [`flow/multimem/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/multimem):
  three OpenRAM macros of different sizes, each with on-chip self-repair.
  The top-level run has 0 detailed-routing violations and is LVS clean including
  power. {doc}`example` builds this design step by step.
- [`flow/newalgo/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/newalgo):
  `march-x` and `mats-plus` self-repair wrappers around OpenRAM macros.
- [`flow/soc/`](https://github.com/ranaumarnadeem/autoMBIST/tree/main/flow/soc):
  a PicoRV32 RV32I core running a program from two self-repair wrapped memories.
  Repair runs at power-on with the CPU held in reset.

These runs treat the macros as finished blocks. A macro's own DRC and LVS are
checked separately; see {doc}`librelane`.

## Status

autoMBIST is a research and demonstration tool, not a replacement for a
commercial MBIST product. The generated RTL is simulated, and hardened in the
examples above. It has not been taped out. Release notes are in
[CHANGELOG.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CHANGELOG.md),
open work in {doc}`roadmap`. To cite autoMBIST, use
[10.5281/zenodo.23453213](https://doi.org/10.5281/zenodo.23453213) (all versions)
or the DOI of one release.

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
