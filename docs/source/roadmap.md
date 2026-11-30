# Roadmap

Where things stand, grouped roughly by how far off they are. Nothing here is
a promise or a deadline — just an honest picture of what's built, what's in
progress, and what's further out.

## Done

- MBIST wrapper generation for single- and multi-port memories (`march-c`,
  `march-raw`, `march-1r1w`, `march-2rw`, `march-x`, `mats-plus`, `checkerboard`)
- A 43-primitive functional fault model and research shell, independent of
  any real memory macro, with nine built-in march algorithms (`march_b`,
  `march_c`, `march_c_plus`, `march_ss`, `march_x`, `march_y`, `mats_plus`,
  `checkerboard`, `march_raw1`) — a separate list from the classic-path
  wrapper-generation algorithms above
- BIRA (redundancy analysis) as a 2D solver, both row and column allocation
- Row and column repair on column-muxed memories (`redundancy.words_per_row`:
  a spare replaces a whole physical row or one physical column), tester-driven
  and on-chip, single-port, multi-port and shared-bus; `yield-sim`/`yield-sweep`
  take `--words-per-row`
- BISR — tester-driven, and (for every current algo: `march-c`, `march-raw`,
  `march-x`, `mats-plus`, `checkerboard`, and the multi-port `march-1r1w`/`march-2rw`) a fully
  autonomous on-chip self-repair FSM. march-2rw's concurrent same-cycle dual
  compare turned out not to need arbiter RTL — its algorithm table only ever
  compares both ports against the same address, verified directly against the
  table and hardened as a regression assertion, not just assumed — and its
  addition also generalized the wrapper's repair remap to one instance per
  port (previously a single shared instance that only happened to be correct
  for march-1r1w's own address-sharing structure)
- Column repair on the tester-driven path — an external `repair_remap_col`
  bit-steer mux driving a memory's `spare_wen`, composing with the row remap
- Column repair on the *autonomous on-chip* path (`onchip_col_repair: true`),
  now for every self-repair-capable algo: `march-c`/`march-raw`/`march-x`/`checkerboard`/
  `mats-plus`, and both multi-port algos, `march-1r1w` and `march-2rw`. A
  per-bit `fail_bitmask` stream from the FSM plus a new on-chip 2D heuristic
  analyzer (`onchip_2d_repair_analyzer`). Not a hardware implementation of
  BIRA's exact backtracking search — a disclosed, single-pass approximation
  that can report a repairable chip unrepairable in some cases (never a false
  pass, since verify-by-re-execution is independent of the analyzer's own
  bookkeeping), proven against a hand-constructed counterexample checked
  directly against `bira.py`, not just asserted. Neither multi-port addition
  was a mechanical repeat of the single-port case, and the two needed
  genuinely different wrapper designs from each other: the multi-port branch
  had never carried a `repair_remap_col` instance before (there is no
  tester-driven multi-port path to have built one for). `march-1r1w`'s clean
  read-only/write-only port split lets ONE instance serve the whole design,
  cross-wired across the write port's `din`/`spare_wen` and the read port's
  `dout`. `march-2rw`'s two ports are both fully read/write and can write
  DIFFERENT addresses the same cycle, so neither is exclusively "the" reader
  or writer — it needs TWO independent instances, one per port, each with its
  own `spare_wen` (`repair_remap_col` has no address input, so the two
  compose safely with no shared state to race on). A related, non-obvious
  property worth recording: `march-2rw`'s own algorithm structure (both ports
  always write the identical value when writing concurrently; both always
  read the identical address, from the identical physical storage cell, when
  reading concurrently) means a wrapper bug that swapped which port's wiring
  fed which instance would be invisible to *any* simulation — closed instead
  by render-text assertions checking the exact generated wire names
- Repair persistence across a reset, at the register level: a saved signature
  can be reloaded into the on-chip analyzer before any access
  (`onchip_repair_persistence: true`)
