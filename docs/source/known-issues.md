# Known issues and limits

Current limits and gotchas, grouped by area. Each guide page also lists the
limits of its own feature; this page collects them for developers and for
anyone deciding whether autoMBIST fits a design. Planned work is in
{doc}`roadmap`.

## Toolchain

- **Icarus Verilog 13.0 is the tested version.** The dev shell pins it. On 12.0,
  which Ubuntu's `apt` installs, the generated testbenches of one-port and
  two-port controllers pass, but the test suite does not run there.
- **Verilator 5.020 or later** is needed by the algo engine (`--binary`,
  `--timing`, queues, `foreach`, `final`). The dev shell pins 5.048. Icarus
  cannot run the algo engine.
- **Tool versions move golden figures.** Yosys cell counts and Verilator
  coverage points differ between versions. On a version
  `tests/golden/tool_versions.yml` does not list, a deviation is a warning,
  not a failure (see {doc}`development`).
- **macOS:** Apple Silicon only; nixpkgs' Icarus does not build for Intel
  macOS. UrJTAG is not packaged for macOS, so the BSDL parser tests skip there, and so do
  the OpenOCD tests of the SVF.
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
  `patterns` need warptap 0.0.9 or later, Yosys and Icarus; `harden --run` needs
  Nix; `macro-signoff` needs bash, Magic, Netgen and the sky130 PDK. `autombist
  doctor` checks the tools, not the PDK.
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
- Spare columns on a memory with [byte writes](configuring.md#byte-writes): a spare column doesn't
  follow the write mask. Repair with spare rows, or tie the mask.
- `num_spare_rows * words_per_row` greater than `2**addr_width`.
- `--fault-type port-coupling` on a controller whose test is not `march-1r1w`.
- `in_field` on more than one controller, on a controller with several memories,
  or on a two-port memory.
- `data_backgrounds` on a programmable controller, which takes its background
  with each test.
- A controller named `apb`, `post` or `store` next to the MBIST top's block of
  that name.
- `power_on` with a controller on another clock, when `clocks:` doesn't give
  `clk`'s period.

Other limits of the generated RTL:

- A fixed single-port controller runs at most 8 march elements of at most 8
  operations, ascending elements first and then descending ones. It has no
  pause. For a data-retention test, or for March B, March Y or March RAW1, make
  the controller programmable ({doc}`programmable`).
- `march-ss` and `march-c-plus` exist for single-port memories only.
- No test checks the bits of a write mask one by one. A mask bit that never lets a write through
  is found. One that always does is not, because every test write uses all bits. This holds
  for a tied mask too.
- With `generate --test`, the fault-injection memory writes whole words, whatever the mask pin does.
- The on-chip 2D analyzer is a single-pass heuristic, not BIRA's exhaustive
  search. It can declare a repairable fail map unrepairable; it never passes
  a chip that is not repaired, since the verify pass re-runs the BIST. The
  deferred analyzer (`onchip_analyzer: deferred`) repairs most of the maps
  the greedy one gives up on. See {doc}`redundancy`.
- The memory that keeps a repair through power-off is yours. `repair_store:` writes
  the block that loads and saves it ({doc}`repair-store`).
- In the generated two-port `tb/` memory model, a spare lane reads X when the
  other port writes that row's spare cell in the same cycle.

## Test access

- No tool available elaborates an ICL `AccessLink`, so the one written is
  checked against the grammar and published examples only.
- The BSDL describes a TAP with no boundary register. It gives the IJTAG network's
  length after a reset; the ICL describes it with SIBs open. With
  `access_instruction: extest` in `jtag.yml`, EXTEST, SAMPLE and PRELOAD default to an
  undeclared boundary register.
- With `access: jtag` the controllers of a schedule group start on the same TCK edge.
  If that draws too much current, put them in more groups in `test.yml`.
- With `access: jtag` and more than 12 data registers, one register, `mbist_control`,
  holds every controller's controls. A fault in its chain blocks them all.
- `add_jtag` does not insert a boundary-scan register.
- The STIL pattern is replayed against the wrapped RTL in simulation. It has
  not been run on a tester.
- The SVF file is played by OpenOCD into a simulated chip. It has not been played through a
  USB cable or into silicon. It waits in seconds, so the chip's clocks must already run, at
  the period in `clocks:` or faster. After a failed check the chip stays in test mode until
  the file is played again or the chip is reset.
- `first_fail` keeps one failure per controller, not a map of them, and doesn't say which
  step of the test found it.
- `grade-controller` grades the MBIST collar, not the JTAG-wrapped netlist.

Details are in {doc}`test-access`.

## Several clocks

- RTL simulation can't show metastability, in these synchronizers or in those on the
  JTAG status reads. The tests run them at unrelated periods and with results that
  arrive a cycle late; they do not prove the crossings. Run your own clock-domain check on the MBIST top.
- The `.sdc` files hold only the clocks and say that they are unrelated, TCK included
  ([timing constraints](spec-flow.md#timing-constraints)). They have nothing about the
  crossings, so two rules are yours to keep. Don't let synthesis or retiming change the
  flops of `<name>_sync`, `<name>_jtag_sync`, `<name>_reset_sync` and `<name>_store_link`.
  And a signal wider than one bit, such as a program or a repair, crosses without a
  synchronizer: keep its delay below two cycles of the receiving clock.
- JTAG reads the `first_fail` register without a synchronizer. It holds still once the test
  is done, so read it only when `bist_done` is 1, as the generated files do. A clock-domain
  check reports this path.
- With `repair_store:` and a controller on another clock, the repair goes straight
  between the clocks, both ways: `store_*_fuse_*` from the store to the controller, and
  `link_*_repaired_*` from the link to the store. So does `copy_ok` inside the link. These
  signals are steady while they are used. Keep the delay of the paths below two cycles of
  the receiving clock.
- Chips made with 0.9.0 or earlier have no synchronizer on the JTAG controls
  (`test_mode`, `bist_start` and the others). Their STIL stops the functional
  clocks while TCK shifts, so it is safe there; stop those clocks as well when
  you drive such a chip over JTAG another way.

## Physical design

Physical design of the generated RTL belongs to your flow. These concern the examples
in this repository and OpenRAM macros. {doc}`librelane` has the details.

- **DRC errors inside OpenRAM macros** are reported and don't stop a `harden` run:
  the checking decks don't know some layers OpenRAM's cells use. LVS and antenna
  errors still stop it.
- **`sky130_sram_8b1024w` fails OpenRAM's own DRC and LVS.** Use another shape for
  silicon.
- **OpenRAM exits 0 when its DRC or LVS fails.** `ram-synth` with
  `run_drc_lvs: true` reads OpenRAM's log and fails instead.
- **OpenRAM's LEF may need `autombist fix-lef-units`** before hardening. `harden` does
  not do it.
- `macro-signoff` gives an indication only. Use `ram-synth` for a verdict.

## Repair yield

- The ITC'2020 RA Benchmarks calibration does not pass: the per-bank figures
  are 0.35 to 1.5 points off the published table. See {doc}`yield-analysis`.

## Tests

- **Shared fixtures couple unrelated tests.** `engine/faults.example.txt`,
  `BUILTIN_FAULT_TYPES` and the fault-primitive registry are read by many test
  files. A change to one can fail tests that a targeted run does not select;
  run the full software and integration suites before committing.
- **The cocotb modules in `tests/hardware/` are not collected by pytest.**
  They run when an integration test drives the Makefile or a `run_*_tb.py`
  script; a cocotb test that no integration test drives is not run in CI.
