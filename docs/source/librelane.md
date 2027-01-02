# Hardening with LibreLane

autoMBIST's output is synthesizable Verilog and SystemVerilog, and any
RTL-to-GDS flow can take it. For [LibreLane](https://librelane.org) with
[OpenRAM](https://github.com/VLSIDA/OpenRAM) sky130 macros, `autombist harden`
writes the LibreLane config, including the settings an OpenRAM macro needs.
This page covers that config, the macro contract, LEF units, macro signoff,
the designs hardened in this repository, and where autoMBIST's
responsibility ends.

## Steps

1. Build the macro with OpenRAM and check it with OpenRAM's own DRC and LVS
   (`run_drc_lvs: true`, see [Macro signoff](#macro-signoff)), in OpenRAM's
   dev shell, set up as in {doc}`installation`:

   ```bash
   autombist ram-synth --config openram.yml
   ```

   `ram-synth` prints the macro's words per row; put it in the controller's
   `repair:` block as `words_per_row`.
2. If the macro's LEF declares `DATABASE MICRONS 2000`, run `fix-lef-units` on
   it ([LEF units](#lef-units)).
3. Point the memory's `model:` in `mbist.yml` at the macro's Verilog model,
   with `read_latency: 0`, the read timing of an OpenRAM macro, and
   `tie: { wmask0: all-ones }` if your design only writes whole words (see
   [Byte writes](configuring.md#byte-writes)), and run `autombist generate mbist.yml`
   ([The macro contract](#the-macro-contract)).
4. Write a harden config ([The harden config](#the-harden-config)) and emit
   the LibreLane config. Inspect it, then run it:

   ```bash
   autombist harden --config harden.yml
   autombist harden --config harden.yml --run
   ```

`--run` runs LibreLane through `nix run github:librelane/librelane/3.0.5` on
the emitted `librelane-config.json`, with the PDK from `~/.ciel`; it needs
`nix` on `PATH`. `--librelane-ref` selects another LibreLane version and
`--pdk-root` another ciel PDK root; see {doc}`cli-reference`.

## The harden config

A YAML file that `harden` turns into a LibreLane Classic-flow config. Other keys
are ignored, except inside `design_repair`, where an unknown key is an error.

| Key | Required | Default | Sets |
|---|---|---|---|
| `design_name` | yes | | `DESIGN_NAME` |
| `verilog_files` | yes | | `VERILOG_FILES`; a non-empty list |
| `clock_port` | yes | | `CLOCK_PORT` |
| `clock_period` | | `20` (ns) | `CLOCK_PERIOD` |
| `die_area` | | LibreLane sizes the die | `[x0, y0, x1, y1]` in µm: `DIE_AREA`, with `FP_SIZING: absolute` |
| `pl_target_density_pct` | | `40` | `PL_TARGET_DENSITY_PCT` |
| `synth_strategy` | | LibreLane's (`AREA 0`) | `SYNTH_STRATEGY`: `"AREA 0"` to `"AREA 3"` or `"DELAY 0"` to `"DELAY 4"` |
| `design_repair` | | LibreLane's | Resizer slew and capacitance repair (below) |
| `macros` | | none | The hard macros (below) |
| `power` | | sky130 OpenRAM names | `vdd_net` (`VPWR`), `gnd_net` (`VGND`), `macro_vdd_pin` (`vccd1`), `macro_gnd_pin` (`vssd1`) |
| `macro_halo_um` | | `15` | Placement and PDN halos around each macro |
| `drt_opt_iters` | | `20` | `DRT_OPT_ITERS` |

`power`, `macro_halo_um` and `drt_opt_iters` apply only when `macros` is
given.

Each entry of `macros`:

| Key | Required | Default | Meaning |
|---|---|---|---|
| `name` | yes | | The macro's module name, e.g. `sky130_sram_32b512w` |
| `gds` | yes | | Path of the macro's GDS |
| `lef` | yes | | Path of the macro's LEF, in 1000 database units |
| `instance` | yes | | Hierarchical instance path from the top, e.g. `u_sram.u_macro`; must be unique |
| `location` | | `[0, 0]` | Placement in µm |
| `orientation` | | `N` | LEF/DEF orientation |

### design_repair

Tunes OpenROAD's slew and capacitance repair. A key left out keeps
LibreLane's default.

| Key | Sets | Meaning |
|---|---|---|
| `slew_margin_pct` | `DESIGN_REPAIR_MAX_SLEW_PCT`, `GRT_DESIGN_REPAIR_MAX_SLEW_PCT` | Repair to this many percent under the max transition; integer 0 to 99 (LibreLane: 20, and 10 after routing) |
| `cap_margin_pct` | `DESIGN_REPAIR_MAX_CAP_PCT`, `GRT_DESIGN_REPAIR_MAX_CAP_PCT` | The same for max capacitance |
| `max_wire_length_um` | `DESIGN_REPAIR_MAX_WIRE_LENGTH`, `GRT_DESIGN_REPAIR_MAX_WIRE_LENGTH` | Buffer wires longer than this; 0 is no limit |
| `after_global_route` | `RUN_POST_GRT_DESIGN_REPAIR` | A second repair pass on global-route parasitics (LibreLane: off) |
| `exclude_cells` | `EXTRA_EXCLUDED_CELLS` | Non-empty list of cells or wildcards kept out of synthesis and place-and-route |

The margins and the wire length apply to both repair passes. The resizer
repairs on estimated wires, which are lighter than the routed ones, and on
sky130 it buffers with the `clkdlybuf4s25_1` delay cell, which the PDK does not
exclude. `flow/newalgo/harden_mp_col.yml` uses:

```yaml
synth_strategy: "DELAY 1"
design_repair:
  slew_margin_pct: 50
  cap_margin_pct: 30
  max_wire_length_um: 300
  after_global_route: true
  exclude_cells: ["sky130_fd_sc_hd__clkdlybuf4s*"]
```

`"DELAY 1"` is there because on-chip column repair at 4 words per row has a
wide OR in the 2D analyzer, which the default area strategy maps as a chain
of gates.

### What harden sets for macros

When `macros` is given, the LibreLane config also gets:

| Variable | Value | Why |
|---|---|---|
| `MACROS` | One entry per macro name: `gds`, `lef`, and `instances` with each instance's `location` and `orientation` | LibreLane's macro declaration |
| `PDN_MACRO_CONNECTIONS` | `"<instance> VPWR VGND vccd1 vssd1"` per instance | Design nets first, then macro pins; one explicit rule per instance |
| `FP_MACRO_HORIZONTAL_HALO`, `FP_MACRO_VERTICAL_HALO` | `macro_halo_um` | Keep standard cells out of the macro's edge |
| `PDN_HORIZONTAL_HALO`, `PDN_VERTICAL_HALO` | `macro_halo_um` | Keep core power straps clear of the macro's met4 edge pins |
| `MAGIC_DRC_USE_GDS`, `RUN_KLAYOUT_XOR` | `false` | The macro is hard IP; its internals are the memory generator's to sign off |
| `ERROR_ON_MAGIC_DRC`, `ERROR_ON_KLAYOUT_DRC` | `false` | OpenRAM cells use sky130 GDS layer/datatype pairs (such as `CFOMDROP`, `CNTMADD`) that the Magic and KLayout decks report as unknown ([librelane/librelane#519](https://github.com/librelane/librelane/issues/519)). Those counts come from inside the macro; they are reported but do not stop the flow. LVS and antenna checks still fail the flow |
| `DRT_OPT_ITERS` | `drt_opt_iters` | Detailed-routing optimization iterations |

## The macro contract

LibreLane never sees a macro's circuit, only its views:

| View | Used by | LibreLane `Macro` field | Source |
|---|---|---|---|
| GDS | Final layout, signoff | `gds` (required) | OpenRAM |
| LEF | Place and route: outline, pins, obstructions | `lef` (required) | OpenRAM, after `fix-lef-units` if needed |
| Port-only Verilog | Synthesis | `vh` (optional), or a blackbox module in `VERILOG_FILES` | `flow/multimem/sky130_srams_bb.v` for the sky130 demo macros; `generate` writes `<module>_bbox.v` for the wrapper's own memory interface |
| Liberty | Synthesis and STA timing | `lib` (optional) | OpenRAM |
| Behavioral Verilog | Simulation only | none | OpenRAM, or `tb/<module>_model.v` from `generate` |

`harden` writes `gds`, `lef` and `instances`. Nothing checks that the views
agree with each other; a mismatch shows up downstream.

The generated wrapper instantiates its memory as `u_sram`, a module named by
the memory's `model:` (or `module:`) in `mbist.yml`. With the OpenRAM model as
`model:`, `u_sram` is the macro itself, so its instance path is
`u_<controller>.u_sram` with the MBIST top as the design top. OpenRAM
single-port macros have `clk0`, `csb0` (active low), `web0` (active low),
`addr0`, `din0`, `dout0`, `wmask0` and, with spare columns, `spare_wen0`. The
wrapper connects the address and data at the macro's widths (33 data bits for
32 plus one spare column), ties `spare_wen0` low unless it uses the spare
column, and drives `wmask0` as the spec's `tie:` says. A macro whose pins need
more than that takes a hand-written adapter module, named as the memory's
`module:` with its pins in `ports:`; `flow/newalgo/sram_wrap_x.sv` is an
example, which instantiates the macro as `u_macro` (instance path
`u_<controller>.u_sram.u_macro`).

Repair logic stays outside the macro. Spare rows are the macro's extra
addresses (OpenRAM widens `addr0` when asked for spare rows), and spare columns
are its extra data bits written through `spare_wen0`. The remaps, analyzers and
self-repair controller are standard-cell logic in the wrapper, so a macro
with spares needs no change to its views. See {doc}`redundancy`.

## LEF units

OpenRAM's sky130 LEF can declare `DATABASE MICRONS 2000` while its coordinates,
and the GDS, are on the 1 nm grid that LibreLane's sky130A technology (1000
database units) expects. `fix-lef-units` rewrites the declaration and, only if
a coordinate has four or more decimals, rounds every coordinate to three
(at most 0.5 nm). The GDS needs no change. A LEF already at 1000 with no deep
decimals is returned unchanged.

```bash
autombist fix-lef-units sky130_sram_32b512w.lef --out sky130_sram_32b512w_1000.lef
```

Point the harden config's `lef` at the result.

## Macro signoff

The macro's own DRC and LVS are OpenRAM's. Run them through `ram-synth` with
`run_drc_lvs: true` in the OpenRAM config, inside OpenRAM's `nix develop`
shell, which provides magic, netgen, ngspice and klayout. OpenRAM exits 0
whatever its checks find, so `ram-synth` reads OpenRAM's log and exits 1
unless it shows 0 DRC errors and an LVS match.

With the vendored OpenRAM 1.2.50 and `scripts/openram-local.patch`, the demo
macros give:

| Macro | Words per row | OpenRAM DRC | OpenRAM LVS |
|---|---|---|---|
| `sky130_sram_32b256w` | 4 | 0 | match |
| `sky130_sram_32b512w` | 4 | 0 | match |
| `sky130_sram_8b1024w` | 16 | 118 errors, in the column decoder's 4-to-16 predecoder and the bank's metal3 routing | mismatch |

The `8b1024w` failure is in OpenRAM's layout of that shape. Choose a different
macro shape for silicon.

`autombist macro-signoff` runs magic DRC and netgen LVS on a macro's GDS with
the standard sky130 magic setup, not OpenRAM's. On OpenRAM macros it reports
about a million DRC violations and an LVS mismatch even on a macro that
OpenRAM's own check passes, so its result is indicative only. It runs
`flow/multimem/signoff/run_macro_signoff.sh` from a checkout; pass `--script`
otherwise.

## Hardened designs in this repository

All were hardened with LibreLane 3.0.5 on sky130A, with the harden configs
committed next to them. Each wrapper sits around a hand-written adapter for its
macro. The READMEs give the `mbist.yml` for each. Edit the harden config's paths to
your generated wrappers and your macros after `fix-lef-units`.

| Design | Algorithm and repair | Macro(s) | Config | Result |
|---|---|---|---|---|
| `mem_subsystem_mbist` | March C, on-chip row self-repair, three wrappers | `sky130_sram_32b256w`, `32b512w`, `8b1024w` | `flow/multimem/mbist/harden.yml` | Flow completes, LVS clean |
| `selfrepair_x` | March X, on-chip row self-repair, `words_per_row: 4` | `sky130_sram_32b256w` | `flow/newalgo/harden_x.yml` | LVS, routing DRC and antenna clean; setup and hold met at 20 ns; 15 max-slew violations at the slow corners |
| `selfrepair_mp` | MATS+, on-chip row self-repair, `words_per_row: 4` | `sky130_sram_32b512w` | `flow/newalgo/harden_mp.yml` | LVS, routing DRC and antenna clean; setup and hold met at 20 ns; max-slew violations at the slow corners (54) and typical (7) |
| `selfrepair_mp` with column repair | MATS+, on-chip row and column self-repair, `words_per_row: 4` | `sky130_sram_32b512w` | `flow/newalgo/harden_mp_col.yml` | LVS, routing DRC and antenna clean; setup and hold met at 20 ns at every corner; 0 max-capacitance; max slew on 5 pins of the `clk` input net at the slow corners only |
| `soc_top_hw` | A PicoRV32 CPU with two March C on-chip row self-repair wrappers | `sky130_sram_32b256w`, `32b512w` | `flow/soc/hardened/harden.yml` | Flow completes, LVS clean |

Each has nonzero Magic and KLayout DRC counts from inside the macros, as
described above. `flow/multimem/harden.yml` hardens the same three macros
without MBIST, as a plain integration example. The figures for each run are in
`flow/multimem/mbist/README.md` and `flow/newalgo/README.md`.

### Limits

- `march-1r1w` self-repair on a dual-port macro (`sky130_sram_1r1w_32b256w`,
  `flow/newalgo/harden_1r1w.yml`) completes the flow with LVS and antenna
  clean, but Magic DRC reports `nwell.4` violations from tap-cell placement,
  an OpenROAD/sky130 limitation
  ([OpenROAD#7118](https://github.com/The-OpenROAD-Project/OpenROAD/issues/7118)).
  See `flow/newalgo/README.md`.
- `mem_subsystem_mbist` and the `march-1r1w` design were hardened before
  `words_per_row` was added to their specs, and not again since.
- No `march-2rw` design, shared controller or spec-flow MBIST top has been
  hardened.
- `harden` writes LibreLane variables only for the keys above. Any other
  LibreLane setting has to be added to the emitted JSON by hand.
- The `power` block applies to every macro: one pair of design nets and one
  pair of macro power pins for all of them.

## The handoff to physical design

autoMBIST delivers RTL, simulated, with the MBIST, repair and JTAG/IJTAG
logic in it, plus the blackbox stub and `manifest.json` that keep the memory
a boundary in synthesis (see {doc}`reports`). The designs above go through
LibreLane with OpenRAM macros as hard IP.

Timing closure, DRC and LVS closure of the full chip, IR drop, and the macros'
own signoff are the physical design team's. The slew and timing numbers above
come from one die size, placement and clock constraint each; a chip
integration sets its own.
