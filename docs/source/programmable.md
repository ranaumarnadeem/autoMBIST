# Programmable MBIST

A generated controller normally runs one march test, fixed in its RTL by the
controller's `test:` in `mbist.yml`. With `programmable:`, the controller
reads its test from input pins instead. After tape-out you can load a
different march test, a data background and retention pauses over JTAG,
without a respin.

With the pins idle, the controller runs its built-in `test:` exactly as the
fixed controller would: the same memory accesses in the same clock cycles.
Power-on BIST therefore needs no load.

## Turning it on

List the tests the controller must be able to run after tape-out under
`fits:`. The controller is sized to the largest of them and its own test:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    test: march-c
    programmable: { fits: [march-ss, retention.alg] }
```

`programmable: true` sizes it to its own test only. The size can also be set
by hand:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    programmable:
      max_elements: 8     # march elements a program can have (2-16)
      max_ops: 8          # ops per element, single-port only (2-8)
      pause_bits: 16      # width of the pause counter (1-32, default 16)
      words_per_row: 4    # column-mux factor, for row-fast order and physical patterns
```

A size given by hand that cannot hold the tests in `fits:` or the built-in
test is refused: March SS has five ops per element, so it needs `max_ops: 5`
or more. `words_per_row` defaults to `repair.words_per_row`, or 1. When both
are given they must agree.

`generate` writes each programmable controller's cell count next to the same
controller built fixed into `out/report.txt`, so you see the cost before
tape-out.

Every shape works with it: single-port, `march-1r1w`, `march-2rw`, shared bus,
tester-driven and on-chip repair, diagnosis, and `--test` fault injection.

## The pins

