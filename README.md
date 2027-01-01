# autoMBIST

[![CI](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml/badge.svg)](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/test.yml)
[![Docs](https://github.com/ranaumarnadeem/autoMBIST/actions/workflows/docs.yml/badge.svg)](https://ranaumarnadeem.github.io/autoMBIST/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23453213.svg)](https://doi.org/10.5281/zenodo.23453213)

autoMBIST generates memory built-in self-test (MBIST) and repair logic for SRAM
macros. You list your memories and their test controllers in one YAML file. It
writes the SystemVerilog for the controllers, optional row and column repair,
and one MBIST top to place in your chip. It can add JTAG access and write the
files a tester needs, and it simulates what it generates with Icarus Verilog.

A second, separate part grades march algorithms against 43 functional fault
types on Verilator. It needs no memory macro.

- Documentation: https://ranaumarnadeem.github.io/autoMBIST/
- ORConf 2026 talk: [AutoMBIST: An Open-Source MBIST, BIRA, and BISR Generator for OpenRAM Memories](https://www.youtube.com/watch?v=QJLI4zm1mHA)
- License: Apache-2.0

## Quick start

With [Nix](https://nixos.org/) (flakes enabled), on Linux, WSL or Apple Silicon
macOS:

```bash
git clone https://github.com/ranaumarnadeem/autoMBIST && cd autoMBIST
nix develop                                        # all tools, and autombist on PATH

autombist init --out mbist-demo && cd mbist-demo   # a sample memory and its mbist.yml
autombist run mbist.yml                            # generate and simulate every controller
```

For your own memories, four commands go from the Verilog models to tester
patterns:

```bash
autombist init --memory macros/sram_a.v --memory macros/sram_b.v   # writes mbist.yml
autombist generate mbist.yml       # controllers, repair logic, the MBIST top, jtag.yml
autombist add_jtag out/jtag.yml    # JTAG or IJTAG access, BSDL, STIL, SVF, chip.json, test.yml
autombist patterns out/test.yml    # after tape-out: new patterns for the same chip
```

Start with the
[Quickstart](https://ranaumarnadeem.github.io/autoMBIST/quickstart.html), then
[the spec flow](https://ranaumarnadeem.github.io/autoMBIST/spec-flow.html).
[Installation](https://ranaumarnadeem.github.io/autoMBIST/installation.html)
covers installing without Nix and the tool versions needed.

## What it does

| | |
|---|---|
| Built-in tests | march-c, march-raw, march-c-plus, march-ss, march-x, mats-plus, checkerboard (one port); march-1r1w, march-2rw (two ports); data backgrounds for shorts inside a word |
| Several memories | Any number of controllers in one MBIST top. One controller can test several memories in turn, and each controller can have its own clock |
| Repair | Spare rows and columns, set from pins by a tester or worked out on the chip (self-repair) |
| Programmable tests | Load another march test after tape-out, over JTAG or APB |
| Access | JTAG TAP with plain JTAG or an IJTAG network, through [warptap](https://github.com/ranaumarnadeem/warptap); an APB register block with a C header for the chip's CPU; a register that says where a memory failed |
| In the field | Self-test at power-on, a stored repair that is reloaded after reset, and a test that keeps the memory's contents (one controller per design) |
| Analysis | Fail bitmaps and diagnosis, repair yield, coverage per fault class for an FMEDA |
| Algorithm research | Nine built-in march algorithms, your own in a text format, and a march-test synthesizer |
| Hardening | Example [LibreLane](https://librelane.org) runs on OpenRAM sky130 macros, in [`flow/`](flow/) |

autoMBIST delivers RTL and simulation results. Timing, DRC and LVS of a chip
belong to the physical-design flow. The generated RTL has not been taped out.

## Fault coverage

Faults detected out of the 41 in
[`faults.example.txt`](src/autombist/engine/faults.example.txt), one of each
type:

| MATS+ (5n) | March Y (8n) | March C- (10n) | March C+ (14n) | March B (17n) | March SS (22n) |
|---|---|---|---|---|---|
| 13 | 23 | 20 | 31 | 23 | 32 |

The table per fault type, and what each fault does, is in
[`src/autombist/engine/README.md`](src/autombist/engine/README.md).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) says how to propose a change, and
[Development](https://ranaumarnadeem.github.io/autoMBIST/development.html) how to
build and test one. Changes per release are in [CHANGELOG.md](CHANGELOG.md).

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
versions, or a release's own DOI for one.
