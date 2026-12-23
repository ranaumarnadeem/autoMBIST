# Known issues and limits

Current limits and gotchas, grouped by area. Each guide page also lists the
limits of its own feature; this page collects them for developers and for
anyone deciding whether autoMBIST fits a design. Planned work is in
{doc}`roadmap`.

## Toolchain

- **Icarus Verilog 13 is required for the two-port controllers.** The dev
  shell pins 13.0. The `march-1r1w` and `march-2rw` RTL does not compile with
  Icarus 12.0, the release Ubuntu's `apt` installs.
- **Verilator 5.020 or later** is needed by the algo engine (`--binary`,
  `--timing`, queues, `foreach`, `final`). The dev shell pins 5.048. Icarus
  cannot run the algo engine.
- **Tool versions move golden figures.** Yosys cell counts and Verilator
  coverage points differ between versions. On a version
  `tests/golden/tool_versions.yml` does not list, a deviation is a warning,
  not a failure (see {doc}`development`).
- **macOS:** Apple Silicon only; nixpkgs' Icarus does not build for Intel
  macOS. UrJTAG is not packaged for macOS, so the BSDL parser tests skip there.
  The dev shell does not use ccache on macOS. The first `nix develop` builds
  cocotb from source.
- **Windows:** run everything inside WSL, with WSL's own Python (or the Nix
  dev shell inside WSL). A Windows Python cannot load cocotb's simulator
  interface or see the Linux EDA tools.
- **WSL:** work inside a WSL shell rather than passing commands through
  `wsl.exe` from PowerShell or `cmd`, where `$` expansion and quoting change
  on the way in. Scripts edited on Windows must keep LF line endings; the
  repository's `.gitattributes` forces LF for tracked files. If your
  distribution clears `/tmp` while you work, point `AUTOMBIST_ENGINE_CACHE` at
  a directory under your home.
- **External tools by command:** `generate` needs Yosys; `simulate` and `run`
  need make, Icarus and cocotb; `test` needs Verilator; `grade-controller`
  needs Yosys and a FaultFlow checkout (`FAULTFLOW_HOME`); `add_jtag` and
  `patterns` need warptap 0.0.7 or later, Yosys and Icarus; `harden --run`
  needs Nix; `macro-signoff`
  needs bash, Magic, Netgen and the sky130 PDK. `autombist doctor` checks all
  of them.
- **Paths with whitespace:** `simulate` refuses a memory model or output
  directory whose path contains whitespace, because make splits source lists
  on it.

## Generation

These combinations are refused by `generate` with a message naming them:

- A controller with `repair:` in a `--test` build. The saboteur models its
  own storage and has no spare rows.
- Spare columns without spare rows (`num_spare_rows: 0` with
  `num_spare_cols > 0`).
- Spare columns with `onchip_selfrepair` but without `onchip_col_repair`.
- `onchip_analyzer: deferred` without `onchip_col_repair`.
- `num_spare_rows * words_per_row` greater than `2**addr_width`.
- `--fault-type port-coupling` on a controller whose test is not `march-1r1w`.

Other limits of the generated RTL:

- A single-port controller runs at most 8 march elements of at most 8
  operations, ascending elements first and then descending ones. It has no
  pause, so data-retention tests run only in the algo engine, as do March B,
  March Y and March RAW1, which have no RTL controller.
- `march-ss` and `march-c-plus` exist for single-port memories only.
- The on-chip 2D analyzer is a single-pass heuristic, not BIRA's exhaustive
  search. It can declare a repairable fail map unrepairable; it never passes
  a chip that is not repaired, since the verify pass re-runs the BIST. The
  deferred analyzer (`onchip_analyzer: deferred`) repairs most of the maps
  the greedy one gives up on. See {doc}`redundancy`.
- Repair persistence is register-level: the wrapper loads a saved signature,
  but the fuse or NVM that stores it is outside autoMBIST.
- In the generated two-port `tb/` memory model, a spare lane reads X when the
  other port writes that row's spare cell in the same cycle.

## Test access

- No tool available elaborates an ICL `AccessLink`, so the one written is
  checked against the grammar and published examples only.
- The BSDL describes a TAP with no boundary register. `IJTAG_ACCESS` has no
  `REGISTER_ACCESS` entry, so UrJTAG drops that instruction; the network is
  reached through the ICL and PDL. With `--access-instruction extest`,
  EXTEST, SAMPLE and PRELOAD default to an undeclared boundary register.
