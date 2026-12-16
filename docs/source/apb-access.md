# APB access for the chip's CPU

JTAG is how a tester runs the BIST. In the field there is no tester: the chip's
own CPU has to start a test, at power-on or from time to time, and read the
result. With `apb:` in `mbist.yml`, `generate` puts an APB register block in the
MBIST top for that, and writes a C header with every address.

```yaml
name: chip_mbist
memories: { ... }
controllers: { ... }
apb: { base: 0x40002000 }     # where your SoC maps it; `apb: true` for 0
```

`generate` then also writes:

- **`out/<name>_apb.v`**, the register block, module `<name>_apb`, instantiated
  in the MBIST top as `u_apb`.
- **`out/<name>_apb.h`**, the C header: the base address, a `<NAME>_REG(offset)`
  accessor, and each register's offset and width.

`build.json` records the block, its file and every register (`apb` in
{doc}`reports`), and `add_jtag` takes the block with the rest of the top.

## Running a test from the CPU

Every controller pin `add_jtag` puts behind JTAG gets a register: the controls
(`test_mode`, `bist_start`, and on a programmable controller `prog_en`,
`prog_data`, `prog_background`, `prog_pause_cycles`, plus any repair and fuse
pins) are read/write, the statuses (`bist_done`, `bist_fail`, ...) read only.
A run is the same sequence as over JTAG:

```c
#include "chip_mbist_apb.h"

int mbist1_failed(void) {
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_TEST_MODE) = 1;
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_BIST_START) = 1;
    while (!(CHIP_MBIST_REG(CHIP_MBIST_MBIST1_BIST_DONE) & 1)) { }
    int failed = CHIP_MBIST_REG(CHIP_MBIST_MBIST1_BIST_FAIL) & 1;
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_BIST_START) = 0;
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_TEST_MODE) = 0;
    return failed;
}
```

A programmable controller takes a new test the same way: write `prog_data`,
`prog_background` and `prog_pause_cycles`, set `prog_en`, then start. The
`prog_data` value is the program encoding in {doc}`programmable`, the same word
`patterns` loads over JTAG; with an IJTAG network its PDL shows it
(`iWrite mbist1_prog_data ...`).

The BIST overwrites the memory, so save anything you need first, and keep the
rest of the chip off the memory while it runs. {doc}`in-field` has a test that
keeps the contents, with its own registers.

## The register map

| Offset | Register | Access |
|---|---|---|
| `0x000` | `INFO`: `0x4D42` in bits 31:16, the map's version (1) in bits 15:8, the number of controllers in bits 7:0 | read only |
| `0x004` | with `power_on:`, `post_done`, then `post_fail` and `post_failed` ({doc}`power-on`) | read only |
| next | with `repair_store:`, `store_save`, then `store_ready`, `store_busy`, `store_changed` and `store_error` ({doc}`repair-store`) | `store_save` read/write, the others read only |
| `0x100` | the first controller's pins, one register each, in the order the header lists them | controls read/write, statuses read only |
| `0x200`, ... | each next controller, at the next multiple of `0x100` | |

A pin wider than 32 bits takes several words: its bit `k` is in word `k / 32`,
bit `k % 32`. The window is 4 KiB (`apb_paddr` 12 bits), wider only for a large
design.

## The bus

The block is an APB3 slave on the MBIST top's pins `apb_presetn`, `apb_psel`,
`apb_penable`, `apb_pwrite`, `apb_paddr`, `apb_pwdata`, `apb_prdata`,
`apb_pready` and `apb_pslverr`.

- It runs on the MBIST top's `clk`. Connect it to an APB bus on that clock, or
  through your SoC's own clock-domain bridge.
- Every access takes two cycles: `apb_pready` is always high.
- `apb_pslverr` answers an address with no register and a write to a read-only
  one.
- Control registers read back what was written; bits above a pin's width read
  0.

## JTAG and APB together

The control pins have two drivers: the JTAG data registers `add_jtag` inserts,
and the APB registers. The MBIST top ORs them. Both reset to 0, the JTAG side
on TRST and the APB side on `apb_presetn`, so the side not in use must be held
in reset:

- **On a tester**, hold `apb_presetn` low. The JTAG testbench and the STIL that
  `add_jtag` and `patterns` write already do: every input they don't use is
  held at 0.
- **In the field**, keep TRST low (most boards pull it down) and release
  `apb_presetn` with the rest of the SoC.

The status pins go to both sides.

## Area

The block is one flip-flop per control bit, plus the read multiplexer. Measured
with yosys `synth` on the whole MBIST top, memories as blackboxes:

| Design | Without APB | With APB |
|---|---|---|
| One memory, fixed March C controller | 206 cells, 20 flip-flops | 256 cells, 22 flip-flops |
| Two controllers, one programmable (106-bit program), four memories | 968 cells, 79 flip-flops | 1637 cells, 214 flip-flops |

A programmable controller's program register is most of the cost, as it is
over JTAG.

## Limits

- No interrupt: poll `bist_done`.
- The header has no program words: a CPU that loads a test into a
  programmable controller takes its `prog_data` value from the PDL or from
  {doc}`programmable`'s encoding.
- The CPU starts each controller itself, in whatever order and grouping it
  wants. For a run with no CPU, use {doc}`power-on`.
- One clock: the bus must be on the MBIST top's `clk`.
