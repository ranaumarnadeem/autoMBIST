# Configuring a memory

`autombist generate`, `run` and `yield-sweep` read one YAML file, the MBIST
spec `mbist.yml`. It lists your memories under `memories:` and the
controllers that test them under `controllers:` ({doc}`spec-flow`). This page
covers one memory and its controller: names, widths, pins, write-enable
polarity, read latency and the choice of test. Every key, its type, default
and validation rule is listed in {doc}`configuration`.

The other user-guide pages build on this one:

- {doc}`redundancy`: spare rows and columns, tester-driven and on-chip repair.
- {doc}`multi-port-guide`: two-port memories (`march-1r1w`, `march-2rw`).
- {doc}`shared-bus`: one controller for several memories.

## A minimal spec

`autombist init` writes this starter spec for the sample model `sram_1rw.v`:

```yaml
name: mbist_top

memories:
  sram_1rw:
    model: sram_1rw.v    # sram_1rw: rw port(s), 1024 words x 32 bits
    we_active_low: true    # CHECK: the pin name we0 doesn't say. true = writes when we0 is 0
    read_latency: 1    # CHECK: clock cycles from a read to its data (0 if the same cycle)

controllers:
  mbist_sram_1rw:
    memories: [sram_1rw]
    test: march-c
```

`autombist init --memory <model.v>` writes the same for your own memory. Lines
marked `CHECK` are values the model can't give; check them before you
generate.

Generate the controller and simulate it:

```bash
autombist generate mbist.yml
autombist simulate --out out/controllers/mbist_sram_1rw
```

## Names

`name`
: The MBIST top's module name, written to `out/<name>.v`. It also prefixes
  every wrapper's module name.

The memory's key (`sram_1rw` above)
: Names the memory in the spec and on the MBIST top: its functional pins are
  `<memory>_<pin>` (`sram_1rw_addr`).

The controller's key (`mbist_sram_1rw`)
: Names the controller's output directory, `out/controllers/<controller>/`,
  and its test pins on the MBIST top, `<controller>_<pin>`. The wrapper module
  is `<name>_<controller>`, written to
  `out/controllers/<controller>/<module>/<module>_mbist.v`, where `<module>`
  is the memory's module name.

`module`
: The memory's Verilog module, which the wrapper instantiates as `u_sram`. It
  is read from the model; give it when the model file holds several modules.

## Widths

`addr_width` and `data_width` are the logical address width and word width,
both positive integers. The memory has `2**addr_width` words. Spare rows and
spare columns are not counted here; they are declared in the controller's
`repair:` block (see {doc}`redundancy`).

Both are read from the model. An OpenRAM model's header gives the logical
size even when its pins are wider for spares (`sky130_sram_8b1024w`, compiled
with a spare row and column, has 11 address bits and 9 data bits for 1024
words of 8 bits). Write either key to test fewer words or bits than the model
has.

A memory read from its model is instantiated as it is, without a parameter
block (`memory_has_fixed_geometry: true`). The wrapper's nets meet the
macro's ports as they are: the address and `din` zero-extend into any extra
macro bits, and `dout` is truncated back to `data_width`, so the simulated
model equals the macro you build. With `addr_width` or `data_width` written
over the model, or with no model, the memory is instantiated with
`#(.ADDR_WIDTH(...), .DATA_WIDTH(...))`, so a behavioral model sizes its array
from the spec. The MBIST controller is autoMBIST's own RTL and stays
parameterized either way.

With `memory_has_fixed_geometry: false` and a `repair:` block, the memory is
also given `NUM_SPARE_ROWS` (and `NUM_SPARE_COLS` with spare columns), so your
behavioral model must accept those parameters.

## Pins

