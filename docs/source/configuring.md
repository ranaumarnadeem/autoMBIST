# Configuring a memory

`autombist generate` and `autombist run` read one YAML file, conventionally
`config.yml`, that describes the memory you want to test. This page covers
the basics: naming, widths, pins, write-enable polarity, read latency and the
choice of algorithm. Every key, its type, default and validation rule is
listed in {doc}`configuration`.

The other user-guide pages build on this one:

- {doc}`redundancy`: spare rows and columns, tester-driven and on-chip repair.
- {doc}`multi-port-guide`: two-port memories (`march-1r1w`, `march-2rw`).
- {doc}`shared-bus`: one controller for several memories.

## A minimal config

`autombist init` writes this starter file:

```yaml
memory_name: sram_1rw
wrapper_module_name: sram_1rw_mbist
addr_width: 10
data_width: 32
we_active_low: true
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: we0
  csb: csb0
```

Generate the wrapper and simulate it:

```bash
autombist generate --config config.yml --out out
autombist simulate --out out/sram_1rw
```

## Names

`memory_name`
: The Verilog module name of the memory. The wrapper instantiates this module
  as `u_sram`. It also names the output directory, `out/<memory_name>/`.

`wrapper_module_name`
: The module name of the generated wrapper, written to
  `out/<memory_name>/<memory_name>_mbist.v`.

## Widths

`addr_width` and `data_width` are the logical address width and word width,
both positive integers. The memory has `2**addr_width` words. Spare rows and
spare columns are not counted here; they are declared in the `redundancy:`
block (see {doc}`redundancy`).

By default the wrapper instantiates the memory with
`#(.ADDR_WIDTH(...), .DATA_WIDTH(...))`, so a behavioral model sizes its
array from the config. A compiled macro has its geometry fixed. For one, set:

```yaml
memory_has_fixed_geometry: true
```

The memory is then instantiated without a parameter block. The wrapper's nets
meet the macro's ports as they are: the address and `din` zero-extend into
any extra macro bits, and `dout` is truncated back to `data_width`. An
OpenRAM macro compiled with spares has wider ports than its logical size
(`sky130_sram_8b1024w` has 11 address bits and 9 data bits for 1024 words of
8 bits), and this keeps the simulated model equal to the macro you build.
The MBIST controller is autoMBIST's own RTL and stays parameterized either
way.

An OpenRAM macro has pins no port role covers, such as `wmask0`. Do not
instantiate it directly: name a small adapter module as `memory_name`, which
drives those pins (`wmask0` to all ones) and instantiates the macro. See
[the macro contract](librelane.md#the-macro-contract) and the adapters the
{doc}`example` uses.

With `memory_has_fixed_geometry: false` and a `redundancy:` block, the memory
is also given `NUM_SPARE_ROWS` (and `NUM_SPARE_COLS` with spare columns), so
your behavioral model must accept those parameters.

## Pins

`ports:` maps each signal role to the name of the memory's pin. A single-port
memory uses the flat form:

| Role | Memory pin | Required |
|---|---|---|
| `clk` | clock | yes |
| `addr` | address | yes |
| `din` | write data | yes |
| `dout` | read data | yes |
| `we` | write enable | yes |
| `csb` | chip select, active low | yes |
| `spare_wen` | spare-column write enable | no (see {doc}`redundancy`) |

The chip select is always driven active low. The write enable's polarity is
set by `we_active_low`:

- `we_active_low: true` for a memory written while `we` is low (OpenRAM's
  `web0`).
- `we_active_low: false` for a memory written while `we` is high.

A signal name may play only one role: using `csb0` for both `csb` and `we`
is refused. An unknown role, such as `csbb`, is refused with a suggestion.

Two-port memories use a named form of `ports:` with a `type:` per port; see
{doc}`multi-port-guide`.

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

## Choosing an algorithm

The algorithm is a command option, not a config key: pass
`--algo` to `generate` or `run`. A config that sets `algo:` (or
`fault_type:`) to a different value than the option is refused.

| `--algo` | Ports | Sequence | Length |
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

Data backgrounds are all-zero and all-one words (`checkerboard` excepted).
Every algorithm supports on-chip self-repair.

`march-c` is the default. `march-ss` is for memories where an escape costs more
than test time: it adds write disturb and deceptive read faults. Of the 41
faults in the algo engine's example list, `march-c` detects 20, `march-raw` 28,
`march-c-plus` 31 and `march-ss` 32. A higher count is not a superset: for
example `march-c-plus` detects stuck-open cells, which `march-ss` misses.

To compare the fault coverage of algorithms on your memory size before you
pick one, use the research shell ({doc}`algo-shell-guide`).

## Fault injection

`--test` builds the wrapper around a saboteur that injects array faults into
the memory, so the simulation measures what the controller detects:

```bash
autombist generate --config config.yml --out out --test --faults 100 --seed 42
autombist simulate --out out/sram_1rw
```

`--fault-type` picks `stuck-at` (default), `transition-up`,
`transition-down` or, for `march-1r1w` only, `port-coupling`. All options are
in {doc}`cli-reference`. `--test` cannot be combined with a `redundancy:`
block.

## The simulation model

`simulate` and `run` compile, in order of preference:

1. the files given with `--model PATH` (repeatable);
2. `<memory_name>.v` in the current directory;
3. the behavioral model `generate` wrote to `out/<memory_name>/tb/<memory_name>_model.v`.

The first line of the summary names the model that ran.

## Wrapper ports

The wrapper `generate` writes has these ports on a single-memory config
without redundancy:

| Port | Direction | Meaning |
|---|---|---|
| `clk` | in | clock |
| `rst_n` | in | asynchronous reset, active low |
| `test_mode` | in | 1: the controller drives the memory; 0: the `func_*` port does |
| `bist_start` | in | start the BIST (sampled only while `test_mode` is 1) |
| `bist_done` | out | the BIST has finished |
| `bist_fail` | out | the BIST saw a mismatch; valid while `bist_done` is 1 (both hold while `bist_start` stays high) |
| `func_csb` | in | functional chip select, active low |
| `func_addr` | in | functional address, `addr_width` bits |
| `func_din` | in | functional write data |
| `func_we` | in | functional write request, active high whatever `we_active_low` is |
| `func_dout` | out | read data |

To run the BIST:

1. Set `test_mode` to 1.
2. Raise `bist_start` and hold it.
3. Wait for `bist_done`, then read `bist_fail`.
4. Drop `bist_start`. The controller returns to idle.

Redundancy adds repair or self-repair ports ({doc}`redundancy`); a
shared-bus config gives each memory its own functional port
({doc}`shared-bus`). `autombist wrap-test-access` puts these ports behind a
JTAG TAP ({doc}`test-access`).

## What generate writes

For a config named `sram_1rw`, `generate --out out` writes into
`out/sram_1rw/`: the wrapper, the controller and instrument RTL, a
black-box stub of the memory for synthesis (not with `--test`), a standalone
testbench in `tb/`,
and `config.yml`, a snapshot of the resolved config and run options. The full
layout is in {doc}`reports`.

## Validation

`generate` checks the config before writing anything and stops at the first
problem with a one-line message. It refuses:

- unknown keys, at the top level, in `ports:` and in `redundancy:`, with a
  suggestion when one is close;
- duplicate keys;
- keys YAML reads as booleans or numbers (`on:`, `yes:`, `0:`); quote them;
- a port count that does not fit `--algo`.

The full list of rules is in {doc}`configuration`.
