# Redundancy and repair

A memory with spare rows or spare columns can be repaired: a faulty row or
bit lane is replaced by a spare. autoMBIST generates the repair logic around
the memory and gives you two ways to decide what to repair:

- **Tester-driven repair.** The wrapper exposes repair pins. A tester (or
  your own boot logic) computes a repair signature from the BIST results and
  drives it onto those pins.
- **On-chip self-repair.** The wrapper contains an analyzer and a sequencer.
  One start signal runs the BIST, allocates spares, applies them and runs the
  BIST again to verify the repair.

Both use the same remaps, so the memory sees the same thing either way. This
page covers every repair option. Repair is set per controller, in its
`repair:` block in `mbist.yml`; the keys are listed in
{doc}`configuration`. Two-port memories are in {doc}`multi-port-guide` and
several memories on one controller in {doc}`shared-bus`.

## How repair is wired

The memory itself has no repair logic. The wrapper places two remaps between
the controller/functional mux and the memory:

- `repair_remap_row` steers the address. When spare `i` is enabled and an
  access falls in the row it replaces, the access goes to spare row `i`.
- `repair_remap_col` steers data bits (only with spare columns). On a write,
  each enabled spare column receives a copy of the bit it replaces; on a
  read, the spare's bit is substituted for the faulty one.

The remaps act in both test mode and functional mode, so once a repair is
applied, mission-mode accesses use it too. The two compose: an access steered
to a spare row still has its bits steered to that row's spare columns.

The memory must place its spares where OpenRAM does:

| Spare | Location in the memory |
|---|---|
| Spare row `i` | address `2**addr_width + i * words_per_row` onward (`words_per_row` addresses per row) |
| Spare column `k` | data bit `data_width + k`, written only when the memory's `spare_wen[k]` is high |

So the memory's address bus is wider than `addr_width` and, with spare
columns, its data bus is wider than `data_width`. A memory read from its
model is instantiated as the compiled macro is (see {doc}`configuring`); a
behavioral model without a fixed geometry instead receives `NUM_SPARE_ROWS`
and `NUM_SPARE_COLS` parameters. The behavioral model `generate` writes to
`tb/` models the spares.

## The redundancy block

A controller's `repair:` block:

```yaml
controllers:
  mbist1:
    memories: [ram0]
    repair:
      num_spare_rows: 2        # at least 1
      num_spare_cols: 0        # optional, default 0
      words_per_row: 1         # optional, the memory's column-mux factor
```

`num_spare_rows` must be at least 1. A memory with only spare columns is not
supported. `num_spare_cols` may not exceed `data_width`. The on-chip options
(`onchip_*`) are described below.

Without `onchip_selfrepair: true` the repair is tester-driven: the wrapper
gets repair pins. With it, the repair is on-chip and there are no repair
pins. The examples below show the `repair:` block alone.

## Tester-driven row repair

```yaml
repair:
  num_spare_rows: 2
```

gives the wrapper two row-repair pins:

| Pin | Width | Meaning |
|---|---|---|
| `row_repair_en` | `num_spare_rows` | bit `i` enables spare row `i` |
| `faulty_row_addr` | `num_spare_rows * addr_width` | slice `i` (bits `i*addr_width` up) is an address in the row spare `i` replaces |

On the MBIST top they are `<controller>_row_repair_en` and
`<controller>_faulty_row_addr`. After `add_jtag`, only JTAG and, with `apb:`, the APB
registers drive them.

The pins feed combinational logic. To apply a repair:

1. Drive the signature onto the pins and keep it there.
2. Run the BIST (`test_mode` 1, `bist_start`) to confirm `bist_fail` is 0.
3. Use the memory functionally with the signature still applied.

### Computing a signature

`autombist.repair` computes a repair from a fail map and packs it into the
pin values:

```python
from autombist.bira_input import fail_cells
from autombist.repair import RepairSolution, SpareGeometry, analyze, encode_repair

geometry = SpareGeometry(
    base_words=2**10, word_size=32,
    num_spare_rows=2, num_spare_cols=1, words_per_row=1,
)
result = analyze(fail_cells(report), geometry)   # report: a simulation report dict
if isinstance(result, RepairSolution):
    signature = encode_repair(result, geometry)
    # signature.row_repair_en, signature.faulty_row_addr,
    # signature.col_repair_en, signature.faulty_bit
```

`analyze` is an exact row-and-column allocation; it returns `Unrepairable`
when the failures do not fit the spares. `fail_cells` reads the failing
`(address, bit)` cells from a simulation report (see
{doc}`diagnosis-reports` for the fail map and {doc}`reports` for the report).

## Tester-driven column repair

With `num_spare_cols` above 0 the wrapper adds `repair_remap_col` on the data
path. It needs:

- the memory's spare-column write enable, the `spare_wen` role: read from the
  model's `spare_wen0` pin, or given in `ports:`;
- two more repair pins, which the wrapper gets with the row-repair pins.

```yaml
repair:
  num_spare_rows: 1
  num_spare_cols: 1
```

On a 1024 x 32 memory this gives `row_repair_en` (1 bit), `faulty_row_addr`
(10), `col_repair_en` (1) and `faulty_bit` (5, ceil(log2(32 * 1))):

| Pin | Width | Meaning |
|---|---|---|
| `col_repair_en` | `num_spare_cols` | bit `k` enables spare column `k` |
| `faulty_bit` | `num_spare_cols * ceil(log2(data_width * words_per_row))` | slice `k` names the column spare `k` replaces |

Without column muxing a column is a bit index. On a column-muxed memory it is
a physical column (see below).

A spare column is written only while its `col_repair_en` bit is set, so
after a signature is applied the spare holds stale data until that address
is written again. The BIST and the fail scan write every address before
reading it. A system that enables column repair in the middle of operation
must rewrite the memory before reading it.

## Declaring `spare_wen` without column repair

The `spare_wen` role must be declared whenever the memory has the pin, even
without column repair and even without a `repair:` block. The wrapper then
ties it to 0 (spare-column writes disabled). A model's `spare_wen0` pin is
found by name; with `ports:` written by hand, include it. Left undeclared, the
wrapper cannot connect it, and the macro's input floats. An OpenRAM macro
compiled with spare columns has `spare_wen0` whether or not you use it.

## Column-muxed memories: `words_per_row`

Most compiled SRAMs are column-muxed: several consecutive addresses share one
physical row, and the low address bits select the word. OpenRAM chooses the
factor unless its config sets one; `autombist ram-synth` prints it for the
macro it builds. Set it in the `repair:` block:

```yaml
repair:
  num_spare_rows: 1
  words_per_row: 4
  onchip_selfrepair: true
```

Rules: a power of two, and `num_spare_rows * words_per_row` may not exceed
`2**addr_width`.

With it:

- A spare row replaces a whole physical row. The row remap and the on-chip
  analyzer compare only the row bits of an address, so failures in one
  physical row take one spare, and a broken wordline takes one spare.
- A spare column replaces one physical column: bit `b` of the words whose
  column bits are `w`, named `b * words_per_row + w`. OpenRAM routes spare
  columns around the column mux, so a spare column has one cell per physical
  row, shared by the row's words. The column remap writes and reads the spare
  only for word column `w`.
- The column remap tracks which word a read returned, so `read_latency` must
  match the memory (see {doc}`configuring`).

Left at 1 on a muxed macro, repair still fixes a fault inside one word, but
spends one spare per faulty word: a broken wordline needs `words_per_row`
spares.

OpenRAM's behavioral `.v` gives every word its own spare-column bit instead
of one cell per row. Simulate column repair against a model that shares the
cell, such as the one `generate` writes to `tb/`.

`yield-sim` and `yield-sweep` take the same factor as `--words-per-row` (see
{doc}`yield-analysis`).

## On-chip self-repair

