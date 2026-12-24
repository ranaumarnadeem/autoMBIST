# flow/newalgo: march-x, MATS+ and march-1r1w with self-repair

Each design here is one generated self-repair wrapper around a real OpenRAM
sky130 macro, hardened on its own with LibreLane 3.0.5:

| Design | Test and repair | Macro | Config |
|---|---|---|---|
| `selfrepair_x` | `march-x`, one spare row | `sky130_sram_32b256w` | `harden_x.yml` |
| `selfrepair_mp` | `mats-plus`, one spare row | `sky130_sram_32b512w` | `harden_mp.yml` |
| `selfrepair_mp`, column repair | `mats-plus`, one spare row and one spare column | `sky130_sram_32b512w` | `harden_mp_col.yml` |
| `selfrepair_r1w` | `march-1r1w`, two spare rows | `sky130_sram_1r1w_32b256w` (one read, one write port) | `harden_1r1w.yml` |

LVS, routing DRC and antenna are clean for the first three. The last passes LVS and
antenna but not DRC. `sram_wrap_*.sv` are the adapters between each wrapper and its
macro.

## Simulation

```bash
python tests/hardware/run_newalgo_real_macro_selfrepair_tb.py
```

It generates the first two wrappers with `read_latency: 0`, which OpenRAM macros
need, runs self-repair on OpenRAM's models, checks that nothing is reported or
repaired on a good macro, and reads and writes afterwards.

## Reproduce

```bash
# 1. Generate the wrapper. Its module is <name>_<controller>: selfrepair_x.
cat > x.yml <<'YAML'
name: selfrepair
memories:
  ram:
    module: sram_wrap_x        # the real-macro adapter in this directory
    addr_width: 8
    data_width: 32
    we_active_low: true
    read_latency: 0
    ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}
controllers:
  x:
    memories: [ram]
    test: march-x
    # sky130_sram_32b256w is column-muxed, 4 words per row (`ram-synth` prints it).
    repair: {num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true}
YAML
autombist generate x.yml --out gen_x
# -> gen_x/controllers/x/sram_wrap_x/

# 2. Edit the paths in harden_x.yml to your wrapper and macro, then:
autombist harden --config flow/newalgo/harden_x.yml --run
```

Same for `harden_mp.yml`: an `mp.yml` with memory `module: sram_wrap_mp`,
`addr_width: 9`, controller `mp` with `test: mats-plus` (macro
`sky130_sram_32b512w`), generated with `--out gen_mp`. For `harden_mp_col.yml`,
an `mpc.yml` that also has `spare_wen: spare_wen0` in the ports and
`num_spare_cols: 1, onchip_col_repair: true` in `repair`, generated with
`--out gen_mpc`.

The macros were built with OpenRAM 1.2.50 and `scripts/openram-local.patch`. Both
32-bit macros pass OpenRAM's own DRC and LVS. Their LEF already declares 1000
database units, so `fix-lef-units` was not needed.

In every table below, the Magic and KLayout DRC counts come from inside the macro
and don't stop the flow, and the clock is 20 ns.

## Row repair: selfrepair_x and selfrepair_mp

Hardened on 2026-11-19 and 2026-11-21, with `words_per_row: 4`, so the spare row
replaces a whole physical row. Exit code 0 for both.

| Check | `selfrepair_x` | `selfrepair_mp` |
|---|---|---|
| LVS | 0 errors, 0 unmatched devices or nets | the same |
| Routing DRC | 0 | 0 |
| Antenna | 0 violating nets or pins | 0 |
| Setup / hold worst slack | +11.6 ns / +0.11 ns | +8.5 ns / +0.12 ns |
| Standard cells | 5,914 | 5,190 |
| Magic / KLayout DRC | 382 / 657 | 363 / 657 |
| Max slew | 15 violations, slow corners only | 54 in the slow corners, 7 at typical |

- In the final netlists the macro's `addr0[1:0]`, the column-mux bits, come straight
  from the controller. Only the row bits pass through the remap.
- The 7 typical-corner slew violations are one chain of `clkdlybuf4s25_1` buffers on
  one net, each about 17 ps over the 750 ps limit. `design_repair`, below, avoids
  them.
- OpenROAD reports 2 floating nets (`RSZ-0020`). They are `VPWR` and `VGND`, which no
  logic cell drives.

## Row and column repair: selfrepair_mp

