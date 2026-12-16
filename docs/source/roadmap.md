# Roadmap

What autoMBIST does today and what is open. Nothing here is a commitment or a
date. Release-by-release changes are in
[CHANGELOG.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CHANGELOG.md);
current limits are in {doc}`known-issues`.

## Done

### MBIST insertion

- Wrapper generation for single-port memories (`march-c`, `march-raw`,
  `march-c-plus`, `march-ss`, `march-x`, `mats-plus`, `checkerboard`) and
  two-port memories (`march-1r1w`, `march-2rw`), with configurable read latency, write-enable
  polarity and port names. See {doc}`configuration` and
  {doc}`multi-port-guide`.
- A standalone self-checking testbench (`tb/`) with a behavioral memory model,
  a blackbox stub for synthesis, and a `manifest.json` synthesis plan.
- Fault injection on the generated RTL (`--test`): stuck-at, transition and,
  for `march-1r1w`, port coupling.
- One controller shared by several memories (a controller with several
  `memories`), with
  every redundancy option and `--test` wired per memory, for single-port and
  two-port memories. See {doc}`shared-bus`.
- The spec flow: one `mbist.yml` for every memory and controller, sizes and
  pins read from the memory models, an MBIST top, a reviewable JTAG network
  with one branch per controller, a chip record, and new tester patterns after
  tape-out from `test.yml`. See {doc}`spec-flow`.

### Redundancy and repair

- BIRA: an exact 2D solver for spare rows and columns, aware of faulty spares
  and minimum spare counts.
- Tester-driven repair through repair pins: row and column remaps, for
  single-port and two-port memories.
- On-chip self-repair for every RTL algorithm, single-port and two-port, with
  row repair or row and column repair.
- Row and column repair on column-muxed memories (`words_per_row`): a spare
  replaces a physical row or a physical column.
- A greedy on-chip 2D analyzer by default and a deferred two-pass analyzer,
  both modelled decision for decision in `autombist.yieldsim.onchip_model`.
- Faulty-spare retirement (`onchip_spare_retry`), an on-chip diagnosis log
  (`onchip_diagnosis`) and a register-level persisted repair signature, rows
  and columns (`onchip_repair_persistence`), with the repair self-repair worked
  out on output pins to store (`onchip_repair_output`).

All of it is described in {doc}`redundancy`.

### Test access and handoff

- Data backgrounds for the fixed controllers (`data_backgrounds:`): one BIST repeats
  the test under several data words and finds shorts inside a word. See
  {doc}`configuring`.
- Programmable MBIST (`programmable:`): the controller reads its march test,
  data background and retention pauses from pins, loaded over JTAG after
  tape-out, and runs its built-in test when they idle. Every memory shape
  and option. See {doc}`programmable`.
- `add_jtag`: an IEEE 1149.1 TAP and IEEE 1687 network over every controller's
  control and status ports, including the wide diagnosis, fuse and repair
  ports. Writes ICL, BSDL, PDL, TCK vectors, a JTAG testbench and STIL.
  Status reads are synchronized, a chip reset clears the control writes, and
  the network sits behind its own `IJTAG_ACCESS` instruction. See
  {doc}`test-access`.
- APB access (`apb:`): a register block in the MBIST top and a C header, so
  the chip's own CPU can start a test, load a program and read the result in
  the field. See {doc}`apb-access`.
- A power-on self-test (`power_on:`): a block in the MBIST top that runs every
  controller, or its self-repair, after reset, in groups, with a cycle limit
  and one pass/fail result on pins and over APB. See {doc}`power-on`.
- A repair store (`repair_store:`): a block in the MBIST top that keeps the
  on-chip repair in the chip's rewritable memory, loads it after a reset and
  saves a new one on request. See {doc}`repair-store`.
- An in-field test (`in_field:`): a March SS test that keeps the memory's
  contents, with an early stop, on pins, APB and JTAG. See {doc}`in-field`.
- Controller grading with FaultFlow (`grade-controller`): scan ATPG on the
  MBIST logic, driven by the manifest.
- Example LibreLane hardening of wrapped OpenRAM sky130 macros, with `harden`,
  `fix-lef-units` and `macro-signoff`. See {doc}`librelane`.

### Fault-model research

- A 43-primitive functional fault model, including two-cell coupling, dynamic
  two-operation faults, data retention and half-select disturb, with a DSL for
  adding fault types. See {doc}`algo-shell-guide`.
- Nine built-in `.alg` algorithms (`checkerboard`, `march_b`, `march_c`,
  `march_c_plus`, `march_raw1`, `march_ss`, `march_x`, `march_y`,
  `mats_plus`), two-port and shared-controller campaigns, and grading of your
  own controller FSM, including a check of the march sequence it drives.
- A march-test synthesizer that builds a test from the fault model: 27n in 14 elements at the default memory init value of 1, covering all 37 targeted fault types; at init 0 it is 28n and leaves CFWD1 uncovered.
- Diagnosis and fail-bitmap reports. See {doc}`diagnosis-reports`.

### Analysis

- Repair-yield analysis: `yield-sim` (solver only), `yield-sweep` (on the RTL,
  or through the chip's own self-repair) and `yield-multiplier`. See
  {doc}`yield-analysis`.
- `safety-report`: coverage per fault class and, from failure rates you
  supply, diagnostic coverage, for use in an FMEDA. It makes no ISO 26262
  rating or ASIL claim. See {doc}`safety-report`.

## Open

- Programmable MBIST, beyond the first version: a repeat count per op (hammer
  and read-disturb tests), address windows, 2^i and address-complement
  counting, and the adjacent-row and adjacent-column two-port relations. See
  {doc}`programmable`.
- Program words for the APB C header.
- The spec flow, beyond the first version: a clock per controller and deeper
  network trees. See {doc}`spec-flow`.
- The in-field test, beyond the first version: controllers with several
  memories, two-port memories, a failing address, and awareness of ECC.
- A hierarchical controller of controllers on top of the shared bus.
- A fuse or NVM model behind the persisted repair signature.
- Test access: a BSDL register entry for `IJTAG_ACCESS` (needs warptap),
  boundary-scan register insertion, and grading the JTAG-wrapped netlist from
  `grade-controller`.
- STIL on a tester.
- `sky130_sram_8b1024w`: OpenRAM's own DRC and LVS fail for this 16
  words-per-row macro.
- Yield analysis: closing the ITC'2020 calibration gap; spares shared across
  banks; address scrambling; mixed fault types in one RTL sweep; parallel RTL
  trials; a SEMI G91 export; Tcl shell commands for the yield commands.

## Not planned

- GALPAT: against this fault model it detects no fault the built-in
  algorithms miss.
- A UVM environment.
- March B on the RTL path: `march-c-plus` is shorter and detects every fault of
  the example list that March B does. March B's own claim, linked coupling
  faults, is not measured by that list.

## Helping

To pick up an open item, open an issue first; see
[CONTRIBUTING.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CONTRIBUTING.md)
and {doc}`development`.
