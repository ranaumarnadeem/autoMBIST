# Shared-bus: one controller, several memories

A controller in `mbist.yml` normally tests one memory. List several memories
under one controller and it tests them one after another, and its wrapper
instantiates all of them. This saves one controller per memory at the cost
of a longer test.

This page covers only what differs from a controller with one memory. The
memories are described as in {doc}`configuring`, and repair options are as in
{doc}`redundancy`.

## Spec

```yaml
name: chip_mbist
memories:
  bank0: { model: macros/sram_bank.v }
  bank1: { model: macros/sram_bank.v }
  bank2: { model: macros/sram_bank.v }
controllers:
  mbist1:
    memories: [bank0, bank1, bank2]
```

- The memories of one controller must be of one type: the same module, size,
  pins and ties. A different memory is refused with a message to give it its
  own controller. The controller uses the first memory's `read_latency` for
  all of them.
- The controller tests them in the order `memories` lists them.
- Each memory is instantiated as `u_mem_<memory>` (`u_mem_bank0`, ...).

The wrapper module is `<name>_<controller>`, and its output directory and file
are named after it, not after the memory module:

```bash
autombist generate mbist.yml
autombist simulate --out out/controllers/mbist1
```

The wrapper is `out/controllers/mbist1/chip_mbist_mbist1/chip_mbist_mbist1_mbist.v`.

## Ports

The control ports are shared; the functional port is per memory.

| Port | Meaning |
|---|---|
| `clk`, `rst_n`, `test_mode`, `bist_start`, `bist_done`, `bist_fail` | as on a dedicated wrapper, for all memories together |
| `func_csb_<name>`, `func_addr_<name>`, `func_din_<name>`, `func_we_<name>`, `func_dout_<name>`, and `func_wmask_<name>` with a [write mask](configuring.md#byte-writes) | memory `<name>`'s functional port |

On the MBIST top these are `<name>_csb`, `<name>_addr` and so on, as for a
memory with its own controller, and the control ports are
`<controller>_test_mode`, `<controller>_bist_start` and so on.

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

`bist_fail` does not say which memory failed. To find out, set `first_fail: true`:
`first_fail_valid_<name>` is then 1 for every memory that failed, and the register has the
address and the bits of the first one ([The first failure](configuring.md#the-first-failure)).
`fail_ports: true` shows every failing read in its own cycle instead, and on-chip
self-repair has a diagnosis log per memory (`diag_*_<name>`).

## Repair

Every option in {doc}`redundancy` works on a shared controller, wired per
memory. The controller's `repair:` block applies to every memory.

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
| `onchip_repair_output` | `repaired_row_en_<name>`, `repaired_row_addr_<name>`, and with column repair `repaired_col_en_<name>`, `repaired_bit_<name>` | |

On the MBIST top the controller's name comes first: `mbist1_diag_valid_bank0`.

Each diagnosis log records only its own memory's failures. A faulty spare
retired by `onchip_spare_retry` is retired in its own memory only.

A shared controller with self-repair:

```yaml
controllers:
  mbist1:
    memories: [bank0, bank1]
    repair:
      num_spare_rows: 2
      onchip_selfrepair: true
      onchip_diagnosis: true
      num_diagnosis_entries: 4
```

### Tester-driven repair

Without `onchip_selfrepair`, every memory gets its own copy of each repair
pin, named `<pin>_<name>`. With `repair: { num_spare_rows: 2 }` on 1024-word
memories this gives `row_repair_en_bank0` (2 bits), `faulty_row_addr_bank0`
(20 bits), `row_repair_en_bank1`, and so on. Each set drives that memory's own
row and column remaps.

## Fault injection

With `--test`, every memory is a saboteur with the same fault list. The
testbench observes the memory under test, and the stuck-at test requires each
memory's own pass to fail, not only the combined `bist_fail`.

```bash
autombist generate mbist.yml --test --faults 20
autombist simulate --out out/faults/mbist1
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

`autombist add_jtag` wraps the per-memory ports, and `manifest.json` lists
the per-memory instances. See {doc}`test-access` and {doc}`reports`.

## Limits

- All memories of one controller share one module, one geometry and one read
  latency.
- `bist_fail` and `self_repair_fail` are combined over all memories. With
  `first_fail: true`, `first_fail_valid_<name>` says which memories failed.
