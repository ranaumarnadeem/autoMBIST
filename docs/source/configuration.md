# Configuration file

The classic path (`generate` / `simulate` / `run`) is driven by one YAML file,
conventionally `config.yml`. `autombist init` scaffolds a starter one.

## Top-level fields

```yaml
memory_name: "sram_1rw"            # the memory module's Verilog name
wrapper_module_name: "sram_1rw_mbist"
addr_width: 10
data_width: 32
we_active_low: true
ports: { ... }                      # see below
```

Unknown top-level keys are rejected (with a suggestion when one is close to a
real key) rather than silently ignored — a typo like `adr_width` used to sit
there unread while `addr_width` quietly kept its default.

## Single-port memories

```yaml
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
```

This flat form is the legacy shape and still renders byte-identical output —
no existing config needs to change if you started here. Unknown port keys
are rejected the same way as unknown top-level keys — a typo like `csbb`
raises `ports.'csbb' is not a recognized port-signal role -- did you mean
'csb'?` rather than misrouting into a confusing "must be a mapping" error.

## Multi-port memories

A named `ports:` map switches on multi-port generation. Two shapes are
supported, selected by `--algo` at generate time:

**`march-1r1w`** — one read-only port, one write-only port (`type: r` /
`type: w`):

```yaml
ports:
  rport:
    type: r
    clk: clkA
    addr: addrA
    dout: doutA
    csb: csbA
  wport:
    type: w
    clk: clkB
    addr: addrB
    din: dinB
    csb: csbB
    we: webB
```

**`march-2rw`** — two fully symmetric read/write ports (`type: rw` on both).
The **first entry** in the map (YAML insertion order) always wires to the
algorithm's `sram_*0` pins, the second to `sram_*1` — swapping the two
entries' order in the file swaps that mapping:

```yaml
ports:
  porta:
    type: rw
    clk: clkA
    addr: addrA
    din: dinA
    dout: doutA
    csb: csbA
    we: webA
  portb:
    type: rw
    clk: clkB
    addr: addrB
    din: dinB
    dout: doutB
    csb: csbB
    we: webB
```

## Read latency

```yaml
read_latency: 1   # optional, default 1
```

`read_latency` tells the generated MBIST controller how many clock cycles to
wait, after issuing a read, before sampling the memory's `dout`. **It must
match the read timing of your specific memory model, or the controller samples
`dout` at the wrong moment and reports failures on a perfectly good memory.**

- **`read_latency: 1`** (default) suits a memory that registers the address on
  one clock edge and presents `dout` on the next, holding it stable — this
  project's behavioral fixtures (`rtl/sram_model_spares.sv` and friends) work
  this way, which is why 1 is the default.
- **`read_latency: 0`** suits a memory whose `dout` is valid the same cycle the
  address is presented and then decays (e.g. an X, or a hold value) shortly
  after — **this is how OpenRAM's own behavioral macro models behave** (`dout0`
  is driven on the clock's negedge and forced back to `x` shortly after the
  next posedge). Generating self-repair wrappers around a **real OpenRAM
  macro** therefore needs `read_latency: 0`; leaving it at the default makes
  the on-chip self-repair engine sample a cycle too late and declare a
  defect-free macro unrepairable.

If you see MBIST or self-repair reporting failures you don't believe are real —
especially a "phantom" unrepairable on a known-good memory — a mismatched
`read_latency` is the first thing to check. `flow/multimem/mbist/` (the real
sky130 macro subsystem) sets `read_latency: 0` for exactly this reason.

## `memory_has_fixed_geometry` — real macros keep their own widths

```yaml
memory_has_fixed_geometry: true   # optional, default false
```

By default the wrapper instantiates the memory with
`#(.ADDR_WIDTH(...), .DATA_WIDTH(...))` taken from the config. That is right for
this project's behavioral models, which size their internal array from those
parameters. It is **wrong for a real compiled macro**, whose widths are baked in
at compile time and cannot be resized.

