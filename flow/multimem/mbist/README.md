# flow/multimem/mbist: self-repair on every memory

`mem_subsystem_mbist.sv` is the [three-memory subsystem](../) with a generated
self-repair wrapper around each memory: a March C- controller, the on-chip row
repair analyzer, the self-repair sequencer and the row remap. One
`self_repair_start` runs all three. `bist_done` is 1 when all are done, `bist_fail`
when any failed.

| Slot | Wrapper | Memory | Logical address and data bits |
|---|---|---|---|
| u0 | `selfrepair_a` | `sky130_sram_32b256w` (1 KB) | 8 / 32 |
| u1 | `selfrepair_b` | `sky130_sram_32b512w` (2 KB) | 9 / 32 |
| u2 | `selfrepair_c` | `sky130_sram_8b1024w` (1 KB) | 10 / 8 |

The memory inside each wrapper is a small adapter, `sram_wrap_a.sv`, `_b` or `_c`. It
instantiates the macro, ties off the spare column and drives the write mask.

This example has a hand-written top. The
[tutorial](https://ranaumarnadeem.github.io/autoMBIST/example.html) builds the same
three memories with the top and memory pins autoMBIST writes, without adapters.

## Reproduce

```bash
# 1. Generate one self-repair controller per memory. The wrappers come out as
#    <name>_<controller>: selfrepair_a, selfrepair_b, selfrepair_c.
cat > mbist.yml <<'YAML'
name: selfrepair
memories:
  # read_latency: 0 fits OpenRAM macros. With the default of 1 the controller
  # reads one cycle late and reports a good macro as unrepairable.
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

# 2. Edit the paths in harden.yml to your generated wrappers and macros, then:
autombist harden --config flow/multimem/mbist/harden.yml --run
```

The controller and repair RTL is the same in the three directories. Compile one
copy of it, the three `sram_wrap_*_mbist.v` wrappers, the three adapters, the macro
blackboxes and `mem_subsystem_mbist.sv`.

## Simulation

```bash
python tests/hardware/run_mem_subsystem_mbist_tb.py
```

It runs self-repair on OpenRAM's models of the three macros, checks that nothing
is reported or repaired on a good macro, and reads and writes through the bus
afterwards. It also checks that `read_latency: 1` fails. Repair of planted defects
is tested on injectable memories by the `tests/integration/test_onchip_selfrepair*`
tests, and repair of a whole faulty row of a column-muxed memory by
`tests/integration/test_repair_muxed_e2e.py`.

## Result

LibreLane 3.0.5 completes with LVS clean and exit code 0. The 589 Magic and 3,194
KLayout DRC counts come from inside the macros and don't stop the flow
([why](https://ranaumarnadeem.github.io/autoMBIST/librelane.html#what-harden-sets-for-macros)).
The run was made before `words_per_row` was added to the spec above and has not been
repeated with it.

## The macros' own DRC and LVS

Checked on 2026-11-15 with OpenRAM 1.2.50 and `scripts/openram-local.patch`, by
`autombist ram-synth` with `run_drc_lvs: true` (Magic 8.3.629, Netgen 1.5.318):

| Macro | OpenRAM DRC | OpenRAM LVS |
|---|---|---|
| `sky130_sram_32b256w` | 0 errors | matches |
| `sky130_sram_32b512w` | 0 errors | matches |
| `sky130_sram_8b1024w` | 118 errors, all in the column decoder's 4-to-16 predecoder (`pand4`) and the bank's metal3 routing | mismatch: split `vdd` and wordline nets in many cells, and `p_en_bar0` against a column-mux select at the top |

The `8b1024w` failure is in OpenRAM's layout of that shape, reported in
[OpenRAM#340](https://github.com/VLSIDA/OpenRAM/issues/340). Don't use that macro
for silicon. [`../signoff/`](../signoff) has the scripts behind
`autombist macro-signoff`, which gives an indication only.
