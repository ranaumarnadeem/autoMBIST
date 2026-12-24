# Roadmap

Open work. Nothing here is a commitment or a date. What autoMBIST does today is
on the {doc}`home page <index>`, its limits are in {doc}`known-issues`, and the
changes of each release are in
[CHANGELOG.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CHANGELOG.md).

## Open

### Controllers and network

- Programmable tests: a repeat count per operation (hammer and read-disturb
  tests), address windows, 2^i and address-complement counting, and the
  adjacent-row and adjacent-column relations between two ports. See
  {doc}`programmable`.
- The repair store with self-repair controllers on several clocks. See
  {doc}`repair-store`.
- JTAG network trees deeper than one level of branches. See {doc}`spec-flow`.
- A run loop longer than the computed one in `patterns`.
- A controller of controllers on top of the shared bus.

### Test access

- A BSDL register entry for `IJTAG_ACCESS` (needs a change in warptap).
- Boundary-scan register insertion.
- The STIL run on a tester.
- `grade-controller` on the netlist with JTAG inserted.

### Yield analysis

- Closing the gap to the ITC'2020 benchmark figures.
- Spares shared across banks, address scrambling, several fault types in one RTL
  sweep, and RTL trials in parallel.
- A SEMI G91 export, and the yield commands in the Tcl shell.

### Macros

- `sky130_sram_8b1024w`: OpenRAM's own DRC and LVS fail for this macro with 16
  words per row.

## Not planned

- GALPAT: against this fault model it detects no fault the built-in
  algorithms miss.
- A UVM environment.
- March B as a built-in test: `march-c-plus` is shorter and detects every fault
  of the example list that March B does. March B's own claim, linked coupling
  faults, is not measured by that list.

## Helping

To pick up an open item, open an issue first; see
[CONTRIBUTING.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CONTRIBUTING.md)
and {doc}`development`.