```yaml
repair:
  num_spare_rows: 2
  onchip_selfrepair: true
```

There are no repair pins. The wrapper gains:

| Port | Direction | Meaning |
|---|---|---|
| `self_repair_start` | in | start self-repair; a level, held until `self_repair_done` is 1 |
| `self_repair_done` | out | the sequence finished; stays set until the next start or reset |
| `self_repair_fail` | out | the memory could not be repaired; valid with `self_repair_done` |
| `self_repair_busy` | out | the sequence is running |

`test_mode` does not need to be set: the sequencer takes the memory for as
long as it runs, and ignores `bist_start` meanwhile. The sequence is:

1. **Analyze.** Run the BIST. The analyzer records each failing row and
   allocates a spare row to it.
2. **Decide.** If more rows failed than there are spares, finish with
   `self_repair_fail` set.
3. **Verify.** Apply the allocation and run the BIST again. Finish with
   `self_repair_fail` set to that run's `bist_fail`.

To run it:

1. Raise `self_repair_start` and hold it.
2. Wait for `self_repair_done`, then read `self_repair_fail`.
3. Drop `self_repair_start`.

The allocation stays applied until reset, for both test and functional
accesses. A later BIST run through the wrapper therefore tests the repaired
memory.

Every RTL test supports on-chip self-repair.

## On-chip column repair

Add `onchip_col_repair: true` and spare columns, and the on-chip analyzer
repairs rows and columns:

```yaml
repair:                        # the memory needs the spare_wen role
  num_spare_rows: 1
  num_spare_cols: 1
  onchip_selfrepair: true
  onchip_col_repair: true
```

The ports and the sequence are the same as for row-only self-repair. The
controller streams a per-bit fail mask to `onchip_2d_repair_analyzer`, which
claims spare rows and columns.

Rules:

- `onchip_col_repair` requires `onchip_selfrepair: true` and
  `num_spare_cols` above 0.
- `onchip_selfrepair: true` with `num_spare_cols` above 0 requires
  `onchip_col_repair: true`; the row-only analyzer cannot drive spare columns.

### Analyzer modes: `onchip_analyzer`

The on-chip analyzer decides each failing read as the march produces it,
without storing the fail map, so it does not always find the repair the
exact solver in `autombist.repair` finds. The verify pass catches any repair
that does not hold, so a wrong decision reports `self_repair_fail`; it never
reports a bad memory as repaired. `onchip_analyzer` picks one of two modes
(only with `onchip_col_repair: true`):

- **`greedy`** (default): one analyze pass. A failing bit already covered by
  a spare column is covered. A bit that failed before takes a free spare
  column. Otherwise the word asks for a spare row. When no spare row is left,
  nothing is decided yet: a later read of the same bit counts as a repeat and
  can still take a column. The verify pass decides whether the repair holds.
- **`deferred`**: two analyze passes. In the first, a bit takes a column only
  when it fails at a different row from the one it first failed at, a word
  takes a row only when two or more of its failing bits are uncovered, and a
  first sighting is only remembered. The second pass, through the first
  pass's repair, applies the greedy rules to what is left.

```yaml
repair:
  num_spare_rows: 2
  num_spare_cols: 1
  onchip_selfrepair: true
  onchip_col_repair: true
  onchip_analyzer: deferred
```

The repair found depends on the order of the failing reads. In the Python model
of the analyzer, `march-ss` repairs the same stuck-at fail maps as `march-c`,
while `march-raw` and `march-c-plus` repair somewhat fewer in `greedy` mode when
spares are tight.

`deferred` repairs more chips. Share of repairable fail maps each mode repairs, from
the Python model of the analyzer (`autombist.yieldsim.onchip_model`), march-c, defects drawn from
Ohler et al.'s mix d2:

| Array, spares | Defects | `greedy` | `deferred` |
|---|---|---|---|
| 32 x 8, 2 rows + 1 column | 3 | .52 | .98 |
| 64 x 16, 3 rows + 3 columns | 5 | .46 | .88 |
| 64 x 16, 3 rows + 3 columns | 8 | .10 | .76 |
| 256 x 32, 5 rows + 5 columns | 8 | .31 | .84 |

`deferred` costs `data_width * words_per_row * (addr_width + 1)` flops (whether and at which
row each bit first failed) and one more analyze pass. The model follows
march-c's read order; for other algorithms measure with
`autombist yield-sweep --self-repair` ({doc}`yield-analysis`).

## Retiring a faulty spare: `onchip_spare_retry`

A spare's own defects show only once it is in use, in the verify pass. By
default a failing verify pass ends the sequence with `self_repair_fail`. With
`onchip_spare_retry: true` the sequencer retires the faulty spare and tries
again:

1. During the verify pass the analyzer notes each spare a failing read came
   from: the spare row of a remapped row, or the spare column of a remapped
   bit.
2. If the verify pass failed and a spare was noted, the sequencer marks those
   spares bad until reset, drops their allocations and runs the analyze pass
   again. The failure they covered reappears and takes a spare that is
   neither in use nor bad.
3. It verifies again, and repeats while spares remain.

Each retry retires at least one spare, so there are at most `num_spare_rows`
retries (plus `num_spare_cols` with `onchip_col_repair`). When spares run
out, the result is `self_repair_fail`. `self_repair_done` and
`self_repair_fail` are set once, at the end of the whole sequence.

```yaml
repair:
  num_spare_rows: 2
  onchip_selfrepair: true
  onchip_spare_retry: true
```

Requires `onchip_selfrepair: true`. With `onchip_repair_persistence`, the
final allocation is what you persist; the bad-spare marks are not persisted,
so a self-repair after a later reset may try a retired spare again and
retire it again. `autombist yield-sweep --self-repair --spare-retry` measures
what retry gains on random defects ({doc}`yield-analysis`).

## On-chip diagnosis log: `onchip_diagnosis`

```yaml
repair:
  num_spare_rows: 2
  onchip_selfrepair: true
  onchip_diagnosis: true
  num_diagnosis_entries: 8
```

The log records the distinct failing addresses of the first analyze pass,
independently of the spare budget. It adds these outputs:

| Port | Width | Meaning |
|---|---|---|
| `diag_valid` | `num_diagnosis_entries` | bit `j` set: entry `j` holds a failing address |
| `diag_addr` | `num_diagnosis_entries * addr_width` | slice `j` is entry `j`'s address |
| `diag_overflow` | 1 | more distinct addresses failed than there are entries |

The outputs change only at the end of an analyze pass and hold the previous
result while a pass runs. A spare-retry pass and the deferred analyzer's
second pass do not update the log, so it lists every failing address the
first pass saw.

Requires `onchip_selfrepair: true` and `num_diagnosis_entries` of at least 1.

## Persisting the repair: `onchip_repair_persistence`

The on-chip allocation is lost at reset. With
`onchip_repair_persistence: true` the wrapper can restore a stored
signature, for example from fuses, at power-on:

```yaml
repair:
  num_spare_rows: 2
  onchip_selfrepair: true
  onchip_repair_persistence: true
```

| Port | Direction | Width | Meaning |
|---|---|---|---|
| `repair_load` | in | 1 | load the signature; a single-cycle pulse |
| `fuse_row_repair_en` | in | `num_spare_rows` | stored spare enables |
| `fuse_faulty_row_addr` | in | `num_spare_rows * addr_width` | stored row addresses |
| `repair_load_done` | out | 1 | a signature was loaded; stays set until reset |

With `onchip_col_repair` the signature also holds the spare columns, and the
same `repair_load` pulse loads both:

| Port | Direction | Width | Meaning |
|---|---|---|---|
| `fuse_col_repair_en` | in | `num_spare_cols` | stored spare column enables |
| `fuse_faulty_bit` | in | `num_spare_cols * bit_index_width` | stored columns; physical columns when column-muxed |

