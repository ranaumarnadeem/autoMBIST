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
  accessor, each register's offset and width, and the words of each test a
  programmable controller can load.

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

The BIST overwrites the memory, so save anything you need first, and keep the
rest of the chip off the memory while it runs. {doc}`in-field` has a test that
keeps the contents, with its own registers.

### Where a memory failed

With `first_fail: true` on the controller ([The first failure](configuring.md#the-first-failure)),
the CPU can also read where. Do it after `bist_done`, or after `post_done` for the power-on
self-test; the values stay until the controller's next test:

```c
if (CHIP_MBIST_REG(CHIP_MBIST_MBIST1_FIRST_FAIL_VALID) & 1) {
    uint32_t address = CHIP_MBIST_REG(CHIP_MBIST_MBIST1_FIRST_FAIL_ADDR);
    uint32_t wrong_bits = CHIP_MBIST_REG(CHIP_MBIST_MBIST1_FIRST_FAIL_BITMASK);
}
```

A word wider than 32 bits takes several registers, as the header says.

### Loading another test

A programmable controller ({doc}`programmable`) takes a new test the same way:
write it to `prog_data`, set `prog_en`, then start. The header has the words
of the controller's own test and of every test in its `fits:`. For
three 16 x 8 memories and `fits: [march-ss]`:

```c
#define CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS { 0x08000805u, 0x20B75031u, 0x02DD41C4u, 0x00000000u }
#define CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_WORDS 4u
#define CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_PAUSE_CYCLES 0u
#define CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_MAX_CYCLES 3448u
```

```c
static const uint32_t march_ss[] = CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS;

void mbist1_load_march_ss(void) {
    for (unsigned k = 0; k < CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_WORDS; k++)
        CHIP_MBIST_REG(CHIP_MBIST_MBIST1_PROG_DATA + 4 * k) = march_ss[k];
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_PROG_PAUSE_CYCLES) = CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_PAUSE_CYCLES;
    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_PROG_EN) = 1;
}
```

- Load while the controller is stopped, then run it as above. Set `prog_en`
  back to 0 to return to the controller's own test.
- `_MAX_CYCLES` is a limit for your timeout: the most cycles of the controller's
  clock the run can take, with some margin.
- `_PAUSE_CYCLES` is the test's own `t<N>`, 0 if it has none. With a longer
  pause, raise the timeout by the difference for every pause in the test.
  If the test's pause does not fit the controller's counter (`pause_bits`),
  the header has neither macro and you choose the length.
- `prog_background` is 0 after reset. Write it to XOR a data background into
  the test.
- A program file is named after the file: `tests/retention.alg` becomes
  `PROGRAM_RETENTION`. Two different files with one name are refused.

`build.json` lists the same words under `apb.programs`.

### A test written after tape-out

Name it in `test.yml` and run `patterns`, as for the tester
({doc}`programmable`). On a chip with an APB block, `patterns` also writes
`<name>_programs.h` next to the tester files, with what the CPU writes for
each controller that loads a test:

| Macro | What it is |
|---|---|
| `<NAME>_<CONTROLLER>_LOAD`, `_LOAD_WORDS` | the words for `prog_data`, and how many |
| `_LOAD_BACKGROUND`, `_LOAD_BACKGROUND_WORDS` | the words for `prog_background` |
| `_LOAD_PAUSE_CYCLES` | for `prog_pause_cycles` |
| `_LOAD_MAX_CYCLES` | the limit for your timeout, in cycles of the controller's clock |

The addresses stay in `<name>_apb.h`, so include both. The header's comment has
the load sequence. The
schedule groups in `test.yml` are for the tester: the CPU starts each
controller itself.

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
  through your SoC's own clock-domain bridge. A controller may be on another
  clock, see [below](#a-controller-on-another-clock).
- Every access takes two cycles: `apb_pready` is always high.
- `apb_pslverr` answers an address with no register and a write to a read-only
  one.
- Control registers read back what was written; bits above a pin's width read
  0.

## A controller on another clock

With `clock:` in the spec ({doc}`spec-flow`) the controller is not on the APB
block's `clk`, and the signals between them take a few cycles of both clocks.
The run is the same, with two rules more. `<name>_apb.h` has them too:

- After you stop a controller (`bist_start` and `test_mode` to 0), wait until
  `bist_done` reads 0 before you start it again, load a test or use its
  memories. Without the wait, the next poll can still read the old
  `bist_done`. `self_repair_done` stays 1 until a new self-repair starts: wait
  for 0 after the start, then for 1.
- Write `prog_data`, `prog_background`, `prog_pause_cycles` and the other registers
  wider than one bit only while the controller is stopped. They have no
  synchronizer.

With `repair_store:`, `self_repair_done` of such a controller reads 1 only once the
store has the new repair, so `store_changed` is right from then on.

`_MAX_CYCLES` counts the controller's own clock.

## JTAG and APB together

The control pins have two drivers: the JTAG data registers `add_jtag` inserts,
and the APB registers. The MBIST top ORs them. Both reset to 0, the JTAG side
on TRST and the APB side on `apb_presetn`, so the side not in use must be held
in reset:

- **On a tester**, hold `apb_presetn` low. The JTAG testbench and the STIL that
  `add_jtag` and `patterns` write already do: every input they don't use is held at 0, except the
  memories' chip selects, which are held at 1 (not selected).
- **In the field**, keep TRST low (most boards pull it down) and release
  `apb_presetn` with the rest of the SoC.

The status pins go to both sides. The JTAG control bits are synchronized to each
controller's clock ({doc}`test-access`).

## Area

The block is one flip-flop per control bit, plus the read multiplexer. Measured
with Yosys `synth` (not flattened) on the whole MBIST top, memories as blackboxes:

| Design | Without APB | With APB |
|---|---|---|
| One memory, fixed March C controller | 206 cells, 20 flip-flops | 256 cells, 22 flip-flops |
| Two controllers, one programmable (106-bit program), four memories | 968 cells, 79 flip-flops | 1637 cells, 214 flip-flops |

A programmable controller's program register is most of the cost, as it is
over JTAG.

## Limits

- No interrupt: poll `bist_done`.
- `<name>_apb.h` only has the tests `mbist.yml` lists. `patterns` needs the
  build directory and `chip.json` to write words for another one.
- The CPU starts each controller itself, in whatever order and grouping it
  wants. For a run with no CPU, use {doc}`power-on`.