The model's pins are found by name: `clk0`, `csb0`, `web0` or `we0`, `addr0`,
`din0`, `dout0` and `spare_wen0`. An OpenRAM macro's `wmask0` becomes a pin of the
MBIST top, for [byte writes](#byte-writes). Any other pin must be tied in the spec,
for example a test input that stays at 0:

```yaml
memories:
  ram0: { model: macros/my_sram.v, tie: { tm: all-zeros } }
```

A tie is `all-ones`, `all-zeros`, a number, or a sized literal like `4'hF`.

When the pins don't follow these names, or there is no model, give `ports:`,
which maps each signal role to the memory's pin. A single-port memory uses the
flat form:

| Role | Memory pin | Required |
|---|---|---|
| `clk` | clock | yes |
| `addr` | address | yes |
| `din` | write data | yes |
| `dout` | read data | yes |
| `we` | write enable | yes |
| `csb` | chip select, active low | yes |
| `spare_wen` | spare-column write enable | no (see {doc}`redundancy`) |
| `wmask` | write mask, one bit per group of data bits | no (see [Byte writes](#byte-writes)) |

```yaml
memories:
  ram0:
    module: my_sram
    addr_width: 10
    data_width: 32
    we_active_low: true
    ports: { clk: CLK, addr: A, din: D, dout: Q, we: WEN, csb: CEN }
```

The chip select is always driven active low. The write enable's polarity is
set by `we_active_low`:

- `we_active_low: true` for a memory written while `we` is low (OpenRAM's
  `web0`).
- `we_active_low: false` for a memory written while `we` is high.

A pin named `web0` is read as active low. For a pin whose name doesn't say
(`we0`), `we_active_low` is required.

A signal name may play only one role: using `csb0` for both `csb` and `we`
is refused. An unknown role, such as `csbb`, is refused with a suggestion.

Two-port memories use a named form of `ports:` with a `type:` per port; see
{doc}`multi-port-guide`.

### Byte writes

Many memories have a write mask: one input bit per group of data bits, so that a CPU can
change one byte of a word. OpenRAM calls it `wmask0`, with one bit per 8 data bits.
autoMBIST finds a pin of that name and gives the MBIST top a pin for it:

```yaml
memories:
  ram0: { model: macros/sky130_sram_32b256w.v, read_latency: 0 }
```

```verilog
input  logic ram0_we,
input  logic [3:0] ram0_wmask,
```

Your logic drives `ram0_wmask` together with `ram0_we`: a 1 writes that byte, a 0 keeps it.
It has no effect on a read. Every test, a self-repair and the in-field test write whole words,
whatever is on the pin. In the hardware this is one multiplexer per mask bit.

If your design only writes whole words, tie the pin instead. The MBIST top then has no
pin for it:

```yaml
memories:
  ram0: { model: macros/sky130_sram_32b256w.v, read_latency: 0, tie: { wmask0: all-ones } }
```

For a mask with another name, give the pins by hand. This one has a mask bit for each data bit
and writes where it is 0:

```yaml
memories:
  ram0:
    module: my_sram
    addr_width: 10
    data_width: 32
    we_active_low: true
    write_size: 1
    wmask_active_low: true
    ports: { clk: CLK, addr: A, din: D, dout: Q, we: WEN, csb: CEN, wmask: BWEB }
```

`write_size` is the number of data bits one mask bit covers: 8 for bytes. With a model it is
read from the model. Mask bit 0 covers the lowest data bits. On the MBIST top
a 1 always writes, whatever `wmask_active_low` says.

Limits:

- The test doesn't check the mask bits one by one. A mask bit that never lets a write through
  fails the test. One that always does passes, because every test write uses all bits.
- Byte writes don't work together with spare columns ({doc}`redundancy`). Spare rows are fine.
- On a memory with two writing ports, both masks are connected or both are tied.
- A memory with no write enable of its own, only one enable per byte, is not supported.

## Read latency

`read_latency` is the number of clock cycles the controller waits after
issuing a read before it samples `dout`. It must match the memory's read
timing, or the controller samples at the wrong time and reports failures on a
good memory.

| Memory behavior | `read_latency` |
|---|---|
| Registers the address on one edge, presents `dout` on the next and holds it. The behavioral models `generate` writes and the fixtures in `rtl/` work this way. | `1` (default) |
| Presents `dout` in the same cycle and lets it decay soon after. OpenRAM's behavioral macro models drive `dout0` on the falling edge and return it to `x` after the next rising edge. | `0` |

Use `read_latency: 0` for OpenRAM macros. If a known-good memory fails the
BIST, or on-chip self-repair reports a good memory unrepairable, check this
value first.

Column repair on a column-muxed memory also depends on `read_latency` (see
{doc}`redundancy`).

### A read port that is always on

Some memories ignore the chip select on their read port, or have it tied on:
many FPGA block RAMs read on every `clk` edge. Set `read_latency: 0` for such a
memory if its data is valid before the edge after the one that takes the
address, as a block RAM without an output register gives it.

`read_latency: 1` also passes a good memory, but compares the wrong read. The
controller issues the read and then waits one cycle with the address held. A
memory that is always reading reads that address again in the waiting cycle,
and this second read is the one the controller compares. On a two-port memory
the first read runs while the other port writes and the second one does not, so
a read disturbed by that write is never seen
({doc}`multi-port-guide`). `read_latency: 0` compares the first read, and
shortens the test by one cycle per read.

## Choosing a test

The test is the controller's `test:` key. Without it, a single-port memory
gets `march-c`, an `r` + `w` memory `march-1r1w` and a two-`rw` memory
`march-2rw`.

| `test` | Ports | Sequence | Length |
|---|---|---|---|
| `march-c` (default) | 1 | March C-: ⇕(w0); ⇑(r0,w1); ⇑(r1,w0); ⇓(r0,w1); ⇓(r1,w0); ⇕(r0) | 10n |
| `march-raw` | 1 | ⇑(w0); ⇑(r0,w1,r1); ⇑(r1,w0,r0); ⇓(w0); ⇓(r0,w1,r1); ⇓(r1,w0,r0): every write read back at once | 14n |
| `march-c-plus` | 1 | March C+: ⇕(w0); ⇑(r0,w1,r1); ⇑(r1,w0,r0); ⇓(r0,w1,r1); ⇓(r1,w0,r0); ⇕(r0) | 14n |
| `march-ss` | 1 | March SS: ⇕(w0); ⇑(r0,r0,w0,r0,w1); ⇑(r1,r1,w1,r1,w0); ⇓(r0,r0,w0,r0,w1); ⇓(r1,r1,w1,r1,w0); ⇕(r0) | 22n |
| `march-x` | 1 | ⇕(w0); ⇑(r0,w1); ⇓(r1,w0); ⇕(r0) | 6n |
| `mats-plus` | 1 | MATS+: ⇕(w0); ⇑(r0,w1); ⇓(r1,w0) | 5n |
| `checkerboard` | 1 | ⇕(wc); ⇑(rc,wcb); ⇓(rcb,wc); ⇕(rc), where `c` sets every bit of a word to its address's lowest bit and `cb` is its complement | 6n |
| `march-1r1w` | 1 read + 1 write | March C- with reads on the read port and writes on the write port | 10n |
| `march-2rw` | 2 read/write | six elements over two symmetric ports | see {doc}`multi-port-guide` |

Every test gives all the bits of a word one value, so none of them sees a short
between two bits of a word; add [data backgrounds](#data-backgrounds) for that.
Every test supports on-chip self-repair.

`march-c` is the default. `march-ss` is for memories where an escape costs more
than test time: it adds write disturb and deceptive read faults. Of the 41
faults in the algo engine's example list, `march-c` detects 20, `march-raw` 28,
`march-c-plus` 31 and `march-ss` 32. A higher count is not a superset: for
example `march-c-plus` detects stuck-open cells, which `march-ss` misses.

To compare the fault coverage of algorithms on your memory size before you
pick one, use the research shell ({doc}`algo-shell-guide`). To change the test
after tape-out, make the controller programmable ({doc}`programmable`).

## Data backgrounds

A march test writes all-zero and all-one words. If two bits of one word are
shorted, both always hold the same value, every read is right and the memory
passes. `checkerboard` has the same gap: it alternates words, not the bits in
one.

`data_backgrounds` on a controller repeats the whole test under several data words,
the backgrounds. Each is XORed into what the controller writes and into what it
reads back, so two bits that differ in a background hold different values
through that run, and a short between them fails:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    test: march-c
    data_backgrounds: auto             # derived from data_width
```

| Value | What runs |
|---|---|
| absent | the test once, with solid words |
| `auto` | the test once per word of a set in which any two bits differ at least once: all-zero, then one word per bit of the bit index. For 16 bits: `0x0000`, `0x5555`, `0x3333`, `0x0F0F`, `0x00FF` |
| a list, such as `[0x00, 0x55]` | the test once per listed word, in that order. Each word fits in `data_width`, and none appears twice |

From outside it is still one BIST: one `bist_start`, one `bist_done` at the end, and
`bist_fail` is 1 if any background failed. On-chip self-repair takes the fails of
every background into account.

**What it finds.** In simulation on an 8-bit memory, every short between two
bits of a word, AND and OR type, 28 pairs each: solid words find none, `auto`
finds all, with every test tried. In the research shell, `march_c` under the
same backgrounds also finds all 112 state coupling faults inside an 8-bit word.
Other coupling inside a word depends on the march as well: grade yours with
`gen_faults --intra-word` and `run --backgrounds` ({doc}`algo-shell-guide`).

**What it costs.** Test time, once per background: `auto` runs the test
`1 + ceil(log2(data_width))` times, 5 for 16 bits and 6 for 32. The logic is
small: with 8-bit words and 16 addresses, four backgrounds take the `march-c`
wrapper from 185 to 223 generic cells. A list of one word needs no sequencer and
takes the `march-1r1w` wrapper from 171 to 172.

Give a list when you know the memory better than its width says. If one
controller tests several narrow memories side by side as one wide word, the bits
of different memories can't short, so repeating the narrow memory's words is
enough: seven 16-bit memories need 5 words of 112 bits, where `auto` would run 8.

A `programmable:` controller takes its background with each program instead
(`background:` in `test.yml`, {doc}`programmable`), so `data_backgrounds` is refused
with it.

## Fault injection

`--test` builds each controller a second time, around a saboteur that
injects array faults into the memory, so the simulation measures what the
controller detects:

```bash
autombist generate mbist.yml --test --faults 100 --seed 42
autombist simulate --out out/faults/mbist_sram_1rw
```

`--fault-type` picks `stuck-at` (default), `transition-up`,
`transition-down` or, for `march-1r1w` only, `port-coupling`. All options are
in {doc}`cli-reference`. `--test` is refused when a controller has a
`repair:` block.

## The simulation model

`simulate` compiles, in order of preference:

1. the files given with `--model PATH` (repeatable);
2. `<memory_name>.v` in the current directory;
3. the behavioral model `generate` wrote to
   `tb/<memory_name>_model.v` in the controller's directory.

`run` passes each memory's `model:` from the spec. The first line of the
summary names the model that ran.

## Wrapper ports

The wrapper `generate` writes has these ports for a controller with one
memory and no repair:

| Port | Direction | Meaning |
|---|---|---|
| `clk` | in | clock |
| `rst_n` | in | reset, active low; asynchronous unless the spec says `reset: sync` ([Reset](#reset)) |
| `test_mode` | in | 1: the controller drives the memory; 0: the `func_*` port does |
| `bist_start` | in | start the BIST (sampled only while `test_mode` is 1) |
| `bist_done` | out | the BIST has finished |
| `bist_fail` | out | the BIST saw a mismatch; valid while `bist_done` is 1 (both hold while `bist_start` stays high) |
| `func_csb` | in | functional chip select, active low |
| `func_addr` | in | functional address, `addr_width` bits |
| `func_din` | in | functional write data |
| `func_we` | in | functional write request, active high whatever `we_active_low` is |
| `func_wmask` | in | with a write mask: 1 to write that group of data bits, whatever the memory's own polarity ([Byte writes](#byte-writes)) |
| `func_dout` | out | read data |

On the MBIST top, the test pins are `<controller>_test_mode`,
`<controller>_bist_start` and so on, and the functional pins
`<memory>_csb`, `<memory>_addr` and so on.

To run the BIST:

1. Set `test_mode` to 1.
2. Raise `bist_start` and hold it.
3. Wait for `bist_done`, then read `bist_fail`.
4. Drop `bist_start`. The controller returns to idle.

Repair adds repair or self-repair ports ({doc}`redundancy`); a controller with
several memories gives each memory its own functional port
({doc}`shared-bus`). `autombist add_jtag` puts the test ports behind a JTAG
TAP ({doc}`test-access`).

### Failing reads on the ports

`bist_fail` says that a read was wrong, not which one. `fail_ports: true` on a
controller brings out every failing read as it happens:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    fail_ports: true
```

| Port | Direction | Meaning |
|---|---|---|
| `bist_fail_valid` | out | 1 for the one `clk` cycle in which the controller finds a read wrong |
| `bist_fail_addr` | out | that read's address, `addr_width` bits |
| `bist_fail_bitmask` | out | one bit per data bit, 1 where the word read was wrong, `data_width` bits |
| `bist_fail_background` | out | with several [data backgrounds](#data-backgrounds): which one that read ran under, counted from 0 in the order they run |

Sample them on the rising edge of `clk`; the others mean something only while
`bist_fail_valid` is 1. Nothing is stored: every failing read is reported in its
own cycle, first to last, and a defective cell is read several times in a test,
so it is reported several times. A controller with several
memories has one `bist_fail_valid_<memory>` per memory and shares the address
and the bits. The ports need no repair logic and work beside every `repair:`
option and `programmable:`; during an on-chip self-repair they report the reads
of each of its passes.

They are plain pins of the MBIST top, `<controller>_bist_fail_valid` and so on.
`add_jtag` and the APB block leave them out, because neither can follow a
signal that lasts one `clk` cycle. Connect them to your own logic, or use the
register below.

### The first failure

`first_fail: true` on a controller adds a register that keeps the first wrong read of a
test, so a bad chip says where it failed:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    first_fail: true
```

| Port | Meaning |
|---|---|
| `first_fail_valid` | 1 when a read was wrong. With several memories, `first_fail_valid_<memory>` for each one that had a wrong read |
| `first_fail_addr` | the address of the first wrong read, `addr_width` bits |
| `first_fail_bitmask` | its wrong bits: one bit per data bit, 1 where the word was wrong |
| `first_fail_background` | with several [data backgrounds](#data-backgrounds): which one it was under, counted from 0 in the order they run |

With several memories, the address and the bits are of the first memory with a valid, in
the order `memories:` lists them.

They are outputs of the MBIST top, `<controller>_first_fail_valid` and so on, and hold
still until the next test starts or the chip is reset. Read them there, over JTAG
([how](test-access.md#where-a-memory-failed)) or from the chip's CPU ({doc}`apb-access`).

| After | The register holds |
|---|---|
| A test that passed | 0 everywhere |
| A test that failed | Its first wrong read |
| An on-chip self-repair that worked | 0 everywhere: its last pass found nothing wrong |
| An on-chip self-repair that gave up | A wrong read of its last pass |

The test in {doc}`in-field` doesn't use it.

Most of it is one flip-flop per address and data bit. In Yosys `synth` cells, for one
controller:

| Memory | Controller alone | With `apb:` | With plain JTAG | With IJTAG |
|---|---|---|---|---|
| 16 x 8 | +37 cells, +11 flip-flops | +78, +11 | +88, +24 | +81, +26 |
| 1024 x 32 | +118, +41 | +225, +41 | +263, +84 | +256, +86 |
| Four of 1024 x 32, on one controller | +138, +46 | +268, +46 | +287, +92 | +280, +94 |

Which one to use:

| You want | Key |
|---|---|
| One failure, read later by a tester, a JTAG cable or the CPU | `first_fail` |
| Every failure, in its own cycle, for your own logic on the same clock | `fail_ports` |
| Several failing addresses, on a controller that repairs itself | `onchip_diagnosis` ({doc}`redundancy`) |

## Reset

By default every flop resets asynchronously on `rst_n` (`@(posedge clk or
negedge rst_n)`). That covers the controllers, the repair and diagnosis logic,
and the power-on and repair store blocks. Some targets have no such flop: the LUT flops of many FPGA fabrics
reset only on a clock edge. For those, set the reset style at the top of the
spec:

```yaml
reset: sync          # default: async
memories:
  ram0: { model: macros/sram.v }
```

Every flop is then written `@(posedge clk)`, with the same reset values, so
the BIST and the self-repair take the same cycles to the same result. It is
one setting for the whole spec, because the MBIST top gives every controller
the same `rst_n`.

- Hold `rst_n` low over at least one rising edge of `clk`. The testbenches,
  the STIL and the JTAG testbench that autoMBIST writes already do.
- A pulse on `rst_n` between two clock edges does nothing.
- A controller on a clock of its own (`clocks:`, {doc}`spec-flow`) needs three
  edges of that clock with `rst_n` low, because `rst_n` goes through two flops
  first.
- The APB block (`apb:`) resets synchronously with either setting. The JTAG
  logic `add_jtag` inserts resets asynchronously with either.

## What generate writes

For a controller `mbist_sram_1rw` testing `sram_1rw`, `generate` writes into
`out/controllers/mbist_sram_1rw/sram_1rw/`: the wrapper, the controller and
instrument RTL, a black-box stub of the memory for synthesis,
`manifest.json`, a standalone testbench in `tb/`, and `config.yml`, a snapshot
of the resolved configuration and run options. Around the controllers it
writes the MBIST top, `jtag.yml`, `build.json` and `report.txt`. The full
layout is in {doc}`reports`.

## Validation

`generate` checks the spec before writing anything and stops at the first
problem with a one-line message. It refuses:

- unknown keys, at the top level, in a memory, in a controller, in `ports:`,
  `programmable:` and `repair:`, with a suggestion when one is close;
- a controller that names a memory not in `memories:`, and a memory no
  controller tests or two controllers test;
- a model pin with no MBIST role that is not tied;
- a write enable whose polarity the pin name doesn't say, without
  `we_active_low`;
- a port count that does not fit the controller's `test`.

The full list of rules is in {doc}`configuration`.