- On-chip diagnosis logging (`onchip_diagnosis: true`): a full-range
  fail-address accumulator (`onchip_diagnosis_log`) that captures every
  distinct failing row from the most recent self-repair analyze pass,
  independent of (and typically sized larger than) the physical spare budget
  `onchip_row_repair_analyzer` is bounded to — verified end-to-end that it
  sees defects the repair analyzer itself can't fit. Usable via direct
  `diag_valid`/`diag_addr`/`diag_overflow` pins, or through JTAG/IJTAG (see
  `wrap-test-access` below, which wraps the wide diagnosis-readback ports too)
- Faulty-spare retirement (`onchip_spare_retry: true`): when the verify pass
  shows that a spare the chip allocated is itself faulty, the chip retires it
  and repairs again on the remaining spares, instead of failing. Measured with
  `yield-sweep --self-repair --spare-retry` (see Repair Yield Analysis)
- A deferred two-pass on-chip 2D analyzer (`onchip_analyzer: deferred`) that
  repairs most of the fail maps the greedy single pass gives up on, and a
  lenient greedy default that no longer gives up before the verify pass; both
  modelled decision for decision in `autombist.yieldsim.onchip_model`
- A march-test synthesizer that constructs a test directly from the fault
  model rather than only grading a hand-written one — 27n in 14 elements at
  the default memory init value of 1, covering all 37 targeted fault types
  (50/50 fault records detected in a Verilator campaign); at init 0 it is 28n
  and leaves one type, CFWD1, uncovered
- A `checkerboard` built-in for the research shell (logical address-LSB
  parity, not physical row/column adjacency — no consumer in this toolkit
  has physical geometry). Needed a genuinely new capability, not just a new
  `.alg` file: every existing op's value was a fixed function of phase alone,
  so the DSL gained four address-DEPENDENT ops (`wc`/`wcb`/`rc`/`rcb`,
  negative op codes to avoid the wait-op space) threaded through both march
  engines. Scores 20/41 on `faults.example.txt` — the same total as march_c,
  but a different profile (catches SOF, which march_c misses; misses
  CFin/CFid, which march_c catches). Neither detects any of the 12 dynamic
  (2-operation) fault types added since -- same total, still, by coincidence