Concretely: `sky130_sram_8b1024w` is declared as 1024 words of 8 bits, but its
model has `DATA_WIDTH = 9` (a spare column) and `ADDR_WIDTH = 11` (spare rows).
Passing `10`/`8` resizes it to a plain 1024x8 array — the spares disappear, and
you are no longer simulating the macro you would fabricate.

Set `memory_has_fixed_geometry: true` and the memory is instantiated without a
parameter block, keeping its real geometry. The wrapper's narrower nets meet the
macro's wider ports the way real hardware would: the address zero-extends to the
logical words, `din` zero-extends (the spare column takes 0, and `spare_wen` is
tied off unless column repair drives it), and `dout` truncates the spare back
off.

This affects only the memory. The MBIST controller is this project's own RTL and
stays parameterized either way.

Note the practical scope: for plain MBIST both settings behave identically,
because the march only ever exercises the logical array. The flag matters when
you want the simulated model to *be* the compiled macro — including its spare
rows and spare column — rather than a resized stand-in.

## Redundancy repair (BIRA/BISR)

Opt-in via a `redundancy:` block, paired with either `repair_ports:`
(tester-driven) or `onchip_selfrepair: true` (autonomous). Single-port
memories only, except the `march-1r1w` (one r + one w port) and `march-2rw`
(two rw ports) shapes when paired with `onchip_selfrepair: true` (see below). `num_spare_cols` may be non-zero
on the **tester-driven** path (see "Column repair" below) or on the
**autonomous** path with `onchip_col_repair: true` also set (see "On-chip
column repair" below) — omitting `onchip_col_repair` with `onchip_selfrepair:
true` and `num_spare_cols > 0` is rejected, since the default on-chip
analyzer (`onchip_row_repair_analyzer`) is row-only.

**Tester-driven** — the wrapper exposes repair-register pins a tester (or the
Python `repair/bisr.py` encoder) drives directly:

```yaml
redundancy:
  num_spare_rows: 2
  num_spare_cols: 0
repair_ports:
  - {name: row_repair_en, width: 2, dir: input}
  - {name: faulty_row_addr, width: 20, dir: input}   # num_spare_rows * addr_width
```

`row_repair_en` and `faulty_row_addr` are required by name on this path, with
the exact widths shown above (`num_spare_rows` and `num_spare_rows *
addr_width`) — a missing or mis-sized entry is rejected at config load rather
than generating a wrapper whose repair pin is left unconnected.

**Autonomous on-chip self-repair** — no `repair_ports:`; the wrapper gains
`self_repair_start` / `self_repair_done` / `self_repair_fail` /
`self_repair_busy` instead, and repairs itself from a single start pulse:

```yaml
redundancy:
  num_spare_rows: 1
  num_spare_cols: 0
  onchip_selfrepair: true
```

### Column-muxed memories: `words_per_row`

Most real SRAM macros are column-muxed: several consecutive addresses share one
physical row, and the low address bits pick the word within it. OpenRAM picks
the factor itself unless its config sets one, and every sky130 macro built here
is muxed: 4 words per row for `sky130_sram_32b256w` and `32b512w`, 2 for the
dual-port `sky130_sram_1r1w_32b256w`, 16 for `sky130_sram_8b1024w`. `autombist ram-synth` prints the value for the macro it
builds (from OpenRAM's `datasheet.info`). Set it on the redundancy block:

```yaml
redundancy:
  num_spare_rows: 1
  words_per_row: 4            # the macro's column-mux factor, a power of two
  onchip_selfrepair: true
```

A spare row then replaces a whole physical row, the way the silicon does:
`repair_remap_row` and the on-chip analyzer compare only the row bits of an
address, failing addresses in the same physical row take one spare, and spare
row `i` is addressed at `2**addr_width + i*words_per_row` plus the column bits,
where OpenRAM puts it. A broken wordline (every word of one row failing) takes
one spare.

Left at the default of 1 on a muxed macro, repair still fixes a fault inside
one word, but spends a spare per faulty *word*: the same broken wordline needs
`words_per_row` spares and is usually reported unrepairable.

The yield commands take the same value as `--words-per-row`: `yield-sim` and
`yield-sweep` then place defects on the physical array, so a word-line defect
fails every word of its row and takes one spare row (see
[Repair Yield Analysis](yield-analysis.md)).

Spare columns work with it too. OpenRAM routes the spare columns around the
column mux, so a spare column has one cell per physical row, shared by every
word in it, and replaces one *physical* column: bit `b` of the words whose
column bits are `w`. Column repair names that column as `b * words_per_row + w`,
`repair_remap_col` writes and reads the spare only for word column `w`, and the
on-chip 2D analyzer tracks physical columns (see "Column repair" below).

This holds for every wrapper. On march-1r1w the one column remap takes the
write port's column bits for the spare write and the read port's for the
read; on march-2rw each rw port's remap takes its own port's; under shared-bus
each memory's remap takes that memory's own access.

Rules: a power of two, and `num_spare_rows * words_per_row` may not exceed
`2**addr_width`.

`onchip_selfrepair` currently requires `--algo` to be one of `march-c`,
`march-raw`, `march-1r1w` (a 1-read-port + 1-write-port config, `type: r`/
`type: w`), `march-2rw` (a 2-read-write-port config; its concurrent
same-cycle dual compare needed no arbiter RTL -- both ports always compare
the same address when reading concurrently), `march-x`, `mats-plus`, or
`checkerboard`.

`march-1r1w` and `march-2rw` are the multi-port shapes `redundancy:`
accepts, and only in this autonomous form (no `repair_ports:` — self-repair
and tester-driven repair are mutually exclusive). Each port gets its own
`repair_remap_row`, all driven by the one analyzer: neither two-port
controller keeps its ports on one address (`march-1r1w` writes one address
behind its read), so one remap fed one port's address would misroute the
other. With column repair, `march-2rw` needs `spare_wen` on both rw ports,
since each port commits its own writes. A `march-1r1w` example:

```yaml
ports:
  rport:
    type: r
    clk: clk0
    addr: addr0
    dout: dout0
    csb: csb0
  wport:
    type: w
    clk: clk1
    addr: addr1
    din: din1
    csb: csb1
    we: web1
redundancy:
  num_spare_rows: 2
  num_spare_cols: 0
  onchip_selfrepair: true
```

### On-chip column repair

Set `onchip_col_repair: true` alongside `onchip_selfrepair: true` and
`num_spare_cols` non-zero, and the autonomous path repairs both rows and
columns entirely on-chip — no tester, same `self_repair_start`/`_done`/
`_fail`/`_busy` handshake as row-only repair. Swaps in
`onchip_2d_repair_analyzer` (a heuristic, not a hardware implementation of
`bira.py`'s exact backtracking search — it can leave a repairable chip
failing its verify pass, but never the reverse, since verify-by-re-execution
is independent of the analyzer's own bookkeeping; see "The on-chip 2D
analyzer" below for its two modes)
driven by a per-bit `fail_bitmask` stream from the algorithm controller,
plus a `repair_remap_col` instance on the data path. Same `--algo`
restriction as row-only on-chip self-repair (the list above) — no
narrower subset.

```yaml
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
  spare_wen: spare_wen0        # required, same as the tester-driven path
redundancy:
  num_spare_rows: 1
  num_spare_cols: 1
  onchip_selfrepair: true
  onchip_col_repair: true
```

`onchip_col_repair: true` requires `onchip_selfrepair: true` (there's no
tester-driven-plus-on-chip-analyzer hybrid), and is itself required
whenever `onchip_selfrepair: true` is paired with `num_spare_cols > 0` —
omitting it there is rejected rather than silently falling back to the
row-only analyzer. It's also mutually exclusive with
`onchip_repair_persistence: true`: the persisted-signature
load path is row-only, and restoring it into the 2D analyzer would forget
any previously-computed column claims on every reset.

### The on-chip 2D analyzer (`onchip_analyzer`)

The on-chip analyzer decides each failing read as the march streams it,
without storing the fail map, so it cannot always find the repair
`bira.py`'s exact solver finds. Two modes, with `onchip_col_repair: true`:

- **`greedy`** (the default): one analyze pass. A failing bit already
  column-mapped is covered; a bit that failed before takes a free spare
  column; otherwise the word asks for a spare row. When no row is left
  nothing is decided yet: march-c reads every word several times, and on a
  later read the bit counts as seen and can still take a column. The verify
  pass decides whether the repair holds. (Up to 0.4.0 the analyzer gave up at
  the first row request with no row left and skipped the verify pass, so 3
  spare rows and 3 spare columns could not repair 4 isolated single cells.)
- **`deferred`**: two analyze passes. In the first, a bit takes a column only
  when it fails at a different row from the one it first failed at, a word
  takes a row only when two or more of its failing bits are left uncovered,
  and a lone first sighting is only remembered. The second pass, through the
  first pass's repair, applies the greedy rules to what is left.

```yaml
redundancy:
  num_spare_rows: 2
  num_spare_cols: 1
  onchip_selfrepair: true
  onchip_col_repair: true
  onchip_analyzer: deferred
```

The share of exactly repairable fail maps each mode repairs, measured on the
Python model of the analyzer (`autombist.yieldsim.onchip_model`, which makes
the RTL's decisions; checked against the RTL on random fail maps), march-c,
defects from Ohler et al.'s mix d2:

| Array, spares | Defects | greedy up to 0.4.0 | `greedy` | `deferred` |
|---|---|---|---|---|
| 32 x 8, 2 rows + 1 column | 3 | .38 | .52 | .98 |
| 64 x 16, 3 rows + 3 columns | 5 | .22 | .46 | .88 |
| 64 x 16, 3 rows + 3 columns | 8 | .04 | .10 | .76 |
| 256 x 32, 5 rows + 5 columns | 8 | .12 | .31 | .84 |

`deferred` costs DATA_WIDTH x (ADDR_WIDTH + 1) flops (per bit, whether and at
which row it first failed) and one more analyze march; at 2 spare rows, 2
spare columns, 16 words of 8 bits Yosys counts 809 cells against 614. It
requires `onchip_col_repair` (the row-only analyzer has no row-or-column
choice to make), combines with `onchip_spare_retry` (a retry pass uses the
greedy rules), and works per memory under `topology: shared-bus`. It is
simulated on single-port memories and on `march-2rw`; the model covers
march-c's read order only.

### Retiring a faulty spare (`onchip_spare_retry`)

A spare is untested until the chip uses it: the analyze pass runs with the
remap clear, so the analyzer never sees a spare's own defects, and only the
verify pass shows that a spare it allocated is faulty. By default the chip
then reports `self_repair_fail` and stops. With `onchip_spare_retry: true` it
retires the spare instead and tries again:

1. During the verify pass the analyzer notes each spare a failing read came
   from: the spare row of a remapped row, or the spare column of a
   column-remapped bit at any other row.
2. If the verify pass failed and a spare was noted, the sequencer marks those
   spares bad (for the chip's lifetime, like every other analyzer state),
   drops their claims and remap enables, and runs the analyze pass again.
   The line's own defect shows again and takes a spare that is neither in use
   nor bad.
3. It verifies again, and repeats while spares are left. Each retry retires
   at least one spare, so it stops after at most `num_spare_rows` plus
   `num_spare_cols` (with `onchip_col_repair`) retries; if it runs out, the
   result is `self_repair_fail` as before.

```yaml
redundancy:
  num_spare_rows: 2
  num_spare_cols: 0
  onchip_selfrepair: true
  onchip_spare_retry: true
```

`self_repair_done`/`self_repair_fail` are set once, when the whole sequence
ends. The diagnosis log (`onchip_diagnosis`) records the first analyze pass,
so it still lists every faulty row. The cost is a few flops per spare and a
retry counter (Yosys at the default sizes: the row analyzer 74 to 91 cells,
the 2D analyzer 1067 to 1137, the sequencer 62 to 80 with three retries).
Requires `onchip_selfrepair: true`, and works per memory under
`topology: shared-bus`. Simulated with row-only and 2D repair on single-port
memories and on `march-2rw` (whose two ports each carry a column remap; a
retired spare column drops from both), and with row repair on `march-1r1w`.
It is accepted with `onchip_repair_persistence` but not yet simulated there.
Under persistence
the persisted signature is the final allocation, but the bad marks are not
persisted: a later self-repair after a reset may try a retired spare again,
and retires it again when its verify pass fails.
`autombist yield-sweep --self-repair --spare-retry` measures what it buys on
random defects, spares included (see Repair Yield Analysis).

### Column repair

Set `num_spare_cols` to a non-zero value on the **tester-driven** path and the
wrapper gains a second external remap, `repair_remap_col`, on the *data* path:
it copies each faulty bit lane onto a spare column on writes (driving the
memory's `spare_wen` pin) and substitutes the spare back in on reads. The row
and column remaps are independent — one steers addresses, the other steers
bits — so they compose: a row-steered access still gets its column steer, on
the spare row's own spare columns.

This requires three additional things:

* the memory's spare-column write-enable pin, declared as a `spare_wen` port
  role (e.g. `spare_wen0` on an OpenRAM macro);
* two extra `repair_ports` with canonical names and exact widths —
  `col_repair_en` (`num_spare_cols` bits) and `faulty_bit`
  (`num_spare_cols * ceil(log2(data_width * words_per_row))` bits);
* on a column-muxed memory (`words_per_row` above 1), each `faulty_bit` slice
  names a physical column, `bit * words_per_row + (addr % words_per_row)`, and
  the spare is written and read only for that word column. OpenRAM gives each
  physical row one cell per spare column, shared by its muxed words; its
  behavioral `.v` gives every word its own spare bit instead, so simulate
  against a model that shares the cell (the generated `tb/` model does) or a
  remap that writes the spare from the wrong word goes unnoticed. The remap
  follows a read's column bits for `read_latency` cycles, so `read_latency`
  must match the memory, as it must for the controller.

```yaml
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
  spare_wen: spare_wen0        # required when num_spare_cols > 0
redundancy:
  num_spare_rows: 1
  num_spare_cols: 1
```

### Declaring `spare_wen` without column repair

`spare_wen` is required when `num_spare_cols > 0`, but it is **allowed, and
recommended, whenever the memory physically has the pin** — even with no column
repair, and even with no `redundancy:` block at all. The role states a fact
about the macro, not an intent to repair with it.

Declare it and the wrapper ties the pin off (`'0`, spare-column writes
disabled). Omit it and the wrapper cannot connect the pin at all, leaving a real
macro's input **floating** — an OpenRAM macro compiled with spare columns has
`spare_wen0` whether or not your design uses it.

