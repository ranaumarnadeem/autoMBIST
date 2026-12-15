# Two-port memories

autoMBIST tests two kinds of two-port SRAM:

- **1R1W**: one read-only port and one write-only port, tested with
  `march-1r1w`.
- **2RW**: two read/write ports, tested with `march-2rw`.

A controller picks the test from the memory's ports when its `test:` is not
given. Both algorithms use the two ports in the same cycle, so they reach
defects that show only when the ports are active together, such as a write
corrupted by a read on the other port. This page covers the spec, what each
algorithm does, repair, fault injection and the research shell's two-port
mode. The single-port basics are in {doc}`configuring`.

## Configuring the ports

A memory's model is read for both ports when its pins follow the names
`clk0`, `addr0`, ... and `clk1`, `addr1`, ... (OpenRAM's). Otherwise give the
named form of `ports:`. Each key is a port name of your choice (a Verilog
identifier); each value has a `type` and that type's signal roles:

| `type` | Port | Required roles | Optional roles |
|---|---|---|---|
| `r` | read-only | `clk`, `addr`, `dout`, `csb` | none |
| `w` | write-only | `clk`, `addr`, `din`, `csb`, `we` | `spare_wen` |
| `rw` | read/write | `clk`, `addr`, `din`, `dout`, `we`, `csb` | `spare_wen` |

Keys other than `type` and the roles of that type are ignored. The same
signal may serve the same role on both ports (a shared clock pin), but not
two different roles.

The controller's test checks the port shape:

| `test` | Required ports |
|---|---|
| `march-1r1w` | exactly one `r` and one `w` |
| `march-2rw` | exactly two `rw` |
| every other test | exactly one port |

A 1R1W memory without a model:

```yaml
memories:
  rf0:
    module: sram_1r1w_64x32
    addr_width: 6
    data_width: 32
    we_active_low: true
    ports:
      rport: { type: r, clk: clkA, addr: addrA, dout: doutA, csb: csbA }
      wport: { type: w, clk: clkB, addr: addrB, din: dinB, csb: csbB, we: webB }
controllers:
  mbist_rf0:
    memories: [rf0]          # test: march-1r1w, from the ports
```

```bash
autombist generate mbist.yml
autombist simulate --out out/controllers/mbist_rf0
```

A 2RW memory:

```yaml
memories:
  dp0:
    module: sram_2rw_64x32
    addr_width: 6
    data_width: 32
    we_active_low: true
    ports:
      porta: { type: rw, clk: clkA, addr: addrA, din: dinA, dout: doutA, csb: csbA, we: webA }
      portb: { type: rw, clk: clkB, addr: addrB, din: dinB, dout: doutB, csb: csbB, we: webB }
controllers:
  mbist_dp0:
    memories: [dp0]          # test: march-2rw, from the ports
```

### Port 0 and port 1

The controllers have a port 0 and a port 1 (`sram_*0`, `sram_*1` in the
RTL). The mapping from your ports:

- `march-1r1w`: by type. The `r` port is port 0 and the `w` port is port 1,
  in whatever order you list them.
- `march-2rw`: by order. The first entry in `ports:` is port 0, the second
  is port 1. Swapping the entries swaps the ports.

### The functional port

The wrapper has one functional port set, `func_csb`, `func_addr`,
`func_din`, `func_we` and `func_dout`, as for a single-port memory. Outside
test mode it drives every port of the memory with the same address, and
`func_dout` comes from the read port (`march-1r1w`) or port 0
(`march-2rw`). The wrapper does not give mission mode independent access to
the two ports.

## What the algorithms do

Neither algorithm reads an address in the cycle the other port writes it. A
compiled two-port macro, OpenRAM's included, leaves that read undefined. The
behavioral model `generate` writes to `tb/` returns X for such a read, so a
controller that did it would fail its own testbench.

### `march-1r1w`

March C- with every read on the read port and every write on the write port:

| Element | Order | Read port (0) | Write port (1) |
|---|---|---|---|
| E0 | ⇑ | | w0 |
| E1 | ⇑ | r0 | w1, one address behind |
| E2 | ⇑ | r1 | w0, one address behind |
| E3 | ⇓ | r0 | w1, one address behind |
| E4 | ⇓ | r1 | w0, one address behind |
| E5 | ⇓ | r0 | |

In E1 to E4 the read port reads one address while, in the same cycle, the
write port writes the address read on the previous step. Every read sees
what the previous element wrote, through the other port.

### `march-2rw`

Six elements that use the two ports in combinations a 1R1W memory cannot:

| Element | Order | Port 0 | Port 1 |
|---|---|---|---|
| E0 | ⇑ | w0 | |
| E1 | ⇑ | w1 at the sweep address | w1 at the sweep address with its top bit flipped, same cycle |
| E2 | ⇑ | r1 | r1 at the same address, same cycle |
| E3 | ⇓ | r1 | w0 to the address port 0 read on the previous step |
| E4 | ⇓ | w0 at the sweep address | w0 at the sweep address with its top bit flipped, same cycle |
| E5 | ⇓ | r0 | |

E1 and E4 write two different addresses in one cycle, E2 reads one address
through both ports in one cycle, and E3 reads and writes neighbouring
addresses in one cycle.

### Read latency on a read port that is always on

The point of reading and writing in one cycle is to catch a read that the other
port's write disturbs, so the read that is compared must be the one made in that
cycle. On a memory whose read port is always enabled, as in many FPGA block
RAMs, that depends on `read_latency`:

| `read_latency` | What happens | A read disturbed by the other port's write |
|---|---|---|
| `1` | the controller waits a cycle in which no port writes; the memory, still enabled, reads the address again, and the controller compares this second read | missed |
| `0` | the controller compares the first read | found |

Use `read_latency: 0` for such a memory. It needs the read data to be valid
before the `clk` edge after the one that takes the address, which a block RAM
without an output register gives. This holds for `march-1r1w` (E1 to E4) and for
`march-2rw` (E3). A memory that reads only while its chip select is active keeps
the first read's data through the waiting cycle, so `read_latency: 1` compares
the right read there.

## Fault injection

`--test` works on both shapes. `march-1r1w` adds a fault type,
`port-coupling`: a write on the write port stores a corrupted word because
the read port read another address in the same cycle.

```bash
autombist generate mbist.yml --test --faults 20 --fault-type port-coupling
autombist simulate --out out/faults/mbist_rf0
```

`port-coupling` requires `march-1r1w` and its `r` + `w` ports; it is refused
for `march-2rw` and for single-port memories, so use it on a spec whose
controllers all test 1R1W memories. `march-2rw` takes `stuck-at`,
`transition-up` and `transition-down`:

```bash
autombist generate mbist.yml --test --faults 20 --fault-type stuck-at
autombist simulate --out out/faults/mbist_dp0
```

## Repair

Two-port memories support on-chip self-repair (`onchip_selfrepair: true`)
with every option: column repair, `words_per_row`, the deferred analyzer,
spare retry, the diagnosis log and persistence. They also support
tester-driven repair (`repair:` without `onchip_selfrepair`): one set of
repair pins feeds a row remap on each port, and column remaps per port
(`march-2rw`) or one across the read and write ports (`march-1r1w`). The
options and ports are described in {doc}`redundancy`.

```yaml
controllers:
  mbist_dp0:
    memories: [dp0]
    repair: { num_spare_rows: 2, onchip_selfrepair: true }
```

Add `repair:` to either controller above; nothing else changes.

How the remaps are placed:

- **Rows.** Each port has its own `repair_remap_row`, all driven by the one
  analyzer. Neither algorithm keeps its two ports on one address, so each
  port's address is remapped separately.
- **Columns, `march-1r1w`.** One `repair_remap_col` serves both ports: it
  writes the spare through the write port and substitutes it on the read
  port. Declare `spare_wen` on the `w` port. On a column-muxed memory the
  spare write uses the write port's column bits and the read the read port's.
- **Columns, `march-2rw`.** Both ports write, possibly to different
  addresses in the same cycle, so each port has its own `repair_remap_col`
  and its own `spare_wen`. Declare `spare_wen` on both `rw` ports; one alone
  is refused.

The `march-2rw` analyzer combines the two ports' fail reports. The ports
compare in the same cycle only in E2, where both read the same address, so
each fail report names one address.

A 2RW memory with on-chip column repair:

```yaml
memories:
  dp0:
    module: sram_2rw_64x32
    addr_width: 6
    data_width: 32
    we_active_low: true
    ports:
      porta: { type: rw, clk: clkA, addr: addrA, din: dinA, dout: doutA, csb: csbA, we: webA, spare_wen: spare_wenA }
      portb: { type: rw, clk: clkB, addr: addrB, din: dinB, dout: doutB, csb: csbB, we: webB, spare_wen: spare_wenB }
controllers:
  mbist_dp0:
    memories: [dp0]
    repair: { num_spare_rows: 1, num_spare_cols: 1, onchip_selfrepair: true, onchip_col_repair: true }
```

## The research shell with two ports

The research shell (`autombist algo`, see {doc}`algo-shell-guide`) has its
own two-port mode, independent of the `ports:` above. It grades march
algorithms against the functional fault library on a two-port fault model.

### Starting a two-port session

```text
algo> set_memory 8 8 --ports 2
memory set: 8x8, init=1, ports=2, words_per_row=1
```

`--ports` takes 1 (default) or 2. With 2, `run` and `compare_algo` use the
two-port engine (`march_engine_mp.sv`) and a fault model whose two ports
share one array. `DRF` is not available in a two-port session.

### Cross-port faults

`add_fault` takes 3, 7 or 9 tokens. The 9-token form adds the ports:

```text
add_fault TYPE VADDR VBIT AADDR ABIT P0 P1 VPORT APORT
```

`VPORT` and `APORT` default to 0.

- `APORT` selects the port the aggressor access must come from. It applies to
  `CFIN`, `CFID` and `CFDS`. `CFST` and the two-cell types (`CFTR`, `CFWD`,
  `CFRD`, `CFIR`, `CFDRD`) depend on the aggressor's stored state, not on an
  access, so `APORT` has no effect on them. Other fault types have no
  aggressor.
- `VPORT` is parsed but has no effect yet: the victim matches on address and
  bit only.

A cross-port `CFIN`, aggressor on port 1, victim at address 5 bit 1:

```text
algo> add_fault CFIN 5 1 6 1 2 0 0 1
fault added: CFIN v=5.1 ports=0/1 (total 1)
```

`P1` (the `0` after `2`) is unused by `CFIN` but must be present when the
port tokens follow.

A fault-list file uses the same fields per line; the trailing `VPORT APORT`
pair is optional. In a `.alg` file an operation may name its port with a
`.PORT` suffix, for example `w1.0` (write 1 on port 0) or `r0.1`. The format
is in {doc}`algo-shell-guide`.

### Grading your own two-port controller

`add_fsm` registers a controller you wrote and runs the fault campaign
against it. In a two-port session the controller must have both SRAM buses:

| Port | Direction |
|---|---|
| `clk`, `rst_n`, `bist_start` | in |
| `bist_done`, `bist_fail` | out |
| `sram_clk0`, `sram_csb0`, `sram_web0`, `sram_addr0`, `sram_din0` | out |
| `sram_dout0` | in |
| `sram_clk1`, `sram_csb1`, `sram_web1`, `sram_addr1`, `sram_din1` | out |
| `sram_dout1` | in |

A single-port session requires only the `*0` bus. A controller whose ports do
not match is refused with the list of missing or misdirected ports.

```text
algo> set_memory 8 8 --ports 2
algo> add_fsm my_2port_controller_top.sv
algo> run my_2port_controller_top
```

A controller run reports detected and escaped faults only. Its `bist_fail` is
one bit, so there is no per-element attribution as for `run <algorithm>`.

## Your own two-port model

Both the generated `tb/` model and the research shell's fault model keep one
storage array shared by both ports. A model built from two single-port arrays
side by side compiles and simulates, but no fault on one port can reach the
other, so the two-port tests lose their meaning. If you simulate against your
own two-port model, check that both ports reach the same cells. See
{doc}`architecture` for how autoMBIST's models do it.

## Limits

- `port-coupling` fault injection is available for `march-1r1w` only.
- The wrapper's functional port does not give independent access to the
  two ports.
- In the generated `tb/` model, a spare-column bit reads X while the other
  port writes that row's spare cell in the same cycle.
- The research shell's `VPORT` has no effect, and `DRF` is not available with
  `--ports 2`.