The fuse inputs use the same packing as the tester-driven pins. To use it:

1. After reset, drive the fuse inputs and pulse `repair_load` for one cycle.
   Do not hold it, and do not pulse it while self-repair runs.
2. Wait for `repair_load_done`. The restored repair is active at once.
3. Optionally run self-repair: the analyzer treats the restored rows and
   columns as already repaired and allocates only for new failures.

After `add_jtag`, only JTAG and, with `apb:`, the APB registers drive these inputs. To
restore a repair at power-on without a tester, use `apb:` or `repair_store:`
({doc}`repair-store`).

The values to store come from the chip itself with `onchip_repair_output`,
below, or from a tester fail map with `autombist.repair`, as in
[Computing a signature](#computing-a-signature). Any signature that covers every
failing cell restores a working memory; it need not match the on-chip
allocation. Retired spares are not part of the signature.

Requires `onchip_selfrepair: true`.

## Reading the repair out: `onchip_repair_output`

With `onchip_repair_output: true` the wrapper shows the repair its last
self-repair worked out, so the chip's CPU or a tester can store it:

```yaml
repair:
  num_spare_rows: 2
  onchip_selfrepair: true
  onchip_repair_persistence: true   # to load it back
  onchip_repair_output: true
```

| Output | Width | Load it back on |
|---|---|---|
| `repaired_row_en` | `num_spare_rows` | `fuse_row_repair_en` |
| `repaired_row_addr` | `num_spare_rows * addr_width` | `fuse_faulty_row_addr` |
| `repaired_col_en` | `num_spare_cols` | `fuse_col_repair_en` |
| `repaired_bit` | `num_spare_cols * bit_index_width` | `fuse_faulty_bit` |

The column pins exist with `onchip_col_repair`. On a controller with several
memories each memory has its own set, `<pin>_<memory>`. JTAG and APB read them
like any other status pin.

1. Run self-repair and wait for `self_repair_done`.
2. If `self_repair_fail` is low, read the pins and store every bit as it is.
   They hold until the next self-repair or reset.
3. After a reset, put the stored bits on the `fuse_*` pins and load them as
   above. The memory is repaired at once, with no self-repair run.
4. Run self-repair again when you want to look for new defects. It keeps what
   was loaded, and the pins then show the old and the new repair together.

The pins read 0 at all other times: before the first self-repair, while one
runs, after one that failed, and after a load until a self-repair has passed.
The address of a spare that is not enabled reads 0 too.

To see what a stored value repairs:

```python
from autombist.repair import RepairSignature, SpareGeometry, decode_repair

geometry = SpareGeometry(base_words=1024, word_size=32, num_spare_rows=2)
decode_repair(RepairSignature(row_repair_en=0b01, faulty_row_addr=0x12C), geometry)
# RepairSolution(row_map={300: 0}, col_map={})   address 300 uses spare row 0
```

To have the chip store and load the bits by itself, use {doc}`repair-store`. It
needs a rewritable memory.

Requires `onchip_selfrepair: true`.

## Two-port memories and shared-bus

- Two-port memories (`march-1r1w`, `march-2rw`) support on-chip self-repair
  with every option above, and tester-driven repair. See
  {doc}`multi-port-guide`.
- On a controller with several memories every memory gets its own analyzer,
  remaps and repair ports. See {doc}`shared-bus`.

## Limits

- Columns-only redundancy (`num_spare_rows: 0`) is not supported.
- Spare columns don't follow a write mask, so they don't work together with
  [byte writes](configuring.md#byte-writes). Tie the mask, or use spare rows only.
- `--test` (fault injection) is not supported on a controller with a
  `repair:` block.
- The repair is lost at a reset unless you store it, with `repair_store:`
  ({doc}`repair-store`) or through the pins above.
- `onchip_analyzer: deferred` is not available for row-only repair; the
  row-only analyzer has no row-or-column choice to make.
