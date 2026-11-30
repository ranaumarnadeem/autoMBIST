# autoMBIST

[![CI](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml/badge.svg)](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml)
[![Docs](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/docs.yml/badge.svg)](https://ranaumarnadeem.github.io/autoMBIST/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23453213.svg)](https://doi.org/10.5281/zenodo.23453213)

**autoMBIST is an open-source Memory Built-In Self-Test (MBIST) generator with built-in redundancy analysis (BIRA) and built-in self-repair (BISR) for OpenRAM SRAM macros, taken through full RTL-to-GDS on SkyWater sky130 with LibreLane.**

It generates synthesizable MBIST controllers and repair logic around OpenRAM memories, verifies them in cocotb and Icarus Verilog simulation, and doubles as a Verilator-driven research platform for march algorithms and functional memory fault models. It is the open-source counterpart to the memory test and repair features in commercial tools such as Tessent MemoryBIST.

- Documentation: https://ranaumarnadeem.github.io/autoMBIST/
- ORConf 2026 talk: [AutoMBIST: An Open-Source MBIST, BIRA, and BISR Generator for OpenRAM Memories](https://www.youtube.com/watch?v=QJLI4zm1mHA)
- License: Apache-2.0

### At a glance

| | |
|---|---|
| March algorithms built in | Research engine: MATS+, March X, March Y, March B, March C-, March C+, March SS, March RAW1 (13n diagnostic), checkerboard. RTL generator (`generate --algo`): march-c, march-raw, march-x, mats-plus, checkerboard, march-1r1w, march-2rw |
| March test synthesizer | Generates a custom march test covering the selected fault primitives |
| Functional fault primitives | 43 built-in fault types; the shipped fault list grades 41 (see [Fault coverage](#fault-coverage)) |
| Repair | 2D row + column BIRA/BISR, tester-driven or fully autonomous on-chip; a saved repair signature can be reloaded after reset |
| Memory ports | 1RW, 1R1W, 2RW |
| Physical closure | OpenRAM sky130 macros hardened with LibreLane, including self-repair-wrapped macros |
| System proof | Unmodified PicoRV32 boots and runs a program through self-repaired memory |
| Test-access | JTAG/IJTAG wrapping via [warptap](https://github.com/ranaumarnadeem/warptap) |
| Tests | Over 4,400 tests; CI fails below 90% line coverage |
| Reproducible env | `nix develop` from a clone (the flake's devShell; CI runs the test suite inside it) |

## Table of Contents

- [Which subsystem do I want?](#which-subsystem-do-i-want)
- [Redundancy repair (BIRA/BISR) and physical closure](#redundancy-repair-birabisr-and-physical-closure)
- [Quick Start](#quick-start)
- [Fault coverage](#fault-coverage)
- [Command overview](#command-overview)
- [Installation](#installation)
- [Part of an open-source DFT toolchain](#part-of-an-open-source-dft-toolchain)
- [Citing](#citing)
- [FAQ](#faq)
- [Further Documentation](#further-documentation)

## Which subsystem do I want?

**I have a real memory macro and want to MBIST-test it (or grade the
controller against manufacturing faults):** use the classic path —
`autombist generate` → `autombist simulate` (or `autombist run` for both).
Start at [Quick Start](#quick-start).

**I want to design/validate a march algorithm, measure its functional fault
coverage, or check a controller FSM against a fault library — no real memory
macro required:** use the research path — `autombist test` for one-shot
grading, or `autombist algo` for the interactive shell. See the
[Algo-Shell Guide](https://ranaumarnadeem.github.io/autoMBIST/algo-shell-guide.html).

## Redundancy repair (BIRA/BISR) and physical closure

Beyond generating a test wrapper, autoMBIST closes the loop: it wraps a
spare-augmented OpenRAM macro with **redundancy analysis (BIRA)** and
**self-repair (BISR)**, and hardens the result to GDS through the open
[LibreLane](https://github.com/librelane/librelane) flow — a **2D BIRA
solver** (must-repair fixed point + backtracking), external row/column-repair
remaps that need no special macro views, and an **autonomous on-chip
self-repair FSM** (analyze → decide → verify, no tester) covering all seven
of the RTL generator's march algorithms.

How good is a spare budget? `yield-sim` sweeps random defects (single cells,
lines, clusters, word- and bit-line opens, defects in the spares themselves)
through the exact solver; `yield-sweep` does it on the RTL, repairing from what
the BIST actually observed or running the chip's own self-repair and naming why
it fell short of the exact solver; `yield-multiplier` turns either curve into
yield with redundancy for an assumed defect-count distribution. See
[Repair Yield Analysis](https://ranaumarnadeem.github.io/autoMBIST/yield-analysis.html).

```mermaid
flowchart LR
  cfg["config.yml"] --> gen["generator.py"]
  mac["OpenRAM sky130<br/>spare-augmented macro"] --> gen
  gen --> wrap["MBIST wrapper:<br/>march controller<br/>+ on-chip BIRA/BISR<br/>+ row remap"]
  wrap --> sim["cocotb + Icarus:<br/>fault sim + repair loop"]
  wrap --> harden["LibreLane 3.0.5:<br/>RTL to GDS (sky130)"]
  sim --> rep["coverage /<br/>diagnosis reports"]
  harden --> gds["hardened GDS<br/>(DRT 0, top-level LVS clean)"]
```

**Proven RTL-to-GDS closure:** a realistic 3-memory sky130 subsystem
([`flow/multimem/mbist/`](flow/multimem/mbist/)), self-repair wrapped around
every memory, hardens clean in LibreLane 3.0.5 — **0.91 mm² die, 7,189 std
cells, 0 detailed-routing violations, LVS-clean including power**. The same
result holds for march-X and MATS+ wrapping real OpenRAM macros
([`flow/newalgo/`](flow/newalgo/)), and for a real RV32I core (PicoRV32)
booting and running firmware through self-repaired memory
([`flow/soc/`](flow/soc/)).

That "LVS-clean" result is the top-level LibreLane place-and-route closure,
which treats each OpenRAM macro as opaque hard IP — a separate question from
whether the macros' own GDS is DRC/LVS-clean against their own generated
schematics. By OpenRAM 1.2.50's own DRC/LVS, `sky130_sram_32b256w` and
`sky130_sram_32b512w` pass, and `sky130_sram_8b1024w` fails, in OpenRAM's
layout of that shape rather than this project's RTL; see
[`flow/multimem/mbist/README.md`](flow/multimem/mbist/README.md#honest-signoff-caveats).

Full writeup, the BIRA/BISR internals, and the reproducible hardening flow:
[Architecture](https://ranaumarnadeem.github.io/autoMBIST/architecture.html) and the
[demo walkthrough](https://ranaumarnadeem.github.io/autoMBIST/demo.html).

## Quick Start

```bash
# 1. Inside Linux, WSL or Apple Silicon macOS, from the repo root:
nix develop

# 2. Scaffold a starter project in a new directory, and work there
autombist init --out mbist-demo && cd mbist-demo

# 3. Generate the MBIST wrapper + RTL for the memory described in config.yml
autombist generate --config config.yml --out out

# 4. Simulate the generated design with cocotb + Icarus
autombist simulate --out out/<memory_name>

# ...or do steps 3+4 in one shot:
autombist run --config config.yml --out out
```

`<memory_name>` is the `memory_name` field from your config file. Sanity-check
your whole install with `autombist smoke`; check which optional EDA tools
autombist can find on this system with `autombist doctor`. Full walkthrough:
[Quickstart](https://ranaumarnadeem.github.io/autoMBIST/quickstart.html) and
[Example](https://ranaumarnadeem.github.io/autoMBIST/example.html) in the docs.

## Fault coverage

The research path (`test`/`algo`) grades a march algorithm against a
43-primitive functional fault model. Measured detection (**D**) vs escape
(**E**) against `src/autombist/engine/faults.example.txt`, for the 41
primitives in that fault list:

| Fault | MATS+ (5n) | March Y (8n) | March C- (10n) | March C+ (14n) | March B (17n) | March SS (22n) |
|---|---|---|---|---|---|---|
| SA0, SA1 | D | D | D | D | D | D |
| TF0, TF1 | D | D | D | D | D | D |
| WDF0, WDF1 | E | E | E | E | E | D |
| RDF0, RDF1 | D | D | D | D | D | D |
| DRDF0, DRDF1 | E | D | E | D | E | D |
| IRF0, IRF1 | D | D | D | D | D | D |
| SOF | E | D | E | D | D | E |
| AF_NOACC, AF_ALIAS | D | D | D | D | D | D |
| CFIN | D | D | D | D | D | D |
| CFID | E | E | D | D | D | D |
| CFST | D | D | D | D | D | D |
| CFDS (any-read) | E | D | D | D | D | D |
| CFTR0, CFTR1 | D/E | D/E | D | D | D | D |
| CFWD0, CFWD1 | E | E | E | E | E | D |
| CFRD0, CFRD1 | E | E | D | D | D/E | D |
| CFIR0, CFIR1 | E | E | D | D | D/E | D |
| CFDRD0, CFDRD1 | E | E | E | D | E | D |
| DYN_RDF00, DYN_RDF11 | E | E | E | E | E | D |
| DYN_RDF01, DYN_RDF10 | E | D | E | D | D | E |
| DYN_DRDF00, DYN_DRDF11 | E | E | E | E | E | E |
| DYN_DRDF01, DYN_DRDF10 | E | D | E | D | E | E |
| DYN_IRF00, DYN_IRF11 | E | E | E | E | E | D |
| DYN_IRF01, DYN_IRF10 | E | D | E | D | D | E |
| **total** | **13/41** | **23/41** | **20/41** | **31/41** | **23/41** | **32/41** |

Nine built-in march algorithms ship with the research engine. Full
per-primitive semantics, escape rationale, and the three not in the table
above (March X; `checkerboard`, an address-parity test; `march_raw1`, the
13n diagnostic reference for the dynamic fault family below — 36/41 overall,
12/12 on the dynamic types specifically, by design):
[`src/autombist/engine/README.md`](src/autombist/engine/README.md).

## Command overview

| Command | What it does |
|---|---|
| `init` | Scaffold a starter `config.yml` + `openram.yml` + `Makefile` |
| `generate` | Emit MBIST wrapper RTL and a standalone self-checking BIST testbench (+ fault injection with `--test`) |
| `wrap-test-access` | Wrap the control/status ports with a JTAG/IJTAG network; emits ICL and the BSDL its `AccessLink` names, a `run_mbist` PDL procedure, the same pattern as STIL for a tester (`--emit-stil`), and a testbench running the BIST over JTAG |
| `simulate` | Run cocotb + Icarus against a `generate`d output directory |
| `run` | `generate` + `simulate` (+ optional `--faultflow`) in one shot |
| `test` | Grade a march algorithm or controller FSM against the functional fault DSL |
| `safety-report` | Coverage per fault class from a `test` campaign report, as evidence for a safety analysis; diagnostic coverage with `--failure-rates` |
| `algo` | Interactive research shell — register algorithms/faults, run campaigns, export reports |
| `grade-controller` | [faultflow](https://github.com/ranaumarnadeem/faultflow) scan-ATPG structural grading of the controller logic |
| `yield-sim` / `yield-sweep` / `yield-multiplier` | Repair-rate sweeps on the fail bitmap or the RTL (including the chip's own self-repair), and yield with redundancy for assumed defect statistics |
| `ram-synth` | Synthesize an SRAM macro through OpenRAM from a config |
| `harden` | Drive LibreLane RTL-to-GDS hardening |
| `fix-lef-units` / `macro-signoff` | LibreLane pre-flight and per-macro DRC/LVS signoff helpers |
| `shell` | Tcl-native alternative console (EDA-style `-flag value` syntax) |
| `doctor` / `smoke` | Report which EDA tools are on `PATH` / run an install sanity check |

Multi-port memories (`march-1r1w`, `march-2rw`) use a named `ports:` map
instead of the flat single-port form — full config shapes, port-coupling
faults, and cross-port fault-campaign syntax:
[Multi-Port Memory Guide](https://ranaumarnadeem.github.io/autoMBIST/multi-port-guide.html).
Every command's full flags: [CLI Reference](https://ranaumarnadeem.github.io/autoMBIST/cli-reference.html).

## Installation

> **Platform.** `autombist generate` and config/algorithm-spec tooling run
> anywhere Python 3.10+ runs. Everything that invokes a simulator or synthesis
> tool (`simulate`, `run`, `test`, `algo`'s `run`/`compare_algo`,
> `grade-controller --run`) needs the Unix EDA toolchain: Linux, WSL, or Apple
> Silicon macOS through Nix (CI runs the full test suite on Linux and macOS).
> The physical-design flow is tested on Linux only.

Recommended — [Nix](flake.nix) pins the exact toolchain CI uses and puts the
`autombist` CLI on `PATH` immediately, no separate `pip install` step:

```bash
nix develop
```

Without Nix, from the repository root:

```bash
sudo apt-get install iverilog verilator yosys
python -m pip install -e .
```

Full details, including the physical/signoff toolchain:
[Installation](https://ranaumarnadeem.github.io/autoMBIST/installation.html).

## Part of an open-source DFT toolchain

| Tool | What it does |
|---|---|
| [faultflow](https://github.com/ranaumarnadeem/faultflow) | ATPG and fault simulation for Yosys gate-level netlists; grades autoMBIST controllers |
| [OpenTestability](https://github.com/ranaumarnadeem/OpenTestability) | SCOAP/COP testability analysis and test point insertion |
| **autoMBIST** | MBIST, BIRA and BISR generation for OpenRAM memories |
| [warptap](https://github.com/ranaumarnadeem/warptap) | IEEE 1149.1 / 1687 test-access insertion, ICL and PDL |

## Citing

If you use autoMBIST in research, use the "Cite this repository" button on GitHub or the metadata in [CITATION.cff](CITATION.cff). Every release is archived on Zenodo: cite [10.5281/zenodo.23453213](https://doi.org/10.5281/zenodo.23453213) for the software as a whole (it resolves to the latest version), or a release's own DOI from that page to pin one version.

## FAQ

**Is there an open-source MBIST generator for OpenRAM?**
Yes. autoMBIST takes an OpenRAM-style SRAM macro and a config file describing its pins, and generates the MBIST controller, wrapper and optional BIRA/BISR repair logic as synthesizable Verilog.

**Which march algorithms does autoMBIST support?**
The research engine has nine built in: MATS+, March X, March Y, March B, March C-, March C+, March SS, March RAW1 and a checkerboard test. The RTL generator (`autombist generate --algo`) emits controllers for march-c, march-raw, march-x, mats-plus, checkerboard, march-1r1w and march-2rw. The march synthesizer can also generate a custom test for a chosen set of fault primitives.

**Can autoMBIST repair faulty memory cells?**
Yes. It supports 2D row and column redundancy with built-in redundancy analysis and self-repair, either driven by a tester or fully autonomous on chip.

**Does it work with sky130 and LibreLane?**
Yes. Subsystems built from OpenRAM sky130 macros, including self-repair-wrapped ones, have been hardened through LibreLane. The macros are treated as hard IP at that level; see the signoff caveats above.

**How do I access the MBIST controller from JTAG?**
With `autombist wrap-test-access`, which uses warptap to wrap the MBIST control and status ports in an IEEE 1687 IJTAG network behind an IEEE 1149.1 TAP. It also writes a PDL procedure that runs the BIST and a testbench that plays it over JTAG.

## Further Documentation

This README covers install and orientation. For everything else, see the
published docs site:

- [Architecture](https://ranaumarnadeem.github.io/autoMBIST/architecture.html) — how the two
  subsystems are structured internally, and how the pieces fit together.
- [CLI Reference](https://ranaumarnadeem.github.io/autoMBIST/cli-reference.html) — flag-by-flag
  reference for every command.
- [Algo-Shell Guide](https://ranaumarnadeem.github.io/autoMBIST/algo-shell-guide.html) — the
  `test`/`algo` research subsystem in full.
- [Multi-Port Memory Guide](https://ranaumarnadeem.github.io/autoMBIST/multi-port-guide.html) —
  `march-1r1w`/`march-2rw` config shapes and port-coupling faults.
- [Diagnosis / Fail-Bitmap Reports](https://ranaumarnadeem.github.io/autoMBIST/diagnosis-reports.html) —
  reading generated coverage/diagnosis reports.
- [Repair Yield Analysis](https://ranaumarnadeem.github.io/autoMBIST/yield-analysis.html) —
  repair-rate sweeps, the yield multiplier, defect models and their calibration.
- [Using the Safety Report in an FMEDA](https://ranaumarnadeem.github.io/autoMBIST/safety-report.html) —
  measured coverage per fault class, the inputs you must supply, and what it does
  not cover.
- [OpenROAD / LibreLane Macro Integration](https://ranaumarnadeem.github.io/autoMBIST/openroad-macro-integration.html) —
  how an SRAM plugs into the hard-macro flow.
- [Demo](https://ranaumarnadeem.github.io/autoMBIST/demo.html) — a one-command,
  zero-to-result walkthrough covering both subsystems and the hardening flow.
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — development setup, test markers, and
  how to submit changes.

Some features listed in [CHANGELOG.md](CHANGELOG.md) are not yet on the docs site.
