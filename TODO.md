# TODO

Running list of known-open work. Not a promise or a deadline — an honest
snapshot, same spirit as `docs/source/roadmap.md`. Update this alongside the
work it describes; don't let it silently go stale the way
`docs/source/roadmap.md` did (see below).

## Unreleased

On `main`, not released: programmable MBIST, the spec-file flow (`init`,
`generate mbist.yml`, `add_jtag jtag.yml`, `patterns test.yml`) with the old
commands removed, and plain JTAG (`access: jtag`, `idcode: off`). See
`CHANGELOG.md` `[Unreleased]`. Open from that work:

- `--bist-cycles` (a longer run loop than the computed one) has no
  replacement in `patterns`.
- FaultFlow still reads the old `manifest.json` `test_access` block, which no
  command writes now; it needs to read `chip.json` and the warptap netlist
  attributes instead (FaultFlow side).
- Sections below that name `wrap-test-access`, `generate --emit-manifest` or
  `program` describe work done with the old commands; `add_jtag` and
  `generate` do the same now.

## Diagnosis & yield analysis (milestone 4, released in 0.4.0) — still open

Documented in `docs/source/yield-analysis.md`.

- The ITC'2020 gap: the per-bank reading is 0.35-1.5 points off Table II at
  every count. Any further reading is post-hoc and must be labelled so.
- Deferred: shared (global/common) spares across banks,
  address scrambling, mixed fault types in one RTL sweep, parallel RTL
  trials (`yield-sim`'s bitmap trials already run in parallel; the RTL
  engines share one module directory), run-length names for unknown shapes,
  a `PART_FIX`/SEMI G91 export, Tcl shell commands for the yield commands.
- `docs/diagnosis-yield-analysis-plan.md` (gitignored) is superseded by
  `docs/source/yield-analysis.md`.

## Shared-bus follow-ups (deliberately deferred, not urgent)

Every redundancy feature (on-chip self-repair with its diagnosis log, spare
retry, deferred analyzer and persisted signature; tester-driven repair) and
`--test` are wired per memory under `topology: shared-bus`, for single-port and
two-port memories. Not built:
- A hierarchical controller-of-controllers orchestrator built on top of
  the shared-bus controller (the "pattern 2" case from the original
  shared/hierarchical scoping doc — deliberately not started before the
  flat case was proven, which it now is).

## FaultFlow integration — status re-verified 2026-09-28

- FaultFlow controller-grading (`grade-controller`, `run --faultflow`) —
  **works end to end against a real FaultFlow, verified 2026-09-28.** The
  bundle now hands synthesis to FaultFlow's autoMBIST integration (driven by
  the manifest below: every instrument standalone, memory blackboxed), then
  runs scan insertion, `scan-check` (the old bundle skipped it, so it could
  never reach ATPG) and scan stuck-at ATPG with the memory's outputs treated
  as unknown. Everything a run writes stays in the bundle; it used to run
  from inside the FaultFlow checkout and write its output there. A `--test`
  build is graded as its clean collar, so `run --test --faultflow` reports
  array and controller coverage together. The live tests
  (`tests/integration/test_grade_controller.py`, marker `faultflow`) run
  whenever `$FAULTFLOW_HOME` and Yosys are available. Example, 16x4
  `sram_1rw` with march-c: controller 554/680 (81.47%), 126 faults
  testable only through the memory.
