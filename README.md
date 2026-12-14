# autoMBIST

[![CI](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml/badge.svg)](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml)
[![Docs](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/docs.yml/badge.svg)](https://ranaumarnadeem.github.io/autoMBIST/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23453213.svg)](https://doi.org/10.5281/zenodo.23453213)

autoMBIST generates memory built-in self-test (MBIST) and repair RTL for SRAM
macros. From a YAML description of a memory it writes a SystemVerilog wrapper
with a march-algorithm controller, optional row and column repair
(tester-driven or on-chip self-repair), and optionally a JTAG/IJTAG
test-access network. It simulates the result with cocotb and Icarus Verilog,
and drives LibreLane to harden designs built from OpenRAM sky130 macros.

A second subsystem grades march algorithms against 43 functional fault
primitives on Verilator, without any memory macro.

- Documentation: https://ranaumarnadeem.github.io/autoMBIST/
- ORConf 2026 talk: [AutoMBIST: An Open-Source MBIST, BIRA, and BISR Generator for OpenRAM Memories](https://www.youtube.com/watch?v=QJLI4zm1mHA)
- License: Apache-2.0

## What it does

| | |
|---|---|
| RTL controllers (`test:` in the spec) | march-c, march-raw, march-c-plus, march-ss, march-x, mats-plus, checkerboard (one port); march-1r1w, march-2rw (two ports) |
| Research engine (`test`, `algo`) | MATS+, March X, March Y, March B, March C-, March C+, March SS, March RAW1, checkerboard, plus a march-test synthesizer |
| Repair | Spare rows and columns; tester-driven repair pins, or on-chip self-repair with diagnosis log, spare retry and a persisted signature |
| Several memories | Any number of controllers in one MBIST top; one controller can test several memories in turn (a shared bus) |
| Programmable MBIST | Load a march test, data background and retention pauses over JTAG after tape-out (`programmable:`); the controller's built-in test runs when nothing is loaded |
| Test access | JTAG TAP + IJTAG network, ICL, BSDL, PDL and STIL, through [warptap](https://github.com/ranaumarnadeem/warptap) |
| Analysis | Fail bitmaps and diagnosis reports, repair yield sweeps, coverage per fault class for an FMEDA |
| Hardening | `harden` drives LibreLane 3.0.5; examples under [`flow/`](flow/) wrap OpenRAM sky130 macros |

autoMBIST delivers RTL and simulation evidence. Timing, DRC and LVS closure
of a chip belong to the physical-design flow.

## Quick start

With [Nix](https://nixos.org/) (flakes enabled), on Linux, WSL or Apple Silicon
macOS:

```bash
git clone https://github.com/ranaumarnadeem/autoMBIST && cd autoMBIST
nix develop                                  # pinned toolchain, autombist on PATH

autombist init --out mbist-demo && cd mbist-demo   # mbist.yml and a sample memory
autombist run mbist.yml                            # generate and simulate every controller
```

`autombist doctor` shows which tools it can find.

You describe your memories and MBIST controllers in one file, `mbist.yml`,
and four commands go from the memory models to tester patterns
([the spec flow](https://ranaumarnadeem.github.io/autoMBIST/spec-flow.html)):

```bash
autombist init --memory macros/sram_a.v --memory macros/sram_b.v   # writes mbist.yml
autombist generate mbist.yml          # every controller, the MBIST top, jtag.yml
autombist add_jtag out/jtag.yml       # JTAG/IJTAG, ICL, BSDL, PDL, STIL, chip.json, test.yml
autombist patterns out/test.yml       # after tape-out: new tests, same chip
```

An old one-memory `config.yml` becomes a spec with `autombist convert config.yml`.

Next: the
[Quickstart](https://ranaumarnadeem.github.io/autoMBIST/quickstart.html) and the
[tutorial](https://ranaumarnadeem.github.io/autoMBIST/example.html).

Without Nix, on Debian or Ubuntu:

```bash
sudo apt-get install iverilog verilator yosys make git python3-venv python3-tk
git clone https://github.com/ranaumarnadeem/autoMBIST && cd autoMBIST
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -e .
python -m pip install "git+https://github.com/ranaumarnadeem/warptap@v0.0.9"   # for add_jtag
```

Tool versions and the physical-design toolchain:
[Installation](https://ranaumarnadeem.github.io/autoMBIST/installation.html).

## Commands

| Command | What it does |
|---|---|
| `init` | Write a starter project, or with `--memory` an MBIST spec from your memories' models |
| `generate` | Every controller in `mbist.yml` (wrapper, RTL, self-checking testbench), the MBIST top and `jtag.yml`; `--test` adds fault-injection builds |
| `add_jtag` / `patterns` | JTAG/IJTAG into the MBIST top: netlist, ICL, BSDL, PDL, vectors, STIL, a JTAG testbench and the chip record / new tester patterns for the recorded chip |
| `convert` | An old one-memory config as a spec |
| `simulate` / `run` | Simulate one generated controller with cocotb + Icarus / generate and simulate every controller |
| `test` / `algo` | Grade a march algorithm against the fault model / interactive research shell |
| `grade-controller` | Grade the controller logic with [faultflow](https://github.com/ranaumarnadeem/faultflow) |
| `yield-sim` / `yield-sweep` / `yield-multiplier` | Repair rate under random defects, on the solver or the RTL; yield with redundancy |
| `safety-report` | Coverage per fault class from a `test` report |
| `ram-synth` | Compile an SRAM macro with OpenRAM |
| `harden` / `fix-lef-units` / `macro-signoff` | LibreLane hardening and its helpers |
| `shell` | Tcl console with the same commands |
| `doctor` / `smoke` | Check the toolchain / run an install check |

Every option: [CLI reference](https://ranaumarnadeem.github.io/autoMBIST/cli-reference.html).

## Fault coverage

Detection (**D**) or escape (**E**) of each fault primitive in
[`src/autombist/engine/faults.example.txt`](src/autombist/engine/faults.example.txt)
(41 records), per research-engine algorithm:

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

March X, checkerboard and March RAW1 (36/41) are covered in
[`src/autombist/engine/README.md`](src/autombist/engine/README.md), with the
semantics of every primitive.

## Documentation

- Users: [Quickstart](https://ranaumarnadeem.github.io/autoMBIST/quickstart.html),
  [Configuring a wrapper](https://ranaumarnadeem.github.io/autoMBIST/configuring.html),
  [Redundancy and self-repair](https://ranaumarnadeem.github.io/autoMBIST/redundancy.html),
  [Test access](https://ranaumarnadeem.github.io/autoMBIST/test-access.html),
  [Programmable MBIST](https://ranaumarnadeem.github.io/autoMBIST/programmable.html),
  [Hardening with LibreLane](https://ranaumarnadeem.github.io/autoMBIST/librelane.html)
- Reference: [CLI](https://ranaumarnadeem.github.io/autoMBIST/cli-reference.html),
  [configuration keys](https://ranaumarnadeem.github.io/autoMBIST/configuration.html),
  [report formats](https://ranaumarnadeem.github.io/autoMBIST/reports.html)
- Developers: [Architecture](https://ranaumarnadeem.github.io/autoMBIST/architecture.html),
  [Development](https://ranaumarnadeem.github.io/autoMBIST/development.html),
  [CONTRIBUTING.md](CONTRIBUTING.md)
- Changes: [CHANGELOG.md](CHANGELOG.md)

## Related tools

| Tool | What it does |
|---|---|
| [faultflow](https://github.com/ranaumarnadeem/faultflow) | ATPG and fault simulation for Yosys gate-level netlists; grades autoMBIST controllers |
| [OpenTestability](https://github.com/ranaumarnadeem/OpenTestability) | SCOAP/COP testability analysis and test point insertion |
| [warptap](https://github.com/ranaumarnadeem/warptap) | IEEE 1149.1 / 1687 test-access insertion, ICL and PDL |

## Citing

Use GitHub's "Cite this repository" button or [CITATION.cff](CITATION.cff).
Releases are archived on Zenodo: cite
[10.5281/zenodo.23453213](https://doi.org/10.5281/zenodo.23453213) for all
versions, or a release's own DOI to pin one.
