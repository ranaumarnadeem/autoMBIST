# The spec flow

One file, `mbist.yml`, describes every memory and controller of a design. Four
commands take it from your memory models to tester patterns. Run the last one again
after tape-out to make new patterns for the same chip:

```bash
autombist init --memory macros/sky130_sram_32b256w.v --memory macros/rf_2p.v
autombist generate mbist.yml
autombist add_jtag out/jtag.yml
autombist patterns out/test.yml        # any time later, e.g. after tape-out
```

Each step writes a file the next one reads:

| Step | Reads | Writes |
|---|---|---|
| `init --memory` | your memories' Verilog models | `mbist.yml`, to check and edit |
| `generate mbist.yml` | `mbist.yml` | every controller, the MBIST top, `jtag.yml` to review, `build.json`, `report.txt`; with clock periods also an `.sdc` |
| `add_jtag jtag.yml` | `jtag.yml`, `build.json` | the netlist with JTAG, BSDL, STIL, SVF, a JTAG testbench, `chip.json`, `test.yml`; for IJTAG also ICL and PDL; with clock periods also an `.sdc` |
| `patterns test.yml` | `test.yml`, `chip.json` | new PDL, vectors, STIL, SVF and JTAG testbench |

An old one-controller config converts with `autombist convert config.yml`.

## 1. The MBIST spec: mbist.yml

```yaml
name: chip_mbist                     # the MBIST top's module name
memories:
  ram0: { model: macros/sky130_sram_32b256w.v }
  ram1: { model: macros/sky130_sram_32b256w.v }
  ram2: { model: macros/sky130_sram_32b256w.v }
  fb0:  { model: macros/rf_2p.v }
controllers:
  mbist1:
    memories: [ram0, ram1, ram2]     # tested one after another
    test: march-c                    # the built-in test
    programmable: { fits: [march-ss, tests/retention.alg] }
    repair: { num_spare_rows: 2, onchip_selfrepair: true }
  mbist2:
    memories: [fb0]
```

### Memories

Each memory points to its Verilog model. autoMBIST reads the
model with yosys and finds the pins by name: `clk0`, `csb0`, `web0`, `addr0`,
`din0`, `dout0`, `spare_wen0`, `wmask0`, and the same with `1` for a second port. An
OpenRAM model's header gives the memory's size even when its pins are wider
for spare rows. Anything written next to `model:` wins over the model:

| Key | When you need it |
|---|---|
| `we_active_low` | The write enable's name doesn't say its polarity (`we0`; `web0` is active low) |
| `tie` | A pin with no MBIST role: `all-ones`, `all-zeros`, a number, or a sized literal like `4'hF`. Also a write mask, when your design never writes single bytes ([Byte writes](configuring.md#byte-writes)) |
| `write_size`, `wmask_active_low` | A write mask whose pin you name yourself in `ports` ([Byte writes](configuring.md#byte-writes)) |
| `module` | The model file holds several modules |
| `ports` | The pins don't follow these names: give them as in {doc}`configuration` |
| `addr_width`, `data_width` | Test fewer words or bits than the model has; the model is then resized through its parameters |
| `read_latency` | The memory's read latency is not 1 |

### Controllers

Each controller lists the memories it tests. Several memories
on one controller are tested one after another, and must be the same type
(see {doc}`shared-bus`). Leave `controllers:` out and every memory gets a
controller of its own.

| Key | Meaning |
|---|---|
| `memories` | The memories it tests |
| `test` | The built-in test: `march-c` (default for one read/write port), `march-ss`, `march-1r1w`, `march-2rw`, ... |
| `programmable` | Load other tests after tape-out ({doc}`programmable`). `fits:` lists the tests it must hold, and the controller is sized to the largest. `true` means sized to its own test only |
| `repair` | Spare rows and columns, and on-chip repair ({doc}`redundancy`). For repair driven by a tester, the repair pins are worked out for you |
| `data_backgrounds` | Repeat the test with several data words, to find shorts between the bits of a word ({doc}`configuring`) |
| `fail_ports` | Pins that show each failing read's address and wrong bits ({doc}`configuring`) |
| `first_fail` | A register that keeps the first failure: which memory, address and bits. Read it over JTAG, APB or from pins ([how](configuring.md#the-first-failure)) |
| `in_field` | A second test that keeps the memory's contents, for use while the chip runs. One controller per design ({doc}`in-field`) |
| `clock` | The clock it runs on, if not `clk` ([Clocks](#clocks)) |

### Keys for the whole top

| Key | Meaning |
|---|---|
| `reset` | `async` (default) or `sync`: how the flops reset on `rst_n` ({doc}`configuring`) |
| `clocks` | Clocks other than `clk` ([Clocks](#clocks)) |
| `apb` | An APB register block, so the chip's CPU can run the tests ({doc}`apb-access`) |
| `power_on` | Run every controller by itself after reset ({doc}`power-on`) |
| `repair_store` | Keep the on-chip repair through a reset ({doc}`repair-store`) |

Every key, with its type, default and rule, is in {doc}`configuration`.

### Clocks

Everything runs on one clock, `clk`, unless you give a controller
another one:

```yaml
clocks:
  cpu_clk: { period_ns: 2 }
controllers:
  mbist1: { memories: [ram0] }                      # on clk
  mbist2: { memories: [ram1], clock: cpu_clk }
```

- The MBIST top gets an input `cpu_clk`. That controller, its test pins and its
  memories' functional pins are all on it. The memories of one controller share
  one clock.
- There is still one `rst_n`. For each clock other than `clk`, a two-flop block
  in the MBIST top (`<name>_reset_sync`) releases the reset on that clock.
  `rst_n` must stay low for a few cycles of the slowest clock with `reset: sync`.
- `period_ns` goes into the STIL, the SVF's waits and the JTAG testbench. It changes no
  hardware.
  `clk` may be listed too, to give its period.
- Over JTAG, controllers of one schedule group still run together in the
  testbench, and with the SVF. In the STIL, one clock runs after the other, so such a
  group takes the sum of its clocks' run loops, not the longest.
- The clocks are unrelated to each other and to TCK, and your timing constraints must
  say so. When each clock has a period, `generate` and `add_jtag` write them
  ([Timing constraints](#timing-constraints)). `rst_n` into `<name>_reset_sync` is an
  asynchronous input.
- The `apb:`, `power_on:` and `repair_store:` blocks stay on `clk`. With a
  controller on another clock, the APB and power-on signals to and from it go
  through synchronizers in the MBIST top (`<name>_sync`): one flop on the
  signal's own clock, then two on the other. A control wider than one bit, such as a
  program, goes straight and must stay stable while the controller runs. See
  {doc}`apb-access` and {doc}`power-on`.
- `power_on:` with a controller on another clock needs `clk`'s period in
  `clocks:` too: the block counts its time limits in `clk` cycles.
- `repair_store:` reaches a controller on another clock through a block of its own
  (`<name>_store_link`). Its clock must run after reset, or `store_ready` never
  rises. See {doc}`repair-store`.

### Timing constraints

With a period for every clock in use, `clk` included, `generate` writes `out/<name>.sdc`
and `add_jtag` writes `out/jtag/<top>_test_access.sdc`, which has TCK too:

```tcl
create_clock -name clk -period 10 [get_ports clk]
create_clock -name cpu_clk -period 2 [get_ports cpu_clk]
create_clock -name tck -period 100 [get_ports tck]
set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks cpu_clk] -group [get_clocks tck]
```

- Use the one that belongs to the netlist you synthesize or time. Keep your own additions
  in a file of their own: these two are written again on every run.
- It has only the clocks. Input and output delays, uncertainty, drive and load depend
  on your chip, so add your own.
- The last line stops timing between the clocks. Two things are then yours to check:
  keep the delay of signals wider than one bit below two cycles of the receiving clock,
  and don't let synthesis change the synchronizers ([known issues](known-issues.md#several-clocks)).
- Inside a larger chip the clocks don't start at these ports. Define them where your
  chip makes them, and copy the last line with your clock names.
- A clock without a period means no file, and the command says what to add. A design on
  `clk` alone gets the file from `clocks: { clk: { period_ns: 10 } }`. That changes no
  hardware, but the STIL and the SVF then take this period for `clk` instead of 100 ns. For
  a slower tester or board, set `clk_period_ns` in `jtag.yml`.
- TCK's period comes from `tck_max_freq_mhz` in `jtag.yml`, 100 ns if it isn't set.

### Errors and starter file

Mistakes are refused with the key to write, for example
`memories.ram0: the write-enable pin we0 doesn't say whether it is active-low;
add we_active_low: true or false`.

`autombist init --memory <model> ...` writes this file for you: one memory
and one controller per model, with every value the model can't give written in
and marked `CHECK`.

## 2. generate

```bash
autombist generate mbist.yml [--out out]
```

It builds each controller under `out/controllers/<controller>/` (see
{doc}`reports`), then writes:

- **`out/<name>.v`, the MBIST top.** This is the block your chip instantiates.
  It holds one instance of each controller. `clk` and `rst_n` are shared, and
  `clocks:` adds an input per clock. Each controller's test pins are named
  `<controller>_<pin>` (`mbist1_bist_start`, `mbist1_bist_done`) and each
  memory's functional pins `<memory>_<pin>` (`ram0_addr`).
- **`out/<name>.sdc`.** The clocks as [timing constraints](#timing-constraints), when
  `clocks:` gives each one's period.
- **`out/report.txt`.** Which memory each controller tests and with which
  test. For a programmable controller, its area next to the same controller
  fixed, so you see what flexibility costs before tape-out:

  ```text
  memory  model         controller  test
  ------  ------------  ----------  ----------------------
  ram0    sram_1rw      mbist1      march-c (programmable)
  ...
  Programmable controllers, generic cells (yosys), memory excluded:
    mbist1: 666 cells, 2.4x the fixed march-c (276); max_elements 6, max_ops 5
  ```

- **`out/<name>_apb.v` and `out/<name>_apb.h`**, with `apb:` in the spec. An
  APB register block in the MBIST top and its C header, so the chip's own CPU
  can run the tests in the field ({doc}`apb-access`).
- **`out/<name>_post.v`**, with `power_on:` in the spec. A block in the MBIST
  top that runs every controller by itself after reset ({doc}`power-on`).
- **`out/<name>_store.v`**, with `repair_store:` in the spec. A block in the
  MBIST top that keeps the on-chip repair through a reset ({doc}`repair-store`).
- **`out/jtag.yml`.** The proposed JTAG access, to review (next section).
- **`out/build.json`.** The record of what was built, which `add_jtag` reads.

`autombist simulate --out out/controllers/<controller>` simulates one
controller; `autombist run mbist.yml` generates and simulates every
controller with its memories' models. With `--test`, `generate` also builds
each controller for fault injection under `out/faults/<controller>/`
({doc}`configuring`).

## 3. JTAG access: jtag.yml and add_jtag

`generate` proposes plain JTAG, with one branch per controller:

```yaml
build: build.json
access: jtag                # plain JTAG: an instruction per data register, no SIBs, no ICL or PDL
# access: ijtag             # IJTAG: two levels of SIBs, with an ICL and PDL for IJTAG tools
# idcode: 0x00000001
# tck_max_freq_mhz: 10
network:
  - branch: mbist1
  - branch: mbist2
```

With plain JTAG, a branch is one JTAG data register for the controls and results and,
if it needs one, another for programs and repair values. It is smaller than an IJTAG
network and usually faster. Switch to `access: ijtag` if you use an IJTAG tool, which
needs the ICL and PDL; a branch is then a SIB, and while it is closed its controllers
are off the scan path. [Plain JTAG or IJTAG](test-access.md#plain-jtag-or-ijtag)
compares the two.

You can reorder the branches, put several controllers in one
(`- { branch: mem, controllers: [mbist1, mbist2] }`), and set the IDCODE (or leave it
out with `idcode: off`), the TCK limit (`tck_max_freq_mhz`) and `clk`'s period in the
STIL and the SVF (`clk_period_ns`). `generate` never overwrites a `jtag.yml` you edited.
`access_instruction`, and inserting into your own design instead of the MBIST
top (`top`, `sources`), are in [the CLI reference](cli-reference.md#add_jtag).

```bash
autombist add_jtag out/jtag.yml
```

It inserts one TAP with its registers or network into the MBIST top, and writes
everything into `out/jtag/`: the inserted netlist, BSDL, the run procedure as
vectors, STIL and SVF, and a self-checking JTAG testbench. With `access: ijtag` it also
writes the ICL and the PDL. Run the testbench with your memories' models:

```bash
bash out/jtag/run_tb_jtag.sh macros/sky130_sram_32b256w.v macros/rf_2p.v
```

`add_jtag` also writes two files to keep with the tape-out data:

- **`out/jtag/chip.json`**: what was built, including the SHA-256 of the
  netlist, BSDL and ICL, and each programmable controller's size.
- **`out/test.yml`**: which test each controller runs.

## 4. After tape-out: test.yml and patterns

```yaml
chip: jtag/chip.json
controllers:
  mbist1: { test: march-ss, schedule: 0 }
  mbist2: { test: default, schedule: 1 }
```

| Key | Meaning |
|---|---|
| `test` | `default` (the built-in test), or, for a programmable controller, any test that fits it: a built-in name or a program file |
| `schedule` | Controllers with the same number run together; lower numbers run first. Default 0: all together, the fastest. Use more groups to keep fewer memories active at once |
| `background`, `pause_cycles` | Programmable controllers: the data background and the pause length ({doc}`programmable`) |

```bash
autombist patterns out/test.yml
```

`patterns` rebuilds the netlist from the saved build and compares it with
`chip.json`. If the netlist, BSDL or ICL differ, it stops: patterns are only
made for the chip that was recorded. It then writes the vectors, STIL, SVF and
JTAG testbench, and the PDL with `access: ijtag`, into `out/patterns/test/`. On a chip
with an APB block, it also writes the C header `<name>_programs.h` when a controller
loads a test ({doc}`apb-access`).
It refuses a test the chip can't run: a controller that isn't programmable, or
a program with more elements or ops than the controller holds.

The schedule is in the patterns, not in the hardware: the tester starts a
group, waits for it, then starts the next. Within a group the controllers
start a few TCK cycles apart, or on the same TCK edge with `access: jtag`.

## Limits

- A controller has one clock, for all its memories and both ports of a
  two-port memory.
- An IJTAG network has one level of branches.
- Patterns are proven in RTL simulation, by STIL replay and with OpenOCD playing the SVF
  into a simulated chip, not on a tester or a board.