- `add_jtag` does not insert a boundary-scan register.
- The STIL pattern is replayed against the wrapped RTL in simulation. It has
  not been run on a tester.
- The status synchronizers (`capture_sync`) are checked structurally;
  metastability cannot be shown in RTL simulation.
- `grade-controller` grades the MBIST collar, not the JTAG-wrapped netlist.

Details are in {doc}`test-access`.

## Several clocks

- RTL simulation can't show metastability. The tests run the synchronizers of
  `clocks:` at unrelated periods and with results that arrive a cycle late; they
  do not prove the crossings. Run your own clock-domain check on the MBIST top.
- No timing constraints are written. Treat the clocks as asynchronous to each
  other, and don't let synthesis or retiming change the flops of `<name>_sync`,
  `<name>_jtag_sync` and `<name>_reset_sync`. TCK is asynchronous to them too.
- Chips made with 0.9.0 or earlier have no synchronizer on the JTAG controls
  (`test_mode`, `bist_start` and the others). Their STIL stops the functional
  clocks while TCK shifts, so it is safe there; stop those clocks as well when
  you drive such a chip over JTAG another way.

## Physical design

Physical design of the generated RTL belongs to the integrator's flow; these
items concern the example hardening in this repository. See {doc}`librelane`.

- **Macro-internal DRC is the macro owner's.** OpenRAM's bitcell and
  periphery cells use sky130 layer/datatype pairs (such as `CFOMDROP`,
  `CNTMADD`) that the Magic and KLayout decks report as unknown
  ([librelane#519](https://github.com/librelane/librelane/issues/519)). When a
  harden config declares `macros:`, `harden` sets `ERROR_ON_MAGIC_DRC` and
  `ERROR_ON_KLAYOUT_DRC` to `false`, `MAGIC_DRC_USE_GDS` to `false` and
  `RUN_KLAYOUT_XOR` to `false`, so these counts are reported and do not stop
  the run. LVS and antenna checks still gate.
- **`sky130_sram_8b1024w` fails OpenRAM's own DRC and LVS.** It is the only
  example macro with 16 words per row; the errors are in OpenRAM's layout of
  that shape. `sky130_sram_32b256w` and `sky130_sram_32b512w` pass, with the
  vendored OpenRAM 1.2.50 and `scripts/openram-local.patch`.
- **OpenRAM exits 0 when its DRC or LVS fails.** `ram-synth` with
  `run_drc_lvs: true` reads OpenRAM's log and fails on any DRC error or LVS
  mismatch. `macro-signoff`'s raw-GDS check is indicative; use `ram-synth`
  for a verdict.
- **OpenRAM LEF units:** OpenRAM declares `DATABASE MICRONS 2000`, while
  LibreLane's sky130A technology needs 1000; the coordinates are already on
  the 1 nm grid. Run `autombist fix-lef-units` on each macro LEF before
  hardening; `harden` does not do it.
- `scripts/openram-local.patch` makes OpenRAM's timing characterization and
  datasheet non-fatal, so a crash there cannot stop the GDS, LEF and Verilog
  from being written.

## Repair yield

- The ITC'2020 RA Benchmarks calibration does not pass: the per-bank figures
  are 0.35 to 1.5 points off the published table. See {doc}`yield-analysis`.
- `yield-sweep`'s RTL trials run one at a time; the RTL engines share one
  module directory. `yield-sim`'s bitmap trials run in parallel.

## Tests

- **A `defparam` override needs `EXTRA_TOPLEVELS`.** See the hardware Makefile
  variables in {doc}`development`: without it the override is silently ignored
  and every memory keeps the fixture's default defect.
- **Shared fixtures couple unrelated tests.** `engine/faults.example.txt`,
  `BUILTIN_FAULT_TYPES` and the fault-primitive registry are read by many test
  files. A change to one can fail tests that a targeted run does not select;
  run the full software and integration suites before committing.
- **A golden update run rewrites `tests/golden/tool_versions.yml`** to the one
  version it ran on. Restore it with `git checkout` afterwards.
- **The cocotb modules in `tests/hardware/` are not collected by pytest.**
  They run when an integration test drives the Makefile or a `run_*_tb.py`
  script; a cocotb test that no integration test drives is not run in CI.
