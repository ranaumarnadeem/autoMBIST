# flow/multimem: three OpenRAM sky130 memories on one bus

`mem_subsystem.sv` is a small example design with three OpenRAM sky130 macros of
different sizes and no MBIST. It checks that the macros themselves go through
LibreLane. The same design with a self-repair controller on each memory is in
[`mbist/`](mbist/).

| Slot | Macro | Size | Macro pins | Outline (LEF) |
|---|---|---|---|---|
| 0 | `sky130_sram_32b256w` | 32 bits x 256 (1 KB) | 9 address, 33 data, `wmask0[3:0]` | 480 x 223 µm |
| 1 | `sky130_sram_32b512w` | 32 bits x 512 (2 KB) | 10 address, 33 data, `wmask0[3:0]` | 483 x 325 µm |
| 2 | `sky130_sram_8b1024w` | 8 bits x 1024 (1 KB) | 11 address, 9 data, no write mask | 468 x 285 µm |

Each macro has one spare row, addressed above the last word, and one spare
column, which is the extra data bit. The designs here use the spare row only. The
`mbist/sram_wrap_*` adapters bring the macro's `spare_wen0` out as a port when
`NUM_SPARE_COLS` is above 0, for a design that uses the spare column.

## Files

- `mem_subsystem.sv`: the design. `mem_sel` picks a memory on one synchronous bus,
  and the read mux uses the select of the cycle before.
- `sky130_sram_*.v`: OpenRAM's behavioral models, for simulation.
- `sky130_srams_bb.v`: the macros' ports only, for synthesis. Never compile both
  views into one build.
- `harden.yml`: the harden config.

The GDS (9 to 17 MB each) and LEF are not in the repository.

## Building the macros

Set up OpenRAM as in
[Installation](https://ranaumarnadeem.github.io/autoMBIST/installation.html), then
run `autombist ram-synth` once per macro. The
[tutorial](https://ranaumarnadeem.github.io/autoMBIST/example.html#build-the-macros)
has the config for each. One macro takes tens of minutes.

If you compile other shapes, note:

- On sky130 both spare counts must be odd (1 and 1, or 3 and 1) for the usual even
  numbers of rows and columns, because the bitcell array is tiled in pairs.
- `scripts/openram-local.patch` keeps a crash in OpenRAM's timing characterization
  from stopping the GDS and LEF.
- The checked-in models differ from OpenRAM's output in two ways. All three
  have `` `timescale 1ns/1ps ``, without which their delays take the simulator's
  default unit and every read returns X. In `sky130_sram_8b1024w.v`, a write covers
  all 8 data bits, where OpenRAM's writer left out the top one for a macro with a
  spare column and no write mask.

## Testing

From the repository root, inside `nix develop`:

```bash
python tests/hardware/run_mem_subsystem_tb.py
```

It writes and reads each memory at its boundary addresses and its first spare-row
address, checks that a write to one memory leaves the others alone, and switches
`mem_sel` on back-to-back reads.

## Hardening

Edit the macro paths in `harden.yml`, then:

```bash
autombist harden --config flow/multimem/harden.yml --run
```

Result with LibreLane 3.0.5: 0 detailed-routing violations, LVS clean including
power, no antenna violations, a die of 784,000 µm² with 4,158 standard cells. The
DRC counts inside the macros (529 in Magic, 3,194 in KLayout) come from OpenRAM's
own cells and don't stop the flow. OpenRAM's own DRC and LVS pass for the two
32-bit macros and fail for `sky130_sram_8b1024w`. No timing library is built for
the macros, so timing analysis treats them as black boxes.

[Hardening with LibreLane](https://ranaumarnadeem.github.io/autoMBIST/librelane.html)
explains the settings `harden` writes for macros and the macros' own signoff.