```yaml
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
  spare_wen: spare_wen0        # tied off -- no redundancy block at all
```

The same applies with row repair but no column repair: declare `spare_wen`
alongside `num_spare_rows` and it is tied off rather than left dangling.

Declaring the column *repair pins* (`col_repair_en`/`faulty_bit`) without
`num_spare_cols` is still an error — unlike `spare_wen`, those exist only to
carry a repair value, so declaring them with nowhere for it to go is
unambiguously a mistake.

`repair.analyze()` has always been a 2D solver; `repair.encode_repair()` packs
both halves of its verdict into these pins. (`repair.encode_row_repair()` is
the row-only encoder and now refuses a geometry with spare columns rather than
silently emitting half a repair.)

One behavioural caveat worth knowing: a spare column is only *written* while
`col_repair_en` is high, so a spare lane holds stale data until the first write
to that address after the signature is applied. Every flow here writes before
it reads, so this is bounded in practice — but enabling repair midway through
and reading without rewriting will surface the stale lane.

## Shared-bus topology (multi-memory)

By default (`topology: dedicated`, or `topology:` omitted) one generated
controller drives exactly one memory instance. `topology: shared-bus`
switches to one controller **time-multiplexed across N physical
memories**, sequenced one at a time:

```yaml
topology: shared-bus
memory_name: "sram_bank"          # the shared macro TYPE all instances use
wrapper_module_name: shared_bus_ctrl
memories:
  - name: mem_bank0
  - name: mem_bank1
  - name: mem_bank2
addr_width: 10
data_width: 32
we_active_low: true
ports: { ... }                     # one port, or a march-1r1w / march-2rw pair (BIST only)
```

