# Shared-bus: one controller, several memories

By default a config describes one memory and the wrapper has one controller
for it (`topology: dedicated`). With `topology: shared-bus`, one controller
tests several memories of the same type, one after another, and the wrapper
instantiates all of them. This saves one controller per memory at the cost
of a longer test.

This page covers only what differs from a dedicated wrapper. The memory
config is as in {doc}`configuring`, and repair options are as in
{doc}`redundancy`.

## Config

```yaml
topology: shared-bus
memory_name: sram_bank             # the module every memory instantiates
wrapper_module_name: sram_bank_ctrl
memories:
  - name: bank0
  - name: bank1
  - name: bank2
addr_width: 10
data_width: 32
we_active_low: true
ports:
  clk: clk0
  addr: addr0
  din: din0
  dout: dout0
  we: web0
  csb: csb0
```

- `memory_name` names the memory module, shared by every memory. All memories
  have the same geometry, pins and read latency.
- `memories` lists the instances. Each entry is `{name: <identifier>}`;
  names must be unique. At least two entries are required; for one memory,
  leave out `topology` and `memories`.
- `memories` is refused without `topology: shared-bus`.

Each memory is instantiated as `u_mem_<name>` (`u_mem_bank0`, ...).

The output directory and wrapper file are named after `wrapper_module_name`,
not `memory_name`:

```bash
autombist generate --config config.yml --out out
autombist simulate --out out/sram_bank_ctrl
```

The wrapper is `out/sram_bank_ctrl/sram_bank_ctrl_mbist.v`.

## Ports

The control ports are shared; the functional port is per memory.

| Port | Meaning |
|---|---|
| `clk`, `rst_n`, `test_mode`, `bist_start`, `bist_done`, `bist_fail` | as on a dedicated wrapper, for all memories together |
| `func_csb_<name>`, `func_addr_<name>`, `func_din_<name>`, `func_we_<name>`, `func_dout_<name>` | memory `<name>`'s functional port |

There is no plain `func_*` port. Outside test mode each memory is reached
only through its own functional port, so mission-mode traffic to different
memories is independent. In test mode the controller drives every memory's
address, data and write enable, and enables only the memory under test.

## Running the BIST

1. Set `test_mode` to 1.
2. Raise `bist_start` and hold it. The controller tests the memories in the
   order `memories` lists them.
3. Wait for `bist_done`, which rises after the last memory. `bist_fail` is 1
   if any memory failed.
4. Drop `bist_start`.

`bist_fail` does not say which memory failed. To find out, use on-chip
self-repair with the diagnosis log (per-memory `diag_*_<name>` outputs), or
test the memories in a dedicated config.

## Repair

Every option in {doc}`redundancy` works under shared-bus, wired per memory.
The `redundancy:` block applies to every memory.

### On-chip self-repair

Each memory has its own analyzer, sequencer and remaps. One
`self_repair_start` repairs every memory in turn:

1. Raise `self_repair_start` and hold it.
2. The wrapper runs the full analyze, decide and verify sequence on each
   memory, in list order.
3. `self_repair_done` rises after the last memory. `self_repair_fail` is 1 if
   any memory could not be repaired.
4. Drop `self_repair_start`.

`bist_done` stays low during self-repair. The ports that carry per-memory
results are named after the memory:

| Option | Per-memory ports | Shared ports |
|---|---|---|
| `onchip_diagnosis` | `diag_valid_<name>`, `diag_addr_<name>`, `diag_overflow_<name>` | none |
| `onchip_repair_persistence` | `fuse_row_repair_en_<name>`, `fuse_faulty_row_addr_<name>`, and with column repair `fuse_col_repair_en_<name>`, `fuse_faulty_bit_<name>` | `repair_load` (one pulse loads every memory), `repair_load_done` (once every memory has loaded) |

Each diagnosis log records only its own memory's failures. A faulty spare
retired by `onchip_spare_retry` is retired in its own memory only.

A shared-bus self-repair config:

```yaml
topology: shared-bus
memory_name: sram_bank
wrapper_module_name: sram_bank_selfrepair
memories:
  - name: bank0
  - name: bank1
addr_width: 6
data_width: 8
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
  onchip_selfrepair: true
  onchip_diagnosis: true
  num_diagnosis_entries: 4
```

### Tester-driven repair

Declare `repair_ports:` once, as for one memory. Every memory gets its own
copy of each pin, named `<pin>_<name>`:

```yaml
repair_ports:
  - {name: row_repair_en, width: 2}
  - {name: faulty_row_addr, width: 20}
```

gives `row_repair_en_bank0`, `faulty_row_addr_bank0`, `row_repair_en_bank1`,
and so on. Each set drives that memory's own row and column remaps.

## Fault injection

With `--test`, every memory is a saboteur with the same fault list. The
testbench observes the memory under test, and the stuck-at test requires each
memory's own pass to fail, not only the combined `bist_fail`.

```bash
autombist generate --config config.yml --out out --test --faults 20
autombist simulate --out out/sram_bank_ctrl
```

## Two-port memories

Two-port memories (`march-1r1w`, `march-2rw`, see {doc}`multi-port-guide`)
can share the bus too. Each memory has one functional port set,
`func_*_<name>`, which reaches every port of that memory as on a dedicated
two-port wrapper. Redundancy and `--test` work as above, with the per-memory
ports listed there. Inside, each memory gets a row remap per port, and column
remaps per port (`march-2rw`) or one across the read and write ports
(`march-1r1w`).

## Test access and handoff

`autombist wrap-test-access` and `manifest.json` list the per-memory ports
and instances. See {doc}`test-access` and {doc}`reports`.

## Limits

- All memories share one module, one geometry and one read latency.
- At least two memories are required.
- `bist_fail` and `self_repair_fail` are combined over all memories; the
  wrapper has no per-memory pass/fail output.
