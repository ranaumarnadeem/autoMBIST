# Power-on self-test

With `power_on:` in `mbist.yml`, the chip tests its own memories after every
reset, with no tester and no CPU. `generate` adds a small block to the MBIST
top that starts the controllers, waits for them and holds one result.

```yaml
name: chip_mbist
memories: { ... }
controllers: { ... }
power_on: true                 # every controller at once
```

`generate` writes it to `out/<name>_post.v`, module `<name>_post`, instantiated
in the MBIST top as `u_post`. `report.txt` lists what runs and the longest it
can take, `build.json` records the same (`power_on` in {doc}`reports`), and
`add_jtag` takes the block with the rest of the top.

## Connecting it

| Pin of the MBIST top | Direction | Meaning |
|---|---|---|
| `post_en` | in | run the self-test. A level: tie it high to run after every reset |
| `post_done` | out | every group has finished, or ran out of time |
| `post_fail` | out | a controller failed; valid with `post_done` |
| `post_failed` | out | which ones: bit `i` is the `i`-th controller in `mbist.yml`; valid with `post_done` |

1. Tie `post_en` high, or drive it from logic on the MBIST top's `clk`. It has
   no synchronizer.
2. `clk` must be running when `rst_n` is released.
3. Keep the chip off the memories until `post_done`, for example by holding the
   CPU in reset. The test overwrites them, and while it runs the functional
   ports are disconnected.
4. When `post_done` is high, read `post_fail`.

`rst_n` starts the test again. To run it again without a reset, take `post_en`
low for at least one clock cycle and raise it. Taking it low in the middle stops the test.
The result is held only while `post_en` stays high.

## What each controller runs

- **Its built-in test**, the controller's `test:`. A programmable controller
  runs that one too, as long as its `prog_en` is low.
- **Its self-repair sequence**, if it has `onchip_selfrepair: true`: test,
  repair with the spares, test again. The repair stays until the next reset, so
  the memory is already repaired when `post_done` rises. `post_fail` then means
  the memory could not be repaired. See {doc}`redundancy`.

With `onchip_repair_persistence`, load the stored repair first (`repair_load`)
and raise `post_en` when `repair_load_done` is high. Self-repair then only adds
what is new. With `onchip_repair_output`, the repair to store is on the
`repaired_*` pins once `post_done` is high. With `repair_store:` the chip does
both itself, and the self-test waits for the load ({doc}`repair-store`).

With tester-driven repair pins, the test sees whatever repair is on the pins;
drive the stored repair before `post_en` rises.

## Order

Testing every memory at once is the fastest and draws the most power. A
schedule spreads them out:

```yaml
power_on:
  schedule:
    mbist1: 0
    mbist2: 0      # with mbist1
    mbist3: 1      # after both
    mbist4: off    # not at power-on
```

Equal numbers run together and groups run in increasing order, as in
`test.yml`. A controller you don't list is in group 0. This schedule is part of
the hardware: unlike `test.yml`, it can't change after tape-out.

## A controller that never finishes

Each group has a limit in clock cycles, worked out from its longest test or
self-repair with a margin. A controller that has not finished by then is
reported as failed and the next group starts, so `post_done` always rises as
long as `clk` runs.

A controller on another clock ([`clocks:`](spec-flow.md)) has its limit converted
to `clk` cycles with the two periods, so the periods in the spec must be right: a
`clk` faster, or a controller clock slower, than written there can end a good
run too early. If the controller's clock stops, it is reported as failed.
Around each group the block then also waits until such a controller has seen its
start low, and has let go of its memory, so the memories are free when `post_done`
rises.

`report.txt` gives the most cycles the whole self-test can take:

```text
Power-on self-test, at most 2135 clk cycles:
  group 0: mbist1
  group 1: mbist2
  group 2: mbist3 (self-repair)
```

## With JTAG and APB

The block drives the same control pins as JTAG and the APB registers, and the
MBIST top ORs them.

- **On a tester**, hold `post_en` low. The JTAG testbench and the STIL already
  do: every input they don't use is held at 0, except the
  memories' chip selects, which are held at 1 (not selected).
- **In the field**, leave the JTAG and APB control registers at 0 until
  `post_done`. After that the block drives nothing, and the CPU can start tests
  over APB.

With `apb:` as well, the CPU can read the result: `post_done`, `post_fail` and
`post_failed` are read-only registers from offset `0x004`, and in the C header.
See {doc}`apb-access`.

## Area

Measured with yosys `synth -flatten` on the whole MBIST top, memories as
blackboxes:

| Design | Without | With `power_on: true` |
|---|---|---|
| One memory, fixed March C controller | 184 cells, 15 flip-flops | 278 cells, 33 flip-flops |
| Three controllers, one programmable, one with self-repair | 1793 cells, 101 flip-flops | 1931 cells, 126 flip-flops |

Most of it is the cycle counter behind the limit.

## Limits

- It runs built-in tests only: no program is loaded at power-on.
- `post_fail` says a controller failed, not which of its memories or which
  address. With `first_fail: true` on the controller, a register says it, and the CPU or
  your logic can read it after `post_done` ([The first failure](configuring.md#the-first-failure)).
- A self-repair that found and fixed a fault reports a pass, the same as a
  memory with no fault.
- It does not save or restore what the memories held. {doc}`in-field` does.