`memory_name` here names the *macro type* shared by every instance (uniform
geometry is required — one controller, one mux bus), not one physical
memory as it does under `topology: dedicated`. `memories:` is the list of
**per-instance** labels — `wrapper_template.j2` renders one `u_mem_<name>`
instantiation per entry, all of the same `memory_name` module. It needs at
least two entries; for one memory, leave out `topology` and `memories`.

Only the BIST shares the bus. Outside test mode each memory keeps its own
functional port, named after its entry: `func_csb_<name>`,
`func_addr_<name>`, `func_din_<name>`, `func_we_<name>` and
`func_dout_<name>` (so `func_csb_mem_bank0` and so on in the example above).
A shared-bus wrapper has no plain `func_*` port. While test mode is on
(including during on-chip self-repair), every memory is driven by the
controller and only the one being tested is enabled.

Output naming differs too: a dedicated config's output directory and
wrapper filename are keyed on `memory_name` (there's one memory to name
them after); a shared-bus config's are keyed on `wrapper_module_name`
instead — `out/<wrapper_module_name>/<wrapper_module_name>_mbist.v`, not
`out/<memory_name>/...`.

**Current scope**, checked at config-load time:

- **On-chip self-repair, per memory.** `redundancy: {onchip_selfrepair: true,
  ...}` gives every memory its own analyzer, controller and remaps, with
  `onchip_col_repair`, `onchip_analyzer: deferred`, `onchip_spare_retry`,
  `onchip_diagnosis` and `onchip_repair_persistence` as on a dedicated
  wrapper. One `self_repair_start` runs every memory's repair in turn. The
  per-memory ports carry the memory's name:
  - `diag_valid_<name>`, `diag_addr_<name>`, `diag_overflow_<name>`: each
    memory's own diagnosis log, which records only that memory's fails.
  - `fuse_row_repair_en_<name>`, `fuse_faulty_row_addr_<name>`: each memory's
    persisted signature. One `repair_load` pulse restores them all;
    `repair_load_done` rises once every memory has loaded.
