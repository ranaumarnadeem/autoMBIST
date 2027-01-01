# Test access (JTAG and IJTAG)

`autombist add_jtag` inserts an IEEE 1149.1 TAP into the MBIST top that `generate`
wrote, in front of every controller's control and status ports, so each BIST is started
and read back through five JTAG pins. Behind the TAP are plain JTAG data registers or an
IEEE 1687 (IJTAG) network ([which one](#plain-jtag-or-ijtag)). Alongside the inserted
netlist it writes what a test flow needs to run the BISTs over JTAG: a BSDL, TCK-level
vectors, a self-checking testbench, a STIL pattern for a tester and an SVF file for a
JTAG cable, and for an IJTAG network also the ICL and a PDL procedure. After tape-out,
`autombist patterns` writes new patterns for the same chip.

The insertion itself is done by the [warptap](https://github.com/ranaumarnadeem/warptap)
package. The files that drive it, `jtag.yml` and `test.yml`, are described in
{doc}`spec-flow`; the options are in the {doc}`cli-reference` under
[`add_jtag`](cli-reference.md#add_jtag) and
[`patterns`](cli-reference.md#patterns). This page explains what is inserted
and what each output holds.

## Requirements

- warptap 0.0.9 or later. The Nix package (`nix run`) and the dev shell build the
  release `flake.lock` pins (0.0.9). An older warptap is refused with the version it
  needs; `autombist doctor` prints the installed one.
- Yosys and Icarus Verilog on `PATH`; warptap runs both. The Nix package and dev
  shell provide them.

## Quick start

From the starter project `autombist init` writes:

```bash
autombist init
autombist generate mbist.yml
autombist add_jtag out/jtag.yml
bash out/jtag/run_tb_jtag.sh sram_1rw.v
```

`add_jtag` prints what it inserted and wrote:

```text
Inserted a JTAG TAP (plain JTAG, no IJTAG network) into mbist_top:
  register mbist_sram_1rw: mbist_sram_1rw (instruction MBIST_SRAM_1RW, 0011)
  Netlist:     /home/you/project/out/jtag/mbist_top_test_access.v
  BSDL:        /home/you/project/out/jtag/mbist_top_test_access.bsd
  Vectors:     /home/you/project/out/jtag/mbist_top_run_mbist.vec
  STIL:        /home/you/project/out/jtag/mbist_top_run_mbist.stil
  SVF:         /home/you/project/out/jtag/mbist_top_run_mbist.svf
  Testbench:   /home/you/project/out/jtag/tb_mbist_top_jtag.sv
  Chip record: /home/you/project/out/jtag/chip.json
  Tests:       /home/you/project/out/test.yml
  ICL, PDL:    none (plain JTAG has no IJTAG network)
  IDCODE:      0x1A5A5003 (warptap placeholder: set idcode: in jtag.yml)
  TCK max:     10 MHz (assumed: set tck_max_freq_mhz: in jtag.yml)
  Test clock:  clk at 10 MHz in the STIL and SVF (assumed: give a period in clocks: in mbist.yml)

Simulate: bash /home/you/project/out/jtag/run_tb_jtag.sh <memory models .v>
After tape-out: edit test.yml, then run: autombist patterns /home/you/project/out/test.yml
```

The testbench takes the memories' simulation models as arguments, since the
inserted netlist holds the memories' blackbox stubs. It reads the result back
through TDO:

```text
MBIST RESULT: PASS -- read back through TDO: mbist_sram_1rw_bist_done = 1, mbist_sram_1rw_bist_fail = 0 (56 vectors)
```

## Plain JTAG or IJTAG

The `jtag.yml` that `generate` writes offers both, with plain JTAG switched on. To
change it, put the `#` in front of the other line:

```yaml
access: jtag                # plain JTAG: an instruction per data register, no SIBs, no ICL or PDL
# access: ijtag             # IJTAG: two levels of SIBs, with an ICL and PDL for IJTAG tools
```

| | `access: jtag` | `access: ijtag` |
|---|---|---|
| Behind the TAP | Up to 12 data registers, each with a JTAG instruction of its own ([Plain JTAG](#plain-jtag)) | One instruction and a network of SIBs ([The network](#the-network)) |
| Written | Netlist, BSDL, vectors, testbench, STIL | The same, and the ICL and PDL |
| Area | Smaller | A SIB per branch and per port |
| Length of a run | Shorter in most cases ([numbers](#size-and-speed)) | Shorter for many large controllers run one at a time |
| Choose it when | The patterns `add_jtag` and `patterns` write are all you need | An IJTAG tool has to work from the ICL and PDL |

Without an ICL and PDL, an IJTAG tool can't work out patterns for the controllers. The
STIL and the vectors run the same tests either way.

A `jtag.yml` that names no `access` gets the IJTAG network, and so does a `chip.json`
from before the choice existed. The choice is part of the chip: `patterns` follows
what `chip.json` recorded.

## The network

`jtag.yml`'s `network` lists the branches, and `generate` proposes one per
controller. With `access: jtag` a branch is a data register, or two
([Plain JTAG](#plain-jtag)). With `access: ijtag` each branch is one SIB at the top
of the network; inside it, every control and status port of its controllers
is one SIB with one TDR bit per port bit. While a branch's SIB is closed, its
controllers are off the scan path.

The ports are named as on the MBIST top, `<controller>_<port>`
(`mbist1_bist_start`), so two controllers never share a register.

To insert into your own design instead of the MBIST top, for example your chip
top or a synthesized netlist, give `top` and `sources` in `jtag.yml` (see
[`add_jtag`](cli-reference.md#add_jtag)). That top must have the MBIST top's
test pins, `clk`, `rst_n` and each clock from `clocks:` as ports, with the same
names. Give the memories' blackbox stubs
(`<memory>_bbox.v` in each controller's directory) as sources in place of their
models, so the inserted netlist keeps each memory a test boundary.

If you synthesize the MBIST top before `add_jtag`, define the macro `AUTOMBIST_JTAG` in
synthesis. Without it the netlist has no synchronizers on the JTAG controls
([Network hardening](#network-hardening)), and `add_jtag` can't add them.

## What is wrapped

Every control and status port of each controller's wrapper, in the wrapper's
own port order:

| Ports | Role | When |
|---|---|---|
| `test_mode`, `bist_start` | control | always |
| `bist_done`, `bist_fail` | status | always |
| repair pins (`row_repair_en`, `faulty_row_addr`, `col_repair_en`, `faulty_bit`) | control | `repair:` without `onchip_selfrepair` |
| `self_repair_start` / `self_repair_done`, `self_repair_fail`, `self_repair_busy` | control / status | `onchip_selfrepair` |
| `repair_load` / `repair_load_done` | control / status | `onchip_repair_persistence` |
| `fuse_row_repair_en`, `fuse_faulty_row_addr` | control | `onchip_repair_persistence` |
| `fuse_col_repair_en`, `fuse_faulty_bit` | control | persistence with `onchip_col_repair` |
| `repaired_row_en`, `repaired_row_addr` | status | `onchip_repair_output` |
| `repaired_col_en`, `repaired_bit` | status | `onchip_repair_output` with `onchip_col_repair` |
| `diag_valid`, `diag_addr`, `diag_overflow` | status | `onchip_diagnosis` |
| `first_fail_valid`, `first_fail_addr`, `first_fail_bitmask`, `first_fail_background` | status, read as one: `first_fail` | `first_fail` |
| `prog_en`, `prog_data`, `prog_background`, `prog_pause_cycles` / `bist_pausing` | control / status | `programmable:` |
| `field_start`, `field_stop`, `field_pattern` / `field_busy`, `field_done`, `field_fail`, `field_stopped` | control / status | `in_field:` |

Wide ports are wrapped at their full width, which comes from the controller's
`config.yml` snapshot (`num_spare_rows`, `num_diagnosis_entries`,
`addr_width`, the repair pin widths). See {doc}`redundancy` for what each port
does.

On a controller with several memories the repair-pin, fuse and diagnosis
ports exist once per memory as `<port>_<memory>` (for example
`mbist1_diag_overflow_bank0` on the MBIST top) and are wrapped in memory
order. See {doc}`shared-bus`.

`fail_valid`, `fail_addr` and `unrepairable` are never wrapped: they are internal
wires, not wrapper ports. `self_repair_fail` is the boundary view of
`unrepairable`. Under on-chip self-repair the remap signals (`row_repair_en`,
`faulty_row_addr`, `col_repair_en`, `faulty_bit`) are internal too; under
tester-driven repair they are boundary pins and are wrapped.

The memories' functional pins (`<memory>_addr`, ...) are not wrapped.

### The inserted module's ports

The inserted module keeps every original port and adds the five TAP pins:

| Port | Direction | Purpose |
|---|---|---|
| `tck` | input | test clock |
| `tms` | input | test mode select |
| `tdi` | input | test data in |
| `tdo` | output | test data out; driven only in Shift-IR and Shift-DR, high-impedance otherwise |
| `trst_n` | input | test reset, active low |

Control ports become JTAG-only. The TDR bit that replaces each one changes only
on an Update-DR with its register's instruction loaded, or its SIB selected, and
has no input from the original pin.
The original input pin stays declared, with no fan-out. Tie it off in the chip.

Status ports keep driving their output pins. The TAP observes them in
parallel, so reading them functionally is unchanged.

## Network hardening

Four properties are always on.

Status capture is synchronized to TCK
: The statuses come from the `clk` domain. Each status bit is captured through a
  two-flop TCK synchronizer (`bc1_shift_only_sync`), so Capture-DR never samples a
  bit mid-transition. A capture shows the status as it was two TCK edges earlier;
  `run_mbist` reads only after the run loop.
: The `first_fail` register is the exception. It holds still once the test is done, so its
  bits have no synchronizer, which would double its cost. Read it only when `bist_done` is 1.

The controls are synchronized to the controller's clock
: Each one-bit control (`test_mode`, `bist_start`, `self_repair_start` and the
  others) goes through two flops on its controller's clock in the MBIST top
  (`<name>_jtag_sync`), so JTAG can drive a chip whose clocks are running. A control
  wider than one bit, such as a program, goes straight: write it before the
  one-bit control that uses it, and leave it while the controller runs. This costs
  two flip-flops per control. The synchronizers are in `<name>.v` under
  `` `ifdef AUTOMBIST_JTAG ``, which `add_jtag` defines; without JTAG the
  pins are plain wires.
: TRST therefore takes a controller out of test mode on its clock's second
  edge. If that clock is stopped, use the chip reset, which needs no clock with
  `reset: async`.

A chip reset clears the controls
: Every control TDR (`instrument_write_clr`) clears on the top's `rst_n` as
  well as on TRST, through one `tck_reset_sync` that releases two TCK edges after
  the reset. A chip reset on a board that never pulses TRST leaves test mode and
  drops `bist_start`.

EXTEST can't reach the controls
: Each plain JTAG register has an instruction of its own. An IJTAG network, with the
  default `access_instruction: ijtag-access`, sits behind warptap's `IJTAG_ACCESS`
  (`IR 4'b1100`). EXTEST, SAMPLE and PRELOAD select BYPASS in both, so a board-level
  boundary-scan EXTEST cannot write `test_mode` or `bist_start`.

### `IJTAG_ACCESS` or EXTEST

With `access: ijtag`, the network can sit behind either:

| `access_instruction` | Instruction | Opcode | Effect |
|---|---|---|---|
| `ijtag-access` (default) | `IJTAG_ACCESS` | `1100` | Only this instruction reaches the network. EXTEST, SAMPLE and PRELOAD select BYPASS. |
| `extest` | `EXTEST` | `0000` | The network sits behind EXTEST. A board-level EXTEST also reaches it and can write `test_mode` and `bist_start`. |

Use `extest` only for a flow that requires the network behind EXTEST. The PDL,
vectors, STIL, BSDL and ICL `AccessLink` all name the chosen instruction, and
`chip.json` records it, so `patterns` keeps it. The synchronizers and the
chip-reset clear stay on with either choice.

## Plain JTAG

`access: jtag` in `jtag.yml` leaves the IJTAG network out:

```yaml
build: build.json
access: jtag      # an instruction per data register, no SIBs
idcode: off       # no IDCODE register (either access)
```

Each data register then sits straight between TDI and TDO behind a JTAG
instruction of its own, named after the register in capitals. The TAP has 12
instructions free, at opcodes `0011` to `1110`, and `add_jtag` shares them out:

| Register | Holds | Used |
|---|---|---|
| `<branch>` | The branch's one-bit controls and results: `test_mode`, `bist_start`, `bist_done`, `bist_fail`, and those of programs, self-repair, repair loading and the in-field test | Up to 12 registers in all |
| `<branch>_data` | Everything else: programs, repair values, the diagnosis log, the first failure, the in-field pattern | For a branch that has any |
| `mbist_control` | The one-bit controls and results of every branch | Instead of the `<branch>` registers when there would be more than 12 registers |
| `mbist_data1` to `mbist_data11` | The data of neighbouring branches | Instead of the `<branch>_data` registers when more than 11 branches have data |

So the number of branches has no limit. `add_jtag` prints each register with its
controllers and its instruction. A branch can't have the name of one of these registers.

A scan shifts a whole register and writes all of its control bits, so the vectors
shift each control bit's last value back in, reads included. A run needs the data
registers only to load a program. It scans each register once for a whole schedule
group: every `test_mode`, then every `bist_start`, then every result. The
controllers of a group therefore start on the same TCK edge. If that draws too much
current, use more schedule groups in `test.yml`.

A fault in the chain of `mbist_control` blocks every controller. To keep a register
per branch, put several controllers in one branch: 12 branches without data, or 6
with data, still get their own.

EXTEST, SAMPLE and PRELOAD select BYPASS, as with `IJTAG_ACCESS`. The status
synchronizers and the chip-reset clear are the same as in the IJTAG network.
`access_instruction` does not apply. `idcode: off` leaves the IDCODE register
out: the TAP resets to BYPASS and the BSDL declares no IDCODE. It works with either
access.

`add_jtag` writes no ICL or PDL with `access: jtag`: IEEE 1687 reaches
instruments through one network instruction, not one per register. It writes
the netlist, the BSDL (each instruction with its register and length), the
vectors, the JTAG testbench, the STIL and `chip.json`, and `patterns` works the
same way. autoMBIST 0.9.3 and earlier made one register per branch, with the data in
it. `patterns` still makes patterns for those chips.

### Size and speed

One memory on a fixed March C controller (4-bit address, 8-bit data), in Yosys
`synth` cells for the whole design:

| | Cells | Flip-flops |
|---|---|---|
| No JTAG | 206 | 20 |
| IJTAG with IDCODE | 483 | 92 |
| IJTAG, `idcode: off` | 397 | 58 |
| `access: jtag` with IDCODE | 439 | 83 |
| `access: jtag`, `idcode: off` | 359 | 51 |

Eight such memories, each on a programmable controller that holds March SS. The runs
are in TCK cycles, without the BIST itself:

| | IJTAG | `access: jtag` |
|---|---|---|
| Built-in tests, all together | 3,088 | 275 |
| Built-in tests, one controller at a time | 2,384 | 2,130 |
| March SS loaded, all together | 7,184 | 1,477 |
| March SS loaded, one controller at a time | 6,128 | 4,144 |
| Cells | 14,762 | 14,018 |
| Flip-flops | 2,600 | 2,441 |

With many controllers run one at a time, IJTAG becomes the faster one: a closed branch
adds one bit to a scan, where `mbist_control` always holds every controller's bits.

## Outputs

`add_jtag` writes every file, by default to `jtag/` next to `build.json`:

| File | Contents |
|---|---|
| `<top>_test_access.v` | the inserted, synthesizable Verilog |
| `<top>_test_access.icl` | with `access: ijtag`: IEEE 1687 ICL of the network, with an `AccessLink` naming the TAP instruction that selects it |
| `<top>_test_access.bsd` | BSDL of the TAP: pins, instruction length, opcodes, IDCODE, TCK limit |
| `<top>_run_mbist.pdl` | with `access: ijtag`: the `run_mbist` IEEE 1687 PDL procedure |
| `<top>_run_mbist.vec` | the run procedure as TCK-level vectors with expected TDO |
| `tb_<top>_jtag.sv`, `run_tb_jtag.sh` | a self-checking testbench that plays the vectors; it compiles into `build/` |
| `<top>_run_mbist.stil` | the same pattern as IEEE 1450 STIL, for a tester |
| `<top>_run_mbist.svf` | the same run as SVF, for a [JTAG cable](#svf-run-it-on-a-board) |
| `<top>_test_access.sdc` | when `mbist.yml` gives each clock a period: the clocks and TCK as [timing constraints](spec-flow.md#timing-constraints) |
| `chip.json` | the record of what was built: the SHA-256 of the netlist, ICL and BSDL, the TAP, each controller and its size ([reports](reports.md#chipjson)) |

It also writes `test.yml` next to `build.json`, unless one exists: each
controller's test and schedule group, for `patterns`.

`patterns test.yml` writes the PDL, vectors, testbench, `run_tb_jtag.sh`, STIL and
SVF again, by default to `patterns/<test file name>/` next to `test.yml`, with
a copy of the netlist for the testbench. It first rebuilds the network from the
saved build and stops if the netlist, ICL or BSDL differ from what `chip.json`
recorded. The hardware never changes. See {doc}`spec-flow`.

When a programmable controller loads a test, a `background` or `pause_cycles` on a chip
with an APB block, it also writes the C header `<name>_programs.h` for the CPU
({doc}`apb-access`). Otherwise it deletes one left by an earlier run.

### ICL and BSDL

With `access: ijtag` the two files refer to each other. The ICL's `AccessLink`

```text
AccessLink warptap_tap Of STD_1149_1_2001 {
    BSDLEntity mbist_top;
    IJTAG_ACCESS { ScanInterface {
        warptap_sib_mbist_sram_1rw.client;
    } }
}
```

binds the network to the TAP, names the instruction that selects it and lists
every top-level SIB (one per branch), TDI side first. The top module around it
declares no TAP ports. The BSDL declares that instruction, the TAP pins and
scan attributes, the instruction length, the opcodes, the capture pattern and
the IDCODE, and maps EXTEST, SAMPLE and PRELOAD to BYPASS, so that a
retargeting tool can find the instruction to load in the files themselves (not
yet checked against a commercial tool; see [Limits](#limits)).

The BSDL also names the register `IJTAG_ACCESS` selects, `IJTAG_NETWORK`, because a
board tool may drop an instruction that has none, as UrJTAG does. A BSDL register has
one length, and the network grows when a SIB opens. The file gives the length after a
reset, all SIBs closed: one bit per branch. What a scan shifts in can open a SIB, so
use the ICL and PDL, the vectors or the STIL to reach the controllers.

A chip made before 0.9.5 has a BSDL without this register. `patterns` still accepts it
and compares it with the file it was made with.

### The `run_mbist` procedure

With either access a run takes the same steps, which `access: ijtag` also writes as
PDL. The procedure enters test mode, starts the BIST and holds the start, runs the
functional clock `clk` for the BIST's length, reads `bist_done = 1` and
`bist_fail = 0`, and returns the controller to idle:

```text
iProcsForModule mbist_top

iProc run_mbist {} {
    iWrite warptap_instr_mbist_sram_1rw_test_mode.DR 0b1
    iApply
    iWrite warptap_instr_mbist_sram_1rw_bist_start.DR 0b1
    iApply
    iRunLoop 32020 -sck clk
    iRead warptap_instr_mbist_sram_1rw_bist_done.DR 0b1
    iApply
    iRead warptap_instr_mbist_sram_1rw_bist_fail.DR 0b0
    iApply
    iWrite warptap_instr_mbist_sram_1rw_bist_start.DR 0b0
    iApply
    iWrite warptap_instr_mbist_sram_1rw_test_mode.DR 0b0
    iApply
}
```

The run loop length is autoMBIST's bound on the BIST length for the
controller's test and size, plus a margin.

With several controllers, the procedure runs `test.yml`'s schedule groups in
order: it starts every controller of a group, a few TCK cycles apart, runs
the clock for the longest of them (each clock in turn, when they are on
several), reads each one's result, then moves to the
next group. `add_jtag` runs every controller in one group with its built-in
test.

The header names the ICL and BSDL. A tester that plays the PDL without a
retargeting tool loads the network instruction itself, as the header says.

For a programmable controller whose `test.yml` entry names another test, a
`background` or a `pause_cycles`, `patterns` adds a load before test mode: it
writes `prog_data`, `prog_background` and `prog_pause_cycles`, each with its
own `iApply`, then sets `prog_en`. It clears `prog_en` after the controller
returns to idle, and sizes the run loop for the loaded program. Each write has an
`iApply` of its own because warptap's PDL interpreter scans only the instrument the
last `iTarget` named. See {doc}`programmable`.

### Vectors and testbench

`<top>_run_mbist.vec` is the procedure retargeted through warptap's PDL
interpreter over the inserted network, from the same steps the PDL is rendered
from. With `access: jtag` the same steps become scans of the data registers. Each
line is either one TCK cycle, `0 tms tdi tdo read` (TDO is checked when `read` is
nonzero), or a run of the functional clock with TCK stopped in
Run-Test/Idle, `1 n k 0 0`: `n` cycles of clock `k`. `k` is 0 for the first clock,
`clk` in a spec without `clocks:`; the testbench's header lists them.

`run_tb_jtag.sh` plays the vectors against the inserted netlist and checks the
result only at TDO, as a tester would. The JTAG-only control pins are tied
off. Pass every memory's simulation model as arguments:

```bash
bash out/jtag/run_tb_jtag.sh macros/sky130_sram_32b256w.v macros/rf_2p.v
```

A failing read names itself, for example `FAIL -- TDO did not read back
bist_fail = 0` for a defective memory, or `bist_done = 1` for a run loop shorter
than the BIST.

### STIL

`<top>_run_mbist.stil` is written through warptap's `to_stil`, from the same
operations as the vectors, behind a reset lead-in:

1. `trst_n` and `rst_n` are held low while TCK clocks five times with TMS high
   and `clk` pulses twice, so the TAP, the network and the MBIST controllers
   reset even where the reset pin starts low. Every clock other than `clk` pulses
   three times here, and three more after the release, for its reset synchronizer.
2. Both resets are released and TCK takes the TAP to Run-Test/Idle.
3. The network instruction is loaded and the `run_mbist` writes, run loops and
   reads follow, with TDO compared on the read bits.

Every pin of the inserted top is declared, one STIL signal per bus bit
(`"ram0_addr[0]"`). Inputs are held at the values the JTAG testbench ties them to
(resets and functional chip selects high, the rest low). Outputs other than TDO
are declared `Out` and not compared. Each run loop is one `Loop N` statement.

In each TCK cycle TMS and TDI change at 0, TDO is strobed at a quarter period,
and TCK rises at half and falls at three quarters; `clk` has the same shape in
its own period.

| Period | Set by (`jtag.yml`) | Default |
|---|---|---|
| TCK | 1 / `tck_max_freq_mhz` | 100 ns (10 MHz) |
| `clk` | `clk_period_ns`, else `clocks:` in `mbist.yml` | 100 ns |
| another clock | `clocks:` in `mbist.yml` | none, it must be given |

Both defaults are assumptions. The STIL's TCK period is derived from the
BSDL's TCK limit, so the two cannot disagree.

### SVF: run it on a board

`<top>_run_mbist.svf` is the same run in the Serial Vector Format, which JTAG players
such as [OpenOCD](https://openocd.org) and UrJTAG send through a USB cable. With it you
can test the memories of a chip, or of an FPGA prototype, without a tester.

On the board, before you play it:

- Every clock runs, at the period from `clocks:` or faster. An SVF can't start a clock:
  it waits in seconds, twice as long as the test takes.
- `rst_n` and `trst_n` are high. Many boards pull TRST low, which keeps the TAP in reset.
- `apb_presetn`, `post_en` and `store_en` are low, where the design has them, and nothing
  else uses the memories.

The file's header lists these with your values. With OpenOCD, put your cable's file from
OpenOCD's `interface/` directory after `-f`, and your IDCODE after `-expected-id`:

```bash
openocd -f interface/ftdi/digilent_jtag_hs3.cfg \
  -c "transport select jtag; adapter speed 1000" \
  -c "jtag newtap chip tap -irlen 4 -expected-id 0x1a5a5003" \
  -c "init; svf -quiet out/jtag/mbist_top_run_mbist.svf; shutdown"
```

`adapter speed` is TCK in kHz; keep it below `tck_max_freq_mhz`. OpenOCD exits with 0 when
every check passed. It stops at the first one that fails, and gives its line:

```text
Error: tdo check error at line 39
Error:     READ = 0xf
Error:     WANT = 0x0
Error:     MASK = 0x1
```

The comment above that line in the file names the check:

```text
! mbist_sram_1rw_bist_fail = 0
SDR 4 TDI (C) TDO (0) MASK (1);
```

| The check that failed | What it means |
|---|---|
| `<controller>_bist_fail = 0` | that controller found a bad memory |
| `<controller>_first_fail = 0` | the same, and the value read [says where](#where-a-memory-failed) |
| `<controller>_bist_done = 1` | the test had not finished: a clock is stopped, or slower than the header says |
| `<controller>_bist_done = 0` | the controller did not return to idle before the test: its clock is stopped |
| `IDCODE` | another chip answers, or `idcode` in `jtag.yml` is not this chip's |
| an `SIR` line, without a comment | the JTAG connection: the two bits every TAP returns are wrong |

A run that stops leaves the chip in test mode. Play the file again or reset the chip. The
file first clears what an earlier run may have left, so it needs no TRST for that.

Other devices in the same scan chain need a `jtag newtap` line each, and `svf -tap chip.tap`
instead of `svf`. In UrJTAG, set the cable's speed first (`frequency 1000000`), because it
makes the wait out of TCK cycles, then use `svf <file> stop`.

### Where a memory failed

With `first_fail: true` on a controller in `mbist.yml`
([The first failure](configuring.md#the-first-failure)), the run reads that register after
`bist_done` and before `bist_fail`. A bad memory then stops OpenOCD there, and the value it
prints holds the memory, the address and the wrong bits:

```text
Error: tdo check error at line 55
Error:     READ = 0x1067
Error:     WANT = 0x0000
Error:     MASK = 0x3fff
```

Give the line and the value to `first-fail`:

```bash
autombist first-fail out/jtag/mbist_top_run_mbist.svf --line 55 --read 0x1067
```

```text
cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)
```

It finds the layout in the comment above the check, which you can also read yourself:

```text
! cpu_first_fail: bit 0 ram0 failed, bits 5:1 address, bits 13:6 wrong data bits
! cpu_first_fail = 0
```

OpenOCD stops at the first bad controller. With `svf -ignore_error` in place of `svf` it goes on
and prints every failed check, and then exits with 0 for a bad chip too.

The STIL, the vectors and the PDL read the register at the same place. Their expected value
is 0, and a tester's log of the bits that differ gives the value. In the ICL it is one
register, and the comment in its module says which pin each bit is.

## IDCODE and TCK limit

Two values the RTL cannot supply are set in `jtag.yml`:

| Key | Default | Used in |
|---|---|---|
| `idcode` | warptap's placeholder `0x1A5A5003`; `off` for none | the inserted TAP, the BSDL, `chip.json` |
| `tck_max_freq_mhz` | 10 | the BSDL's TCK limit, the STIL's TCK period, the SVF's header, `chip.json` |

The placeholder IDCODE is not a registered manufacturer ID; ship your own. An
IDCODE must be 32 bits with bit 0 set (IEEE 1149.1); anything else is refused.
`tck_max_freq_mhz` must be a number above 0. Set it to the limit your
implementation meets.

## How the outputs are checked

The test suite checks the outputs against each other and against independent
tools:

- The BSDL's opcode, the instruction length and the IR load in the vectors agree,
  for both `access_instruction` choices.
- UrJTAG's BSDL parser, independent of warptap, accepts the BSDL and reads its
  instruction length, opcodes, IDCODE and registers as autoMBIST states them,
  and refuses a damaged copy. The dev shell has UrJTAG on Linux only, so these
  tests skip on macOS.
- The inserted RTL has the length the BSDL gives `IJTAG_NETWORK`: after a reset, what
  goes into TDI comes out of TDO that many bits later.
- The STIL is replayed against the inserted RTL in Icarus by a reader
  independent of warptap: it passes on a good memory, a two-port memory,
  `read_latency: 0`, a self-repair network and a shared controller. Its
  compares equal the vectors' compares, bit for bit. A stuck bit fails exactly
  the `bist_fail` compare, and a short run loop fails the `bist_done` compare.
- OpenOCD plays the SVF into the inserted RTL in simulation, with the clocks running in
  real time: it passes on good memories, also twice in a row and after a run that was
  interrupted. A stuck bit stops it at that controller's `bist_fail`, a clock 20 times too
  slow or stopped at `bist_done`, and a dead TDO line at the first check. These tests skip
  on macOS.
- Semi-ATE-STIL 0.3.2, an independent IEEE 1450 parser pinned in the dev shell,
  accepts the STIL.
- The hardening is replayed on the inserted RTL: a chip reset after
  `bist_start = 1` leaves `bist_done` at 0, and EXTEST scans that write
  `test_mode = 1` and `bist_start = 1` leave the network in reset. The
  synchronizers are checked structurally; RTL simulation cannot show metastability.
- The JTAG testbench keeps the functional clocks running while TCK shifts. The
  runs pass with clocks faster and slower than TCK.

## Limits

- The BSDL describes the TAP only. It has no `BOUNDARY_LENGTH` or
  `BOUNDARY_REGISTER`, and a boundary-scan tool that requires one rejects it.
- The BSDL gives the IJTAG network's length after a reset only. It can't describe the
  network with SIBs open; the ICL does.
- With `access_instruction: extest`, UrJTAG maps EXTEST, SAMPLE and PRELOAD to a
  boundary register the file does not declare.
- The ICL `AccessLink` has not been checked against a retargeting tool: no tool
  available elaborates one.
- The STIL has not been run on a tester. The replay simulates what a tester
  would apply.
- The SVF has not been played through a USB cable or into silicon. UrJTAG was not run with
  it either: its source accepts every command in it, but it can't connect to a simulation.
- `first_fail` keeps one failure per controller, and doesn't say which step of the test
  found it.
- The IDCODE and the TCK limit are placeholders until you set them.
- An IJTAG network has one level of branches.
- With `access: jtag` there are 12 data registers at most, so past 12 the branches
  share them ([Plain JTAG](#plain-jtag)).