- JTAG/IJTAG-wrapped designs (the old `wrap-test-access --manifest`'s
  `test_access` block; now `add_jtag`'s `chip.json`, see Unreleased) — FaultFlow now builds the JTAG-wrapped netlist from that block
  (`faultflow/integrations/autombist.py`): the TAP and IJTAG network are
  kept out of scan and tested through TCK, or made scan flops with
  `scan_tap`. Not re-verified end to end from autoMBIST's side, and
  autoMBIST's `grade-controller` bundle still grades the collar only.
- Part B (autoMBIST bug fixes) — **confirmed fixed** (2026-09-22): sim-time
  fault-mask re-randomization, the `REPO_ROOT`/`--out` path-resolution bug,
  and the hardcoded `READ_LATENCY`. The "O(depth)/clock transition saboteur"
  item was **not** re-checked — still open/unverified.
- v3 (IEEE-1500 intest on the blackboxed memory boundary) — FaultFlow ships
  `intest`/`extest`, but autoMBIST never uses them; that wiring is undone.

### Instance manifest (synthesis plan) — done on both sides

`generate --emit-manifest` writes `manifest.json`: every instance with its
`hierarchical_path`, `module_type`, instantiation `parameters`, `sources`,
and `hierarchy_hint` — `"blackbox"` for memories (read the
`<memory_name>_bbox.v` stub `-lib`), `"separate"` for test instruments (MBIST
controller, self-repair, diagnosis, remaps: synthesize each standalone with
`chparam`, blackbox it in the glue synth, splice back — per the Yosys team's
advice to synthesize test instruments apart from the core). Proven
sufficient with Yosys alone (no FaultFlow code): driven only by the
manifest, every block synthesizes standalone to pure sky130 cells and the
glue synthesizes with every block as a `-lib` stub, with the manifest's
instance paths matching the glue's cell names exactly — for every
configuration tried (dedicated single-/multi-port incl. march-2rw and
march-1r1w, tester-driven and on-chip repair, shared-bus). FaultFlow now
consumes it (`faultflow/integrations/autombist.py`, `ff.py
autombist-generate`): per-block synthesis with parameter-carrying stubs, then
`compose_soc` splices the blocks into one netlist, checked driver-clean by
Yosys and at gate level (BIST passes a good memory, fails a stuck-bit one).

- **Reverted** (2026-09-27): baking `(* keep_hierarchy *)` into the repair
  RTL. Yosys keeps the hierarchy, but FaultFlow's loader only simulates the
  top module's cells and hard-fails on unknown types, so it broke grading.
- **Fixed, autoMBIST RTL that was not Yosys-synthesizable** (Icarus/Verilator
  always simulated them fine; nothing had ever run them through Yosys):
  - ~~`topology: shared-bus` loses its memories in synthesis~~ — **fixed
    2026-09-27**. The wrapper's per-memory arrays were unpacked, and Yosys
    lowered the variable-index read `sram_dout_arr[mem_sel_q]` to a
    never-written `$mem`, so `opt_clean` deleted every memory instance; with
    the read data undefined it also optimized the compare path, so the
    synthesized BIST passed a DEFECTIVE memory too (RTL simulation was always
    fine). Now packed arrays; proven at gate level by
    `tests/integration/test_synthesized_bist_e2e.py` (synthesized collar,
    real cocotb run: passes a good memory, fails `sram_1rw_stuck_bit.v`).
  - ~~march-2rw not synthesizable~~ — **fixed 2026-09-27**:
    `march_2rw_algo.sv`'s per-port outputs (and `march_2rw_fsm.sv`'s matching
    wires) were unpacked arrays, which Yosys's SV frontend rejects outright;
    now packed. `test_synthesized_bist_e2e.py` covers it at gate level with a
    defect only in port 1's read path, so port 1's own compare is proven to
    survive synthesis.
- ~~JTAG/IJTAG instances not enumerated~~ — **done 2026-09-27**.
  `wrap-test-access --manifest DIR` alone derives its sources from the manifest
  with the memory's stub in place of the model, so the JTAG-wrapped netlist
  keeps the memory blackboxed (this reconciles the collar and JTAG-wrapped
  netlists, previously two unrelated outputs), writes into `DIR/test-access/`,
  and records a `test_access` synthesis plan: every instance of the wrapped
  top (TAP, one SIB per port, one TDR bit per port bit, MBIST blocks under
  their parameter-specialized module names, the memory) plus each
  instrument's SIB and ordered TDR bits, enumerated by re-reading the output
  through warptap's own ingest (not predicted). Proven sufficient with Yosys
  alone by `tests/integration/test_testaccess_manifest_e2e.py` (every block
  standalone from the wrapped file; glue with them blackboxed leaves exactly
  the listed instances). BSR (boundary-scan register) insertion is a
  separate warptap step `wrap-test-access` does not do.
