# Test access (JTAG and IJTAG)

`autombist wrap-test-access` puts an IEEE 1149.1 TAP and an IEEE 1687 (IJTAG)
network in front of a generated wrapper's control and status ports, so the BIST
is started and read back through five JTAG pins. Alongside the wrapped netlist it
writes what a test flow needs to run the BIST over JTAG: the ICL, a BSDL, a PDL
procedure, TCK-level vectors, a self-checking testbench and, on request, a STIL
pattern.

The insertion itself is done by the [warptap](https://github.com/ranaumarnadeem/warptap)
package. Every option is listed in the {doc}`cli-reference` under
[`wrap-test-access`](cli-reference.md#wrap-test-access); this page explains what
they do.

## Requirements

- warptap 0.0.7 or later. The Nix package (`nix run`) and the dev shell build the
  release `flake.lock` pins. An older warptap is refused with the version it
  needs; `autombist doctor` prints the installed one.
- Yosys and Icarus Verilog on `PATH`; warptap runs both. The Nix package and dev
  shell provide them.

`autombist doctor` reports whether warptap is installed, its version, and whether
it is new enough for `--emit-stil`.

## Quick start

Generate with a manifest, then wrap from that output directory:

```bash
autombist init
autombist generate --config config.yml --emit-manifest
autombist wrap-test-access --manifest out/sram_1rw --emit-icl --emit-stil
bash out/sram_1rw/test-access/run_tb_jtag.sh
```

The command prints what it wrapped and wrote:

```text
Wrapped 4 control/status port(s) with a JTAG/IJTAG test-access network:
  chain[0] test_mode (control, width=1)
  chain[1] bist_start (control, width=1)
  chain[2] bist_done (status, width=1)
  chain[3] bist_fail (status, width=1)
Inserted Verilog: out/sram_1rw/test-access/sram_1rw_mbist_test_access.v
Status reads:     through a two-flop TCK synchronizer per bit (they come from clk)
Control writes:   cleared by rst_n as well as TRST, so a chip reset leaves test mode
Network access:   IJTAG_ACCESS (IR 1100); EXTEST, SAMPLE and PRELOAD select BYPASS, so a board-level EXTEST does not reach it
TAP IDCODE:       0x1A5A5003 (warptap placeholder -- --idcode sets your own)
ICL:              out/sram_1rw/test-access/sram_1rw_mbist_test_access.icl
BSDL:             out/sram_1rw/test-access/sram_1rw_mbist_test_access.bsd (TAP only; TCK max 10 MHz -- assumed, set --tck-max-freq-mhz)
PDL (run_mbist):  out/sram_1rw/test-access/sram_1rw_mbist_run_mbist.pdl
JTAG vectors:     out/sram_1rw/test-access/sram_1rw_mbist_run_mbist.vec
JTAG testbench:   out/sram_1rw/test-access/tb_sram_1rw_mbist_jtag.sv (run: bash out/sram_1rw/test-access/run_tb_jtag.sh [memory model .v])
STIL (run_mbist): out/sram_1rw/test-access/sram_1rw_mbist_run_mbist.stil (TCK 100 ns, clk 100 ns -- assumed, set --tck-max-freq-mhz / --stil-clk-period-ns)
Updated manifest:  out/sram_1rw/manifest.json (10 JTAG/IJTAG instances, memory blackboxed)
```

and the testbench reads the result back through TDO:

```text
MBIST RESULT: PASS -- read back through TDO: bist_done = 1, bist_fail = 0 (130 vectors)
```

## Choosing the inputs

There are two ways to tell the command what to wrap.

`--manifest DIR` (recommended)
: `DIR` is a `generate --emit-manifest` output directory. It supplies the sources
  (wrapper and instrument RTL, with the memory's `<memory_name>_bbox.v` stub in
  place of a model, so the wrapped netlist keeps the memory a test boundary), the
  top module, the `config.yml` snapshot and the output directory
  (`DIR/test-access`). It also records the wrapped netlist in `manifest.json`.

`--source` / `--top`
: List every file the design needs, one `--source` per file, and name the top.
  Add `--config` with the `config.yml` snapshot `generate` wrote, so the wide
  ports are wrapped and the BIST length is known:

  ```bash
  autombist wrap-test-access \
      --source out/sram_1rw/sram_1rw_mbist.v \
      --source out/sram_1rw/march_c/march_c_algo.sv \
      --source out/sram_1rw/march_c/march_c_fsm.sv \
      --source out/sram_1rw/march_c/march_c_top.sv \
      --source out/sram_1rw/sram_1rw_bbox.v \
      --top sram_1rw_mbist --config out/sram_1rw/config.yml --emit-icl
  ```

  `--top` must match the snapshot's `wrapper_module_name`. Output goes to
  `out/test-access` unless `--out` says otherwise.

Without `--config` or `--manifest`, the flags `--onchip-selfrepair`,
`--onchip-repair-persistence` and `--onchip-diagnosis` say which 1-bit ports the
wrapper has, and the wide ports are not wrapped. They are refused together with
`--config`, which derives the same facts from the snapshot.

## What is wrapped

Every control and status port a generated wrapper exposes, in the wrapper's own
port order, becomes one SIB with one TDR bit per port bit:

| Ports | Role | When |
|---|---|---|
| `test_mode`, `bist_start` | control | always |
| `bist_done`, `bist_fail` | status | always |
| `repair_ports:` pins (`row_repair_en`, `faulty_row_addr`, ...) | control for inputs, status for outputs | tester-driven repair, with `--config` |
| `self_repair_start` / `self_repair_done`, `self_repair_fail`, `self_repair_busy` | control / status | `redundancy.onchip_selfrepair` |
| `repair_load` / `repair_load_done` | control / status | `redundancy.onchip_repair_persistence` |
| `fuse_row_repair_en`, `fuse_faulty_row_addr` | control | persistence, with `--config` |
| `fuse_col_repair_en`, `fuse_faulty_bit` | control | persistence with `onchip_col_repair`, with `--config` |
| `diag_valid`, `diag_addr` | status | `redundancy.onchip_diagnosis`, with `--config` |
| `diag_overflow` | status | `redundancy.onchip_diagnosis` |
| `prog_en`, `prog_data`, `prog_background`, `prog_pause_cycles` / `bist_pausing` | control / status | `programmable:`, with `--config` |

Wide ports are wrapped at their full width, which comes from the snapshot
(`num_spare_rows`, `num_diagnosis_entries`, `addr_width`, the `repair_ports`
widths). See {doc}`redundancy` for what each port does.

Under `topology: shared-bus` the repair-pin, fuse and diagnosis ports exist once
per memory as `<port>_<memory>` (for example `diag_overflow_mem_bank0`) and are
wrapped in memory order. Give a shared-bus design `--config` or `--manifest`; the
three flags alone describe a single-memory wrapper's unsuffixed ports. See
{doc}`shared-bus`.

`fail_valid`, `fail_addr` and `unrepairable` are never wrapped: they are internal
wires, not wrapper ports. `self_repair_fail` is the boundary view of
`unrepairable`. Under on-chip self-repair the remap signals (`row_repair_en`,
`faulty_row_addr`, `col_repair_en`, `faulty_bit`) are internal too; under
tester-driven `repair_ports:` they are boundary pins and are wrapped.

### The wrapped module's ports

The wrapped module keeps every original port and adds the five TAP pins:

| Port | Direction | Purpose |
|---|---|---|
| `tck` | input | test clock |
| `tms` | input | test mode select |
| `tdi` | input | test data in |
| `tdo` | output | test data out; driven only in Shift-IR and Shift-DR, high-impedance otherwise |
| `trst_n` | input | test reset, active low |

Control ports become JTAG-only. The TDR bit that replaces each one changes only
on an Update-DR with its SIB selected, and has no input from the original pin.
The original input pin stays declared, with no fan-out. Tie it off in the chip.

Status ports keep driving their output pins. The network observes them in
parallel, so reading them functionally is unchanged.

## Network hardening

Three properties are on by default.

Status capture is synchronized to TCK
: The statuses come from the `clk` domain. Each status bit is captured through a
  two-flop TCK synchronizer (`bc1_shift_only_sync`), so Capture-DR never samples a
  bit mid-transition. A capture shows the status as it was two TCK edges earlier;
  `run_mbist` reads only after the run loop. The manifest records this as
  `capture_sync: true` on each status instrument.

A chip reset clears the controls
: Every control TDR (`instrument_write_clr`) clears on the wrapper's `rst_n` as
  well as on TRST, through one `tck_reset_sync` that releases two TCK edges after
  the reset. A chip reset on a board that never pulses TRST leaves test mode and
  drops `bist_start`. The manifest records it as `chip_reset: {port: rst_n,
  active: low}`.

The network has its own instruction
: With the default `--access-instruction ijtag-access`, the network sits behind
  warptap's `IJTAG_ACCESS` (`IR 4'b1100`), and EXTEST, SAMPLE and PRELOAD select
  BYPASS. A board-level boundary-scan EXTEST cannot write `test_mode` or
  `bist_start`.

### `IJTAG_ACCESS` or EXTEST

| `--access-instruction` | Instruction | Opcode | Effect |
|---|---|---|---|
| `ijtag-access` (default) | `IJTAG_ACCESS` | `1100` | Only this instruction reaches the network. EXTEST, SAMPLE and PRELOAD select BYPASS. |
| `extest` | `EXTEST` | `0000` | The network sits behind EXTEST. A board-level EXTEST also reaches it and can write `test_mode` and `bist_start`. |

Use `extest` only for a flow that requires the network behind EXTEST. The PDL,
vectors, STIL, BSDL, ICL `AccessLink` and manifest all name the chosen
instruction, so regenerate them together with the netlist. The synchronizer and
the chip-reset clear stay on with either choice.

## Outputs

All files go to the output directory (`DIR/test-access` with `--manifest`).

| File | When | Contents |
|---|---|---|
| `<top>_test_access.v` | always | the wrapped, synthesizable Verilog |
| `<top>_test_access.icl` | `--emit-icl` | IEEE 1687 ICL of the network, with an `AccessLink` naming the TAP instruction that selects it |
| `<top>_test_access.bsd` | `--emit-icl` | BSDL of the TAP: pins, instruction length, opcodes, IDCODE, TCK limit |
| `<top>_run_mbist.pdl` | BIST length known | the `run_mbist` IEEE 1687 PDL procedure |
| `<top>_run_mbist.vec` | BIST length known | that procedure retargeted to TCK-level vectors with expected TDO |
| `tb_<top>_jtag.sv`, `run_tb_jtag.sh` | BIST length known | a self-checking testbench that plays the vectors |
| `<top>_run_mbist.stil` | `--emit-stil` | the same pattern as IEEE 1450 STIL |

The BIST length is known when `--config` or `--manifest` is given and the
config's algorithm has a known run length, or when `--bist-cycles` is given.
Otherwise the PDL, vectors and testbench are skipped and the command says so.
`--emit-stil` is refused without a known length.

### ICL and BSDL

`--emit-icl` writes two files that refer to each other. The ICL's `AccessLink`

```text
AccessLink warptap_tap Of STD_1149_1_2001 {
    BSDLEntity sram_1rw_mbist;
    IJTAG_ACCESS { ScanInterface {
        warptap_sib_test_mode.client;
        warptap_sib_bist_start.client;
        warptap_sib_bist_done.client;
        warptap_sib_bist_fail.client;
    } }
}
```

binds the network to the TAP, names the instruction that selects it and lists
every top-level SIB, TDI side first. The top module around it declares no TAP
ports. The BSDL
declares that instruction, the TAP pins and scan attributes, the instruction
length, the opcodes, the capture pattern and the IDCODE, and maps EXTEST, SAMPLE
and PRELOAD to BYPASS, so that a retargeting tool can find the instruction to
load in the files themselves (not yet checked against a commercial tool; see
[Limits](#limits)).

### The `run_mbist` procedure

The PDL enters test mode, starts the BIST and holds the start, runs the
functional clock `clk` for the BIST's length, reads `bist_done = 1` and
`bist_fail = 0`, and returns the controller to idle:

```text
iProcsForModule sram_1rw_mbist

iProc run_mbist {} {
    iWrite warptap_instr_test_mode.DR 0b1
    iApply
    iWrite warptap_instr_bist_start.DR 0b1
    iApply
    iRunLoop 32020 -sck clk
    iRead warptap_instr_bist_done.DR 0b1
    iApply
    iRead warptap_instr_bist_fail.DR 0b0
    iApply
    iWrite warptap_instr_bist_start.DR 0b0
    iApply
    iWrite warptap_instr_test_mode.DR 0b0
    iApply
}
```

The run loop length is autoMBIST's bound on the BIST length for the config's
algorithm and size, plus a margin; the file's header states the exact figure.
`--bist-cycles N` replaces it. A value shorter than the BIST's known length is
accepted with a warning: the pattern then reads `bist_done` too early and fails
on a good memory.

The header also names the ICL and BSDL. A tester that plays the PDL without a
retargeting tool loads the network instruction itself, as the header says.

On a programmable wrapper, `--program` adds a load before test mode: it writes
`prog_data`, `prog_background` and `prog_pause_cycles`, each with its own
`iApply`, then sets `prog_en`. It clears `prog_en` after the controller returns
to idle, and sizes the run loop for the loaded program. warptap's PDL
interpreter (0.0.7 and 0.0.8) only scans the instrument last named by `iTarget`
in an `iApply`, and writes queued to other instruments are lost. So every write
is applied on its own. See {doc}`programmable`.

### Vectors and testbench

`<top>_run_mbist.vec` is the procedure retargeted through warptap's PDL
interpreter over the inserted network, from the same steps the PDL is rendered
from. Each line is either one TCK cycle, `0 tms tdi tdo read` (TDO is checked when
`read` is nonzero), or a run of the functional clock with TCK stopped in
Run-Test/Idle, `1 n 0 0 0`.

`run_tb_jtag.sh` plays the vectors against the wrapped netlist and checks the
result only at TDO, as a tester would. The JTAG-only control pins are tied off.
It needs a memory model:

- with `--manifest`, it uses the generated `tb/<memory_name>_model.v` next to the
  output directory, so it runs with no arguments;
- otherwise pass the model as its argument: `bash run_tb_jtag.sh path/to/sram_1rw.v`.
  The argument is optional when the wrapped sources already include a model.

A failing read names itself, for example `FAIL -- TDO did not read back
bist_fail = 0` for a defective memory, or `bist_done = 1` for a run loop shorter
than the BIST.

SVF and STAPL are not emitted: neither can express the functional-clock run loop.

### STIL

`--emit-stil` writes `<top>_run_mbist.stil` through warptap's `to_stil`, from the
same operations as the vectors, behind a reset lead-in:

1. `trst_n` and `rst_n` are held low while TCK clocks five times with TMS high
   and `clk` pulses twice, so the TAP, the network and the MBIST controller reset
   even where the reset pin starts low.
2. Both resets are released and TCK takes the TAP to Run-Test/Idle.
3. The network instruction is loaded and the `run_mbist` writes, run loop and
   reads follow, with TDO compared on the two read bits.

Every pin of the wrapped top is declared, one STIL signal per bus bit
(`"func_addr[0]"`). Inputs are held at the values the JTAG testbench ties them to
(resets and functional chip selects high, the rest low). Outputs other than TDO
are declared `Out` and not compared. The run loop is one `Loop N` statement.

In each TCK cycle TMS and TDI change at 0, TDO is strobed at a quarter period,
and TCK rises at half and falls at three quarters; `clk` has the same shape in
its own period.

| Period | Set by | Default |
|---|---|---|
| TCK | 1 / `--tck-max-freq-mhz` | 100 ns (10 MHz) |
| `clk` | `--stil-clk-period-ns` | 100 ns |

Both defaults are assumptions, and the command says so when it applies them. The
STIL's TCK period is derived from the BSDL's TCK limit, so the two cannot
disagree.

## IDCODE and TCK limit

Two values the RTL cannot supply are set by option and always printed:

| Option | Default | Used in |
|---|---|---|
| `--idcode 0x...` | warptap's placeholder `0x1A5A5003` | the inserted TAP, the BSDL, the manifest |
| `--tck-max-freq-mhz F` | 10 MHz | the BSDL's TCK limit, the STIL's TCK period, the manifest |

The placeholder IDCODE is not a registered manufacturer ID; ship your own. An
IDCODE must be 32 bits with bit 0 set (IEEE 1149.1); anything else is refused
before the netlist is read. `--tck-max-freq-mhz` needs `--emit-icl` or
`--emit-stil`, and must be a finite number above 0. Set it to the limit your
implementation meets.

## The manifest `test_access` block

With `--manifest`, the command re-reads the wrapped Verilog through warptap's
Yosys ingest and writes a `test_access` block into `manifest.json`: the wrapped
top and output paths, the ICL, BSDL and STIL paths, the network instruction
and opcode, the IDCODE, the chip reset, the TAP facts, every instance of the
wrapped top and, per wrapped port, its SIB and TDR bits. It refuses to write
the block if any port's SIB or TDR cells do not match its role, width and
hardening. The keys are listed in
[reports: the test_access block](reports.md#the-test_access-block).

## How the outputs are checked

The test suite checks the outputs against each other and against independent
tools:

- The BSDL's opcode, the instruction length and the IR load in the vectors agree,
  for both `--access-instruction` choices.
- UrJTAG's BSDL parser, independent of warptap, accepts the BSDL and reads its
  instruction length, opcodes, IDCODE and registers as the manifest states them,
  and refuses a damaged copy. The dev shell has UrJTAG on Linux only, so these
  tests skip on macOS.
- The STIL is replayed against the wrapped RTL in Icarus by a reader independent
  of warptap: it passes on a good memory, a two-port memory, `read_latency: 0`, a
  self-repair network and a shared controller. Its compares equal the vectors'
  compares, bit for bit. A stuck bit fails exactly the `bist_fail` compare, and a
  short run loop fails the `bist_done` compare.
- Semi-ATE-STIL 0.3.2, an independent IEEE 1450 parser pinned in the dev shell,
  accepts the STIL.
- The hardening is replayed on the wrapped RTL: a chip reset after
  `bist_start = 1` leaves `bist_done` at 0, and EXTEST scans that write
  `test_mode = 1` and `bist_start = 1` leave the network in reset. The
  synchronizer is checked structurally; RTL simulation cannot show metastability.

## Limits

- The BSDL describes the TAP only. It has no `BOUNDARY_LENGTH` or
  `BOUNDARY_REGISTER`, and a boundary-scan tool that requires one rejects it.
- UrJTAG drops `IJTAG_ACCESS` when it reads the BSDL, because the file names no
  register for it (the network's length depends on its SIBs). Board tools reach
  the network through the ICL and PDL. With `--access-instruction extest`, UrJTAG
  maps EXTEST, SAMPLE and PRELOAD to a boundary register the file does not
  declare.
- The ICL `AccessLink` has not been checked against a retargeting tool: no tool
  available elaborates one.
- The STIL has not been run on a tester. The replay simulates what a tester
  would apply.
- The IDCODE and the TCK limit are placeholders until you set them.
- A PDL, vector file or STIL made for a netlist wrapped with the other
  `--access-instruction` does not reach the network. Regenerate them together.
