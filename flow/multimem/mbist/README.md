# flow/multimem/mbist — the subsystem with self-repair MBIST on every memory

`mem_subsystem_mbist.sv` is the [flow/multimem](../) 3-memory subsystem with an
autonomous on-chip self-repair MBIST wrapper around **each** memory — the tool's
whole purpose, on the realistic multi-memory design.

Each memory becomes an autombist-generated `selfrepair_<x>` wrapper
(`redundancy: {num_spare_rows: 1, onchip_selfrepair: true}`): march-C controller
+ on-chip BIRA (`onchip_row_repair_analyzer`) + on-chip BISR sequencer
(`onchip_selfrepair_ctrl`) + external row remap, around a spare-augmented memory.
A single broadcast `self_repair_start` runs all three; the top reports aggregate
`bist_done`(all) / `bist_fail`(any) / `self_repair_*`.

| Slot | Wrapper | Memory | logical A/D |
|---|---|---|---|
| u0 | `selfrepair_a` | `sky130_sram_32b256w` (1 KB) | 8 / 32 |
| u1 | `selfrepair_b` | `sky130_sram_32b512w` (2 KB) | 9 / 32 |
| u2 | `selfrepair_c` | `sky130_sram_8b1024w` (1 KB) | 10 / 8 |

## Two build views (same as the plain subsystem)

- **Self-repair loop simulation**: autombist's generated wrapper build uses
  `sram_model_spares` (with a forced defect) — the inject→detect→analyze→repair→
  re-pass loop is covered per memory by the Step E `test_onchip_selfrepair*`
  suites. `mem_subsystem_mbist` reuses those wrappers unchanged.
- **Hardening**: the memory inside each wrapper is the `sram_wrap_<x>` adapter
  (here) over the real OpenRAM macro — bridges the wrapper's plain interface to
  the macro's 33-bit word (spare col tied off) and drives `wmask0` for the
  32-bit macros. Elaboration verified (`yosys hierarchy -check` clean: 3
  wrappers + 3 real macros), **functionally** verified with self-repair
  actually running against the real macro models
  (`tests/hardware/test_mem_subsystem_mbist.py`, `read_latency: 0` — see the
  caveats below), and now also hardened end-to-end: `autombist harden --run`
  on `harden.yml` below closes clean (589 Magic / 3194 KLayout
  macro-internal DRC, LVS clean, exit 0 — see the caveats below for why
  those DRC counts are non-fatal by explicit config, not luck).

## Reproduce

```bash
# 1. Generate one self-repair controller per memory. Each memory is named by
#    its adapter module (sram_wrap_a/b/c, in this directory), and the wrappers
#    come out as <name>_<controller>: selfrepair_a, selfrepair_b, selfrepair_c.
cat > mbist.yml <<'YAML'
name: selfrepair
memories:
  # read_latency: 0 is REQUIRED for the real OpenRAM macro (see caveats below);
  # the default of 1 makes self-repair phantom-fail on it.
  a: {module: sram_wrap_a, addr_width: 8, data_width: 32, we_active_low: true, read_latency: 0,
      ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}}
  b: {module: sram_wrap_b, addr_width: 9, data_width: 32, we_active_low: true, read_latency: 0,
      ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}}
  c: {module: sram_wrap_c, addr_width: 10, data_width: 8, we_active_low: true, read_latency: 0,
      ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}}
controllers:
  # words_per_row: the macro's column-mux factor (4 for the 32-bit macros, 16
  # for sky130_sram_8b1024w; `ram-synth` prints it), so a spare replaces a
  # whole physical row.
  a: {memories: [a], test: march-c, repair: {num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true}}
  b: {memories: [b], test: march-c, repair: {num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true}}
  c: {memories: [c], test: march-c, repair: {num_spare_rows: 1, words_per_row: 16, onchip_selfrepair: true}}
YAML
autombist generate mbist.yml --out gen
# -> gen/controllers/<a|b|c>/sram_wrap_<a|b|c>/sram_wrap_<a|b|c>_mbist.v

# 2. Harden the assembled top with the proven macro recipe (dogfoods the CLI;
#    edit flow/multimem/mbist/harden.yml paths to your generated wrappers/macros):
autombist harden --config flow/multimem/mbist/harden.yml --run
```

The shared `march_c/` + `onchip_*` + `repair_remap_row.sv` RTL is identical
across the three wrappers (parameterized) — include ONE copy in the build, plus
the three `sram_wrap_*_mbist.v` wrappers, the three adapters here, the macro
blackboxes, and `mem_subsystem_mbist.sv`.

## Honest signoff caveats

- **The macros are column-muxed, so the configs set `words_per_row`.**
  OpenRAM's `datasheet.info` gives 4 words per row for `sky130_sram_32b256w`
  and `32b512w`, and 16 for `8b1024w`. (An earlier version of this note said
  all three had no muxing, because each `ADDR_WIDTH` matches
  `ceil(log2(words+spares))`. That formula gives the same width with or
  without muxing, so it proved nothing.) OpenRAM puts the column address in
  the low address bits and the spare rows after the regular rows
  (`sram_config.py` `recompute_sizes`, `bank.py`). With
  `redundancy.words_per_row` set, the remap and the on-chip analyzer work on
  physical rows: a spare replaces all 4 or 16 words of a faulty row, at
  `2**addr_width + i*words_per_row` plus the column bits.
  - Without it (the default, 1), a fault inside one word is still repaired,
    but each spare covers one word, so a broken wordline (4 or 16 faulty
    addresses) is reported unrepairable.
  - OpenRAM's behavioral `.v` gives every address its own storage, so the
    real-macro simulation here cannot show the difference; it shows that
    self-repair runs clean on defect-free macros with these settings.
    `tests/integration/test_repair_muxed_e2e.py` proves the row repair on a
    muxed model with a planted wordline defect, with a negative control at
    `words_per_row: 1`.