- `checkerboard` on the RTL wrapper-generation path too (`rtl/checkerboard/`
  algo+fsm+top triple) — the first classic-path algo module whose value
  depends on address, not just (phase, op_step): a new `addr_lsb` input
  (wired from the FSM's own address register) drives the write/expected-data
  mux, `{DATA_WIDTH{addr_lsb}}` or its complement, matching the research-shell
  engine's own `wc`/`wcb`/`rc`/`rcb` semantics exactly. Self-repair and column
  repair are free additions on top — `fail_bitmask` is a pure per-bit
  mismatch, never a data value, so nothing downstream needed to change.
  Verified against real Verilator: the hand-written controller drives exactly
  its own 4-element spec (address order, op structure, and per-address
  values), not just that faults get detected
- `wrap-test-access`: wraps a generated design's control/status ports with an
  IEEE 1149.1/1687 (JTAG/IJTAG) test-access network and can emit its ICL
  description, via the external [warptap](https://github.com/ranaumarnadeem/warptap)
  package — verified with a real Icarus simulation of the inserted RTL,
  reading `self_repair_busy` through the scan path after writing
  `self_repair_start`, against the real three-macro `mem_subsystem_mbist`.
  Now wraps the wide (multi-bit) ports too, not just the always-1-bit ones —
  `diag_valid`/`diag_addr` (the rest of diagnosis readback),
  `fuse_row_repair_en`/`fuse_faulty_row_addr` (repair persistence load-in),
  and any `repair_ports:` tester-driven passthrough pins — sized from a
  `--config` snapshot rather than restated by hand. This was blocked on an
  upstream `icl_parser` bug in warptap's vendored ICL parsing (fixed in
  warptap v0.0.2, confirmed directly against a real width>1 round-trip, not
  just the changelog) and verified end-to-end with two new real-Icarus tests:
  a real 12-bit write reaching the real repair-persistence FSM, and a real
  4-bit/24-bit read surviving a real clocked scan chain shared with 13 other
  instruments
- A proven LibreLane hardening recipe for real OpenRAM sky130 macros,
  including self-repair-wrapped variants across multiple algorithms
  (march-c, march-x, mats-plus) — this is the top-level place-and-route
  closure, which treats each macro as opaque hard IP. Per-macro signoff, by
  OpenRAM 1.2.50's own DRC/LVS: `32b256w` and `32b512w` pass, `8b1024w` fails
  in OpenRAM's layout of that shape
- An SoC-level demonstration: an unmodified RV32I core (PicoRV32) booting and
  running a real program through self-repaired memory, both against
  defect-injectable behavioral models and the hardened OpenRAM macros (the
  per-macro signoff result above applies)
- A shared controller across multiple memories, rather than one controller
  instance per memory: `shared_engine.sv` (research-shell simulation) plus
  `wrapper_template.j2`'s own `topology: shared-bus` config schema and RTL
  mux (generation-shell) -- one algorithm controller sequenced across N
  separate physical memories, real industry precedent (Siemens Tessent
  "shared bus architecture," Cadence Modus "shared test access bus"). v1
  shipped the flat "one controller, N memories" case; a follow-up combined
  it with on-chip self-repair -- both row-only and full 2D (row + column)
  redundancy, one independent analyzer/controller/remap per memory inside
  a second orchestration mode of the same sequencer, proven with real
  cross-memory-isolation scenarios (distinct defects in different memory
  banks repaired independently, with zero interference between them). Since
  then every redundancy feature (diagnosis log, spare retry, deferred
  analyzer, persisted signature, tester-driven repair) and the saboteur
  fault-injection path are wired per memory, and two-port memories share the
  bus for the BIST. Not yet: redundancy or fault injection with two-port
  memories on a shared bus, or a hierarchical controller-of-controllers
  orchestrator -- see engine/README.md's own "Shared-controller
  (multi-memory)" section for the v1 measured numbers and scope cuts, and
  `docs/shared-hierarchical-mbist-plan.md` (gitignored) for the full
  design, including the redundancy follow-up (§9b).
- Repair yield analysis (milestone 4): a solver-only repair-rate sweep with
  published defect mixes and placements (`yield-sim`), the same on the RTL
  from what the BIST observed or through the chip's own self-repair with
  defects in the spares (`yield-sweep`), the yield multiplier for assumed
  defect statistics (`yield-multiplier`), a minimum-spare and faulty-spare
  aware solver, and fail-bitmap shape classes. Calibrated against the
  ITC'2020 RA Benchmarks, honestly: the gate failed by 0.35 to 1.5 points, see
  [Repair Yield Analysis](yield-analysis.md)
- Evidence for a functional-safety analysis (milestone 6): `safety-report` gives
  measured coverage per fault class, and diagnostic coverage from failure rates
  you supply. It makes no ISO 26262-5 Annex D mapping, rating or ASIL claim, see
  [Using the Safety Report in an FMEDA](safety-report.md)

## Further out

- Real fuse/NVM device physics behind repair persistence (today's persistence
  is register-level: the load path exists, the storage element is out of scope)
- A broader march-algorithm library: `checkerboard` is done, on both paths
  (see above). GALPAT was investigated and deliberately not pursued --
  measured against this project's own fault registry, it detected zero
  additional faults beyond what the existing built-ins already cover, so
  there's currently no known algorithm gap worth closing
- Redundancy and fault injection for two-port memories on a shared bus; a
  hierarchical controller-of-controllers orchestrator built on top of the
  shared controller

## How to help

If any of this overlaps with something you're working on, or you'd like to
pick up an item, open an issue — see
[CONTRIBUTING.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CONTRIBUTING.md).
