# Changelog

All notable changes to autoMBIST are documented here, in roughly [Keep a
Changelog](https://keepachangelog.com/) style, grouped by theme rather than
by individual commit.

From 0.9.0 on, fixes, small features and lifted limits raise the last number
(0.9.1, 0.9.2, and 0.9.10 after 0.9.9). The middle number changes only for a very big feature.
An entry that needs a change on your side says so at its top, whatever its number.

## [Unreleased]

### Added

- `add_jtag` and `patterns` also write the run as an SVF file, `<top>_run_mbist.svf`. A JTAG
  player such as OpenOCD sends it through a USB cable, so you can run the memory test on a
  chip or an FPGA board without a tester. Each check has a comment that names its controller,
  and the file clears what an interrupted run left behind. The chip's clocks must be running:
  the file waits in seconds. `patterns` writes it for chips made with earlier versions too.
- `add_jtag` and `patterns` say when they assume a clock period in the STIL and the SVF.
- `first_fail: true` on a controller in `mbist.yml`: a register keeps the first wrong read of
  a test, so a bad chip says which memory failed, at which address and in which bits. With
  several memories on the controller, it also says which of them failed. Read it over JTAG,
  over APB or from pins, also after the power-on self-test. It is off by default, and
  without it every generated file stays the same.
- Byte writes: a memory's write mask, `wmask0` on an OpenRAM macro, becomes a pin of the MBIST
  top, so your logic can write one byte of a word. Every test still writes whole words.
  Leave out the `tie:` for the mask to get the pin; before, `generate` refused that. With the
  `tie:` nothing changes. `wmask` in `ports:`, `write_size` and `wmask_active_low` describe a mask
  under another name. Not together with spare columns.
- `autombist first-fail`, and `first_fail` in the Tcl shell: turns the line and the value
  OpenOCD prints at a failed check of that register into the memory, the address and the bits.

### Changed

- `init --memory` no longer ties a write mask. It writes a comment that names the new pin and
  shows the `tie:` line for a design that only writes whole words.

## [0.9.5] - 2026-12-31

**Upgrading:** outside the Nix package, `add_jtag` with `access: ijtag` now needs warptap
0.0.9 or later. A chip made with 0.9.5 and `access: ijtag` needs 0.9.5 or later for
`patterns`; chips made before still work.

### Added

- The Tcl shell has `yield_sim`, `yield_sweep` and `yield_multiplier`, with the options of
  the command-line versions. Each returns the path of its report, so
  `yield_multiplier -report [yield_sweep ...]` works. (#85)

### Changed

- `yield-sweep` runs several trials at once, with and without `--self-repair`. Each worker
  has its own build, and the report is the same as from a run one by one. In one
  measurement 8 trials took 21 s with 4 workers and 70 s with one.
  `AUTOMBIST_SWEEP_WORKERS` sets the number, as for `yield-sim`; the default is the CPU
  count, at most 8. (#84)
- `add_jtag` needs warptap 0.0.9 or later with `access: ijtag` too, for the fix below. The
  Nix package has it.

### Fixed

- With `access: ijtag`, the BSDL names the register that `IJTAG_ACCESS` selects,
  `IJTAG_NETWORK`, with its length after a reset. Without it UrJTAG dropped the
  instruction. The netlist is the same, and `patterns` still works on a chip made before.

## [0.9.4] - 2026-12-29

**Upgrading:** `add_jtag` now makes other data registers for a design with `access: jtag`
that has programs, repair values, a diagnosis log or an in-field pattern. Keep the
`chip.json` of a chip you already made: `patterns` rebuilds that chip as it was.
`generate` now switches on `access: jtag` in a new `jtag.yml`. For the IJTAG network
with its ICL and PDL, change that line to `access: ijtag`. A `jtag.yml` you already have
is not touched, and without an `access:` line it still means IJTAG.
A `mbist.yml`, `jtag.yml` or `test.yml` with a name given twice is now refused. If yours is,
the first of the two was never used: rename one and run the command again.

### Fixed

- Two memories with the same name in `mbist.yml` are refused, with the line number.
  `generate` used to keep the last one and leave the first out of the MBIST without a
  word. The same goes for any other key given twice in `mbist.yml`, `jtag.yml` or
  `test.yml`.
- An unfilled template such as `name: {{ chip }}` in `jtag.yml`, `openram.yml` or an old
  config is reported as a YAML error with its line. It used to end in a Python traceback.

### Changed

- The `jtag.yml` that `generate` writes offers plain JTAG and the IJTAG network, with
  plain JTAG switched on. The IJTAG network itself is unchanged.
- `autombist doctor` warns about a warptap older than 0.0.9, which plain JTAG needs.
- Plain JTAG (`access: jtag`) is much faster. A branch's one-bit controls and results are
  in a register of their own, apart from its data, and one scan serves a whole schedule
  group. Eight programmable controllers run together in 275 TCK cycles where 0.9.3 took
  6,784. Chips made with an earlier version also get the shorter patterns from `patterns`.
- The controllers of a schedule group start on the same TCK edge with `access: jtag`. They
  used to start a few TCK cycles apart.

### Added

- Timing constraints: `generate` writes `<name>.sdc` and `add_jtag`
  `<top>_test_access.sdc`, with each clock, TCK, and a line saying that they are unrelated.
  They need a period for every clock in `clocks:`. A design on `clk` alone can list it there.
- `access: jtag` takes any number of branches. The limit was 12. When the TAP's 12 free
  instructions are too few, one register holds every controller's controls, and
  neighbouring branches share data registers.

## [0.9.3] - 2026-12-25

### Added

- `repair_store:` works with self-repair controllers on another clock than `clk`. `generate`
  used to refuse them. Each one gets a small block between the clocks, which loads
  the repair with one pulse on the controller's clock and lets the store see only a finished
  repair. There are no new keys or pins, and the stored record keeps its layout. A design
  with all of these controllers on `clk` gets the same Verilog as before.

### Fixed

- A controller named `apb`, `post` or `store` is refused when the MBIST top has its block of
  that name. The top used to get two instances with one name, which no tool accepts.

## [0.9.2] - 2026-12-24

### Changed

- The documentation was checked against the code and rewritten where it was wrong,
  repeated or hard to follow. The README is shorter, and `TODO.md` is gone: open work
  is in the roadmap.

### Fixed

- `simulate` and `run` finish on a controller with several memories and on-chip repair.
  They used to wait forever, because the simulation left `self_repair_start` undriven.
  The hardware was not affected.
- The Tcl shell's `help` lists `add_jtag` and `patterns`.
- The examples in `simulate --help` and `grade-controller --help` use the directories
  `generate` writes.

## [0.9.1] - 2026-12-23

**Upgrading from 0.9.0:** in a design `add_jtag` generates from now on, TRST takes a controller
out of test mode on its clock's second edge, no longer at once. With that clock
stopped, use the chip reset. Chips already made are not affected.

### Added

- A clock per controller: `clocks:` and `clock:` in `mbist.yml`. The MBIST top
  gets one input per clock and releases `rst_n` on each; the JTAG runs, the STIL,
  the PDL, the ICL and the testbench use every clock. The APB and power-on
  blocks reach a controller on another clock through synchronizers; the repair
  store needs its controllers on `clk`. A spec without `clocks:` gets none of
  this logic. See `docs/source/spec-flow.md`.
- The APB C header (`apb:`) has the words of each test a programmable
  controller can load: its own test and every test in `fits:`, with the
  test's pause and a cycle limit for the CPU's timeout. `build.json` lists
  them under `apb.programs`. The RTL is unchanged. See `docs/source/apb-access.md`.
- On a chip with an APB block, `patterns` also writes `<name>_programs.h`: the
  words, background, pause and cycle limit of each test `test.yml` loads, so
  the CPU can run a test written after tape-out.

### Fixed

- The one-bit JTAG controls (`test_mode`, `bist_start` and the others) went from TCK
  into the controllers with no synchronizer, which was safe only with the
  functional clocks stopped, as in the STIL. Each now has two flops on its
  controller's clock, about 3 cells. Without `add_jtag` the hardware is unchanged, and
  the patterns are the same. `patterns` still takes the `chip.json` of earlier versions.
- `add_jtag` refused a design in which two controllers test the same memory
  model, with "duplicate Verilog source filename".
- The `pause_cycles` example in `docs/source/programmable.md` did not fit the
  default 16-bit pause counter.
- `<NAME>_REG(offset)` in the APB C header no longer gives an
  int-to-pointer-cast warning on a 64-bit compiler.

## [0.9.0] - 2026-12-21

**Upgrading from 0.8.1: breaking.** The command line now works from an MBIST spec. A design is
described in one file, `mbist.yml`, and `generate`, `run` and `yield-sweep`
take it as their argument. To move an existing project:

```bash
autombist convert config.yml          # writes mbist.yml: same memory, same controller
autombist generate mbist.yml          # was: generate --config config.yml --algo ...
autombist add_jtag out/jtag.yml       # was: wrap-test-access --manifest ... --emit-icl --emit-stil
autombist patterns out/test.yml       # was: program ..., wrap-test-access --program ...
```

The generated controller is the same hardware; its module name becomes
`<name>_<controller>` and its files move to `out/controllers/<controller>/`.

### Removed
- `wrap-test-access`. Use `add_jtag`, which writes the netlist, ICL, BSDL, PDL,
  vectors, STIL and JTAG testbench every time. To insert into your own design
  or a synthesized netlist, give `top:` and `sources:` in `jtag.yml`.
  `--bist-cycles` has no replacement: the run length always comes from the
  controller's test.
- `program`. A programmable controller's test is set in `test.yml` and loaded
  by the patterns `patterns` writes.
- `generate --config`, `--algo` and `--emit-manifest`; `run --config`,
  `--algo`, `--emit-manifest` and `--model`; `yield-sweep --config`. A
  controller's test is `test:` in the spec, a memory's model is `model:`, and
  `generate` always writes each controller's `manifest.json`.
- `init` no longer writes `config.yml`.
- The `test_access` block of `manifest.json` is no longer written by any
  command; `chip.json` records the JTAG network instead.

### Added
- `repair_store:` in `mbist.yml`: a block in the MBIST top that keeps the
  on-chip repair in the chip's rewritable memory (flash, MRAM, EEPROM). It
  loads the repair after a reset, before the power-on self-test, and saves a
  new one only when asked, then reads it back. Pins and APB registers;
  `out/<name>_store.v`. Off by default.
- `onchip_repair_output: true` in a `repair:` block: the repair on-chip
  self-repair worked out, on output pins and over JTAG and APB, packed as the
  load pins of `onchip_repair_persistence` take it. Store it, load it after a
  reset, and the memory is repaired with no self-repair run.
  `autombist.repair.decode_repair` says which rows and columns it replaces.
- `reset: sync` in `mbist.yml`: every flop of the generated controllers, repair
  blocks and power-on self-test resets on a clock edge, for targets with no asynchronous reset,
  such as the LUT flops of many FPGA fabrics. The default, `async`, generates
  the same RTL as before.
- `fail_ports: true` on a controller in `mbist.yml`: each failing read's address
  and wrong bits on the wrapper's ports (`bist_fail_valid`, `bist_fail_addr`,
  `bist_fail_bitmask`), without on-chip self-repair. A controller with several
  memories has one `bist_fail_valid_<memory>` each. Off by default.
- `data_backgrounds:` on a fixed controller in `mbist.yml`: one BIST runs the whole
  test once per data background, so it finds shorts between two bits of a word,
  which the solid words of every fixed test miss. `auto` derives the words from
  `data_width`; a list gives them. With `fail_ports: true` the wrapper also says
  which background each failing read ran under (`bist_fail_background`). Absent,
  the generated RTL is the same as before.
- Documentation: use `read_latency: 0` for a memory whose read port is always
  enabled, such as many FPGA block RAMs. At `read_latency: 1` the two-port tests
  compare a second read, made while nothing is written, and miss a read that a
  write on the other port disturbs.
- Power-on self-test: `power_on:` in `mbist.yml` adds a block to the MBIST top
  that runs every controller after reset, with no tester and no CPU. A
  controller with on-chip self-repair runs that sequence, so its repair is in
  place when `post_done` rises. Controllers can be grouped to limit power, a
  controller that hangs fails at a cycle limit, and the result is on pins and,
  with `apb:`, in read-only registers. One fixed March C controller gains 94
  cells. See `docs/source/power-on.md`.
- In-field test: `in_field: true` on a controller in `mbist.yml` adds a March SS
  test that keeps the memory's contents, so the chip can run it while in use. It
  can be stopped early, and its pins are also APB registers and on the JTAG
  network. It needs the memory to itself for the whole run and roughly
  quadruples a small controller's area. For one memory with one read/write
  port; one controller per design can have it. See `docs/source/in-field.md`.
- APB access: `apb:` in `mbist.yml` puts an APB3 register block in the MBIST
  top, so the chip's own CPU can start a test, load a program and read the
  result. Every control pin `add_jtag` puts behind JTAG gets a read/write
  register and every status pin a read-only one; `generate` also writes a C
  header with each address. The APB registers are ORed with the JTAG ones, and
  the side not in use is held in reset. One fixed March C controller gains 50
  cells. See `docs/source/apb-access.md`.
- Plain JTAG for small chips: `access: jtag` in `jtag.yml` gives each branch a
  JTAG instruction and data register of its own, with no IJTAG network, so no
  SIBs, ICL or PDL. `idcode: off` leaves out the IDCODE register, with either
  access. On one memory with a fixed March C controller, JTAG adds 149 cells
  with both, against 273 by default. Up to 12 branches. Needs warptap 0.0.9.
- The Nix package and dev shell pin warptap 0.0.9 (was 0.0.7).
- Programmable MBIST: `programmable: true` (or a mapping that sizes it) builds
  a controller that reads its march test from wrapper pins (`prog_en`,
  `prog_data`, `prog_background`, `prog_pause_cycles`, `bist_pausing`). With
  `prog_en` low it runs the controller's built-in test, issuing the same memory
  accesses in the same cycles as the fixed controller. With `prog_en` high it
  runs the loaded program: up to `max_elements` march elements of up to
  `max_ops` reads and writes, either direction in any order, a background word,
  solid, address, row-stripe or physical-checkerboard patterns, row-fast
  address order, and retention pauses. Works for single-port, `march-1r1w` and
  `march-2rw` memories, on a shared bus, with tester-driven and on-chip repair,
  and with `--test`. A two-port program runs one step per element, its ops in
  the same cycle; the controller masks any step a two-port memory cannot run
  safely. See docs/source/programmable.md.
- `patterns` loads a program (with its background and pause length) in the
  PDL, vectors, JTAG testbench and STIL. The program pins are wrapped as TDRs
  when the controller is programmable.

- The spec flow: one MBIST spec (`mbist.yml`) describes every memory and
  controller of a design, and four commands take it to tester patterns.
  - `init --memory <model.v>`: write `mbist.yml` from the memories' Verilog
    models. Sizes and pins are read with yosys; what a model can't give (a write
    enable's polarity, a write-mask pin) is written in and marked `CHECK`.
  - `generate mbist.yml`: every controller, an MBIST top instantiating them all,
    each controller's `manifest.json`, with `--test` a fault-injection build of
    each controller under `faults/`,
    `jtag.yml` (the proposed JTAG network, one branch per controller),
    `build.json` and `report.txt` (which memory each controller tests, and each
    programmable controller's area next to the fixed one). A programmable
    controller is sized to the tests it lists under `fits:`. Tester-driven repair
    pins are worked out from the spares.
  - `add_jtag jtag.yml`: one TAP and IJTAG network, one SIB per branch, and
    always the netlist, ICL, BSDL, PDL, vectors, STIL and a JTAG testbench;
    `chip.json`, the record of what was built, and `test.yml`.
  - `patterns test.yml`: new tester patterns for the recorded chip: which test
    each controller runs and in which `schedule` group. Refuses a build that no
    longer matches `chip.json`, and a test the chip can't run.
  - `convert`: an old config as a spec that generates the same controller.
  - `run mbist.yml` simulates every controller with its memories' models;
    `--controller` picks some, `--json` prints one report per controller.
  - `yield-sweep mbist.yml --controller C` sweeps one controller's memory.
  - The Tcl shell has `add_jtag` and `patterns`, and its `generate` and `run`
    take the spec as their first argument.
  See docs/source/spec-flow.md.
- `tie_pins:` in a config ties a memory pin with no MBIST role, such as an
  OpenRAM write mask, to a constant on every memory instance.

A spec converted from a configuration without `programmable:` or `tie_pins:`
generates the same RTL as before, apart from the wrapper's module name.

### Fixed
- `pip install` no longer warns that Typer has no `all` extra.
- `generate` with a programmable controller no longer hangs where there is no
  terminal (a service, a CI job) and `TMPDIR` is a long path.

## [0.8.1] - 2026-12-11

**Upgrading from 0.8.0:** nothing to change. Configurations keep their
generated ports and RTL, and the only new behaviour is two more `--algo` names.

### Added
- `generate --algo march-ss` (22n) and `--algo march-c-plus` (14n), for
  single-port memories, with every option the other single-port algorithms
  take: on-chip self-repair, tester-driven repair, `topology: shared-bus`,
  `--test` and test access. March SS adds write disturb and deceptive read
  faults over `march-c`. The controller now runs elements of up to 8
  operations (it was 4); the RTL of the existing algorithms is unchanged.

### Fixed
- The packaged CLI (`nix run`, `nix profile install`) can simulate: `simulate`,
  `run`, `smoke` and `yield-sweep` failed with `No module named
  'cocotb_tools'`.
- The packaged CLI can write the same output twice: a second `generate` or
  `export_tb`, and `smoke`, failed with `Permission denied`. An output
  directory written by 0.8.0 can be regenerated.
- The install instructions work as written: the manual install uses a virtual
  environment, the `ram-synth` setup sets `OPENRAM_HOME` and installs
  autoMBIST into OpenRAM's dev shell, and enabling Nix flakes is described.

## [0.8.0] - 2026-12-10

**Upgrading from 0.7.0:** `wrap-test-access` now needs warptap 0.0.7 (the Nix
package and dev shell pin it) and refuses an older one. The inserted TAP drives `tdo` only in Shift-IR
and Shift-DR and floats it otherwise, as IEEE 1149.1 requires; a testbench of
your own that samples `tdo` outside the shift states now reads `z`.
Configurations that 0.7.0 accepted keep their wrapper ports. The 2D analyzer
RTL gained two inputs, so regenerate a whole output directory rather than
copying a new RTL file into an old one.

### Added
- Tester-driven repair (`repair_ports:`) on two-port memories (`march-1r1w`,
  `march-2rw`): a row remap per port, and column remaps per port
  (`march-2rw`) or across the read and write ports (`march-1r1w`), including
  column-muxed memories. `manifest.json` lists the remaps. It was refused
  before.
- `onchip_repair_persistence` now works with `onchip_col_repair`: the stored
  signature holds the spare columns too (`fuse_col_repair_en`,
  `fuse_faulty_bit`, per memory under shared-bus), one `repair_load` restores
  rows and columns, and `wrap-test-access --config` wraps the new ports. The
  combination was refused before.
- `topology: shared-bus` takes every redundancy option, each wired per memory:
  - the on-chip diagnosis log (`onchip_diagnosis`): one log per memory,
    `diag_valid_<name>`, `diag_addr_<name>`, `diag_overflow_<name>`, which
    records only that memory's fails;
  - spare retry (`onchip_spare_retry`) and the deferred analyzer
    (`onchip_analyzer: deferred`), inside each memory's own controller;
  - the persisted signature (`onchip_repair_persistence`): per-memory
    `fuse_row_repair_en_<name>` and `fuse_faulty_row_addr_<name>`, one
    `repair_load` for all, and `repair_load_done` once every memory loaded;
  - tester-driven repair (`repair_ports:`): declared once, and every memory
    gets its own pins, `<pin>_<name>`, driving its own row and column remaps.

  `wrap-test-access` and `manifest.json` list the per-memory ports and
  instances. Each is simulated with different defects in different memories:
  each memory's log holds its own rows, a faulty spare is retired in its own
  memory only, each memory restores its own burned signature, and a repair
  loaded through one memory's pins clears that memory's BIST pass and no
  other's.
- `--test` (fault injection) under `topology: shared-bus`: every memory is the
  saboteur with the same fault list, and the stuck-at test requires each
  memory's own pass to fail, not only the OR.
- Two-port memories (`march-1r1w`, `march-2rw`) under `topology: shared-bus`:
  one controller, each memory with its own functional port set, every
  redundancy option wired per memory (a row remap per port, column remaps per
  port or across the read and write ports), and `--test` with one saboteur per
  memory. Simulated clean, with one memory's reads broken (which fails that
  memory's pass only), with different defects repaired in each memory, and
  with stuck-at and port-coupling faults, which must fail every memory's pass.

### Fixed
- The shared-bus self-repair simulations gave each memory its own defects
  through a defparam module that Icarus never elaborated, so every memory
  kept the fixture's default defect and the "one memory defective, the other
  clean" scenarios were not testing what they said. The test Makefile now
  takes `EXTRA_TOPLEVELS` (extra `-s` roots) and those tests pass the override
  module; they still pass, now with the defects they describe.
- `wrap-test-access` works in the packaged CLI (`nix run`). The package now
  builds warptap from the source `flake.lock` pins, as the dev shell already
  used; before, it reported warptap as not installed. `autombist doctor` lists
  warptap and its version, and warns when it is too old.

### Changed
- `wrap-test-access` refuses a warptap older than 0.0.7. An older one could run
  and write other output: 0.0.5's `AccessLink` names only the first SIB.
- The ICL `AccessLink` lists every top-level SIB, not only the first, and the
  top module around it declares no TAP ports (warptap 0.0.7).
- CI now checks the STIL `wrap-test-access --emit-stil` writes with an
  independent IEEE 1450 parser. The Nix dev shell pins Semi-ATE-STIL 0.3.2
  (GPLv2, test-only, not in the autombist package) and lark, so
  `test_the_stil_is_valid_to_an_independent_parser` runs instead of skipping.
- CI checks the BSDL `wrap-test-access --emit-icl` writes with UrJTAG's BSDL
  parser, independent of warptap: it must accept the file and read its
  instruction length, opcodes, IDCODE and registers as the manifest states
  them, and must refuse a damaged copy. The Nix dev shell has UrJTAG on Linux
  (nixpkgs has no macOS build), so on macOS those tests skip. UrJTAG drops
  `IJTAG_ACCESS`, which the file names no register for; the network is
  reached through the ICL and PDL.

### Documentation
- The documentation site is rewritten in four sections: getting started, user
  guide, reference and developer guide. A tutorial builds the three-memory
  self-repairing sky130 subsystem, and a new reference page describes the
  report formats. The introduction, flow, demo, challenges, advanced-guide and
  OpenROAD macro-integration pages are gone; their current content is merged
  into the others.

## [0.7.0] - 2026-11-28

**Upgrading from 0.6.0:** a `topology: shared-bus` wrapper now has one
functional port per memory (`func_csb_<name>`, `func_addr_<name>`, ...) in
place of the single `func_*` port, so its instantiation must change (see
Fixed). Dedicated wrappers keep their ports.

### Added
- `autombist safety-report` turns a campaign report into coverage per fault
  class, with what the figures depend on (algorithm, memory, fault list, tool
  versions). It gives a diagnostic coverage figure only when you pass
  `--failure-rates`, since the coverage a campaign reports counts fault records
  equally. The classes come from the memory-test literature, not ISO 26262-5
  Annex D; it prints no rating and makes no ASIL claim (#39, #40).
- The JSON campaign report (`autombist test --report x.json --fmt json`) records
  `tool_versions` (#40).
- Row repair on column-muxed memories: `redundancy.words_per_row` (a power of
  two, the macro's column-mux factor) makes a spare row replace a whole physical
  row. `repair_remap_row` and `onchip_row_repair_analyzer` take a
  `WORDS_PER_ROW` parameter and compare only the row bits; BIRA counts faulty
  physical rows; spare row `i` is at `2**addr_width + i*words_per_row`, where
  OpenRAM puts it. Works on the tester-driven and on-chip paths, single-port,
  multi-port and shared-bus. `num_spare_rows * words_per_row` may not exceed `2**addr_width`. At the
  default of 1 the generated RTL is unchanged. `ram-synth` prints the macro's
  words per row (from OpenRAM's `datasheet.info`). `selfrepair_x` (march-X
  over `sky130_sram_32b256w`, 4 words per row) and `selfrepair_mp` (MATS+
  over `sky130_sram_32b512w`, 4 words per row) harden with it: LVS, routing
  DRC and antenna clean, timing met (`flow/newalgo/README.md`); the
  march-1r1w and `flow/multimem/mbist` designs are not re-hardened yet. The 1r1w macro has 2 words per
  row, and `flow/newalgo`'s march-1r1w config now says so.
- `yield-sim` and `yield-sweep` take `--words-per-row N` for a column-muxed
  array: defects land on the physical cells, each row holds N words with their
  bits interleaved as OpenRAM builds it, and a spare row replaces a physical
  row. `yield-sweep --self-repair` builds the wrapper with
  `redundancy.words_per_row`.
- Column repair on column-muxed memories. OpenRAM routes spare columns around
  the column mux, so a spare column has one cell per physical row, shared by
  the row's words, and replaces one physical column. `faulty_bit` then names
  that column (`bit * words_per_row + addr % words_per_row`, so it is
  `ceil(log2(data_width * words_per_row))` bits per spare). `repair_remap_col`
  takes `WORDS_PER_ROW` and `READ_LATENCY`, writes the spare only for the
  replaced word column and steers a read by the column bits of the read that
  produced the data. The on-chip 2D analyzer (greedy and deferred), BIRA, the
  generated `tb/` model and the yield commands use physical columns.
  Tester-driven and on-chip, single-port, multi-port (march-1r1w: the write
  port's column bits for the spare write, the read port's for the read;
  march-2rw: each rw port's own) and shared-bus (each memory's own access).
  In the generated two-port `tb/` model a spare lane reads X while the other
  port writes that row's spare cell in the same cycle. At one word per row
  nothing changes.
- `autombist harden` takes an optional `synth_strategy` in its config
  (`"AREA 0"` to `"AREA 3"`, `"DELAY 0"` to `"DELAY 4"`), passed to LibreLane
  as `SYNTH_STRATEGY`; left out, LibreLane's default applies.
  `flow/newalgo/harden_mp_col.yml` hardens `selfrepair_mp` with on-chip
  column repair using `"DELAY 1"`: LVS, routing DRC and antenna clean, timing
  met at every corner.
- `autombist harden` takes an optional `design_repair` block: slew and
  capacitance repair margins, a wire-length limit (both resizer passes), a
  second pass after global routing, and cells to exclude. Left out, nothing
  changes. With it `harden_mp_col.yml` goes from 615 max-slew and 2
  max-capacitance violations to 5 and 0, all 5 on the `clk` input port at the
  slow corner, and its slow-corner setup slack from +3.0 to +5.6 ns. The
  resizer had been buffering with sky130's `clkdlybuf4s25_1` delay cell,
  which the PDK does not exclude, and repairing on wire estimates the routing
  exceeded (`flow/newalgo/README.md`).
- [Using the Safety Report in an FMEDA](docs/source/safety-report.md): the inputs a
  safety engineer must supply, unweighted coverage against diagnostic coverage, a
  worked example a test re-runs, and what autoMBIST does not provide (#41).

### Fixed
- A `config.yml` snapshot given back to `generate --config` (or `run`) with a
  different `--algo` or `--fault-type` regenerates with the new options. The
  check that refuses an `algo:` or `fault_type:` key in a hand-written config
  also refused the snapshot's own record of the run that wrote it.
- YAML merge keys (`<<: *anchor`) load again in `openram.yml`, `harden.yml`,
  yield-sweep configs and failure-rate files, and now load in `config.yml` too.
  A key the mapping sets itself overrides a merged one; a key written twice is
  still an error.
- `simulate` refuses a memory model or output directory whose path contains
  whitespace, with the path in the message. make splits its source lists on
  whitespace, so the compile used to fail on two missing files.
- A fault campaign given a `workdir` (`run_algo_campaign(..., workdir=...)`)
  removes each fault's one-line list after its run, instead of leaving one file
  per fault in `fault_runs/`.
- The Python model of the on-chip repair analyzer reads march-c's last pass
  descending, as the RTL does. It could not change a repair decision (every
  spare a word can take is taken before that pass), so no repair figure
  changes.
- Generated fault lists no longer contain an `AF_ALIAS` aliasing a word to
  itself, which changes nothing and so was reported escaped for every
  algorithm. The all-types list made one at a 2-word depth, and a random list
  whenever its aggressor draw hit the victim; that aggressor is now the next
  address, and the rest of a seeded list is unchanged.
- A shared-controller campaign's reports name each fault's memory when its
  faults are on more than memory 0: `mi` in the JSON, a `memory` column in the
  CSV and Markdown, and diagnosis cells keyed by memory as well as address and
  bit. The same fault on two memories used to be two identical rows, and one
  diagnosis cell shown as both detected and escaped. The safety report's
  fault-list hash includes the memory index, so two lists that differ only in
  it no longer hash alike; lists without one hash as before.
- The `algo` shell's comparison matrix (`compare_algo`, then `write_report`)
  gives every fault its own row. Faults of one type at one victim that differ
  only in aggressor or `p0`/`p1` shared a row, so a later one overwrote an
  earlier one: a detected fault could show as escaped while the totals still
  counted both. Such rows now carry `<aaddr.abit/p0.p1`, and an exact repeat
  `~n`; every other key is unchanged. Two algorithms with one name get columns
  `name` and `name (2)` instead of one overwriting the other.
- The ICL `wrap-test-access --emit-icl` writes declares `clk` as a `ClockPort`
  of the top module. The `run_mbist` PDL's run loop counts `clk`
  (`iRunLoop N -sck clk`), and IEEE 1687 needs that port to be a clock port, so a
  strict retargeting tool could refuse the procedure, or count TCK instead and
  never clock the BIST.
- `march-1r1w`, and element E3 of `march-2rw`, no longer read an address in the
  cycle the other port writes it. A compiled two-port macro, OpenRAM's
  included, does not define that read, so on silicon a good memory could fail
  the BIST and on-chip self-repair could spend spares on good rows. The write
  port now writes the address the read port read on the previous step, and
  each read checks the value the previous element left: `march-1r1w` is March
  C- with its reads on the read port and its writes on the write port. Each
  such element takes one extra write-only step (8 cycles for `march-1r1w`, 2
  for `march-2rw`).
  - The behavioral model `generate` writes for a multi-port memory returns X
    for a read of an address another port writes in the same cycle, where it
    used to pass the written data through.
  - The `port-coupling` fault is now triggered by a write made while the read
    port reads (any address), the access the algorithm makes, instead of a
    same-address one.
- A `topology: shared-bus` wrapper gives each memory its own functional port,
  `func_csb_<name>`, `func_addr_<name>`, `func_din_<name>`, `func_we_<name>`
  and `func_dout_<name>`, in place of the single `func_*` port. That port was
  muxed by the BIST sequencer's memory select, so outside test mode it reached
  only memory 0 after reset and only the last memory after any BIST or
  self-repair run: the others could not be used, and data written before a run
  read back from a different memory afterwards. This changes the wrapper's
  ports; dedicated wrappers are unchanged.
- `simulate` and `run` now test the user's memory model. They used to compile
  this repo's own test fixture of the same name (`tests/hardware/<memory_name>.v`)
  whatever model the project had, so a broken model still passed and any other
  memory name failed to build. The model is now `--model PATH` if given, else
  `<memory_name>.v` in the current directory (where `init` puts it), else the
  behavioral model `generate` writes to `tb/`, and the summary names it. The
  Tcl shell's `simulate` and `run` take `-model` (#44).
- The Tcl shell's `run` with a relative `-out`, including the default, failed to
  simulate: `run_simulation` now makes the module directory absolute itself,
  since it runs make from another directory (#54).
- Shared-bus self-repair run a second time without a reset no longer ends early.
  Each memory's done flag stays set from the last run, and the sequencer took it
  as the new run's. It moved the bus on while that memory's controller was still
  running, so the controller analyzed another memory's reads and could use up the
  spares on a good memory; a third run hung. The sequencer now waits until it
  sees the flag clear before accepting it (#45).
- On-chip diagnosis with the deferred analyzer (`onchip_analyzer: deferred`) and
  no spare retry ended empty: the analyzer's second pass restarted the log and,
  running through the repair just applied, saw no fails. The log now records the
  first pass only, as it already did with spare retry (#46).
- `manifest.json` now lists the self-repair controller's `MAX_RETRIES` and
  `TWO_PASS` and the 2D analyzer's `DEFERRED`, which the wrapper sets for spare
  retry and the deferred analyzer. A consumer synthesizing each instance with the
  listed parameters, `grade-controller` among them, built a controller without
  retry or the second pass. A test now checks every golden wrapper's parameter
  overrides against the manifest (#47).
- Transition-fault and 1R1W port-coupling campaigns on a memory with an
  active-high write enable (`we_active_low: false`) reported detection whatever
  the faults: the saboteur decoded every write as a read and every read as a
  write. It now decodes the configured polarity, and a transition campaign with
  no faults injected must leave the BIST passing (#48).
- `nix develop` now puts the `autombist` command on `PATH`, as the docs have
  always said it did; before, only `python -m autombist` worked in the shell.
  CI runs `nix develop --command autombist --help` (#49).
- A `topology: shared-bus` config with a single entry in `memories` is now
  rejected. It rendered the dedicated wrapper, while `manifest.json` described a
  shared-bus one whose instances did not exist (#50).
- A misspelled key inside `redundancy:` (`onchip_diagnosys`, `onchip_analyser`)
  is now an error with a did-you-mean, as at the top level. It used to take the
  option's default and leave the feature out of the RTL (#51).
- Fault-injection runs (`--test`) now read their own simulator output. They read
  `fault_sim.log`, which only the generated Makefile's manual target writes:
  without it `report.txt` showed no fault table, and with one left from an
  earlier run its faults were merged into this run's report (#52).
- Two engine campaigns sharing a `workdir=` (Python API) no longer corrupt the
  engine cache. Putting the second campaign's binary in place wrote it through
  the first one's hardlink, into the first cache entry, so later campaigns with
  that geometry ran the wrong binary (#55).
- `test --fsm --check-sequence` on a 2-port controller now checks each port's
  accesses in order, as documented. It compared only which accesses each port
  made, so a port running an element in the wrong address direction, or reading
  before it wrote, passed. The interleaving across ports is still free (#56).
- The algo shell's `export_tb` bundle now runs the session's memory. It built the
  engine's 8x8 default whatever `set_memory` said, and the 1-port engine for a
  2-port session, so the same faults scored differently in the bundle. The
  bundle's `bundle.env` carries the widths, words per row, init value and engine
  (#53).
- `autombist algo --script` now stops at the first failing command, prints the
  error to stderr and exits 1; it used to exit 0 whatever failed, so a broken
  session passed CI. A missing script file is one error line, not a traceback
  (#57).
- The algo shell finds a user algorithm by the name it was registered under
  before trying the built-in aliases. `add_algo my-march.alg` could not be run,
  and a user algorithm named `x`, `c`, `ss` or `mats` silently ran the built-in
  march it is an alias for, reporting that march's coverage. Registering such a
  name now prints a note (#58).
- The Tcl shell is closer to the CLI it wraps (#62):
  - `generate` and `run` read `./config.yml` when `-config` is left out.
  - `-verbose` prints the simulator output.
  - A command typed at the prompt can span lines.
  - There is a `help` command.
  - `grade_controller` and `run -faultflow` now rewrite `report.txt` with the
    controller section, from either front end, through one shared function.
    `--emit-manifest` is one shared function too.

  The algo shell's prompt survives Ctrl-C with its session intact.
- More bad inputs are one `autombist:` error line instead of a traceback (#59):
  - `generate` or `run` with no config.
  - `fix-lef-units` on a directory, and `harden --out` into a missing directory.
  - `wrap-test-access` with a malformed config value or an empty snapshot
    beside its manifest.
  - `test --fault-types` with a malformed spec. Its temporary directory is now
    removed.
  - A config that is not valid YAML, or has a key YAML reads as a boolean or a
    number (`on:`, `0:`). In the Tcl shell too.

  Any file error no command catches is now one line as well.
- Inputs that were silently ignored or checked too late (#60):
  - `--algo` is resolved once, first. A mixed-case name (`MARCH-C`) generated,
    then failed to simulate; a typo got a misleading port or self-repair error
    before the did-you-mean.
  - `algo:` or `fault_type:` in a config that disagrees with the command's
    option is an error. They were silently replaced.
  - `wrap-test-access --config` no longer assumes March C when the config has no
    `algo:`. It sized the run loop for the wrong algorithm.
  - A custom `static_clamp` fault type that sets a field the renderer ignores is
    rejected. A state-coupling clamp used to come out as a plain stuck-at.
  - `openram.yml` rejects a misspelled key. It and `harden` configs reject a key
    given twice.
  - `shared_*` campaigns with `--verbose` report each fault's activations.
- `safety-report --failure-rates` (#61):
  - Takes rates written with an exponent and no dot (`1e-9`, as `json.dumps`
    writes them). YAML 1.1 read them as strings, and they were refused.
  - Refuses a fault class given twice. The last value used to win silently.
  - Reads a `.json` file as JSON.
  - Says "must be a mapping" for `[]` or `0`, and gives the parser's message,
    on one line, for a syntax error.
- A campaign report's `tool_versions` records the git commit
  (`autombist_commit`) when autoMBIST runs from a checkout, and the safety
  report prints it. The version alone named a release without the code between
  releases (#61).
- The README's command table lists `safety-report` (#61).
- Docs, generated files and helpers that did not work as written (#63):
  - The Quick Start scaffolds into a new directory. `init --out .` at the repo
    root always refused, since the checkout has its own `config.yml`.
  - A clean run's report no longer claims `--faults`' default 50 requested
    faults, or prints `None` for the fault counts.
  - The Makefile `generate --test` writes runs `autombist simulate` on its own
    directory (`MODEL=` for your memory model). It used to work only two levels
    inside an autoMBIST checkout with a venv, and dropped `read_latency`.
  - `macro-signoff` without `--script` says its default script is in an
    autoMBIST checkout, which an installed package does not include.
  - A "set AUTOMBIST_HARDWARE_DIR" hint for a variable nothing reads is gone.
  - `grade-controller` and `run --faultflow` run the bundle with the repo they
    were given. An exported `FAULTFLOW_HOME` used to override part of it.
  - `test --fsm` skips comments when it looks for the module, and takes
    `--top`. A header like `// This module for my SoC` was read as module `for`.
  - The golden tool-versions test checks the file's shape, so an update run no
    longer leaves it failing.

- `yield-multiplier` on a multi-bank ITC'2020 `yield_sim.json` weighted the
  repair curve as if every bank had the same fault count. With λ 1 per bank and
  2 banks that gave a multiplier of 2.0 where independent banks give 4.0. It now
  weights each bank and raises the result to the number of banks; `--lam` is per
  bank and `--y0` the memory's. A sweep that placed the faults over the whole
  memory (`--itc-reading each-memory`, the default, or `total-memory`) is
  refused for more than one bank, since no bank's own count is known (#66).
- `ram-synth` with `run_drc_lvs: true` exited 0 whatever OpenRAM's DRC and LVS
  found, because OpenRAM itself does: a DRC error count is only a warning, and an
  LVS mismatch is logged as an error but does not stop it. `ram-synth` now exits 1
  unless the macro's log shows 0 DRC errors and an LVS match, and runs OpenRAM at
  `-v` so a clean result is logged too.

### Changed
- The on-chip 2D analyzer (`rtl/onchip_2d_repair_analyzer.sv`) computes its
  column claims from running counts built as trees rather than bit by bit, and
  with column muxing (`words_per_row > 1`) adds a pipeline stage: the first
  registers the inputs and each bit's physical-column lookup, the second
  decides a cycle later. Its decisions are unchanged, checked against the
  bit-by-bit version on random fail streams
  (`tests/integration/test_2d_analyzer_pipeline.py`); with muxing its outputs
  come a cycle later, which the self-repair sequence already leaves room for,
  and self-repair cycle counts are unchanged. 2D wrappers grow 4-25 cells at
  one word per row, and 33-61 flops with muxing. Together with
  `synth_strategy: "DELAY 1"` this lets on-chip column repair on
  `sky130_sram_32b512w` (4 words per row) meet a 20 ns clock at the slow
  corner; neither change does alone (`flow/newalgo/README.md`).
- The `config.yml` snapshot `generate` writes names each run parameter once:
  `use_saboteur`, `algo`, `fault_type`, `fault_count`, `fault_seed` and
  `pulse_width_ns`, without the `autombist_use_saboteur`, `autombist_algo`, ...
  copies. `fault_count` and `fault_seed` are now there for clean builds too.
  `simulate` and `run` still read an older snapshot's `autombist_` names (#65).
- `ram-synth` is tested against OpenRAM 1.2.50, which runs inside its own
  `nix develop` shell. Your OpenRAM checkout needs `git checkout v1.2.50` and
  `git apply ../scripts/openram-local.patch` (the spare-column workarounds; the
  spare-column write fix is now upstream). `setup_sky130: true` fetches the sky130
  SRAM cell library that version pins. Per-macro DRC/LVS of the demo macros, by
  OpenRAM's own check: `sky130_sram_32b256w` and `sky130_sram_32b512w` pass;
  `sky130_sram_8b1024w` fails (118 DRC errors, all in the column decoder's 4-to-16
  predecoder and the bank's metal3 routing, and an LVS mismatch), in OpenRAM's
  layout of that shape: it is the only demo macro with 16 words per row.
- Corrected: the demo OpenRAM macros are column-muxed (4 words per row for
  `sky130_sram_32b256w` and `32b512w`, 16 for `8b1024w`). The self-repair docs
  said they had none. Without `redundancy.words_per_row` (below), each spare row
  on these macros replaces one faulty word, not a physical row: a fault inside
  one word is repaired, a defect that breaks a whole physical row is reported
  unrepairable (`bist_fail`). The demo configs and real-macro tests now set it.

### Performance
Results are unchanged in every case (#64).
- The repair analyzer settles a fail map that needs more lines than there are
  spares with a matching bound before trying any spare subset. `yield-sim` on
  1024x1024 with 5+5 spares ran 4.7x faster.
- Each fault's simulation reads a one-line fault list. Every run used to parse
  the whole list, O(F²) over a campaign: minutes on a 20k-fault list.
- An engine cache entry keeps only the executable, about 0.4 MB, not the whole
  ~146 MB build tree. Entries made before this release stay at their old size:
  delete the cache directory (`/tmp/autombist-engine-cache` by default) to
  reclaim the space.
- The engine cache key includes the build flags, and Verilator compiles on
  every core (`-j 0`): 8.0 s to 4.7 s on a cold build.
- `yield-sim` bitmap trials run in worker processes, at most 8 by default
  (`AUTOMBIST_SWEEP_WORKERS` sets the number, `1` runs serially). The RTL engines
  still run one trial at a time.
- `generate` reuses one Jinja environment, which saved about 100 ms per call.
- `wrap-test-access` with a malformed config value (`read_latency: null`,
  `memories: 4`, a negative `addr_width`) now fails with one error line naming
  the field, before the insertion. `read_latency: null` and `memories: 4` were
  a `TypeError` traceback. `--bist-cycles` still does not cover a malformed
  config (#31).
- `wrap-test-access` renders the `run_mbist` PDL, vectors, STIL and JTAG
  testbench before writing anything, as it already did the ICL and BSDL. A
  failure while rendering them used to come after the inserted Verilog, the
  ICL, the BSDL and the PDL were written (#32).
- `manifest.json` is written to a temporary file and renamed into place, by
  both `generate --emit-manifest` and `wrap-test-access --manifest`, so a write
  that fails partway (a full disk) leaves the old one whole instead of
  truncated. It keeps its permission bits, and a read-only `manifest.json` is
  still refused, not replaced (#33).
- The error messages for a missing or too-old warptap name only the minimum
  autoMBIST checks (0.0.4), not the version the Nix dev shell pins, so they no
  longer go stale on the next warptap bump (#36).
- The hardware testbench run commands (the `tests/hardware` docstrings and the
  `flow/soc` and `flow/multimem` READMEs) no longer set `PYTHONPATH=src`
  inside `nix develop`, which replaced the dev shell's own path and dropped
  warptap from it (#38).

### Testing
- The CLI's error contract (one error line on stderr, no traceback) is one
  shared helper, `tests/cli_errors.py`, instead of two copies that had drifted
  apart. It checks the fragment is on the error line itself, not anywhere in
  the output, where a success line naming the same file could satisfy it
  (#34, #37).
- The march-test synthesizer's lengths (27n in 14 elements at init 1, 28n at
  init 0) are pinned by a test that also checks the docs quote them (#35).
- On a Yosys or Verilator version that `tests/golden/tool_versions.yml` does not
  list, such as a Homebrew install, the golden cell counts and RTL coverage points
  give a warning instead of failing, since they depend on the tool. Flip-flops,
  latches, clock cycles and verdicts still fail on any version. CI sets
  `AUTOMBIST_GOLDEN_STRICT=1`, so there a deviation fails on any version.
- Gate-level tests for what synthesis does to the handed-over netlist. The
  JTAG/IJTAG network (`wrap-test-access` output) is synthesized with Yosys,
  hierarchy kept: every TAP, SIB, TDR and synchronizer instance must survive as
  the same module, and the JTAG testbench, checking only TDO, runs against the
  gates: run_mbist (good memory passes, stuck bit fails), the IDCODE read,
  a shared-bus network, on-chip self-repair started and read back over JTAG
  (repairable and unrepairable, with the diagnosis log's wide registers on the
  chain) and a repair signature written through the wide repair-pin TDRs. The
  synthesized controller also runs on-chip row, 2D and column-muxed self-repair
  and the diagnosis log, each with an unrepairable or overflow counterpart.
  Breaking the row remap, the column remap or the diagnosis overflow in the RTL,
  or deleting a SIB from the netlist, fails them.

## [0.6.0] - 2026-11-04

### Added
- Apple Silicon macOS support. The Nix flake's dev shell and package now
  evaluate on `aarch64-darwin`, and CI runs the full test suite in the dev
  shell there (`pytest (macOS)` on `macos-latest`) as well as on Linux; the
  coverage gate
  stays with the Linux job. On macOS the flake lifts nixpkgs' `broken` flag on
  cocotb (and skips cocotb's own tests), compiles Verilator's C++ with the
  stdenv's clang, patches Verilator 5.048's `flexfix` so it builds on macOS 26,
  and leaves ccache off: clang's precompiled headers record the directory they
  were built in, so a ccache hit from another build directory fails. Intel
  macOS is not supported (nixpkgs' Icarus Verilog does not build for
  `x86_64-darwin`), and the physical-design flow and FaultFlow are tested on
  Linux only.

### Fixed
- `wrap-test-access --config` with a config that has no `memory_name` no
  longer dies with a `KeyError` traceback after writing the inserted Verilog;
  it is treated like no config for the memory model, and the run completes
  (#28).
- `wrap-test-access --bist-cycles` shorter than the BIST's known length now
  warns that the pattern fails on a good memory, and the PDL no longer says
  its run loop "adds a margin" when it is shorter than the BIST. It is still
  taken: a cut-short run loop is how the testbench and STIL are shown to
  catch one (#29).
- `wrap-test-access --bist-cycles` now works with a config whose algorithm has
  no known BIST length, instead of failing on that length it does not need
  (#30).

## [0.5.7] - 2026-11-02

### Changed
- The Nix dev shell, and so CI, pins warptap 0.0.5 (from 0.0.4). In the modules
  autoMBIST uses, 0.0.5 changed only docstrings; what it adds (IEEE 1500
  wrappers, the continuous-decompressor retarget) autoMBIST does not use yet.
  autoMBIST still needs 0.0.4 or later.

### Fixed
- `wrap-test-access` works out the BIST's run length from `--config` before
  the test-access insertion, so a config it cannot size (an algorithm with no
  known BIST length) now fails before Yosys runs, with nothing written. It used
  to fail only after writing the inserted Verilog (and, with `--emit-icl`, the
  ICL and the BSDL).

### Documentation
- The README test count was 3,022 and is now "over 4,400". The flow diagram
  said "signed-off GDS (DRT 0, LVS clean)"; it now says "hardened GDS (DRT 0,
  top-level LVS clean)", because per-macro DRC/LVS signoff is still open.
- The march-test synthesizer claim ("27n at 16 elements, verified 38/38")
  matched neither the code nor its tests. It now reads: 27n in 14 elements at
  the default memory init value of 1, covering all 37 targeted fault types, and
  28n with one type (CFWD1) uncovered at init 0.
- `flow/newalgo/README.md` no longer says the march-X and MATS+ designs close
  timing (no timing result is recorded) and no longer says the march-C run had
  zero Magic/KLayout violations (`flow/multimem/mbist/README.md` records 589
  and 3194).
- `flow/multimem/README.md` no longer points to "repo memory notes" that are
  not in the repository.
- The run commands in the `tests/hardware` docstrings and in `flow/soc` and
  `flow/multimem` no longer hardcode `/mnt/c/Users/Potato/Desktop/openMBIST` or
  a personal virtualenv; they say to run from the repo root inside `nix develop`.
- The contact address in `CITATION.cff`, `SECURITY.md` and `CODE_OF_CONDUCT.md`
  is now `ranaumarnadeem.work@gmail.com`.

### Testing
- `wrap-test-access`'s last three uncovered error exits are tested, each with a
  real trigger: a config it cannot size, a directory where the PDL file goes,
  and a `manifest.json` it cannot write. Each is one error line, and the
  manifest is left as it was. `cli.py` is at 100% line coverage.

## [0.5.6] - 2026-10-29

### Fixed
- The Tcl shell's `fix_lef_units` without a LEF argument, and its `test` with
  an `-addr-width` or `-data-width` that is not an integer, now fail with one
  Tcl error like any other usage mistake. Both printed a Python traceback
  first, and the first named the command twice
  (`fix_lef_units: fix_lef_units: ...`).

### Testing: the least-tested modules
- `cli_render.py` (66% before), `tcl_shell.py` (79%), `main.py` and
  `__main__.py` are at 100% line coverage and `cli.py` (88%) at 99%; the
  package is at 97.22% (94.33%). The new tests render the rich table and check
  its colours, and run the spinner and the progress bar with rich and without
  it; take every Tcl shell command through its error paths, and the shell
  through its REPL and batch modes; and take each CLI command through its error
  exits and its less common branches (`fix-lef-units` had no test at all, nor
  `smoke` without `--out`, the self-repair columns of the `yield-sweep` table,
  or `shell` reading a piped script).
- `tests/software/test_entry_points.py` starts the CLI every way it can be
  started (the console script's module, `python -m autombist`,
  `python -m autombist.cli`, and `cli.py` or `main.py` run as a plain script)
  and checks that each prints the version. It also checks that the imports
  `cli.py` and `tcl_shell.py` fall back to as a plain script name the same
  things as their package imports.
- The `shell` command no longer wraps an import that cannot fail in a `try`.
- Still uncovered: three error exits of `wrap-test-access` that run only after
  a real test-access insertion (6 lines of `cli.py`).

## [0.5.5] - 2026-10-28

### Added
- The Tcl shell's `generate` and `run` take `-emit-manifest`, as their CLI
  counterparts take `--emit-manifest`. The shell section of the CLI reference
  said every shell command had its CLI counterpart's options; these two lacked
  it, which the check below found.

### Documentation
- The CLI reference documents `fix-lef-units --target-dbu` and
  `macro-signoff --script` (and their arguments), which it never mentioned, and
  says the shell has no `-json`: a shell command returns its result as a Tcl
  value instead.

### Testing: the CLI reference matches the CLI
- `tests/software/test_cli_reference.py`, after OpenSTA's command-help check:
  every command the CLI has has a section in `cli-reference.md` (or, for `test`
  and `algo`, `algo-shell-guide.md`), every section a command, every option is
  mentioned in its command's section, every flag an option table names exists,
  and the top-level options are in the overview. For the Tcl shell, the
  commands it registers are the ones its section lists, and each takes exactly
  its CLI counterpart's options except `--json`. The commands come from the
  Typer app and the shell's flags from its source, so no Tcl is needed.

## [0.5.4] - 2026-10-28

### Testing: RTL coverage
- `tests/integration/test_rtl_coverage.py` measures line and branch coverage of
  the `rtl/` sources with Verilator, which the Python coverage gate never did:
  the 21 golden cases that build silicon plus read-latency 0 and 2 variants of
  six algorithms, each run clean and with defects (BIST; on-chip self-repair of
  a cell, a row, a column, a faulty spare row and spare column, an unrepairable
  map; a persisted-repair load). 472 of 507 points are reached; the record,
  `tests/golden/rtl_coverage.yml`, lists the 35 that are not, all unreachable:
  default arms, branches an algorithm's element order cannot take, and the 2D
  analyzer's `repair_load` branch, which no valid config drives
  (`onchip_repair_persistence` is rejected with `onchip_col_repair`). A point
  that loses coverage, or new RTL no run exercises, fails; dropping the
  faulty-spare-column run fails it on the 2D analyzer's column-retirement
  branches.
- Every run's verdict is checked too, so Verilator now cross-checks Icarus: a
  good memory passes, a stuck cell fails the BIST, repairable maps repair, and
  the clean BIST and self-repair take the cycles `tests/golden/metrics.yml`
  records. Verilator 5.048 and 5.049 report identical points.

## [0.5.3] - 2026-10-28

### Testing: area and test-time limits for the golden cases
- `tests/integration/test_golden_metrics.py` synthesizes each golden case's
  wrapper with Yosys (the memory a blackbox) and runs its BIST and its on-chip
  self-repair with Icarus, then checks the result against
  `tests/golden/metrics.yml`: cells within 5%, flip-flops exact, no latches, the
  BIST's clock cycles exact and within the bound the PDL's run loop uses, and
  self-repair's clock cycles exact. Both directions fail: a drop in area can
  mean logic was pruned. Two wiring mistakes in the wrapper template, the
  deferred analyzer switched on for every 2D config and the spare-retry limit
  wired to 0, fail it in five cases; the second moves only two flip-flops and
  no cell count by 5%. The saboteur's simulation-only builds are not measured.
  `AUTOMBIST_UPDATE_GOLDEN=1` rewrites the file.

## [0.5.2] - 2026-10-28

### Testing: golden files for `generate`
- `tests/software/test_golden_rtl.py` compares what `generate` writes for 24
  reference configs (`tests/golden/cases.yml`: every algorithm, single-port,
  `march-1r1w` and `march-2rw` ports, read latency 0 to 2, tester-driven and
  on-chip repair in each mode, shared-bus, the saboteur's three fault types)
  with checked-in copies in `tests/golden/`, byte for byte: the wrapper, the
  blackbox stub, the saboteur and its Makefile, the `tb/` testbench, model and
  run script, and the list of copied `rtl/` sources. An unintended change to the
  generated output now fails a test; an intended one shows up as a diff of the
  golden files. `AUTOMBIST_UPDATE_GOLDEN=1` regenerates them (see
  CONTRIBUTING.md). No change to `generate` itself.

## [0.5.1] - 2026-10-28

The release after 0.4.0; there is no 0.5.0.

### Changed: the on-chip 2D analyzer no longer gives up early
- When a failing word asked for a spare row and none was left, the 2D
  analyzer used to declare the chip unrepairable at once and skip the verify
  pass, even though march-c reads every word again and the next read would
  have covered the bit with a free spare column: with 3 spare rows and 3 spare
  columns, 4 isolated single cells failed. It now decides nothing there,
  keeps allocating, and lets the verify pass decide. It never repairs fewer
  chips than before; a chip that ends up unrepairable runs one more verify
  march before reporting it. The row-only analyzer is unchanged.

### Added: a deferred two-pass on-chip analyzer
- `redundancy.onchip_analyzer: deferred` (with `onchip_col_repair`): the first
  analyze pass claims a spare column only for a bit that fails at two
  different rows and a spare row only for a word with two or more uncovered
  failing bits, remembering lone first sightings; the second pass applies the
  greedy rules to what is left. On Ohler's mix d2 with 3 spare rows and 3
  spare columns it repairs .88 of the exactly repairable fail maps at 5
  defects, against .46 for the greedy analyzer (.22 before the change above).
  Costs DATA_WIDTH x (ADDR_WIDTH + 1) flops and one more analyze march.
- `autombist.yieldsim.onchip_model` models both analyzer modes decision for
  decision under march-c (checked against the RTL on random fail maps), and
  `yield-sweep --self-repair --analyzer deferred` measures it on the RTL.

### Added: on-chip self-repair retires a faulty spare and retries
- `redundancy.onchip_spare_retry: true`: when the verify pass shows that a
  spare the chip allocated is itself faulty, the chip marks it bad, drops its
  claim and runs the analysis again on the remaining spares, instead of
  reporting `self_repair_fail` straight away. Each retry retires at least one
  spare, so it stops after at most the number of spares. Row-only and 2D
  repair, single- and multi-port; not yet with `topology: shared-bus`. The
  diagnosis log keeps the first analyze pass. Off by default: without it a
  verify failure is still final, and wrappers only gain tie-offs for the new
  analyzer and sequencer ports.
- `yield-sweep --self-repair --spare-retry` builds with it, to measure the
  gain on random defects in the spares. On the documented example sweep (16 x 8,
  2 spare rows and 1 spare column, defects in the spares) it removes every
  faulty-spare failure: the normalized repair rate goes from .83 to .89 at 2
  defects and from .65 to .82 at 3 (with the lenient greedy analyzer above;
  .88 at 3 with `--analyzer deferred` as well).

## [0.4.0] - 2026-10-22

### Added: repair yield analysis
- `yield-sim`: a repair-rate sweep on the fail bitmap alone, no RTL, over the
  defect mixes of Ohler et al. (DDECS 2007) and the clustered sequential
  placement of the ITC'2020 RA Benchmarks, with banks, defects in the spares
  (`--expose-spares`), minimum spares and the rate of overused spares
  (`--min-spares`), and fail-bitmap shape classes (`--classes`). Writes
  `yield_sim.json`.
- `yield-multiplier`: yield with redundancy and the yield multiplier from a
  sweep's repair curve, for each assumed initial yield (or mean defect count)
  and clustering, with truncation bounds and a joint confidence band. Writes
  `yield_multiplier.json`.
- `yield-sweep --observe march`: the march's own per-read fail log as the
  observation, which sees transition faults; `--defects` injects preset defects;
  `--self-repair` runs the chip's own on-chip self-repair on a fault-injectable
  memory model (defects in the spares with `--expose-spares`, the diagnosis log
  with `--diagnosis-entries`) and names why each gap to the exact solver
  happened.
- `repair.bira.analyze_detailed()`: a minimum-spares objective, faulty spares,
  solver statistics, and `verify_solution()`. `analyze()` is unchanged.
- For library use: `run_simulation(march_log=True)` and the report's
  `march_fail_bitmap`; `render_memory_model(stuck_masks=...)` for a
  fault-injectable behavioral model.
- The calibration protocol and its results (`scripts/calibrate_yield.py`,
  `tests/data/yield_calibration.json`): the ITC'2020 MLS3050 gate failed, by 0.35
  to 1.5 points at every count, and nothing was tuned. See
  [Repair Yield Analysis](https://ranaumarnadeem.github.io/autoMBIST/yield-analysis.html).

### Changed
- `yield-sweep`'s repair rate now counts valid trials only. A trial whose fail
  scan did not complete, failed, or read a word as X used to count as repaired;
  it is now reported invalid and left out.
- `yield-sweep` generates and compiles the wrapper once per sweep instead of once
  per trial, and counts a trial repaired only when the repair from the observed
  cells covers every injected cell (identical to before for stuck-at faults seen
  by the functional scan). The seeds are unchanged.
- `yield-sweep` refuses fault types its observation cannot see (the functional
  scan sees stuck-at faults only), accepts `--faults` ranges such as `1..8`, and
  reports an error as one line instead of a traceback.
- `yield_sweep.json` is schema 1.1, additive over 1.0: trial `status` and
  `invalid_reason`, point `valid_trials`, `repaired_count`, `invalid_count` and
  `wilson`, and top-level `engine`, `seeding`, `observation` and `defect_model`.

### Fixed
- A `FAIL_CELL` (or `FAULT_SITE`) marker that landed glued to the end of a
  memory model's `$display` line was dropped from the fail bitmap. Markers are now
  found anywhere in a line.

### Documentation
- Releases are archived on Zenodo. `CITATION.cff` carries the concept DOI,
  10.5281/zenodo.23453213, which resolves to the latest version, and the README
  has a DOI badge and says how to cite one version. v0.3.0's own DOI is
  10.5281/zenodo.23453214.

## [0.3.0] - 2026-10-18

### Changed (breaking): the network has its own TAP instruction
- `wrap-test-access` puts the IJTAG network behind warptap's dedicated
  `IJTAG_ACCESS` instruction (`IR 4'b1100`), no longer behind EXTEST. EXTEST,
  SAMPLE and PRELOAD now select BYPASS, so a board-level boundary-scan EXTEST no
  longer reaches `test_mode` or `bist_start`. The PDL, the vectors, the STIL, the
  BSDL (which declares `IJTAG_ACCESS` and gives the other three BYPASS), the ICL
  `AccessLink` and the manifest all follow. A PDL, vector file or STIL from 0.2.0
  loads EXTEST and does not reach a network wrapped by this version: regenerate
  them with the netlist, or pass `--access-instruction extest` to keep the network
  behind EXTEST.

### Added: the inserted test access, hardened for silicon
- Every status read (`bist_done`, `bist_fail`, the self-repair and diagnosis
  statuses) is captured through a two-flop TCK synchronizer: they come from the
  `clk` domain and Capture-DR samples them on TCK.
- A chip reset clears the controls JTAG drives: every control TDR also clears on
  the wrapper's `rst_n`, through a TCK release synchronizer, not only on TRST.
  Before, a chip reset on a board that never pulses TRST left the memory in test
  mode with `bist_start` high, and the BIST ran again.
- `--access-instruction ijtag-access|extest` picks the instruction above.
- Tests replay both behaviors against the wrapped RTL next to a netlist wrapped
  without them: after a chip reset `bist_done` stays 0 where the old netlist runs
  the BIST again, and scans under EXTEST leave an `IJTAG_ACCESS` network as reset
  where a network behind EXTEST starts the BIST. The synchronizers are checked
  structurally; RTL simulation cannot show metastability.
- Manifest schema 1.1.0: `test_access` records `network_instruction`,
  `network_opcode`, `idcode_value` and `chip_reset` (`{port, active}`), and each
  instrument `capture_sync`, the fields FaultFlow's parser reads. Additive: a block
  without the network fields means EXTEST.

### Changed
- `wrap-test-access` needs warptap 0.0.4, the version the Nix dev shell pins, for
  every run, not only `--emit-stil`; an older one is refused with the version it
  needs. The `test-access` extra in `pyproject.toml` states the same floor.

### Documentation
- The docs site has an Open Graph image, the same 1280x640 card as the
  repository's GitHub social preview, so shared links show it.

## [0.2.0] - 2026-10-18

### Added: running the BIST without the cocotb flow, and from a tester
- `generate` writes a standalone, self-checking testbench into `tb/`:
  `tb_<wrapper>.sv` runs the BIST from the wrapper's own pins and `run_tb.sh`
  compiles and runs it with Icarus Verilog, no Python or cocotb involved. Its
  timeout comes from a BIST-length model measured against the RTL for every
  algorithm (never short, at most two cycles long).
- `tb/<memory>_model.v`, a behavioral model of the memory generated from the
  config, with the same ports as the blackbox stub: spare rows and columns,
  1R1W and 2RW ports, shared-bus, both write polarities, any `read_latency`.
  `run_tb.sh` uses it when given no arguments; a model on the command line
  replaces it. At `read_latency: 0` a multi-port model forwards a write to a
  read of the same address on the same edge, which the two-port algorithms
  expect.
- `wrap-test-access` writes what runs the BIST over JTAG: the `run_mbist`
  IEEE 1687 PDL procedure, its retargeting to TCK-level vectors with the
  expected TDO, and a self-checking JTAG testbench that checks the result only
  at TDO, as a tester would. `--bist-cycles` sets the run loop when there is
  no config to compute it from.
- `wrap-test-access --emit-icl` also writes a TAP-only BSDL, and the ICL now
  carries an `AccessLink` naming the instruction that selects the IJTAG network
  (EXTEST), which that BSDL declares. `--idcode` bakes a 32-bit IDCODE into the
  TAP (bit 0 must be 1); `--tck-max-freq-mhz` sets the BSDL's TCK limit. The
  defaults (warptap's placeholder IDCODE, 10 MHz) are stated as assumptions.
- `wrap-test-access --emit-stil` writes the `run_mbist` pattern as IEEE 1450
  STIL for a tester, through warptap's `to_stil`: TRST and `rst_n` held low
  while TCK and `clk` run, then the same TCK cycles and `clk` run loop as the
  vectors, with every pin of the wrapped top declared. TCK's period is
  1 / `--tck-max-freq-mhz`, `clk`'s is `--stil-clk-period-ns`. Tests replay the
  file against the wrapped RTL, independently of warptap: a good memory passes,
  a stuck bit fails exactly the `bist_fail` compare, and a run loop shorter
  than the BIST fails the `bist_done` one. It refuses warptap older than 0.0.4,
  whose `to_stil` compared TDO after the rising TCK edge.

### Added: handoff to FaultFlow and other synthesis-aware tools
- `generate --emit-manifest` writes `manifest.json`, a synthesis plan: every
  instance with its parameters and sources, the memories marked `blackbox` and
  the test instruments (MBIST controller, self-repair, diagnosis, remaps)
  `separate`, so a downstream flow synthesizes each one standalone and never
  optimizes across an instrument boundary. `generate` always writes the
  port-only `<memory>_bbox.v` stub, now built from the real port list and
  redundancy geometry.
- `wrap-test-access --manifest DIR` takes the sources, top, config and output
  location from that directory, wraps the memory's stub, and records every
  instance of the wrapped netlist in a `test_access` block: the TAP, one SIB per
  wrapped port, one TDR bit per port bit, the MBIST blocks and the memory, read
  back from the inserted netlist rather than predicted. The block also records
  the ICL, BSDL and STIL paths and the TAP's facts (IDCODE, instruction length,
  the instruction and opcode that select the network).
- `grade-controller` and `run --faultflow` grade through FaultFlow's autoMBIST
  integration: each instrument synthesized standalone, the memory blackboxed,
  `scan-check` run, and nothing written into the FaultFlow checkout. A `--test`
  build is graded as its clean collar, so array and controller coverage are
  reported together, with faults testable only through the memory shown as
  blackbox-unresolved.

### Fixed
- The shared-bus wrapper lost every memory when synthesized. Yosys lowered its
  unpacked per-memory arrays to memories its instance ports never reached,
  deleted the memory instances, and the synthesized BIST then passed a
  defective memory. All shared-bus arrays are packed; dedicated wrappers render
  byte-identically. A new test synthesizes the collar and runs the BIST on the
  netlist: a good memory passes and a stuck bit fails.
- The `march-2rw` controller could not be synthesized: Yosys rejects its
  unpacked per-port arrays. They are packed, and a gate-level test catches a
  defect that sits only in port 1's read path.
- `onchip_2d_repair_analyzer` inferred latches, which Yosys rejects in an
  `always_comb`. Fixed, and the Verilator LATCH lint is no longer suppressed for it.
- `grade-controller` wrote a synthesis script FaultFlow could never accept
  (leftover `$scopeinfo` cells, missing repair sources, a memory stub that fit
  only one read/write port, a hardcoded memory instance), and under shared-bus
  it pointed Yosys at a wrapper file that does not exist.

### Changed
- The Nix dev shell, and so CI, pins warptap `v0.0.4` as a flake input, so CI
  runs the `wrap-test-access`, BSDL, IDCODE and STIL tests instead of skipping
  them. Tests that need warptap skip cleanly without it, and the code around it
  is also tested against stand-ins.
- `pyproject.toml`: a new description, keywords, an authors entry and the
  documentation URL. The `test-access` extra stays at `warptap>=0.0.2`, because
  PyPI has nothing newer; the BSDL and `--idcode` need 0.0.3 and `--emit-stil`
  0.0.4, and each refuses with an upgrade message on an older one.

### Documentation
- README: a new introduction and at-a-glance table, the open-source DFT
  toolchain it belongs to (faultflow, OpenTestability, warptap), a FAQ and a
  Citing section. `CITATION.cff`: version 0.2.0, the docs URL, more keywords.
  The docs site's description and `llms.txt` are updated.

### Known limits
- The STIL has not been run on a real tester; the tests replay it against the
  RTL in simulation.
- The BSDL describes the TAP only, with no boundary register, and the
  `AccessLink` names only the first SIB of the network (an open question in
  warptap).
- The inserted test access does not yet use three options warptap 0.0.4 offers:
  `capture_sync` (status reads cross from the `clk` domain to TCK without a
  synchronizer), `chip_reset` (a chip reset does not clear `test_mode` or
  `bist_start`), and a dedicated IJTAG access instruction (a board-level EXTEST
  selects the network).

## [0.1.0] — 2026-09-22

### Added — MBIST core
- Multi-port memory support: `march-1r1w` (independent read/write ports)
  and `march-2rw` (two independent read/write ports), with cross-port
  coupling-fault injection and a named `ports:` config map alongside the
  original flat single-port form.
- The `checkerboard` algorithm, on both the research-shell path and the
  RTL wrapper-generation path — the first algorithm whose per-cycle value
  depends on address (not just phase/op-step), needed a new address-LSB
  input threaded through the DSL and both march engines.
- Dynamic (2-operation) fault model: 12 new fault primitives
  (`DYN_RDF`/`DYN_DRDF`/`DYN_IRF` × 4 sensitization orders) requiring a
  shared last-operation register and a new `sensitize.prev` DSL field, plus
  `march_raw1`, a 13-element diagnostic reference algorithm for the family.
- A march-test synthesizer that constructs a test directly from the fault
  model instead of only grading a hand-written one.
- A shared MBIST controller across multiple physical memories
  (`topology: shared-bus`): one algorithm controller time-multiplexed
  across N memories via a `mem_sel_q` sequencer, instead of one controller
  instance per memory.

### Added — Redundancy repair (BIRA/BISR)
- BIRA (redundancy analysis): a 2D solver (row + column) using a
  must-repair fixed point plus backtracking search.
- BISR: tester-driven repair (external row/column remap, no special macro
  views needed) and a fully autonomous on-chip self-repair FSM
  (analyze → decide → verify, no tester) for every march algorithm.
- On-chip column repair, first tester-driven then fully autonomous
  (`onchip_col_repair: true`), via a new heuristic 2D analyzer
  (`onchip_2d_repair_analyzer`) consuming a per-bit fail-bitmask stream.
- Repair persistence across reset: a saved repair signature can be
  reloaded into the on-chip analyzer before any access.
- On-chip diagnosis logging (`onchip_diagnosis: true`): a full-range
  fail-address accumulator that sees past the physical repair budget.
- **On-chip self-repair (row AND column) combined with the shared-bus
  controller** — a second orchestration mode in the shared-bus sequencer,
  one independent analyzer/controller/remap per memory, proven with real
  cross-memory-isolation scenarios (distinct defects in different memory
  banks, repaired independently, zero interference).

### Added — Test access / physical
- `wrap-test-access`: wraps a generated design's control/status ports
  with an IEEE 1149.1/1687 (JTAG/IJTAG) test-access network via the
  external [warptap](https://github.com/ranaumarnadeem/warptap) package,
  including wide (multi-bit) diagnosis/persistence/repair-port signals.
- A proven LibreLane hardening recipe (RTL-to-GDS closure on sky130) for
  real OpenRAM macros, including self-repair-wrapped variants, plus a
  `harden`/`fix-lef-units`/`macro-signoff` CLI surface wrapping it.
- An SoC-level demonstration: an unmodified RV32I core (PicoRV32) booting
  and running a real program through self-repaired memory.
- FaultFlow controller-logic grading (`grade-controller`, `run
  --faultflow`): blackboxes the memory macro and runs FaultFlow's
  scan-ATPG structural grading against the MBIST *controller* logic,
  emitting a self-contained, re-runnable bundle.

### Changed
- Release/distribution strategy switched from PyPI to Nix — `flake.nix`
  pins the exact toolchain CI uses; the PyPI-publish GitHub Actions
  workflow was removed. See [SECURITY.md](SECURITY.md).
- CI moved to Nix-based Ubuntu runners with a pinned toolchain
  (Icarus 13.0, Verilator 5.048, Yosys 0.62, Python 3.11, cocotb 2.x) and a
  90% coverage gate, replacing an earlier drifting `apt-get`-based setup.

### Fixed
- A latent LibreLane DRC-gating bug where macro-internal DRC was always
  fatal, silently failing every hardening run until corrected.
- `run_simulation()` never resolved shared-bus wrapper file paths
  correctly — no shared-bus config could actually be simulated end to end
  (only elaborated/linted) until this was found and fixed.
- A duplicate RTL instantiation bug where the original (pre-shared-bus)
  self-repair block rendered unconditionally alongside the new per-memory
  shared-bus self-repair loop.

## Legacy releases (PyPI-published, pre-Nix)

These predate the Nix-based release strategy above and are no longer the
supported install path (see [SECURITY.md](SECURITY.md)) — kept here for
history, not as a current reference.

### v1.1.2 — 2026-05-26
- Dependency bump: `cocotb`/`cocotb-tools` versions.

### v1.1.1 — 2026-05-11
- Path-resolution fix for a production install issue.

### v1.1.0 — 2026-05-11
- A standalone, independent CLI (separate from ad-hoc scripts), with
  unified `generate`+`simulate` (`run`), verbose logging, and clearer
  reporting output.
- Direct OpenRAM SRAM-cell synthesis support from within autoMBIST.
- Better transition-fault handling and reporting in the saboteur/wrapper
  templates.

### v1.0.1 / v0.1.1 — 2026-04-30
- Packaging metadata fix only.

### v1.0.0 — 2026-04-30
- First public release: March-C MBIST wrapper generation, saboteur-based
  fault injection (stuck-at + transition faults), fault-coverage
  calculation, and an initial March-RAW algorithm — packaged as
  `autombist` and published to PyPI.
