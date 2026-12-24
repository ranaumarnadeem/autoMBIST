# In-field test

Every other test autoMBIST generates overwrites the memory. `in_field: true`
adds one that does not: the chip can run it while it is in use, and the memory
holds the same data afterwards.

```yaml
controllers:
  mbist1:
    memories: [ram0]
    test: march-c              # the controller's own test, unchanged
    in_field: true
```

`generate` puts a second, separate test block next to the controller, module
`march_field`, instance `u_march_field` in the wrapper. It always runs March SS,
whatever `test:` says. Without `in_field` the generated RTL is the same as before.

## How it keeps the data

A march test writes 0s and 1s and checks that it reads them back. This one uses
the word's own data in place of 0 and the same word inverted in place of 1, and
its last steps leave the original data in place.

1. **Predict.** It reads the memory through all the steps without writing, and
   works out what the real test has to read. The result is a signature.
2. **Test.** It runs the steps with the writes, and makes a second signature
   from what it reads.
3. **Compare.** If the two differ, the memory has failed.

The method is the transparent march test of M. Nicolaidis ("Theory of
Transparent BIST for RAMs", IEEE Transactions on Computers, 1996). No copy of
the data is kept anywhere: while the test runs, some words are inverted.

## Pins

On the MBIST top, with the controller's name in front (`mbist1_field_start`):

| Pin | Direction | Meaning |
|---|---|---|
| `field_start` | in | start a run. A level: hold it until `field_done` |
| `field_pattern` | in | which bits to invert (below), taken at the start |
| `field_stop` | in | end the run early and put the data back |
| `field_busy` | out | the test has the memory |
| `field_done` | out | the run is over; stays high until `field_start` drops |
| `field_fail` | out | the memory failed; valid with `field_done` |
| `field_stopped` | out | the run was stopped: there is no result; valid with `field_done` |

They are also APB registers with `apb:` ({doc}`apb-access`), and `add_jtag` puts
them on the JTAG network. After `add_jtag` the three input pins have no effect: only
JTAG and the APB registers drive them. A chip that starts the test itself needs `apb:`.

The pins have no synchronizers: drive them from the controller's clock, which is
`clk` unless the spec gives the controller a `clock:`. JTAG control of `field_start`
and `field_stop` is synchronized, and so are their APB registers when the controller
has its own clock. `field_pattern` is not: write it before `field_start` and keep it
steady until `field_done`.

## Running it

1. Stop using the memory, and wait for outstanding reads to finish.
2. Set `field_pattern`, then raise `field_start`.
3. Wait for `field_done`, then read `field_fail`.
4. Drop `field_start`. The memory can be used again.

```{warning}
From `field_start` until `field_busy` has fallen:

- don't read or write the memory: the functional port is disconnected, and
  writes are lost;
- don't assert `rst_n` or remove power: the words inverted at that moment stay
  inverted, and nothing can put them back;
- don't change the repair pins or pulse `repair_load`.
```

After a failed run, treat the memory's contents as damaged: a cell that does not
hold its value can't be put back.

A BIST or a self-repair asked for during a run waits for it to finish. A run
asked for while `test_mode` is high or a self-repair is running waits too.

With `power_on:`, hold `field_start` low until `post_done`. The power-on
self-test has a cycle limit, and a controller kept waiting by an in-field run
would be reported as failed.

## Flip patterns

Run the test once per pattern. Inverting the whole word never changes whether
two of its bits are equal, so one run misses many faults between two bits of one
word. With some of them it can even **pass although the data changed**.

| `field_pattern` | Inverts |
|---|---|
| 0 | the whole word |
| 1, 2 | every other bit: the even ones, then the odd ones |
| 3, 4 | bits in pairs: 0, 1, 4, 5, ..., then the others |
| `2k+1`, `2k+2` | the bits whose index has bit `k` clear, then the others |

An 8-bit word has patterns 0 to 6 and a 32-bit word 0 to 10. `report.txt` gives
the last one; a higher number runs pattern 0. Patterns 0 to 2 cover bits next to
each other. All of them cover bits any distance apart.

Each pattern is a run of its own, so the chip can use the memory between them.

## How long it takes

A run takes `words * (26 * (read_latency + 2) + 8) + 1` clock cycles, the same
every time. After `field_stop`, the data is back within about
`words * (read_latency + 3)` cycles.

| Memory, `read_latency: 1` | One run | Longest stop |
|---|---|---|
| 256 words | 22017 cycles, 0.22 ms at 100 MHz | 1036 cycles, 0.01 ms |
| 1024 words | 88065 cycles, 0.88 ms at 100 MHz | 4108 cycles, 0.04 ms |

`report.txt` and `build.json` give both numbers.

## What it finds

Measured by injecting each fault into the memory behind the generated RTL, with
random data in the memory:

| Faults | Normal March SS | In-field, pattern 0 | In-field, every pattern |
|---|---|---|---|
| The example list, 41 faults | 32 | 32 | not measured |
| Between two bits of one word, 35 faults | 21 | 7 | 27 |

The in-field columns count the faults found with every one of the data sets
tried. The other same-word faults are found with some data and missed with
other data, so repeated runs on changing data find more of them. With every
pattern, no fault tried passed with changed data.

March SS misses the same 9 faults of the example list either way: the stuck-open
fault and 8 of the 12 dynamic ones.

Run the controller's normal test, or the {doc}`power-on`, when the memory's
contents don't matter: its patterns don't depend on the data.

## Area

Measured with yosys `synth -flatten` on the MBIST top with one March C
controller, the memory as a blackbox:

| Memory | Without | With `in_field: true` |
|---|---|---|
| 256 x 8 | 244 cells, 19 flip-flops | 1006 cells, 116 flip-flops |
| 1024 x 32 | 350 cells, 21 flip-flops | 1474 cells, 145 flip-flops |

64 of the flip-flops are the two signatures. The functional path gets no extra
multiplexer: the block shares the controller's side of the existing one.

## Limits

- One controller per design: `generate` refuses a spec with `in_field: true` on
  two or more.
- A memory with one read/write port, on a controller with no other memory.
- It only reports. It never starts a repair, but it does test a repaired memory
  through its repair.
- The memory is unavailable for the whole run, not in short bursts.
- `field_fail` does not say which address failed.
- It knows nothing of ECC. It tests and preserves the stored word, check bits
  included, if they are part of the memory's word.
- `run_mbist` and the generated tester patterns don't run it.
- In simulation, write the memory first: unknown (`X`) contents make both
  signatures unknown.