- **Macro-internal DRC** was root-caused, not left open: the "thousands of
  errors" originally reported here are OpenRAM SRAM-macro bitcell/periphery
  cells using legitimate sky130 GDS layer/datatype pairs (e.g. `CFOMDROP`,
  `CNTMADD`) that the local Magic/KLayout deck flags as "unknown
  layer/datatype in boundary" — a known OpenRAM/open_pdks quirk
  (`librelane/librelane#519`), not a real defect or a spares-related issue.
  `Checker.MagicDRC`/`Checker.KLayoutDRC` default to *fatal* upstream
  (`ERROR_ON_MAGIC_DRC`/`ERROR_ON_KLAYOUT_DRC` both default `True`), so this
  noise would otherwise abort `harden --run` with exit code 2. `autombist
  harden`'s `build_librelane_config()` (`src/autombist/signoff.py`) sets both
  to `false` whenever the harden config declares `macros:` (as this one
  does), which is what makes these counts (589 Magic / 3194 KLayout here)
  non-fatal and lets `harden --run` exit 0 reproducibly.
  Top-level integration P&Rs LVS-clean; see [../](../) for the full recipe
  write-up and [../signoff](../signoff) for the per-macro scripts.
- **Macro-internal DRC/LVS signoff for the three macros' own GDS — two pass,
  one fails (re-checked 2026-11-15 on OpenRAM 1.2.50).** The authority is
  OpenRAM's own DRC/LVS (its tech/cif setup), run by
  `autombist ram-synth` with `run_drc_lvs: true` inside OpenRAM's
  `nix develop` shell (magic 8.3.629, netgen 1.5.318):

  | Macro | OpenRAM DRC | OpenRAM LVS |
  |---|---|---|
  | `sky130_sram_32b256w` | 0 errors | matches |
  | `sky130_sram_32b512w` | 0 errors | matches |
  | `sky130_sram_8b1024w` | 118 errors, all in the column decoder's 4-to-16 predecoder (`pand4`) and the bank's metal3 routing | mismatch: split `vdd` and wordline nets in many cells, and at the top level `p_en_bar0` against a column-mux select |

  The earlier blocker is gone: the vendored `OpenRAM/` was 449781d2
  (2026-04-08), older than upstream's two fixes for a wordline-pin-numbering
  defect in the sky130 replica bitcell array (50772821, 8c4f4ef2); it is now
  the v1.2.50 release, with `../../../scripts/openram-local.patch` applied.
  The `8b1024w` failure is a different one, in OpenRAM's layout of that 8-bit
  word shape (the two 32-bit macros pass with the same OpenRAM, cell library
  and tools), so it is OpenRAM's to fix (reported upstream in VLSIDA/OpenRAM#340). Physical macro signoff
  is the memory generator's responsibility, not the integrator's; none of this
  touches autoMBIST's own generated RTL, or the top-level P&R LVS-clean result
  above, which treats each macro as opaque hard IP. (The macros'
  `.gds`/`.lvs.sp` are not committed — they are gitignored build products of
  `autombist ram-synth`.)

  `../signoff/run_macro_signoff.sh` (`autombist macro-signoff`) is not that
  authority: it loads the GDS into ciel's standard-flow magicrc, not
  OpenRAM's, which flags ~1.09M DRC violations and an LVS mismatch even on
  `32b256w` — the same device counts on both sides, with the extracted layout
  split into extra disconnected nets (transistor bodies, the bitcell
  wordline). See its header.
- **Self-repair timing against the real macros — `read_latency: 0` required,
  now fixed and tested.** This subsystem was originally only
  elaboration-checked (see "Two build views" above), never simulated with
  self-repair actually running. When it finally was, it exposed a real bug:
  the generator's default `READ_LATENCY=1` for the internal march-C engine is
  tuned for this project's toy behavioral fixtures (whose `dout` stays
  registered indefinitely once set) and is *wrong* for OpenRAM's real macro
  model, whose `dout0` is forced back to X shortly after every clock edge and
  only refreshed by an actual read (a realistic narrow-output-valid-window
  model). With the default, march-C samples one cycle too late and spuriously
  declares a defect-free macro unrepairable. `read_latency: 0` samples at the
  correct edge; the "Reproduce" config above now sets it. Verified end-to-end
  by `tests/hardware/test_mem_subsystem_mbist.py` (self-repair runs clean on
  all three real macros, no phantom fail/repair, and functional bus access
  still round-trips post-repair) — which also carries a negative control
  confirming it *does* fail at `read_latency: 1`, so the fix can't silently
  regress. Run it with `tests/hardware/run_mem_subsystem_mbist_tb.py`
  (Icarus-only, no LibreLane needed).
