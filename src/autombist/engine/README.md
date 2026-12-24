# Algo engine

A RAM model that can inject functional faults, and testbenches that run march
algorithms on it. `autombist test` and `autombist algo` drive them; how to use those
commands, the `.alg` format and custom fault types are in the
[fault-model research guide](https://ranaumarnadeem.github.io/autoMBIST/algo-shell-guide.html).
This page is the reference for the RTL: what each fault does, what was measured, and
the limits. It runs on Verilator 5.020 or later. The RTL is plain SystemVerilog and
`run_campaign.sh` also supports Xcelium.

## Files

| File | What it is |
|---|---|
| `fault_ram.sv` | The RAM with fault injection, one port. `fault_ram_gen.py` renders the two-port version and versions with custom fault types |
| `march_engine.sv` | Runs a march algorithm on it and reports which operation caught the fault. One port |
| `march_engine_mp.sv` | The same for two ports |
| `word_oriented_engine.sv` | Runs a data-background sequence instead of a march, for coupling inside a word. One port |
| `shared_engine.sv` | Runs one algorithm over several memories in turn |
| `openram_shim.sv`, `openram_shim_mp.sv` | OpenRAM's pins in front of `fault_ram.sv` |
| `faults.example.txt` | One fault of each of 41 types |
| `run_campaign.sh` | Runs one simulation per fault and writes a CSV |

## Quick start

    verilator --binary --timing -Wno-WIDTHTRUNC -Wno-WIDTHEXPAND \
        --top-module march_engine fault_ram.sv march_engine.sv -o march_engine_sim
    ./obj_dir/march_engine_sim +ALG=MARCHSS +FAULTS=faults.example.txt +FAULT_INDEX=8

`+ALG` takes `MATSP`, `MARCHCM` or `MARCHSS`. Any other algorithm goes in with
`+ALG_FILE=<file>`, the numeric form `autombist` writes from a `.alg` file.

With Xcelium:

    xrun -64bit -sv fault_ram.sv march_engine.sv \
        +ALG=MARCHCM +FAULTS=faults.example.txt +FAULT_INDEX=6

The whole list, with xrun if found, else Verilator (`SIM=` picks one):

    ./run_campaign.sh faults.example.txt MARCHCM

Each run prints one line. `elem` and `op` are the element and the operation in it that
caught the fault:

    RESULT DETECTED alg=MARCHCM elem=1 op=0 addr=50 xor=00000100
    RESULT ESCAPED  alg=MARCHCM

`+FAULT_VERBOSE` also prints how often each fault was activated, which tells a fault
that was never activated from one that was not observed.

## Build cache (Python driver only)

Compiling takes seconds, running one fault milliseconds. So `compile_engine` in
`algo_engine.py` keeps compiled engines in a cache, keyed by the source text, the top
module, the memory's shape and the Verilator version. The cache is a directory under
the system's temporary directory. `AUTOMBIST_ENGINE_CACHE` moves it, or turns it off
with `0`. The dev shell also sends Verilator's C++ compiles through ccache on Linux,
and the Linux CI job keeps both caches between runs.

## Fault-simulation concurrency

The faults of one campaign run in parallel, 4 at a time.
`AUTOMBIST_FAULT_CONCURRENCY` changes the number; `1` runs them in order.

## Fault list format

One fault per line, decimal fields, `#` for comments:

    TYPE  VADDR VBIT  AADDR ABIT  P0 P1  [VPORT APORT [WEIGHT]]

The victim (`VADDR`, `VBIT`) is the cell whose stored or read value is wrong. The
aggressor (`AADDR`, `ABIT`) is the cell that causes it, or the word an `AF_ALIAS`
address lands on. Write 0 in fields a type doesn't use. `VPORT` and `APORT` are for
two-port memories ([below](#multi-port-march_engine_mpsv-num_ports2)) and default
to 0. `WEIGHT` is an optional number
copied into the campaign's JSON. Coverage doesn't use it.

## Fault primitive semantics

Notation `<S/F/R>`: the operation that triggers the fault, the faulty cell value, the
faulty read value (van de Goor and Al-Ars, "Functional Memory Faults: A Formal Notation
and a Taxonomy", VTS 2000).

| Type | Semantics |
|---|---|
| SA0, SA1 | victim bit held at 0/1 at all times, including init |
| TF0 | <0w1/0/->: up-transition write fails, bit stays 0 |
| TF1 | <1w0/1/->: down-transition write fails |
| WDF0 | <0w0/1/->: non-transition w0 flips the bit to 1 |
| WDF1 | <1w1/0/->: non-transition w1 flips the bit to 0 |
| RDF0 | <0r0/1/1>: read of 0 flips cell to 1 and returns 1 |
| RDF1 | <1r1/0/0>: symmetric |
| DRDF0 | <0r0/1/0>: read flips cell to 1 but returns the correct 0 |
| DRDF1 | <1r1/0/1>: symmetric |
| IRF0 | <0r0/0/1>: read returns 1, cell unchanged |
| IRF1 | <1r1/1/0>: symmetric |
| SOF | cell inaccessible: writes ignored, reads return the previous value on the dout bit (output keeper) |
| AF_NOACC | address decodes to no cell: writes dropped, reads return constant P0 on all bits |
| AF_ALIAS | accesses to VADDR land on word AADDR instead (decoder fault types II to IV, pairwise) |
| CFIN | aggressor transition (P0: 0=up, 1=down, 2=either) inverts victim bit |
| CFID | aggressor transition (P0 as above) forces victim bit to P1 |
| CFST | while aggressor bit holds state P0, victim bit is forced to P1 |
| CFDS | op on aggressor disturbs victim (invert). P0: 0=r0, 1=r1, 2=non-transition w0, 3=non-transition w1, 4=any read |
| CFTR0 | <a; 0w1/0/->: aggressor holding P0 blocks the victim's up-transition write |
| CFTR1 | <a; 1w0/1/->: symmetric, down-transition |
| CFWD0 | <a; 0w0/1/->: aggressor holding P0 turns the victim's non-transition w0 into a flip to 1 |
| CFWD1 | <a; 1w1/0/->: symmetric |
| CFRD0 | <a; 0r0/1/1>: aggressor holding P0 turns a read of 0 into a flip-and-return-1 (RDF, gated) |
| CFRD1 | <a; 1r1/0/0>: symmetric |
| CFIR0 | <a; 0r0/0/1>: aggressor holding P0 turns a read of 0 into a lying 1 with the cell unchanged (IRF, gated) |
| CFIR1 | <a; 1r1/1/0>: symmetric |
| CFDRD0 | <a; 0r0/1/0>: aggressor holding P0 flips the cell to 1 but the read still (deceptively) returns 0 (DRDF, gated) |
| CFDRD1 | <a; 1r1/0/1>: symmetric |
| DYN_RDF00 | <0w0r0/1/1>: a non-transition w0 immediately followed by a read flips the cell to 1 and returns 1 |
| DYN_RDF01 | <0w1r1/0/0>: symmetric, transition write |
| DYN_RDF10 | <1w0r0/1/1>: symmetric |
| DYN_RDF11 | <1w1r1/0/0>: symmetric |
| DYN_DRDF00 | <0w0r0/1/0>: the same adjacency flips the cell to 1 but the read still (deceptively) returns 0 |
| DYN_DRDF01 | <0w1r1/0/1>: symmetric |
| DYN_DRDF10 | <1w0r0/1/0>: symmetric |
| DYN_DRDF11 | <1w1r1/0/1>: symmetric |
| DYN_IRF00 | <0w0r0/0/1>: the same adjacency returns 1 with the cell left unchanged |
| DYN_IRF01 | <0w1r1/1/0>: symmetric |
| DYN_IRF10 | <1w0r0/0/1>: symmetric |
| DYN_IRF11 | <1w1r1/1/0>: symmetric |
| DRF | victim bit inverts after P0 idle cycles since its last write, no access needed (see [DRF](#idlewait-op-and-data-retention-fault-drf)); single-port only |
| HSD | victim bit forced toward P0 whenever a DIFFERENT address sharing its physical row (row = addr/words_per_row) is written (see [HSD](#half-select-disturb-hsd)); does nothing at the default words_per_row=1 |

- The CFTR, CFWD, CFRD, CFIR and CFDRD types add the state the aggressor holds:
  `<Sa; Sv/F/R>`, as in Table 2 of the DATE 2006 paper. TF0 here is that paper's TF1.
- The trigger of the DYN types is two operations: a write and, directly after it, a
  read of the same cell.
- Several faults in one list act in file order. To know which one was detected, run one
  at a time with `+FAULT_INDEX`, as `run_campaign.sh` does.

## Measured results, faults.example.txt, INIT=1 (defaults)

D: detected, E: escaped. 41 faults, one per type.

| Fault | MATS+ (5n) | March Y (8n) | March C- (10n) | March C+ (14n) | March B (17n) | March SS (22n) |
|---|---|---|---|---|---|---|
| SA0, SA1 | D | D | D | D | D | D |
| TF0, TF1 | D | D | D | D | D | D |
| WDF0, WDF1 | E | E | E | E | E | D |
| RDF0, RDF1 | D | D | D | D | D | D |
| DRDF0, DRDF1 | E | D | E | D | E | D |
| IRF0, IRF1 | D | D | D | D | D | D |
| SOF | E | D | E | D | D | E |
| AF_NOACC, AF_ALIAS | D | D | D | D | D | D |
| CFIN | D | D | D | D | D | D |
| CFID | E | E | D | D | D | D |
| CFST | D | D | D | D | D | D |
| CFDS (any-read) | E | D | D | D | D | D |
| CFTR0, CFTR1 | D/E | D/E | D | D | D | D |
| CFWD0, CFWD1 | E | E | E | E | E | D |
| CFRD0, CFRD1 | E | E | D | D | D/E | D |
| CFIR0, CFIR1 | E | E | D | D | D/E | D |
| CFDRD0, CFDRD1 | E | E | E | D | E | D |
| DYN_RDF00, DYN_RDF11 | E | E | E | E | E | D |
| DYN_RDF01, DYN_RDF10 | E | D | E | D | D | E |
| DYN_DRDF00, DYN_DRDF11 | E | E | E | E | E | E |
| DYN_DRDF01, DYN_DRDF10 | E | D | E | D | E | E |
| DYN_IRF00, DYN_IRF11 | E | E | E | E | E | D |
| DYN_IRF01, DYN_IRF10 | E | D | E | D | D | E |
| total | 13/41 | 23/41 | 20/41 | 31/41 | 23/41 | 32/41 |

`synth_engine.py` has its own model of the faults, written separately. It agrees with
the simulation on all 12 dynamic types for these six algorithms.

Give coverage as "N of 41 on `faults.example.txt`". The model has 43 types: DRF needs a
wait in the algorithm and HSD needs `words_per_row` above 1, so neither is in the list.

Why the algorithms differ:

- **March C-** misses WDF, because it never writes a value the cell already holds, and
  DRDF, because it never reads a cell twice in a row. **March SS** does both.
- **March C+** is March C- with a read after every write in the middle elements. That
  adds DRDF, SOF, CFDRD and six dynamic types, and loses nothing.
- **March Y** gives up one of March C-'s writes for reads after writes. It gains DRDF,
  SOF and six dynamic types and loses CFID and five other coupling types.
- **March B** is made for linked coupling faults, where one fault hides another. The
  list has none, so this table doesn't show its strength.
- **SOF** escapes most tests because the output keeps its last value: a stuck-open cell
  shows only when two reads in a row expect opposite data. An escape here is correct
  behavior.
- **MATS+** misses CFDS because the victim is inverted twice between its two passes.

## Dynamic (2-operation) faults

The twelve `DYN_RDF`, `DYN_DRDF` and `DYN_IRF` types come from Hamdioui, Al-Ars and van
de Goor, "Testing Static and Dynamic Faults in Random Access Memories", VTS 2002. They
are its single-cell faults for the one sequence it validated in SPICE: a write, then at
once a read of the same cell.

The two digits are the cell's value before the write and the value written. `01` is a
write that changes the cell, `00` one that doesn't. The digits decide which algorithm
finds a fault:

- March SS has a read right after a write that changes nothing, so it finds `00` and `11`.
- March Y, C+ and B have a read right after a write that changes the cell, so they find
  `01` and `10`.
- March C-, MATS+ and March X never read a cell right after writing it, so they find
  none.

DYN_DRDF returns the right value on the read that damages the cell, so it needs another
read before the next write. March Y and C+ have one; March B does not.

"Directly after" means that nothing else touched the memory in between, at any address
or port. A wait doesn't touch the memory, so `w0 t5 r0` still triggers a dynamic fault.

The 32 two-cell dynamic faults of the same paper (dCFds, dCFrd, dCFdrd, dCFir) and longer
sequences are not modeled.

## Idle/wait op and Data Retention Fault (DRF)

`t<N>` in a `.alg` file waits N clock cycles without touching the memory. It sits
inside the loop over addresses like any other operation: `either t5` on 8 addresses
waits 40 cycles. It takes no port suffix and is not counted in the algorithm's length.

DRF is a cell that loses its value when left alone. The victim bit inverts once `P0+1`
clock edges have passed since the last write to its address, and stays inverted until
the next write there. `P1`, `AADDR` and `ABIT` are unused.

- Finding it takes a wait between a write and a read of the cell. No built-in algorithm
  has a wait, so DRF escapes all of them.
- The count starts at time 0, not at the first write. Write the victim address before
  relying on a wait.
- One port only. A fault list with a DRF entry stops a two-port simulation with a
  `FATAL` message.

## Checkerboard op (`wc`/`wcb`/`rc`/`rcb`)

`wc` writes the lowest bit of the address to every bit of the word, and `wcb` its
complement. `rc` and `rcb` read and expect the same values. This is a checkerboard in
address order, not in the physical array. The ops take a port suffix and combine with
`+BACKGROUND` like the others. In the numeric form they are negative codes, because
codes from 4 up are waits.

## Half-Select Disturb (HSD)

Writing one word turns on the word line of its whole physical row. HSD is a cell that is
disturbed by that: a write to any other address of its row forces the victim bit to
`P0`. `AADDR`, `ABIT` and `P1` are unused. Example: `HSD 200 3 0 0 0 0` forces bit 3 of
word 200 to 0.

- `words_per_row` says how many addresses share a row (`set_memory --words-per-row`).
  The row is `address / words_per_row`, as in OpenRAM. At the default of 1 no address
  has a neighbor and the fault does nothing; the shell warns when you add one.
- Only writes disturb, and each one does. Real cells depend on voltage, temperature and
  the cell itself, so this gives a coverage figure, not a failure rate.
- A later write to the victim repairs it. With 2 words per row, `up w0 / up r0` finds an
  HSD fault at address 0, whose neighbor is written later, and misses one at address 3,
  whose neighbor was written before.
- It works with one and two ports. A campaign on your own controller FSM
  (`run_fsm_campaign`) refuses `words_per_row` other than 1.

`gen_faults --all-types` adds HSD when `words_per_row` is above 1, and DRF when the
memory has one port.

## Multi-port (`march_engine_mp.sv`, `num_ports=2`)

Used when the memory has two ports (`set_memory --ports 2`).

### Port-tagged `.alg` op syntax

An op can name its port: `r0.1` reads on port 1. Without a suffix it is port 0.

    either w0            # port 0
    up   w1.1            # port 1
    up   r1              # port 0

### 9-field fault-list format and coupling semantics

`APORT` is the port the aggressor's operation must come from. A fault with `APORT` 1
is triggered only by an operation on port 1. An algorithm that never uses port 1 there
misses it.

- It applies to CFIN, CFID and CFDS. CFST depends on a stored value, not on an
  operation, so it ignores the port, as do all faults of a single cell.
- `VPORT` is read and stored, but nothing uses it yet.

In the shell, `add_fault CFIN 5 1 6 1 2 0 0 1` adds a CFIN fault with `APORT` 1.

## Word-oriented intra-word coverage (CFid/CFdst)

`word_oriented_engine.sv` tests coupling between two bits of one word. A march with
solid data can't, since both bits always get the same value. It writes and reads a
sequence of data backgrounds at each address, after van de Goor and Tlili, "March tests
for word-oriented memories", DATE 1998. For a word of B bits the sequence has
`3 + 3*ceil(log2(B))` words. `word_oriented.py` computes it.

    +DBS_FILE=<path>   the sequence, one hex word per line
    +CFDST_MODE        read each word twice, to also find read disturbs

From the shell: `run cfid_wom` and `run cfdst_wom`. From Python:
`run_word_oriented_campaign(mem, faults, mode="cfid"|"cfdst")`. One port only.

Measured on 4-bit words, over every ordered pair of bits:

| Mode | Faults | Detected |
|---|---|---|
| CFid | CFID | 24 of 24 |
| CFdst | CFDS triggered by a read (`P0` 0, 1, 4) | 36 of 36 |
| CFdst | CFDS triggered by a write that changes nothing (`P0` 2, 3) | 9 of 24; the paper's sequence is not made for these |

## Shared-controller (multi-memory)

`shared_engine.sv` runs one algorithm over `NUM_MEMORIES` separate memories, one after
another, as the generated shared-bus controller does ([Shared bus](https://ranaumarnadeem.github.io/autoMBIST/shared-bus.html)).

`+ALG` takes `MATSP`, `MARCHCM` or `MARCHSS`, and `+ALG_FILE=<file>` any other
algorithm. Each memory has its own fault list, `+FAULTS<M>=<file> +FAULT_INDEX<M>=<n>`.
The result line names the memory:

    RESULT DETECTED alg=MARCHCM_SHARED elem=2 op=0 addr=3 xor=00000100 mem=0
    RESULT ESCAPED  alg=MARCHCM_SHARED

From Python: `run_shared_campaign(shared, alg, faults)`. All memories have the same
address width, data width, words per row and initial value. From the shell:

    set_shared_memory <addr_width> <data_width> <num_memories>
    add_shared_fault TYPE VADDR VBIT MI [AADDR ABIT P0 P1]
    run shared_matsp        # or shared_marchcm, shared_marchss

`run_shared_campaign` and the shell take the three built-in names only. The tests check
that a fault in one memory is never reported for another.

## Semantics notes

**Initial value.** The memory starts as all ones (`+INIT` changes it). Starting from all
zeros, the first `w0` would find WDF0. Real memories power up with unknown values, so that
would overstate coverage.

**Order of effects.** A read fault looks at the cell's value before the read, and
changes the cell after the read value is formed. Stuck-at and CFST faults are applied
after every operation, so they win over other coupling on the same bit.

**Data backgrounds.** `+BACKGROUND=<hex mask>` writes and expects the mask for `w0`/`r0`
and its complement for `w1`/`r1`. `--backgrounds` in the shell runs an algorithm once per
word of `standard_backgrounds(data_width)`: all zeros, then one stripe per bit of the bit
index. A fault counts as detected if any run finds it.

**Measured before/after delta.** Backgrounds change only faults inside a word:

- CFST: all 112 state coupling faults of an 8-bit word are found. Any two bits differ in
  at least one background, which is the condition the DATE 1998 paper gives.
- CFID: `CFID 5 0 5 1 0 1` escapes `march_c` at `+INIT=0` with solid data and is found
  with backgrounds.
- Of the 14 coupling types placed inside a word (`gen_faults --intra-word`), `march_c`
  with backgrounds finds 9. It misses CFDS, CFDRD0, CFDRD1, CFWD0 and CFWD1.
- Faults between words, as in `faults.example.txt`, give the same result either way.

**`march-raw`.** The generator's `march-raw` is this project's own 14n test, not the
published March RAW, which is longer.

## Limits

- DRF, the word-oriented engine and the shared engine have one port only.
- `VPORT` has no effect.
- Two-cell dynamic faults and sequences longer than a write and a read are not modeled.
- The shared engine tests memories one after another; there is no controller of
  controllers.

## Using with OpenRAM

`openram_shim.sv` has the pins of an OpenRAM one-port macro (`clk0`, `csb0`, `web0`,
`wmask0`, `addr0`, `din0`, `dout0`) and turns the byte mask into the bit mask the model
uses. Set `DATA_WIDTH`, `ADDR_WIDTH` and `NUM_WMASKS` to the macro's. The same testbench can
then run on OpenRAM's model for a good memory and on the shim for faults.
`openram_shim_mp.sv` does the same for a macro with two read/write ports.
