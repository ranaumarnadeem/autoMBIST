# Repair store

On-chip self-repair keeps its result in registers, and a reset clears them.
With `repair_store:` in `mbist.yml`, the MBIST top gets a block that keeps the
repair in the chip's own rewritable memory and loads it after every reset.

```yaml
name: chip_mbist
memories: { ... }
controllers:
  mbist1:
    memories: [ram0]
    repair: { num_spare_rows: 2, onchip_selfrepair: true }
repair_store: true             # or { word_bits: 8 }
power_on: true                 # optional: self-repair after every reset
```

It stores the repair of every controller with `onchip_selfrepair`, and turns on
the pins it needs there (`onchip_repair_output` and
`onchip_repair_persistence`, {doc}`redundancy`). `word_bits` is the width of
your memory's word: 8, 16, 32 (the default) or 64.

`generate` writes it to `out/<name>_store.v`, module `<name>_store`,
instantiated in the MBIST top as `u_store`. `report.txt` gives the size of the
record, and `build.json` the place of every pin in it (`repair_store` in
{doc}`reports`).

**The memory must be rewritable:** flash, MRAM, EEPROM or battery-backed RAM.
Each save overwrites the one before. One-time fuses can't do that; for those,
read the repair from the `repaired_*` pins and store it your own way.

## Connecting it

| Pin of the MBIST top | Direction | Meaning |
|---|---|---|
| `store_en` | in | load the stored repair after reset. Tie it high in the chip |
| `store_save` | in | a rising edge saves the repair, if `store_changed` is high |
| `store_ready` | out | the load is over; the stored repair, if there is one, is in place |
| `store_busy` | out | the block is using the memory |
| `store_changed` | out | self-repair found a repair that is not stored |
| `store_error` | out | the stored record was damaged and not loaded, or the last save failed |
| `nvm_req`, `nvm_we`, `nvm_addr`, `nvm_wdata` | out | a request to your memory |
| `nvm_rdata`, `nvm_ack` | in | its answer |