- ~~Consuming the manifest in the FaultFlow repo~~ — done there
  (`faultflow/integrations/autombist.py`, `autombist-generate`): per-block
  and glue synthesis for the collar or the JTAG-wrapped netlist, splice,
  then `sim`/`scan`.

### Network access description (BSDL) — autoMBIST side done, two things open

`wrap-test-access --emit-icl` now writes the BSDL its ICL `AccessLink` names, plus
`--tck-max-freq-mhz`, `--idcode`, and `bsdl_path`/`tap` in the manifest.

- **warptap in CI** is done through the flake: `flake.nix` pins a warptap release tag as a
  source input (`flake.lock` fixes the commit), so CI runs the wrap-test-access, BSDL and
  IDCODE tests instead of skipping them. Move it with
  `nix flake lock --update-input warptap`. The packaged CLI (`nix run`) builds warptap
  from the same pinned source, so `wrap-test-access` works there too.
- **The `AccessLink` lists every top-level SIB** (warptap 0.0.7). No tool available
  elaborates one, so it is checked against the grammar and published examples only.
- **The BSDL is checked by UrJTAG, not by a strict tool** (TAP-only, so one that needs a
  boundary register rejects it). UrJTAG's parser reads it as the manifest states it
  (`tests/integration/test_bsdl_e2e.py`, Linux only: nixpkgs has no macOS UrJTAG). Two
  things it shows, both warptap's to settle: `IJTAG_ACCESS` has no `REGISTER_ACCESS`
  entry, so UrJTAG drops it; behind EXTEST, EXTEST/SAMPLE/PRELOAD default to an
  undeclared boundary register.

### STIL pattern export (milestone 5): done, one thing open

`wrap-test-access --emit-stil` writes `<top>_run_mbist.stil` through warptap 0.0.4's
`to_stil`: a TRST/reset lead-in, the run_mbist TCK cycles and clk run loop, every pin of
the wrapped top declared. It is replayed against the wrapped RTL (good memory passes, a
stuck bit fails exactly the bist_fail compare, a short run loop the bist_done one) and
accepted by Semi-ATE-STIL (`tests/integration/test_stil_e2e.py`).

- **Not run on a real tester.** The replay is a simulation of what one would apply.

### Harden the inserted test access: done

`wrap-test-access` turns on all three of warptap 0.0.4's options by default
(cli-reference.md, *Hardened for silicon*):

- **`capture_sync` on every status read:** each status bit is captured through a two-flop
  TCK synchronizer (`bc1_shift_only_sync`), checked structurally; metastability itself
  cannot be shown in RTL simulation.
- **`chip_reset` on the control writes**, tied to `rst_n`: a chip reset clears
  `test_mode`/`bist_start`. Replayed: after `bist_start=1` a chip reset leaves `bist_done`
  at 0, where the netlist without it reruns the BIST.
- **`IJTAG_ACCESS` (`IR 4'b1100`) selects the network**, and EXTEST, SAMPLE and PRELOAD
  select BYPASS. Replayed: scans under EXTEST leave the network as reset, where a
  network behind EXTEST starts the BIST. PDL, vectors, STIL, BSDL, ICL `AccessLink` and
  manifest follow; `--access-instruction extest` keeps 0.2.0's network. This changes the
  opcode a tester loads: 0.2.0's PDL/STIL do not reach a 0.3.0 network.

The manifest records all three in the fields FaultFlow's parser already reads
(schema 1.1.0). Not checked here: FaultFlow grading a network wrapped this way end to
end (its own integration tests against a 1.1.0 manifest).

## Housekeeping

- ~~`main` significantly behind `dev`~~ / ~~no tagged release since the
  Nix migration~~ — resolved 2026-09-22: `dev` merged into `main` and
  `0.1.0` tagged as the first Nix-era release.