Hardened on 2026-11-22. The spec adds the macro's spare column: `repair:
{num_spare_rows: 1, num_spare_cols: 1, words_per_row: 4, onchip_selfrepair: true,
onchip_col_repair: true}`. A spare column replaces one physical column, so the
analyzer tracks 128 of them.

The wrapper was first simulated on OpenRAM's model, changed to share one spare cell
per physical row and to have a stuck bitline. Self-repair succeeds, and with
`words_per_row: 1` it reports the memory unrepairable, as it should.

**Timing.** It needs both the analyzer's pipeline stage, which `generate` adds when
`words_per_row` is above 1, and `synth_strategy: "DELAY 1"`. Worst setup slack at
`max_ss_100C_1v60`:

| 2D analyzer | `AREA 0` (LibreLane's default) | `DELAY 1` |
|---|---|---|
| without the pipeline stage | -1.84 ns, 8 paths per slow corner | -4.67 ns, 203 paths |
| as generated now | -1.57 ns, 8 paths | **+3.0 ns, met** |

The area strategy maps the analyzer's 32-input OR as a chain of six gates, the
delay strategy as a tree.

**Slew.** That run left 615 pins over sky130's 0.75 ns limit at the slow corner. Two
defaults of LibreLane 3.0.5 cause it: the resizer may use the slow delay cell
`clkdlybuf4s25_1` as a buffer, and it repairs to 20% under the limit on estimated
wire loads, where the routed wires gave about 1.7 times the estimate.
`harden_mp_col.yml` sets
[`design_repair`](https://ranaumarnadeem.github.io/autoMBIST/librelane.html) against both.
Each row is a full run of the same RTL:

| Design repair | Slew, slow / typical | Max cap | Worst slew (ss) | Setup slack (ss) |
|---|---|---|---|---|
| LibreLane defaults | 615 / 62 | 2 | 1.64 ns | +3.0 ns |
| delay cells excluded | 625 / 112 | 2 | 1.82 ns | +5.3 ns |
| + repair after global routing | 623 / 90 | 0 | 1.48 ns | +5.4 ns |
| + margins 50% (40% after routing) / 30% (25%) | 89 / 2 | 0 | 1.31 ns | +5.6 ns |
| + 300 µm wire length | 95 / 0 | 0 | 1.06 ns | +5.6 ns |
| **`harden_mp_col.yml`** (50% / 30% in both passes) | **5 / 0** | **0** | 1.01 ns | +5.6 ns |

Without the delay cells, the worst path gains 2.3 ns and the standard cells take 4%
less area. A 65% slew margin made OpenROAD's repair use more than 6 GB and run out of
memory.

**Result** with `harden_mp_col.yml` as committed, exit code 0:

| Check | Result |
|---|---|
| LVS | 0 errors, 0 unmatched devices or nets |
| Routing DRC | 0 |
| Antenna | 0 violating nets or pins |
| Setup / hold worst slack | +5.6 ns / +0.10 ns, no violations at any corner |
| Standard cells | 6,976 (5,190 row-only); 30,282 µm² |
| Magic / KLayout DRC | 362 / 657, macro-internal |
| Max slew | 5 pins, slow (ss) corners only; 0 at typical and fast |
| Max capacitance | 0 |

The 5 pins are one net, the `clk` input up to its first buffer (1.01 ns). Its slew
comes from the weak external driver LibreLane assumes (`inv_2`), and the resizer
does not buffer a clock input.

## march-1r1w on a dual-port macro

OpenRAM builds a macro with one read and one write port for sky130. It needs an even
number of rows in total, so two spare rows:

```bash
# 1. The macro
scripts/synthesize_sram.sh --tech sky130 --word-size 32 --num-words 256 \
  --num-rw-ports 0 --num-r-ports 1 --num-w-ports 1 --num-spare-rows 2 \
  --output-name sky130_sram_1r1w_32b256w
autombist fix-lef-units input/sky130_sram_1r1w_32b256w/sky130_sram_1r1w_32b256w.lef

# 2. The wrapper, selfrepair_r1w. A controller name can't start with a digit;
#    harden_1r1w.yml was first run when it was named selfrepair_1r1w.
cat > r1w.yml <<'YAML'
name: selfrepair
memories:
  ram:
    module: sram_wrap_1r1w
    addr_width: 8
    data_width: 32
    we_active_low: true
    read_latency: 0
    ports:
      rport: {type: r, clk: clkA, addr: addrA, dout: doutA, csb: csbA}
      wport: {type: w, clk: clkB, addr: addrB, din: dinB, csb: csbB, we: webB}
controllers:
  r1w:
    memories: [ram]
    test: march-1r1w
    # sky130_sram_1r1w_32b256w is column-muxed, 2 words per row (its datasheet.info).
    repair: {num_spare_rows: 2, words_per_row: 2, onchip_selfrepair: true}
YAML
autombist generate r1w.yml --out gen_1r1w

# 3. Harden
autombist harden --config flow/newalgo/harden_1r1w.yml --run
```

All 80 stages complete, and LVS and antenna pass. This run was made before
`words_per_row` was added to the spec above. DRC is not clean:

- **KLayout, about 520 errors**, mostly `m1.2`: inside the macro.
- **Magic, about 539 errors**, `nwell.4` (an n-well without a connected tap): outside
  the macro's own geometry, and real. These changes did not clear it:

| Change | Magic errors |
|---|---|
| Die 1000 x 850 to 1200 x 1000 µm | 837 |
| `FP_TAPCELL_DIST` 13 to 6 µm, more than twice the tap cells | 539 |
| Macro halo 15 to 40 µm | 605 |

Two open reports describe the same problem with sky130 tap cells near macros:
[OpenROAD#7118](https://github.com/The-OpenROAD-Project/OpenROAD/issues/7118) and
[OpenLane#1140](https://github.com/The-OpenROAD-Project/OpenLane/issues/1140).
