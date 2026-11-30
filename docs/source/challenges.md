# Challenges

Some of what we ran into while building this, in plain terms.

## Toolchain version sensitivity

Different builds of `magic` gave inconsistent results when running DRC on the
same generated macro — the check would report very different violation counts
depending on which build was used, in a way that turned out to be a magic
version issue rather than a real problem with the macro. We worked around it
by building the specific magic version the flow was actually validated
against and using that consistently.

## OpenRAM spare columns

Generating macros with spare *columns* enabled surfaced a couple of rough
edges: one geometry hit an edge case in how a write mask interacted with the
spare column, and characterization crashed on another. The write-mask one is
fixed at the root cause (the emitted Verilog was sizing the base write to
exclude the spare columns, orphaning the top data bit), now upstream in
OpenRAM 1.2.50. The characterization one is a local patch
(`scripts/openram-local.patch`) that makes timing characterization and the
datasheet that reads it non-fatal, so they cannot abort before the GDS, LEF
and Verilog model are written.

For a long time we sidestepped the whole area by using row-only spares, which
matched the repair granularity we then needed. That is no longer the case:
column repair is implemented and proven, and the proof deliberately runs
against a macro generated *with* a spare column so the behavioural model's
spare-write semantics are checked against real OpenRAM output rather than only
against themselves. Repair also has to handle column muxing
(`redundancy.words_per_row`): every sky130 macro built here has 2, 4 or 16
words per row, and until that option existed a spare row replaced one word
rather than a physical row. Spare columns were the harder half. OpenRAM routes
them around the column mux, so a spare column has one cell per physical row,
shared by every word in it, and its behavioural `.v` hides this by giving each
word its own spare bit. Column repair under muxing therefore names a physical
column (one bit of one word column), and is tested against a model that shares
the cell, with a control that shows a per-bit repair failing on it. The yield
commands (`yield-sim`, `yield-sweep`) model muxing too, with `--words-per-row`.

## LEF units

OpenRAM's LEF output declares a coordinate grid that doesn't match what the
sky130A PDK expects, even though the underlying coordinates (and the GDS) are
already on the right grid. It's a small, mechanical fix —
`autombist fix-lef-units` applies it automatically now.

## Macro-internal DRC noise

OpenRAM's own bitcell/periphery cells use a handful of GDS layer/datatype
pairs (things like `CFOMDROP`, `CNTMADD`) that are legitimate sky130
mask-operation layers, but are internal to the macro's own geometry and
aren't in the local Magic/KLayout DRC deck — so they get flagged as "unknown layer/datatype in
boundary". That's a known OpenRAM/open_pdks integration quirk, not a defect
in autoMBIST's own logic (see
[librelane/librelane#519](https://github.com/librelane/librelane/issues/519)),
but Magic and KLayout both treat DRC violations as fatal by default, so
whether that macro-internal noise aborted a `harden --run` outright used to
depend on whatever LibreLane defaulted to upstream rather than anything this
project pinned itself — not actually reproducible. `autombist harden` now
sets `ERROR_ON_MAGIC_DRC` and `ERROR_ON_KLAYOUT_DRC` to `false` itself
whenever a config declares `macros:`, alongside the `MAGIC_DRC_USE_GDS`/
`RUN_KLAYOUT_XOR` stance above, so those counts are deterministically
advisory now rather than accidental. They're still nonzero counts coming
from inside the macro, though: macro-internal geometry belongs to whoever
produced the macro, not to this project.

## OpenRAM macro-level DRC/LVS signoff

A separate, more serious issue than the layer/datatype noise above: the
per-macro DRC/LVS check (`flow/multimem/signoff/run_macro_signoff.sh`) was
found to have never actually run against real PDK data — `PDK_ROOT` was set
in the script but never `export`ed, so a "clean" 0-violation result meant
"nothing was checked," not "nothing was found." Fixing that surfaced a real
LVS mismatch, root-caused (not merely worked around) to the vendored
`OpenRAM/` checkout predating two upstream fixes for a wordline-pin-numbering
defect in the sky130 replica bitcell array. Reproducing OpenRAM's own
authoritative regeneration flow independently confirms the same failure
inside OpenRAM's own module, before any openMBIST-authored logic runs.

The vendored checkout has since been updated to OpenRAM v1.2.50 with
`scripts/openram-local.patch`, which carries those fixes. Under OpenRAM's own
DRC/LVS (`autombist ram-synth` with `run_drc_lvs: true`, which fails unless
OpenRAM's log shows zero DRC errors and an LVS match), `sky130_sram_32b256w`
and `sky130_sram_32b512w` pass; `sky130_sram_8b1024w` fails, from OpenRAM's
layout of that 16-words-per-row shape (likely VLSIDA/OpenRAM#340). The
raw-GDS script is indicative only. (No `.gds` or `.lvs.sp` is committed here
— `.gitignore` excludes `OpenRAM/` and `*.gds`, and the macros are produced
on demand by `autombist ram-synth`. What the repo tracks for these memories
is RTL, configs and small behavioural models.) This doesn't implicate
autoMBIST's own generated RTL — physical macro signoff is the memory
generator's responsibility, not the integrator's — and it doesn't affect the
top-level LibreLane P&R closure, which treats each macro as opaque hard IP.
See `flow/multimem/mbist/README.md`'s "Honest signoff caveats" or
`run_macro_signoff.sh`'s own header for the full root-cause writeup.

## Toolchain setup on Windows/WSL

Wiring up the physical-design tools (magic, netgen, klayout, LibreLane) took
some trial and error to get consistent within a WSL environment — mostly
around PATH resolution and matching library versions.

`autombist doctor` now surfaces exactly this up front — it checks for
make/iverilog/cocotb/verilator/yosys/nix/bash/magic/netgen/tkinter, warptap (and
whether it is new enough for `--emit-stil`) and the
`FAULTFLOW_HOME` env var in one shot and prints which commands each one
unblocks, instead of finding out via a failed command halfway through a run.
`harden --run` checks for `nix` and `macro-signoff` checks for `bash` before
invoking, each pointing Windows users at WSL or Git Bash directly rather than
surfacing a raw subprocess traceback.