All of them are on the MBIST top's `clk`, with no synchronizers. The outputs are
not all straight from a flip-flop, so register one on `clk` before you use it on
another clock. The controllers may have clocks of their own, see
[below](#controllers-on-another-clock).

## After a reset

1. The block reads the record and checks it.
2. It loads every controller, then raises `store_ready`. The memories are
   repaired from here on.
3. With `power_on:`, the self-test starts only now. Self-repair keeps what was
   loaded and adds what is new.

Keep the chip off the memories until `store_ready`, or `post_done` with
`power_on:`. Leave the JTAG and APB control registers at 0 until then too.

- **Blank memory** (every word all zeros or all ones): nothing is loaded and it
  is not an error.
- **Damaged record:** nothing is loaded and `store_error` rises. Self-repair
  then starts from scratch, and a save puts the record right.

## Saving

The block never saves on its own. When `store_changed` is high:

1. Wait for `post_done`, or for the self-repair you started, so that every
   controller's result is in.
2. Raise `store_save` for at least one clock cycle.
3. Wait until `store_busy` is low, then read `store_error`. The block has
   already read the record back and compared it.

- A controller whose self-repair failed, or has not run since the reset, keeps
  the repair it had in the store.
- A request while the block is busy, or with nothing new to save, is ignored.
  `store_save` must go low before the next one.
- If a save fails, `store_changed` stays high and you can ask again.
- **Power lost or reset during a save:** the record is incomplete, so the next
  start normally reports `store_error` and loads nothing. The old repair is
  gone; self-repair has to find the defects again. Keep the supply up while
  `store_busy` is high.

With `apb:`, the CPU can do all of this: `store_save` is a register it writes,
and `store_ready`, `store_busy`, `store_changed` and `store_error` are
registers it reads ({doc}`apb-access`). Over APB, write 1 and then 0 to
`store_save`.

## Controllers on another clock

A controller with self-repair may run on a clock from `clocks:`
({doc}`spec-flow`). For each one, the MBIST top gets a small block between the
two clocks: module `<name>_store_link`, instance `u_store_link_<controller>`,
in the same file as the store. Loading and saving work as above, with these
additions:

- **Its clock must run after reset.** `store_ready` rises once every controller
  has taken its repair. While one of the clocks stands still, `store_ready` stays
  low and the power-on self-test waits.
- **What to wait for before a save:** `post_done`, or `self_repair_done` read over
  APB. When they are 1, `store_changed` already counts the new repair. The
  controller's own `self_repair_done` pin and its JTAG bit are earlier by a few
  cycles of both clocks, so after those wait for `store_changed` itself.
- A save while that controller runs its self-repair again stores the repair it
  had before or the new one, never a mix.
- After a repair is loaded over JTAG or APB, `store_changed`, and
  `self_repair_done` over APB, can read 0 for a few cycles.

For your clock-domain check: the repair crosses without synchronizers, held
stable by a handshake in the link. {doc}`known-issues` lists what synthesis and
timing must respect.

## Connecting your memory

Every memory is different, so you write a small adapter between `nvm_*` and
yours:

- The block raises `nvm_req` with `nvm_we`, `nvm_addr` and `nvm_wdata`, and
  holds them until a clock edge where `nvm_ack` is high. Take as long as you
  need: there is no time limit.
- For a read, `nvm_rdata` must be valid at that edge.
- `nvm_req` then drops for at least one cycle. `nvm_ack` is ignored while it is
  low, so you may hold it one cycle longer.
- `nvm_addr` counts words from 0. Add your own base address.
- A save writes every word from address 0 up, once, and then reads them all.
  For flash, erase the sector when the write to address 0 arrives, and answer
  once it is done.

For a memory that reads and writes in one cycle, such as battery-backed RAM:

```verilog
always @(posedge clk) begin
    nvm_ack <= nvm_req && !nvm_ack;
    if (nvm_req && nvm_we) ram[nvm_addr] <= nvm_wdata;
    nvm_rdata <= ram[nvm_addr];
end
```

If the memory never answers, `store_ready` never rises and the power-on
self-test doesn't start.

## The record

Least significant bit first, from word 0:

1. Each controller's `repaired_*` pins, in the order `build.json` lists them.
   The address of a spare that is not in use is 0.
2. Zeros up to a full word.
3. A CRC-16 of the bits in step 1 (polynomial `0x1021`, bit 0 first), with
   zeros up to a full word. With 8-bit words it takes two, the low byte first.

The CRC starts from `crc_start` in `build.json`, a checksum of the record's
layout. A record written by a design with other controllers, memories or
spares therefore fails the check and is refused. The padding zeros are not
part of the CRC, and a change in them does not matter.

The block goes through the record one bit per clock cycle, to stay small. The
load takes about one cycle per repair bit, plus what your memory takes to read.

## On a tester

Hold `store_en` low, as the JTAG testbench and the STIL do: the block then
leaves the memory and the controllers alone. `post_en` has no effect while
`store_en` is low.

## Area

Measured with yosys `synth -flatten` on the whole MBIST top with `power_on:`,
memories as blackboxes:

| Design | No stored repair | Repair pins only | `repair_store:` |
|---|---|---|---|
| One 16 x 8 memory, two spare rows | 427 cells, 60 flip-flops | 463 cells, 61 flip-flops | 818 cells, 104 flip-flops |
| One 1024 x 32 memory, two spare rows | 705 cells, 95 flip-flops | 782 cells, 96 flip-flops | 1266 cells, 152 flip-flops |
| Two controllers, three 16 x 8 memories, rows and columns | 1552 cells, 178 flip-flops | 1709 cells, 180 flip-flops | 2468 cells, 257 flip-flops |

The cost follows the number of repair bits: one flip-flop each, with the logic
to load, compare and save it. On top come the CRC and the read-back check. When
the record takes several words, a narrower `word_bits` makes the block smaller:
2332 cells with 8 bits in the last row.

A controller on another clock adds its link: 18 flip-flops and one more per
repair bit, 51 cells in all for 15 bits and 96 for 60.

**If the chip has a CPU, the pins alone may do.** Set `onchip_repair_output` and
`onchip_repair_persistence` instead of `repair_store:`, and let software read
the repair over APB, store it, and load it back after a reset
({doc}`redundancy`). The repair is then in place only once that software has
run, and checking the stored value is up to the software.

## Limits

- One copy of the record is kept.
- Retired spares ({doc}`redundancy`, `onchip_spare_retry`) are not stored.
- Tester-driven repair is not stored, only on-chip self-repair.
- The block has been simulated against a model of a word-wide memory, not
  against a real flash or MRAM macro.