| Pin | Direction | Width | Meaning |
|---|---|---|---|
| `prog_en` | in | 1 | 0: run the built-in test. 1: run `prog_data` |
| `prog_data` | in | program width | The encoded program (see [Encoding](#encoding)) |
| `prog_background` | in | `data_width` | XORed into every written and expected word while `prog_en` is 1 |
| `prog_pause_cycles` | in | `pause_bits` | Length of every pause, in clk cycles |
| `bist_pausing` | out | 1 | High while the controller pauses |

The controller has no program storage of its own. Hold all four inputs steady
from `bist_start` until `bist_done`. After `add_jtag`, the test data
registers hold them; they reset to 0, which selects the built-in test.

`bist_pausing` lets the chip or the tester act during a pause, for example to
lower the array supply for a retention test. The pause length comes only
from `prog_pause_cycles`; nothing on the chip changes it.

## Writing a program

A program is a `.alg` file (see {doc}`algo-shell-guide`) with two additions.
Every built-in algorithm name also works as a program.

```text
# Retention test on a column-muxed memory: a physical checkerboard,
# a pause, then read it back.
order row-fast
either w0 @checker
up     r0 w1 @checker
either t1
down   r1 w0 @checker
either r0 @checker
```

- **Elements and ops.** One element per line: a direction (`up`, `down` or
  `either`) and up to `max_ops` ops (`r0`, `r1`, `w0`, `w1`). `either`
  inherits the previous element's direction, as everywhere else in autoMBIST.
- **Patterns.** A tag at the end of an element line says what 0 and 1 mean at
  each address. One pattern per element.

  | Tag | Value written for `w0` at an address |
  |---|---|
  | `@solid` (default) | 0 |
  | `@addr` | address bit 0. `wc`, `wcb`, `rc` and `rcb` imply it |
  | `@row` | the physical row's bit 0: row stripes |
  | `@checker` | row bit 0 XOR column bit 0: a physical checkerboard |

  The row and column come from `words_per_row`: the low log2(`words_per_row`)
  address bits select the column. With no column mux, `@checker` is the same
  as `@addr`.
- **Address order.** `order row-fast` walks one column down every row before
  moving to the next column. The default, `order column-fast`, counts the
  address up or down.
- **Pauses.** `t<N>` alone on a line pauses once after the element before it.
  The pause length is `prog_pause_cycles`, so every pause in a program has
  the same length; `N` is only the default that `patterns` loads when
  `test.yml` gives no `pause_cycles`. This differs from the research engine,
  which runs a wait once per address.

### Two-port programs

For `march-1r1w` and `march-2rw`, each line is one step: its ops run in the
same cycle, at most one per port, with the port as a suffix.

```text
up   w0.0             # port 0 writes 0
up   r0.0 w1.1        # port 0 reads 0 while port 1 writes 1
up   w1.0 w1.1        # both write, at different addresses
down r1.0 r1.1        # both read the same address
```

- When port 0 reads and port 1 writes, port 1 writes the address port 0 read
  one step earlier, so the two ports never read and write one word in the
  same cycle. This is what the fixed two-port controllers do.
- When both ports write, port 1 writes the partner address (the address with
  its top bit flipped).
- On a 1r1w memory, port 0 only reads and port 1 only writes.
- Port 1 cannot read while port 0 writes.

`generate` (for `fits:`) and `patterns` refuse anything outside these rules.
The controller also masks it in hardware, so a bad word cannot make the ports
collide or pass a memory falsely.

## Loading a program

Over JTAG: `add_jtag` writes `test.yml` next to `jtag.yml`. Name the program
for the controller there and run `patterns`:

```yaml
chip: jtag/chip.json
controllers:
  mbist1: { test: retention.alg, pause_cycles: 50000, schedule: 0 }
```

```bash
autombist patterns out/test.yml
```

| `test.yml` key | Meaning |
|---|---|
| `test` | `default` (the built-in test), a built-in name such as `march-ss`, or a program file, relative to `test.yml` |
| `background` | The data background, a number such as `0x55`; default 0. One per program; a fixed controller can run several in one BIST ([Data backgrounds](configuring.md#data-backgrounds)) |
| `pause_cycles` | The pause length in clk cycles; default the program's own `t<N>`, else 0 |

The `run_mbist` PDL, the vectors, the JTAG testbench and the STIL all write
the program registers and set `prog_en` before starting the BIST, clear
`prog_en` at the end, and size the run loop for the loaded program.
`patterns` refuses a test on a controller that is not programmable, and a
program with more elements or ops than the controller holds, or a background
or pause that does not fit its registers. See {doc}`spec-flow`.

Over APB, from the chip's own CPU: the C header `generate` writes has the words
of every test in `fits:`, and `patterns` writes a second one for the tests in
`test.yml`. See {doc}`apb-access`.

## Encoding

`src/autombist/pmbist.py` defines the layout. Bit 0 is the least significant
bit of `prog_data`.

Single-port, with P = ceil(log2(`max_elements`)) and S = ceil(log2(`max_ops`)):

| Bits | Field |
|---|---|
| `[P-1:0]` | index of the last element |
| `[P]` | address order: 0 column-fast, 1 row-fast |
| then `max_elements` elements of 4 + S + 2·`max_ops` bits | |
| element `[0]` | direction: 0 up, 1 down |
| element `[1]` | pause after this element |
| element `[3:2]` | pattern: 0 solid, 1 address, 2 row, 3 checkerboard |
| element `[4 +: S]` | number of ops minus 1 |
| then one 2-bit field per op | `[0]` write (else read), `[1]` value |

At 8 elements of 8 ops this is 188 bits.

Two-port: the same header, then `max_elements` elements of 12 bits (100 bits
at 8 elements):

| Element bits | Field |
|---|---|
| `[0]` | direction |
| `[1]` | pause after |
| `[3:2]` | pattern |
| `[5:4]` | port 1 address: 0 same, 1 partner; 2 and 3 reserved (run as same) |
| `[8:6]` | port 0: read, write, value |
| `[11:9]` | port 1: read, write, value |

A word whose element index or op count points past the controller's slots
stops at the last slot.

## Test time

A loaded program takes:

- 2 clk cycles per op, plus `read_latency` per read, at every address;
- 3 cycles per memory outside the address loop;
- each pause's length;
- on a two-port memory, 2 more cycles per element where port 0 reads while
  port 1 writes.

On a shared bus, multiply by the number of memories. This is the same model
as the fixed controllers', and `add_jtag` and `patterns` size the run loop
with it.

## Area

The programmable controller replaces the fixed table with field decoding, a
pattern generator and a pause counter. Measured with Yosys generic cells
(`synth`, no technology mapping) for a 1024 × 32 memory:

| Controller | Cells | Flip-flops |
|---|---|---|
| Fixed March C- (`march_c_top`) | 395 | 50 |
| Programmable, 8 elements of 8 ops (`march_prog_top`) | 957 | 69 |

On a small memory the decoding is a larger share. For the whole 16 × 8
wrapper (`tests/golden/metrics.yml`, same cell count), `programmable-march-c`
is 723 cells against 185 for `march-c`. The BIST takes the same 401 cycles in
both.

The program itself is not in these numbers: it lives in the test-access
registers, one flip-flop per bit of `prog_data`, `prog_background` and
`prog_pause_cycles` (188 + 32 + 16 at 8 elements of 8 ops). Smaller
`max_elements` and `max_ops` shrink both; sizing by `fits:` keeps them as
small as the listed tests allow. `out/report.txt` gives the cell count of
each programmable controller you generate.

## Verification

- `tests/integration/test_pmbist_rtl.py` runs each programmable controller
  next to the fixed one. With `prog_en` low, it compares every memory access
  and its clock cycle for all nine algorithms, at read latencies 0, 1 and 2.
  With programs loaded, it compares the trace with the reference model in
  `pmbist.py`, and it covers patterns, row-fast order, backgrounds and pauses.
  Each check has a control that must fail:
  - a retention fault is caught with a pause and missed without one;
  - a coupling fault is caught by March C- and missed by MATS+ on the same
    chip;
  - each two-port mask is shown acting on a word the encoder refuses.
- `tests/integration/test_pmbist_e2e.py` runs generate and the cocotb
  simulation for every algorithm, fault injection, self-repair and shared bus.
- `tests/integration/test_pmbist_jtag_e2e.py` loads a program through the TAP.
  A run loop sized for March C- fails when March SS is loaded and passes when
  nothing is loaded, which shows the load reaches the controller.

None of this has run on silicon or on a tester.

## Limits

- No per-op repeat count, nested loops, address windows, 2^i or
  address-complement counting. These are on the roadmap; GALPAT-style tests
  are left out because they measured no coverage gain here.
- One pause length per run.
- One program per controller. On a shared bus every memory runs the same
  program.
- A two-port step has one op per port; the adjacent-row and adjacent-column
  port relations are reserved but not built.
- The program is read from pins, not stored: it is lost when the test-access
  registers reset.

## Prior art

Programmable memory BIST is an old idea. The format here is a direct encoding
of autoMBIST's own `.alg` march elements. The general approach of
per-element words loaded through a scan path is published in:

- Zarrineh and Upadhyaya, DATE 1999;
- the expired patents US7093176 and US6834361.

A newer patent in this area, US10319459, is in force. If you build a product
on this feature, have its claims reviewed against your use; this page is not
legal advice.