- **Tester-driven repair, per memory.** With `repair_ports:` (no
  `onchip_selfrepair`), you declare the pins once, as for one memory, and
  every memory gets its own copy, `<pin>_<name>` (`row_repair_en_mem_bank0`
  and so on), driving its own row and column remaps.
- **`--test` (fault injection).** Every memory is the saboteur, with the same
  fault list, and the testbench observes the memory under test. For
  stuck-at it also requires each memory's own pass to fail.
- **Two-port memories** (`march-1r1w`, `march-2rw`) share the bus for the
  BIST, with one functional port set per memory as above (reaching every
  port of that memory, as on a dedicated two-port wrapper). Redundancy and
  `--test` with two-port memories on a shared bus are refused: their
  per-port repair remaps and saboteur are not wired per memory.

Every one of these is simulated with distinct defects in different
memories, so a repair, log or result that reached the wrong memory fails the
test (`tests/integration/test_shared_bus_*`).

A minimal shared-bus self-repair example:

```yaml
topology: shared-bus
memory_name: sram_spares_tiny
wrapper_module_name: shared_selfrepair_ctrl
memories:
  - name: mem_bank0
  - name: mem_bank1
addr_width: 2
data_width: 4
we_active_low: true
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
redundancy:
  num_spare_rows: 2
  num_spare_cols: 0
  onchip_selfrepair: true
```

See {doc}`architecture` for how the sequencer and the self-repair
orchestration mode actually work.

## OpenRAM synthesis config (`openram.yml`)

A separate config, consumed by `autombist ram-synth`, describing the OpenRAM
macro to compile (word size, word count, port count, spare rows/columns,
target technology). `autombist init` scaffolds a starter one alongside
`config.yml`.

## Full reference

Every CLI flag that reads or overrides these files — `generate`, `run`,
`ram-synth`, `harden` — is documented flag-by-flag in
{doc}`cli-reference`, including the full `reports/latest.json` output
schema.