- ~~`docs/source/roadmap.md` is stale~~ — fixed 2026-09-22: GALPAT's status
  corrected (investigated and deliberately not pursued, not "open"), the
  shared-controller + on-chip self-repair combination moved from "Further
  out" into "Done" (row + column), and the diagnosis-logging bullet's
  stale "JTAG/IJTAG wrapping still pending" note removed (`wrap-test-access`
  already covers it). `yield-sweep`/milestone 4 deliberately still excluded.
- **Per-macro OpenRAM signoff (DRC/LVS on the macros' own GDS)** —
  re-checked 2026-11-15 after updating the vendored `OpenRAM/` from
  `449781d2` to the v1.2.50 release (plus `scripts/openram-local.patch`),
  with OpenRAM's own DRC/LVS through `ram-synth`'s `run_drc_lvs: true`:
  `sky130_sram_32b256w` and `32b512w` pass. Still open:
  - `sky130_sram_8b1024w` fails OpenRAM's own check (118 DRC errors, all in
    the column decoder's 4-to-16 predecoder `pand4` cells and the bank's
    metal3 routing; LVS mismatch). It is the only demo macro with 16 words
    per row. OpenRAM's layout of that shape, not this project's RTL; likely
    the same family as upstream's open VLSIDA/OpenRAM#340.
  - The `.gds`/`.lvs.sp` of the passing macros are regenerated build
    products, not committed, so the result is reproducible but not stored.
- **Column-muxed macros (`redundancy.words_per_row`)** — row repair now
  replaces a physical row. Still open:
  - ~~The real-macro wrappers with `words_per_row` set have been simulated,
    not re-hardened~~ — `selfrepair_x` (march-X, `sky130_sram_32b256w`, 4
    words per row) hardened 2026-11-19: LVS, routing DRC and antenna 0,
    timing met (`flow/newalgo/README.md`). `selfrepair_mp` (MATS+,
    `sky130_sram_32b512w`, 4 words per row) hardened 2026-11-21, the same
    checks clean, and on 2026-11-22 with on-chip column repair too
    (`harden_mp_col.yml`): clean and timing met, but only with the analyzer's
    pipeline stage and `synth_strategy: "DELAY 1"`; its 615 max-slew
    violations came down to 5 (the `clk` input port, slow corner) with the
    `design_repair` harden options. The other hardened designs here were not
    re-run with them and still have their own few slow-corner slew
    violations. Not yet re-hardened: `flow/multimem/mbist` and march-1r1w.
  - ~~The 1r1w macro's words per row is unknown~~ — done 2026-11-19: 2, from
    its `datasheet.info`; `flow/newalgo`'s 1r1w config sets it, and
    march-1r1w is simulated against a 2-words-per-row dual-port model.
  - ~~Column repair under muxing is rejected~~ — done 2026-11-19: a spare
    column replaces one physical column (one bit of one word column), on the
    tester-driven and on-chip paths, tested against a model that shares the
    spare cell across the row. Single-port, multi-port (march-1r1w and
    march-2rw) and shared-bus, done 2026-11-21. A march-2rw remap fed the
    other port's column bits passes simulation (solid backgrounds, one
    mission-mode address), so the render test checks each instance's wiring.
  - ~~`yield-sim`/`yield-sweep` model one word per row~~ — done 2026-11-19:
    both take `--words-per-row`, with spare columns too.
- ~~MAINTAINERS.md does not exist yet~~ — done 2026-09-22.
- ~~GitHub repo description/topics refresh~~ — done 2026-09-22 (description
  now mentions shared-bus/multi-memory + row/column repair; added
  `openram`/`sky130`/`jtag` topics).
- ~~`CONTRIBUTING.md`'s test-tier guidance doesn't warn about the slow
  shared-bus/yield-sweep integration tests~~ — done 2026-09-22.
- ~~`docs/source/*.md` full audit~~ — done 2026-09-23: all 17 pages read in
  full (8 previously, 8 more in a parallel pass, `roadmap.md` separately).
  12 real findings fixed (biggest: `multi-port-guide.md` flatly claimed
  march-2rw does not and will not support on-chip self-repair — it does,
  row and column both). `quickstart.md` verified clean by reproducing its
  commands against a live install, not just reading it.
